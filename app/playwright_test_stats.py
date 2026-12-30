from __future__ import annotations

import json
from datetime import datetime, timedelta
from io import BytesIO
from typing import Any
from zipfile import ZipFile

import pandas as pd
import streamlit as st

from app.utils import echarts as ec
from app.utils.github_utils import (
    download_artifact,
    fetch_artifacts,
    fetch_workflow_runs,
)
from app.utils.playwright_stats import format_runner_count, get_runner_count

BROWSER_COLORS = {"Chromium": "#4285F4", "Firefox": "#FF7139", "Webkit": "#006CFF"}
REDS = ["#fcbba1", "#fb6a4a", "#cb181d", "#67000d"]


def color_by(option: dict[str, Any], *, dimension: str, colors: list[str], title: str | None = None) -> dict[str, Any]:
    """Color the bars of a single-series chart by a numeric dataset column.

    Shows a color legend on the right when ``title`` is set.
    """
    source: pd.DataFrame = option["dataset"]["source"]
    values = source[dimension]
    visual_map: dict[str, Any] = {
        "type": "continuous",
        "seriesIndex": 0,
        "dimension": list(source.columns).index(dimension),
        "min": float(values.min()),
        "max": float(values.max()),
        "inRange": {"color": colors},
        "show": title is not None,
        "orient": "vertical",
        "right": 0,
        "top": "middle",
        "itemHeight": 120,
    }
    if title:
        visual_map["text"] = [f"{title}\n{values.max():.4g}", f"{values.min():.4g}"]
        option.setdefault("grid", {})["right"] = 110
    option["visualMap"] = visual_map
    return option


st.set_page_config(page_title="Playwright test stats", page_icon=":material/theater_comedy:", layout="wide")

title_row = st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center")
with title_row:
    st.title("Playwright test stats", icon=":material/theater_comedy:")
    if st.button(":material/refresh: Refresh Data", type="tertiary"):
        fetch_workflow_runs.clear()

st.caption(
    "This page visualizes Playwright end-to-end test statistics over time, "
    "based on the `playwright.yml` workflow runs on the develop branch."
)

# Sidebar controls
time_period = st.sidebar.selectbox(
    "Time period",
    options=["Last 7 days", "Last 30 days", "Last 90 days", "All time"],
    help="The time period to display test stats for. "
    "But it will still only load the last X workflow runs as defined by the slider below.",
    index=3,
)
workflow_runs_limit = st.sidebar.slider(
    "Number of workflow runs",
    min_value=50,
    max_value=250,
    value=50,
    step=50,
    help="This is equivalent to the number of commits to develop to include in the analysis.",
)

since_date: datetime | None
if time_period == "Last 7 days":
    since_date = datetime.now() - timedelta(days=7)
elif time_period == "Last 30 days":
    since_date = datetime.now() - timedelta(days=30)
elif time_period == "Last 90 days":
    since_date = datetime.now() - timedelta(days=90)
else:
    since_date = None


@st.cache_data(max_entries=300, show_spinner=False)
def get_test_stats_from_artifact(run_id: int) -> dict[str, Any] | None:
    """Download and parse the test-stats.json from a playwright workflow run."""
    artifacts = fetch_artifacts(run_id)

    stats_artifact = None
    for artifact in artifacts:
        if artifact["name"].startswith("playwright_test_stats"):
            stats_artifact = artifact
            break

    if not stats_artifact:
        return None

    artifact_content = download_artifact(stats_artifact["archive_download_url"])
    if not artifact_content:
        return None

    try:
        with ZipFile(BytesIO(artifact_content)) as zip_file:
            for name in zip_file.namelist():
                if name.endswith(".json"):
                    with zip_file.open(name) as f:
                        return json.load(f)
    except Exception:
        return None
    return None


