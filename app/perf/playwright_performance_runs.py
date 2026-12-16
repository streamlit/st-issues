from __future__ import annotations

import concurrent.futures
import copy
import operator
from typing import Any

import pandas as pd
import streamlit as st

from app.perf import (
    playwright_interpreting_results,
    playwright_metrics_explorer,
    playwright_writing_a_test,
)
from app.perf.utils.artifacts import get_artifact_results
from app.perf.utils.charting import run_distribution_chart
from app.perf.utils.commit_details import (
    DEFAULT_COMMIT_URL_PREFIX,
    DEFAULT_COMPARE_URL_PREFIX,
    render_selected_commit_sidebar,
    reset_selection_on_page_change,
    update_selected_commit,
)
from app.perf.utils.help_text import get_help_text
from app.perf.utils.perf_analysis import (
    STATUS_COLORS,
    STATUS_OPTIONS,
    compute_playwright_commit_comparison,
    compute_playwright_summary,
    format_delta_badge,
    format_playwright_metric_name,
    format_playwright_metric_value,
    format_timestamp_short,
)
from app.perf.utils.perf_github_artifacts import get_commit_hashes_for_branch_name
from app.perf.utils.tab_nav import segmented_tabs
from app.perf.utils.test_diff_analyzer import find_and_remove_outliers
from app.utils import echarts as ec

TITLE = "Playwright performance"

st.set_page_config(page_title=TITLE, page_icon=":material/theater_comedy:", layout="wide")


@st.cache_data(ttl=60 * 60 * 12, max_entries=16, show_spinner="Fetching recent commits...", refresh_mode="background")
def get_commits(branch_name: str, until_date: str | None = None, limit: int = 50) -> list[str]:
    return get_commit_hashes_for_branch_name(branch_name, limit=limit, until_date=until_date)


@st.cache_data(
    ttl=60 * 60 * 12,
    max_entries=200,
    show_spinner=False,
    refresh_mode="background",
)
def get_everything_by_hash(commit_hash: str, load_all_metrics: bool) -> tuple[Any, str | None]:
    return get_artifact_results(commit_hash, "playwright", load_all_metrics=load_all_metrics)


title_row = st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center")
with title_row:
    st.title(TITLE, icon=":material/theater_comedy:")
    action = st.menu_button(
        ":material/more_vert:",
        options=[
            ":material/refresh: Refresh commit list",
            ":material/delete_sweep: Clear cached artifacts",
        ],
        type="tertiary",
        help="Data refresh actions",
        key="playwright_actions_menu",
    )
    if action == ":material/refresh: Refresh commit list":
        get_commits.clear()
        st.rerun()
    elif action == ":material/delete_sweep: Clear cached artifacts":
        get_commits.clear()
        get_everything_by_hash.clear()
        st.rerun()

st.caption(
    "Frontend Playwright runtime and React Profiler metrics across recent `develop` commits. "
    "Outliers (|z| > 3) are filtered per run; click any datapoint to inspect its commit."
)

tab = segmented_tabs(
    options=["Runs", "Interpret metrics", "Write a test", "Explorer"],
    key="playwright_tab",
    query_param="tab",
    default="Runs",
)

if tab != "Runs":
    if tab == "Interpret metrics":
        playwright_interpreting_results.render_interpreting_results()
    elif tab == "Write a test":
        playwright_writing_a_test.render_writing_a_test()
    elif tab == "Explorer":
        playwright_metrics_explorer.render_metrics_explorer()
    st.stop()

try:
    token = st.secrets["github"]["token"]
except Exception:
    token = None

if not token:
    st.error("No GitHub token provided in `st.secrets['github']['token']`.")
    st.stop()

reset_selection_on_page_change("perf_playwright_runs")

load_all_metrics_default = st.query_params.get("load_all_metrics", "False").lower() == "true"


def on_load_all_metrics_change() -> None:
    if "load_all_metrics" in st.session_state:
        st.query_params["load_all_metrics"] = str(st.session_state.load_all_metrics).lower()


# ── Top data-scope toolbar ──────────────────────────────────────────────────

