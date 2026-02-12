# tsdb-pair-compare

A small, reproducible harness to pair-compare PromQL results between GreptimeDB and other Prometheus-compatible engines.

What it does:

- Generates deterministic synthetic time series data
- Writes data into GreptimeDB via Prometheus `remote_write`
- Optionally writes the same data into VictoriaMetrics via Prometheus `remote_write`
- Queries the same PromQL against:
  - GreptimeDB Prometheus HTTP API
  - A reference engine (Prometheus or VictoriaMetrics)
- Compares results and writes a Markdown report

## Prerequisites

- `uv`
- Optional: Docker (for Prometheus / VictoriaMetrics)
- A running GreptimeDB that exposes:
  - SQL: `/v1/sql`
  - Prometheus remote_write: `/v1/prometheus/write`
  - Prometheus HTTP API: `/v1/prometheus/api/v1/*`

## Quickstart

Run the harness:

```bash
# Prometheus vs GreptimeDB (default)
uv run tsdb-pair-compare run

# VictoriaMetrics vs GreptimeDB
uv run tsdb-pair-compare run --reference victoriametrics

# Both comparisons
uv run tsdb-pair-compare run --reference prometheus --reference victoriametrics
```

The report defaults to `./pair-validation-report.md`.

## Reference Engines (Docker)

This repo includes a `docker-compose.yml` for starting reference engines locally:

```bash
# Prometheus (compute proxy via remote_read from GreptimeDB)
docker compose up -d prometheus-proxy

# VictoriaMetrics (stores synthetic data via remote_write)
docker compose up -d victoriametrics
```

If the default ports are already in use, override them via env vars:

- `PROM_HOST_PORT` (default: `19090`)
- `VM_HOST_PORT` (default: `8429`)

## License

Apache-2.0
