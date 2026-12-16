"""Run a PostgreSQL outage and recovery drill against a Docker Compose stack.

Polls ``/health/live`` and ``/health/ready`` while stopping and restarting the
``postgres`` service, asserting that liveness stays HTTP 200, readiness transitions
to HTTP 503 and back to HTTP 200, and the ``app`` container does not restart.
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

TIMELINE_FIELDS = (
    "timestamp_utc",
    "elapsed_s",
    "phase",
    "live_status",
    "live_latency_ms",
    "ready_status",
    "ready_latency_ms",
    "app_restart_count",
    "error",
)


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Outcome of a single HTTP health probe."""

    status_code: int | None
    latency_ms: float
    error: str | None = None


@dataclass(frozen=True, slots=True)
class TimelineRow:
    """One sampled observation across live, ready, and container restart probes."""

    timestamp_utc: str
    elapsed_s: float
    phase: str
    live_status: int | None
    live_latency_ms: float
    ready_status: int | None
    ready_latency_ms: float
    app_restart_count: int | None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class DrillSummary:
    """Aggregated result and SLA timings for one outage/recovery drill."""

    passed: bool
    dry_run: bool
    base_url: str
    db_service: str
    app_service: str
    poll_interval_seconds: float
    outage_seconds: float
    started_at_utc: str
    finished_at_utc: str
    detection_seconds: float | None
    recovery_seconds: float | None
    total_samples: int
    live_ok_samples: int
    live_failed_samples: int
    ready_503_samples: int
    initial_restart_count: int | None
    final_restart_count: int | None
    restart_count_delta: int | None
    failure_reason: str | None = None


ProbeFn = Callable[[str, float], ProbeResult]
ComposeActionFn = Callable[[str], None]
RestartCountFn = Callable[[], int | None]
SleepFn = Callable[[float], None]
ClockFn = Callable[[], float]


def http_probe(url: str, timeout_seconds: float) -> ProbeResult:
    """Execute a lightweight GET probe without raising on non-2xx responses."""
    started = time.perf_counter()
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            status = int(response.status)
        latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
        return ProbeResult(status_code=status, latency_ms=latency_ms)
    except urllib.error.HTTPError as exc:
        latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
        return ProbeResult(status_code=int(exc.code), latency_ms=latency_ms)
    except Exception as exc:
        latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
        return ProbeResult(
            status_code=None,
            latency_ms=latency_ms,
            error=type(exc).__name__,
        )


def make_docker_compose_action(
    compose_file: Path,
    db_service: str,
) -> ComposeActionFn:
    """Create a callable that stops or starts the database service via Docker Compose."""

    def _run_action(action: str) -> None:
        if action not in {"stop", "start"}:
            raise ValueError(f"Unsupported compose action: {action}")
        subprocess.run(
            ["docker", "compose", "-f", str(compose_file), action, db_service],
            check=True,
            capture_output=True,
            text=True,
        )

    return _run_action


def make_docker_restart_counter(
    compose_file: Path,
    app_service: str,
) -> RestartCountFn:
    """Create a callable that reads the app container's RestartCount from Docker."""

    def _read_restart_count() -> int | None:
        ps = subprocess.run(
            ["docker", "compose", "-f", str(compose_file), "ps", "-q", app_service],
            check=True,
            capture_output=True,
            text=True,
        )
        container_id = ps.stdout.strip().splitlines()[0] if ps.stdout.strip() else ""
        if not container_id:
            return None
        inspected = subprocess.run(
            ["docker", "inspect", "-f", "{{.RestartCount}}", container_id],
            check=True,
            capture_output=True,
            text=True,
        )
        return int(inspected.stdout.strip())

    return _read_restart_count


def _build_dry_run_hooks() -> tuple[ProbeFn, ComposeActionFn, RestartCountFn, SleepFn, ClockFn]:
    """Build deterministic in-memory hooks for --dry-run execution without Docker."""
    state: dict[str, object] = {
        "now": 0.0,
        "db_running": True,
        "polls_since_transition": 0,
        "restart_count": 0,
    }

    def clock_fn() -> float:
        return float(state["now"])

    def sleep_fn(seconds: float) -> None:
        state["now"] = float(state["now"]) + max(0.0, seconds)

    def compose_action_fn(action: str) -> None:
        if action == "stop":
            state["db_running"] = False
            state["polls_since_transition"] = 0
        elif action == "start":
            state["db_running"] = True
            state["polls_since_transition"] = 0
        else:
            raise ValueError(f"Unsupported action: {action}")

    def probe_fn(url: str, _timeout_seconds: float) -> ProbeResult:
        if url.endswith("/health/live"):
            return ProbeResult(status_code=200, latency_ms=1.0)
        if url.endswith("/health/ready"):
            db_running = bool(state["db_running"])
            polls = int(state["polls_since_transition"])
            state["polls_since_transition"] = polls + 1
            if not db_running:
                status = 503 if polls >= 1 else 200
            else:
                status = 200 if polls >= 1 or float(state["now"]) == 0.0 else 503
            return ProbeResult(status_code=status, latency_ms=2.0)
        return ProbeResult(status_code=404, latency_ms=1.0)

    def restart_count_fn() -> int | None:
        return int(state["restart_count"])

    return probe_fn, compose_action_fn, restart_count_fn, sleep_fn, clock_fn