toolbar = st.container(horizontal=True, vertical_alignment="bottom")
test_selector_slot = toolbar.empty()
with toolbar:
    commit_limit = st.selectbox(
        "Commits",
        options=[20, 50, 100],
        index=1,
        key="playwright_commit_limit",
        bind="query-params",
        width=130,
        help="Number of recent develop commits to check for Playwright performance artifacts.",
    )
    selected_date = st.date_input(
        "Until date",
        value=None,
        key="playwright_until_date",
        width=180,
        help="Select a date to show commits up until (leave empty for latest commits).",
    )
    with st.popover("Options", icon=":material/tune:"):
        show_mean_line = st.toggle(
            "Show mean line",
            key="show_mean_line",
            value=True,
            bind="query-params",
        )
        show_boxplot = st.toggle(
            "Show boxplot",
            key="show_boxplot",
            value=True,
            bind="query-params",
        )
        y_domain_includes_zero = st.toggle(
            "Y-axis includes zero",
            key="y_domain_includes_zero",
            value=True,
            help="Force the Y-axis to include zero.",
            bind="query-params",
        )
        show_baseline_line = st.toggle(
            "Show baseline line",
            value=True,
            key="playwright_show_baseline",
            help="Draws a dashed reference line at the baseline mean of earlier runs.",
        )
        load_all_metrics = st.toggle(
            "Show all metrics",
            key="load_all_metrics",
            value=load_all_metrics_default,
            help="Shows all available tracked metrics. Many of these metrics may be noisy.",
            on_change=on_load_all_metrics_change,
        )
        chart_columns = st.segmented_control(
            "Charts per row",
            options=[1, 2],
            default=2,
            key="playwright_chart_cols",
        )
        regression_threshold = st.slider(
            "Regression threshold (%)",
            min_value=5,
            max_value=50,
            value=10,
            step=5,
            key="playwright_regression_threshold",
            help="Minimum percentage change from baseline to flag as a regression or improvement.",
        )

chart_col_count = int(chart_columns) if chart_columns in {1, 2} else 2

# ── Fetch and parse artifacts ───────────────────────────────────────────────

initial_commit_hashes = get_commits(
    "develop",
    until_date=selected_date.isoformat() if selected_date else None,
    limit=int(commit_limit),
)

ordered_artifacts: list[tuple[int, dict[str, dict[str, list[float]]], str, str]] = []
with st.spinner("Loading Playwright performance artifacts..."), concurrent.futures.ThreadPoolExecutor() as executor:
    future_mapping = {
        executor.submit(get_everything_by_hash, commit_hash, load_all_metrics): (idx, commit_hash)
        for idx, commit_hash in enumerate(initial_commit_hashes)
    }
    for future in concurrent.futures.as_completed(future_mapping):
        idx, commit_hash = future_mapping[future]
        results, timestamp = future.result()
        if not results or not timestamp:
            continue
        ordered_artifacts.append((idx, results, timestamp, commit_hash))

if not ordered_artifacts:
    st.info("No Playwright performance artifacts found for the selected commits.")
    st.stop()

ordered_artifacts.sort(key=operator.itemgetter(2, 0))
_, run_results_tuple, timestamps_tuple, commit_hashes_tuple = zip(*ordered_artifacts, strict=False)
timestamps_by_sha = {
    sha: format_timestamp_short(ts) for ts, sha in zip(timestamps_tuple, commit_hashes_tuple, strict=True)
}

render_selected_commit_sidebar(
    ordered_commits=commit_hashes_tuple,
    timestamps_by_sha=timestamps_by_sha,
)

all_tests: set[str] = set()
processed_results: dict[str, dict[str, dict[str, list[float]]]] = {}

for commit_hash, run_res in zip(commit_hashes_tuple, run_results_tuple, strict=False):
    processed_run = find_and_remove_outliers(copy.deepcopy(run_res))
    processed_results[commit_hash] = processed_run
    all_tests.update(processed_run.keys())

sorted_all_tests = sorted(all_tests)
if not sorted_all_tests:
    st.info("No test metrics found in the downloaded Playwright artifacts.")
    st.stop()

# Populate the primary test selector into the top toolbar now that options are known.
selected_test = (
    test_selector_slot.selectbox(
        "Test",
        options=sorted_all_tests,
        key="test",
        bind="query-params",
        width=320,
    )
    or sorted_all_tests[0]
)

