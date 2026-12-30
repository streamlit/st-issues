from __future__ import annotations

from datetime import date, timedelta

import humanize
import pandas as pd
import streamlit as st

from app.utils.github_utils import (
    EXPECTED_FLAKY_TESTS,
)
from app.utils.interrupt_data import (
    ANACONDA_STREAMLIT_OVERVIEW_URL,
    BOT_PR_INTERRUPT_REPOS,
    CONDA_FORGE_STREAMLIT_FEEDSTOCK,
    DEVELOP_COMMIT_WINDOW,
    DOCS_RELEASE_NOTES_URL,
    GITHUB_MILESTONES_URL,
    GITHUB_RELEASES_URL,
    GITHUB_TAGS_URL,
    ISSUE_TRIAGE_URL,
    MONITORED_INTERRUPT_REPOS,
    PYPI_STREAMLIT_PROJECT_URL,
    RELEASE_PROCESS_CDN_SECTION_URL,
    RELEASE_PROCESS_CLOSEOUT_SECTION_URL,
    RELEASE_PROCESS_DOCS_SECTION_URL,
    RELEASE_PROCESS_PUBLISH_SECTION_URL,
    RELEASE_PROCESS_TAG_SECTION_URL,
    RELEASE_PROCESS_URL,
    build_interrupt_action_items,
    build_release_checks_table,
    clear_interrupt_caches,
    get_anaconda_release_status,
    get_bundle_size_metrics,
    get_ci_failing_test_run_metrics,
    get_ci_test_annotations,
    get_confirmed_bugs_without_repro_script,
    get_dependabot_alerts,
    get_docs_release_status,
    get_flaky_tests,
    get_frontend_test_coverage_metrics,
    get_github_release_status,
    get_monitored_repo_open_prs,
    get_nightly_run_metrics,
    get_playwright_e2e_resource_metrics,
    get_playwright_test_count_metrics,
    get_pypi_milestone_status,
    get_python_test_coverage_metrics,
    get_reported_bugs,
    get_snowflake_cdn_status,
    get_wheel_size_metrics,
)
from app.utils.playwright_stats import format_runner_count

# Set page configuration
st.set_page_config(page_title="Interrupt rotation", page_icon=":material/stethoscope:", layout="wide")

# SLA targets (in days) for high-priority bugs, measured from the issue creation date.
HIGH_PRIORITY_SLA_DAYS = {"priority:P0": 1, "priority:P1": 7, "priority:P2": 14}
HIGH_PRIORITY_SLA_LABELS = {
    "priority:P0": "≤ 1 day",
    "priority:P1": "≤ 1 week",
    "priority:P2": "≤ 2 weeks",
}

# CI metric warning thresholds. Coverage is percent-covered; sizes are binary bytes
# (1024-based), matching humanize.naturalsize(..., binary=True).
PYTHON_COVERAGE_WARNING_PCT = 97.0
FRONTEND_COVERAGE_WARNING_PCT = 94.0
WHEEL_SIZE_WARNING_BYTES = 12 * 1024 * 1024
TOTAL_BUNDLE_WARNING_BYTES = 10 * 1024 * 1024
ENTRY_BUNDLE_WARNING_BYTES = 800 * 1024
CI_FAILING_TEST_WARNING_PCT = 1.0
E2E_GROWTH_WARNING_RATIO = 0.20
FLAKY_TEST_MIN_FAILURES = 5


def _metric_text(text: str, *, warn: bool) -> str:
    """Return metric label or value text, colored red when the warning threshold is breached."""
    return f":red[{text}]" if warn else text


def _metric_icon(*, warn: bool) -> str | None:
    """Return a warning icon when the metric is outside its healthy range."""
    return ":material/warning:" if warn else None


@st.fragment(parallel=True)
def _render_python_coverage_metric(selected_since: date) -> None:
    py_coverage, py_coverage_change = get_python_test_coverage_metrics(selected_since)
    py_coverage_warn = py_coverage < PYTHON_COVERAGE_WARNING_PCT
    st.metric(
        _metric_text("Python Test Coverage", warn=py_coverage_warn),
        _metric_text(f"{py_coverage:.2f}%", warn=py_coverage_warn),
        f"{py_coverage_change:+.2f}%",
        delta_color="normal",
        delta_arrow="off",
        border=True,
        icon=_metric_icon(warn=py_coverage_warn),
        help=(
            "Percentage of lines covered by tests in the Python codebase. "
            f"A warning is shown when coverage is below {PYTHON_COVERAGE_WARNING_PCT:.0f}%."
        ),
    )


@st.fragment(parallel=True)
def _render_frontend_coverage_metric(selected_since: date) -> None:
    fe_coverage, fe_coverage_change = get_frontend_test_coverage_metrics(selected_since)
    fe_coverage_warn = fe_coverage < FRONTEND_COVERAGE_WARNING_PCT
    st.metric(
        _metric_text("Frontend Test Coverage", warn=fe_coverage_warn),
        _metric_text(f"{fe_coverage:.2f}%", warn=fe_coverage_warn),
        f"{fe_coverage_change:+.2f}%",
        delta_color="normal",
        delta_arrow="off",
        border=True,
        icon=_metric_icon(warn=fe_coverage_warn),
        help=(
            "Percentage of lines covered by tests in the Frontend codebase. "
            f"A warning is shown when coverage is below {FRONTEND_COVERAGE_WARNING_PCT:.0f}%."
        ),
    )


@st.fragment(parallel=True)
def _render_wheel_size_metric(selected_since: date) -> None:
    wheel_size, wheel_size_change = get_wheel_size_metrics(selected_since)
    wheel_size_warn = wheel_size > WHEEL_SIZE_WARNING_BYTES
    st.metric(
        _metric_text("Wheel Size", warn=wheel_size_warn),
        _metric_text(humanize.naturalsize(wheel_size, binary=True), warn=wheel_size_warn),
        humanize.naturalsize(wheel_size_change, binary=True),
        delta_color="inverse",
        delta_arrow="off",
        border=True,
        icon=_metric_icon(warn=wheel_size_warn),
        help="Size of the Streamlit Python package (wheel file). A warning is shown when the size is above 12MB.",
    )


@st.fragment(parallel=True)
def _render_total_bundle_metric(selected_since: date) -> None:
    total_gzip, total_gzip_change, _entry_gzip, _entry_gzip_change = get_bundle_size_metrics(selected_since)
    total_gzip_warn = total_gzip > TOTAL_BUNDLE_WARNING_BYTES
    st.metric(
        _metric_text("Total Bundle (gzip)", warn=total_gzip_warn),
        _metric_text(humanize.naturalsize(total_gzip, binary=True), warn=total_gzip_warn),
        humanize.naturalsize(total_gzip_change, binary=True),
        delta_color="inverse",
        delta_arrow="off",
        border=True,
        icon=_metric_icon(warn=total_gzip_warn),
        help=(
            "Total size of all JavaScript files after Gzip compression. A warning is shown when the size is above 10MB."
        ),
    )


