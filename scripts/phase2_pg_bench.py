"""PostgreSQL 16 Kaggle CPU benchmark suite for Phase 2 (Round 2).

Runs fair, isolated PostgreSQL 16 benchmarks comparing baseline ``247db09``
against the current Phase 2 HEAD across five reproducible experiments:

1. ``ab-core`` / ``run-cell`` / ``compare``: 3 alternating A/B pairs on fresh
   PostgreSQL databases cloned from immutable template snapshots.
2. ``explain``: ``EXPLAIN (ANALYZE, BUFFERS)`` verification of the gallery
   candidate fingerprint query after ``VACUUM ANALYZE``.
3. ``bulkhead``: Mixed workload (8 POST + 4 GET) comparing bulkhead off vs on,
   reporting HTTP-201-only POST latencies, 201 goodput, and 503 rejection rate.
4. ``small-pool``: Constrained connection pool (``pool_size=2, max_overflow=0``)
   under mixed load (6 POST + 4 GET) plus lazy-embedder verification for GET.
5. ``security``: Device key authentication + per-device rate limiting under a
   concurrent spam flood alongside a legitimate reader and valid kiosk.
6. ``summarize``: Generates a Vietnamese Markdown report snippet matching
   ``docs/phase2-benchmark.md`` formatting conventions.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import math
import os
import platform
import re
import subprocess
import time
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit, urlunsplit

import httpx
import numpy as np

from scripts import benchmark as bench

BASE_SHA = "247db09d98f4cedcc9ad22fdbd112ba328324aa9"
ROOT = Path(__file__).resolve().parents[1]
USER_EMAIL = "user.sample@example.test"
ADMIN_EMAIL = "admin.sample@example.test"
SEED = 23020023
THREAD_VARS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_WAIT_POLICY")

FIXTURE_NAMES = ("single", "history", "pure", "mixed")
SCENARIO_DEFAULT_FIXTURE = {"E1": "single", "E2": "history"}
AB_CORE_MATRIX: tuple[tuple[str, str, int], ...] = (
    ("E1", "single", 1),
    ("E1", "single", 2),
    ("E1", "single", 4),
    ("E1", "single", 8),
    ("E2", "history", 1),
    ("E2", "history", 2),
    ("E2", "history", 4),
    ("E2", "history", 8),
    ("E3", "pure", 1),
    ("E3", "pure", 4),
    ("E3", "mixed", 1),
    ("E3", "mixed", 4),
)

GALLERY_FINGERPRINT_SQL = (
    "SELECT count(id), coalesce(max(id), 0), coalesce(sum(id), 0), max(created_at) "
    "FROM face_profiles "
    "WHERE model_name = %s AND embedding_dim = %s"
)

_DB_IDENTIFIER_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,62}$")
_SCAN_RE = re.compile(
    r"(?P<scan>Index Only Scan|Index Scan|Bitmap Heap Scan|Bitmap Index Scan|"
    r"Parallel Seq Scan|Seq Scan)"
    r"(?:\s+using\s+(?P<index>[a-zA-Z0-9_]+))?"
    r"\s+on\s+(?P<table>[a-zA-Z0-9_\".]+)",
    re.IGNORECASE,
)
_HEAP_FETCHES_RE = re.compile(r"Heap Fetches:\s*(\d+)", re.IGNORECASE)
_BUFFERS_RE = re.compile(r"Buffers:\s*shared\s+([^\n]+)", re.IGNORECASE)
_PLANNING_MS_RE = re.compile(r"Planning Time:\s*([0-9.]+)\s*ms", re.IGNORECASE)
_EXECUTION_MS_RE = re.compile(r"Execution Time:\s*([0-9.]+)\s*ms", re.IGNORECASE)
_ACTUAL_ROWS_RE = re.compile(r"actual time=[0-9.]+\.\.[0-9.]+\s+rows=(\d+)\s+loops=(\d+)")

_BASE_POOL_BOOTSTRAP = """\
import os
import sqlalchemy
import uvicorn

_orig_create_engine = sqlalchemy.create_engine


def _wrapped_create_engine(url, *args, **kwargs):
    if str(url).startswith("postgresql"):
        kwargs.setdefault("pool_size", int(os.environ["DB_POOL_SIZE"]))
        kwargs.setdefault("max_overflow", int(os.environ["DB_MAX_OVERFLOW"]))
        kwargs.setdefault("pool_timeout", int(os.environ["DB_POOL_TIMEOUT_SECONDS"]))
    return _orig_create_engine(url, *args, **kwargs)


sqlalchemy.create_engine = _wrapped_create_engine
uvicorn.run(
    "app.main:app",
    host="127.0.0.1",
    port=int(os.environ["BENCH_PORT"]),
    workers=1,
    log_level="warning",
)
"""

_MACHINE_PROBE_SCRIPT = """\
import hashlib
import json
import os
import platform
from importlib.metadata import version
from pathlib import Path

import onnxruntime

model = os.environ.get("EMBEDDING_MODEL", "buffalo_s")
mdir = Path.home() / ".insightface" / "models" / model
files = {
    p.name: hashlib.file_digest(p.open("rb"), "sha256").hexdigest()
    for p in sorted(mdir.glob("*.onnx"))
}


def _read_linux(path_str: str) -> str | None:
    p = Path(path_str)
    return p.read_text(encoding="utf-8").strip() if p.exists() else None


cpuinfo = _read_linux("/proc/cpuinfo") or ""
meminfo = _read_linux("/proc/meminfo") or ""
cpu_model = next(
    (line.split(":", 1)[1].strip() for line in cpuinfo.splitlines() if "model name" in line),
    platform.processor(),
)
ram_total = next(
    (line.split(":", 1)[1].strip() for line in meminfo.splitlines() if line.startswith("MemTotal")),
    None,
)
pkgs = ("numpy", "insightface", "onnxruntime", "uvicorn", "psycopg", "sqlalchemy")
print(
    json.dumps(
        {
            "python": platform.python_version(),
            "packages": {k: version(k) for k in pkgs},
            "model_sha256": files,
            "cpu": cpu_model,
            "cpu_count": os.cpu_count(),
            "affinity": (
                sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None
            ),
            "quota": _read_linux("/sys/fs/cgroup/cpu.max"),
            "ram": ram_total,
            "available_providers": onnxruntime.get_available_providers(),
        }
    )
)
"""

_LAZY_EMBEDDER_PROBE_SCRIPT = """\
import json
import os
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api import deps
from app.main import create_app

calls = 0


def _spy_embedder():
    global calls
    calls += 1

    class _Dummy:
        model_name = "buffalo_s"

        def embed(self, _data):
            raise RuntimeError("unused")

    return _Dummy()


orig_get_embedder = deps.get_embedder
app = create_app()
app.dependency_overrides[orig_get_embedder] = _spy_embedder
with patch.object(deps, "get_embedder", side_effect=_spy_embedder):
    with TestClient(app) as client:
        login_resp = client.post(
            "/api/v1/auth/login",
            data={
                "username": os.environ["BENCH_USER_EMAIL"],
                "password": os.environ["SEED_USER_PASSWORD"],
            },
        )
        token = login_resp.json()["access_token"]
        resp = client.get(
            "/api/v1/checkins?limit=50",
            headers={"Authorization": f"Bearer {token}"},
        )

