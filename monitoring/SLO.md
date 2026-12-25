# RelayDesk reliability

Open Grafana at http://127.0.0.1:3000/d/relaydesk-slo/relaydesk-reliability.

## Rolling 30-day objectives

| Indicator | Good event | Objective | Budget |
|---|---|---|---|
| Readiness | A probe receives HTTP 200 and ready JSON within the probe timeout | 99.9% | 0.1% of observed probes |
| API latency | The app records a matched /api/ request in the bucket at or below 500 ms | 95% | 5% of observed API requests |

The probe runs from the Compose network every 15 seconds. A full window contains 172,800 samples, allowing 172 failed probes before crossing the target. The probe tests app and database readiness. It does not cover the public ingress. Missing exporter samples reduce coverage and raise a separate alert. Treat partial windows as provisional. Prometheus retains 35 days locally. Watch Docker disk use.

Latency includes all response statuses and measures Flask processing through the response hook. Network time and server queueing are outside this measurement. Health checks, unmatched routes and the k6 probe workload are excluded. No measured traffic produces no latency score. Prometheus extrapolates counter increases and can miss the first event in a new series. Review API request volume and scrape gaps before interpreting results.

Remaining budget equals 1 minus the observed bad fraction divided by the allowed bad fraction. A negative value indicates overspend. Live rules evaluate every 30 seconds and rolling scores every minute.

## Responding to alerts

1. Check http://127.0.0.1:9090/targets and the readiness probe. If the exporter is missing, inspect the blackbox container and its connection to Prometheus.
2. For availability burn, compare /health with /ready and inspect database connectivity and db.readiness spans. For latency burn, compare route timings and slow traces with recent deployments.
3. Fast burn requires over 14.4 times budget pace across both 5 minutes and 1 hour. Slow burn requires over 6 times across 30 minutes and 6 hours. Both require one minute of sustained breach. Readiness needs at least 90% long-window sample coverage. Latency needs at least 20 short-window requests. Check both alerts when a sustained incident triggers both.
4. Confirm recovery in the short window, verify the alert clears and check the local Mailpit inbox. Keep the existing scrape-down alert enabled during warm-up.

## Test without interrupting the app

From the project root run the rule fixtures in the same Prometheus image used by Compose.

```powershell
docker run --rm --entrypoint /bin/promtool -v "${PWD}/monitoring:/rules:ro" -w /rules prom/prometheus:v3.17.0 test rules slo.test.yml
```