suite_summary_df = compute_playwright_summary(
    processed_results,
    commit_hashes_tuple,
    regression_threshold_pct=float(regression_threshold),
)
test_summary_df = suite_summary_df[suite_summary_df["test_name"] == selected_test].reset_index(drop=True)

# ── KPI summary row ─────────────────────────────────────────────────────────

num_runs = len(commit_hashes_tuple)
num_tests = len(sorted_all_tests)
suite_regressions = int((suite_summary_df["status_label"] == "Regression").sum())
suite_improvements = int((suite_summary_df["status_label"] == "Improved").sum())
test_regressions = int((test_summary_df["status_label"] == "Regression").sum())
date_span = f"{timestamps_tuple[0][:10]} → {timestamps_tuple[-1][:10]}"

with st.grid(4, gap="small"):
    st.metric(
        "Runs analyzed",
        num_runs,
        delta=date_span,
        delta_color="off",
        delta_arrow="off",
        icon=":material/history:",
        border=True,
        height="stretch",
    )
    st.metric(
        "Tests tracked",
        num_tests,
        delta=f"{len(test_summary_df)} metrics in selected test",
        delta_color="off",
        delta_arrow="off",
        icon=":material/theater_comedy:",
        border=True,
        height="stretch",
    )
    st.metric(
        "Suite regressions",
        suite_regressions,
        delta=f"{test_regressions} in selected test" if suite_regressions else "None above threshold",
        delta_color="red" if suite_regressions else "off",
        delta_arrow="off",
        icon=":material/trending_up:",
        border=True,
        height="stretch",
        help=f"Metrics across all tests whose latest mean is ≥ +{regression_threshold}% slower than baseline.",
    )
    st.metric(
        "Suite improvements",
        suite_improvements,
        delta=f"≤ -{regression_threshold}% vs baseline" if suite_improvements else "None above threshold",
        delta_color="green" if suite_improvements else "off",
        delta_arrow="off",
        icon=":material/trending_down:",
        border=True,
        height="stretch",
        help=f"Metrics across all tests whose latest mean is ≥ {regression_threshold}% faster than baseline.",
    )

# ── Main content tabs ───────────────────────────────────────────────────────

tab_test, tab_overview, tab_compare, tab_history = st.tabs(
    [
        ":material/show_chart: Test metrics",
        ":material/dashboard: All tests overview",
        ":material/compare_arrows: Compare commits",
        ":material/list_alt: Run history",
    ]
)

