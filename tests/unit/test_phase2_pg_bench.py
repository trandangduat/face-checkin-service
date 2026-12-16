"""Offline unit tests for scripts/phase2_pg_bench.py and its Kaggle notebook.

All tests run purely in memory with zero PostgreSQL server or network access.
"""

from __future__ import annotations

import ast
import csv
import json
from pathlib import Path

import pytest

from scripts import phase2_pg_bench as pg_bench
from scripts.phase2_pg_bench import (
    AB_CORE_MATRIX,
    RequestSample,
    build_markdown_summary,
    build_parser,
    compare_ab_runs,
    format_vn_float,
    format_vn_int,
    format_vn_pct_change,
    nearest_rank_percentile,
    parse_explain_plan,
    redact_url,
    replace_database_name,
    summarize_get_samples,
    summarize_post_samples,
    summarize_security_actor,
    to_psycopg_url,
    to_sqlalchemy_pg_url,
    validate_db_name,
)

NOTEBOOK_PATH = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "benchmark"
    / "phase2"
    / "face-checkin-phase2-pg-benchmark.ipynb"
)


class TestNearestRankPercentiles:
    def test_empty_returns_none(self) -> None:
        assert nearest_rank_percentile([], 95) is None

    def test_single_value(self) -> None:
        assert nearest_rank_percentile([42.5], 50) == 42.5
        assert nearest_rank_percentile([42.5], 95) == 42.5
        assert nearest_rank_percentile([42.5], 99) == 42.5

    def test_exact_nearest_rank_on_100_samples(self) -> None:
        values = list(reversed(range(1, 101)))
        assert nearest_rank_percentile(values, 50) == 50.0
        assert nearest_rank_percentile(values, 95) == 95.0
        assert nearest_rank_percentile(values, 99) == 99.0
        assert nearest_rank_percentile(values, 100) == 100.0

    def test_exact_nearest_rank_on_60_samples(self) -> None:
        # ceil(0.95 * 60) = 57 -> 57th smallest; ceil(0.99 * 60) = 60 -> max
        values = [float(i) for i in range(1, 61)]
        assert nearest_rank_percentile(values, 50) == 30.0
        assert nearest_rank_percentile(values, 95) == 57.0
        assert nearest_rank_percentile(values, 99) == 60.0

    def test_invalid_percent_raises(self) -> None:
        with pytest.raises(ValueError):
            nearest_rank_percentile([1.0, 2.0], 0)
        with pytest.raises(ValueError):
            nearest_rank_percentile([1.0, 2.0], 101)


class TestHttp201MetricSeparation:
    def test_fast_503_never_lowers_post_201_latency(self) -> None:
        # 10 slow HTTP 201 successes (200..290ms) + 90 ultra-fast HTTP 503 rejections (2ms).
        # Mixing 503 into POST latency would falsely report p50=2ms and p95=240ms;
        # HTTP-201-only metrics must strictly report p50=240ms, p95=290ms, p99=290ms.
        samples = [
            RequestSample(latency_ms=200.0 + i * 10.0, status=201, body_ok=True, record_id=i + 1)
            for i in range(10)
        ]
        samples.extend(
            RequestSample(latency_ms=2.0, status=503, body_ok=False, record_id=None)
            for _ in range(90)
        )
        samples.append(
            RequestSample(latency_ms=5000.0, status="ReadTimeout", body_ok=False, record_id=None)
        )

        summary = summarize_post_samples(samples, elapsed_seconds=10.0)

        assert summary["total"] == 101
        assert summary["status_201_count"] == 10
        assert summary["status_201_valid_count"] == 10
        assert summary["status_503_count"] == 90
        assert summary["timeout_count"] == 1
        assert summary["other_error_count"] == 1
        assert summary["p50_201_ms"] == 240.0
        assert summary["p95_201_ms"] == 290.0
        assert summary["p99_201_ms"] == 290.0
        assert summary["p95_503_ms"] == 2.0
        assert summary["goodput_201_rps"] == pytest.approx(1.0)
        assert summary["rejection_503_rate_pct"] == pytest.approx(90 / 101 * 100.0)
        assert summary["statuses"] == {"201": 10, "503": 90, "ReadTimeout": 1}

    def test_zero_201_responses_handled_cleanly(self) -> None:
        samples = [
            RequestSample(latency_ms=3.0, status=503, body_ok=False),
            RequestSample(latency_ms=4.0, status=503, body_ok=False),
        ]
        summary = summarize_post_samples(samples, elapsed_seconds=2.0)
        assert summary["p50_201_ms"] is None
        assert summary["p95_201_ms"] is None
        assert summary["p99_201_ms"] is None
        assert summary["p95_503_ms"] == 4.0
        assert summary["goodput_201_rps"] == 0.0
        assert summary["rejection_503_rate_pct"] == 100.0

    def test_get_and_security_actor_summaries(self) -> None:
        get_samples = [
            RequestSample(latency_ms=10.0, status=200, body_ok=True),
            RequestSample(latency_ms=20.0, status=200, body_ok=True),
            RequestSample(latency_ms=500.0, status=500, body_ok=False),
        ]
        g = summarize_get_samples(get_samples, elapsed_seconds=1.0)
        assert g["status_200_count"] == 2
        assert g["http_5xx_count"] == 1
        assert g["error_count"] == 1
        assert g["p95_200_ms"] == 20.0
        assert g["p95_ms"] == 500.0

        spam_samples = [
            RequestSample(latency_ms=45.0, status=201, body_ok=True) for _ in range(5)
        ] + [RequestSample(latency_ms=1.5, status=429, body_ok=True) for _ in range(195)]
        sec = summarize_security_actor(spam_samples, expected_status=429)
        assert sec["total"] == 200
        assert sec["status_201_count"] == 5
        assert sec["status_429_count"] == 195
        assert sec["status_429_rate_pct"] == pytest.approx(97.5)
        assert sec["status_401_rate_pct"] == 0.0


