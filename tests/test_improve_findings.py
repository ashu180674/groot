"""What `groot improve analyze` makes of the logs, and what a coding agent is told."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from groot.config import Settings
from groot.domain.improvement import Finding, FindingState
from groot.errors import ToolError
from groot.servers.improve.analysis import analyse, brief, pick, report_problem, why_not
from groot.storage.improvements import ImprovementStore
from groot.storage.trace import open_trace_db
from tests.improve_kit import log_question

NOW = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
WEEK = timedelta(days=7)


@pytest.fixture
def store() -> ImprovementStore:
    return ImprovementStore(None)


def by_title(store: ImprovementStore) -> dict[str, Finding]:
    return {finding.title: finding for finding in store.findings()}


def write_log(settings: Settings, *lines: str) -> None:
    folder = settings.data_dir / "logs"
    folder.mkdir(exist_ok=True)
    (folder / "serve.log").write_text("\n".join(lines) + "\n")


def test_failures_and_slow_spots_become_findings_with_evidence(
    settings: Settings, store: ImprovementStore
) -> None:
    # Arrange
    for hours in (1, 2, 3):
        log_question(settings, NOW - hours * HOUR, {}, outcome="error")
    log_question(settings, NOW - HOUR, {"model": (24000, 6)}, latency_ms=25000)
    log_question(settings, NOW - HOUR, {}, outcome="max_rounds")
    log_question(settings, NOW - HOUR, {"model": (500, 1)})

    # Act
    scanned = analyse(settings, store, NOW)

    # Assert
    found = by_title(store)
    assert scanned.requests == 6
    assert found["Request failure"].kind == "bug"
    assert found["Request failure"].occurrences == 3
    assert found["Request failure"].severity == "high"
    assert found["Gave up before answering"].kind == "bug"
    assert found["Model rounds"].evidence[0]["value"] == 6
    assert found["model"].evidence[0]["value"] == 24000
    # Among the severe ones, what fails comes before what is slow.
    assert store.findings()[0].title == "Request failure"


def test_a_quick_healthy_log_has_no_findings(settings: Settings, store: ImprovementStore) -> None:
    # Arrange
    for hours in range(1, 20):
        log_question(settings, NOW - hours * HOUR, {"model": (700, 1)})

    # Act
    analyse(settings, store, NOW)

    # Assert
    assert store.findings() == []


def test_a_stage_that_got_slower_is_a_slowdown(settings: Settings, store: ImprovementStore) -> None:
    # Arrange
    for hours in range(1, 7):
        log_question(settings, NOW - WEEK - hours * HOUR, {"tool:rules__find_events": (400, 1)})
        log_question(settings, NOW - hours * HOUR, {"tool:rules__find_events": (1300, 1)})

    # Act
    analyse(settings, store, NOW)

    # Assert
    (finding,) = store.findings()
    assert finding.title == "rules__find_events got slower"
    assert finding.kind == "slowdown" and finding.severity == "high"
    assert finding.evidence == [
        {"before_ms": 400, "now_ms": 1300, "before_samples": 6, "now_samples": 6}
    ]
    assert "typically 400 ms over 6 questions, now 1300 ms over 6" in brief(finding)


@pytest.mark.parametrize(
    ("samples", "models"),
    [
        pytest.param(3, ("m", "m"), id="too few to tell"),
        pytest.param(6, ("small", "large"), id="another model is another speed"),
    ],
)
def test_no_slowdown_without_a_fair_comparison(
    settings: Settings, store: ImprovementStore, samples: int, models: tuple[str, str]
) -> None:
    # Arrange
    before, now = models
    for hours in range(1, samples + 1):
        log_question(settings, NOW - WEEK - hours * HOUR, {"model": (500, 1)}, model=before)
        log_question(settings, NOW - hours * HOUR, {"model": (2000, 1)}, model=now)

    # Act
    analyse(settings, store, NOW)

    # Assert
    assert store.findings() == []


def test_logged_errors_are_found_by_source_and_exception_only(
    settings: Settings, store: ImprovementStore
) -> None:
    # Arrange
    log_question(settings, NOW - HOUR, {})
    write_log(
        settings,
        "2026-12-22 14:30:00.123 INFO groot.core.handler: fine",
        "2026-12-22 14:31:00.123 ERROR groot.core.handler: failed for asha@example.com",
        "Traceback (most recent call last):",
        "ValueError: the secret is hunter2",
        "2026-12-22 14:32:00.123 WARNING groot.tools.hub: slow once",
    )

    # Act
    analyse(settings, store, NOW)

    # Assert: one warning is normal life, one error is not.
    (finding,) = store.findings()
    assert finding.title == "Errors logged by groot.core.handler (ValueError)"
    kept = json.dumps(finding.evidence) + brief(finding)
    assert "asha" not in kept and "hunter2" not in kept


def test_a_brief_never_holds_what_was_asked_or_a_private_tool_name(
    settings: Settings, store: ImprovementStore
) -> None:
    # Arrange
    ref = log_question(settings, NOW - HOUR, {"tool:acme_payroll__salary_of": (9000, 4)})
    trace = open_trace_db(settings.trace_db_path)
    with trace:
        trace.execute(
            "INSERT INTO requests (id, started_at, client, kind, text, details) "
            "VALUES (?, ?, 'cli', 'user_message', 'what does Ravi earn?', '{}')",
            (ref, (NOW - HOUR).timestamp()),
        )
        trace.execute(
            "INSERT INTO steps (request_id, at, kind, name, status, duration_ms, detail) "
            "VALUES (?, ?, 'tool', 'acme_payroll__salary_of', 'error', 9000, ?)",
            (ref, (NOW - HOUR).timestamp(), '{"error": "Ravi is not on the payroll"}'),
        )
    trace.close()

    # Act
    analyse(settings, store, NOW)

    # Assert
    findings = store.findings()
    briefs = "".join(brief(f) + json.dumps(f.evidence) for f in findings)
    assert any(f.title.endswith(" failed") for f in findings)
    assert not any(word in briefs for word in ("Ravi", "acme", "payroll", "earn"))


def test_groots_own_tools_are_named(settings: Settings, store: ImprovementStore) -> None:
    # Arrange
    log_question(settings, NOW - HOUR, {"tool:computer__focus_window": (9000, 1)})

    # Act
    analyse(settings, store, NOW)

    # Assert
    assert [f.title for f in store.findings()] == ["computer__focus_window"]


def test_analysing_again_updates_a_finding_instead_of_adding_one(
    settings: Settings, store: ImprovementStore
) -> None:
    # Arrange
    log_question(settings, NOW - HOUR, {}, outcome="error")
    analyse(settings, store, NOW)
    log_question(settings, NOW + HOUR, {}, outcome="error")

    # Act
    analyse(settings, store, NOW + 2 * HOUR)

    # Assert
    (finding,) = store.findings()
    assert finding.occurrences == 2
    assert finding.first_seen == NOW - HOUR


def test_a_fixed_finding_opens_again_only_when_it_happens_again(
    settings: Settings, store: ImprovementStore
) -> None:
    # Arrange
    log_question(settings, NOW - HOUR, {}, outcome="error")
    analyse(settings, store, NOW)
    (finding,) = store.findings()
    store.settle(finding.id, FindingState.ADDRESSED, NOW)

    # Act
    analyse(settings, store, NOW + HOUR)
    still = store.finding(finding.id).state
    log_question(settings, NOW + 2 * HOUR, {}, outcome="error")
    analyse(settings, store, NOW + 3 * HOUR)

    # Assert
    assert still is FindingState.ADDRESSED
    assert store.finding(finding.id).state is FindingState.OPEN


def test_a_dismissed_finding_stays_dismissed(settings: Settings, store: ImprovementStore) -> None:
    # Arrange
    log_question(settings, NOW - HOUR, {}, outcome="error")
    analyse(settings, store, NOW)
    (finding,) = store.findings()
    store.settle(finding.id, FindingState.DISMISSED, NOW)
    log_question(settings, NOW + HOUR, {}, outcome="error")

    # Act
    analyse(settings, store, NOW + 2 * HOUR)

    # Assert
    assert store.finding(finding.id).state is FindingState.DISMISSED
    assert pick(store.findings()) is None


def test_the_most_pressing_finding_an_agent_can_fix_is_picked(
    settings: Settings, store: ImprovementStore
) -> None:
    # Arrange: the worst of it is in the Mac helper, which no check covers.
    for hours in range(1, 5):
        log_question(settings, NOW - hours * HOUR, {"helper:settle": (9000, 1)}, latency_ms=9100)
    log_question(settings, NOW - HOUR, {"model": (11000, 1)}, latency_ms=11000)
    analyse(settings, store, NOW)

    # Act
    picked = pick(store.findings())

    # Assert
    assert picked is not None and picked.title == "model"
    helper = by_title(store)["helper:settle"]
    assert "Swift" in (why_not(helper) or "")


def test_a_problem_the_user_reports_is_told_in_their_words(store: ImprovementStore) -> None:
    # Act
    finding = report_problem(store, "bug", "  Mean of nothing\ncrashes ", "It should be 0.", NOW)

    # Assert
    assert finding.title == "Mean of nothing crashes"
    assert pick(store.findings()) == finding
    assert "Reported by the user:\n\nIt should be 0." in brief(finding)


def test_a_report_needs_words(store: ImprovementStore) -> None:
    # Act & Assert
    with pytest.raises(ToolError, match="Say in a few words"):
        report_problem(store, "bug", "  ", "", NOW)


def test_no_request_log_is_an_error_that_says_what_to_do(
    settings: Settings, store: ImprovementStore, tmp_path: Path
) -> None:
    # Act & Assert
    with pytest.raises(ToolError, match="ask it something first"):
        analyse(settings, store, NOW)