with tab_test:
    if test_summary_df.empty:
        st.info(f"No metrics available for `{selected_test}`.")
    else:
        test_table_display = pd.DataFrame(
            {
                "Metric": test_summary_df["metric_label"],
                "Category": test_summary_df["category"],
                "Status": test_summary_df["status"],
                "Latest mean": [
                    format_playwright_metric_value(float(val), str(key))
                    for val, key in zip(test_summary_df["latest_mean"], test_summary_df["metric_key"], strict=True)
                ],
                "Baseline mean": [
                    format_playwright_metric_value(float(val), str(key))
                    for val, key in zip(test_summary_df["baseline_mean"], test_summary_df["metric_key"], strict=True)
                ],
                "Change (%)": test_summary_df["delta_pct"],
                "Trend": test_summary_df["trend"],
                "Samples": test_summary_df["latest_samples"],
            }
        )

        st.subheader(f"Metrics for `{selected_test}`", icon=":material/analytics:")
        st.caption(
            "Latest commit mean compared against the median of up to 5 preceding runs. "
            "Select rows to focus the distribution charts below."
        )

        metric_table_selection = st.dataframe(
            test_table_display,
            column_config={
                "Metric": st.column_config.TextColumn(pinned=True, width="large"),
                "Status": st.column_config.MultiselectColumn(
                    options=list(STATUS_OPTIONS),
                    color=list(STATUS_COLORS),
                    width="small",
                ),
                "Change (%)": st.column_config.NumberColumn(format="%+.1f%%"),
                "Trend": st.column_config.LineChartColumn(
                    "Trend",
                    color="auto-inverse",
                    width="medium",
                    help="Per-commit mean across loaded runs (oldest to newest).",
                ),
                "Samples": st.column_config.NumberColumn(width="small"),
            },
            hide_index=True,
            on_select="rerun",
            selection_mode="multi-row",
            key="playwright_test_metrics_table",
            alt=f"Summary of Playwright performance metrics for {selected_test}",
        )

        selected_metric_rows = metric_table_selection["selection"]["rows"]
        selected_metric_keys = {str(test_summary_df.iloc[idx]["metric_key"]) for idx in selected_metric_rows}

        st.subheader("Distributions over time", icon=":material/bar_chart:")

        available_categories = sorted(test_summary_df["category"].unique().tolist())
        with st.container(horizontal=True, vertical_alignment="center"):
            metric_search = st.text_input(
                "Filter metrics",
                placeholder="Filter metrics by name...",
                label_visibility="collapsed",
                key="playwright_metric_search",
                width=260,
            )
            category_filter = st.pills(
                "Category filter",
                options=["All", *available_categories, "Regressions only"],
                default="All",
                label_visibility="collapsed",
                key="playwright_category_filter",
            )
            metric_sort = st.selectbox(
                "Sort metrics",
                options=["Biggest regression", "Alphabetical"],
                index=0,
                label_visibility="collapsed",
                key="playwright_metric_sort",
                width=190,
            )

        filtered_metrics = test_summary_df.copy()
        if selected_metric_keys:
            filtered_metrics = filtered_metrics[filtered_metrics["metric_key"].isin(selected_metric_keys)]
        if metric_search:
            filtered_metrics = filtered_metrics[
                filtered_metrics["metric_label"].str.contains(metric_search, case=False, regex=False)
                | filtered_metrics["metric_key"].str.contains(metric_search, case=False, regex=False)
            ]
        if category_filter == "Regressions only":
            filtered_metrics = filtered_metrics[filtered_metrics["status_label"] == "Regression"]
        elif category_filter and category_filter != "All":
            filtered_metrics = filtered_metrics[filtered_metrics["category"] == category_filter]

        if metric_sort == "Biggest regression":
            filtered_metrics = filtered_metrics.sort_values(by="delta_pct", ascending=False, na_position="last")
        else:
            filtered_metrics = filtered_metrics.sort_values(
                by="metric_label", ascending=True, key=lambda s: s.str.lower()
            )

        if filtered_metrics.empty:
            st.info("No metrics match the current filter.")
        else:
            if selected_metric_keys:
                st.caption(
                    f"Showing {len(filtered_metrics)} metric(s) selected from the table above. "
                    "Clear table selection to view all."
                )
            else:
                st.caption(f"Showing {len(filtered_metrics)} of {len(test_summary_df)} metrics for `{selected_test}`.")

            ordered_short_runs = [commit_hash[:7] for commit_hash in commit_hashes_tuple]
            chart_grid = st.grid(chart_col_count, min_column_width=460, gap="small")

            for record in filtered_metrics.to_dict(orient="records"):
                metric_key = str(record["metric_key"])
                display_metric_name = str(record["metric_label"])
                metric_help_text = get_help_text(metric_key)

                data: list[dict[str, Any]] = []
                for directory_idx, commit_sha in enumerate(commit_hashes_tuple):
                    test_metrics = processed_results.get(commit_sha, {}).get(selected_test, {})
                    points = test_metrics.get(metric_key)
                    if not points:
                        continue
                    short_sha = commit_sha[:7]
                    short_ts = timestamps_by_sha[commit_sha]
                    data.extend(
                        {
                            "value": round(float(point), 2),
                            "index": directory_idx,
                            "timestamp": short_ts,
                            "commit_hash": short_sha,
                            "commit_sha_full": commit_sha,
                            "run": short_sha,
                        }
                        for point in points
                    )

                if not data:
                    continue

                df = pd.DataFrame(data)
                mean_df = df.groupby("run", sort=False).agg(mean=("value", "mean")).reset_index()
                mean_df["mean"] = mean_df["mean"].round(2)

                if y_domain_includes_zero:
                    data_min = min(float(df["value"].min()), 0.0)
                    data_max = float(df["value"].max()) * 1.1
                else:
                    data_min = float(df["value"].min())
                    data_max = float(df["value"].max())

                range_padding = (data_max - data_min) * 0.1 if data_max > data_min else max(abs(data_max) * 0.1, 1.0)
                y_min = data_min - range_padding
                y_max = data_max + range_padding

                y_unit = "ms" if metric_key.endswith("_ms") or "duration" in metric_key else None
                baseline_val = round(float(record["baseline_mean"]), 2) if show_baseline_line else None

                option = run_distribution_chart(
                    df,
                    runs=ordered_short_runs,
                    value="value",
                    value_label=display_metric_name,
                    stats=ec.boxplot_stats(df, group="run", value="value")[0] if show_boxplot else None,
                    mean=mean_df if show_mean_line else None,
                    trend_name="Mean",
                    baseline=baseline_val,
                    y_title=y_unit,
                    y_min=float(y_min),
                    y_max=float(y_max),
                    tooltip_dims=["timestamp", "commit_hash"],
                )

                delta_pct_val = record["delta_pct"]
                badge = format_delta_badge(
                    None if pd.isna(delta_pct_val) else float(delta_pct_val),
                    threshold_pct=float(regression_threshold),
                )
                latest_label = format_playwright_metric_value(float(record["latest_mean"]), metric_key)

                with chart_grid.cell():
                    with st.container(border=True, height="stretch"):
                        with st.container(
                            horizontal=True,
                            horizontal_alignment="distribute",
                            vertical_alignment="center",
                        ):
                            st.markdown(f"**{display_metric_name}**", help=metric_help_text)
                            st.markdown(f"{latest_label} {badge}", width="content")

                        selection = st.echarts_chart(
                            option,
                            key=f"playwright-{selected_test}.{metric_key}",
                            on_select="rerun",
                            height=300,
                            alt=f"{display_metric_name} for {selected_test} across recent commits",
                        )
                        update_selected_commit(
                            [df["commit_sha_full"].iloc[r] for r in ec.selected_rows(selection)],
                            selection_key=f"playwright-{selected_test}.{metric_key}",
                        )

