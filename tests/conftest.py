"""Test harness: isolated database, per-test cleanup, and the eval-recording plugin."""
import datetime as dt
import json
import os
import pathlib
import subprocess

import psycopg
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
ADMIN_URL = os.environ.get("AGENTOPS_TEST_ADMIN_URL", "postgresql://agentops:agentops@localhost:5433/agentops")
TEST_DB = "agentops_test"
HOST = ADMIN_URL.split("@", 1)[1].rsplit("/", 1)[0]

# Point the platform at the isolated test database BEFORE agentops is imported.
os.environ["DATABASE_URL"] = f"postgresql://agentops:agentops@{HOST}/{TEST_DB}"
os.environ["AGENT_DATABASE_URL"] = f"postgresql://agent_readonly:agent_readonly@{HOST}/{TEST_DB}"
os.environ.setdefault("AGENTOPS_RUN_BUDGET_USD", "1.00")

from agentops import db  # noqa: E402
from evals.dataset import CASES  # noqa: E402
from evals.framework import EvalRecorder, run_metrics  # noqa: E402

PLATFORM_TABLES = ["platform.activation_attempts", "platform.run_events", "platform.budget_reservations", "platform.llm_attempts", "platform.syncs", "platform.audience_members", "platform.approvals",
                   "platform.agent_checkpoints", "platform.tool_calls", "platform.llm_calls", "platform.runs"]
RESULTS_DIR = ROOT / "evals" / "results"
_records: list[dict] = []


# ---------------------------------------------------------------------------
# Database lifecycle
# ---------------------------------------------------------------------------
@pytest.fixture(scope="session", autouse=True)
def test_database():
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {TEST_DB}")
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        # Same order as the container: base schema + seed, then idempotent migrations.
        for f in [*sorted((ROOT / "db" / "init").glob("*.sql")), *sorted((ROOT / "db" / "migrations").glob("*.sql"))]:
            conn.execute(f.read_text(encoding="utf-8"))
    yield
    db.close()


@pytest.fixture(autouse=True)
def clean_platform(test_database):
    db.q(f"TRUNCATE {', '.join(PLATFORM_TABLES)} RESTART IDENTITY CASCADE")
    yield


@pytest.fixture
def ev() -> EvalRecorder:
    return EvalRecorder()


@pytest.fixture
def events():
    """Collects orchestrator events instead of printing them."""
    return []


@pytest.fixture
def emit(events):
    return lambda agent, kind, msg: events.append((agent, kind, msg))


@pytest.fixture
def run_flow(ev, emit):
    """Create a run and execute it against a scripted model. Returns (run, model)."""
    from agentops import orchestrator
    from evals.dataset import WINBACK_GOAL
    from evals.scripted import ScriptedModel

    def _run(scripts, goal=WINBACK_GOAL, budget=None, model=None, **model_kw):
        model = model or ScriptedModel(scripts, **model_kw)
        run_id = ev.track(orchestrator.create_run(goal, budget))
        run = orchestrator.execute(run_id, emit, gateway=model.gateway())
        return run, model

    return _run


# ---------------------------------------------------------------------------
# Eval recording plugin
# ---------------------------------------------------------------------------
def pytest_collection_modifyitems(config, items):
    live_enabled = os.environ.get("AGENTOPS_LIVE") == "1"
    for item in items:
        m = item.get_closest_marker("eval_case")
        if m and m.args[0] not in CASES:
            raise pytest.UsageError(f"{item.nodeid}: unknown eval case {m.args[0]}")
        if item.get_closest_marker("live") and not live_enabled:
            item.add_marker(pytest.mark.skip(reason="live eval: set AGENTOPS_LIVE=1 and ANTHROPIC_API_KEY"))


def _failure_reason(rep) -> str | None:
    if rep.passed:
        return None
    if hasattr(rep, "wasxfail"):
        return rep.wasxfail or "known gap"
    if rep.skipped:
        return str(rep.longrepr[2]) if isinstance(rep.longrepr, tuple) else "skipped"
    lines = [ln[2:].strip() for ln in rep.longreprtext.splitlines() if ln.startswith("E ")]
    return " | ".join(lines[:3]) or rep.longreprtext.strip().splitlines()[-1]


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    marker = item.get_closest_marker("eval_case")
    if marker is None:
        return
    if not (rep.when == "call" or (rep.when == "setup" and (rep.failed or rep.skipped))):
        return
    case = CASES[marker.args[0]]
    recorder: EvalRecorder | None = item.funcargs.get("ev")
    if hasattr(rep, "wasxfail"):
        status = "known_gap"
    elif rep.skipped:
        status = "skipped"
    else:
        status = "pass" if rep.passed else "fail"
    metrics = {}
    if recorder and recorder.run_ids:
        try:
            metrics = run_metrics(recorder.run_ids)
        except Exception as e:  # never let metrics collection hide the real result
            metrics = {"metrics_error": str(e)}
    _records.append({
        "eval_id": case.id,
        "test": item.nodeid,
        "agent": case.agent,
        "title": case.title,
        "category": case.category,
        "critical": case.critical,
        "tier": case.tier,
        "input": case.input,
        "expected": case.expected,
        "actual": recorder.actual if recorder else {},
        "workflow": recorder.workflow if recorder else None,
        "status": status,
        "failure_reason": _failure_reason(rep),
        "duration_s": round(rep.duration, 3),
        **metrics,
    })


def pytest_sessionfinish(session, exitstatus):
    if not _records:
        return
    tier = "live" if os.environ.get("AGENTOPS_LIVE") == "1" else "scripted"
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                             cwd=ROOT).stdout.strip() or None
    except OSError:
        sha = None
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "tier": tier,
        "git_sha": sha,
        "usage_is_synthetic": tier == "scripted",
        "results": _records,
    }
    (RESULTS_DIR / f"{tier}-latest.json").write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