@st.fragment(parallel=True)
def _render_entry_bundle_metric(selected_since: date) -> None:
    _total_gzip, _total_gzip_change, entry_gzip, entry_gzip_change = get_bundle_size_metrics(selected_since)
    entry_gzip_warn = entry_gzip > ENTRY_BUNDLE_WARNING_BYTES
    st.metric(
        _metric_text("Entry Bundle (gzip)", warn=entry_gzip_warn),
        _metric_text(humanize.naturalsize(entry_gzip, binary=True), warn=entry_gzip_warn),
        humanize.naturalsize(entry_gzip_change, binary=True),
        delta_color="inverse",
        delta_arrow="off",
        border=True,
        icon=_metric_icon(warn=entry_gzip_warn),
        help=(
            "Size of the entry point chunks (initial load) after Gzip compression. "
            "A warning is shown when the size is above 800KB."
        ),
    )


@st.fragment(parallel=True)
def _render_playwright_count_metric(selected_since: date) -> None:
    pw_count, pw_count_change = get_playwright_test_count_metrics(selected_since)
    st.metric(
        "Playwright Tests",
        f"{pw_count:,}",
        f"{pw_count_change:+,}",
        delta_color="off",
        delta_arrow="off",
        border=True,
        help="Total number of Playwright E2E tests (across all browsers).",
    )


@st.fragment(parallel=True)
def _render_failed_ci_checks_metric() -> None:
    failing_pct, failing_checks, total_checks, *_ = get_ci_failing_test_run_metrics()
    failing_pct_warn = total_checks > 0 and failing_pct > CI_FAILING_TEST_WARNING_PCT
    st.metric(
        _metric_text("Failed CI Checks", warn=failing_pct_warn),
        _metric_text(f"{failing_pct:.0f}%", warn=failing_pct_warn),
        f"{failing_checks}/{total_checks} checks",
        delta_color="red" if failing_checks > 0 else "off",
        delta_arrow="off",
        border=True,
        icon=_metric_icon(warn=failing_pct_warn),
        help=(
            "Percentage of GitHub checks on the last "
            f"{DEVELOP_COMMIT_WINDOW} commits to `develop` that failed. "
            "JavaScript and Playwright each count once through their aggregate check. "
            "Other checks and commit statuses count individually. "
            "The rate excludes skipped, cancelled, neutral, and in-progress checks. "
            "This ignores the timeframe selector. "
            f"A warning is shown when the rate is over {CI_FAILING_TEST_WARNING_PCT:.0f}%."
        ),
    )


@st.fragment(parallel=True)
def _render_failed_nightly_runs_metric(selected_since: date) -> None:
    nightly_pct, nightly_failing, nightly_total = get_nightly_run_metrics(selected_since)
    nightly_warn = nightly_failing > 0
    nightly_delta = f"{nightly_pct:.0f}% · {nightly_failing}/{nightly_total} runs" if nightly_total else "0/0 runs"
    st.metric(
        _metric_text("Failed Nightly Runs", warn=nightly_warn),
        _metric_text(str(nightly_failing), warn=nightly_warn),
        nightly_delta,
        delta_color="red" if nightly_warn else "off",
        delta_arrow="off",
        border=True,
        icon=_metric_icon(warn=nightly_warn),
        help=(
            "Number of failed [`nightly.yml`](https://github.com/streamlit/streamlit/actions/"
            "workflows/nightly.yml) runs on `develop` in the selected timeframe. "
            "The delta shows the failure rate and failed/total completed runs. "
            "Skipped, cancelled, and in-progress runs are ignored. "
            "A warning is shown when any nightly run failed."
        ),
    )


@st.fragment(parallel=True)
def _render_e2e_memory_metric(selected_since: date) -> None:
    metrics = get_playwright_e2e_resource_metrics(selected_since)
    memory_delta = metrics.memory_delta_mb
    memory_baseline = metrics.memory_mb - memory_delta if memory_delta is not None else 0
    memory_warn = (
        memory_delta is not None and memory_baseline > 0 and (memory_delta / memory_baseline > E2E_GROWTH_WARNING_RATIO)
    )
    label = "E2E Total Memory"
    if metrics.runner_count:
        label = f"{label} ({format_runner_count(metrics.runner_count)})"
    memory_value = f"{metrics.memory_mb / 1024:.1f} GiB" if metrics.memory_mb > 0 else "N/A"
    st.metric(
        _metric_text(label, warn=memory_warn),
        _metric_text(memory_value, warn=memory_warn),
        f"{memory_delta / 1024:+.1f} GiB" if memory_delta is not None else None,
        delta_color="inverse",
        delta_arrow="off",
        border=True,
        icon=_metric_icon(warn=memory_warn),
        help=(
            "Total resident memory across all runners in the latest successful [`playwright.yml`]"
            "(https://github.com/streamlit/streamlit/actions/workflows/playwright.yml) "
            "run on `develop`. The change uses the oldest successful run in the selected timeframe "
            "with the same runner count. A warning appears when memory grew by more than "
            f"{E2E_GROWTH_WARNING_RATIO:.0%}."
        ),
    )


@st.fragment(parallel=True)
def _render_e2e_median_duration_metric(selected_since: date) -> None:
    metrics = get_playwright_e2e_resource_metrics(selected_since)
    median_s, median_delta = metrics.median_s, metrics.median_delta_s
    median_baseline = median_s - median_delta
    median_warn = median_baseline > 0 and median_delta / median_baseline > E2E_GROWTH_WARNING_RATIO
    st.metric(
        _metric_text("Median E2E Test Duration", warn=median_warn),
        _metric_text(f"{median_s:.2f}s", warn=median_warn),
        f"{median_delta:+.2f}s",
        delta_color="inverse",
        delta_arrow="off",
        border=True,
        icon=_metric_icon(warn=median_warn),
        help=(
            "Median Playwright test duration from the latest successful "
            "[`playwright.yml`](https://github.com/streamlit/streamlit/actions/"
            "workflows/playwright.yml) run on `develop`, compared with the oldest "
            "successful `develop` run in the selected timeframe. A warning is shown "
            f"when duration grew by more than {E2E_GROWTH_WARNING_RATIO:.0%}."
        ),
    )


def render_ci_metrics(selected_since: date) -> None:
    """Paint all 10 KPI skeleton slots immediately and load each metric in parallel."""
    with st.grid(4):
        with st.skeleton(height=110):
            _render_python_coverage_metric(selected_since)
        with st.skeleton(height=110):
            _render_frontend_coverage_metric(selected_since)
        with st.skeleton(height=110):
            _render_wheel_size_metric(selected_since)
        with st.skeleton(height=110):
            _render_total_bundle_metric(selected_since)
        with st.skeleton(height=110):
            _render_entry_bundle_metric(selected_since)
        with st.skeleton(height=110):
            _render_playwright_count_metric(selected_since)
        with st.skeleton(height=110):
            _render_failed_ci_checks_metric()
        with st.skeleton(height=110):
            _render_failed_nightly_runs_metric(selected_since)
        with st.skeleton(height=110):
            _render_e2e_memory_metric(selected_since)
        with st.skeleton(height=110):
            _render_e2e_median_duration_metric(selected_since)


