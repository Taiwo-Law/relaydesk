# Canary traffic drill

Run from the repo root with local Docker Desktop.

```powershell
.\.venv\Scripts\python.exe -B resilience/check_canary.py &&
.\.venv\Scripts\python.exe -B resilience/canary.py
```

This reuses the blue-green lab, including the disposable database and two
containers running the same build. It exercises NGINX weighted routing, not
compatibility between different application versions. No AWS resources are used.

Each reload has a unique marker and shared upstream zone. The controller checks
the marker before sampling 100 sequential /health requests. Each response must
identify the backend and return healthy. The allowed difference is two requests
for mixed stages and zero for single-backend stages. Weighted round robin
selects per request, not per user. Retries are disabled to expose failures.

The first rollout tests 10%, 25%, 50% and 100% green. Promotion requires three
consecutive successful green /ready responses through the proxy. Blue responses
must remain healthy and do not count toward the green threshold. The controller
then resets to blue and repeats the rollout with a green-only readiness fault at
25%. Three consecutive injected green 503s must trigger rollback. Other errors
also attempt rollback and fail the drill. An unhealthy standby blocks rollback.

In ~/RelayDesk-reports, find the latest JSON event named "blue restored" with
reason "rollback". Seconds measure the decision through confirmed blue health
and readiness, excluding detection and the subsequent 100-request verification.
The lab's existing Prometheus checks observe blue. The controller checks both
colors through the proxy. Sample counts do not establish continuous uptime.