class TestExplainPlanParser:
    def test_parses_index_only_scan(self) -> None:
        plan = (
            "Aggregate  (cost=40.55..40.56 rows=1 width=32) "
            "(actual time=0.181..0.182 rows=1 loops=1)\n"
            "  Buffers: shared hit=7\n"
            "  ->  Index Only Scan using ix_face_profiles_model_dim_id on face_profiles  "
            "(cost=0.28..33.05 rows=1000 width=12) (actual time=0.015..0.104 rows=1000 loops=1)\n"
            "        Index Cond: ((model_name = 'buffalo_s'::text) AND (embedding_dim = 512))\n"
            "        Heap Fetches: 0\n"
            "        Buffers: shared hit=7\n"
            "Planning Time: 0.142 ms\n"
            "Execution Time: 0.218 ms\n"
        )
        m = parse_explain_plan(plan)
        assert m.scan_type == "Index Only Scan"
        assert m.index_name == "ix_face_profiles_model_dim_id"
        assert m.heap_fetches == 0
        assert m.shared_hit_blocks == 7
        assert m.shared_read_blocks == 0
        assert m.planning_time_ms == pytest.approx(0.142)
        assert m.execution_time_ms == pytest.approx(0.218)
        assert m.actual_rows == 1000

    def test_parses_seq_scan_with_shared_hit_and_read(self) -> None:
        plan = (
            "Aggregate  (cost=295.00..295.01 rows=1 width=32) "
            "(actual time=3.780..3.781 rows=1 loops=1)\n"
            "  Buffers: shared hit=12 read=254\n"
            "  ->  Seq Scan on face_profiles  (cost=0.00..285.00 rows=1000 width=12) "
            "(actual time=0.020..3.610 rows=1000 loops=1)\n"
            "        Filter: ((model_name = 'buffalo_s'::text) AND (embedding_dim = 512))\n"
            "        Buffers: shared hit=12 read=254\n"
            "Planning Time: 0.089 ms\n"
            "Execution Time: 3.845 ms\n"
        )
        m = parse_explain_plan(plan)
        assert m.scan_type == "Seq Scan"
        assert m.index_name is None
        assert m.heap_fetches is None
        assert m.shared_hit_blocks == 12
        assert m.shared_read_blocks == 254
        assert m.planning_time_ms == pytest.approx(0.089)
        assert m.execution_time_ms == pytest.approx(3.845)
        assert m.actual_rows == 1000

    def test_empty_plan_returns_none_fields(self) -> None:
        m = parse_explain_plan("")
        assert m.scan_type is None
        assert m.execution_time_ms is None
        assert m.shared_hit_blocks is None