with tab_overview:
    st.subheader("Cross-test regression leaderboard", icon=":material/leaderboard:")
    st.caption(
        "Scan every Playwright performance test at once. Click **Inspect** on any row to switch "
        "the Test selector to that test."
    )

    with st.container(horizontal=True, vertical_alignment="center"):
        overview_search = st.text_input(
            "Search all tests and metrics",
            placeholder="Search test or metric...",
            label_visibility="collapsed",
            key="playwright_overview_search",
            width=280,
        )
        overview_status = st.pills(
            "Overview status filter",
            options=["All", *STATUS_OPTIONS],
            default="Regression" if suite_regressions > 0 else "All",
            label_visibility="collapsed",
            key="playwright_overview_status",
        )

    overview_df = suite_summary_df.copy()
    if overview_search:
        overview_df = overview_df[
            overview_df["test_name"].str.contains(overview_search, case=False, regex=False)
            | overview_df["metric_label"].str.contains(overview_search, case=False, regex=False)
        ]
    if overview_status and overview_status != "All":
        overview_df = overview_df[overview_df["status_label"] == overview_status]
    overview_df = overview_df.reset_index(drop=True)

    if overview_df.empty:
        st.info("No test metrics match the current overview filter.")
    else:
        overview_test_names = overview_df["test_name"].tolist()

        def _inspect_test(test_names: list[str]) -> None:
            click = st.session_state.get("playwright_overview_inspect")
            if click is not None:
                row_idx = int(click["row"])
                if 0 <= row_idx < len(test_names):
                    st.session_state["test"] = test_names[row_idx]

        overview_display = pd.DataFrame(
            {
                "Test": overview_df["test_name"],
                "Metric": overview_df["metric_label"],
                "Status": overview_df["status"],
                "Latest mean": [
                    format_playwright_metric_value(float(val), str(key))
                    for val, key in zip(overview_df["latest_mean"], overview_df["metric_key"], strict=True)
                ],
                "Baseline mean": [
                    format_playwright_metric_value(float(val), str(key))
                    for val, key in zip(overview_df["baseline_mean"], overview_df["metric_key"], strict=True)
                ],
                "Change (%)": overview_df["delta_pct"],
                "Trend": overview_df["trend"],
                "Action": [":material/visibility: Inspect"] * len(overview_df),
            }
        )

        st.dataframe(
            overview_display,
            column_config={
                "Test": st.column_config.TextColumn(pinned=True),
                "Metric": st.column_config.TextColumn(width="large"),
                "Status": st.column_config.MultiselectColumn(
                    options=list(STATUS_OPTIONS),
                    color=list(STATUS_COLORS),
                    width="small",
                ),
                "Change (%)": st.column_config.NumberColumn(format="%+.1f%%"),
                "Trend": st.column_config.LineChartColumn(
                    "Trend",
                    color="auto-inverse",
                    width="medium",
                ),
                "Action": st.column_config.ButtonColumn(
                    "Inspect",
                    type="tertiary",
                    on_click=_inspect_test,
                    args=(overview_test_names,),
                    key="playwright_overview_inspect",
                ),
            },
            hide_index=True,
            alt="Cross-test leaderboard of Playwright performance metrics sorted by regression size",
        )