def extract_summary_record(run: dict[str, Any], stats: dict[str, Any]) -> dict[str, Any]:
    """Build a flat record from a workflow run and its test-stats.json."""
    summary = stats.get("summary", {})
    duration = stats.get("duration", {})
    browser = stats.get("browser_breakdown", {})
    memory = stats.get("memory", {})
    xdist = stats.get("xdist_workers", {})
    aggregate = xdist.get("aggregate", {})

    return {
        "run_id": run["id"],
        "created_at": datetime.strptime(run["created_at"], "%Y-%m-%dT%H:%M:%SZ"),
        "commit_sha": run["head_sha"][:7],
        "commit_url": f"https://github.com/streamlit/streamlit/commit/{run['head_sha']}",
        "run_url": run["html_url"],
        # Summary
        "total_tests": summary.get("total_tests", 0),
        "passed": summary.get("passed", 0),
        "failed": summary.get("failed", 0),
        "skipped": summary.get("skipped", 0),
        "errors": summary.get("errors", 0),
        "tests_with_reruns": summary.get("tests_with_reruns", 0),
        "total_reruns": summary.get("total_reruns", 0),
        # Duration
        "session_duration_s": duration.get("session_duration_seconds", 0),
        "total_test_time_s": duration.get("total_test_time_seconds", 0),
        "mean_duration_s": duration.get("mean_duration_seconds", 0),
        "median_duration_s": duration.get("median_duration_seconds", 0),
        "max_duration_s": duration.get("max_duration_seconds", 0),
        "mean_setup_s": duration.get("mean_setup_duration_seconds", 0),
        "mean_teardown_s": duration.get("mean_teardown_duration_seconds", 0),
        # Browser totals
        "chromium_total": browser.get("chromium", {}).get("total", 0),
        "firefox_total": browser.get("firefox", {}).get("total", 0),
        "webkit_total": browser.get("webkit", {}).get("total", 0),
        "chromium_failed": browser.get("chromium", {}).get("failed", 0),
        "firefox_failed": browser.get("firefox", {}).get("failed", 0),
        "webkit_failed": browser.get("webkit", {}).get("failed", 0),
        # Workers
        "runner_count": get_runner_count(stats),
        "worker_count": xdist.get("worker_count", 0),
        "avg_worker_runtime_s": aggregate.get("avg_runtime_seconds", 0),
        "max_worker_runtime_s": aggregate.get("max_runtime_seconds", 0),
        # Memory
        "total_memory_mb": memory.get("total_rss_mb", 0),
        "workers_memory_mb": memory.get("workers_rss_mb", 0),
    }


# ── Fetch and process data ──────────────────────────────────────────────────

with st.spinner("Fetching data..."):
    workflow_runs = fetch_workflow_runs("playwright.yml", limit=workflow_runs_limit, since=since_date)

    if not workflow_runs:
        st.warning("No workflow runs found for the specified criteria.")
        st.stop()

    records: list[dict[str, Any]] = []
    raw_stats: dict[int, dict[str, Any]] = {}
    progress_bar = st.progress(0)

    for i, run in enumerate(workflow_runs):
        progress_bar.progress(
            (i + 1) / len(workflow_runs),
            text=f"Processing run {i + 1}/{len(workflow_runs)}: {run['head_sha'][:7]}",
        )

        stats = get_test_stats_from_artifact(run["id"])
        if stats:
            records.append(extract_summary_record(run, stats))
            raw_stats[run["id"]] = stats

    progress_bar.empty()

    if not records:
        st.warning("No Playwright test stats artifacts found in the workflow runs.")
        st.stop()

    df = pd.DataFrame(records)
    df = df.sort_values("created_at")
    df["date"] = df["created_at"].dt.strftime("%Y-%m-%d %H:%M")

# ── Top-level metrics ────────────────────────────────────────────────────────

latest = df.iloc[-1]
oldest = df.iloc[0]

tests_delta = int(latest["total_tests"] - oldest["total_tests"])
session_delta = latest["session_duration_s"] - oldest["session_duration_s"]
reruns_latest = int(latest["total_reruns"])

sparkline_data = df.tail(20)

mean_delta = latest["mean_duration_s"] - oldest["mean_duration_s"]
median_delta = latest["median_duration_s"] - oldest["median_duration_s"]
latest_runner_count = int(latest["runner_count"])
comparable_memory = df.loc[df["runner_count"].eq(latest_runner_count), "total_memory_mb"]
memory_delta = comparable_memory.iloc[-1] - comparable_memory.iloc[0]

