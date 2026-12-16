from __future__ import annotations

import concurrent.futures
import operator
from typing import TYPE_CHECKING, Any

import pandas as pd
import streamlit as st

from app.perf import (
    pytest_interpreting_results,
    pytest_writing_a_test,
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
from app.perf.utils.perf_analysis import (
    STATUS_COLORS,
    STATUS_OPTIONS,
    compute_pytest_commit_comparison,
    compute_pytest_summary,
    duration_unit_scale,
    format_delta_badge,
    format_duration_seconds,
    format_timestamp_short,
)
from app.perf.utils.perf_github_artifacts import get_commit_hashes_for_branch_name
from app.perf.utils.tab_nav import segmented_tabs
from app.utils import echarts as ec

if TYPE_CHECKING:
    from app.perf.utils.pytest_types import OutputJson

TITLE = "Pytest performance"

st.set_page_config(page_title=TITLE, page_icon=":material/science:", layout="wide")


@st.cache_data(ttl=60 * 60 * 12, max_entries=16, show_spinner="Fetching recent commits...", refresh_mode="background")
def get_commits(branch_name: str, until_date: str | None = None, limit: int = 50) -> list[str]:
    return get_commit_hashes_for_branch_name(branch_name, limit=limit, until_date=until_date)


@st.cache_data(
    ttl=60 * 60 * 12,
    max_entries=200,
    show_spinner=False,
    refresh_mode="background",
)
def get_pytest_results(commit_hash: str) -> tuple[Any, str | None]:
    return get_artifact_results(commit_hash, "pytest")


title_row = st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center")
with title_row:
    st.title(TITLE, icon=":material/science:")
    action = st.menu_button(
        ":material/more_vert:",
        options=[
            ":material/refresh: Refresh commit list",
            ":material/delete_sweep: Clear cached artifacts",
        ],
        type="tertiary",
        help="Data refresh actions",
        key="pytest_actions_menu",
    )
    if action == ":material/refresh: Refresh commit list":
        get_commits.clear()
        st.rerun()
    elif action == ":material/delete_sweep: Clear cached artifacts":
        get_commits.clear()
        get_pytest_results.clear()
        st.rerun()

st.caption(
    "Python micro-benchmark distributions from `pytest-benchmark` runs on `develop`. "
    "Compare commits, spot regressions, and click any datapoint to inspect its commit."
)

tab = segmented_tabs(
    options=["Runs", "Interpret metrics", "Write a test"],
    key="pytest_tab",
    query_param="tab",
    default="Runs",
)

if tab != "Runs":
    if tab == "Interpret metrics":
        pytest_interpreting_results.render_interpreting_results()
    elif tab == "Write a test":
        pytest_writing_a_test.render_writing_a_test()
    st.stop()

try:
    token = st.secrets["github"]["token"]
except Exception:
    token = None

if not token:
    st.error("No GitHub token provided in `st.secrets['github']['token']`.")
    st.stop()

reset_selection_on_page_change("perf_pytest_runs")

# ── Top filter toolbar ──────────────────────────────────────────────────────

with st.container(horizontal=True, vertical_alignment="bottom"):
    commit_limit = st.selectbox(
        "Commits",
        options=[20, 50, 100],
        index=1,
        key="pytest_commit_limit",
        bind="query-params",
        width=130,
        help="Number of recent develop commits to check for benchmark artifacts.",
    )
    selected_date = st.date_input(
        "Until date",
        value=None,
        key="pytest_until_date",
        width=180,
        help="Show commits up to this date (leave empty for latest commits).",
    )
    with st.popover("Options", icon=":material/tune:"):
        show_boxplot = st.toggle("Show boxplots", value=True, key="pytest_show_boxplot")
        show_median_line = st.toggle("Show median trend", value=True, key="pytest_show_median_line")
        show_baseline_line = st.toggle(
            "Show baseline line",
            value=True,
            key="pytest_show_baseline",
            help="Draws a dashed reference line at the baseline median of earlier runs.",
        )
        y_includes_zero = st.toggle("Y-axis includes zero", value=False, key="pytest_y_zero")
        chart_columns = st.segmented_control(
            "Charts per row",
            options=[1, 2],
            default=2,
            key="pytest_chart_cols",
        )
        regression_threshold = st.slider(
            "Regression threshold (%)",
            min_value=5,
            max_value=50,
            value=10,
            step=5,
            key="pytest_regression_threshold",
            help="Minimum percentage change from baseline to flag as a regression or improvement.",
        )

chart_col_count = int(chart_columns) if chart_columns in {1, 2} else 2

# ── Fetch and parse benchmark runs ──────────────────────────────────────────

commit_hashes = get_commits(
    "develop",
    until_date=selected_date.isoformat() if selected_date else None,
    limit=int(commit_limit),
)

run_results: list[tuple[str, str, OutputJson]] = []
with st.spinner("Loading pytest benchmark artifacts..."), concurrent.futures.ThreadPoolExecutor() as executor:
    future_mapping = {executor.submit(get_pytest_results, commit_hash): commit_hash for commit_hash in commit_hashes}
    for future in concurrent.futures.as_completed(future_mapping):
        commit_hash = future_mapping[future]
        results, timestamp = future.result()
        if not results or not timestamp:
            continue
        run_results.append((timestamp, commit_hash, results))

if not run_results:
    st.info("No Pytest benchmark artifacts found for the selected commits.")
    st.stop()

sorted_runs = sorted(run_results, key=operator.itemgetter(0))
timestamps_sorted, commit_hashes_sorted, results_by_run = zip(*sorted_runs, strict=False)
timestamps_by_sha = {
    sha: format_timestamp_short(ts) for ts, sha in zip(timestamps_sorted, commit_hashes_sorted, strict=True)
}

render_selected_commit_sidebar(
    ordered_commits=commit_hashes_sorted,
    timestamps_by_sha=timestamps_by_sha,
)

benchmark_data: list[dict[str, Any]] = []
for run_index, (results, timestamp, commit_hash) in enumerate(
    zip(results_by_run, timestamps_sorted, commit_hashes_sorted, strict=False)
):
    short_ts = format_timestamp_short(timestamp)
    for test in results["benchmarks"]:
        stats_obj = test["stats"]
        benchmark_data.append(
            {
                "test_name": test["name"],
                "run_index": run_index,
                "timestamp": short_ts,
                "raw_timestamp": timestamp,
                "commit_hash": commit_hash[:7],
                "commit_sha_full": commit_hash,
                "min": float(stats_obj["min"]),
                "max": float(stats_obj["max"]),
                "mean": float(stats_obj["mean"]),
                "stddev": float(stats_obj["stddev"]),
                "median": float(stats_obj["median"]),
                "iqr": float(stats_obj["iqr"]),
                "q1": float(stats_obj["q1"]),
                "q3": float(stats_obj["q3"]),
                "iterations": int(stats_obj["iterations"]),
            }
        )

df = pd.DataFrame(benchmark_data)
if df.empty:
    st.info("No benchmark data found in the downloaded artifacts.")
    st.stop()

summary_df = compute_pytest_summary(df, regression_threshold_pct=float(regression_threshold))

# ── KPI summary row ─────────────────────────────────────────────────────────

num_runs = len(commit_hashes_sorted)
num_benchmarks = len(summary_df)
num_regressions = int((summary_df["status_label"] == "Regression").sum())
num_improvements = int((summary_df["status_label"] == "Improved").sum())
date_span = f"{timestamps_sorted[0][:10]} → {timestamps_sorted[-1][:10]}"
latest_sha = commit_hashes_sorted[-1][:7]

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
        "Benchmarks tracked",
        num_benchmarks,
        delta=f"Latest: {latest_sha}",
        delta_color="off",
        delta_arrow="off",
        icon=":material/science:",
        border=True,
        height="stretch",
    )
    st.metric(
        "Regressions",
        num_regressions,
        delta=f"≥ +{regression_threshold}% vs baseline" if num_regressions else "None above threshold",
        delta_color="red" if num_regressions else "off",
        delta_arrow="off",
        icon=":material/trending_up:",
        border=True,
        height="stretch",
        help="Benchmarks whose latest median is slower than the baseline median of the preceding runs.",
    )
    st.metric(
        "Improvements",
        num_improvements,
        delta=f"≤ -{regression_threshold}% vs baseline" if num_improvements else "None above threshold",
        delta_color="green" if num_improvements else "off",
        delta_arrow="off",
        icon=":material/trending_down:",
        border=True,
        height="stretch",
        help="Benchmarks whose latest median is faster than the baseline median of the preceding runs.",
    )

