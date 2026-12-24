from __future__ import annotations

from calendar import monthrange
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final

import requests
import streamlit as st

from app.utils.github_graphql_utils import GitHubGraphQLError, _run_graphql_query
from app.utils.github_utils import get_headers

GITHUB_REPO: Final[str] = "streamlit/streamlit"
WORKFLOW_META_URL: Final[str] = f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/{{workflow_name}}"
WORKFLOW_RUNS_URL: Final[str] = f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/{{workflow_name}}/runs"

CATEGORY_PR_REVIEW: Final[str] = "PR & code review"
CATEGORY_ISSUE_TRIAGE: Final[str] = "Issue triage"
CATEGORY_CI_RELIABILITY: Final[str] = "CI & reliability"
CATEGORY_QUALITY_DOCS: Final[str] = "Quality & docs"

WORKFLOW_CATEGORIES: Final[tuple[str, ...]] = (
    CATEGORY_PR_REVIEW,
    CATEGORY_ISSUE_TRIAGE,
    CATEGORY_CI_RELIABILITY,
    CATEGORY_QUALITY_DOCS,
)


@dataclass(frozen=True)
class WorkflowSpec:
    """Metadata for one AI GitHub Actions workflow."""

    file_name: str
    label: str
    category: str
    primary_trigger: str
    # Workflows with a fast `prepare` gate job emit `success` even when the AI
    # agent job is skipped. Listing the AI job name prefix(es) lets us keep only
    # runs where the AI job actually executed.
    required_ai_job_prefixes: tuple[str, ...] = ()
    # Optional duration pre-filter (seconds) for high-volume gate workflows
    # whose no-op `prepare` runs complete in ~10-30s, avoiding unnecessary
    # GraphQL lookups for thousands of no-op runs.
    prefilter_fast_noop_seconds: int | None = None
    # High-volume workflows (>900 runs/month) split into shorter parallel
    # windows so each window stays well below GitHub's 1,000-run cap.
    window_days: int | None = None

    @property
    def action_url(self) -> str:
        """GitHub Actions page URL for this workflow."""
        return f"https://github.com/{GITHUB_REPO}/actions/workflows/{self.file_name}"


WORKFLOW_SPECS: Final[tuple[WorkflowSpec, ...]] = (
    WorkflowSpec(
        file_name="ai-pr-review.yml",
        label="AI PR Review",
        category=CATEGORY_PR_REVIEW,
        primary_trigger="PR label",
    ),
    WorkflowSpec(
        file_name="ai-qa-testing.yml",
        label="AI QA Testing",
        category=CATEGORY_PR_REVIEW,
        primary_trigger="PR label",
    ),
    WorkflowSpec(
        file_name="ai-autofix.yml",
        label="AI Autofix",
        category=CATEGORY_PR_REVIEW,
        primary_trigger="PR label",
    ),
    WorkflowSpec(
        file_name="ai-issue-triage.yml",
        label="AI Issue Triage",
        category=CATEGORY_ISSUE_TRIAGE,
        primary_trigger="Issue label",
    ),
    WorkflowSpec(
        file_name="ai-fix-develop-ci.yml",
        label="AI Fix Develop CI",
        category=CATEGORY_CI_RELIABILITY,
        primary_trigger="Workflow run",
        required_ai_job_prefixes=("ai-fix-develop-ci",),
        prefilter_fast_noop_seconds=45,
        window_days=7,
    ),
    WorkflowSpec(
        file_name="ai-fix-nightly.yml",
        label="AI Fix Nightly",
        category=CATEGORY_CI_RELIABILITY,
        primary_trigger="Workflow run",
        required_ai_job_prefixes=("ai-fix-nightly",),
    ),
    WorkflowSpec(
        file_name="ai-fix-flaky-e2e-tests.yml",
        label="AI Fix Flaky E2E Tests",
        category=CATEGORY_CI_RELIABILITY,
        primary_trigger="Schedule",
    ),
    WorkflowSpec(
        file_name="ai-fix-ci-annotations.yml",
        label="AI Fix CI Annotations",
        category=CATEGORY_CI_RELIABILITY,
        primary_trigger="Schedule",
        required_ai_job_prefixes=("ai-fix-ci-annotations",),
    ),
    WorkflowSpec(
        file_name="ai-test-coverage.yml",
        label="AI Test Coverage",
        category=CATEGORY_QUALITY_DOCS,
        primary_trigger="Schedule",
    ),
    WorkflowSpec(
        file_name="ai-update-docs.yml",
        label="AI Update Docs",
        category=CATEGORY_QUALITY_DOCS,
        primary_trigger="Schedule",
    ),
)

