from datetime import date

import pytest

from app.utils.ai_pr_approvals import (
    APPROVAL_AI_AND_HUMAN,
    APPROVAL_AI_ONLY,
    APPROVAL_DEPENDABOT_CI,
    APPROVAL_HUMAN_ONLY,
    APPROVAL_NONE,
    classify_pr_approval,
)
from app.utils.ai_workflow_runs import (
    WORKFLOW_LABELS,
    WORKFLOW_SPEC_BY_LABEL,
    _is_fast_noop_candidate,
    _month_ranges,
    compute_duration_from_check_runs,
    has_executed_required_job,
    needs_check_runs_enrichment,
    normalize_conclusion,
    trigger_label,
)


def test_normalize_conclusion_maps_github_statuses() -> None:
    assert normalize_conclusion("success") == "Succeeded"
    assert normalize_conclusion("failure") == "Failed"
    assert normalize_conclusion("startup_failure") == "Failed"
    assert normalize_conclusion("timed_out") == "Failed"
    assert normalize_conclusion("cancelled") == "Cancelled"
    assert normalize_conclusion(None) == "In progress"
    assert normalize_conclusion("action_required") == "Action required"


def test_trigger_label_maps_known_events() -> None:
    assert trigger_label("pull_request") == "PR label"
    assert trigger_label("issues") == "Issue label"
    assert trigger_label("workflow_dispatch") == "Manual"
    assert trigger_label("schedule") == "Schedule"
    assert trigger_label("workflow_run") == "Workflow run"
    assert trigger_label("workflow_call") == "Workflow call"
    assert trigger_label(None) == "Unknown"


def test_month_ranges_are_newest_first_and_include_current_month() -> None:
    ranges = _month_ranges(3)
    assert len(ranges) == 3
    today = date.today()
    current_start, current_end = ranges[0]
    assert current_start == today.replace(day=1).isoformat()
    assert current_end >= today.isoformat()
    assert ranges[0][0] > ranges[1][0] > ranges[2][0]


def test_all_ten_ai_workflows_are_registered() -> None:
    expected = {
        "AI PR Review",
        "AI QA Testing",
        "AI Autofix",
        "AI Issue Triage",
        "AI Fix Develop CI",
        "AI Fix Nightly",
        "AI Fix Flaky E2E Tests",
        "AI Fix CI Annotations",
        "AI Test Coverage",
        "AI Update Docs",
    }
    assert set(WORKFLOW_LABELS) == expected


def test_compute_duration_from_check_runs_ignores_skipped_and_uses_job_span() -> None:
    check_runs = [
        {
            "name": "parse-models",
            "startedAt": "2026-06-30T19:17:14Z",
            "completedAt": "2026-06-30T19:17:17Z",
            "conclusion": "SUCCESS",
        },
        {
            "name": "run-ai-qa",
            "startedAt": "2026-06-30T19:17:17Z",
            "completedAt": "2026-06-30T19:17:17Z",
            "conclusion": "SKIPPED",
        },
        {
            "name": "ai-pr-review (claude)",
            "startedAt": "2026-06-30T19:17:19Z",
            "completedAt": "2026-06-30T19:19:31Z",
            "conclusion": "SUCCESS",
        },
        {
            "name": "ai-pr-post-review",
            "startedAt": "2026-06-30T19:20:39Z",
            "completedAt": "2026-06-30T19:20:47Z",
            "conclusion": "SUCCESS",
        },
    ]
    assert compute_duration_from_check_runs(check_runs) == pytest.approx(213.0)


def test_compute_duration_from_check_runs_filters_prior_attempts() -> None:
    check_runs = [
        {
            "name": "old-attempt-job",
            "startedAt": "2026-06-30T10:00:00Z",
            "completedAt": "2026-06-30T10:05:00Z",
            "conclusion": "FAILURE",
        },
        {
            "name": "rerun-job",
            "startedAt": "2026-06-30T19:00:05Z",
            "completedAt": "2026-06-30T19:04:05Z",
            "conclusion": "SUCCESS",
        },
    ]
    duration = compute_duration_from_check_runs(
        check_runs,
        run_started_at="2026-06-30T19:00:00Z",
        run_attempt=2,
    )
    assert duration == pytest.approx(240.0)


