# RelayDesk probe baseline

Run from the project root with the local app and database healthy.
The k6 container joins the Compose project and sends only GET requests to app:5000.
Use a local development stack. The test does not create tickets or use credentials.

```powershell
$stack = @(
    '-f', 'compose.postgres.yaml',
    '-f', 'compose.app.yaml',
    '-f', 'compose.metrics.yaml',
    '-f', 'compose.monitoring.yaml',
    '-f', 'compose.logging.yaml',
    '-f', 'compose.tracing.yaml',
    '-f', 'compose.performance.yaml'
)
docker compose @stack up -d --wait &&
docker compose @stack run --rm -T --no-deps k6
```

## Reading the output

The first 30 seconds use one virtual user. The second 30 seconds start at 40 seconds and use five. Each user alternates the order of /health and /ready and pauses half a second after each pair. The pause between phases allows up to nine seconds for in-flight work to finish.

Each endpoint must receive traffic in each phase. A timeout, redirect, non-200 response or unexpected JSON status fails the run. Timings include only valid responses. P50 is the median and P95 is the 95th percentile. A low sample count makes P95 less reliable. Throughput is an approximation using the nominal 30 seconds, including any requests completed during the grace period.

Compare each endpoint with its own baseline. A rise in both endpoints can reflect worker queueing. If /ready alone gets slower, inspect db.readiness in Tempo for the same interval. The span includes connection setup and schema checks. It cannot isolate a single slow SQL statement. These probes do not measure ticket API capacity.

Run three times on an otherwise idle machine before choosing a latency budget. Keep worker count, database state, tracing and Docker resources constant. To enforce an agreed P95 ceiling on both endpoints, pass a positive value in milliseconds using the Compose run option `-e P95_MS=...` before the service name. By default only correctness and traffic are enforced.

For a native k6 installation use `k6 run --no-usage-report -e LOCAL_NATIVE=1 performance/probes.js` with the app on 127.0.0.1 port 5000.