with st.grid(3):
    st.metric(
        "Total Tests",
        f"{int(latest['total_tests']):,}",
        delta=f"{tests_delta:+,}",
        delta_color="off",
        border=True,
        height="stretch",
        chart_data=sparkline_data["total_tests"],
        chart_type="line",
    )
    st.metric(
        "Longest Pytest Session",
        f"{latest['session_duration_s'] / 60:.1f} min",
        delta=f"{session_delta / 60:+.1f} min",
        delta_color="inverse",
        border=True,
        height="stretch",
        chart_data=sparkline_data["session_duration_s"],
        chart_type="line",
        help="Elapsed time of the longest pytest session in the run.",
    )
    st.metric(
        "Reruns (latest)",
        reruns_latest,
        border=True,
        height="stretch",
        chart_data=sparkline_data["total_reruns"],
        chart_type="line",
    )
    st.metric(
        "Mean Test Duration",
        f"{latest['mean_duration_s']:.2f}s",
        delta=f"{mean_delta:+.2f}s",
        delta_color="inverse",
        border=True,
        height="stretch",
        chart_data=sparkline_data["mean_duration_s"],
        chart_type="line",
    )
    st.metric(
        "Median Test Duration",
        f"{latest['median_duration_s']:.2f}s",
        delta=f"{median_delta:+.2f}s",
        delta_color="inverse",
        border=True,
        height="stretch",
        chart_data=sparkline_data["median_duration_s"],
        chart_type="line",
    )
    st.metric(
        f"Total Memory ({format_runner_count(latest_runner_count)})",
        f"{latest['total_memory_mb'] / 1024:.1f} GiB",
        delta=f"{memory_delta / 1024:+.1f} GiB" if len(comparable_memory) > 1 else None,
        delta_color="inverse",
        border=True,
        height="stretch",
        chart_data=comparable_memory.tail(20),
        chart_type="line",
        help="Total resident memory across all runners. The change uses the oldest run with the same runner count.",
    )

# ── Total tests over time ───────────────────────────────────────────────────

st.subheader("Total Tests Over Time")

fig_tests = ec.cartesian_chart(
    df[["created_at", "total_tests", "date", "commit_sha"]],
    x="created_at",
    y="total_tests",
    x_title="Date",
    y_title="Total Tests",
    series_names={"total_tests": "Total Tests"},
)
fig_tests["tooltip"]["formatter"] = (
    "<b>Date:</b> {@date}<br/><b>Commit:</b> {@commit_sha}<br/><b>Total Tests:</b> {@total_tests}"
)
st.echarts_chart(fig_tests, alt="Total Playwright tests per develop run")

# ── Browser breakdown over time ──────────────────────────────────────────────

st.subheader("Tests by Browser Over Time")

fig_browser = ec.cartesian_chart(
    df[["created_at", "chromium_total", "firefox_total", "webkit_total"]],
    x="created_at",
    y=["chromium_total", "firefox_total", "webkit_total"],
    x_title="Date",
    y_title="Test Count",
    series_names={"chromium_total": "Chromium", "firefox_total": "Firefox", "webkit_total": "WebKit"},
)
st.echarts_chart(fig_browser, alt="Playwright test count per browser over time")

# ── Duration trends ──────────────────────────────────────────────────────────

st.subheader("Duration Trends")

tab_session, tab_test_durations = st.tabs(["Longest Pytest Session", "Test Durations"])

with tab_session:
    df["session_duration_min"] = df["session_duration_s"] / 60
    df_session = df[["created_at", "session_duration_min", "date", "commit_sha"]].assign(
        session_duration_label=df["session_duration_min"].round(1)
    )
    fig_session = ec.cartesian_chart(
        df_session,
        x="created_at",
        y="session_duration_min",
        x_title="Date",
        y_title="Duration (min)",
        series_names={"session_duration_min": "Longest Pytest Session (min)"},
    )
    fig_session["tooltip"]["formatter"] = (
        "<b>Date:</b> {@date}<br/><b>Commit:</b> {@commit_sha}<br/><b>Duration:</b> {@session_duration_label} min"
    )
    st.echarts_chart(fig_session, alt="Longest Playwright pytest session per develop run")

with tab_test_durations:
    fig_durations = ec.cartesian_chart(
        df[["created_at", "mean_duration_s", "median_duration_s", "max_duration_s"]],
        x="created_at",
        y=["mean_duration_s", "median_duration_s", "max_duration_s"],
        x_title="Date",
        y_title="Duration (seconds)",
        value_format="%.2fs",
        series_names={"mean_duration_s": "Mean", "median_duration_s": "Median", "max_duration_s": "Max"},
    )
    st.echarts_chart(fig_durations, alt="Mean, median, and max Playwright test duration over time")

# ── Failures & reruns over time ──────────────────────────────────────────────

st.subheader("Failures & Reruns Over Time")

fig_failures = ec.cartesian_chart(
    df[["created_at", "failed", "errors", "total_reruns"]],
    x="created_at",
    y=["failed", "errors", "total_reruns"],
    x_title="Date",
    y_title="Count",
    series_names={"failed": "Failed", "errors": "Errors", "total_reruns": "Reruns"},
)
fig_failures["yAxis"]["minInterval"] = 1
st.echarts_chart(fig_failures, alt="Failed tests, errors, and reruns per develop run")