class TestUrlAndDbHelpers:
    def test_url_normalization_and_redaction(self) -> None:
        raw = "postgresql+psycopg://bench:supersecret@127.0.0.1:5432/postgres"
        assert to_psycopg_url(raw) == "postgresql://bench:supersecret@127.0.0.1:5432/postgres"
        assert to_sqlalchemy_pg_url(to_psycopg_url(raw)) == raw
        swapped = replace_database_name(raw, "p2pg_tpl_pure")
        assert swapped.endswith("/p2pg_tpl_pure")
        assert "supersecret" not in redact_url(swapped)
        assert "bench:***@" in redact_url(swapped)

    def test_validate_db_name_rejects_injection(self) -> None:
        assert validate_db_name("p2pg_run_e1_single_c4_r1") == "p2pg_run_e1_single_c4_r1"
        with pytest.raises(ValueError):
            validate_db_name("bad; DROP DATABASE postgres;")
        with pytest.raises(ValueError):
            validate_db_name("123starts_with_digit")


class TestCompareAndMarkdownGenerator:
    def test_compare_ab_runs_enforces_alternating_order(self, tmp_path: Path) -> None:
        runs_dir = tmp_path / "runs"
        for arm, vals in [("aaa", (100.0, 110.0, 120.0)), ("bbb", (40.0, 45.0, 50.0))]:
            for r_num, p95 in enumerate(vals, 1):
                for sc, fx, c in AB_CORE_MATRIX:
                    folder = runs_dir / arm / f"{sc}-{fx}" / f"c{c}" / f"r{r_num}"
                    folder.mkdir(parents=True)
                    # Round 1 & 3: A before B; Round 2: B before A.
                    ts = r_num * 10 + int((arm == "bbb") == (r_num % 2 == 1))
                    meta = {
                        "app": arm,
                        "session": "sess1",
                        "scenario": sc,
                        "fixture": fx,
                        "concurrency": c,
                        "round": r_num,
                        "runner": "runsha",
                        "image": "imgsha",
                        "threads": {"OMP_NUM_THREADS": "1"},
                        "cpu_count": 4,
                        "measured_at": ts,
                        "p50_ms": p95 * 0.8,
                        "p95_ms": p95,
                        "p99_ms": p95 * 1.1,
                        "rps": 1000.0 / p95,
                        "success_rps": 1000.0 / p95,
                        "rss_kib": 500000 if arm == "aaa" else 300000,
                        "http_errors": 0,
                        "passed": True,
                    }
                    (folder / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")

        table_csv = tmp_path / "ab-pg-comparison.csv"
        rows = compare_ab_runs(
            output_dir=runs_dir,
            session_id="sess1",
            arm_a="aaa",
            arm_b="bbb",
            table_path=table_csv,
            strict_matrix=True,
        )
        assert table_csv.is_file()
        p95_e1_c4 = next(
            r
            for r in rows
            if (r["scenario"], r["fixture"], r["c"], r["metric"]) == ("E1", "single", 4, "p95_ms")
        )
        assert p95_e1_c4["a_median"] == 110.0
        assert p95_e1_c4["b_median"] == 45.0
        assert p95_e1_c4["pct_change"] == pytest.approx((45.0 - 110.0) / 110.0 * 100.0)
        assert p95_e1_c4["improvement_percent"] == pytest.approx((110.0 - 45.0) / 110.0 * 100.0)
        assert p95_e1_c4["all_oracles_pass"] is True

        # Reject wrong order on round 2.
        bad_meta_path = runs_dir / "aaa" / "E1-single" / "c1" / "r2" / "metadata.json"
        bad_meta = json.loads(bad_meta_path.read_text(encoding="utf-8"))
        bad_meta["measured_at"] = 1.0  # earlier than bbb in even round 2!
        bad_meta_path.write_text(json.dumps(bad_meta), encoding="utf-8")
        with pytest.raises(ValueError, match="alternating A/B order"):
            compare_ab_runs(
                output_dir=runs_dir,
                session_id="sess1",
                arm_a="aaa",
                arm_b="bbb",
                table_path=tmp_path / "bad.csv",
            )

    def test_vietnamese_formatters_and_markdown_summary(self, tmp_path: Path) -> None:
        assert format_vn_float(1234.567) == "1.234,57"
        assert format_vn_int(928456) == "928.456"
        assert format_vn_pct_change(570.36, 221.76) == "−61,12%"
        assert format_vn_pct_change(9.11, 26.42) == "+190,01%"

        ab_csv = tmp_path / "ab.csv"
        with ab_csv.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=["scenario", "fixture", "c", "metric", "a_median", "b_median"],
            )
            writer.writeheader()
            for metric, a_med, b_med in (
                ("p95_ms", "570.36", "221.76"),
                ("p99_ms", "599.68", "253.98"),
                ("rps", "9.11", "26.42"),
                ("rss_kib", "928456", "536164"),
            ):
                writer.writerow(
                    {
                        "scenario": "E1",
                        "fixture": "single",
                        "c": "4",
                        "metric": metric,
                        "a_median": a_med,
                        "b_median": b_med,
                    }
                )
        with ab_csv.open(encoding="utf-8") as handle:
            ab_rows = list(csv.DictReader(handle))

        md = build_markdown_summary(
            ab_rows=ab_rows,
            explain_data={
                "cases": [
                    {
                        "fixture": "pure",
                        "arm": "base_0002",
                        "metrics": {
                            "scan_type": "Seq Scan",
                            "index_name": None,
                            "heap_fetches": None,
                            "shared_hit_blocks": 12,
                            "shared_read_blocks": 254,
                            "execution_time_ms": 3.845,
                        },
                    },
                    {
                        "fixture": "pure",
                        "arm": "phase2_head",
                        "metrics": {
                            "scan_type": "Index Only Scan",
                            "index_name": "ix_face_profiles_model_dim_id",
                            "heap_fetches": 0,
                            "shared_hit_blocks": 7,
                            "shared_read_blocks": 0,
                            "execution_time_ms": 0.218,
                        },
                    },
                ]
            },
            bulkhead_data={
                "modes": {
                    "bulkhead_on": {
                        "get": {"p95_ms": 18.4, "p99_ms": 25.1},
                        "post": {
                            "p95_201_ms": 240.0,
                            "p99_201_ms": 280.0,
                            "goodput_201_rps": 19.5,
                            "rejection_503_rate_pct": 35.2,
                        },
                    }
                }
            },
            small_pool_data={
                "arms": {
                    "phase2": {
                        "get": {"p95_ms": 15.2, "p99_ms": 21.0, "error_count": 0},
                        "post": {"p95_201_ms": 210.0},
                        "lazy_embedder": {"embedder_initialized_on_get": False},
                    }
                }
            },
            security_data={
                "actors": {
                    "spam_device": {
                        "total": 300,
                        "statuses": {"201": 10, "429": 290},
                        "status_401_rate_pct": 0.0,
                        "status_429_rate_pct": 96.67,
                        "p95_ms": 5.4,
                    }
                }
            },
            metadata={
                "pg_version": "PostgreSQL 16.4",
                "cpu": "Intel Xeon 2.20 GHz",
                "cpu_count": 4,
                "ram": "32880128 kB",
                "base_sha": pg_bench.BASE_SHA,
                "phase2_sha": "abcdef123456",
            },
        )
        assert "570,36" in md
        assert "221,76" in md
        assert "−61,12%" in md
        assert "928.456" in md
        assert "Index Only Scan" in md
        assert "ix_face_profiles_model_dim_id" in md
        assert "HTTP 201 thành công" in md
        assert "Không (0 lần)" in md
        assert "96,67%" in md