@st.fragment(parallel=True)
def _render_issue_action_items_body(selected_since: date) -> None:
    action_items = build_interrupt_action_items(since_date=selected_since)

    st.subheader(
        "High-priority bugs (P0, P1, P2)",
        help="""
Lists high-priority bugs that require attention within their SLA.
Please make sure that these bugs are assigned and are being worked on.

**SLAs (measured from the issue creation date):**
- **P0:** fix within **1 day**
- **P1:** fix within **1 week**
- **P2:** fix within **2 weeks**

The **SLA Due** column shows when the SLA is (or was) due and the **SLA Status** column
indicates whether a bug is still within its SLA or has already breached it.
""",
    )
    high_priority_bugs_df = action_items["high_priority_bugs"].copy()
    if high_priority_bugs_df.empty:
        st.success("Congrats, everything is done here!", icon=":material/celebration:")
    else:
        # Sort by priority (P0 first, then P1, then P2) and then by creation date (oldest first).
        high_priority_bugs_df["Priority_Sort"] = high_priority_bugs_df["Priority"].map(
            {"priority:P0": 0, "priority:P1": 1, "priority:P2": 2}
        )
        high_priority_bugs_df = high_priority_bugs_df.sort_values(by=["Priority_Sort", "Created"])

        # Compute SLA info based on the creation date and the priority-specific SLA target.
        created_ts = pd.to_datetime(high_priority_bugs_df["Created"], utc=True)
        sla_days = high_priority_bugs_df["Priority"].map(HIGH_PRIORITY_SLA_DAYS)
        sla_due_ts = created_ts + pd.to_timedelta(sla_days, unit="D")
        is_breached = pd.Timestamp.now(tz="UTC") > sla_due_ts

        high_priority_bugs_df["SLA"] = high_priority_bugs_df["Priority"].map(HIGH_PRIORITY_SLA_LABELS)
        high_priority_bugs_df["SLA Due"] = sla_due_ts
        high_priority_bugs_df["SLA Status"] = [["Breached"] if breached else ["Within SLA"] for breached in is_breached]

        # Wrap the priority in a list so it can be rendered as a colored chip via MultiselectColumn.
        high_priority_bugs_df["Priority"] = high_priority_bugs_df["Priority"].map(lambda priority: [priority])

        high_priority_bugs_df = high_priority_bugs_df.drop("Priority_Sort", axis=1)

        st.dataframe(
            high_priority_bugs_df,
            width="stretch",
            hide_index=True,
            column_order=[
                "Title",
                "URL",
                "Priority",
                "Created",
                "SLA",
                "SLA Due",
                "SLA Status",
                "Assignees",
            ],
            column_config={
                "Title": st.column_config.TextColumn("Title", width="large"),
                "URL": st.column_config.LinkColumn("URL", display_text="Open"),
                "Priority": st.column_config.MultiselectColumn(
                    "Priority",
                    options=[
                        "priority:P0",
                        "priority:P1",
                        "priority:P2",
                        "priority:P3",
                        "priority:P4",
                    ],
                    color=["red", "orange", "yellow", "blue", "gray"],
                    format_func=lambda label: label.removeprefix("priority:"),
                ),
                "Created": st.column_config.DatetimeColumn("Created", format="distance"),
                "SLA": st.column_config.TextColumn("SLA", help="SLA target based on the bug's priority."),
                "SLA Due": st.column_config.DatetimeColumn(
                    "SLA Due",
                    format="distance",
                    help="When the SLA is (or was) due, based on the creation date.",
                ),
                "SLA Status": st.column_config.MultiselectColumn(
                    "SLA Status",
                    options=["Within SLA", "Breached"],
                    color=["green", "red"],
                ),
                "Assignees": st.column_config.ListColumn("Assignees"),
            },
            alt="High-priority P0 to P2 bugs with SLA targets and breach status",
        )

    st.subheader(
        "Issues that need triage",
        help=f"""
Lists all issues with the `status:needs-triage` label.
To triage an issue, you need to try to reproduce the issue.
See the [issue triage guide]({ISSUE_TRIAGE_URL}) for the ground truth on issue labels and triage rules.

**If you are able to reproduce the issue:**
1. Add the `status:confirmed` label
2. Remove the `status:needs-triage` label
3. Add the correct priority label `priority:P{{0,1,2,3,4}}`
    1. **Important:** If it's a P0 bug, you should either start working on a fix or engaging with the people who can help take immediate action on the bug
    2. If it's a P1 or P2 bug, consider prioritizing fixing the bug yourself as that is a core responsibility of the Interrupt rotation
4. Add the corresponding feature(s) label `feature:{{the_feature}}` or `area:{{the_area}}`
5. If it's a regression, add the `type:regression` label
6. If this is a bug in an upstream library (eg: Base Web, Arrow), please add the `upstream` label
7. Respond in a comment thanking the user for filing their issue

**If you are unable to repro / they didn't provide enough information to debug:**
1. Add the `status:cannot-reproduce` and `status:awaiting-user-response` labels
2. Remove the `status:needs-triage` label
3. Respond in a comment thanking the user for filing their issue and asking them for more information on how to reproduce the issue. Be clear about what you tried and what results you were seeing.

**If it is not a bug, but intended behavior:**
1. Change to the type (e.g. to `type:enhancement` , or `type:docs`, …)
2. Remove the `status:needs-triage` label
3. Respond in a comment thanking the user for filing their issue, let them know that it is intended behavior, and close the issue.
""",
    )
    needs_triage_df = action_items["needs_triage"]
    if needs_triage_df.empty:
        st.success("Congrats, everything is done here!", icon=":material/celebration:")
    else:
        st.dataframe(
            needs_triage_df,
            width="stretch",
            hide_index=True,
            column_config={
                "Title": st.column_config.TextColumn("Title", width="large"),
                "URL": st.column_config.LinkColumn("URL", display_text="Open"),
                "Created": st.column_config.DatetimeColumn("Created", format="distance"),
                "Author": st.column_config.TextColumn("Author"),
            },
            alt="Open GitHub issues labeled status:needs-triage",
        )

    st.subheader(
        "Issues missing feature label",
        help=(
            "Every issue is expected to have at least one `feature:{the_feature}` or `area:{the_area}` label. "
            f"See the [issue triage guide]({ISSUE_TRIAGE_URL}#labels) for label definitions."
        ),
    )
    missing_labels_df = action_items["missing_labels_issues"]
    if missing_labels_df.empty:
        st.success("Congrats, everything is done here!", icon=":material/celebration:")
    else:
        st.dataframe(
            missing_labels_df,
            width="stretch",
            hide_index=True,
            column_config={
                "Title": st.column_config.TextColumn("Title", width="large"),
                "URL": st.column_config.LinkColumn("URL", display_text="Open"),
                "Created": st.column_config.DatetimeColumn("Created", format="distance"),
                "Author": st.column_config.TextColumn("Author"),
                "Labels": st.column_config.ListColumn("Labels"),
            },
            alt="Open GitHub issues missing a feature or area label",
        )

    st.subheader(
        "Confirmed bugs without a priority",
        help=f"""
Every confirmed bug is expected to be labeled with a `priority:P{{0,1,2,3,4}}` label.
See [Priorities in the issue triage guide]({ISSUE_TRIAGE_URL}#priorities) for the full definitions.

### P0

- A primary Streamlit user journey is effectively broken for nearly all users
- A high-risk security or compliance issue, even if not immediately user-visible

**Action:** Must be addressed ASAP with a hotfix

### P1

- Streamlit behavior blocks most users from doing something *without* a workaround
- A new or high profile feature is visibly broken in a common scenario
- Streamlit behavior causes a Major incident with an internal hosting partner (Community Cloud or SiS)
- A non-blocking but noticeable regression (>5% of users will notice) in a primary user journey or Streamlit behavior including:
    - Performance regression
    - Visual or design issue
    - Behavior change which breaks backwards compatibility

**Action:** If found pre-release, we will not release. If found after release, we should fix within 2 weeks and will assess a hotfix.

### P2

- Streamlit behavior blocks many users from doing something — but there is a workaround
- Something is visibly broken in an `experimental_` feature
- Streamlit behavior blocks many users from doing something specifically with a key dependency.
- A less noticeable regression (visual/design or performance) or confusing behavior

**Action:** If it's a regression and/or has a straightforward and low-risk fix, we should try to fix it in the next release. Otherwise, assess case by case.

### P3/P4

- Streamlit blocks users in specific situations (e.g. use of an outside dependency)
- Small stylistic changes
- Scenarios that have very specific situations and are difficult to reproduce.

*Distinguishing P3/P4 is more of a judgment call. Upvotes/comments in Github can also distinguish these, or even indicate visibility to move to P2.*

**Action:** It can be fixed opportunistically but should not be especially prioritized by core engineers. We may also accept an outside contribution, or fix it as a papercut.
""",
    )
    unprioritized_bugs_df = action_items["unprioritized_bugs"]
    if unprioritized_bugs_df.empty:
        st.success("Congrats, everything is done here!", icon=":material/celebration:")
    else:
        st.dataframe(
            unprioritized_bugs_df,
            width="stretch",
            hide_index=True,
            column_config={
                "Title": st.column_config.TextColumn("Title", width="large"),
                "URL": st.column_config.LinkColumn("URL", display_text="Open"),
                "Created": st.column_config.DatetimeColumn("Created", format="distance"),
                "Author": st.column_config.TextColumn("Author"),
            },
            alt="Confirmed open bugs missing a priority label",
        )

    st.subheader(
        "Open release PRs",
        help=f"""
Lists open automated release PRs (`[chore] Release vX.Y.Z` from `github-actions[bot]`).
These back-merge the release branch into `develop` and only update version identifiers
(`lib/pyproject.toml`, `uv.lock`, `frontend/package.json` and the frontend workspace packages).

Also lists every open PR in [`{CONDA_FORGE_STREAMLIT_FEEDSTOCK}`](https://github.com/{CONDA_FORGE_STREAMLIT_FEEDSTOCK}).
After a Streamlit release, the conda-forge version bump PR needs to be reviewed and merged
so the new version is available on conda-forge.

These PRs need a human approval before they become mergeable and are not assigned to anyone
by default, so they can sit unnoticed. The Interrupt should make sure each one gets reviewed
and merged.
""",
    )
    release_prs_df = action_items["open_release_prs"]
    if release_prs_df.empty:
        st.success("Congrats, everything is done here!", icon=":material/celebration:")
    else:
        st.dataframe(
            release_prs_df,
            width="stretch",
            hide_index=True,
            column_config={
                "Title": st.column_config.TextColumn("Title", width="large"),
                "Repository": st.column_config.TextColumn("Repository", width="medium"),
                "URL": st.column_config.LinkColumn("URL", display_text="Open"),
                "Created": st.column_config.DatetimeColumn("Created", format="distance"),
                "Author": st.column_config.TextColumn("Author"),
            },
            alt="Open automated release PRs and conda-forge feedstock PRs",
        )

    st.subheader(
        "Open bot PRs",
        help="""
Lists all open PRs from bots (Dependabot, GitHub Actions, etc.) in `streamlit/streamlit`, excluding
automated release PRs which have their own section above. Please try to review and merge these PRs
if it requires no or only minor changes. Dependabot and GitHub Actions PRs from other Streamlit
repos such as `streamlit/docs` are listed under Open PRs in important repos instead.

For Dependabot dependency updates:
- In some cases, the PR will require manually updating the `NOTICES` file by checking out the dependency PR, running `yarn install` in `frontend`, and running `make update-notices` from repo root.
- If our CI indicates that updating the dependency will likely require bigger changes, just close the PR with a brief message and add the dependency to our https://github.com/streamlit/streamlit/blob/develop/.github/dependabot.yml ignore list. [Example PR](https://github.com/streamlit/streamlit/pull/10630)
 """,
    )
    bot_prs_df = action_items["open_bot_prs"]
    if bot_prs_df.empty:
        st.success("Congrats, everything is done here!", icon=":material/celebration:")
    else:
        st.dataframe(
            bot_prs_df,
            width="stretch",
            hide_index=True,
            column_config={
                "Title": st.column_config.TextColumn("Title", width="large"),
                "URL": st.column_config.LinkColumn("URL", display_text="Open"),
                "Created": st.column_config.DatetimeColumn("Created", format="distance"),
                "Author": st.column_config.TextColumn("Author"),
            },
            alt="Open Dependabot and bot pull requests in streamlit/streamlit",
        )

    st.subheader(
        "Issues waiting for team response",
        help="Lists all issues that are waiting for a response from the team.",
    )
    waiting_for_team_response_df = action_items["waiting_for_team_response"]
    if waiting_for_team_response_df.empty:
        st.success("Congrats, everything is done here!", icon=":material/celebration:")
    else:
        st.dataframe(
            waiting_for_team_response_df,
            width="stretch",
            hide_index=True,
            column_config={
                "Title": st.column_config.TextColumn("Title", width="large"),
                "URL": st.column_config.LinkColumn("URL", display_text="Open"),
                "Created": st.column_config.DatetimeColumn("Created", format="distance"),
                "Author": st.column_config.TextColumn("Author"),
                "Labels": st.column_config.ListColumn("Labels"),
            },
            alt="Open GitHub issues waiting for a team response",
        )