# ── Memory usage over time ───────────────────────────────────────────────────

st.subheader("Memory Usage Over Time")

memory_series = {
    f"{label} ({format_runner_count(runner_count)})": df[column].div(1024).where(df["runner_count"].eq(runner_count))
    for runner_count in sorted(df["runner_count"].unique())
    for column, label in (("workers_memory_mb", "Workers"), ("total_memory_mb", "Total"))
}

fig_memory = ec.cartesian_chart(
    df[["created_at"]].assign(**memory_series),
    x="created_at",
    y=list(memory_series),
    x_title="Date",
    y_title="Memory (GiB)",
    value_format="%.2f GiB",
)
st.echarts_chart(fig_memory, alt="Playwright worker and total memory over time by runner count")

# ── Run history table ────────────────────────────────────────────────────────

st.subheader("Run History")

st.caption(":material/keyboard_arrow_down: Select a row to view detailed stats for that run.")

history_df = df.sort_values("created_at", ascending=False).copy()
history_df["session_duration_min"] = history_df["session_duration_s"] / 60


@st.fragment
def render_run_history_section(runs_df: pd.DataFrame) -> None:
    df_selection = st.dataframe(
        runs_df,
        width="stretch",
        column_config={
            "created_at": st.column_config.DatetimeColumn("Date", format="distance"),
            "commit_sha": st.column_config.TextColumn("Commit"),
            "total_tests": st.column_config.NumberColumn("Total Tests"),
            "passed": st.column_config.NumberColumn("Passed"),
            "failed": st.column_config.NumberColumn("Failed"),
            "total_reruns": st.column_config.NumberColumn("Reruns"),
            "session_duration_min": st.column_config.NumberColumn("Longest Pytest Session (min)", format="%.1f"),
            "mean_duration_s": st.column_config.NumberColumn("Mean Duration (s)", format="%.2f"),
            "runner_count": st.column_config.NumberColumn("Runners"),
            "total_memory_mb": st.column_config.NumberColumn("Total Memory (MiB)", format="%.0f"),
            "run_url": st.column_config.LinkColumn("Workflow Run", display_text="View Run"),
            "commit_url": st.column_config.LinkColumn(
                "Commit",
                display_text="https://github.com/streamlit/streamlit/commit/([a-f0-9]{7}).*",
            ),
        },
        hide_index=True,
        column_order=[
            "created_at",
            "total_tests",
            "passed",
            "failed",
            "total_reruns",
            "session_duration_min",
            "mean_duration_s",
            "runner_count",
            "total_memory_mb",
            "commit_url",
            "run_url",
        ],
        on_select="rerun",
        selection_mode="single-row",
        key="run_history_df",
        alt="Historical Playwright E2E workflow runs with test counts, durations, reruns, and memory",
    )

    if df_selection["selection"]["rows"]:
        selected_idx = df_selection["selection"]["rows"][0]
        selected_row = runs_df.iloc[selected_idx]
        selected_run_id = selected_row["run_id"]

        if selected_run_id in raw_stats:
            display_run_details(raw_stats[selected_run_id], selected_row)
        else:
            st.warning("Stats data not available for this run.")
    else:
        st.info("Select a row from the table above to view detailed stats for that run.")


# ── Detail view for a selected run ───────────────────────────────────────────