print(
    json.dumps(
        {
            "status": resp.status_code,
            "get_embedder_calls": calls,
            "embedder_initialized_on_get": calls > 0,
        }
    )
)
"""


@dataclass(frozen=True, slots=True)
class RequestSample:
    """Single measured HTTP request outcome."""

    latency_ms: float
    status: int | str
    body_ok: bool
    record_id: int | None = None


@dataclass(frozen=True, slots=True)
class ExplainMetrics:
    """Parsed summary fields from PostgreSQL ``EXPLAIN (ANALYZE, BUFFERS)``."""

    scan_type: str | None
    index_name: str | None
    heap_fetches: int | None
    shared_hit_blocks: int | None
    shared_read_blocks: int | None
    planning_time_ms: float | None
    execution_time_ms: float | None
    actual_rows: int | None


# ---------------------------------------------------------------------------
# Pure statistical, parsing, and formatting helpers (unit-testable offline)
# ---------------------------------------------------------------------------


def nearest_rank_percentile(values: Sequence[float], percent: int | float) -> float | None:
    """Return the nearest-rank percentile matching ``docs/phase2-benchmark.md``."""
    if not values:
        return None
    if not 0 < percent <= 100:
        raise ValueError("percent must be in (0, 100]")
    ordered = sorted(float(v) for v in values)
    index = max(0, math.ceil(percent / 100 * len(ordered)) - 1)
    return ordered[index]


def summarize_series(values: Sequence[float]) -> dict[str, float | int | None]:
    """Return count, min, median, and max for a numeric series."""
    if not values:
        return {"count": 0, "min": None, "median": None, "max": None}
    floats = [float(v) for v in values]
    return {
        "count": len(floats),
        "min": min(floats),
        "median": float(median(floats)),
        "max": max(floats),
    }


def summarize_post_samples(
    samples: Sequence[RequestSample],
    elapsed_seconds: float,
) -> dict[str, object]:
    """Summarize POST /api/v1/checkins samples with strict HTTP-201-only latency isolation.

    Fast HTTP 503 bulkhead rejections are intentionally excluded from ``p50_201_ms``,
    ``p95_201_ms``, and ``p99_201_ms`` so load shedding never artificially lowers
    successful check-in latency.
    """
    total = len(samples)
    lat_201 = [s.latency_ms for s in samples if s.status == 201]
    lat_201_valid = [s.latency_ms for s in samples if s.status == 201 and s.body_ok]
    lat_503 = [s.latency_ms for s in samples if s.status == 503]
    count_201 = len(lat_201)
    count_201_valid = len(lat_201_valid)
    count_503 = len(lat_503)
    timeout_count = sum("Timeout" in str(s.status) for s in samples)
    other_errors = total - count_201_valid - count_503
    duration = max(elapsed_seconds, 1e-9)
    return {
        "total": total,
        "status_201_count": count_201,
        "status_201_valid_count": count_201_valid,
        "status_503_count": count_503,
        "timeout_count": timeout_count,
        "other_error_count": other_errors,
        "p50_201_ms": nearest_rank_percentile(lat_201, 50),
        "p95_201_ms": nearest_rank_percentile(lat_201, 95),
        "p99_201_ms": nearest_rank_percentile(lat_201, 99),
        "p95_503_ms": nearest_rank_percentile(lat_503, 95),
        "goodput_201_rps": count_201_valid / duration,
        "total_rps": total / duration,
        "rejection_503_rate_pct": (100.0 * count_503 / total) if total else 0.0,
        "statuses": dict(Counter(str(s.status) for s in samples)),
    }


def summarize_get_samples(
    samples: Sequence[RequestSample],
    elapsed_seconds: float,
) -> dict[str, object]:
    """Summarize GET /api/v1/checkins samples including 200-only and overall latency."""
    total = len(samples)
    all_lat = [s.latency_ms for s in samples]
    lat_200 = [s.latency_ms for s in samples if s.status == 200]
    valid_200 = sum(1 for s in samples if s.status == 200 and s.body_ok)
    timeout_count = sum("Timeout" in str(s.status) for s in samples)
    http_5xx_count = sum(isinstance(s.status, int) and s.status >= 500 for s in samples)
    duration = max(elapsed_seconds, 1e-9)
    return {
        "total": total,
        "status_200_count": len(lat_200),
        "valid_200_count": valid_200,
        "error_count": total - valid_200,
        "http_5xx_count": http_5xx_count,
        "timeout_count": timeout_count,
        "p50_ms": nearest_rank_percentile(all_lat, 50),
        "p95_ms": nearest_rank_percentile(all_lat, 95),
        "p99_ms": nearest_rank_percentile(all_lat, 99),
        "p50_200_ms": nearest_rank_percentile(lat_200, 50),
        "p95_200_ms": nearest_rank_percentile(lat_200, 95),
        "p99_200_ms": nearest_rank_percentile(lat_200, 99),
        "rps": total / duration,
        "goodput_200_rps": valid_200 / duration,
        "statuses": dict(Counter(str(s.status) for s in samples)),
    }


def summarize_security_actor(
    samples: Sequence[RequestSample],
    *,
    expected_status: int,
) -> dict[str, object]:
    """Summarize status distribution and latencies for one security benchmark actor."""
    total = len(samples)
    counts = Counter(s.status for s in samples)
    lat_all = [s.latency_ms for s in samples]
    lat_expected = [s.latency_ms for s in samples if s.status == expected_status]
    expected_count = counts.get(expected_status, 0)
    count_401 = counts.get(401, 0)
    count_429 = counts.get(429, 0)
    return {
        "total": total,
        "expected_status": expected_status,
        "expected_count": expected_count,
        "expected_rate_pct": (100.0 * expected_count / total) if total else 0.0,
        "status_200_count": counts.get(200, 0),
        "status_201_count": counts.get(201, 0),
        "status_401_count": count_401,
        "status_401_rate_pct": (100.0 * count_401 / total) if total else 0.0,
        "status_429_count": count_429,
        "status_429_rate_pct": (100.0 * count_429 / total) if total else 0.0,
        "p50_ms": nearest_rank_percentile(lat_all, 50),
        "p95_ms": nearest_rank_percentile(lat_all, 95),
        "p99_ms": nearest_rank_percentile(lat_all, 99),
        "p95_expected_ms": nearest_rank_percentile(lat_expected, 95),
        "statuses": dict(Counter(str(s.status) for s in samples)),
    }


def parse_explain_plan(plan_text: str) -> ExplainMetrics:
    """Parse scan type, index, heap fetches, buffers, and timing from EXPLAIN text."""
    scan_type: str | None = None
    index_name: str | None = None
    actual_rows: int | None = None

    for line in plan_text.splitlines():
        match = _SCAN_RE.search(line)
        if match is not None:
            scan_type = match.group("scan")
            index_name = match.group("index")
            rows_match = _ACTUAL_ROWS_RE.search(line)
            if rows_match is not None:
                actual_rows = int(rows_match.group(1))
            break

    heap_match = _HEAP_FETCHES_RE.search(plan_text)
    heap_fetches = int(heap_match.group(1)) if heap_match else None

    shared_hit: int | None = None
    shared_read: int | None = None
    # The first Buffers line belongs to the root plan node (cumulative total).
    buf_match = _BUFFERS_RE.search(plan_text)
    if buf_match is not None:
        segment = buf_match.group(1)
        hit_m = re.search(r"hit=(\d+)", segment)
        read_m = re.search(r"read=(\d+)", segment)
        shared_hit = int(hit_m.group(1)) if hit_m else 0
        shared_read = int(read_m.group(1)) if read_m else 0

    plan_match = _PLANNING_MS_RE.search(plan_text)
    exec_match = _EXECUTION_MS_RE.search(plan_text)

    return ExplainMetrics(
        scan_type=scan_type,
        index_name=index_name,
        heap_fetches=heap_fetches,
        shared_hit_blocks=shared_hit,
        shared_read_blocks=shared_read,
        planning_time_ms=float(plan_match.group(1)) if plan_match else None,
        execution_time_ms=float(exec_match.group(1)) if exec_match else None,
        actual_rows=actual_rows,
    )


def format_vn_float(value: float | None, decimals: int = 2) -> str:
    """Format a float in Vietnamese report style (`.` thousands, `,` decimal)."""
    if value is None or math.isnan(value):
        return "n/a"
    formatted = f"{value:,.{decimals}f}"
    return formatted.replace(",", "_").replace(".", ",").replace("_", ".")


def format_vn_int(value: int | float | None) -> str:
    """Format an integer in Vietnamese report style (`.` thousands separator)."""
    if value is None:
        return "n/a"
    return f"{int(round(value)):,}".replace(",", ".")


def format_vn_pct_change(before: float | None, after: float | None) -> str:
    """Format signed percentage change ``100 * (after - before) / before``."""
    if before is None or after is None or before == 0:
        return "n/a"
    pct = 100.0 * (after - before) / before
    sign = "+" if pct > 0 else ("−" if pct < 0 else "")
    return f"{sign}{format_vn_float(abs(pct), 2)}%"


def to_psycopg_url(url: str) -> str:
    """Convert SQLAlchemy PostgreSQL URL to a raw ``psycopg`` libpq URL."""
    if url.startswith("postgresql+psycopg://"):
        return "postgresql://" + url.removeprefix("postgresql+psycopg://")
    if url.startswith("postgresql+psycopg2://"):
        return "postgresql://" + url.removeprefix("postgresql+psycopg2://")
    if url.startswith("postgres://"):
        return "postgresql://" + url.removeprefix("postgres://")
    return url


def to_sqlalchemy_pg_url(url: str) -> str:
    """Normalize a PostgreSQL URL to use SQLAlchemy's ``postgresql+psycopg://`` driver."""
    raw = to_psycopg_url(url)
    if raw.startswith("postgresql://"):
        return "postgresql+psycopg://" + raw.removeprefix("postgresql://")
    return url


def validate_db_name(name: str) -> str:
    """Ensure a PostgreSQL database name is a safe identifier."""
    if not _DB_IDENTIFIER_RE.match(name):
        raise ValueError(f"Invalid PostgreSQL database identifier: {name!r}")
    return name


def replace_database_name(url: str, db_name: str) -> str:
    """Return a copy of ``url`` targeting ``db_name``."""
    safe_name = validate_db_name(db_name)
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{safe_name}", parts.query, parts.fragment))


