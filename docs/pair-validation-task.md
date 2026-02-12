# Pair-Validation Task

This task aims to pair-compare PromQL results between GreptimeDB and other widely-used PromQL engines.

Supported references:

- **Prometheus** (via Docker): Prometheus executes PromQL and reads data from GreptimeDB via `remote_read`.
- **VictoriaMetrics** (via Docker): VictoriaMetrics executes PromQL over its own storage; the tool writes the same synthetic dataset into VictoriaMetrics via `remote_write`.

## Prometheus Setup (compute proxy)

Use Docker to run Prometheus (as a compute proxy):

```bash
docker compose up -d prometheus-proxy
```

If the default port is already in use, override it via `PROM_HOST_PORT` and pass `--prom-url` to the harness.

It starts a Prometheus instance inside Docker using `configs/prometheus.yaml`.
This Prometheus acts as a **compute proxy**: it doesn't store synthetic data locally; it fetches
all data from GreptimeDB via `remote_read`.

## VictoriaMetrics Setup

Use Docker to run VictoriaMetrics:

```bash
docker compose up -d victoriametrics
```

If the default port is already in use, override it via `VM_HOST_PORT` and pass `--vm-url` to the harness.

VictoriaMetrics stores the synthetic dataset written by the tool (via `remote_write` at `/api/v1/write`) and serves PromQL via `/api/v1/query*`.

## GreptimeDB

Start GreptimeDB in any way you prefer (local build or container), and make sure it exposes:

- SQL: `/v1/sql`
- Prometheus remote_write: `/v1/prometheus/write`
- Prometheus HTTP API: `/v1/prometheus/api/v1/*`

Notes:

- If Prometheus runs in Docker and uses `host.docker.internal` to access GreptimeDB's `remote_read`, GreptimeDB's HTTP server must listen on a non-loopback address (for example `--http-addr 0.0.0.0:4000`).
- The tool writes synthetic monitoring data into a dedicated `prometheus_proxy` database by default.

## Pair Comparing

The basic logic is:

- Generate synthetic data
- Ingest data into GreptimeDB (and into VictoriaMetrics if enabled)
- Send the same PromQL queries to the reference engine(s) and GreptimeDB
- Compare the results, focusing on data correctness (ignore minor ordering/label formatting differences)

## Methodology

Use `uv` to run the harness:

```bash
# Default: Prometheus vs GreptimeDB
uv run tsdb-pair-compare run

# VictoriaMetrics vs GreptimeDB
uv run tsdb-pair-compare run --reference victoriametrics

# Both comparisons
uv run tsdb-pair-compare run --reference prometheus --reference victoriametrics
```

Record any abnormal findings in a new markdown document as the final report.

## Artifacts

- `src/tsdb_pair_compare/cli.py`
- `docker-compose.yml`
- `configs/prometheus.yaml`
- `pair-validation-report.md` (generated)