def display_run_details(stats: dict[str, Any], run_record: pd.Series) -> None:
    """Render detailed stats for a single Playwright run."""
    summary = stats.get("summary", {})
    duration = stats.get("duration", {})
    browser = stats.get("browser_breakdown", {})
    xdist = stats.get("xdist_workers", {})
    memory = stats.get("memory", {})

    st.header(f"Details for commit {run_record['commit_sha']}")

    # ── Summary metrics ──────────────────────────────────────────────────
    with st.grid(4):
        st.metric("Total Tests", f"{summary.get('total_tests', 0):,}", border=True, height="stretch")
        st.metric("Passed", f"{summary.get('passed', 0):,}", border=True, height="stretch")
        st.metric("Failed", summary.get("failed", 0), border=True, height="stretch")
        st.metric("Skipped", summary.get("skipped", 0), border=True, height="stretch")
        st.metric(
            "Longest Pytest Session",
            f"{duration.get('session_duration_seconds', 0) / 60:.1f} min",
            border=True,
            height="stretch",
        )
        st.metric(
            "Total Test Time",
            f"{duration.get('total_test_time_seconds', 0) / 60:.1f} min",
            border=True,
            height="stretch",
        )
        st.metric(
            "Mean Duration",
            f"{duration.get('mean_duration_seconds', 0):.2f}s",
            border=True,
            height="stretch",
        )
        st.metric(
            "Median Duration",
            f"{duration.get('median_duration_seconds', 0):.2f}s",
            border=True,
            height="stretch",
        )

    # ── Browser breakdown ────────────────────────────────────────────────
    st.subheader("Browser Breakdown")

    browser_rows = []
    for name, data in browser.items():
        browser_rows.append(
            {
                "Browser": name.capitalize(),
                "Total": data.get("total", 0),
                "Passed": data.get("passed", 0),
                "Failed": data.get("failed", 0),
                "Skipped": data.get("skipped", 0),
                "Errors": data.get("errors", 0),
            }
        )

    if browser_rows:
        browser_df = pd.DataFrame(browser_rows)

        col1, col2 = st.columns(2)
        with col1:
            fig_pie = ec.pie_chart(
                browser_df,
                names="Browser",
                values="Total",
                title="Test Distribution by Browser",
                donut=False,
                label="{b}\n{d}%",
                colors=[BROWSER_COLORS.get(name, "#8a8a86") for name in browser_df["Browser"]],
            )
            st.echarts_chart(fig_pie, alt="Share of Playwright tests per browser")

        with col2:
            st.dataframe(
                browser_df,
                hide_index=True,
                width="stretch",
                alt="Playwright test counts and failures broken down by browser",
            )

    # ── Slowest tests ────────────────────────────────────────────────────
    slowest_tests = stats.get("slowest_tests", [])
    if slowest_tests:
        st.subheader("Top 10 Slowest Tests")

        slowest_df = pd.DataFrame(slowest_tests)
        slowest_df["total_s"] = (
            slowest_df["duration_seconds"]
            + slowest_df["setup_duration_seconds"]
            + slowest_df["teardown_duration_seconds"]
        )

        phases = ["setup_duration_seconds", "duration_seconds", "teardown_duration_seconds"]
        fig_slow = ec.cartesian_chart(
            slowest_df.sort_values("total_s", ascending=False)[["nodeid", *phases]],
            x="nodeid",
            y=phases,
            kind="bar",
            x_type="category",
            horizontal=True,
            stack=True,
            title="Slowest Tests (setup + test + teardown)",
            y_title="Duration (s)",
            value_format="%.2fs",
            series_names={
                "setup_duration_seconds": "Setup",
                "duration_seconds": "Test",
                "teardown_duration_seconds": "Teardown",
            },
        )
        fig_slow["yAxis"]["axisLabel"] = {"width": 360, "overflow": "truncate"}
        st.echarts_chart(
            fig_slow,
            height=max(400, len(slowest_df) * 40),
            alt="Slowest Playwright tests split into setup, test, and teardown time",
        )

    # ── Slowest modules ──────────────────────────────────────────────────
    test_modules = stats.get("test_modules", [])
    if test_modules:
        st.subheader("Test Modules by Total Duration")

        modules_df = pd.DataFrame(test_modules)
        modules_df = modules_df.sort_values("total_duration_seconds", ascending=False)

        top_n = min(25, len(modules_df))
        top_modules = modules_df.head(top_n)

        modules_chart_df = top_modules[
            ["module", "total_duration_seconds", "test_count", "avg_duration_seconds"]
        ].rename(
            columns={
                "total_duration_seconds": "Total Duration (s)",
                "test_count": "Tests",
                "avg_duration_seconds": "Avg Duration (s)",
            }
        )
        fig_modules = ec.cartesian_chart(
            modules_chart_df.round(2),
            x="module",
            y="Total Duration (s)",
            kind="bar",
            x_type="category",
            horizontal=True,
            title=f"Top {top_n} Modules by Total Duration",
            y_title="Total Duration (s)",
            tooltip_dims=["Tests", "Avg Duration (s)"],
        )
        fig_modules["yAxis"]["axisLabel"] = {"width": 300, "overflow": "truncate"}
        color_by(
            fig_modules,
            dimension="Avg Duration (s)",
            colors=ec.RED_TO_GREEN[::-1],
            title="Avg Duration (s)",
        )
        st.echarts_chart(
            fig_modules,
            height=max(500, top_n * 28),
            alt="Playwright test modules with the longest total duration, colored by average test duration",
        )

        st.caption("Full module list")
        st.dataframe(
            modules_df,
            column_config={
                "module": st.column_config.TextColumn("Module"),
                "total_duration_seconds": st.column_config.NumberColumn("Total Duration (s)", format="%.1f"),
                "test_count": st.column_config.NumberColumn("Tests"),
                "avg_duration_seconds": st.column_config.NumberColumn("Avg Duration (s)", format="%.2f"),
            },
            hide_index=True,
            width="stretch",
            alt="Playwright test modules sorted by total duration",
        )

    # ── xdist worker distribution ────────────────────────────────────────
    per_worker = xdist.get("per_worker", {})
    if per_worker:
        st.subheader("xdist Worker Distribution")

        worker_rows = []
        for worker_name, worker_data in sorted(per_worker.items()):
            worker_rows.append(
                {
                    "Worker": worker_name,
                    "Tests": worker_data.get("test_count", 0),
                    "Runtime (s)": worker_data.get("total_runtime_seconds", 0),
                    "Avg Duration (s)": worker_data.get("avg_test_duration_seconds", 0),
                    "Memory (MB)": worker_data.get("memory_mb", 0),
                }
            )

        worker_df = pd.DataFrame(worker_rows)

        col1, col2 = st.columns(2)
        with col1:
            fig_worker_tests = ec.cartesian_chart(
                worker_df[["Worker", "Tests", "Runtime (s)"]].round(1),
                x="Worker",
                y="Tests",
                kind="bar",
                x_type="category",
                title="Tests per Worker",
                y_title="Tests",
                tooltip_dims=["Runtime (s)"],
            )
            color_by(fig_worker_tests, dimension="Runtime (s)", colors=ec.BLUES, title="Runtime (s)")
            st.echarts_chart(fig_worker_tests, height=400, alt="Tests per xdist worker, colored by worker runtime")

        with col2:
            fig_worker_mem = ec.cartesian_chart(
                worker_df[["Worker", "Memory (MB)"]],
                x="Worker",
                y="Memory (MB)",
                kind="bar",
                x_type="category",
                title="Memory per Worker",
                y_title="Memory (MB)",
                value_format="%.0f MB",
            )
            color_by(fig_worker_mem, dimension="Memory (MB)", colors=REDS)
            st.echarts_chart(fig_worker_mem, height=400, alt="Memory usage per xdist worker")

        aggregate = xdist.get("aggregate", {})
        if aggregate:
            col1, col2, col3, col4 = st.columns(4)
            col1.metric(
                "Avg Tests/Worker",
                f"{aggregate.get('avg_tests_per_worker', 0):.0f}",
                border=True,
            )
            col2.metric(
                "Avg Runtime/Worker",
                f"{aggregate.get('avg_runtime_seconds', 0) / 60:.1f} min",
                border=True,
            )
            col3.metric(
                "Max Runtime (Worker)",
                f"{aggregate.get('max_runtime_seconds', 0) / 60:.1f} min",
                border=True,
            )
            col4.metric(
                "Avg Memory/Worker",
                f"{aggregate.get('avg_memory_mb', 0):.0f} MB",
                border=True,
            )

    # ── Rerun details ────────────────────────────────────────────────────
    rerun_details = stats.get("rerun_details", [])
    if rerun_details:
        st.subheader("Rerun Details")
        rerun_df = pd.DataFrame(rerun_details)
        st.dataframe(
            rerun_df,
            column_config={
                "nodeid": st.column_config.TextColumn("Test"),
                "final_outcome": st.column_config.TextColumn("Final Outcome"),
                "rerun_count": st.column_config.NumberColumn("Rerun Count"),
                "browser": st.column_config.TextColumn("Browser"),
            },
            hide_index=True,
            width="stretch",
            alt="Playwright tests that required reruns during this workflow run",
        )

    # ── Environment info ─────────────────────────────────────────────────
    env = stats.get("environment", {})
    if env:
        st.subheader("Environment")
        env_cols = st.columns(4)
        env_cols[0].metric("Python Version", env.get("python_version", "N/A").split(" ")[0], border=True)
        env_cols[1].metric("Platform", env.get("platform", "N/A"), border=True)
        env_cols[2].metric("Pytest Version", env.get("pytest_version", "N/A"), border=True)
        env_cols[3].metric(
            f"Total Memory ({format_runner_count(get_runner_count(stats))})",
            f"{memory.get('total_rss_mb', 0) / 1024:.1f} GiB",
            border=True,
        )


render_run_history_section(history_df)