def redact_url(url: str) -> str:
    """Hide password credentials in a database URL before logging or writing metadata."""
    parts = urlsplit(url)
    if parts.password is None:
        return url
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    port = f":{parts.port}" if parts.port else ""
    user = parts.username or ""
    netloc = f"{user}:***@{host}{port}" if user else f"{host}{port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def build_markdown_summary(
    *,
    ab_rows: Sequence[dict[str, str]] | None = None,
    explain_data: dict[str, object] | None = None,
    bulkhead_data: dict[str, object] | None = None,
    small_pool_data: dict[str, object] | None = None,
    security_data: dict[str, object] | None = None,
    metadata: dict[str, object] | None = None,
) -> str:
    """Generate a Vietnamese Markdown summary snippet matching ``docs/phase2-benchmark.md``."""
    lines: list[str] = ["# Tóm tắt kết quả Benchmark PostgreSQL 16 (Pha 2 · Đợt 2)", ""]

    if metadata:
        lines.extend(
            [
                "## Cấu hình môi trường đo",
                "",
                "| Hạng mục | Giá trị |",
                "|---|---|",
                f"| PostgreSQL | `{metadata.get('pg_version', 'n/a')}` |",
                (
                    f"| CPU | `{metadata.get('cpu', 'n/a')}` "
                    f"({metadata.get('cpu_count', 'n/a')} vCPU) |"
                ),
                f"| RAM | `{metadata.get('ram', 'n/a')}` |",
                f"| Bản gốc (A) | `{metadata.get('base_sha', 'n/a')}` |",
                f"| Bản Pha 2 (B) | `{metadata.get('phase2_sha', 'n/a')}` |",
                "",
            ]
        )

    if ab_rows:
        index = {(r["scenario"], r["fixture"], int(r["c"]), r["metric"]): r for r in ab_rows}

        def _val(sc: str, fx: str, c: int, metric: str) -> tuple[float | None, float | None]:
            row = index.get((sc, fx, c, metric))
            if row is None:
                return None, None
            return float(row["a_median"]), float(row["b_median"])

        lines.extend(
            [
                "## 1. Đối chứng A/B lõi trên PostgreSQL 16 (3 cặp luân phiên)",
                "",
                "| Kịch bản | Fixture | Số luồng | `p95` trước (ms) | `p95` sau (ms) "
                "| Thay đổi `p95` | `p99` trước → sau (ms) | Throughput trước → sau (req/s) "
                "| RAM Peak trước → sau (KiB) |",
                "|---|---|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        labels = {
            "E1": "POST /api/v1/checkins",
            "E2": "GET /api/v1/checkins",
            "E3": "POST /api/v1/checkins (1.000 hồ sơ)",
        }
        for sc, fx, c in AB_CORE_MATRIX:
            p95_a, p95_b = _val(sc, fx, c, "p95_ms")
            if p95_a is None:
                continue
            p99_a, p99_b = _val(sc, fx, c, "p99_ms")
            rps_a, rps_b = _val(sc, fx, c, "rps")
            rss_a, rss_b = _val(sc, fx, c, "rss_kib")
            lines.append(
                f"| {labels.get(sc, sc)} | `{fx}` | {c} "
                f"| {format_vn_float(p95_a)} | {format_vn_float(p95_b)} "
                f"| {format_vn_pct_change(p95_a, p95_b)} "
                f"| {format_vn_float(p99_a)} → {format_vn_float(p99_b)} "
                f"| {format_vn_float(rps_a)} → {format_vn_float(rps_b)} "
                f"| {format_vn_int(rss_a)} → {format_vn_int(rss_b)} |"
            )
        lines.append("")

    if explain_data:
        cases = explain_data.get("cases", [])
        if isinstance(cases, list) and cases:
            lines.extend(
                [
                    "## 2. Kiểm chứng `EXPLAIN (ANALYZE, BUFFERS)` trên PostgreSQL 16",
                    "",
                    "| Fixture | Phiên bản | Kiểu quét | Chỉ mục | Heap Fetches "
                    "| Shared Hit / Read | Execution Time (ms) |",
                    "|---|---|---|---|---:|---:|---:|",
                ]
            )
            for case in cases:
                if not isinstance(case, dict):
                    continue
                m = case.get("metrics", {})
                if not isinstance(m, dict):
                    continue
                hit = m.get("shared_hit_blocks")
                read = m.get("shared_read_blocks")
                buf_str = f"{format_vn_int(hit)} / {format_vn_int(read)}"
                lines.append(
                    f"| `{case.get('fixture')}` | `{case.get('arm')}` "
                    f"| `{m.get('scan_type') or 'n/a'}` "
                    f"| `{m.get('index_name') or '—'}` "
                    f"| {format_vn_int(m.get('heap_fetches'))} "
                    f"| {buf_str} "
                    f"| {format_vn_float(m.get('execution_time_ms'), 3)} |"
                )
            lines.append("")

    if bulkhead_data:
        modes = bulkhead_data.get("modes", {})
        if isinstance(modes, dict) and modes:
            lines.extend(
                [
                    "## 3. Tải hỗn hợp & Bulkhead (`V01b`: 8 POST + 4 GET)",
                    "",
                    "Lưu ý: `p95`/`p99` của `POST /api/v1/checkins` chỉ tính trên các phản hồi "
                    "**HTTP 201 thành công**, tách biệt hoàn toàn với các lượt từ chối nhanh "
                    "`HTTP 503`.",
                    "",
                    "| Chế độ | `GET` p95 (ms) | `GET` p99 (ms) | `POST` 201-only p95 (ms) "
                    "| `POST` 201-only p99 (ms) | `POST` 201 Goodput (req/s) | Tỷ lệ `HTTP 503` |",
                    "|---|---:|---:|---:|---:|---:|---:|",
                ]
            )
            for mode_name, payload in modes.items():
                if not isinstance(payload, dict):
                    continue
                g = payload.get("get", {})
                p = payload.get("post", {})
                if not isinstance(g, dict) or not isinstance(p, dict):
                    continue
                lines.append(
                    f"| `{mode_name}` "
                    f"| {format_vn_float(g.get('p95_ms'))} "
                    f"| {format_vn_float(g.get('p99_ms'))} "
                    f"| {format_vn_float(p.get('p95_201_ms'))} "
                    f"| {format_vn_float(p.get('p99_201_ms'))} "
                    f"| {format_vn_float(p.get('goodput_201_rps'))} "
                    f"| {format_vn_float(p.get('rejection_503_rate_pct'))}% |"
                )
            lines.append("")

    if small_pool_data:
        arms = small_pool_data.get("arms", {})
        if isinstance(arms, dict) and arms:
            lines.extend(
                [
                    "## 4. Tách phiên DB & Pool nhỏ (`V05`: `DB_POOL_SIZE=2, DB_MAX_OVERFLOW=0`)",
                    "",
                    "| Phiên bản | `GET` p95 (ms) | `GET` p99 (ms) | Lỗi `GET` / Pool Timeout "
                    "| `POST` 201 p95 (ms) | `GET` có nạp InsightFace? |",
                    "|---|---:|---:|---:|---:|---|",
                ]
            )
            for arm_name, payload in arms.items():
                if not isinstance(payload, dict):
                    continue
                g = payload.get("get", {})
                p = payload.get("post", {})
                lazy = payload.get("lazy_embedder", {})
                if not isinstance(g, dict) or not isinstance(p, dict):
                    continue
                initialized = (
                    lazy.get("embedder_initialized_on_get") if isinstance(lazy, dict) else None
                )
                lazy_label = (
                    "Không (0 lần)"
                    if initialized is False
                    else ("Có" if initialized is True else "n/a")
                )
                lines.append(
                    f"| `{arm_name}` "
                    f"| {format_vn_float(g.get('p95_ms'))} "
                    f"| {format_vn_float(g.get('p99_ms'))} "
                    f"| {format_vn_int(g.get('error_count'))} "
                    f"| {format_vn_float(p.get('p95_201_ms'))} "
                    f"| {lazy_label} |"
                )
            lines.append("")

    if security_data:
        actors = security_data.get("actors", {})
        if isinstance(actors, dict) and actors:
            lines.extend(
                [
                    "## 5. Xác thực thiết bị & Giới hạn tốc độ (`V04`)",
                    "",
                    "| Tác nhân | Tổng request | Mã HTTP thực tế | Tỷ lệ `401` | Tỷ lệ `429` "
                    "| `p95` (ms) |",
                    "|---|---:|---|---:|---:|---:|",
                ]
            )
            for actor_name, stats in actors.items():
                if not isinstance(stats, dict):
                    continue
                statuses = stats.get("statuses", {})
                status_str = (
                    ", ".join(f"{k}:{v}" for k, v in sorted(statuses.items()))
                    if isinstance(statuses, dict)
                    else "n/a"
                )
                lines.append(
                    f"| `{actor_name}` "
                    f"| {format_vn_int(stats.get('total'))} "
                    f"| `{status_str}` "
                    f"| {format_vn_float(stats.get('status_401_rate_pct'))}% "
                    f"| {format_vn_float(stats.get('status_429_rate_pct'))}% "
                    f"| {format_vn_float(stats.get('p95_ms'))} |"
                )
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------------------
# PostgreSQL database management helpers
# ---------------------------------------------------------------------------


def _import_psycopg():
    import psycopg
    from psycopg import sql

    return psycopg, sql


def pg_server_version(admin_url: str) -> str:
    psycopg, _ = _import_psycopg()
    with psycopg.connect(to_psycopg_url(admin_url)) as conn:
        row = conn.execute("SELECT version()").fetchone()
    return str(row[0]) if row else "unknown"


def _terminate_connections(conn, db_name: str) -> None:
    conn.execute(
        "SELECT pg_terminate_backend(pid) "
        "FROM pg_stat_activity "
        "WHERE datname = %s AND pid <> pg_backend_pid()",
        (db_name,),
    )


def drop_database(admin_url: str, db_name: str) -> None:
    safe_name = validate_db_name(db_name)
    psycopg, sql = _import_psycopg()
    with psycopg.connect(to_psycopg_url(admin_url), autocommit=True) as conn:
        _terminate_connections(conn, safe_name)
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(safe_name)))


def create_empty_database(admin_url: str, db_name: str) -> None:
    safe_name = validate_db_name(db_name)
    psycopg, sql = _import_psycopg()
    with psycopg.connect(to_psycopg_url(admin_url), autocommit=True) as conn:
        _terminate_connections(conn, safe_name)
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(safe_name)))
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(safe_name)))


def create_database_from_template(admin_url: str, new_db: str, template_db: str) -> None:
    safe_new = validate_db_name(new_db)
    safe_tpl = validate_db_name(template_db)
    psycopg, sql = _import_psycopg()
    with psycopg.connect(to_psycopg_url(admin_url), autocommit=True) as conn:
        _terminate_connections(conn, safe_new)
        _terminate_connections(conn, safe_tpl)
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(safe_new)))
        conn.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                sql.Identifier(safe_new),
                sql.Identifier(safe_tpl),
            )
        )


def vacuum_analyze(db_url: str, table: str | None = None) -> None:
    psycopg, sql = _import_psycopg()
    with psycopg.connect(to_psycopg_url(db_url), autocommit=True) as conn:
        if table:
            validate_db_name(table)
            conn.execute(sql.SQL("VACUUM ANALYZE {}").format(sql.Identifier(table)))
        else:
            conn.execute("VACUUM ANALYZE")


# ---------------------------------------------------------------------------
# Process, environment, and hardware inspection helpers
# ---------------------------------------------------------------------------


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def git_sha(repo: Path) -> str:
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()