# ── Main content tabs ───────────────────────────────────────────────────────

tab_trends, tab_compare, tab_history = st.tabs(
    [
        ":material/show_chart: Trends",
        ":material/compare_arrows: Compare commits",
        ":material/list_alt: Run history",
    ]
)

with tab_trends:
    summary_display = pd.DataFrame(
        {
            "Benchmark": summary_df["test_name"],
            "Status": summary_df["status"],
            "Latest median": summary_df["latest_median_s"].map(format_duration_seconds),
            "Baseline median": summary_df["baseline_median_s"].map(format_duration_seconds),
            "Change (%)": summary_df["delta_pct"],
            "Trend": summary_df["trend"],
            "IQR": summary_df["iqr_s"].map(format_duration_seconds),
            "Runs": summary_df["runs"],
        }
    )

    st.subheader("Benchmark overview", icon=":material/table_chart:")
    st.caption(
        "Latest commit median compared against the median of up to 5 preceding runs. "
        "Select rows to focus the charts below."
    )

    table_selection = st.dataframe(
        summary_display,
        column_config={
            "Benchmark": st.column_config.TextColumn(pinned=True, width="large"),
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
                help="Median duration across loaded commits (oldest to newest).",
            ),
            "Runs": st.column_config.NumberColumn(width="small"),
        },
        hide_index=True,
        on_select="rerun",
        selection_mode="multi-row",
        key="pytest_summary_table",
        alt="Summary of pytest benchmarks with latest median, baseline comparison, and trend sparklines",
    )

    selected_row_indices = table_selection["selection"]["rows"]
    selected_from_table = {summary_df.iloc[idx]["test_name"] for idx in selected_row_indices}

    st.subheader("Benchmark distributions", icon=":material/bar_chart:")

    with st.container(horizontal=True, vertical_alignment="center"):
        search_query = st.text_input(
            "Filter benchmarks",
            placeholder="Filter benchmarks by name...",
            label_visibility="collapsed",
            key="pytest_search",
            width=280,
        )
        status_filter = st.pills(
            "Status filter",
            options=["All", *STATUS_OPTIONS],
            default="All",
            label_visibility="collapsed",
            key="pytest_status_filter",
        )
        sort_by = st.selectbox(
            "Sort benchmarks",
            options=["Biggest regression", "Slowest latest", "Fastest latest", "Alphabetical"],
            index=0,
            label_visibility="collapsed",
            key="pytest_sort_by",
            width=200,
        )

    filtered_summary = summary_df.copy()
    if selected_from_table:
        filtered_summary = filtered_summary[filtered_summary["test_name"].isin(selected_from_table)]
    if search_query:
        filtered_summary = filtered_summary[
            filtered_summary["test_name"].str.contains(search_query, case=False, regex=False)
        ]
    if status_filter and status_filter != "All":
        filtered_summary = filtered_summary[filtered_summary["status_label"] == status_filter]

    if sort_by == "Biggest regression":
        filtered_summary = filtered_summary.sort_values(by="delta_pct", ascending=False, na_position="last")
    elif sort_by == "Slowest latest":
        filtered_summary = filtered_summary.sort_values(by="latest_median_s", ascending=False)
    elif sort_by == "Fastest latest":
        filtered_summary = filtered_summary.sort_values(by="latest_median_s", ascending=True)
    else:
        filtered_summary = filtered_summary.sort_values(by="test_name", ascending=True)

    if filtered_summary.empty:
        st.info("No benchmarks match the current filter.")
    else:
        if selected_from_table:
            st.caption(
                f"Showing {len(filtered_summary)} benchmark(s) selected from the overview table. "
                "Clear table selection to view all."
            )
        else:
            st.caption(f"Showing {len(filtered_summary)} of {num_benchmarks} benchmarks.")

        chart_grid = st.grid(chart_col_count, min_column_width=460, gap="small")

        for record in filtered_summary.to_dict(orient="records"):
            test_name = str(record["test_name"])
            test_df = df[df["test_name"] == test_name].sort_values("run_index").reset_index(drop=True)
            scale, unit = duration_unit_scale(float(test_df["max"].max()))

            scaled_df = test_df.assign(
                run=test_df["commit_hash"],
                median_scaled=(test_df["median"] * scale).round(3),
                low=(test_df["min"] * scale).round(3),
                q1_s=(test_df["q1"] * scale).round(3),
                q3_s=(test_df["q3"] * scale).round(3),
                high=(test_df["max"] * scale).round(3),
            )
            stats_df = scaled_df[["run", "low", "q1_s", "median_scaled", "q3_s", "high"]].rename(
                columns={"q1_s": "q1", "median_scaled": "median", "q3_s": "q3"}
            )
            mean_df = scaled_df[["run", "median_scaled"]].rename(columns={"median_scaled": "mean"})

            baseline_val = round(float(record["baseline_median_s"]) * scale, 3) if show_baseline_line else None
            y_min: float | None = 0.0 if y_includes_zero else None

            option = run_distribution_chart(
                scaled_df,
                runs=scaled_df["commit_hash"].tolist(),
                value="median_scaled",
                value_label=f"Median ({unit})",
                stats=stats_df if show_boxplot else None,
                mean=mean_df if show_median_line else None,
                trend_name="Median",
                baseline=baseline_val,
                y_title=unit,
                y_min=y_min,
                tooltip_dims=["timestamp", "commit_hash"],
            )

            delta_pct_val = record["delta_pct"]
            badge = format_delta_badge(
                None if pd.isna(delta_pct_val) else float(delta_pct_val),
                threshold_pct=float(regression_threshold),
            )
            latest_label = format_duration_seconds(float(record["latest_median_s"]))

            with chart_grid.cell():
                with st.container(border=True, height="stretch"):
                    with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
                        st.markdown(f"**`{test_name}`**", wrap=False)
                        st.markdown(f"{latest_label} {badge}", width="content")

                    selection = st.echarts_chart(
                        option,
                        key=f"pytest-{test_name}",
                        on_select="rerun",
                        height=300,
                        alt=f"Median run time of {test_name} in {unit} across recent commits",
                    )
                    update_selected_commit(
                        [scaled_df["commit_sha_full"].iloc[r] for r in ec.selected_rows(selection)],
                        selection_key=f"pytest-{test_name}",
                    )