# File name in .github/workflows → display name from the workflow `name:` field.
AI_WORKFLOWS: Final[tuple[tuple[str, str], ...]] = tuple((spec.file_name, spec.label) for spec in WORKFLOW_SPECS)

WORKFLOW_LABELS: Final[tuple[str, ...]] = tuple(spec.label for spec in WORKFLOW_SPECS)

WORKFLOW_SPEC_BY_LABEL: Final[dict[str, WorkflowSpec]] = {spec.label: spec for spec in WORKFLOW_SPECS}

WORKFLOW_ACTION_URLS: Final[dict[str, str]] = {spec.label: spec.action_url for spec in WORKFLOW_SPECS}

# GitHub's `status` filter also accepts conclusion values. Skip `skipped` on
# purpose: label-triggered workflows start on every label event and skip when
# the label is not an AI trigger, which would drown out real usage.
USAGE_STATUSES: Final[tuple[str, ...]] = (
    "success",
    "failure",
    "cancelled",
    "startup_failure",
    "timed_out",
)

OUTCOME_SUCCEEDED: Final[str] = "Succeeded"
OUTCOME_FAILED: Final[str] = "Failed"
OUTCOME_CANCELLED: Final[str] = "Cancelled"
OUTCOME_IN_PROGRESS: Final[str] = "In progress"

FAILED_CONCLUSIONS: Final[frozenset[str]] = frozenset({"failure", "startup_failure", "timed_out"})

TRIGGER_LABELS: Final[dict[str, str]] = {
    "pull_request": "PR label",
    "issues": "Issue label",
    "workflow_dispatch": "Manual",
    "schedule": "Schedule",
    "workflow_run": "Workflow run",
    "workflow_call": "Workflow call",
}

_PER_PAGE: Final[int] = 100
_MAX_PAGES_PER_WINDOW: Final[int] = 10
_DIRECT_PAGINATION_LIMIT: Final[int] = 900
_LOOKBACK_MONTHS: Final[int] = 18
_REQUEST_TIMEOUT_SECONDS: Final[int] = 30
_FETCH_WORKERS: Final[int] = 6
_GRAPHQL_WORKERS: Final[int] = 2
_GRAPHQL_BATCH_SIZE: Final[int] = 100
_ATTEMPT_START_GRACE_SECONDS: Final[int] = 60
# Workflows in this repo have timeouts of 15-90 minutes. Any single-attempt
# REST `updated_at - run_started_at` outside [0, 2h] is likely inflated by a
# later GitHub retention sweep on `updated_at` and must be resolved via
# GraphQL `checkRuns`.
_TRUSTED_REST_DURATION_MAX_SECONDS: Final[int] = 2 * 60 * 60

_CHECK_RUNS_BY_NODE_IDS_QUERY: Final[str] = """
query WorkflowRunCheckRuns($ids: [ID!]!) {
  nodes(ids: $ids) {
    ... on WorkflowRun {
      databaseId
      checkSuite {
        checkRuns(first: 25) {
          nodes {
            name
            startedAt
            completedAt
            conclusion
          }
        }
      }
    }
  }
}
"""


def normalize_conclusion(conclusion: str | None) -> str:
    """Map a GitHub Actions conclusion to a dashboard outcome label."""
    if conclusion == "success":
        return OUTCOME_SUCCEEDED
    if conclusion in FAILED_CONCLUSIONS:
        return OUTCOME_FAILED
    if conclusion == "cancelled":
        return OUTCOME_CANCELLED
    if conclusion is None:
        return OUTCOME_IN_PROGRESS
    return conclusion.replace("_", " ").capitalize()


def trigger_label(event: str | None) -> str:
    """Human-readable trigger for a workflow event name."""
    if not event:
        return "Unknown"
    return TRIGGER_LABELS.get(event, event.replace("_", " ").capitalize())