def test_has_executed_required_job_detects_gate_only_runs() -> None:
    gate_only = [
        {"name": "prepare", "conclusion": "SUCCESS"},
        {"name": "ai-fix-develop-ci", "conclusion": "SKIPPED"},
    ]
    real_run = [
        {"name": "prepare", "conclusion": "SUCCESS"},
        {"name": "ai-fix-develop-ci", "conclusion": "SUCCESS"},
    ]
    assert not has_executed_required_job(gate_only, ("ai-fix-develop-ci",))
    assert has_executed_required_job(real_run, ("ai-fix-develop-ci",))
    assert has_executed_required_job(gate_only, ())


def test_fast_noop_prefilter_skips_short_prepare_runs_but_keeps_long_or_manual() -> None:
    spec = WORKFLOW_SPEC_BY_LABEL["AI Fix Develop CI"]
    short_noop = {
        "conclusion": "success",
        "event": "workflow_run",
        "run_started_at": "2026-12-24T13:56:22Z",
        "updated_at": "2026-12-24T13:56:37Z",
    }
    real_run = {
        "conclusion": "success",
        "event": "workflow_run",
        "run_started_at": "2026-12-23T23:10:35Z",
        "updated_at": "2026-12-23T23:16:05Z",
    }
    manual_run = {
        "conclusion": "success",
        "event": "workflow_dispatch",
        "run_started_at": "2026-12-24T13:56:22Z",
        "updated_at": "2026-12-24T13:56:35Z",
    }
    assert _is_fast_noop_candidate(short_noop, spec)
    assert not _is_fast_noop_candidate(real_run, spec)
    assert not _is_fast_noop_candidate(manual_run, spec)


def test_needs_check_runs_enrichment_targets_stale_reruns_and_gate_workflows() -> None:
    review_spec = WORKFLOW_SPEC_BY_LABEL["AI PR Review"]
    gate_spec = WORKFLOW_SPEC_BY_LABEL["AI Fix Develop CI"]

    recent_single = {
        "run_attempt": 1,
        "run_started_at": "2026-12-24T12:00:00Z",
        "updated_at": "2026-12-24T12:12:00Z",
    }
    stale_updated_at = {
        "run_attempt": 1,
        "run_started_at": "2026-06-30T19:17:11Z",
        "updated_at": "2026-12-07T06:52:19Z",
    }
    rerun = {
        "run_attempt": 2,
        "run_started_at": "2026-12-24T12:00:00Z",
        "updated_at": "2026-12-24T12:10:00Z",
    }

    assert not needs_check_runs_enrichment(recent_single, review_spec)
    assert needs_check_runs_enrichment(stale_updated_at, review_spec)
    assert needs_check_runs_enrichment(rerun, review_spec)
    assert needs_check_runs_enrichment(recent_single, gate_spec)


def test_classify_pr_approval_categories() -> None:
    ai_only = classify_pr_approval(
        [
            {
                "author": {"__typename": "Bot", "login": "github-actions"},
                "body": "Auto-approved by AI final review ([workflow run](https://example.com)).",
            }
        ]
    )
    assert ai_only["approval_category"] == APPROVAL_AI_ONLY
    assert ai_only["has_ai_approval"] is True
    assert ai_only["has_human_approval"] is False

    dep_ci = classify_pr_approval(
        [
            {
                "author": {"__typename": "Bot", "login": "github-actions"},
                "body": "Auto-approved: all CI passed for abc123 ([workflow run](https://example.com)).",
            }
        ]
    )
    assert dep_ci["approval_category"] == APPROVAL_DEPENDABOT_CI
    assert dep_ci["has_dependabot_ci_approval"] is True
    assert dep_ci["has_ai_approval"] is False

    ai_and_human = classify_pr_approval(
        [
            {
                "author": {"__typename": "Bot", "login": "github-actions"},
                "body": "Auto-approved by AI final review.",
            },
            {
                "author": {"__typename": "User", "login": "lukasmasuch"},
                "body": "LGTM",
            },
        ]
    )
    assert ai_and_human["approval_category"] == APPROVAL_AI_AND_HUMAN
    assert ai_and_human["human_approvers"] == ["lukasmasuch"]

    human_only = classify_pr_approval(
        [
            {
                "author": {"__typename": "User", "login": "sfc-gh-lwilby"},
                "body": "",
            }
        ]
    )
    assert human_only["approval_category"] == APPROVAL_HUMAN_ONLY

    none_approved = classify_pr_approval([])
    assert none_approved["approval_category"] == APPROVAL_NONE