class TestNotebookAndCli:
    def test_kaggle_notebook_is_valid_json_and_python(self) -> None:
        assert NOTEBOOK_PATH.is_file(), f"Missing notebook at {NOTEBOOK_PATH}"
        nb = json.loads(NOTEBOOK_PATH.read_text(encoding="utf-8"))
        assert nb["nbformat"] == 4
        assert isinstance(nb["cells"], list) and len(nb["cells"]) >= 8

        seen_ids: set[str] = set()
        full_source: list[str] = []
        for cell in nb["cells"]:
            assert cell["cell_type"] in ("code", "markdown")
            cell_id = cell.get("id")
            assert isinstance(cell_id, str) and cell_id not in seen_ids
            seen_ids.add(cell_id)
            src = "".join(cell["source"])
            full_source.append(src)
            if cell["cell_type"] == "code":
                # Strip any Jupyter shell magics before verifying Python AST syntax.
                py_lines = [
                    line for line in src.splitlines() if not line.lstrip().startswith(("!", "%"))
                ]
                ast.parse("\n".join(py_lines))

        joined = "\n".join(full_source)
        for required_token in (
            "postgresql-16",
            "scripts.phase2_pg_bench",
            "prepare",
            "explain",
            "ab-core",
            "bulkhead",
            "small-pool",
            "security",
            "summarize",
            pg_bench.BASE_SHA,
        ):
            assert required_token in joined, f"Notebook missing expected step: {required_token}"

    def test_embedded_probe_scripts_are_valid_python(self) -> None:
        ast.parse(pg_bench._BASE_POOL_BOOTSTRAP)
        ast.parse(pg_bench._MACHINE_PROBE_SCRIPT)
        ast.parse(pg_bench._LAZY_EMBEDDER_PROBE_SCRIPT)

    def test_feature_flag_env_names_match_app_settings(self) -> None:
        from app.core.config import Settings

        fields = set(Settings.model_fields)
        for env_name in (
            "REQUIRE_DEVICE_KEY",
            "RATE_LIMIT_ENABLED",
            "RATE_LIMIT_REQUESTS",
            "RATE_LIMIT_WINDOW_SECONDS",
            "INFERENCE_BULKHEAD_ENABLED",
            "INFERENCE_MAX_CONCURRENT",
            "INFERENCE_WAIT_MS",
            "DB_POOL_SIZE",
            "DB_MAX_OVERFLOW",
            "DB_POOL_TIMEOUT_SECONDS",
        ):
            assert env_name.lower() in fields, f"{env_name} missing from app.core.config.Settings"

    def test_cli_parser_covers_all_subcommands(self) -> None:
        parser = build_parser()
        cases = [
            [
                "prepare",
                "--app",
                "/tmp/base",
                "--python",
                "/tmp/py",
                "--pg-admin-url",
                "postgresql://u:p@127.0.0.1:5432/postgres",
                "--fixtures",
                "/tmp/fx",
            ],
            [
                "run-cell",
                "--app",
                "/tmp/base",
                "--python",
                "/tmp/py",
                "--pg-admin-url",
                "postgresql://u:p@127.0.0.1:5432/postgres",
                "--fixtures",
                "/tmp/fx",
                "--output",
                "/tmp/out",
                "--session",
                "s1",
                "--scenario",
                "E1",
                "--c",
                "4",
                "--round",
                "1",
            ],
            [
                "compare",
                "--output",
                "/tmp/out",
                "--session",
                "s1",
                "--a",
                "aaa",
                "--b",
                "bbb",
                "--table",
                "/tmp/ab.csv",
            ],
            [
                "ab-core",
                "--base-app",
                "/tmp/base",
                "--base-python",
                "/tmp/py1",
                "--phase2-app",
                "/tmp/p2",
                "--phase2-python",
                "/tmp/py2",
                "--pg-admin-url",
                "postgresql://u:p@127.0.0.1:5432/postgres",
                "--fixtures",
                "/tmp/fx",
                "--runs-dir",
                "/tmp/runs",
                "--table",
                "/tmp/ab.csv",
                "--session",
                "s1",
            ],
            [
                "explain",
                "--base-app",
                "/tmp/base",
                "--phase2-app",
                "/tmp/p2",
                "--phase2-python",
                "/tmp/py2",
                "--pg-admin-url",
                "postgresql://u:p@127.0.0.1:5432/postgres",
                "--fixtures",
                "/tmp/fx",
                "--output",
                "/tmp/out",
            ],
            [
                "bulkhead",
                "--app",
                "/tmp/p2",
                "--python",
                "/tmp/py2",
                "--pg-admin-url",
                "postgresql://u:p@127.0.0.1:5432/postgres",
                "--fixtures",
                "/tmp/fx",
                "--output",
                "/tmp/out",
            ],
            [
                "small-pool",
                "--base-app",
                "/tmp/base",
                "--base-python",
                "/tmp/py1",
                "--phase2-app",
                "/tmp/p2",
                "--phase2-python",
                "/tmp/py2",
                "--pg-admin-url",
                "postgresql://u:p@127.0.0.1:5432/postgres",
                "--fixtures",
                "/tmp/fx",
                "--output",
                "/tmp/out",
            ],
            [
                "security",
                "--app",
                "/tmp/p2",
                "--python",
                "/tmp/py2",
                "--pg-admin-url",
                "postgresql://u:p@127.0.0.1:5432/postgres",
                "--fixtures",
                "/tmp/fx",
                "--output",
                "/tmp/out",
            ],
            ["summarize", "--results-dir", "/tmp/res", "--output", "/tmp/res/summary-vi.md"],
        ]
        for argv in cases:
            parsed = parser.parse_args(argv)
            assert parsed.action == argv[0]