def _parse_iso_utc(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value).astimezone(UTC)
    except ValueError:
        return None


def compute_duration_from_check_runs(
    check_runs: list[dict[str, Any]],
    *,
    run_started_at: str | None = None,
    run_attempt: int | None = None,
) -> float | None:
    """Compute wall-clock workflow duration in seconds from non-skipped check runs.

    GitHub mutates `workflow_run.updated_at` on historical runs long after they
    finish (for example during retention sweeps), which corrupts
    `updated_at - run_started_at`. Check-run job `startedAt`/`completedAt`
    timestamps stay accurate even months later.
    """
    completed_jobs: list[tuple[datetime, datetime]] = []
    for check_run in check_runs:
        if not isinstance(check_run, dict):
            continue
        conclusion = str(check_run.get("conclusion") or "").upper()
        if conclusion == "SKIPPED":
            continue
        started = _parse_iso_utc(check_run.get("startedAt"))
        completed = _parse_iso_utc(check_run.get("completedAt"))
        if started is None or completed is None or completed < started:
            continue
        completed_jobs.append((started, completed))

    if not completed_jobs:
        return None

    # For reruns (`run_attempt > 1`), prefer jobs belonging to the latest attempt
    # so hours/days between attempts are not counted as execution time.
    if run_attempt is not None and run_attempt > 1:
        attempt_start = _parse_iso_utc(run_started_at)
        if attempt_start is not None:
            cutoff = attempt_start - timedelta(seconds=_ATTEMPT_START_GRACE_SECONDS)
            latest_attempt_jobs = [job for job in completed_jobs if job[0] >= cutoff]
            if latest_attempt_jobs:
                completed_jobs = latest_attempt_jobs

    earliest_start = min(job[0] for job in completed_jobs)
    latest_end = max(job[1] for job in completed_jobs)
    duration = (latest_end - earliest_start).total_seconds()
    return duration if duration >= 0 else None


def has_executed_required_job(
    check_runs: list[dict[str, Any]],
    required_prefixes: tuple[str, ...],
) -> bool:
    """Return True if at least one non-skipped check run matches a required AI job prefix."""
    if not required_prefixes:
        return True
    lowered_prefixes = tuple(prefix.lower() for prefix in required_prefixes)
    for check_run in check_runs:
        if not isinstance(check_run, dict):
            continue
        conclusion = check_run.get("conclusion")
        if conclusion is None or str(conclusion).upper() == "SKIPPED":
            continue
        name = str(check_run.get("name") or "").lower()
        if any(name.startswith(prefix) for prefix in lowered_prefixes):
            return True
    return False


def _is_fast_noop_candidate(run: dict[str, Any], spec: WorkflowSpec) -> bool:
    """Quickly skip obvious gate-only runs before GraphQL enrichment."""
    threshold = spec.prefilter_fast_noop_seconds
    if threshold is None:
        return False
    if run.get("conclusion") != "success":
        return False
    if run.get("event") == "workflow_dispatch":
        return False
    started = _parse_iso_utc(run.get("run_started_at"))
    updated = _parse_iso_utc(run.get("updated_at"))
    if started is None or updated is None:
        return False
    elapsed = (updated - started).total_seconds()
    return 0 <= elapsed <= threshold


def _summarize_run(run: dict[str, Any], spec: WorkflowSpec) -> dict[str, Any]:
    """Keep the cached payload small and stable for the dashboard."""
    pull_requests = run.get("pull_requests") or []
    first_pr = pull_requests[0] if pull_requests else None
    pr_number = first_pr.get("number") if isinstance(first_pr, dict) else None
    triggering_actor = run.get("triggering_actor") or {}
    actor_login = triggering_actor.get("login") if isinstance(triggering_actor, dict) else None

    return {
        "id": run.get("id"),
        "node_id": run.get("node_id"),
        "workflow": spec.label,
        "category": spec.category,
        "event": run.get("event"),
        "conclusion": run.get("conclusion"),
        "outcome": normalize_conclusion(run.get("conclusion")),
        "created_at": run.get("created_at"),
        "run_started_at": run.get("run_started_at"),
        "updated_at": run.get("updated_at"),
        "run_attempt": run.get("run_attempt"),
        "duration_seconds": None,
        "display_title": run.get("display_title") or "",
        "html_url": run.get("html_url"),
        "run_number": run.get("run_number"),
        "actor": actor_login,
        "head_branch": run.get("head_branch"),
        "pr_number": pr_number,
        "trigger": trigger_label(run.get("event")),
    }