with tab_compare:
    if len(commit_hashes_sorted) < 2:
        st.info("At least two benchmark runs are required to compare commits.")
    else:
        ordered_newest_first = list(reversed(commit_hashes_sorted))
        commit_labels = {sha: f"{sha[:7]} · {timestamps_by_sha[sha]}" for sha in ordered_newest_first}

        with st.container(horizontal=True, vertical_alignment="bottom"):
            baseline_sha = st.selectbox(
                "Baseline commit",
                options=ordered_newest_first,
                index=min(1, len(ordered_newest_first) - 1),
                format_func=lambda sha: commit_labels[sha],
                key="pytest_compare_baseline",
                width=280,
            )
            target_sha = st.selectbox(
                "Target commit",
                options=ordered_newest_first,
                index=0,
                format_func=lambda sha: commit_labels[sha],
                key="pytest_compare_target",
                width=280,
            )
            st.link_button(
                "View GitHub diff",
                f"{DEFAULT_COMPARE_URL_PREFIX}{baseline_sha}...{target_sha}",
                icon=":material/open_in_new:",
            )

        if baseline_sha == target_sha:
            st.info("Select two different commits to compare.")
        else:
            compare_df = compute_pytest_commit_comparison(
                df,
                baseline_sha,
                target_sha,
                threshold_pct=float(regression_threshold),
            )
            if compare_df.empty:
                st.info("No overlapping benchmarks found between the selected commits.")
            else:
                cmp_reg = int((compare_df["status_label"] == "Regression").sum())
                cmp_imp = int((compare_df["status_label"] == "Improved").sum())
                cmp_stable = int((compare_df["status_label"] == "Stable").sum())
                median_shift = compare_df["delta_pct"].median()

                with st.grid(4, gap="small"):
                    st.metric("Shared benchmarks", len(compare_df), border=True, height="stretch")
                    st.metric(
                        "Regressions",
                        cmp_reg,
                        delta=f"≥ +{regression_threshold}%" if cmp_reg else "None",
                        delta_color="red" if cmp_reg else "off",
                        delta_arrow="off",
                        border=True,
                        height="stretch",
                    )
                    st.metric(
                        "Improvements",
                        cmp_imp,
                        delta=f"≤ -{regression_threshold}%" if cmp_imp else "None",
                        delta_color="green" if cmp_imp else "off",
                        delta_arrow="off",
                        border=True,
                        height="stretch",
                    )
                    st.metric(
                        "Median shift",
                        f"{median_shift:+.1f}%" if not pd.isna(median_shift) else "—",
                        delta=f"{cmp_stable} stable",
                        delta_color="off",
                        delta_arrow="off",
                        border=True,
                        height="stretch",
                    )

                movers = compare_df.dropna(subset=["delta_pct"]).copy()
                movers["abs_pct"] = movers["delta_pct"].abs()
                top_movers = movers.sort_values("abs_pct", ascending=False).head(15).sort_values("delta_pct")
                if not top_movers.empty:
                    top_movers["delta_pct_rounded"] = top_movers["delta_pct"].round(1)
                    movers_option = ec.cartesian_chart(
                        top_movers[["test_name", "delta_pct_rounded"]],
                        x="test_name",
                        y="delta_pct_rounded",
                        kind="bar",
                        x_type="category",
                        horizontal=True,
                        title=f"Largest percentage shifts ({baseline_sha[:7]} → {target_sha[:7]})",
                        y_title="Change (%)",
                        value_format="%+.1f%%",
                        axis_label_format="{value}%",
                    )
                    movers_option["yAxis"]["axisLabel"] = {"width": 280, "overflow": "truncate"}
                    st.echarts_chart(
                        movers_option,
                        height=max(260, 60 + 26 * len(top_movers)),
                        alt="Largest percentage duration changes between the selected baseline and target commits",
                    )

                compare_display = pd.DataFrame(
                    {
                        "Benchmark": compare_df["test_name"],
                        "Status": compare_df["status"],
                        f"Baseline ({baseline_sha[:7]})": compare_df["baseline_median_s"].map(format_duration_seconds),
                        f"Target ({target_sha[:7]})": compare_df["target_median_s"].map(format_duration_seconds),
                        "Delta": compare_df["delta_s"].map(format_duration_seconds),
                        "Change (%)": compare_df["delta_pct"],
                    }
                )
                st.dataframe(
                    compare_display,
                    column_config={
                        "Benchmark": st.column_config.TextColumn(pinned=True, width="large"),
                        "Status": st.column_config.MultiselectColumn(
                            options=list(STATUS_OPTIONS),
                            color=list(STATUS_COLORS),
                            width="small",
                        ),
                        "Change (%)": st.column_config.NumberColumn(format="%+.1f%%"),
                    },
                    hide_index=True,
                    alt="Benchmark-by-benchmark median comparison between baseline and target commits",
                )

with tab_history:
    st.caption(
        f"Loaded {num_runs} runs with pytest benchmark artifacts out of {len(commit_hashes)} recent `develop` commits."
    )
    history_rows: list[dict[str, Any]] = []
    for idx in range(len(commit_hashes_sorted) - 1, -1, -1):
        sha = commit_hashes_sorted[idx]
        prev_sha = commit_hashes_sorted[idx - 1] if idx > 0 else None
        history_rows.append(
            {
                "Timestamp": timestamps_by_sha[sha],
                "Commit": f"{DEFAULT_COMMIT_URL_PREFIX}{sha}",
                "Diff vs previous": f"{DEFAULT_COMPARE_URL_PREFIX}{prev_sha}...{sha}" if prev_sha else None,
                "Benchmarks": len(results_by_run[idx]["benchmarks"]),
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
            "Benchmarks": st.column_config.NumberColumn(),
        },
        hide_index=True,
        alt="Recent develop commits with pytest benchmark artifacts and GitHub links",
    )
