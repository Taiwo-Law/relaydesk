# Local recovery drills

Run from the RelayDesk root with Docker Desktop running Linux containers.

```powershell
docker build -t relaydesk:local . &&
.\.venv\Scripts\python.exe .\resilience\run.py
```

Skip the build if relaydesk:local already matches your checkout. Run one drill with
`--case restart`, `--case database`, `--case network` or `--case alert`.
Run offline unit checks with `python resilience/check_runner.py`.

Each run creates a random rdlab project, disposable PostgreSQL 17 database,
fresh credentials, loopback ports, a Blackbox Exporter and Prometheus.
The runner reads the frozen SQL from migration 0001 and sends it to psql inside the disposable db container in a single transaction. It verifies the schema with Flask db-check. It does not exercise the Alembic migration runner,
the existing database, Alertmanager delivery or the main SLO time series.
Compose reads the temporary env file on the host. A one-shot helper with no
network writes the three database settings into a project-scoped Docker volume.
The app mounts that volume read-only. Docker never bind-mounts Windows Temp.
The lab removes the credentials volume on teardown.
The monitoring containers reuse the repository readiness module and alert rules.
Do not run load tests on the same host during a drill.

| Drill | Fault | Success condition |
|---|---|---|
| restart | Send SIGTERM to the app's PID 1 | Docker restart count increases under the lab-only unless-stopped policy and endpoints recover |
| database | Stop PostgreSQL gracefully | Health stays 200, readiness returns 503 and the probe fails. The runner starts PostgreSQL again |
| network | Disconnect only the database from the lab network | Same degraded responses. The runner reconnects the database with its db alias |
| alert | Stop the app intentionally | The probe fails and RelayDeskScrapeDown fires. The runner starts the app and checks that the alert clears |

The alert test intentionally waits through the one-minute rule delay. The
restart test exercises process exit, not host failure. Brief exits can fall
between Blackbox scrapes. Every case must finish with successful HTTP responses,
probe_success and up equal to one and the scrape alert inactive.

Reports are in ~/RelayDesk-reports. Elapsed seconds start just before the
restore command, or before scheduling the delayed exit for the restart drill
(including its one-second delay). HTTP time ends at the first observed successful
health and readiness checks. Monitoring time includes waiting for the monitoring
checks to pass. These are sampled recovery timings, not total outage durations.

The runner tears down its own project and its named and anonymous volumes on success, error
or a single Ctrl+C. A forced shutdown may leave resources. Use docker compose ls -a
and match the exact random project to the report before removing leftovers.
Never run down --volumes against the main RelayDesk project.