def render_issue_action_items(selected_since: date) -> None:
    """Paint the action-items skeleton immediately and load issue tables in parallel."""
    with st.skeleton(height=600):
        _render_issue_action_items_body(selected_since)


@st.fragment(parallel=True)
def render_docs_release_mismatch() -> None:
    """Warn when docs release notes lag a newer minor or major PyPI release.

    Patch releases are not published in the release notes, so a patch-only
    difference does not raise this warning.
    """
    status = get_docs_release_status()
    pypi_version = status["pypi_version"]
    docs_version = status["docs_version"]
    fetch_error = status["error"]
    if fetch_error and not status["is_outdated"]:
        st.warning(f"Could not compare the PyPI and docs Streamlit versions. {fetch_error}")
        return
    if not status["is_outdated"]:
        return
    st.error(
        f"[PyPI]({PYPI_STREAMLIT_PROJECT_URL}) has **{pypi_version}**, but the "
        f"[release notes]({DOCS_RELEASE_NOTES_URL}) still list **{docs_version}** as latest. "
        "Update the docs so the same version appears on that page. "
        f"See [Update the documentation]({RELEASE_PROCESS_DOCS_SECTION_URL}).",
        icon=":material/error:",
        title="Release notes are behind PyPI",
    )


@st.fragment(parallel=True)
def render_open_pypi_milestone() -> None:
    """Warn Interrupt when the GitHub milestone for the latest PyPI version is still open."""
    status = get_pypi_milestone_status()
    pypi_version = status["pypi_version"]
    milestone_title = status["milestone_title"]
    milestone_url = status["milestone_url"]
    fetch_error = status["error"]
    if fetch_error and not status["is_open"]:
        st.warning(f"Could not check the GitHub milestone for the PyPI version. {fetch_error}")
        return
    if not status["is_open"]:
        return
    open_issue_count = status["open_issue_count"]
    open_issues_text = ""
    if isinstance(open_issue_count, int):
        issue_word = "issue" if open_issue_count == 1 else "issues"
        open_issues_text = f" ({open_issue_count} open {issue_word})"
    st.error(
        f"[PyPI]({PYPI_STREAMLIT_PROJECT_URL}) has **{pypi_version}**, but the "
        f"[`{milestone_title}` milestone]({milestone_url}) is still open{open_issues_text}. "
        "Close that GitHub milestone now that the version is released. "
        f"See the [milestones list]({GITHUB_MILESTONES_URL}).",
        icon=":material/error:",
        title="Release milestone is still open",
    )