def save_json(path: Path, data: object, *, overwrite: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "w" if overwrite else "x"
    with path.open(mode, encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, allow_nan=False)
        stream.write("\n")


def write_samples_csv(path: Path, samples: Sequence[RequestSample]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("latency_ms", "status", "body_ok", "record_id"))
        for s in samples:
            writer.writerow((f"{s.latency_ms:.4f}", s.status, s.body_ok, s.record_id))


def server_env(db_url: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        **os.environ,
        "DATABASE_URL": to_sqlalchemy_pg_url(db_url),
        "CUDA_VISIBLE_DEVICES": "",
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "REQUIRE_DEVICE_KEY": "false",
        "RATE_LIMIT_ENABLED": "false",
        "INFERENCE_BULKHEAD_ENABLED": "false",
    }
    if extra:
        env.update(extra)
    return env


def run_target_python(
    app_dir: Path,
    python_bin: Path,
    db_url: str,
    *command: str,
    extra_env: dict[str, str] | None = None,
) -> None:
    subprocess.run(
        [str(python_bin), *command],
        cwd=app_dir,
        env=server_env(db_url, extra_env),
        check=True,
    )


def _supports_db_pool_settings(app_dir: Path, python_bin: Path) -> bool:
    code = (
        "from app.core.config import Settings; "
        "fields = getattr(Settings, 'model_fields', {}); "
        "print('1' if 'db_pool_size' in fields else '0')"
    )
    out = subprocess.check_output(
        [str(python_bin), "-c", code],
        cwd=app_dir,
        env={**os.environ, "JWT_SECRET": os.environ.get("JWT_SECRET", "probe-only-secret")},
        text=True,
    ).strip()
    return out == "1"


def start_uvicorn(
    app_dir: Path,
    python_bin: Path,
    db_url: str,
    port: int,
    *,
    extra_env: dict[str, str] | None = None,
    force_pool: tuple[int, int, int] | None = None,
) -> tuple[subprocess.Popen[bytes], str]:
    """Start single-worker Uvicorn; optionally enforce pool bounds on baseline checkouts."""
    env = server_env(db_url, extra_env)
    if force_pool is not None:
        pool_size, max_overflow, pool_timeout = force_pool
        env.update(
            {
                "DB_POOL_SIZE": str(pool_size),
                "DB_MAX_OVERFLOW": str(max_overflow),
                "DB_POOL_TIMEOUT_SECONDS": str(pool_timeout),
            }
        )
        if _supports_db_pool_settings(app_dir, python_bin):
            enforcement = "native_settings"
            cmd = [
                str(python_bin),
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--workers",
                "1",
                "--log-level",
                "warning",
            ]
        else:
            enforcement = "sqlalchemy_wrapper_for_base"
            env["BENCH_PORT"] = str(port)
            cmd = [str(python_bin), "-c", _BASE_POOL_BOOTSTRAP]
    else:
        enforcement = "default"
        cmd = [
            str(python_bin),
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--workers",
            "1",
            "--log-level",
            "warning",
        ]

    proc = subprocess.Popen(cmd, cwd=app_dir, env=env)
    return proc, enforcement


async def sample_rss(pid: int, samples: list[int]) -> None:
    """Sample Linux VmRSS (KiB) every 50 ms until cancelled."""
    while True:
        path = Path(f"/proc/{pid}/status")
        if not path.exists():
            return
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            return
        for line in content.splitlines():
            if line.startswith("VmRSS:"):
                samples.append(int(line.split()[1]))
                break
        await asyncio.sleep(0.05)


def read_rss_kib_once(pid: int) -> int | None:
    path = Path(f"/proc/{pid}/status")
    if not path.exists():
        return None
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except OSError:
        return None
    return None


def collect_machine_info(admin_url: str, app_dir: Path, python_bin: Path) -> dict[str, object]:
    """Collect hardware, Python package, InsightFace model, and PostgreSQL metadata."""
    raw = subprocess.check_output(
        [str(python_bin), "-c", _MACHINE_PROBE_SCRIPT],
        cwd=app_dir,
        env=os.environ,
        text=True,
    )
    info = json.loads(raw)
    info["pg_version"] = pg_server_version(admin_url)
    info["os"] = platform.platform()
    return info


# ---------------------------------------------------------------------------
# Subcommand 1: prepare — build immutable PostgreSQL 16 template databases
# ---------------------------------------------------------------------------


def extend_pg_fixture(db_url: str, fixture: str) -> dict[str, object]:
    """Extend a freshly seeded PostgreSQL database into the requested fixture."""
    psycopg, _ = _import_psycopg()
    with psycopg.connect(to_psycopg_url(db_url)) as conn:
        row = conn.execute(
            "SELECT p.id, p.user_id, p.embedding, p.embedding_dim, p.model_name "
            "FROM face_profiles p JOIN users u ON u.id = p.user_id "
            "WHERE u.email = %s",
            (USER_EMAIL,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Seeded face profile missing for {USER_EMAIL}")
        profile_id, user_id, raw_emb, dim, model_name = row
        raw_bytes = bytes(raw_emb)

        if fixture == "history":
            history_rows = [
                (
                    user_id,
                    profile_id,
                    datetime(2020, 1, 1, 0, 0, i, tzinfo=UTC),
                    1.0,
                    0.4,
                    "success",
                )
                for i in range(60)
            ]
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO check_in_records "
                    "(user_id, matched_face_profile_id, checkin_time, "
                    "similarity_score, threshold, status) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    history_rows,
                )

        if fixture in ("pure", "mixed"):
            query = np.frombuffer(raw_bytes, dtype="<f4")
            rng = np.random.default_rng(SEED)
            created_ts = datetime(2020, 1, 1, 0, 0, 0, tzinfo=UTC)
            batch: list[tuple[int, bytes, int, str, datetime]] = []
            for i in range(1, 1000):
                noise = rng.standard_normal(dim, dtype=np.float32)
                noise = (noise / np.linalg.norm(noise)).astype("<f4")
                if float(noise @ query) >= float(query @ query):
                    raise ValueError("oracle has no unique top-1 match")
                noise_model = model_name if fixture == "pure" or i < 500 else "other"
                batch.append((user_id, noise.tobytes(), dim, noise_model, created_ts))
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO face_profiles "
                    "(user_id, embedding, embedding_dim, model_name, created_at) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    batch,
                )

        conn.commit()

        counts = dict(
            conn.execute("SELECT model_name, count(*) FROM face_profiles GROUP BY 1").fetchall()
        )
        total = 1000 if fixture in ("pure", "mixed") else 1
        expected_same = 500 if fixture == "mixed" else total
        if sum(counts.values()) != total or counts.get(model_name) != expected_same:
            raise ValueError(f"Unexpected gallery distribution for {fixture}: {counts}")

        history = [
            int(r[0])
            for r in conn.execute(
                "SELECT id FROM check_in_records WHERE user_id = %s "
                "ORDER BY checkin_time DESC, id DESC LIMIT 50",
                (user_id,),
            ).fetchall()
        ]
        if fixture == "history" and len(history) != 50:
            raise ValueError(f"Expected 50 history rows in page, got {len(history)}")

    vacuum_analyze(db_url)
    return {
        "profile": int(profile_id),
        "user": int(user_id),
        "model": str(model_name),
        "embedding_dim": int(dim),
        "models": {str(k): int(v) for k, v in counts.items()},
        "history": history,
    }


def cmd_prepare(args: argparse.Namespace) -> None:
    app_sha = git_sha(args.app)
    if not args.skip_base_check and app_sha != BASE_SHA:
        raise SystemExit(
            f"prepare expects baseline checkout {BASE_SHA}, got {app_sha} "
            "(pass --skip-base-check to override)"
        )
    args.fixtures.mkdir(parents=True, exist_ok=True)
    seed_db = validate_db_name(f"{args.db_prefix}_seed")
    seed_url = replace_database_name(args.pg_admin_url, seed_db)
    create_empty_database(args.pg_admin_url, seed_db)
    try:
        run_target_python(args.app, args.python, seed_url, "-m", "alembic", "upgrade", "0002")
        run_target_python(args.app, args.python, seed_url, "-m", "scripts.seed")
        image_path = args.fixtures / "sample.jpg"
        run_target_python(
            args.app,
            args.python,
            seed_url,
            "-c",
            "import sys; from pathlib import Path; "
            "from scripts.sample_images import face_image_bytes; "
            "Path(sys.argv[1]).write_bytes(face_image_bytes())",
            str(image_path.resolve()),
        )
        manifest: dict[str, object] = {
            "app": app_sha,
            "seed": SEED,
            "db_prefix": args.db_prefix,
            "pg_version": pg_server_version(args.pg_admin_url),
            "image": file_sha256(image_path),
            "fixtures": {},
        }
        fixtures_map: dict[str, object] = {}
        for name in FIXTURE_NAMES:
            tpl_db = validate_db_name(f"{args.db_prefix}_tpl_{name}")
            create_database_from_template(args.pg_admin_url, tpl_db, seed_db)
            tpl_url = replace_database_name(args.pg_admin_url, tpl_db)
            oracle = extend_pg_fixture(tpl_url, name)
            oracle["template_db"] = tpl_db
            fixtures_map[name] = oracle
        manifest["fixtures"] = fixtures_map
        save_json(args.fixtures / "manifest.json", manifest, overwrite=True)
        print(f"Prepared PostgreSQL 16 template fixtures under prefix {args.db_prefix!r}")
    finally:
        drop_database(args.pg_admin_url, seed_db)


# ---------------------------------------------------------------------------
# HTTP request helpers (shared across A/B Core, Bulkhead, Small-Pool, Security)
# ---------------------------------------------------------------------------


def inspect_http_body(
    response: httpx.Response,
    *,
    is_history: bool,
    oracle: dict[str, object],
) -> tuple[bool, int | None]:
    expected = 200 if is_history else 201
    if response.status_code != expected:
        return False, None
    try:
        body = response.json()
        if is_history:
            if not isinstance(body, list):
                return False, None
            user_id = oracle["user"]
            ids = [r["id"] for r in body if r["user_id"] == user_id]
            expected_history = oracle.get("history")
            if expected_history is not None:
                return len(ids) == len(body) and ids == expected_history, None
            return len(ids) == len(body) and len(ids) > 0, None
        valid = (
            body["status"] == "success"
            and body["user_id"] == oracle["user"]
            and body["matched_face_profile_id"] == oracle["profile"]
            and type(body["id"]) is int
        )
        return valid, int(body["id"]) if valid else None
    except (KeyError, TypeError, ValueError):
        return False, None


async def login_token(client: httpx.AsyncClient, base_url: str, email: str, password: str) -> str:
    resp = await client.post(
        f"{base_url.rstrip('/')}/api/v1/auth/login",
        data={"username": email, "password": password},
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Login failed for {email}: HTTP {resp.status_code} {resp.text[:200]}")
    return str(resp.json()["access_token"])


async def drive_fixed_count(
    send: Callable[[], Awaitable[httpx.Response]],
    *,
    count: int,
    concurrency: int,
    validator: Callable[[httpx.Response], tuple[bool, int | None]],
) -> list[RequestSample]:
    """Execute ``count`` HTTP requests with bounded concurrency."""
    slots = asyncio.Semaphore(concurrency)

    async def one() -> RequestSample:
        async with slots:
            started = time.perf_counter()
            try:
                response = await send()
            except httpx.HTTPError as exc:
                return RequestSample(
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    status=type(exc).__name__,
                    body_ok=False,
                    record_id=None,
                )
            ms = (time.perf_counter() - started) * 1000.0
            ok, record_id = validator(response)
            return RequestSample(
                latency_ms=ms,
                status=response.status_code,
                body_ok=ok,
                record_id=record_id,
            )

    return list(await asyncio.gather(*(one() for _ in range(count))))


async def drive_duration_workers(
    send: Callable[[], Awaitable[httpx.Response]],
    *,
    concurrency: int,
    stop_at: float,
    validator: Callable[[httpx.Response], tuple[bool, int | None]],
) -> list[RequestSample]:
    """Run ``concurrency`` closed-loop workers until ``time.perf_counter() >= stop_at``."""
    samples: list[RequestSample] = []

    async def worker() -> None:
        while time.perf_counter() < stop_at:
            started = time.perf_counter()
            try:
                response = await send()
            except httpx.HTTPError as exc:
                samples.append(
                    RequestSample(
                        latency_ms=(time.perf_counter() - started) * 1000.0,
                        status=type(exc).__name__,
                        body_ok=False,
                        record_id=None,
                    )
                )
                continue
            ms = (time.perf_counter() - started) * 1000.0
            ok, record_id = validator(response)
            samples.append(
                RequestSample(
                    latency_ms=ms,
                    status=response.status_code,
                    body_ok=ok,
                    record_id=record_id,
                )
            )

    await asyncio.gather(*(worker() for _ in range(concurrency)))
    return samples


def audit_pg_checkins(
    db_url: str,
    before_id: int,
    samples: Sequence[RequestSample],
    *,
    is_history: bool,
    oracle: dict[str, object],
) -> tuple[int, bool]:
    psycopg, _ = _import_psycopg()
    with psycopg.connect(to_psycopg_url(db_url)) as conn:
        new_rows = [
            (int(r[0]), r[1], r[2], str(r[3]))
            for r in conn.execute(
                "SELECT id, user_id, matched_face_profile_id, status "
                "FROM check_in_records WHERE id > %s",
                (before_id,),
            ).fetchall()
        ]
    ids = [s.record_id for s in samples if s.record_id is not None]
    expected = (
        []
        if is_history
        else [(i, int(oracle["user"]), int(oracle["profile"]), "success") for i in ids]
    )
    return len(new_rows), sorted(expected) == sorted(new_rows) and len(ids) == len(set(ids))


def max_checkin_id(db_url: str) -> int:
    psycopg, _ = _import_psycopg()
    with psycopg.connect(to_psycopg_url(db_url)) as conn:
        row = conn.execute("SELECT coalesce(max(id), 0) FROM check_in_records").fetchone()
    return int(row[0]) if row else 0


# ---------------------------------------------------------------------------
# Subcommand 2: run-cell / ab-core / compare — PostgreSQL 16 A/B Core
# ---------------------------------------------------------------------------


async def _run_http_cell(
    *,
    base_url: str,
    scenario: str,
    concurrency: int,
    count: int,
    oracle: dict[str, object],
    image_bytes: bytes,
    db_url: str,
    server_pid: int,
    on_measured: Callable[[], None] | None = None,
) -> tuple[list[RequestSample], dict[str, object]]:
    is_history = scenario == "E2"
    before_id = max_checkin_id(db_url)
    user_pw = os.environ["SEED_USER_PASSWORD"]
    async with httpx.AsyncClient(timeout=60.0, trust_env=False) as client:
        token = await login_token(client, base_url, USER_EMAIL, user_pw) if is_history else None
        headers = {"Authorization": f"Bearer {token}"} if token else {}

        async def send() -> httpx.Response:
            if is_history:
                return await client.get(f"{base_url}/api/v1/checkins?limit=50", headers=headers)
            return await client.post(
                f"{base_url}/api/v1/checkins",
                files={"image": ("sample.jpg", image_bytes, "image/jpeg")},
            )

        def validator(resp: httpx.Response) -> tuple[bool, int | None]:
            return inspect_http_body(resp, is_history=is_history, oracle=oracle)

        warm = await drive_fixed_count(send, count=5, concurrency=concurrency, validator=validator)
        await asyncio.sleep(2.0)

        rss: list[int] = []
        monitor = asyncio.create_task(sample_rss(server_pid, rss))
        sampler = bench.CpuSampler(server_pid)
        started = time.perf_counter()
        try:
            rows = await drive_fixed_count(
                send, count=count, concurrency=concurrency, validator=validator
            )
            elapsed = time.perf_counter() - started
            cpu = sampler.finish()
        finally:
            monitor.cancel()
            with suppress(asyncio.CancelledError):
                await monitor

    if on_measured is not None:
        on_measured()

    audit_actual, audit_ok = audit_pg_checkins(
        db_url, before_id, [*warm, *rows], is_history=is_history, oracle=oracle
    )
    audit_expected = 0 if is_history else count + len(warm)
    ok_count = sum(1 for r in rows if r.body_ok)
    expected_status = 200 if is_history else 201
    completed = sum(1 for r in rows if isinstance(r.status, int))
    latencies = [r.latency_ms for r in rows]

    meta: dict[str, object] = {
        "expected": count,
        "actual": len(rows),
        "audit_actual": audit_actual,
        "audit_expected": audit_expected,
        "warmup_ok": sum(1 for r in warm if r.body_ok),
        "warmup_expected": 5,
        "statuses": dict(Counter(str(r.status) for r in rows)),
        "passed": (
            ok_count == count
            and all(r.body_ok for r in warm)
            and audit_ok
            and audit_actual == audit_expected
        ),
        "errors": count - ok_count,
        "timeouts": sum(1 for r in rows if "Timeout" in str(r.status)),
        "http_errors": completed - sum(1 for r in rows if r.status == expected_status),
        "body_errors": sum(1 for r in rows if r.status == expected_status and not r.body_ok),
        "p50_ms": nearest_rank_percentile(latencies, 50),
        "p95_ms": nearest_rank_percentile(latencies, 95),
        "p99_ms": nearest_rank_percentile(latencies, 99),
        "cpu_system": cpu.system,
        "cpu_process": cpu.server,
        "rss_kib": max(rss, default=None),
        "rps": completed / max(elapsed, 1e-9),
        "success_rps": ok_count / max(elapsed, 1e-9),
        "elapsed_seconds": elapsed,
    }
    return rows, meta


def execute_ab_cell(
    *,
    app_dir: Path,
    python_bin: Path,
    pg_admin_url: str,
    fixtures_dir: Path,
    output_dir: Path,
    session_id: str,
    scenario: str,
    fixture: str,
    concurrency: int,
    round_num: int,
    port: int,
    count: int | None = None,
) -> Path:
    from scripts.run_baseline import stop_server, wait_until_healthy

    manifest = json.loads((fixtures_dir / "manifest.json").read_text(encoding="utf-8"))
    oracle = manifest["fixtures"][fixture]
    img_path = fixtures_dir / "sample.jpg"
    if file_sha256(img_path) != manifest["image"]:
        raise ValueError("Sample image checksum mismatch against manifest.json")

    app_sha = git_sha(app_dir)
    folder = output_dir / app_sha / f"{scenario}-{fixture}" / f"c{concurrency}" / f"r{round_num}"
    folder.mkdir(parents=True, exist_ok=False)

    run_db = validate_db_name(
        f"{manifest['db_prefix']}_run_{scenario.lower()}_{fixture}_c{concurrency}_r{round_num}"
    )
    run_url = replace_database_name(pg_admin_url, run_db)
    create_database_from_template(pg_admin_url, run_db, oracle["template_db"])
    try:
        if app_sha != BASE_SHA:
            run_target_python(app_dir, python_bin, run_url, "-m", "alembic", "upgrade", "head")
            vacuum_analyze(run_url)

        machine = collect_machine_info(pg_admin_url, app_dir, python_bin)
        server, _ = start_uvicorn(app_dir, python_bin, run_url, port)
        try:
            base_url = f"http://127.0.0.1:{port}"
            wait_until_healthy(base_url, server)
            req_count = count or (1000 if scenario == "E2" else 60)
            rows, data = asyncio.run(
                _run_http_cell(
                    base_url=base_url,
                    scenario=scenario,
                    concurrency=concurrency,
                    count=req_count,
                    oracle=oracle,
                    image_bytes=img_path.read_bytes(),
                    db_url=run_url,
                    server_pid=server.pid,
                    on_measured=lambda: stop_server(server),
                )
            )
        finally:
            stop_server(server)
    finally:
        drop_database(pg_admin_url, run_db)

    write_samples_csv(folder / "requests.csv", rows)
    data.update(
        measured_at=time.time(),
        app=app_sha,
        runner=git_sha(ROOT),
        database_backend="postgresql",
        database_url_redacted=redact_url(run_url),
        image=manifest["image"],
        scenario=scenario,
        fixture=fixture,
        concurrency=concurrency,
        round=round_num,
        session=session_id,
        workers=1,
        client_python=platform.python_version(),
        os=platform.platform(),
        cpu_count=os.cpu_count(),
        threads={k: os.environ.get(k) for k in THREAD_VARS},
        feature_flags={
            "REQUIRE_DEVICE_KEY": "false",
            "RATE_LIMIT_ENABLED": "false",
            "INFERENCE_BULKHEAD_ENABLED": "false",
        },
        machine=machine,
    )
    save_json(folder / "metadata.json", data)
    if not data["passed"]:
        raise SystemExit(f"Cell failed oracle (raw results kept in {folder})")
    return folder


def cmd_run_cell(args: argparse.Namespace) -> None:
    fixture = SCENARIO_DEFAULT_FIXTURE.get(args.scenario, args.gallery)
    execute_ab_cell(
        app_dir=args.app.resolve(),
        python_bin=args.python.absolute(),
        pg_admin_url=args.pg_admin_url,
        fixtures_dir=args.fixtures,
        output_dir=args.output,
        session_id=args.session,
        scenario=args.scenario,
        fixture=fixture,
        concurrency=args.c,
        round_num=args.round,
        port=args.port,
        count=args.count,
    )


def compare_ab_runs(
    *,
    output_dir: Path,
    session_id: str,
    arm_a: str,
    arm_b: str,
    table_path: Path,
    strict_matrix: bool = True,
) -> list[dict[str, object]]:
    """Aggregate paired alternating A/B PostgreSQL runs into a CSV comparison table."""
    if arm_a == arm_b:
        raise ValueError("need distinct measured arms")

    groups: dict[tuple[str, str, int], dict[str, dict[int, dict[str, object]]]] = defaultdict(dict)
    for path in output_dir.glob("*/*/c*/r*/metadata.json"):
        d = json.loads(path.read_text(encoding="utf-8"))
        if d.get("app") not in (arm_a, arm_b) or d.get("session") != session_id:
            continue
        key = (str(d["scenario"]), str(d["fixture"]), int(d["concurrency"]))
        groups[key].setdefault(str(d["app"]), {})[int(d["round"])] = d

    if not groups:
        raise ValueError(f"No measured runs found for session={session_id!r}")
    if strict_matrix and set(groups) != set(AB_CORE_MATRIX):
        raise ValueError(f"Incomplete or unexpected workload: {set(groups) ^ set(AB_CORE_MATRIX)}")

    metrics = (
        "p50_ms",
        "p95_ms",
        "p99_ms",
        "rps",
        "success_rps",
        "cpu_system",
        "cpu_process",
        "rss_kib",
        "http_errors",
    )
    rows: list[dict[str, object]] = []
    for key, arms in sorted(groups.items()):
        a_rounds = arms.get(arm_a, {})
        b_rounds = arms.get(arm_b, {})
        if a_rounds.keys() != b_rounds.keys() or len(a_rounds) < 3:
            raise ValueError(f"Missing >=3 paired rounds for {key}")
        for r_num in sorted(a_rounds):
            a_ts = float(a_rounds[r_num]["measured_at"])
            b_ts = float(b_rounds[r_num]["measured_at"])
            if (a_ts < b_ts) != (r_num % 2 == 1):
                raise ValueError(f"Wrong alternating A/B order for {key}, round {r_num}")
        cells = [*a_rounds.values(), *b_rounds.values()]
        for field in ("runner", "image", "threads", "cpu_count"):
            if any(c.get(field) != cells[0].get(field) for c in cells):
                raise ValueError(f"Incompatible {field} across paired cells for {key}")

        for metric in metrics:
            if any(c.get(metric) is None for c in cells):
                continue
            xs = [float(c[metric]) for c in a_rounds.values()]
            ys = [float(c[metric]) for c in b_rounds.values()]
            med_a = float(median(xs))
            med_b = float(median(ys))
            delta = med_b - med_a
            pct_change = (100.0 * delta / med_a) if med_a else None
            lower_is_better = metric.endswith("_ms") or metric in ("rss_kib", "http_errors")
            improvement = (
                (-pct_change if lower_is_better else pct_change) if pct_change is not None else None
            )
            rows.append(
                {
                    "scenario": key[0],
                    "fixture": key[1],
                    "c": key[2],
                    "metric": metric,
                    "pairs": len(xs),
                    "a_min": min(xs),
                    "a_median": med_a,
                    "a_max": max(xs),
                    "b_min": min(ys),
                    "b_median": med_b,
                    "b_max": max(ys),
                    "delta_b_a": delta,
                    "pct_change": pct_change,
                    "improvement_percent": improvement,
                    "all_oracles_pass": all(bool(c.get("passed")) for c in cells),
                }
            )

    table_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "scenario",
        "fixture",
        "c",
        "metric",
        "pairs",
        "a_min",
        "a_median",
        "a_max",
        "b_min",
        "b_median",
        "b_max",
        "delta_b_a",
        "pct_change",
        "improvement_percent",
        "all_oracles_pass",
    ]
    with table_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    return rows


def cmd_compare(args: argparse.Namespace) -> None:
    compare_ab_runs(
        output_dir=args.output,
        session_id=args.session,
        arm_a=args.a,
        arm_b=args.b,
        table_path=args.table,
        strict_matrix=not args.allow_partial,
    )
    print(f"Saved A/B comparison table to {args.table}")


def cmd_ab_core(args: argparse.Namespace) -> None:
    base_dir = args.base_app.resolve()
    p2_dir = args.phase2_app.resolve()
    base_py = args.base_python.absolute()
    p2_py = args.phase2_python.absolute()
    orders = [
        (1, [(base_dir, base_py), (p2_dir, p2_py)]),
        (2, [(p2_dir, p2_py), (base_dir, base_py)]),
        (3, [(base_dir, base_py), (p2_dir, p2_py)]),
    ]
    for round_num, arms in orders[: args.rounds]:
        for app_dir, py_bin in arms:
            for scenario, fixture, c in AB_CORE_MATRIX:
                execute_ab_cell(
                    app_dir=app_dir,
                    python_bin=py_bin,
                    pg_admin_url=args.pg_admin_url,
                    fixtures_dir=args.fixtures,
                    output_dir=args.runs_dir,
                    session_id=args.session,
                    scenario=scenario,
                    fixture=fixture,
                    concurrency=c,
                    round_num=round_num,
                    port=args.port,
                    count=args.count,
                )
        print(f"Completed alternating pair {round_num}/{args.rounds}")

    compare_ab_runs(
        output_dir=args.runs_dir,
        session_id=args.session,
        arm_a=git_sha(base_dir),
        arm_b=git_sha(p2_dir),
        table_path=args.table,
        strict_matrix=True,
    )
    print(f"Saved A/B PostgreSQL comparison CSV to {args.table}")


# ---------------------------------------------------------------------------
# Subcommand 3: explain — EXPLAIN (ANALYZE, BUFFERS) verification
# ---------------------------------------------------------------------------


def cmd_explain(args: argparse.Namespace) -> None:
    psycopg, _ = _import_psycopg()
    manifest = json.loads((args.fixtures / "manifest.json").read_text(encoding="utf-8"))
    args.output.mkdir(parents=True, exist_ok=True)
    base_dir = args.base_app.resolve()
    p2_dir = args.phase2_app.resolve()
    p2_py = args.phase2_python.absolute()

    cases: list[dict[str, object]] = []
    for fixture in ("pure", "mixed"):
        oracle = manifest["fixtures"][fixture]
        model_name = oracle["model"]
        dim = int(oracle["embedding_dim"])
        for arm_label, migrate_head in (("base_0002", False), ("phase2_head", True)):
            db_name = validate_db_name(f"{manifest['db_prefix']}_explain_{arm_label}_{fixture}")
            db_url = replace_database_name(args.pg_admin_url, db_name)
            create_database_from_template(args.pg_admin_url, db_name, oracle["template_db"])
            try:
                if migrate_head:
                    run_target_python(p2_dir, p2_py, db_url, "-m", "alembic", "upgrade", "head")
                vacuum_analyze(db_url, "face_profiles")
                with psycopg.connect(to_psycopg_url(db_url)) as conn:
                    # Warm OS/shared buffers with one dry execute, then capture EXPLAIN ANALYZE.
                    conn.execute(GALLERY_FINGERPRINT_SQL, (model_name, dim)).fetchone()
                    plan_rows = conn.execute(
                        f"EXPLAIN (ANALYZE, BUFFERS) {GALLERY_FINGERPRINT_SQL}",
                        (model_name, dim),
                    ).fetchall()
                plan_text = "\n".join(str(r[0]) for r in plan_rows) + "\n"
                raw_path = args.output / f"explain-{arm_label}-{fixture}.txt"
                raw_path.write_text(plan_text, encoding="utf-8")
                metrics = parse_explain_plan(plan_text)
                cases.append(
                    {
                        "fixture": fixture,
                        "arm": arm_label,
                        "app_sha": git_sha(p2_dir if migrate_head else base_dir),
                        "model_name": model_name,
                        "embedding_dim": dim,
                        "raw_plan_file": raw_path.name,
                        "metrics": asdict(metrics),
                    }
                )
            finally:
                drop_database(args.pg_admin_url, db_name)

    summary = {
        "pg_version": pg_server_version(args.pg_admin_url),
        "query": GALLERY_FINGERPRINT_SQL,
        "cases": cases,
    }
    save_json(args.output / "explain-summary.json", summary, overwrite=True)
    csv_path = args.output / "explain-comparison.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            (
                "fixture",
                "arm",
                "scan_type",
                "index_name",
                "heap_fetches",
                "shared_hit_blocks",
                "shared_read_blocks",
                "planning_time_ms",
                "execution_time_ms",
                "actual_rows",
            )
        )
        for case in cases:
            m = case["metrics"]
            writer.writerow(
                (
                    case["fixture"],
                    case["arm"],
                    m["scan_type"],
                    m["index_name"],
                    m["heap_fetches"],
                    m["shared_hit_blocks"],
                    m["shared_read_blocks"],
                    m["planning_time_ms"],
                    m["execution_time_ms"],
                    m["actual_rows"],
                )
            )
    print(f"Saved EXPLAIN (ANALYZE, BUFFERS) plans and summary to {args.output}")