def _month_ranges(num_months: int) -> tuple[tuple[str, str], ...]:
    """Return inclusive YYYY-MM-DD ranges for the last months, newest first."""
    year = date.today().year
    month = date.today().month
    ranges: list[tuple[str, str]] = []
    for _ in range(num_months):
        start = date(year, month, 1)
        end = date(year, month, monthrange(year, month)[1])
        ranges.append((start.isoformat(), end.isoformat()))
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    return tuple(ranges)


def _date_windows(start_date: date, end_date: date, *, window_days: int | None) -> list[tuple[date, date]]:
    """Build inclusive date windows from `start_date` through `end_date`, newest first."""
    if start_date > end_date:
        return []
    windows: list[tuple[date, date]] = []
    if window_days is not None:
        cursor = end_date
        while cursor >= start_date:
            win_start = max(start_date, cursor - timedelta(days=window_days - 1))
            windows.append((win_start, cursor))
            cursor = win_start - timedelta(days=1)
        return windows

    year = end_date.year
    month = end_date.month
    while True:
        month_start = date(year, month, 1)
        month_end = min(end_date, date(year, month, monthrange(year, month)[1]))
        clamped_start = max(start_date, month_start)
        if clamped_start <= month_end:
            windows.append((clamped_start, month_end))
        if month_start <= start_date:
            break
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    return windows


def _fetch_workflow_created_date(workflow_name: str, headers: dict[str, str]) -> date | None:
    """Look up when a workflow was first created so we skip empty historical months."""
    try:
        response = requests.get(
            WORKFLOW_META_URL.format(workflow_name=workflow_name),
            headers=headers,
            timeout=_REQUEST_TIMEOUT_SECONDS,
        )
    except requests.RequestException:
        return None
    if response.status_code != 200:
        return None
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    created_dt = _parse_iso_utc(payload.get("created_at"))
    return created_dt.date() if created_dt is not None else None


def _fetch_runs_page(
    workflow_name: str,
    status: str,
    page: int,
    headers: dict[str, str],
    created_range: str | None,
) -> tuple[list[dict[str, Any]], int, str | None]:
    params: dict[str, Any] = {
        "per_page": _PER_PAGE,
        "page": page,
        "status": status,
    }
    if created_range:
        params["created"] = created_range

    try:
        response = requests.get(
            WORKFLOW_RUNS_URL.format(workflow_name=workflow_name),
            headers=headers,
            params=params,
            timeout=_REQUEST_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        return [], 0, f"Request failed for {workflow_name} ({status}): {exc!s}"

    if response.status_code != 200:
        return [], 0, f"GitHub returned {response.status_code} for {workflow_name} ({status}): {response.text[:200]}"

    try:
        payload = response.json()
    except ValueError as exc:
        return [], 0, f"Failed to decode JSON for {workflow_name} ({status}): {exc!s}"

    if not isinstance(payload, dict):
        return [], 0, f"Unexpected workflow run payload for {workflow_name} ({status})"

    runs = payload.get("workflow_runs")
    if not isinstance(runs, list):
        return [], 0, f"Unexpected workflow run payload for {workflow_name} ({status})"

    total_count = payload.get("total_count")
    total = int(total_count) if isinstance(total_count, int) else len(runs)
    return runs, total, None


def _paginate_remaining_pages(
    workflow_name: str,
    status: str,
    headers: dict[str, str],
    created_range: str | None,
    first_page: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], str | None]:
    all_runs = list(first_page)
    if len(first_page) < _PER_PAGE:
        return all_runs, None

    for page in range(2, _MAX_PAGES_PER_WINDOW + 1):
        runs, _total, error = _fetch_runs_page(workflow_name, status, page, headers, created_range)
        if error:
            return all_runs, error
        if not runs:
            break
        all_runs.extend(runs)
        if len(runs) < _PER_PAGE:
            break
    return all_runs, None


