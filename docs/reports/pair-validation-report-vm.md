# PromQL Pair-Validation Report

- Generated at: `2026-02-09T09:47:41.910264+00:00`
- Run label: `pairv_run="20260209T094741Z"`
- GreptimeDB: `http://127.0.0.1:4000` (db=`prometheus_proxy`, physical_table=`pair_validation_physical_table`)

## Engines

- VictoriaMetrics: `http://127.0.0.1:8429` (stores synthetic data via remote_write)

## Synthetic data

- Range: `1770543900000` .. `1770630300000` (ms, end exclusive)
- Step: `300000` ms

## Query results

### VictoriaMetrics vs GreptimeDB

| Name | Kind | Status | Note |
|---|---|---|---|
| `instant_gauge` | `instant` | **OK** | match |
| `instant_counter` | `instant` | **OK** | match |
| `range_gauge_raw_6h` | `range` | **OK** | match |
| `range_gauge_raw_2d (remote_read splitting check)` | `range` | **OK** | match |
| `range_counter_raw_6h` | `range` | **OK** | match |
| `sum_gauge` | `range` | **OK** | match (labels differ) |
| `avg_over_time_gauge` | `range` | **OK** | match |
| `rate_counter` | `range` | **MISMATCH** | label/value set mismatch |
| `increase_counter` | `range` | **MISMATCH** | label/value set mismatch |
| `binary_add_gauges` | `range` | **OK** | match |
| `count_by_metric_name` | `range` | **OK** | match |

#### Abnormal findings (VictoriaMetrics vs GreptimeDB)

##### rate_counter

- Query: `rate(pairv_counter_00{pairv_run="20260209T094741Z"}[1h])`
- VictoriaMetrics status: `success`
- GreptimeDB status: `success`

```text
series keys differ: VictoriaMetrics=1 GreptimeDB=1
VictoriaMetrics_only (first 3):
  - {'env': 'dev', 'instance': 'host0', 'job': 'pair-validation', 'pairv_run': '20260209T094741Z', 'region': 'us-east-1'}
GreptimeDB_only (first 3):
  - {'__name__': 'pairv_counter_00', 'env': 'dev', 'instance': 'host0', 'job': 'pair-validation', 'pairv_run': '20260209T094741Z', 'region': 'us-east-1'}

first value mismatch (after dropping __name__):
  labels={'env': 'dev', 'instance': 'host0', 'job': 'pair-validation', 'pairv_run': '20260209T094741Z', 'region': 'us-east-1'}
  ts=1770608400000 VictoriaMetrics=0.001021108997972225 GreptimeDB=0.001016122006625713
```

##### increase_counter

- Query: `increase(pairv_counter_00{pairv_run="20260209T094741Z"}[6h])`
- VictoriaMetrics status: `success`
- GreptimeDB status: `success`

```text
series keys differ: VictoriaMetrics=1 GreptimeDB=1
VictoriaMetrics_only (first 3):
  - {'env': 'dev', 'instance': 'host0', 'job': 'pair-validation', 'pairv_run': '20260209T094741Z', 'region': 'us-east-1'}
GreptimeDB_only (first 3):
  - {'__name__': 'pairv_counter_00', 'env': 'dev', 'instance': 'host0', 'job': 'pair-validation', 'pairv_run': '20260209T094741Z', 'region': 'us-east-1'}

first value mismatch (after dropping __name__):
  labels={'env': 'dev', 'instance': 'host0', 'job': 'pair-validation', 'pairv_run': '20260209T094741Z', 'region': 'us-east-1'}
  ts=1770608400000 VictoriaMetrics=24.762470213500023 GreptimeDB=24.793467296334267
```

## Reproduce

```bash
# Start/ensure GreptimeDB is reachable at http://127.0.0.1:4000

# Start VictoriaMetrics
docker compose up -d victoriametrics

# Run validation
uv run tsdb-pair-compare run \\
  --reference victoriametrics \\
  --run-id 20260209T094741Z \\
  --start-ms 1770543900000 \\
  --end-ms-exclusive 1770630300000 \\
  --step-seconds 300 \\
  --series-per-metric 1 \\
  --vm-url http://127.0.0.1:8429
```