# ---------------------------------------------------------------------------
# Subcommand 4: bulkhead — Mixed workload (8 POST + 4 GET) V01b experiment
# ---------------------------------------------------------------------------


async def _run_mixed_window(
    *,
    base_url: str,
    oracle: dict[str, object],
    image_bytes: bytes,
    server_pid: int,
    post_concurrency: int,
    get_concurrency: int,
    duration_seconds: float,
) -> tuple[list[RequestSample], list[RequestSample], dict[str, object]]:
    user_pw = os.environ["SEED_USER_PASSWORD"]
    async with httpx.AsyncClient(timeout=60.0, trust_env=False) as client:
        token = await login_token(client, base_url, USER_EMAIL, user_pw)
        get_headers = {"Authorization": f"Bearer {token}"}

        async def send_post() -> httpx.Response:
            return await client.post(
                f"{base_url}/api/v1/checkins",
                files={"image": ("sample.jpg", image_bytes, "image/jpeg")},
            )

        async def send_get() -> httpx.Response:
            return await client.get(f"{base_url}/api/v1/checkins?limit=50", headers=get_headers)

        def post_ok(resp: httpx.Response) -> tuple[bool, int | None]:
            return inspect_http_body(resp, is_history=False, oracle=oracle)

        def get_ok(resp: httpx.Response) -> tuple[bool, int | None]:
            # Under concurrent POSTs, history grows with new records; validate status + user scope.
            if resp.status_code != 200:
                return False, None
            try:
                body = resp.json()
                return (
                    isinstance(body, list)
                    and len(body) > 0
                    and all(r.get("user_id") == oracle["user"] for r in body)
                ), None
            except ValueError:
                return False, None

        # Warm up both paths so InsightFace and SQLAlchemy pools are initialized before timing.
        await drive_fixed_count(
            send_post, count=5, concurrency=min(2, post_concurrency), validator=post_ok
        )
        await drive_fixed_count(
            send_get, count=5, concurrency=min(2, get_concurrency), validator=get_ok
        )
        await asyncio.sleep(2.0)

        rss: list[int] = []
        monitor = asyncio.create_task(sample_rss(server_pid, rss))
        sampler = bench.CpuSampler(server_pid)
        started = time.perf_counter()
        stop_at = started + duration_seconds
        try:
            post_samples, get_samples = await asyncio.gather(
                drive_duration_workers(
                    send_post,
                    concurrency=post_concurrency,
                    stop_at=stop_at,
                    validator=post_ok,
                ),
                drive_duration_workers(
                    send_get,
                    concurrency=get_concurrency,
                    stop_at=stop_at,
                    validator=get_ok,
                ),
            )
            elapsed = time.perf_counter() - started
            cpu = sampler.finish()
        finally:
            monitor.cancel()
            with suppress(asyncio.CancelledError):
                await monitor

    summary = {
        "elapsed_seconds": elapsed,
        "post_concurrency": post_concurrency,
        "get_concurrency": get_concurrency,
        "post": summarize_post_samples(post_samples, elapsed),
        "get": summarize_get_samples(get_samples, elapsed),
        "cpu_system": cpu.system,
        "cpu_process": cpu.server,
        "rss_kib": max(rss, default=None),
    }
    return post_samples, get_samples, summary