def _fetch_runs_for_date_window(
    workflow_name: str,
    status: str,
    headers: dict[str, str],
    start: date,
    end: date,
) -> tuple[list[dict[str, Any]], str | None]:
    created_range = f"{start.isoformat()}..{end.isoformat()}"
    first_page, _total, error = _fetch_runs_page(workflow_name, status, 1, headers, created_range)
    if error:
        return [], error
    if not first_page:
        return [], None
    return _paginate_remaining_pages(workflow_name, status, headers, created_range, first_page)


def _fetch_runs_for_status(
    spec: WorkflowSpec,
    status: str,
    headers: dict[str, str],
    lookback_start: date,
) -> tuple[list[dict[str, Any]], str | None]:
    """Fetch runs for one workflow/status, using parallel date windows only when needed."""
    probe_runs, total_count, probe_error = _fetch_runs_page(spec.file_name, status, 1, headers, None)
    if probe_error:
        return [], probe_error
    if not probe_runs:
        return [], None

    raw_runs: list[dict[str, Any]] = []
    last_error: str | None = None

    if total_count <= _DIRECT_PAGINATION_LIMIT:
        raw_runs, last_error = _paginate_remaining_pages(spec.file_name, status, headers, None, probe_runs)
    else:
        created_date = _fetch_workflow_created_date(spec.file_name, headers)
        effective_start = max(lookback_start, created_date - timedelta(days=1)) if created_date else lookback_start
        windows = _date_windows(effective_start, date.today(), window_days=spec.window_days)
        with ThreadPoolExecutor(max_workers=_FETCH_WORKERS) as executor:
            futures = [
                executor.submit(_fetch_runs_for_date_window, spec.file_name, status, headers, start, end)
                for start, end in windows
            ]
            for future in as_completed(futures):
                window_runs, error = future.result()
                if error:
                    last_error = error
                raw_runs.extend(window_runs)

    summarized: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for run in raw_runs:
        run_id = run.get("id")
        if not isinstance(run_id, int) or run_id in seen_ids:
            continue
        seen_ids.add(run_id)
        created_dt = _parse_iso_utc(run.get("created_at"))
        if created_dt is not None and created_dt.date() < lookback_start:
            continue
        if _is_fast_noop_candidate(run, spec):
            continue
        summarized.append(_summarize_run(run, spec))

    return summarized, last_error


def _fetch_check_runs_batch(node_ids: list[str]) -> tuple[dict[int, list[dict[str, Any]]], str | None]:
    """Fetch check runs for a batch of WorkflowRun GraphQL node IDs."""
    try:
        data = _run_graphql_query(_CHECK_RUNS_BY_NODE_IDS_QUERY, {"ids": node_ids})
    except GitHubGraphQLError as exc:
        return {}, f"Failed to fetch workflow job timings via GraphQL: {exc!s}"

    check_runs_by_id: dict[int, list[dict[str, Any]]] = {}
    for node in data.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        run_id = node.get("databaseId")
        if not isinstance(run_id, int):
            continue
        check_suite = node.get("checkSuite") or {}
        check_runs_conn = check_suite.get("checkRuns") if isinstance(check_suite, dict) else None
        raw_nodes = check_runs_conn.get("nodes") if isinstance(check_runs_conn, dict) else None
        check_runs_by_id[run_id] = [item for item in (raw_nodes or []) if isinstance(item, dict)]
    return check_runs_by_id, None


def _rest_duration_seconds(run: dict[str, Any]) -> float | None:
    started = _parse_iso_utc(run.get("run_started_at"))
    updated = _parse_iso_utc(run.get("updated_at"))
    if started is None or updated is None:
        return None
    elapsed = (updated - started).total_seconds()
    return elapsed if elapsed >= 0 else None


def needs_check_runs_enrichment(run: dict[str, Any], spec: WorkflowSpec | None) -> bool:
    """Return True if a run needs GraphQL `checkRuns` for gate verification or duration repair."""
    if spec is not None and spec.required_ai_job_prefixes:
        return True
    attempt = run.get("run_attempt")
    if isinstance(attempt, int) and attempt > 1:
        return True
    rest_duration = _rest_duration_seconds(run)
    return rest_duration is None or rest_duration > _TRUSTED_REST_DURATION_MAX_SECONDS


