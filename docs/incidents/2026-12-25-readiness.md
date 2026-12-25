# RelayDesk readiness failures during local database recovery

**25 December 2026 · Docker Compose · Service recovered · Likely trigger was host sleep and resume**

The operator confirmed putting the Windows PC to sleep before the incident. The application, database and monitoring stack share this host. While the PC is asleep, the local probe cannot run. Missing samples reduce coverage. A failed sample means the probe ran and reported a failure, potentially while services were recovering after wake-up. Exact sleep and wake times are unavailable.

## Impact

Grafana showed a failed readiness check. The later rolling score of 96.7033% and coverage of 0.0527% imply 88 successful probes out of 91 at a 15-second interval. Three failed samples do not establish the duration of an outage. The observations cover only a small fraction of the 30-day window. There is no evidence here of production impact.

## Timeline in UTC

| Time | Evidence |
|---|---|
| 11:25:14 | PostgreSQL reported it had spent 40.17 seconds syncing its data directory. |
| 11:25:16 to 11:25:21 | PostgreSQL rejected connection attempts while in recovery. |
| 11:25:22 to 11:25:24 | PostgreSQL reported an unclean shutdown, replayed its write-ahead log and completed the recovery checkpoint. |
| 11:25:25 | PostgreSQL reported that it was accepting connections. |
| 11:25:51 | RelayDesk logged a readiness request that returned HTTP 200 after 3.822 seconds. The probe timeout was three seconds. |
| Later checks | Both health endpoints succeeded, the probe returned 1, Prometheus listed no active alerts and all four live SLO checks passed. |

## Findings

The database recovered automatically. A request that finishes after the probe deadline can still log HTTP 200. Database recovery and slow requests are plausible explanations for the failed samples. The evidence does not identify the cause of the unclean shutdown or match each failed probe to a specific request.

Docker reported zero container restarts and OOMKilled=false for the inspected database container. The later resource snapshot cannot establish resource use during the incident.

The observed failure fraction of 3/91 was about 32.97 times the 0.1% allowance. The dashboard therefore showed −3196.7% remaining against the observed sample set. This provisional value cannot establish a full-month breach. The availability burn alerts need at least 216 samples in an hour or 1,296 in six hours. With only 91 samples, neither was eligible. The API latency score was 100% for observed traffic.

## Follow-up

- Preserve probe HTTP codes, durations and timestamps alongside database logs. Compare the exact failed samples before assigning a cause.
- Compare Windows sleep and resume events with Docker Desktop logs and failed probe timestamps. Use an independent probe for monitoring during host outages. Stop the Compose services gracefully before planned host shutdowns.
- Keep the three-second timeout while investigating. Review repeated slow readiness traces before changing the timeout.
- Run Prometheus configuration checks and SLO fixtures in CI. Keep the separate scrape alert during the burn-rate warm-up period.
