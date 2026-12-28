# Blue-green traffic drill

From the repository root, use a local Linux Docker Desktop context and run
`python -B resilience/check_bluegreen.py` then `python -B resilience/bluegreen.py`.
The first command uses mocks. The second builds the current working tree and
uses the shared disposable PostgreSQL lab. The first run may pull nginx:alpine.

Blue (app) and green are independent containers of the same build. A lab-only
Flask wrapper identifies the serving container. A temporary file inside green
triggers a readiness-only failure after promotion. No fault endpoint is exposed.
Both colors use the same disposable database. No migration rollback is tested.

The controller checks both endpoints before promotion and validates the observed
backend through one loopback NGINX port after each graceful reload. Three
consecutive failed readiness checks trigger rollback. A healthy blue standby
is required. Only the expected three injected 503 responses count as a successful
fault test. The runner also attempts to restore blue on unexpected exceptions.
The lab's existing Prometheus target still observes blue directly.

The JSON report in ~/RelayDesk-reports includes the time from the rollback decision
through verification of blue via NGINX, including the standby check. Health samples
are taken serially with a 200 ms pause. Zero observed health errors cannot prove
uninterrupted availability between samples or success for all API routes.
The drill exercises traffic switching only. It does not deploy to an external
environment or change the normal RelayDesk Compose stack.