def cmd_bulkhead(args: argparse.Namespace) -> None:
    from scripts.run_baseline import stop_server, wait_until_healthy

    manifest = json.loads((args.fixtures / "manifest.json").read_text(encoding="utf-8"))
    oracle = manifest["fixtures"]["history"]
    image_bytes = (args.fixtures / "sample.jpg").read_bytes()
    app_dir = args.app.resolve()
    python_bin = args.python.absolute()
    args.output.mkdir(parents=True, exist_ok=True)

    modes_cfg = [
        ("bulkhead_off", {"INFERENCE_BULKHEAD_ENABLED": "false"}),
        (
            "bulkhead_on",
            {
                "INFERENCE_BULKHEAD_ENABLED": "true",
                "INFERENCE_MAX_CONCURRENT": str(args.max_concurrent),
                "INFERENCE_WAIT_MS": str(args.wait_ms),
            },
        ),
    ]
    modes_out: dict[str, object] = {}
    for mode_name, extra in modes_cfg:
        db_name = validate_db_name(f"{manifest['db_prefix']}_bh_{mode_name}")
        db_url = replace_database_name(args.pg_admin_url, db_name)
        create_database_from_template(args.pg_admin_url, db_name, oracle["template_db"])
        try:
            run_target_python(app_dir, python_bin, db_url, "-m", "alembic", "upgrade", "head")
            vacuum_analyze(db_url)
            server, _ = start_uvicorn(app_dir, python_bin, db_url, args.port, extra_env=extra)
            try:
                base_url = f"http://127.0.0.1:{args.port}"
                wait_until_healthy(base_url, server)
                post_rows, get_rows, summary = asyncio.run(
                    _run_mixed_window(
                        base_url=base_url,
                        oracle=oracle,
                        image_bytes=image_bytes,
                        server_pid=server.pid,
                        post_concurrency=args.post_concurrency,
                        get_concurrency=args.get_concurrency,
                        duration_seconds=args.duration,
                    )
                )
            finally:
                stop_server(server)
        finally:
            drop_database(args.pg_admin_url, db_name)

        write_samples_csv(args.output / f"bulkhead-{mode_name}-post.csv", post_rows)
        write_samples_csv(args.output / f"bulkhead-{mode_name}-get.csv", get_rows)
        summary["feature_flags"] = extra
        modes_out[mode_name] = summary

    result = {
        "app_sha": git_sha(app_dir),
        "pg_version": pg_server_version(args.pg_admin_url),
        "max_concurrent": args.max_concurrent,
        "wait_ms": args.wait_ms,
        "modes": modes_out,
    }
    save_json(args.output / "bulkhead-summary.json", result, overwrite=True)

    with (args.output / "bulkhead-summary.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            (
                "mode",
                "get_total",
                "get_p95_ms",
                "get_p99_ms",
                "get_rps",
                "post_total",
                "post_201_count",
                "post_503_count",
                "post_201_p95_ms",
                "post_201_p99_ms",
                "post_201_goodput_rps",
                "post_503_rejection_rate_pct",
                "rss_kib",
            )
        )
        for mode_name, payload in modes_out.items():
            g = payload["get"]
            p = payload["post"]
            writer.writerow(
                (
                    mode_name,
                    g["total"],
                    g["p95_ms"],
                    g["p99_ms"],
                    g["rps"],
                    p["total"],
                    p["status_201_count"],
                    p["status_503_count"],
                    p["p95_201_ms"],
                    p["p99_201_ms"],
                    p["goodput_201_rps"],
                    p["rejection_503_rate_pct"],
                    payload["rss_kib"],
                )
            )
    print(f"Saved bulkhead mixed-workload results to {args.output}")


# ---------------------------------------------------------------------------
# Subcommand 5: small-pool — V05 Session Detach / Small-Pool + Lazy Embedder
# ---------------------------------------------------------------------------