@st.fragment(parallel=True)
def render_snowflake_cdn_status() -> None:
    """Warn Interrupt when the latest PyPI version is missing from the Snowflake CDN."""
    status = get_snowflake_cdn_status()
    pypi_version = status["pypi_version"]
    missing_assets = status["missing_assets"]
    fetch_error = status["error"]
    if fetch_error and not status["is_missing"]:
        version_context = f" for **{pypi_version}**" if pypi_version else ""
        st.warning(
            f"Could not check Snowflake CDN static assets{version_context}. {fetch_error}",
            icon=":material/warning:",
        )
        return
    if not status["is_missing"]:
        return

    missing_envs = list(dict.fromkeys(asset["environment"] for asset in missing_assets))
    envs_text = " and ".join(missing_envs)
    missing_lines = "\n".join(
        f"- **{asset['environment'].capitalize()}**: [`{asset['path']}`]({asset['url']}) ({asset['detail']})"
        for asset in missing_assets
    )
    st.error(
        f"[PyPI]({PYPI_STREAMLIT_PROJECT_URL}) has **{pypi_version}**, but its static assets are not yet "
        f"available on the Snowflake {envs_text} CDN:\n\n"
        f"{missing_lines}\n\n"
        "Run the Jenkins `Streamlit/streamlit-build` job(s) so SiS loads static assets from the CDN. "
        f"See [Deploy static assets for SiS]({RELEASE_PROCESS_CDN_SECTION_URL}).",
        icon=":material/error:",
        title="Snowflake CDN static assets are missing",
    )
    if fetch_error:
        st.warning(
            f"Some Snowflake CDN checks could not be completed. {fetch_error}",
            icon=":material/warning:",
        )


@st.fragment(parallel=True)
def render_anaconda_release_status() -> None:
    """Warn Interrupt when the latest PyPI version is not yet on the Anaconda channel."""
    status = get_anaconda_release_status()
    pypi_version = status["pypi_version"]
    anaconda_version = status["anaconda_version"]
    fetch_error = status["error"]
    if fetch_error and not status["is_missing"]:
        version_context = f" for **{pypi_version}**" if pypi_version else ""
        st.warning(
            f"Could not check the Anaconda channel{version_context}. {fetch_error}",
            icon=":material/warning:",
        )
        return
    if not status["is_missing"]:
        return

    latest_text = f"still lists **{anaconda_version}** as latest" if anaconda_version else "does not list it yet"
    st.warning(
        f"[PyPI]({PYPI_STREAMLIT_PROJECT_URL}) has **{pypi_version}**, but the "
        f"[Anaconda `anaconda` channel]({ANACONDA_STREAMLIT_OVERVIEW_URL}) {latest_text}. "
        "Request publication in `#anaconda-snowflake-technical` if not already requested "
        "(publication typically takes 1-2 days). "
        f"See [Verify and close out]({RELEASE_PROCESS_CLOSEOUT_SECTION_URL}).",
        icon=":material/warning:",
        title="Anaconda channel is behind PyPI",
    )


@st.fragment(parallel=True)
def render_github_release_status() -> None:
    """Warn Interrupt when the GitHub tag or release for the latest PyPI version is missing."""
    status = get_github_release_status()
    pypi_version = status["pypi_version"]
    tag_name = status["tag_name"] or pypi_version
    fetch_error = status["error"]
    if fetch_error and not status["is_missing"]:
        version_context = f" for **{pypi_version}**" if pypi_version else ""
        st.warning(
            f"Could not check the GitHub tag and release{version_context}. {fetch_error}",
            icon=":material/warning:",
        )
        return
    if not status["is_missing"]:
        return

    tag_missing = not status["tag_exists"] and status["tag_error"] is None
    release_missing = not status["release_exists"] and status["release_error"] is None
    missing_items: list[str] = []
    if tag_missing:
        missing_items.append(
            f"- **GitHub tag** `{tag_name}` not found ([tags]({GITHUB_TAGS_URL}), "
            f"[process]({RELEASE_PROCESS_TAG_SECTION_URL}))"
        )
    if release_missing:
        missing_items.append(
            f"- **GitHub release** `{tag_name}` not published ([releases]({GITHUB_RELEASES_URL}), "
            f"[process]({RELEASE_PROCESS_PUBLISH_SECTION_URL}))"
        )

    if tag_missing and release_missing:
        title = "GitHub tag and release are missing"
        subject = "GitHub tag and GitHub release are"
    elif tag_missing:
        title = "GitHub tag is missing"
        subject = "GitHub tag is"
    else:
        title = "GitHub release is missing"
        subject = "GitHub release is"

    st.error(
        f"[PyPI]({PYPI_STREAMLIT_PROJECT_URL}) has **{pypi_version}**, but the matching "
        f"{subject} missing:\n\n" + "\n".join(missing_items),
        icon=":material/error:",
        title=title,
    )
    if fetch_error:
        st.warning(
            f"Some GitHub tag/release checks could not be completed. {fetch_error}",
            icon=":material/warning:",
        )