with tab_compare:
    if len(commit_hashes_tuple) < 2:
        st.info("At least two Playwright performance runs are required to compare commits.")
    else:
        ordered_newest_first = list(reversed(commit_hashes_tuple))
        commit_labels = {sha: f"{sha[:7]} · {timestamps_by_sha[sha]}" for sha in ordered_newest_first}

        with st.container(horizontal=True, vertical_alignment="bottom"):
            baseline_sha = st.selectbox(
                "Baseline commit",
                options=ordered_newest_first,
                index=min(1, len(ordered_newest_first) - 1),
                format_func=lambda sha: commit_labels[sha],
                key="playwright_compare_baseline",
                width=270,
            )
            target_sha = st.selectbox(
                "Target commit",
                options=ordered_newest_first,
                index=0,
                format_func=lambda sha: commit_labels[sha],
                key="playwright_compare_target",
                width=270,
            )
            compare_scope = st.segmented_control(
                "Scope",
                options=["Selected test", "All tests"],
                default="Selected test",
                key="playwright_compare_scope",
            )
            st.link_button(
                "View GitHub diff",
                f"{DEFAULT_COMPARE_URL_PREFIX}{baseline_sha}...{target_sha}",
                icon=":material/open_in_new:",
            )

        if baseline_sha == target_sha:
            st.info("Select two different commits to compare.")
        else:
            compare_df = compute_playwright_commit_comparison(
                processed_results[baseline_sha],
                processed_results[target_sha],
                test_filter=selected_test if compare_scope == "Selected test" else None,
                threshold_pct=float(regression_threshold),
            )
            if compare_df.empty:
                st.info("No overlapping metrics found between the selected commits.")
            else:
                sig_reg = int(((compare_df["status_label"] == "Regression") & compare_df["significant"]).sum())
                sig_imp = int(((compare_df["status_label"] == "Improved") & compare_df["significant"]).sum())
                total_sig = int(compare_df["significant"].sum())

                with st.grid(4, gap="small"):
                    st.metric("Metrics compared", len(compare_df), border=True, height="stretch")
                    st.metric(
                        "Significant changes (p < 0.05)",
                        total_sig,
                        delta="Welch's t-test",
                        delta_color="off",
                        delta_arrow="off",
                        border=True,
                        height="stretch",
                    )
                    st.metric(
                        "Significant regressions",
                        sig_reg,
                        delta=f"≥ +{regression_threshold}%" if sig_reg else "None",
                        delta_color="red" if sig_reg else "off",
                        delta_arrow="off",
                        border=True,
                        height="stretch",
                    )
                    st.metric(
                        "Significant improvements",
                        sig_imp,
                        delta=f"≤ -{regression_threshold}%" if sig_imp else "None",
                        delta_color="green" if sig_imp else "off",
                        delta_arrow="off",
                        border=True,
                        height="stretch",
                    )

                movers = compare_df.dropna(subset=["delta_pct"]).copy()
                movers["label"] = (
                    movers["metric_label"]
                    if compare_scope == "Selected test"
                    else movers["test_name"] + " · " + movers["metric_label"]
                )
                movers["abs_pct"] = movers["delta_pct"].abs()
                top_movers = movers.sort_values("abs_pct", ascending=False).head(15).sort_values("delta_pct")
                if not top_movers.empty:
                    top_movers["delta_pct_rounded"] = top_movers["delta_pct"].round(1)
                    movers_option = ec.cartesian_chart(
                        top_movers[["label", "delta_pct_rounded"]],
                        x="label",
                        y="delta_pct_rounded",
                        kind="bar",
                        x_type="category",
                        horizontal=True,
                        title=f"Largest percentage shifts ({baseline_sha[:7]} → {target_sha[:7]})",
                        y_title="Change (%)",
                        value_format="%+.1f%%",
                        axis_label_format="{value}%",
                    )
                    movers_option["yAxis"]["axisLabel"] = {"width": 300, "overflow": "truncate"}
                    st.echarts_chart(
                        movers_option,
                        height=max(260, 60 + 26 * len(top_movers)),
                        alt="Largest percentage Playwright metric changes between baseline and target commits",
                    )

                compare_display = pd.DataFrame(
                    {
                        "Test": compare_df["test_name"],
                        "Metric": compare_df["metric_label"],
                        "Status": compare_df["status"],
                        f"Baseline ({baseline_sha[:7]})": [
                            format_playwright_metric_value(float(val), str(key))
                            for val, key in zip(compare_df["baseline_mean"], compare_df["metric_key"], strict=True)
                        ],
                        f"Target ({target_sha[:7]})": [
                            format_playwright_metric_value(float(val), str(key))
                            for val, key in zip(compare_df["target_mean"], compare_df["metric_key"], strict=True)
                        ],
                        "Change (%)": compare_df["delta_pct"],
                        "p-value": compare_df["p_value"],
                        "Significant": compare_df["significant"],
                    }
                )
                column_order = [
                    *([] if compare_scope == "Selected test" else ["Test"]),
                    "Metric",
                    "Status",
                    f"Baseline ({baseline_sha[:7]})",
                    f"Target ({target_sha[:7]})",
                    "Change (%)",
                    "p-value",
                    "Significant",
                ]
                st.dataframe(
                    compare_display,
                    column_order=column_order,
                    column_config={
                        "Metric": st.column_config.TextColumn(width="large"),
                        "Status": st.column_config.MultiselectColumn(
                            options=list(STATUS_OPTIONS),
                            color=list(STATUS_COLORS),
                            width="small",
                        ),
                        "Change (%)": st.column_config.NumberColumn(format="%+.1f%%"),
                        "p-value": st.column_config.NumberColumn(format="%.4f"),
                        "Significant": st.column_config.CheckboxColumn(
                            help="Statistically significant at p < 0.05 (Welch's t-test)."
                        ),
                    },
                    hide_index=True,
                    alt="Statistical comparison of Playwright performance metrics between two commits",
                )