def _verify_lazy_embedder_in_process(
    app_dir: Path, python_bin: Path, db_url: str
) -> dict[str, object]:
    """Deterministically check whether GET /api/v1/checkins invokes get_embedder()."""
    env = server_env(db_url, {"BENCH_USER_EMAIL": USER_EMAIL})
    out = subprocess.check_output(
        [str(python_bin), "-c", _LAZY_EMBEDDER_PROBE_SCRIPT],
        cwd=app_dir,
        env=env,
        text=True,
    )
    return json.loads(out.strip().splitlines()[-1])


async def _cold_get_probe(base_url: str, server_pid: int) -> dict[str, object]:
    """Hit GET /api/v1/checkins on a brand-new server before any POST occurs."""
    user_pw = os.environ["SEED_USER_PASSWORD"]
    rss_before = read_rss_kib_once(server_pid)
    async with httpx.AsyncClient(timeout=60.0, trust_env=False) as client:
        token = await login_token(client, base_url, USER_EMAIL, user_pw)
        started = time.perf_counter()
        resp = await client.get(
            f"{base_url}/api/v1/checkins?limit=50",
            headers={"Authorization": f"Bearer {token}"},
        )
        cold_get_ms = (time.perf_counter() - started) * 1000.0
        ready_embedder_loaded: bool | None = None
        ready_resp = await client.get(f"{base_url}/health/ready")
        if ready_resp.status_code in (200, 503):
            with suppress(ValueError, KeyError, TypeError):
                ready_embedder_loaded = bool(ready_resp.json()["checks"]["embedder_loaded"])
    rss_after = read_rss_kib_once(server_pid)
    return {
        "cold_get_status": resp.status_code,
        "cold_get_ms": cold_get_ms,
        "rss_before_get_kib": rss_before,
        "rss_after_get_kib": rss_after,
        "ready_embedder_loaded": ready_embedder_loaded,
    }


def cmd_small_pool(args: argparse.Namespace) -> None:
    from scripts.run_baseline import stop_server, wait_until_healthy

    manifest = json.loads((args.fixtures / "manifest.json").read_text(encoding="utf-8"))
    oracle = manifest["fixtures"][args.fixture]
    image_bytes = (args.fixtures / "sample.jpg").read_bytes()
    args.output.mkdir(parents=True, exist_ok=True)

    arms_cfg = [
        ("base", args.base_app.resolve(), args.base_python.absolute(), False),
        ("phase2", args.phase2_app.resolve(), args.phase2_python.absolute(), True),
    ]
    arms_out: dict[str, object] = {}
    pool_cfg = (args.pool_size, args.max_overflow, args.pool_timeout)

    for arm_name, app_dir, py_bin, migrate_head in arms_cfg:
        db_name = validate_db_name(f"{manifest['db_prefix']}_pool_{arm_name}")
        db_url = replace_database_name(args.pg_admin_url, db_name)
        create_database_from_template(args.pg_admin_url, db_name, oracle["template_db"])
        try:
            if migrate_head:
                run_target_python(app_dir, py_bin, db_url, "-m", "alembic", "upgrade", "head")
                vacuum_analyze(db_url)

            lazy_inproc = _verify_lazy_embedder_in_process(app_dir, py_bin, db_url)
            server, enforcement = start_uvicorn(
                app_dir, py_bin, db_url, args.port, force_pool=pool_cfg
            )
            try:
                base_url = f"http://127.0.0.1:{args.port}"
                wait_until_healthy(base_url, server)
                cold_probe = asyncio.run(_cold_get_probe(base_url, server.pid))
                post_rows, get_rows, summary = asyncio.run(
                    _run_mixed_window(
                        base_url=base_url,
                        oracle=oracle,
                        image_bytes=image_bytes,
                        server_pid=server.pid,
                        post_concurrency=args.post_concurrency,
                        get_concurrency=args.get_concurrency,
                        duration_seconds=args.duration,
                    )
                )
            finally:
                stop_server(server)
        finally:
            drop_database(args.pg_admin_url, db_name)

        write_samples_csv(args.output / f"small-pool-{arm_name}-post.csv", post_rows)
        write_samples_csv(args.output / f"small-pool-{arm_name}-get.csv", get_rows)
        summary["app_sha"] = git_sha(app_dir)
        summary["pool_enforcement"] = enforcement
        summary["lazy_embedder"] = {**lazy_inproc, **cold_probe}
        arms_out[arm_name] = summary

    result = {
        "pg_version": pg_server_version(args.pg_admin_url),
        "fixture": args.fixture,
        "db_pool_size": args.pool_size,
        "db_max_overflow": args.max_overflow,
        "db_pool_timeout_seconds": args.pool_timeout,
        "arms": arms_out,
    }
    save_json(args.output / "small-pool-summary.json", result, overwrite=True)

    with (args.output / "small-pool-summary.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            (
                "arm",
                "pool_enforcement",
                "get_total",
                "get_p95_ms",
                "get_p99_ms",
                "get_error_count",
                "get_http_5xx_count",
                "post_201_count",
                "post_201_p95_ms",
                "cold_get_ms",
                "embedder_initialized_on_get",
                "ready_embedder_loaded",
            )
        )
        for arm_name, payload in arms_out.items():
            g = payload["get"]
            p = payload["post"]
            lazy = payload["lazy_embedder"]
            writer.writerow(
                (
                    arm_name,
                    payload["pool_enforcement"],
                    g["total"],
                    g["p95_ms"],
                    g["p99_ms"],
                    g["error_count"],
                    g["http_5xx_count"],
                    p["status_201_count"],
                    p["p95_201_ms"],
                    lazy["cold_get_ms"],
                    lazy["embedder_initialized_on_get"],
                    lazy["ready_embedder_loaded"],
                )
            )
    print(f"Saved small-pool V05 results to {args.output}")


# ---------------------------------------------------------------------------
# Subcommand 6: security — V04 Device Key Authentication + Rate Limiting
# ---------------------------------------------------------------------------


async def _run_security_workload(
    *,
    base_url: str,
    image_bytes: bytes,
    oracle: dict[str, object],
    valid_count: int,
    revoked_count: int,
    invalid_count: int,
    spam_count: int,
    reader_count: int,
) -> tuple[dict[str, list[RequestSample]], dict[str, object]]:
    admin_pw = os.environ["SEED_ADMIN_PASSWORD"]
    user_pw = os.environ["SEED_USER_PASSWORD"]

    async with httpx.AsyncClient(timeout=60.0, trust_env=False) as client:
        admin_token = await login_token(client, base_url, ADMIN_EMAIL, admin_pw)
        user_token = await login_token(client, base_url, USER_EMAIL, user_pw)
        admin_headers = {"Authorization": f"Bearer {admin_token}"}
        user_headers = {"Authorization": f"Bearer {user_token}"}

        async def create_device(name: str) -> tuple[int, str]:
            resp = await client.post(
                f"{base_url}/api/v1/devices",
                headers=admin_headers,
                json={"name": name},
            )
            if resp.status_code != 201:
                raise RuntimeError(
                    f"Failed to create device {name}: HTTP {resp.status_code} {resp.text[:200]}"
                )
            body = resp.json()
            return int(body["id"]), str(body["api_key"])

        _, warmup_key = await create_device("kiosk-warmup")
        _, valid_key = await create_device("kiosk-valid")
        revoked_id, revoked_key = await create_device("kiosk-revoked")
        _, spam_key = await create_device("kiosk-spam")

        rev_resp = await client.post(
            f"{base_url}/api/v1/devices/{revoked_id}/revoke",
            headers=admin_headers,
        )
        if rev_resp.status_code != 200:
            raise RuntimeError(f"Failed to revoke device {revoked_id}: HTTP {rev_resp.status_code}")

        # Warm up InsightFace once using the dedicated warmup device so kiosk-valid stays full.
        warm = await client.post(
            f"{base_url}/api/v1/checkins",
            headers={"X-Device-Key": warmup_key},
            files={"image": ("sample.jpg", image_bytes, "image/jpeg")},
        )
        if warm.status_code != 201:
            raise RuntimeError(f"Warmup check-in failed with HTTP {warm.status_code}")

        def _post_sender(device_key: str | None) -> Callable[[], Awaitable[httpx.Response]]:
            hdrs = {"X-Device-Key": device_key} if device_key is not None else {}

            async def _send() -> httpx.Response:
                return await client.post(
                    f"{base_url}/api/v1/checkins",
                    headers=hdrs,
                    files={"image": ("sample.jpg", image_bytes, "image/jpeg")},
                )

            return _send

        async def _send_reader() -> httpx.Response:
            return await client.get(
                f"{base_url}/api/v1/checkins?limit=50",
                headers=user_headers,
            )

        def _status_validator(expected: int) -> Callable[[httpx.Response], tuple[bool, int | None]]:
            def _check(resp: httpx.Response) -> tuple[bool, int | None]:
                return resp.status_code == expected, None

            return _check

        def _valid_post_validator(resp: httpx.Response) -> tuple[bool, int | None]:
            return inspect_http_body(resp, is_history=False, oracle=oracle)

        # Auth denial checks (revoked, missing, bad key).
        revoked_rows = await drive_fixed_count(
            _post_sender(revoked_key),
            count=revoked_count,
            concurrency=2,
            validator=_status_validator(401),
        )
        missing_rows = await drive_fixed_count(
            _post_sender(None),
            count=invalid_count,
            concurrency=2,
            validator=_status_validator(401),
        )
        bad_key_rows = await drive_fixed_count(
            _post_sender("fck_invalid_device_key_000000"),
            count=invalid_count,
            concurrency=2,
            validator=_status_validator(401),
        )

        # Concurrent isolation test: spam storm + valid device + legitimate reader simultaneously.
        spam_rows, valid_rows, reader_rows = await asyncio.gather(
            drive_fixed_count(
                _post_sender(spam_key),
                count=spam_count,
                concurrency=8,
                validator=_status_validator(429),
            ),
            drive_fixed_count(
                _post_sender(valid_key),
                count=valid_count,
                concurrency=2,
                validator=_valid_post_validator,
            ),
            drive_fixed_count(
                _send_reader,
                count=reader_count,
                concurrency=4,
                validator=_status_validator(200),
            ),
        )

    raw_samples = {
        "valid_device": valid_rows,
        "revoked_device": revoked_rows,
        "missing_key": missing_rows,
        "bad_key": bad_key_rows,
        "spam_device": spam_rows,
        "legit_reader": reader_rows,
    }
    actors = {
        "valid_device": summarize_security_actor(valid_rows, expected_status=201),
        "revoked_device": summarize_security_actor(revoked_rows, expected_status=401),
        "missing_key": summarize_security_actor(missing_rows, expected_status=401),
        "bad_key": summarize_security_actor(bad_key_rows, expected_status=401),
        "spam_device": summarize_security_actor(spam_rows, expected_status=429),
        "legit_reader": summarize_security_actor(reader_rows, expected_status=200),
    }
    checks = {
        "valid_device_zero_429": actors["valid_device"]["status_429_count"] == 0
        and actors["valid_device"]["status_201_count"] == valid_count,
        "revoked_device_100pct_401": actors["revoked_device"]["status_401_rate_pct"] == 100.0,
        "missing_key_100pct_401": actors["missing_key"]["status_401_rate_pct"] == 100.0,
        "bad_key_100pct_401": actors["bad_key"]["status_401_rate_pct"] == 100.0,
        "spam_device_gt_95pct_429": float(actors["spam_device"]["status_429_rate_pct"]) > 95.0,
        "legit_reader_100pct_200": actors["legit_reader"]["status_200_count"] == reader_count,
    }
    return raw_samples, {"actors": actors, "checks": checks, "all_passed": all(checks.values())}


