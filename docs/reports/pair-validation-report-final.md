# PromQL Pair-Validation Report

- Generated at: `2026-02-05T11:49:55.134685+00:00`
- Run label: `pairv_run="20260205T114955Z"`
- GreptimeDB: `http://localhost:4000` (db=`prometheus_proxy`, physical_table=`pair_validation_physical_table`)
- Prometheus: `http://localhost:19090` (remote_read from GreptimeDB)

## Synthetic data

- Range: `1769687100000` .. `1770291900000` (ms, end exclusive)
- Step: `300000` ms

## Query results

| Name | Kind | Status | Note |
|---|---|---|---|
| `instant_gauge` | `instant` | **OK** | match |
| `instant_counter` | `instant` | **OK** | match |
| `range_gauge_raw_6h` | `range` | **OK** | match |
| `range_gauge_raw_2d (remote_read splitting check)` | `range` | **OK** | match |
| `range_counter_raw_6h` | `range` | **OK** | match |
| `sum_gauge` | `range` | **OK** | match (labels differ) |
| `avg_over_time_gauge` | `range` | **OK** | match (labels differ) |
| `rate_counter` | `range` | **OK** | match (labels differ) |
| `increase_counter` | `range` | **OK** | match (labels differ) |
| `binary_add_gauges` | `range` | **OK** | match |
| `count_by_metric_name` | `range` | **OK** | match |

## Abnormal findings

None observed in the executed query set.
## Reproduce

```bash
# Start/ensure GreptimeDB is reachable at http://localhost:4000
# Note: if Prometheus runs in Docker and uses host.docker.internal, GreptimeDB must listen on 0.0.0.0:4000.

# Start Prometheus (compute proxy via remote_read from GreptimeDB)
docker compose up -d prometheus-proxy

# Run validation
uv run tsdb-pair-compare run \\
  --reference prometheus \\
  --run-id 20260205T114955Z \\
  --start-ms 1769687100000 \\
  --end-ms-exclusive 1770291900000 \\
  --step-seconds 300
```