with tab_history:
    st.caption(
        f"Loaded {num_runs} runs with Playwright performance artifacts out of {len(initial_commit_hashes)} recent `develop` commits."
    )
    history_rows: list[dict[str, Any]] = []
    for idx in range(len(commit_hashes_tuple) - 1, -1, -1):
        sha = commit_hashes_tuple[idx]
        prev_sha = commit_hashes_tuple[idx - 1] if idx > 0 else None
        run_tests = processed_results.get(sha, {})
        history_rows.append(
            {
                "Timestamp": timestamps_by_sha[sha],
                "Commit": f"{DEFAULT_COMMIT_URL_PREFIX}{sha}",
                "Diff vs previous": f"{DEFAULT_COMPARE_URL_PREFIX}{prev_sha}...{sha}" if prev_sha else None,
                "Tests": len(run_tests),
                "Metrics": sum(len(m) for m in run_tests.values()),
            }
        )

    st.dataframe(
        pd.DataFrame(history_rows),
        column_config={
            "Commit": st.column_config.LinkColumn(
                display_text=r"https://github\.com/streamlit/streamlit/commit/([a-f0-9]{7}).*",
            ),
            "Diff vs previous": st.column_config.LinkColumn(
                display_text=":material/compare_arrows:",
            ),
            "Tests": st.column_config.NumberColumn(),
            "Metrics": st.column_config.NumberColumn(),
        },
        hide_index=True,
        alt="Recent develop commits with Playwright performance artifacts and GitHub links",
    )

    if selected_test:
        st.caption(
            f"Note: {format_playwright_metric_name('long_animation_frames_duration_ms')} and React Profiler metrics "
            "can be explored in detail in the **Explorer** tab."
        )
