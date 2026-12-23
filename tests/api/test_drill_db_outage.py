# db outage drill script tests
# - happy path detects 503, recovers to 200, no app restart, writes csv and json
# - fails if /health/live fails or app restarts
# - times out if /health/ready never returns 503, still restarts db
# - --dry-run cli exits 0 without docker

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from scripts.drill_db_outage import ProbeResult, run_drill
from scripts.drill_db_outage import main as drill_main


def test_drill_db_outage_happy_path_writes_csv_and_json(tmp_path: Path) -> None:
    clock = {"now": 0.0}
    actions: list[str] = []
    db_up = {"value": True}
    transition_polls = {"count": 0}

    def clock_fn() -> float:
        return clock["now"]

    def sleep_fn(dt: float) -> None:
        clock["now"] += dt

    def compose_action_fn(action: str) -> None:
        actions.append(action)
        db_up["value"] = action == "start"
        transition_polls["count"] = 0

    def probe_fn(url: str, _timeout: float) -> ProbeResult:
        if url.endswith("/health/live"):
            return ProbeResult(status_code=200, latency_ms=1.2)
        transition_polls["count"] += 1
        if not db_up["value"]:
            code = 503 if transition_polls["count"] >= 2 else 200
            return ProbeResult(status_code=code, latency_ms=2.5)
        if actions and actions[-1] == "start" and transition_polls["count"] < 2:
            return ProbeResult(status_code=503, latency_ms=2.5)
        return ProbeResult(status_code=200, latency_ms=1.8)

    output_dir = tmp_path / "drill_out"
    summary, timeline = run_drill(
        poll_interval_seconds=0.25,
        outage_seconds=1.0,
        output_dir=output_dir,
        probe_fn=probe_fn,
        compose_action_fn=compose_action_fn,
        restart_count_fn=lambda: 0,
        sleep_fn=sleep_fn,
        clock_fn=clock_fn,
    )

    assert actions == ["stop", "start"]
    assert summary.passed is True
    assert summary.failure_reason is None
    assert summary.detection_seconds == pytest.approx(0.25)
    assert summary.recovery_seconds == pytest.approx(0.25)
    assert summary.live_failed_samples == 0
    assert summary.ready_503_samples >= 2
    assert summary.restart_count_delta == 0

    phases = [row.phase for row in timeline]
    assert phases[0] == "baseline"
    assert "detecting_outage" in phases
    assert "outage_hold" in phases
    assert phases[-1] == "recovering"

    csv_path = output_dir / "timeline.csv"
    json_path = output_dir / "summary.json"
    assert csv_path.is_file()
    assert json_path.is_file()

    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == len(timeline)
    assert rows[0]["phase"] == "baseline"

    loaded_summary = json.loads(json_path.read_text(encoding="utf-8"))
    assert loaded_summary["passed"] is True
    assert loaded_summary["detection_seconds"] == pytest.approx(0.25)


def test_drill_db_outage_detects_liveness_failure_and_container_restart() -> None:
    clock = {"now": 0.0}
    restarts = {"count": 0}
    db_up = {"value": True}

    def compose_action_fn(action: str) -> None:
        db_up["value"] = action == "start"
        if action == "stop":
            restarts["count"] = 1

    def probe_fn(url: str, _timeout: float) -> ProbeResult:
        if url.endswith("/health/live"):
            return ProbeResult(status_code=500 if not db_up["value"] else 200, latency_ms=1.0)
        return ProbeResult(status_code=200 if db_up["value"] else 503, latency_ms=1.0)

    def sleep_fn(dt: float) -> None:
        clock["now"] += dt

    summary, _ = run_drill(
        poll_interval_seconds=0.25,
        outage_seconds=0.5,
        probe_fn=probe_fn,
        compose_action_fn=compose_action_fn,
        restart_count_fn=lambda: restarts["count"],
        sleep_fn=sleep_fn,
        clock_fn=lambda: clock["now"],
    )

    assert summary.passed is False
    assert summary.live_failed_samples > 0
    assert summary.restart_count_delta == 1
    assert summary.failure_reason is not None
    assert "/health/live failed" in summary.failure_reason
    assert "restarted" in summary.failure_reason


def test_drill_db_outage_times_out_when_ready_never_returns_503() -> None:
    clock = {"now": 0.0}
    actions: list[str] = []

    def sleep_fn(dt: float) -> None:
        clock["now"] += dt

    summary, _ = run_drill(
        poll_interval_seconds=0.25,
        outage_seconds=0.5,
        detect_timeout_seconds=0.5,
        probe_fn=lambda _url, _timeout: ProbeResult(status_code=200, latency_ms=1.0),
        compose_action_fn=lambda action: actions.append(action),
        restart_count_fn=lambda: 0,
        sleep_fn=sleep_fn,
        clock_fn=lambda: clock["now"],
    )

    # always restart postgres in finally even on timeout
    assert actions == ["stop", "start"]
    assert summary.passed is False
    assert summary.detection_seconds is None
    assert summary.failure_reason is not None
    assert "Timed out" in summary.failure_reason


def test_drill_db_outage_dry_run_cli(tmp_path: Path) -> None:
    output_dir = tmp_path / "dry_run"
    exit_code = drill_main(["--dry-run", "--output", str(output_dir)])
    assert exit_code == 0