def _write_artifacts(
    output_dir: Path,
    timeline: Sequence[TimelineRow],
    summary: DrillSummary,
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / "timeline.csv"
    json_path = output_dir / "summary.json"

    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=TIMELINE_FIELDS)
        writer.writeheader()
        for row in timeline:
            writer.writerow(asdict(row))

    with json_path.open("w", encoding="utf-8") as handle:
        json.dump(asdict(summary), handle, indent=2, allow_nan=False)
        handle.write("\n")

    return csv_path, json_path


def run_drill(
    *,
    base_url: str = "http://127.0.0.1:8000",
    db_service: str = "postgres",
    app_service: str = "app",
    poll_interval_seconds: float = 0.25,
    outage_seconds: float = 5.0,
    probe_timeout_seconds: float = 2.0,
    detect_timeout_seconds: float = 30.0,
    recover_timeout_seconds: float = 60.0,
    output_dir: Path | None = None,
    dry_run: bool = False,
    probe_fn: ProbeFn | None = None,
    compose_action_fn: ComposeActionFn | None = None,
    restart_count_fn: RestartCountFn | None = None,
    sleep_fn: SleepFn | None = None,
    clock_fn: ClockFn | None = None,
    compose_file: Path = Path("compose.yaml"),
) -> tuple[DrillSummary, list[TimelineRow]]:
    """Execute the database outage/recovery drill and optionally persist artifacts."""
    if poll_interval_seconds <= 0:
        raise ValueError("poll_interval_seconds must be positive")
    if outage_seconds < 0:
        raise ValueError("outage_seconds must be non-negative")

    if dry_run:
        d_probe, d_compose, d_restart, d_sleep, d_clock = _build_dry_run_hooks()
        probe_fn = probe_fn or d_probe
        compose_action_fn = compose_action_fn or d_compose
        restart_count_fn = restart_count_fn or d_restart
        sleep_fn = sleep_fn or d_sleep
        clock_fn = clock_fn or d_clock
    else:
        probe_fn = probe_fn or http_probe
        compose_action_fn = compose_action_fn or make_docker_compose_action(
            compose_file,
            db_service,
        )
        restart_count_fn = restart_count_fn or make_docker_restart_counter(
            compose_file,
            app_service,
        )
        sleep_fn = sleep_fn or time.sleep
        clock_fn = clock_fn or time.monotonic

    normalized_base = base_url.rstrip("/")
    live_url = f"{normalized_base}/health/live"
    ready_url = f"{normalized_base}/health/ready"

    started_at_utc = datetime.now(UTC).isoformat()
    drill_start = clock_fn()
    timeline: list[TimelineRow] = []

    def sample(phase: str) -> TimelineRow:
        live = probe_fn(live_url, probe_timeout_seconds)
        ready = probe_fn(ready_url, probe_timeout_seconds)
        restarts = restart_count_fn()
        errors = [e for e in (live.error, ready.error) if e]
        row = TimelineRow(
            timestamp_utc=datetime.now(UTC).isoformat(),
            elapsed_s=round(clock_fn() - drill_start, 3),
            phase=phase,
            live_status=live.status_code,
            live_latency_ms=live.latency_ms,
            ready_status=ready.status_code,
            ready_latency_ms=ready.latency_ms,
            app_restart_count=restarts,
            error="; ".join(errors) if errors else None,
        )
        timeline.append(row)
        return row

    failure_reasons: list[str] = []
    detection_seconds: float | None = None
    recovery_seconds: float | None = None
    db_stopped = False

    initial_restart_count = restart_count_fn()
    baseline = sample("baseline")
    if baseline.live_status != 200 or baseline.ready_status != 200:
        failure_reasons.append(
            f"Baseline unhealthy (live={baseline.live_status}, ready={baseline.ready_status})"
        )

    if not failure_reasons:
        stop_started = clock_fn()
        compose_action_fn("stop")
        db_stopped = True

        try:
            while True:
                row = sample("detecting_outage")
                if row.ready_status == 503:
                    detection_seconds = round(clock_fn() - stop_started, 3)
                    break
                if (clock_fn() - stop_started) >= detect_timeout_seconds:
                    failure_reasons.append(
                        f"Timed out after {detect_timeout_seconds}s waiting for /health/ready=503"
                    )
                    break
                sleep_fn(poll_interval_seconds)

            if detection_seconds is not None and outage_seconds > 0:
                hold_deadline = clock_fn() + outage_seconds
                while clock_fn() < hold_deadline:
                    sleep_fn(min(poll_interval_seconds, max(0.0, hold_deadline - clock_fn())))
                    sample("outage_hold")
        finally:
            if db_stopped:
                start_started = clock_fn()
                compose_action_fn("start")
                db_stopped = False

                while True:
                    row = sample("recovering")
                    if row.ready_status == 200:
                        recovery_seconds = round(clock_fn() - start_started, 3)
                        break
                    if (clock_fn() - start_started) >= recover_timeout_seconds:
                        failure_reasons.append(
                            f"Timed out after {recover_timeout_seconds}s waiting for "
                            "/health/ready=200"
                        )
                        break
                    sleep_fn(poll_interval_seconds)

    final_restart_count = restart_count_fn()
    restart_count_delta = (
        final_restart_count - initial_restart_count
        if initial_restart_count is not None and final_restart_count is not None
        else None
    )

    live_ok_samples = sum(1 for row in timeline if row.live_status == 200)
    live_failed_samples = len(timeline) - live_ok_samples
    ready_503_samples = sum(1 for row in timeline if row.ready_status == 503)

    if live_failed_samples > 0:
        failure_reasons.append(
            f"/health/live failed on {live_failed_samples}/{len(timeline)} samples"
        )
    if restart_count_delta is not None and restart_count_delta > 0:
        failure_reasons.append(
            f"App container restarted {restart_count_delta} time(s) during drill"
        )

    summary = DrillSummary(
        passed=not failure_reasons,
        dry_run=dry_run,
        base_url=normalized_base,
        db_service=db_service,
        app_service=app_service,
        poll_interval_seconds=poll_interval_seconds,
        outage_seconds=outage_seconds,
        started_at_utc=started_at_utc,
        finished_at_utc=datetime.now(UTC).isoformat(),
        detection_seconds=detection_seconds,
        recovery_seconds=recovery_seconds,
        total_samples=len(timeline),
        live_ok_samples=live_ok_samples,
        live_failed_samples=live_failed_samples,
        ready_503_samples=ready_503_samples,
        initial_restart_count=initial_restart_count,
        final_restart_count=final_restart_count,
        restart_count_delta=restart_count_delta,
        failure_reason="; ".join(failure_reasons) if failure_reasons else None,
    )

    if output_dir is not None:
        _write_artifacts(output_dir, timeline, summary)

    return summary, timeline


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a PostgreSQL outage and recovery drill against Docker Compose.",
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8000",
        help="Base URL of the running application (default: http://127.0.0.1:8000)",
    )
    parser.add_argument(
        "--compose-file",
        type=Path,
        default=Path("compose.yaml"),
        help="Path to the Docker Compose file (default: compose.yaml)",
    )
    parser.add_argument(
        "--db-service",
        default="postgres",
        help="Docker Compose database service name (default: postgres)",
    )
    parser.add_argument(
        "--app-service",
        default="app",
        help="Docker Compose application service name (default: app)",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=0.25,
        help="Polling interval in seconds (default: 0.25)",
    )
    parser.add_argument(
        "--outage-seconds",
        type=float,
        default=5.0,
        help="Seconds to hold PostgreSQL stopped after 503 detection (default: 5.0)",
    )
    parser.add_argument(
        "--probe-timeout",
        type=float,
        default=2.0,
        help="Per-probe HTTP timeout in seconds (default: 2.0)",
    )
    parser.add_argument(
        "--detect-timeout",
        type=float,
        default=30.0,
        help="Max seconds to wait for /health/ready=503 (default: 30.0)",
    )
    parser.add_argument(
        "--recover-timeout",
        type=float,
        default=60.0,
        help="Max seconds to wait for /health/ready=200 after restart (default: 60.0)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("artifacts/db_outage_drill"),
        help="Directory where timeline.csv and summary.json are saved",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate outage and recovery in-memory without Docker or HTTP calls",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    summary, _ = run_drill(
        base_url=args.base_url,
        compose_file=args.compose_file,
        db_service=args.db_service,
        app_service=args.app_service,
        poll_interval_seconds=args.poll_interval,
        outage_seconds=args.outage_seconds,
        probe_timeout_seconds=args.probe_timeout,
        detect_timeout_seconds=args.detect_timeout,
        recover_timeout_seconds=args.recover_timeout,
        output_dir=args.output,
        dry_run=args.dry_run,
    )
    print(json.dumps(asdict(summary), indent=2))
    return 0 if summary.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