@st.fragment(parallel=True)
def _render_release_checks_table_body() -> None:
    github_release_status = get_github_release_status()
    docs_status = get_docs_release_status()
    milestone_status = get_pypi_milestone_status()
    cdn_status = get_snowflake_cdn_status()
    anaconda_status = get_anaconda_release_status()

    pypi_version = (
        github_release_status["pypi_version"]
        or docs_status["pypi_version"]
        or milestone_status["pypi_version"]
        or cdn_status["pypi_version"]
        or anaconda_status["pypi_version"]
    )
    if pypi_version:
        st.caption(
            f"Post-release verification for [Streamlit {pypi_version} on PyPI]({PYPI_STREAMLIT_PROJECT_URL}). "
            f"See the [Core release and patch process]({RELEASE_PROCESS_URL})."
        )
    else:
        st.caption(f"See the [Core release and patch process]({RELEASE_PROCESS_URL}).")

    checks_df = build_release_checks_table(
        github_release_status=github_release_status,
        docs_status=docs_status,
        milestone_status=milestone_status,
        cdn_status=cdn_status,
        anaconda_status=anaconda_status,
    )
    st.table(
        checks_df,
        border="horizontal",
        hide_index=True,
        alt="Post-release status checks for the latest Streamlit PyPI version",
    )


def render_release_checks_table() -> None:
    st.subheader(
        "Latest release checks",
        help=(
            "Verifies that the latest Streamlit release on PyPI is synced across GitHub tags, "
            "GitHub releases, GitHub milestones, documentation, Snowflake preprod and production "
            "CDNs, and the Anaconda channel."
        ),
    )
    with st.skeleton(height=300):
        _render_release_checks_table_body()


@st.fragment(parallel=True)
def _render_flaky_tests_body(selected_since: date) -> None:
    flaky_tests_df = get_flaky_tests(
        selected_since,
        min_failures=FLAKY_TEST_MIN_FAILURES,
    )
    # Always hide expected flaky tests
    if not flaky_tests_df.empty:
        mask_not_expected = ~flaky_tests_df["Test"].apply(
            lambda t: any(t.startswith(prefix) for prefix in EXPECTED_FLAKY_TESTS)
        )
        flaky_tests_df = flaky_tests_df[mask_not_expected]

    if flaky_tests_df.empty:
        st.success("Congrats, everything is done here!", icon=":material/celebration:")
    else:
        flaky_tests_df = flaky_tests_df.sort_values(by="Failures", ascending=False)
        st.dataframe(
            flaky_tests_df,
            width="stretch",
            hide_index=True,
            column_config={
                "Test": st.column_config.TextColumn("Test", width="large"),
                "Failures": st.column_config.NumberColumn("Failures"),
                "Workflow Run": st.column_config.LinkColumn("Last Workflow Run", display_text="Open"),
                "Last Failure Date": st.column_config.DatetimeColumn(format="distance"),
            },
            alt="Flaky tests with frequent CI failures in the selected timeframe",
        )


def render_flaky_tests(selected_since: date) -> None:
    st.subheader(
        f"Flaky tests with ≥ {FLAKY_TEST_MIN_FAILURES} failures",
        help=f"""
Lists flaky tests with ≥ {FLAKY_TEST_MIN_FAILURES} failures in the selected timeframe.

Please try to investigate and stabilize these tests or add a `@pytest.mark.flaky(reruns=3)`
marker as a last resort.
""",
    )
    with st.skeleton(height=200):
        _render_flaky_tests_body(selected_since)


@st.fragment(parallel=True)
def render_ci_test_annotations() -> None:
    annotations_help = """
Lists unique check-run annotations from the latest successful test workflows on `develop`.
- Python uses `py-unit-tests (max)`.
- JavaScript uses `js-static-checks`, the test shards, and `js-unit-tests`.

These include deprecation warnings, resource warnings, errors that did not fail the job,
and tool notices (for example Knip). Please investigate and fix them so the next run is clean.

This ignores the timeframe selector.
"""
    header = st.empty()
    header.subheader("CI test annotations", help=annotations_help)
    with st.skeleton(height=200):
        annotations_df, sources = get_ci_test_annotations()
        source_links = [f"[`{source['job']}`]({source['job_url']})" for source in sources if source.get("job_url")]
        if source_links:
            header.subheader(
                "CI test annotations",
                help=annotations_help + "\nLatest successful runs on `develop`: " + " · ".join(source_links),
            )

        missing_jobs = [source["job"] for source in sources if not source.get("job_url")]
        if missing_jobs:
            st.warning(
                "Could not find the latest successful "
                + " / ".join(f"`{job}`" for job in missing_jobs)
                + " job on `develop`."
            )

        if annotations_df.empty:
            if not missing_jobs:
                st.success("Congrats, everything is done here!", icon=":material/celebration:")
        else:
            annotations_df = annotations_df.copy()
            annotations_df["Level"] = annotations_df["Level"].map(lambda level: [level])
            annotations_df["Job"] = annotations_df["Job"].map(lambda job: [job])
            st.dataframe(
                annotations_df,
                width="stretch",
                hide_index=True,
                column_order=["Level", "Job", "Message", "Location", "Count", "URL"],
                column_config={
                    "Level": st.column_config.MultiselectColumn(
                        "Level",
                        options=["error", "warning", "notice"],
                        color=["red", "orange", "blue"],
                    ),
                    "Job": st.column_config.MultiselectColumn(
                        "Job",
                        options=sorted({source["job"] for source in sources if source.get("job_url")}),
                    ),
                    "Message": st.column_config.TextColumn("Message", width="large"),
                    "Location": st.column_config.TextColumn("Location"),
                    "Count": st.column_config.NumberColumn("Count"),
                    "URL": st.column_config.LinkColumn("Job", display_text="Open"),
                },
                alt="Unique annotations from the latest Python and JavaScript test workflows",
            )


@st.fragment(parallel=True)
def _render_dependabot_alerts_body() -> None:
    alerts_df = get_dependabot_alerts()
    if alerts_df.empty:
        st.success("Congrats, everything is done here!", icon=":material/celebration:")
    else:
        alerts_df = alerts_df.copy()
        alerts_df["Severity"] = alerts_df["Severity"].map(lambda severity: [severity])
        st.dataframe(
            alerts_df,
            width="stretch",
            hide_index=True,
            column_order=[
                "Severity",
                "Package",
                "Ecosystem",
                "Manifest",
                "Summary",
                "Advisory",
                "Patched",
                "Created",
                "URL",
            ],
            column_config={
                "Severity": st.column_config.MultiselectColumn(
                    "Severity",
                    options=["critical", "high", "medium", "low"],
                    color=["red", "orange", "yellow", "blue"],
                ),
                "Package": st.column_config.TextColumn("Package"),
                "Ecosystem": st.column_config.TextColumn("Ecosystem"),
                "Manifest": st.column_config.TextColumn("Manifest"),
                "Summary": st.column_config.TextColumn("Summary", width="large"),
                "Advisory": st.column_config.TextColumn("Advisory"),
                "Patched": st.column_config.TextColumn("Patched"),
                "Created": st.column_config.DatetimeColumn("Created", format="distance"),
                "URL": st.column_config.LinkColumn("Alert", display_text="Open"),
            },
            alt="Open Dependabot security alerts for streamlit/streamlit",
        )