def _enrich_runs_with_check_runs(runs: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Populate accurate durations and drop gate-only no-op runs.

    Recent single-attempt runs whose REST `updated_at - run_started_at` falls
    within the trusted bound use that value directly; historical runs affected
    by GitHub `updated_at` sweeps, reruns, and gate-job workflows are resolved
    via batched GraphQL `checkRuns` queries.
    """
    runs_needing_graphql: list[dict[str, Any]] = []
    for run in runs:
        spec = WORKFLOW_SPEC_BY_LABEL.get(str(run.get("workflow") or ""))
        if needs_check_runs_enrichment(run, spec):
            runs_needing_graphql.append(run)
        else:
            run["duration_seconds"] = _rest_duration_seconds(run)

    node_ids = [node_id for run in runs_needing_graphql if isinstance((node_id := run.get("node_id")), str) and node_id]
    batches = [node_ids[index : index + _GRAPHQL_BATCH_SIZE] for index in range(0, len(node_ids), _GRAPHQL_BATCH_SIZE)]

    check_runs_by_id: dict[int, list[dict[str, Any]]] = {}
    errors: list[str] = []

    if batches:
        with ThreadPoolExecutor(max_workers=_GRAPHQL_WORKERS) as executor:
            futures = [executor.submit(_fetch_check_runs_batch, batch) for batch in batches]
            for future in as_completed(futures):
                batch_map, error = future.result()
                check_runs_by_id.update(batch_map)
                if error:
                    errors.append(error)

    enriched: list[dict[str, Any]] = []
    for run in runs:
        run_id = run.get("id")
        spec = WORKFLOW_SPEC_BY_LABEL.get(str(run.get("workflow") or ""))
        if needs_check_runs_enrichment(run, spec):
            check_runs = check_runs_by_id.get(run_id) if isinstance(run_id, int) else None
            if check_runs is not None:
                if (
                    spec
                    and spec.required_ai_job_prefixes
                    and not has_executed_required_job(check_runs, spec.required_ai_job_prefixes)
                ):
                    continue
                run["duration_seconds"] = compute_duration_from_check_runs(
                    check_runs,
                    run_started_at=run.get("run_started_at"),
                    run_attempt=run.get("run_attempt"),
                )
            elif spec and spec.required_ai_job_prefixes:
                # Without check runs we cannot verify a gate workflow actually ran AI.
                continue

        run.pop("node_id", None)
        enriched.append(run)

    return enriched, errors


@st.cache_data(ttl=60 * 60 * 6, show_spinner="Fetching AI workflow runs...", refresh_mode="background")
def fetch_ai_workflow_runs() -> tuple[list[dict[str, Any]], list[str]]:
    """Fetch completed AI workflow runs across all AI GitHub Actions workflows."""
    headers = get_headers()
    lookback_start = date.fromisoformat(_month_ranges(_LOOKBACK_MONTHS)[-1][0])
    jobs = [(spec, status) for spec in WORKFLOW_SPECS for status in USAGE_STATUSES]

    all_runs: list[dict[str, Any]] = []
    errors: list[str] = []

    with ThreadPoolExecutor(max_workers=_FETCH_WORKERS) as executor:
        futures = [
            executor.submit(_fetch_runs_for_status, spec, status, headers, lookback_start) for spec, status in jobs
        ]
        for future in as_completed(futures):
            runs, error = future.result()
            all_runs.extend(runs)
            if error:
                errors.append(error)

    # Deduplicate across statuses just in case a run transitioned mid-fetch.
    deduped_by_id: dict[int, dict[str, Any]] = {}
    for run in all_runs:
        run_id = run.get("id")
        if isinstance(run_id, int) and run_id not in deduped_by_id:
            deduped_by_id[run_id] = run

    enriched_runs, graphql_errors = _enrich_runs_with_check_runs(list(deduped_by_id.values()))
    errors.extend(graphql_errors)

    enriched_runs.sort(key=lambda run: str(run.get("created_at") or ""), reverse=True)
    return enriched_runs, errors
