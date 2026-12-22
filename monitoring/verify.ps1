$ErrorActionPreference = 'Stop'
$loaded = $false
$grafana = 'http://127.0.0.1:3000'
$prom = 'http://127.0.0.1:9090'
$pass = (Get-Content "$HOME/.relaydesk/grafana-password" -Raw).Trim()
$headers = @{Authorization = 'Basic ' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("admin:$pass"))}
foreach ($i in 1..18) {
    try {
        $target = (Invoke-RestMethod "$prom/api/v1/targets" -TimeoutSec 3).data.activeTargets |
            Where-Object { $_.labels.job -eq 'relaydesk' }
        $board = Invoke-RestMethod "$grafana/api/dashboards/uid/relaydesk-overview" -Headers $headers -TimeoutSec 3
        if ($target.health -eq 'up' -and $board.dashboard.panels.Count -eq 6) { $loaded = $true
            break }
        $reason = "Target $($target.health) $($target.lastError) or dashboard still loading"
    } catch { $reason = $_.Exception.Message }
    Start-Sleep -Seconds 3
}
if (!$loaded) { throw "Monitoring startup failed. $reason" }
foreach ($n in 1..7) {
    foreach ($path in 'health','ready') {
        $result = Invoke-RestMethod "http://127.0.0.1:5000/$path" -TimeoutSec 5
        if (($path -eq "health" -and $result.status -ne "healthy") -or ($path -eq "ready" -and $result.status -ne "ready")) { throw "Failed /$path" }
    }
    Start-Sleep -Seconds 2
}
$rules = (Invoke-RestMethod "$prom/api/v1/rules").data.groups.rules
$rule = $rules | Where-Object { $_.name -eq 'RelayDeskScrapeDown' }
if ($rule.health -ne 'ok' -or $rule.state -ne 'inactive') { throw 'Check Prometheus alert rules' }
foreach ($panel in $board.dashboard.panels) {
    $query = [uri]::EscapeDataString($panel.targets[0].expr)
    $response = Invoke-RestMethod "$grafana/api/datasources/proxy/uid/relaydesk-prom/api/v1/query?query=$query" -Headers $headers -TimeoutSec 10
    $samples = $response.data.result
    if (!$samples -or $samples[0].value[1] -eq 'NaN') { throw "No data for $($panel.title)" }
    if ($panel.id -eq 1 -and $samples[0].value[1] -ne '1') { throw 'Scrape failed' }
    if ($panel.id -eq 2 -and [double]$samples[0].value[1] -le 0) { throw 'Traffic missing' }
    Write-Host "PASS  $($panel.title)"
}
Write-Host "PASS  RelayDeskScrapeDown is inactive"
Start-Process "$grafana$($board.meta.url)"