def render_dependabot_alerts() -> None:
    st.subheader(
        "Dependabot alerts",
        help="""
Open Dependabot alerts for `streamlit/streamlit`. Please investigate and get this list to 0:
bump the dependency or merge a Dependabot PR.

If an alert isn't fixable and the dependency is unused, it is fine to dismiss the alert instead.

Open alerts: [streamlit/streamlit Dependabot](https://github.com/streamlit/streamlit/security/dependabot?q=is%3Aopen)

The GitHub token needs the `security_events` scope (classic) or Dependabot alerts read permission.
This ignores the timeframe selector.
""",
    )
    with st.skeleton(height=200):
        _render_dependabot_alerts_body()


@st.fragment(parallel=True)
def _render_monitored_repo_prs_body() -> None:
    monitored_repo_prs_df = get_monitored_repo_open_prs()
    monitored_repo_prs_df = (
        monitored_repo_prs_df[~monitored_repo_prs_df["Draft"]]
        if not monitored_repo_prs_df.empty
        else monitored_repo_prs_df
    )
    if monitored_repo_prs_df.empty:
        st.success("Congrats, everything is done here!", icon=":material/celebration:")
    else:
        st.dataframe(
            monitored_repo_prs_df[["Title", "Repository", "URL", "Created", "Updated", "Author"]],
            width="stretch",
            hide_index=True,
            column_config={
                "Title": st.column_config.TextColumn("Title", width="large"),
                "Repository": st.column_config.TextColumn("Repository", width="medium"),
                "URL": st.column_config.LinkColumn("URL", display_text="Open"),
                "Created": st.column_config.DatetimeColumn("Created", format="distance"),
                "Updated": st.column_config.DatetimeColumn("Updated", format="distance"),
                "Author": st.column_config.TextColumn("Author"),
            },
            alt="Open pull requests ready for review across monitored Streamlit repositories",
        )


def render_monitored_repo_prs() -> None:
    monitored_repos_help = "\n".join(f"- `{repo}`" for repo in MONITORED_INTERRUPT_REPOS)
    bot_only_repos_help = "\n".join(
        f"- `{repo}` (Dependabot and GitHub Actions PRs only)"
        for repo in BOT_PR_INTERRUPT_REPOS
        if repo not in MONITORED_INTERRUPT_REPOS
    )
    st.subheader(
        "Open PRs in important repos",
        help=(
            "Track open pull requests in Streamlit-maintained repos that may need interrupt "
            "rotation attention.\n\n"
            "Only PRs that are ready for review appear here. If a PR is not ready, mark it as "
            "draft so it does not show up in this view.\n\n"
            "Interrupt may need to review, approve, and merge PRs for these repos.\n\n"
            "If any PR shown in this view should really be tracked as a GitHub issue in "
            "`streamlit/streamlit` instead, close the PR (or move it back to draft) and ask the "
            "user to open an issue or feature request in `streamlit/streamlit`.\n\n"
            "Monitored repos:\n" + monitored_repos_help + ("\n" + bot_only_repos_help if bot_only_repos_help else "")
        ),
    )
    with st.skeleton(height=200):
        _render_monitored_repo_prs_body()


@st.fragment(parallel=True)
def _render_confirmed_bugs_without_repro_body(selected_since: date) -> None:
    confirmed_bugs_without_repro_df = get_confirmed_bugs_without_repro_script(selected_since)
    if confirmed_bugs_without_repro_df.empty:
        st.caption("Nothing to show right now.")
    else:
        st.dataframe(
            confirmed_bugs_without_repro_df,
            width="stretch",
            hide_index=True,
            column_config={
                "Title": st.column_config.TextColumn("Title", width="large"),
                "URL": st.column_config.LinkColumn("URL", display_text="Open"),
                "Created": st.column_config.DatetimeColumn("Created", format="distance"),
                "Author": st.column_config.TextColumn("Author"),
            },
            alt="Confirmed bugs created in the selected timeframe without a runnable repro script",
        )


def render_confirmed_bugs_without_repro(selected_since: date) -> None:
    st.subheader(
        "Confirmed bugs without a reproducible script",
        help="""
Confirmed bugs (`status:confirmed` & `type:bug`) created in the selected timeframe that don't have a reproducible script.

**"Reproducible script" here means a runnable repro committed by the team**, either a `gh-<issue-id>` folder in [streamlit/st-issues](https://github.com/streamlit/st-issues) or an `issues/<issue-id>/repro_app.py` in the agent wiki. It does **not** mean the "Reproducible Code Example" snippet in the issue body - most issues have that from the bug-report template, so it doesn't count here.

This view is informational only - no action is required. Adding a reproducible script is best-effort: if a bug isn't easily reproducible via the [streamlit/st-issues](https://github.com/streamlit/st-issues) app, it's fine to skip writing a script.

**How to add a new repro case to [streamlit/st-issues](https://github.com/streamlit/st-issues):**
1. [Create a new folder in `issues`](https://github.com/streamlit/st-issues/new/main/issues) with this naming pattern: `gh-<GITHUB_ISSUE_ID>`.
2. Create an `app.py` file in the created issue folder and use it to reproduce the issue.
3. Once the issue is added, it should be automatically accessible from the deployed issue explorer after a page refresh.
4. Make sure to link the issue app in the respective issue on Github. Tip: Inside the Issue Description expander, you can find a markdown snippet that allows you to easily add a badge to the GitHub issue. Add this to the issue body in the Steps to reproduce section.
""",
    )
    with st.skeleton(height=200):
        _render_confirmed_bugs_without_repro_body(selected_since)


@st.fragment(parallel=True)
def _render_reported_bugs_body(selected_since: date) -> None:
    reported_bugs_df = get_reported_bugs(selected_since)
    if reported_bugs_df.empty:
        st.success("No bugs were reported in the selected timeframe.", icon=":material/celebration:")
    else:
        st.dataframe(
            reported_bugs_df,
            width="stretch",
            hide_index=True,
            column_config={
                "Title": st.column_config.TextColumn("Title", width="large"),
                "URL": st.column_config.LinkColumn("URL", display_text="Open"),
                "State": st.column_config.MultiselectColumn(
                    "State",
                    options=["open", "closed"],
                    color=["green", "gray"],
                    format_func=lambda state: state.capitalize(),
                ),
                "Priority": st.column_config.MultiselectColumn(
                    "Priority",
                    options=[
                        "priority:P0",
                        "priority:P1",
                        "priority:P2",
                        "priority:P3",
                        "priority:P4",
                    ],
                    color=["red", "orange", "yellow", "blue", "gray"],
                    format_func=lambda label: label.removeprefix("priority:"),
                ),
                "Confirmed": st.column_config.CheckboxColumn(
                    "Confirmed",
                    help="Whether the bug has the `status:confirmed` label.",
                ),
                "Created": st.column_config.DatetimeColumn("Created", format="distance"),
                "Author": st.column_config.TextColumn("Author"),
                "Labels": st.column_config.ListColumn("Labels"),
            },
            alt="Bugs reported in the selected timeframe with state, priority, and confirmation status",
        )