def cmd_security(args: argparse.Namespace) -> None:
    from scripts.run_baseline import stop_server, wait_until_healthy

    manifest = json.loads((args.fixtures / "manifest.json").read_text(encoding="utf-8"))
    oracle = manifest["fixtures"]["history"]
    image_bytes = (args.fixtures / "sample.jpg").read_bytes()
    app_dir = args.app.resolve()
    python_bin = args.python.absolute()
    args.output.mkdir(parents=True, exist_ok=True)

    db_name = validate_db_name(f"{manifest['db_prefix']}_sec_v04")
    db_url = replace_database_name(args.pg_admin_url, db_name)
    create_database_from_template(args.pg_admin_url, db_name, oracle["template_db"])
    extra = {
        "REQUIRE_DEVICE_KEY": "true",
        "RATE_LIMIT_ENABLED": "true",
        "RATE_LIMIT_REQUESTS": str(args.rate_limit_requests),
        "RATE_LIMIT_WINDOW_SECONDS": str(args.rate_limit_window),
        "INFERENCE_BULKHEAD_ENABLED": "false",
    }
    try:
        run_target_python(app_dir, python_bin, db_url, "-m", "alembic", "upgrade", "head")
        vacuum_analyze(db_url)
        server, _ = start_uvicorn(app_dir, python_bin, db_url, args.port, extra_env=extra)
        try:
            base_url = f"http://127.0.0.1:{args.port}"
            wait_until_healthy(base_url, server)
            raw_samples, summary = asyncio.run(
                _run_security_workload(
                    base_url=base_url,
                    image_bytes=image_bytes,
                    oracle=oracle,
                    valid_count=args.valid_count,
                    revoked_count=args.revoked_count,
                    invalid_count=args.invalid_count,
                    spam_count=args.spam_count,
                    reader_count=args.reader_count,
                )
            )
        finally:
            stop_server(server)
    finally:
        drop_database(args.pg_admin_url, db_name)

    for actor_name, rows in raw_samples.items():
        write_samples_csv(args.output / f"security-{actor_name}.csv", rows)

    summary["app_sha"] = git_sha(app_dir)
    summary["pg_version"] = pg_server_version(args.pg_admin_url)
    summary["feature_flags"] = extra
    save_json(args.output / "security-summary.json", summary, overwrite=True)

    with (args.output / "security-summary.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            (
                "actor",
                "total",
                "expected_status",
                "expected_count",
                "status_200_count",
                "status_201_count",
                "status_401_count",
                "status_401_rate_pct",
                "status_429_count",
                "status_429_rate_pct",
                "p50_ms",
                "p95_ms",
                "p99_ms",
                "statuses",
            )
        )
        for actor_name, stats in summary["actors"].items():
            writer.writerow(
                (
                    actor_name,
                    stats["total"],
                    stats["expected_status"],
                    stats["expected_count"],
                    stats["status_200_count"],
                    stats["status_201_count"],
                    stats["status_401_count"],
                    stats["status_401_rate_pct"],
                    stats["status_429_count"],
                    stats["status_429_rate_pct"],
                    stats["p50_ms"],
                    stats["p95_ms"],
                    stats["p99_ms"],
                    json.dumps(stats["statuses"], sort_keys=True),
                )
            )
    print(
        f"Saved V04 security & rate-limit results to {args.output} "
        f"(all_passed={summary['all_passed']})"
    )


# ---------------------------------------------------------------------------
# Subcommand 7: summarize — Generate Vietnamese Markdown summary snippet
# ---------------------------------------------------------------------------


def cmd_summarize(args: argparse.Namespace) -> None:
    results_dir: Path = args.results_dir
    ab_rows: list[dict[str, str]] | None = None
    ab_csv = results_dir / "ab-pg-comparison.csv"
    if ab_csv.is_file():
        with ab_csv.open(encoding="utf-8") as stream:
            ab_rows = list(csv.DictReader(stream))

    def _load_optional(name: str) -> dict[str, object] | None:
        path = results_dir / name
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    md = build_markdown_summary(
        ab_rows=ab_rows,
        explain_data=_load_optional("explain-summary.json"),
        bulkhead_data=_load_optional("bulkhead-summary.json"),
        small_pool_data=_load_optional("small-pool-summary.json"),
        security_data=_load_optional("security-summary.json"),
        metadata=_load_optional("environment-metadata.json"),
    )
    out_path: Path = args.output
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(md, encoding="utf-8")
    print(f"Wrote Vietnamese Markdown summary to {out_path}")


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)

    prep = sub.add_parser("prepare", help="Create immutable PostgreSQL 16 template fixtures.")
    prep.add_argument("--app", type=Path, required=True)
    prep.add_argument("--python", type=Path, required=True)
    prep.add_argument("--pg-admin-url", required=True)
    prep.add_argument("--fixtures", type=Path, required=True)
    prep.add_argument("--db-prefix", default="p2pg")
    prep.add_argument("--skip-base-check", action="store_true")

    cell = sub.add_parser("run-cell", help="Run one isolated PostgreSQL A/B benchmark cell.")
    cell.add_argument("--app", type=Path, required=True)
    cell.add_argument("--python", type=Path, required=True)
    cell.add_argument("--pg-admin-url", required=True)
    cell.add_argument("--fixtures", type=Path, required=True)
    cell.add_argument("--output", type=Path, required=True)
    cell.add_argument("--session", required=True)
    cell.add_argument("--scenario", choices=("E1", "E2", "E3"), required=True)
    cell.add_argument("--gallery", choices=("pure", "mixed"), default="pure")
    cell.add_argument("--c", type=int, choices=(1, 2, 4, 8), default=1)
    cell.add_argument("--round", type=int, required=True)
    cell.add_argument("--count", type=int)
    cell.add_argument("--port", type=int, default=8765)

    comp = sub.add_parser("compare", help="Compare paired alternating PostgreSQL A/B cells.")
    comp.add_argument("--output", type=Path, required=True)
    comp.add_argument("--session", required=True)
    comp.add_argument("--a", required=True)
    comp.add_argument("--b", required=True)
    comp.add_argument("--table", type=Path, required=True)
    comp.add_argument("--allow-partial", action="store_true")

    ab = sub.add_parser("ab-core", help="Run 3 alternating A/B pairs across the full PG matrix.")
    ab.add_argument("--base-app", type=Path, required=True)
    ab.add_argument("--base-python", type=Path, required=True)
    ab.add_argument("--phase2-app", type=Path, required=True)
    ab.add_argument("--phase2-python", type=Path, required=True)
    ab.add_argument("--pg-admin-url", required=True)
    ab.add_argument("--fixtures", type=Path, required=True)
    ab.add_argument("--runs-dir", type=Path, required=True)
    ab.add_argument("--table", type=Path, required=True)
    ab.add_argument("--session", required=True)
    ab.add_argument("--rounds", type=int, default=3)
    ab.add_argument("--count", type=int)
    ab.add_argument("--port", type=int, default=8765)

    exp = sub.add_parser("explain", help="Run EXPLAIN (ANALYZE, BUFFERS) on base vs Phase 2.")
    exp.add_argument("--base-app", type=Path, required=True)
    exp.add_argument("--phase2-app", type=Path, required=True)
    exp.add_argument("--phase2-python", type=Path, required=True)
    exp.add_argument("--pg-admin-url", required=True)
    exp.add_argument("--fixtures", type=Path, required=True)
    exp.add_argument("--output", type=Path, required=True)

    bh = sub.add_parser("bulkhead", help="Run V01b mixed-workload bulkhead experiment.")
    bh.add_argument("--app", type=Path, required=True)
    bh.add_argument("--python", type=Path, required=True)
    bh.add_argument("--pg-admin-url", required=True)
    bh.add_argument("--fixtures", type=Path, required=True)
    bh.add_argument("--output", type=Path, required=True)
    bh.add_argument("--post-concurrency", type=int, default=8)
    bh.add_argument("--get-concurrency", type=int, default=4)
    bh.add_argument("--duration", type=float, default=20.0)
    bh.add_argument("--max-concurrent", type=int, default=2)
    bh.add_argument("--wait-ms", type=int, default=1000)
    bh.add_argument("--port", type=int, default=8766)

    sp = sub.add_parser("small-pool", help="Run V05 small-pool & lazy-embedder experiment.")
    sp.add_argument("--base-app", type=Path, required=True)
    sp.add_argument("--base-python", type=Path, required=True)
    sp.add_argument("--phase2-app", type=Path, required=True)
    sp.add_argument("--phase2-python", type=Path, required=True)
    sp.add_argument("--pg-admin-url", required=True)
    sp.add_argument("--fixtures", type=Path, required=True)
    sp.add_argument("--output", type=Path, required=True)
    sp.add_argument("--fixture", choices=FIXTURE_NAMES, default="history")
    sp.add_argument("--pool-size", type=int, default=2)
    sp.add_argument("--max-overflow", type=int, default=0)
    sp.add_argument("--pool-timeout", type=int, default=5)
    sp.add_argument("--post-concurrency", type=int, default=6)
    sp.add_argument("--get-concurrency", type=int, default=4)
    sp.add_argument("--duration", type=float, default=20.0)
    sp.add_argument("--port", type=int, default=8767)

    sec = sub.add_parser("security", help="Run V04 device key & rate-limit experiment.")
    sec.add_argument("--app", type=Path, required=True)
    sec.add_argument("--python", type=Path, required=True)
    sec.add_argument("--pg-admin-url", required=True)
    sec.add_argument("--fixtures", type=Path, required=True)
    sec.add_argument("--output", type=Path, required=True)
    sec.add_argument("--rate-limit-requests", type=int, default=10)
    sec.add_argument("--rate-limit-window", type=int, default=60)
    sec.add_argument("--valid-count", type=int, default=10)
    sec.add_argument("--revoked-count", type=int, default=20)
    sec.add_argument("--invalid-count", type=int, default=10)
    sec.add_argument("--spam-count", type=int, default=300)
    sec.add_argument("--reader-count", type=int, default=100)
    sec.add_argument("--port", type=int, default=8768)

    summ = sub.add_parser("summarize", help="Generate Vietnamese Markdown summary snippet.")
    summ.add_argument("--results-dir", type=Path, required=True)
    summ.add_argument("--output", type=Path, required=True)

    return parser


def main(argv: Sequence[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "prepare": cmd_prepare,
        "run-cell": cmd_run_cell,
        "compare": cmd_compare,
        "ab-core": cmd_ab_core,
        "explain": cmd_explain,
        "bulkhead": cmd_bulkhead,
        "small-pool": cmd_small_pool,
        "security": cmd_security,
        "summarize": cmd_summarize,
    }
    handlers[args.action](args)


if __name__ == "__main__":
    main()
