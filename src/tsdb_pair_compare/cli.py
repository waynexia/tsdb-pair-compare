# Copyright 2026 Greptime Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import math
import time
from pathlib import Path
from typing import Any

import requests
import snappy  # type: ignore[import-untyped]

from prometheus.remote import remote_pb2, types_pb2

DEFAULT_DB = "prometheus_proxy"
DEFAULT_PHYSICAL_TABLE = "pair_validation_physical_table"

RUN_LABEL_KEY = "pairv_run"


@dataclasses.dataclass(frozen=True)
class TimeRange:
    start_ms: int
    end_ms_exclusive: int
    step_ms: int

    @property
    def start_s(self) -> int:
        return self.start_ms // 1000

    @property
    def end_s_exclusive(self) -> int:
        return self.end_ms_exclusive // 1000

    @property
    def end_s_inclusive(self) -> int:
        return (self.end_ms_exclusive - self.step_ms) // 1000


@dataclasses.dataclass(frozen=True)
class QueryCase:
    name: str
    query: str
    kind: str  # "instant" | "range"
    start_s: int | None = None
    end_s: int | None = None
    step_s: int | None = None
    time_s: int | None = None


@dataclasses.dataclass(frozen=True)
class QueryOutcome:
    ok: bool
    note: str
    details: str | None
    lhs_status: str
    rhs_status: str


@dataclasses.dataclass(frozen=True)
class Comparison:
    lhs_name: str
    lhs_url: str
    lhs_note: str
    results: list[tuple[QueryCase, QueryOutcome]]