def render_reported_bugs(selected_since: date) -> None:
    st.subheader(
        "Bugs reported in the timeframe",
        help=(
            "Lists all bugs (labeled `type:bug`) that were reported in the selected timeframe, "
            "regardless of whether they are still open or already closed. Useful for tracking the "
            "overall bug influx during the interrupt rotation."
        ),
    )
    with st.skeleton(height=200):
        _render_reported_bugs_body(selected_since)


@st.fragment(parallel=True)
def _render_community_pr_action_items_body(selected_since: date) -> None:
    action_items = build_interrupt_action_items(since_date=selected_since)

    st.info(
        "We no longer accept new community PRs. The views below are read-only and "
        "informational - no action is required from the person on Interrupt.",
        icon=":material/info:",
    )

    st.subheader(
        "Community PRs missing labels",
        help="Every community PR is expected to be labeled with a `change:*` and `impact:*` label.",
    )
    missing_labels_prs_df = action_items["missing_labels_prs"]
    if missing_labels_prs_df.empty:
        st.caption("Nothing to show right now.")
    else:
        st.dataframe(
            missing_labels_prs_df,
            width="stretch",
            hide_index=True,
            column_config={
                "Title": st.column_config.TextColumn("Title", width="large"),
                "URL": st.column_config.LinkColumn("URL", display_text="Open"),
                "Created": st.column_config.DatetimeColumn("Created", format="distance"),
                "Labels": st.column_config.ListColumn("Labels"),
            },
            alt="Community pull requests missing required change or impact labels",
        )

    st.subheader(
        "Community feature PRs needing product approval labels",
        help="""
Feature PRs from community (`change:feature` and `impact:users`) need to be labeled with:
- `status:needs-product-approval`: Marks the PR to need a review from product before technical review.
- `status:product-approved`: PRs that have been approved by product. This is usually applied by a PM.
- `do-not-merge`: PRs that should not be merged.
""",
    )
    prs_needing_approval_df = action_items["prs_needing_approval"]
    if prs_needing_approval_df.empty:
        st.caption("Nothing to show right now.")
    else:
        st.dataframe(
            prs_needing_approval_df,
            width="stretch",
            hide_index=True,
            column_config={
                "Title": st.column_config.TextColumn("Title", width="large"),
                "URL": st.column_config.LinkColumn("URL", display_text="Open"),
                "Created": st.column_config.DatetimeColumn("Created", format="distance"),
                "Labels": st.column_config.ListColumn("Labels"),
            },
            alt="Community feature pull requests needing product approval labels",
        )

    st.subheader(
        "Community PRs ready for review",
        help="""
Lists community PRs that are ready for technical review. These PRs meet all the criteria:
- Not in draft state
- No "[WIP]" in the title
- Has both `change:*` and `impact:*` labels
- No blocking labels (`do-not-merge`, `status:needs-product-approval`, `status:awaiting-user-response`)

This view is informational only - no action is required. It is shown for visibility into existing open community PRs.
""",
    )
    community_prs_ready_df = action_items["community_prs_ready_for_review"]
    if community_prs_ready_df.empty:
        st.caption("Nothing to show right now.")
    else:
        st.dataframe(
            community_prs_ready_df,
            width="stretch",
            hide_index=True,
            column_config={
                "Title": st.column_config.TextColumn("Title", width="large"),
                "URL": st.column_config.LinkColumn("URL", display_text="Open"),
                "Created": st.column_config.DatetimeColumn("Created", format="distance"),
                "Updated": st.column_config.DatetimeColumn("Updated", format="distance"),
                "Assignees": st.column_config.ListColumn("Assignees"),
                "Labels": st.column_config.ListColumn("Labels"),
            },
            alt="Community pull requests ready for technical review",
        )


def render_community_pr_action_items(selected_since: date) -> None:
    """Paint the community-PR skeleton immediately and load PR tables in parallel."""
    with st.skeleton(height=400):
        _render_community_pr_action_items_body(selected_since)


# Main app
st.title("Interrupt rotation", icon=":material/stethoscope:")
st.caption(
    "This dashboard provides an overview of repository health and areas that require attention. "
    f"See the [issue triage guide]({ISSUE_TRIAGE_URL}) for label definitions and triage rules."
)

timeframe = st.sidebar.selectbox(
    "Select timeframe",
    ("Last 7 days", "Last 14 days"),
    index=0,
)
if st.sidebar.button(":material/refresh: Refresh data", width="stretch"):
    clear_interrupt_caches()

days = 14 if timeframe == "Last 14 days" else 7
since = date.today() - timedelta(days=days)

# All slow sections are `parallel=True` fragments dispatched here. During a full
# rerun they run concurrently in the coordinator thread pool, so the issue/PR
# snapshot, CI-artifact downloads, flaky-test annotations, unit-test annotations,
# Dependabot alerts, and monitored-repo PR fetches overlap instead of running one
# after another on the main thread.
render_ci_metrics(since)

st.header("Action required", icon=":material/checklist:")
render_github_release_status()
render_docs_release_mismatch()
render_open_pypi_milestone()
render_snowflake_cdn_status()
render_anaconda_release_status()

render_issue_action_items(since)

render_flaky_tests(since)

render_ci_test_annotations()

render_dependabot_alerts()

render_monitored_repo_prs()

render_release_checks_table()

st.header("For reference", icon=":material/visibility:")
st.caption("Informational views only. No action is required from the person on Interrupt.")
reference_views = st.expander(
    "Show reference views",
    expanded=False,
    key="show_reference_views",
    on_change="rerun",
)
with reference_views:
    if reference_views.open:
        st.markdown(
            "[![OSSF Scorecard](https://img.shields.io/ossf-scorecard/github.com/streamlit/streamlit"
            "?label=openssf+scorecard&style=flat)](https://scorecard.dev/viewer/?uri=github.com/streamlit/streamlit) "
            "[![Socket.dev Rating](https://badge.socket.dev/pypi/package/streamlit)]"
            "(https://socket.dev/pypi/package/streamlit) "
            "[![Spectra Assure Community Badge](https://secure.software/pypi/badge/streamlit)]"
            "(https://secure.software/pypi/packages/streamlit) "
            "[![Libraries.io dependency status for latest release]"
            "(https://img.shields.io/librariesio/release/pypi/streamlit)]"
            "(https://libraries.io/pypi/streamlit) "
            "[![Libraries.io SourceRank](https://img.shields.io/librariesio/sourcerank/pypi/streamlit)]"
            "(https://libraries.io/pypi/streamlit) "
            "[![Snyk Monitoring](https://snyk.io/test/github/streamlit/streamlit/badge.svg)]"
            "(https://security.snyk.io/package/pip/streamlit)"
        )
        render_confirmed_bugs_without_repro(since)

        render_reported_bugs(since)

        render_community_pr_action_items(since)
