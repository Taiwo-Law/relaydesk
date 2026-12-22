# RelayDesk Performance Benchmark

## Test environment

- Grafana k6
- Docker Compose
- PostgreSQL 17
- Gunicorn with one worker and four threads
- Prometheus, Grafana, Loki and Tempo enabled
- 30-second concurrent test phases
- HTTP GET requests to /health and /ready

## Results

| Virtual users | Requests/sec | Health P95 | Ready P95 | Errors |
|---:|---:|---:|---:|---:|
| 10 | 37.40 | 11.27 ms | 73.57 ms | 0% |
| 25 | 94.33 | 12.23 ms | 53.99 ms | 0% |
| 50 | 173.53 | 122.88 ms | 160.43 ms | 0% |
| 75 | 163.47 | 450.35 ms | 509.91 ms | 0% |
| 100 | 141.80 | 746.34 ms | 777.62 ms | 0% |

## Gunicorn optimization

At 50 concurrent virtual users, enabling four threads
produced the following observed improvements.

- Throughput increased from 93.93 to 173.53 requests/sec.
- Health P95 latency decreased by 71.9%.
- Readiness P95 latency decreased by 64.4%.
- Request errors remained at zero.

## Capacity observations

Peak observed throughput occurred at 50 virtual users.
Above this level, latency increased and throughput declined.

## Limitations

These results describe short local health and readiness
probe tests. Production capacity requires repeated testing,
longer workloads and authenticated ticket API benchmarks.