def _align_epoch_seconds(epoch_s: int, step_s: int) -> int:
    return (epoch_s // step_s) * step_s


def default_run_id(now: dt.datetime) -> str:
    return now.astimezone(dt.UTC).strftime("%Y%m%dT%H%M%SZ")


def compute_time_range(now: dt.datetime, days: int, step_s: int) -> TimeRange:
    step_ms = step_s * 1000
    now_s = int(now.timestamp())
    aligned_end_s = _align_epoch_seconds(now_s, step_s)
    end_ms_exclusive = aligned_end_s * 1000
    start_ms = end_ms_exclusive - (days * 86400 * 1000)
    return TimeRange(start_ms=start_ms, end_ms_exclusive=end_ms_exclusive, step_ms=step_ms)


def compute_time_range_from_bounds(start_ms: int, end_ms_exclusive: int, step_s: int) -> TimeRange:
    step_ms = step_s * 1000
    if start_ms >= end_ms_exclusive:
        raise ValueError(
            f"invalid range: start_ms={start_ms} >= end_ms_exclusive={end_ms_exclusive}"
        )
    span = end_ms_exclusive - start_ms
    if span % step_ms != 0:
        raise ValueError(
            "invalid range: (end_ms_exclusive - start_ms) must be a multiple of step_ms "
            f"(span={span}, step_ms={step_ms})"
        )
    return TimeRange(start_ms=start_ms, end_ms_exclusive=end_ms_exclusive, step_ms=step_ms)


def greptime_sql(session: requests.Session, greptime: str, sql: str, timeout_s: float) -> Any:
    url = f"{greptime.rstrip('/')}/v1/sql"
    resp = session.post(
        url,
        params={"sql": sql},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=timeout_s,
    )
    resp.raise_for_status()
    try:
        return resp.json()
    except Exception:
        return resp.text


def prom_remote_write(
    session: requests.Session,
    url: str,
    write_req: remote_pb2.WriteRequest,
    timeout_s: float,
    params: dict[str, Any] | None = None,
    expect_status: tuple[int, ...] = (200, 204),
) -> None:
    body = write_req.SerializeToString()
    compressed = snappy.compress(body)
    resp = session.post(
        url,
        params=params or {},
        data=compressed,
        headers={
            "Content-Type": "application/x-protobuf",
            "Content-Encoding": "snappy",
        },
        timeout=timeout_s,
    )
    if resp.status_code not in expect_status:
        raise RuntimeError(
            f"remote_write failed: status={resp.status_code}, body={resp.text[:512]}"
        )


def greptime_remote_write(
    session: requests.Session,
    greptime: str,
    db: str,
    physical_table: str,
    write_req: remote_pb2.WriteRequest,
    timeout_s: float,
) -> None:
    url = f"{greptime.rstrip('/')}/v1/prometheus/write"
    prom_remote_write(
        session,
        url,
        write_req,
        timeout_s=timeout_s,
        params={"db": db, "physical_table": physical_table},
        expect_status=(204,),
    )


def victoria_remote_write(
    session: requests.Session,
    victoria: str,
    write_req: remote_pb2.WriteRequest,
    timeout_s: float,
) -> None:
    # VictoriaMetrics single-node supports Prometheus remote_write at `/api/v1/write`.
    url = f"{victoria.rstrip('/')}/api/v1/write"
    prom_remote_write(session, url, write_req, timeout_s=timeout_s)


def build_labels(metric: str, instance: str, run_id: str) -> list[types_pb2.Label]:
    labels = [
        types_pb2.Label(name="__name__", value=metric),
        types_pb2.Label(name="job", value="pair-validation"),
        types_pb2.Label(name="instance", value=instance),
        types_pb2.Label(
            name="region", value="us-east-1" if instance.endswith("0") else "us-west-2"
        ),
        types_pb2.Label(name="env", value="dev"),
        types_pb2.Label(name=RUN_LABEL_KEY, value=run_id),
    ]
    labels.sort(key=lambda lbl: lbl.name)
    return labels


def gauge_value(metric_idx: int, series_idx: int, step_idx: int, step_s: int) -> float:
    base = 10.0 + (metric_idx % 25) * 2.0 + series_idx * 0.5
    amp = 5.0 + (metric_idx % 10) * 0.3
    period_s = 24 * 3600  # 24h
    t_s = step_idx * step_s
    phase_s = ((metric_idx * 13 + series_idx * 7) % (24 * 60)) * 60
    return base + amp * math.sin(2.0 * math.pi * (t_s + phase_s) / period_s)


def counter_delta(metric_idx: int, series_idx: int, step_idx: int, step_s: int) -> float:
    delta_base = 0.2 + (metric_idx % 10) * 0.05 + series_idx * 0.01
    delta_amp = 0.05 + (metric_idx % 7) * 0.01
    period_s = 12 * 3600  # 12h
    t_s = step_idx * step_s
    phase_s = ((metric_idx * 11 + series_idx * 5) % (12 * 60)) * 60
    return max(0.0, delta_base + delta_amp * math.sin(2.0 * math.pi * (t_s + phase_s) / period_s))


def iter_timeseries(
    time_range: TimeRange,
    metric_count: int,
    series_per_metric: int,
    run_id: str,
) -> Any:
    step_count = (time_range.end_ms_exclusive - time_range.start_ms) // time_range.step_ms
    instances = [f"host{i}" for i in range(series_per_metric)]
    reset_step = int(4 * 86400 * 1000 // time_range.step_ms)
    step_s = time_range.step_ms // 1000

    for metric_idx in range(metric_count):
        is_gauge = metric_idx < (metric_count // 2)
        if is_gauge:
            metric = f"pairv_gauge_{metric_idx:02d}"
        else:
            metric = f"pairv_counter_{metric_idx - (metric_count // 2):02d}"

        for series_idx, instance in enumerate(instances):
            ts = types_pb2.TimeSeries()
            ts.labels.extend(build_labels(metric, instance, run_id))

            samples: list[types_pb2.Sample] = []
            counter_value = 100.0 + metric_idx * 3.0 + series_idx * 10.0
            for i in range(step_count):
                if not is_gauge and metric_idx % 10 == 0 and i == reset_step:
                    counter_value = 5.0
                ts_ms = time_range.start_ms + i * time_range.step_ms
                if is_gauge:
                    value = gauge_value(metric_idx, series_idx, i, step_s)
                else:
                    counter_value += counter_delta(metric_idx, series_idx, i, step_s)
                    value = counter_value
                samples.append(types_pb2.Sample(value=value, timestamp=ts_ms))

            ts.samples.extend(samples)
            yield ts


def ingest_synthetic_data(
    session: requests.Session,
    greptime: str,
    db: str,
    physical_table: str,
    victoria: str | None,
    time_range: TimeRange,
    metric_count: int,
    series_per_metric: int,
    run_id: str,
    batch_series: int,
    timeout_s: float,
) -> None:
    batch: list[types_pb2.TimeSeries] = []
    total = 0
    for ts in iter_timeseries(time_range, metric_count, series_per_metric, run_id):
        batch.append(ts)
        if len(batch) >= batch_series:
            req = remote_pb2.WriteRequest()
            req.timeseries.extend(batch)
            greptime_remote_write(session, greptime, db, physical_table, req, timeout_s=timeout_s)
            if victoria:
                victoria_remote_write(session, victoria, req, timeout_s=timeout_s)
            total += len(batch)
            batch.clear()

    if batch:
        req = remote_pb2.WriteRequest()
        req.timeseries.extend(batch)
        greptime_remote_write(session, greptime, db, physical_table, req, timeout_s=timeout_s)
        if victoria:
            victoria_remote_write(session, victoria, req, timeout_s=timeout_s)
        total += len(batch)
        batch.clear()

    if victoria:
        print(
            f"Ingested {total} time series into GreptimeDB db={db} (physical_table={physical_table}) and VictoriaMetrics."
        )
    else:
        print(
            f"Ingested {total} time series into GreptimeDB db={db} (physical_table={physical_table})."
        )


def get_json(
    session: requests.Session, url: str, params: dict[str, Any], timeout_s: float
) -> dict[str, Any]:
    resp = session.get(url, params=params, timeout=timeout_s)
    try:
        data: dict[str, Any] = resp.json()
    except Exception:
        data = {
            "status": "error",
            "errorType": "http",
            "error": f"non-json response (status={resp.status_code})",
            "raw": resp.text[:2048],
        }

    data.setdefault("_http_status", resp.status_code)
    if resp.status_code >= 400 and data.get("status") != "error":
        data = {
            "status": "error",
            "errorType": "http",
            "error": f"http status {resp.status_code}",
            "raw": resp.text[:2048],
            "_http_status": resp.status_code,
        }
    return data


def wait_query_nonempty(
    session: requests.Session,
    prom_api_base: str,
    query: str,
    time_s: int,
    timeout_s: float,
    poll_interval_s: float = 0.2,
) -> None:
    """Wait until the given Prometheus-compatible API returns a non-empty vector.

    VictoriaMetrics may accept remote_write data slightly before it becomes queryable.
    This avoids false-negative mismatches when comparing immediately after ingestion.
    """

    url = f"{prom_api_base.rstrip('/')}/api/v1/query"
    deadline = time.monotonic() + max(0.1, timeout_s)
    last: dict[str, Any] | None = None

    while time.monotonic() < deadline:
        last = get_json(
            session,
            url,
            params={"query": query, "time": str(time_s)},
            timeout_s=min(10.0, timeout_s),
        )
        if last.get("status") == "success":
            data = last.get("data", {})
            if data.get("result"):
                return
        time.sleep(poll_interval_s)

    raise RuntimeError(
        "reference engine returned empty result after ingestion; "
        f"query={query!r} time={time_s} last={str(last)[:512]}"
    )


def fetch_prometheus_query(
    session: requests.Session,
    prom: str,
    case: QueryCase,
    timeout_s: float,
) -> dict[str, Any]:
    if case.kind == "instant":
        url = f"{prom.rstrip('/')}/api/v1/query"
        params: dict[str, Any] = {"query": case.query}
        if case.time_s is not None:
            params["time"] = str(case.time_s)
        return get_json(session, url, params=params, timeout_s=timeout_s)
    if case.kind == "range":
        url = f"{prom.rstrip('/')}/api/v1/query_range"
        params = {
            "query": case.query,
            "start": str(case.start_s),
            "end": str(case.end_s),
            "step": str(case.step_s),
        }
        return get_json(session, url, params=params, timeout_s=timeout_s)
    raise ValueError(f"invalid query kind: {case.kind}")


def fetch_greptime_query(
    session: requests.Session,
    greptime: str,
    db: str,
    case: QueryCase,
    timeout_s: float,
) -> dict[str, Any]:
    if case.kind == "instant":
        url = f"{greptime.rstrip('/')}/v1/prometheus/api/v1/query"
        params: dict[str, Any] = {"db": db, "query": case.query}
        if case.time_s is not None:
            params["time"] = str(case.time_s)
        return get_json(session, url, params=params, timeout_s=timeout_s)
    if case.kind == "range":
        url = f"{greptime.rstrip('/')}/v1/prometheus/api/v1/query_range"
        params = {
            "db": db,
            "query": case.query,
            "start": str(case.start_s),
            "end": str(case.end_s),
            "step": str(case.step_s),
        }
        return get_json(session, url, params=params, timeout_s=timeout_s)
    raise ValueError(f"invalid query kind: {case.kind}")


def _to_ms(ts_s: Any) -> int:
    return int(round(float(ts_s) * 1000.0))


def _parse_value(v: Any) -> float:
    if v is None:
        return math.nan
    if isinstance(v, (int, float)):
        return float(v)
    return float(str(v))


def _float_equal(a: float, b: float, rel: float, abs_tol: float) -> bool:
    if math.isnan(a) and math.isnan(b):
        return True
    if math.isinf(a) or math.isinf(b):
        return a == b
    return math.isclose(a, b, rel_tol=rel, abs_tol=abs_tol)


def _series_key(metric: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted((str(k), str(v)) for k, v in metric.items()))


def _extract_series(data: dict[str, Any]) -> tuple[str, Any]:
    return str(data.get("resultType", "")), data.get("result")


def compare_prom_responses(
    lhs: dict[str, Any],
    rhs: dict[str, Any],
    lhs_name: str,
    rhs_name: str,
    rel_tol: float,
    abs_tol: float,
) -> QueryOutcome:
    lhs_warnings = lhs.get("warnings")
    rhs_warnings = rhs.get("warnings")

    lhs_status = str(lhs.get("status", ""))
    rhs_status = str(rhs.get("status", ""))
    if lhs_status != "success" or rhs_status != "success":
        if lhs_status == rhs_status:
            return QueryOutcome(
                ok=True,
                note=f"both returned {lhs_status}",
                details=None,
                lhs_status=lhs_status,
                rhs_status=rhs_status,
            )
        return QueryOutcome(
            ok=False,
            note="status mismatch",
            details=f"{lhs_name}={lhs_status} {rhs_name}={rhs_status}",
            lhs_status=lhs_status,
            rhs_status=rhs_status,
        )

    lhs_data = lhs.get("data", {})
    rhs_data = rhs.get("data", {})
    lhs_type, lhs_result = _extract_series(lhs_data)
    rhs_type, rhs_result = _extract_series(rhs_data)

    if lhs_type != rhs_type:
        return QueryOutcome(
            ok=False,
            note="resultType mismatch",
            details=f"{lhs_name}={lhs_type} {rhs_name}={rhs_type}",
            lhs_status=lhs_status,
            rhs_status=rhs_status,
        )

    if lhs_type in {"scalar", "string"}:
        if lhs_result is None or rhs_result is None:
            if lhs_result is rhs_result:
                return QueryOutcome(
                    ok=True,
                    note="both null",
                    details=None,
                    lhs_status=lhs_status,
                    rhs_status=rhs_status,
                )
            return QueryOutcome(
                ok=False,
                note="null mismatch",
                details=f"{lhs_name}={lhs_result} {rhs_name}={rhs_result}",
                lhs_status=lhs_status,
                rhs_status=rhs_status,
            )
        lhs_ts_ms = _to_ms(lhs_result[0])
        rhs_ts_ms = _to_ms(rhs_result[0])
        lhs_v = _parse_value(lhs_result[1])
        rhs_v = _parse_value(rhs_result[1])
        if lhs_ts_ms != rhs_ts_ms or not _float_equal(lhs_v, rhs_v, rel_tol, abs_tol):
            return QueryOutcome(
                ok=False,
                note="scalar mismatch",
                details=f"{lhs_name}=({lhs_ts_ms},{lhs_v}) {rhs_name}=({rhs_ts_ms},{rhs_v})",
                lhs_status=lhs_status,
                rhs_status=rhs_status,
            )
        return QueryOutcome(
            ok=True,
            note="match",
            details=None,
            lhs_status=lhs_status,
            rhs_status=rhs_status,
        )

    if lhs_type not in {"matrix", "vector"}:
        return QueryOutcome(
            ok=False,
            note="unsupported resultType",
            details=f"resultType={lhs_type}",
            lhs_status=lhs_status,
            rhs_status=rhs_status,
        )

    @dataclasses.dataclass(frozen=True)
    class Series:
        labels: tuple[tuple[str, str], ...]
        samples: tuple[tuple[int, float], ...]

    def parse_series(result: Any) -> list[Series]:
        out: list[Series] = []
        if result is None:
            return out
        for series in result:
            key = _series_key(series.get("metric", {}))
            if lhs_type == "matrix":
                raw_samples = series.get("values", [])
            else:
                raw_samples = [series.get("value")]
            parsed: list[tuple[int, float]] = []
            for s in raw_samples:
                if not s:
                    continue
                parsed.append((_to_ms(s[0]), _parse_value(s[1])))
            out.append(Series(labels=key, samples=tuple(parsed)))
        return out

    lhs_series = parse_series(lhs_result)
    rhs_series = parse_series(rhs_result)

    lhs_dups = find_dups(lhs_series)
    rhs_dups = find_dups(rhs_series)
    if lhs_dups or rhs_dups:
        details: list[str] = []
        if lhs_dups:
            details.append(f"{lhs_name} duplicates: {len(lhs_dups)}")
            details.extend(render_dups(lhs_dups))
        if rhs_dups:
            details.append(f"{rhs_name} duplicates: {len(rhs_dups)}")
            details.extend(render_dups(rhs_dups))
        return QueryOutcome(
            ok=False,
            note="duplicate labelsets",
            details="\n".join(details),
            lhs_status=lhs_status,
            rhs_status=rhs_status,
        )

    lhs_by_key = {s.labels: s.samples for s in lhs_series}
    rhs_by_key = {s.labels: s.samples for s in rhs_series}

    if set(lhs_by_key.keys()) == set(rhs_by_key.keys()):
        for k in lhs_by_key:
            l_samples = lhs_by_key[k]
            r_samples = rhs_by_key[k]
            if len(l_samples) != len(r_samples):
                return QueryOutcome(
                    ok=False,
                    note="sample count mismatch",
                    details=(
                        f"series={dict(k)} {lhs_name}={len(l_samples)} {rhs_name}={len(r_samples)}"
                    ),
                    lhs_status=lhs_status,
                    rhs_status=rhs_status,
                )
            for (lt, lv), (rt, rv) in zip(l_samples, r_samples, strict=True):
                if lt != rt or not _float_equal(lv, rv, rel_tol, abs_tol):
                    return QueryOutcome(
                        ok=False,
                        note="value mismatch",
                        details=f"series={dict(k)} ts={lt} {lhs_name}={lv} {rhs_name}={rv}",
                        lhs_status=lhs_status,
                        rhs_status=rhs_status,
                    )
        return QueryOutcome(
            ok=True,
            note="match",
            details=None,
            lhs_status=lhs_status,
            rhs_status=rhs_status,
        )

    # Relaxed: ignore label mismatches, compare multiset of sample sequences.
    def samples_equal(
        l_samples: tuple[tuple[int, float], ...],
        r_samples: tuple[tuple[int, float], ...],
    ) -> bool:
        if len(l_samples) != len(r_samples):
            return False
        for (lt, lv), (rt, rv) in zip(l_samples, r_samples, strict=True):
            if lt != rt or not _float_equal(lv, rv, rel_tol, abs_tol):
                return False
        return True

    def multiset_samples_match(lhs_series: list[Series], rhs_series: list[Series]) -> bool:
        if len(lhs_series) != len(rhs_series):
            return False
        if not lhs_series:
            return True

        rhs_count = len(rhs_series)
        adj: list[list[int]] = []
        for ls in lhs_series:
            candidates: list[int] = []
            for j, rs in enumerate(rhs_series):
                if samples_equal(ls.samples, rs.samples):
                    candidates.append(j)
            adj.append(candidates)

        match_to: list[int] = [-1] * rhs_count

        def dfs(i: int, seen: list[bool]) -> bool:
            for j in adj[i]:
                if seen[j]:
                    continue
                seen[j] = True
                if match_to[j] == -1 or dfs(match_to[j], seen):
                    match_to[j] = i
                    return True
            return False

        order = sorted(range(len(lhs_series)), key=lambda i: len(adj[i]))
        for i in order:
            seen = [False] * rhs_count
            if not dfs(i, seen):
                return False
        return True

    if multiset_samples_match(lhs_series, rhs_series):
        return QueryOutcome(
            ok=True,
            note="match (labels differ)",
            details=f"series_count {lhs_name}={len(lhs_series)} {rhs_name}={len(rhs_series)}",
            lhs_status=lhs_status,
            rhs_status=rhs_status,
        )

    lhs_only = set(lhs_by_key.keys()) - set(rhs_by_key.keys())
    rhs_only = set(rhs_by_key.keys()) - set(lhs_by_key.keys())
    details = [
        f"series keys differ: {lhs_name}={len(lhs_series)} {rhs_name}={len(rhs_series)}",
        f"{lhs_name}_only (first 3):",
        *[f"  - {dict(k)}" for k in list(lhs_only)[:3]],
        f"{rhs_name}_only (first 3):",
        *[f"  - {dict(k)}" for k in list(rhs_only)[:3]],
    ]

    # Heuristic: if both sides align after dropping __name__, show the first value mismatch.
    def drop_name(k: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
        return tuple((kk, vv) for kk, vv in k if kk != "__name__")

    lhs_reduced = {drop_name(s.labels): s.samples for s in lhs_series}
    rhs_reduced = {drop_name(s.labels): s.samples for s in rhs_series}
    if set(lhs_reduced.keys()) == set(rhs_reduced.keys()) and len(lhs_reduced) == len(lhs_series):
        for k in lhs_reduced:
            l_samples = lhs_reduced[k]
            r_samples = rhs_reduced[k]
            for (lt, lv), (rt, rv) in zip(l_samples, r_samples, strict=False):
                if lt != rt or not _float_equal(lv, rv, rel_tol, abs_tol):
                    details.append("")
                    details.append("first value mismatch (after dropping __name__):")
                    details.append(f"  labels={dict(k)}")
                    details.append(f"  ts={lt} {lhs_name}={lv} {rhs_name}={rv}")
                    break
            else:
                continue
            break

    def render_warnings(ws: Any) -> list[str]:
        if not ws:
            return []
        if isinstance(ws, list):
            return [f"  - {w}" for w in ws[:5]]
        return [f"  - {ws}"]

    if lhs_warnings or rhs_warnings:
        details.append("")
        if lhs_warnings:
            details.append(f"{lhs_name} warnings:")
            details.extend(render_warnings(lhs_warnings))
        if rhs_warnings:
            details.append(f"{rhs_name} warnings:")
            details.extend(render_warnings(rhs_warnings))

    return QueryOutcome(
        ok=False,
        note="label/value set mismatch",
        details="\n".join(details),
        lhs_status=lhs_status,
        rhs_status=rhs_status,
    )


def find_dups(series: list[Any]) -> list[Any]:
    seen: set[Any] = set()
    dups: list[Any] = []
    for s in series:
        if s.labels in seen:
            dups.append(s)
        seen.add(s.labels)
    return dups


def render_dups(dups: list[Any]) -> list[str]:
    out: list[str] = []
    for d in dups[:5]:
        out.append(f"  - labels={dict(d.labels)}")
    if len(dups) > 5:
        out.append(f"  ... ({len(dups) - 5} more)")
    return out


def build_query_cases(time_range: TimeRange, run_id: str) -> list[QueryCase]:
    end_s = time_range.end_s_inclusive
    start_2d = max(time_range.start_s, end_s - 2 * 86400)
    start_short = max(time_range.start_s, end_s - 6 * 3600)
    step_short = max(1, time_range.step_ms // 1000)
    step_long = 3600
    t_instant = end_s - 3600

    r = f'{RUN_LABEL_KEY}="{run_id}"'
    return [
        QueryCase(
            name="instant_gauge", kind="instant", query=f"pairv_gauge_00{{{r}}}", time_s=t_instant
        ),
        QueryCase(
            name="instant_counter",
            kind="instant",
            query=f"pairv_counter_00{{{r}}}",
            time_s=t_instant,
        ),
        QueryCase(
            name="range_gauge_raw_6h",
            kind="range",
            query=f"pairv_gauge_00{{{r}}}",
            start_s=start_short,
            end_s=end_s,
            step_s=step_short,
        ),
        QueryCase(
            name="range_gauge_raw_2d (remote_read splitting check)",
            kind="range",
            query=f"pairv_gauge_00{{{r}}}",
            start_s=start_2d,
            end_s=end_s,
            step_s=step_short,
        ),
        QueryCase(
            name="range_counter_raw_6h",
            kind="range",
            query=f"pairv_counter_00{{{r}}}",
            start_s=start_short,
            end_s=end_s,
            step_s=step_short,
        ),
        QueryCase(
            name="sum_gauge",
            kind="range",
            query=f"sum(pairv_gauge_00{{{r}}})",
            start_s=start_short,
            end_s=end_s,
            step_s=step_short,
        ),
        QueryCase(
            name="avg_over_time_gauge",
            kind="range",
            query=f"avg_over_time(pairv_gauge_00{{{r}}}[1h])",
            start_s=start_short,
            end_s=end_s,
            step_s=step_short,
        ),
        QueryCase(
            name="rate_counter",
            kind="range",
            query=f"rate(pairv_counter_00{{{r}}}[1h])",
            start_s=start_short,
            end_s=end_s,
            step_s=step_short,
        ),
        QueryCase(
            name="increase_counter",
            kind="range",
            query=f"increase(pairv_counter_00{{{r}}}[6h])",
            start_s=start_short,
            end_s=end_s,
            step_s=step_short,
        ),
        QueryCase(
            name="binary_add_gauges",
            kind="range",
            query=f"pairv_gauge_00{{{r}}} + pairv_gauge_01{{{r}}}",
            start_s=start_short,
            end_s=end_s,
            step_s=step_short,
        ),
        QueryCase(
            name="count_by_metric_name",
            kind="range",
            query=(f'count by(__name__)({{__name__=~"pairv_(gauge|counter)_0[0-9]",{r}}})'),
            start_s=start_short,
            end_s=end_s,
            step_s=step_long,
        ),
    ]


def _format_uv_run_cmd(argv: list[str]) -> str:
    lines: list[str] = []
    for i, a in enumerate(argv):
        if i == 0:
            lines.append(a)
        else:
            lines.append(f"  {a}")
    return " \\\n".join(lines)


def write_report(
    report_path: Path,
    now: dt.datetime,
    greptime: str,
    db: str,
    physical_table: str,
    time_range: TimeRange,
    run_id: str,
    comparisons: list[Comparison],
    reproduce_cmd: str,
) -> None:
    lines: list[str] = []
    lines.append("# PromQL Pair-Validation Report")
    lines.append("")
    lines.append(f"- Generated at: `{now.astimezone(dt.UTC).isoformat()}`")
    lines.append(f'- Run label: `{RUN_LABEL_KEY}="{run_id}"`')
    lines.append(f"- GreptimeDB: `{greptime}` (db=`{db}`, physical_table=`{physical_table}`)")
    lines.append("")

    lines.append("## Engines")
    lines.append("")
    for comp in comparisons:
        lines.append(f"- {comp.lhs_name}: `{comp.lhs_url}` ({comp.lhs_note})")
    lines.append("")

    lines.append("## Synthetic data")
    lines.append("")
    lines.append(
        f"- Range: `{time_range.start_ms}` .. `{time_range.end_ms_exclusive}` (ms, end exclusive)"
    )
    lines.append(f"- Step: `{time_range.step_ms}` ms")
    lines.append("")

    lines.append("## Query results")
    lines.append("")
    for comp in comparisons:
        mismatches = [(c, o) for c, o in comp.results if not o.ok]
        lines.append(f"### {comp.lhs_name} vs GreptimeDB")
        lines.append("")
        lines.append("| Name | Kind | Status | Note |")
        lines.append("|---|---|---|---|")
        for case, outcome in comp.results:
            status = "OK" if outcome.ok else "MISMATCH"
            lines.append(f"| `{case.name}` | `{case.kind}` | **{status}** | {outcome.note} |")
        lines.append("")
        lines.append(f"#### Abnormal findings ({comp.lhs_name} vs GreptimeDB)")
        lines.append("")
        if not mismatches:
            lines.append("None observed in the executed query set.")
            lines.append("")
            continue
        for case, outcome in mismatches:
            lines.append(f"##### {case.name}")
            lines.append("")
            lines.append(f"- Query: `{case.query}`")
            lines.append(f"- {comp.lhs_name} status: `{outcome.lhs_status}`")
            lines.append(f"- GreptimeDB status: `{outcome.rhs_status}`")
            if outcome.details:
                lines.append("")
                lines.append("```text")
                lines.append(outcome.details)
                lines.append("```")
            lines.append("")

    lines.append("## Reproduce")
    lines.append("")
    lines.append("```bash")
    lines.append("# Start/ensure GreptimeDB is reachable at the URL below.")
    lines.append(f"#   {greptime}")
    lines.append("")

    want_prom = any(c.lhs_name.lower() == "prometheus" for c in comparisons)
    want_vm = any(c.lhs_name.lower() == "victoriametrics" for c in comparisons)

    if want_prom:
        lines.append("# Start Prometheus (compute proxy)")
        lines.append("docker compose up -d prometheus-proxy")
        lines.append("")
    if want_vm:
        lines.append("# Start VictoriaMetrics")
        lines.append("docker compose up -d victoriametrics")
        lines.append("")

    lines.append("# Run")
    lines.append(reproduce_cmd)
    lines.append("```")
    lines.append("")

    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(args: argparse.Namespace) -> int:
    now = dt.datetime.now(dt.UTC)
    run_id = args.run_id or default_run_id(now)

    if (args.start_ms is None) != (args.end_ms_exclusive is None):
        raise ValueError("--start-ms and --end-ms-exclusive must be provided together")

    if args.start_ms is not None and args.end_ms_exclusive is not None:
        time_range = compute_time_range_from_bounds(
            start_ms=args.start_ms,
            end_ms_exclusive=args.end_ms_exclusive,
            step_s=args.step_seconds,
        )
    else:
        time_range = compute_time_range(now, days=args.days, step_s=args.step_seconds)

    references: list[str] = args.reference or ["prometheus"]
    ingest_to_victoria = "victoriametrics" in references

    session = requests.Session()
    # Avoid picking up local proxy env vars (http_proxy/https_proxy) which may break localhost calls.
    session.trust_env = False

    if not args.skip_ingest:
        greptime_sql(
            session,
            args.greptime_url,
            f"create database if not exists {args.db}",
            timeout_s=args.timeout_seconds,
        )
        ingest_synthetic_data(
            session=session,
            greptime=args.greptime_url,
            db=args.db,
            physical_table=args.physical_table,
            victoria=args.vm_url if ingest_to_victoria else None,
            time_range=time_range,
            metric_count=args.metric_count,
            series_per_metric=args.series_per_metric,
            run_id=run_id,
            batch_series=args.batch_series,
            timeout_s=args.timeout_seconds,
        )

        if ingest_to_victoria:
            metric = "pairv_gauge_00" if args.metric_count // 2 > 0 else "pairv_counter_00"
            t_probe = max(time_range.start_s, time_range.end_s_inclusive - 3600)
            q_probe = f'{metric}{{{RUN_LABEL_KEY}="{run_id}"}}'
            wait_query_nonempty(
                session,
                args.vm_url,
                query=q_probe,
                time_s=t_probe,
                timeout_s=args.timeout_seconds,
            )

    if args.skip_compare:
        return 0

    cases = build_query_cases(time_range, run_id)
    comparisons: list[Comparison] = []
    for ref in references:
        if ref == "prometheus":
            lhs_name = "Prometheus"
            lhs_url = args.prom_url
            lhs_note = "remote_read from GreptimeDB"
        elif ref == "victoriametrics":
            lhs_name = "VictoriaMetrics"
            lhs_url = args.vm_url
            lhs_note = "stores synthetic data via remote_write"
        else:
            raise ValueError(f"unknown reference engine: {ref}")

        results: list[tuple[QueryCase, QueryOutcome]] = []
        for case in cases:
            lhs = fetch_prometheus_query(session, lhs_url, case, timeout_s=args.timeout_seconds)
            rhs = fetch_greptime_query(
                session,
                args.greptime_url,
                args.db,
                case,
                timeout_s=args.timeout_seconds,
            )
            outcome = compare_prom_responses(
                lhs,
                rhs,
                lhs_name=lhs_name,
                rhs_name="GreptimeDB",
                rel_tol=args.rel_tol,
                abs_tol=args.abs_tol,
            )
            results.append((case, outcome))
            print(f"[{lhs_name}:{case.name}] {outcome.note}")

        comparisons.append(
            Comparison(lhs_name=lhs_name, lhs_url=lhs_url, lhs_note=lhs_note, results=results)
        )

    report_path = Path(args.report).expanduser().resolve()

    reproduce_args: list[str] = [
        "uv",
        "run",
        "tsdb-pair-compare",
        "run",
        "--greptime-url",
        args.greptime_url,
        "--prom-url",
        args.prom_url,
        "--vm-url",
        args.vm_url,
        "--db",
        args.db,
        "--physical-table",
        args.physical_table,
        "--step-seconds",
        str(args.step_seconds),
        "--metric-count",
        str(args.metric_count),
        "--series-per-metric",
        str(args.series_per_metric),
        "--batch-series",
        str(args.batch_series),
        "--timeout-seconds",
        str(args.timeout_seconds),
        "--rel-tol",
        str(args.rel_tol),
        "--abs-tol",
        str(args.abs_tol),
        "--run-id",
        run_id,
        "--start-ms",
        str(time_range.start_ms),
        "--end-ms-exclusive",
        str(time_range.end_ms_exclusive),
        "--report",
        str(report_path),
    ]
    for ref in references:
        reproduce_args.extend(["--reference", ref])

    write_report(
        report_path=report_path,
        now=now,
        greptime=args.greptime_url,
        db=args.db,
        physical_table=args.physical_table,
        time_range=time_range,
        run_id=run_id,
        comparisons=comparisons,
        reproduce_cmd=_format_uv_run_cmd(reproduce_args),
    )

    print(f"Wrote report: {report_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tsdb-pair-compare")
    sub = parser.add_subparsers(dest="cmd")

    run_p = sub.add_parser(
        "run",
        help="Generate synthetic data, ingest, query engines and compare results",
    )
    # Prefer IPv4 defaults to avoid localhost resolving to ::1 on some hosts.
    run_p.add_argument("--greptime-url", default="http://127.0.0.1:4000")
    run_p.add_argument("--prom-url", default="http://127.0.0.1:19090")
    run_p.add_argument("--vm-url", default="http://127.0.0.1:8429")
    run_p.add_argument(
        "--reference",
        action="append",
        choices=["prometheus", "victoriametrics"],
        default=None,
        help=("Reference engine(s) to compare with GreptimeDB (repeatable). Default: prometheus."),
    )
    run_p.add_argument("--db", default=DEFAULT_DB)
    run_p.add_argument("--physical-table", default=DEFAULT_PHYSICAL_TABLE)

    run_p.add_argument(
        "--days",
        type=int,
        default=7,
        help="Synthetic data range length when --start-ms/--end-ms-exclusive are not set",
    )
    run_p.add_argument("--start-ms", type=int, default=None)
    run_p.add_argument("--end-ms-exclusive", type=int, default=None)

    run_p.add_argument("--step-seconds", type=int, default=300)
    run_p.add_argument("--metric-count", type=int, default=100)
    run_p.add_argument("--series-per-metric", type=int, default=3)
    run_p.add_argument("--batch-series", type=int, default=25)
    run_p.add_argument("--timeout-seconds", type=float, default=30.0)
    run_p.add_argument("--rel-tol", type=float, default=1e-6)
    run_p.add_argument("--abs-tol", type=float, default=1e-12)
    run_p.add_argument("--skip-ingest", action="store_true")
    run_p.add_argument("--skip-compare", action="store_true")
    run_p.add_argument("--run-id", default=None)
    run_p.add_argument("--report", default=str(Path.cwd() / "pair-validation-report.md"))
    run_p.set_defaults(func=run)

    parser.set_defaults(cmd="run", func=run)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    # Allow invoking without subcommand.
    if getattr(args, "cmd", None) != "run":
        raise ValueError(f"unknown command: {args.cmd}")

    return int(args.func(args))
