from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pandas as pd
import streamlit as st

from app.utils import echarts as ec
from app.utils.ai_pr_approvals import (
    AI_APPROVAL_LAUNCH_DATE,
    APPROVAL_AI_AND_HUMAN,
    APPROVAL_AI_ONLY,
    APPROVAL_CATEGORIES,
    APPROVAL_DEPENDABOT_CI,
    APPROVAL_HUMAN_ONLY,
    APPROVAL_NONE,
    fetch_develop_pr_approvals,
)
from app.utils.ai_workflow_runs import (
    OUTCOME_CANCELLED,
    OUTCOME_FAILED,
    OUTCOME_SUCCEEDED,
    WORKFLOW_ACTION_URLS,
    WORKFLOW_CATEGORIES,
    WORKFLOW_LABELS,
    WORKFLOW_SPECS,
    fetch_ai_workflow_runs,
)
from app.utils.streamlit_date_input import DateInputValue, normalize_date_range

if TYPE_CHECKING:
    from streamlit.typing import EChartsState

st.set_page_config(page_title="AI automation", page_icon=":material/smart_toy:", layout="wide")

GROUPING_FREQ: dict[str, str] = {"Day": "D", "Week": "W", "Month": "M"}
TIME_WINDOWS: tuple[str, ...] = ("30D", "90D", "6M", "All", "Custom")

WORKFLOW_COLORS: dict[str, str] = {
    "AI PR Review": "#5B8FF9",
    "AI QA Testing": "#5AD8A6",
    "AI Autofix": "#6DC8EC",
    "AI Issue Triage": "#F6BD16",
    "AI Fix Develop CI": "#E8684A",
    "AI Fix Nightly": "#FF9D4D",
    "AI Fix Flaky E2E Tests": "#9270CA",
    "AI Fix CI Annotations": "#FF99C3",
    "AI Test Coverage": "#269A99",
    "AI Update Docs": "#5D7092",
}
OUTCOME_COLORS: dict[str, str] = {
    OUTCOME_SUCCEEDED: "#2BBD7E",
    OUTCOME_FAILED: "#FF4B4B",
    OUTCOME_CANCELLED: "#8B8E97",
}
APPROVAL_COLORS: dict[str, str] = {
    APPROVAL_AI_ONLY: "#5B8FF9",
    APPROVAL_AI_AND_HUMAN: "#9270CA",
    APPROVAL_DEPENDABOT_CI: "#5AD8A6",
    APPROVAL_HUMAN_ONLY: "#F6BD16",
    APPROVAL_NONE: "#8B8E97",
}
OUTCOME_OPTIONS: tuple[str, ...] = (OUTCOME_SUCCEEDED, OUTCOME_FAILED, OUTCOME_CANCELLED)
SPARKLINE_DAYS: int = 30
METRIC_CARD_HEIGHT: int = 230
COMPACT_CARD_HEIGHT: int = 132


def _as_naive_utc(series: pd.Series) -> pd.Series:
    values = pd.to_datetime(series, utc=True, errors="coerce")
    return values.dt.tz_localize(None)


def _period_start(series: pd.Series, grouping: str) -> pd.Series:
    freq = GROUPING_FREQ[grouping]
    return _as_naive_utc(series).dt.to_period(freq).dt.start_time


def _period_heading(prefix: str, grouping: str, period_start: datetime) -> str:
    if grouping == "Day":
        return f"{prefix} for {period_start.strftime('%b %d, %Y')}"
    if grouping == "Week":
        return f"{prefix} for week of {period_start.strftime('%b %d, %Y')}"
    return f"{prefix} for {period_start.strftime('%B %Y')}"


def _format_duration(seconds: Any) -> str:
    if seconds is None or pd.isna(seconds):
        return "—"
    duration = float(seconds)
    if duration < 0:
        return "—"
    total_seconds = round(duration)
    minutes, secs = divmod(total_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def _as_timedelta(seconds: Any) -> pd.Timedelta | Any:
    if seconds is None or pd.isna(seconds):
        return pd.NaT
    duration = float(seconds)
    if duration < 0:
        return pd.NaT
    return pd.Timedelta(seconds=round(duration))


def _signed_duration_delta(current: Any, previous: Any) -> str | None:
    if current is None or previous is None or pd.isna(current) or pd.isna(previous):
        return None
    diff = float(current) - float(previous)
    if round(diff) == 0:
        return "0s vs last week"
    sign = "+" if diff > 0 else "-"
    return f"{sign}{_format_duration(abs(diff))} vs last week"


def _sparkline(series: pd.Series, days: pd.Index, *, fill: float | None = None) -> list[float] | None:
    if len(days) < 2:
        return None
    if series.empty:
        return [0.0] * len(days) if fill is not None else None
    values = pd.to_numeric(series, errors="coerce")
    values.index = pd.Index(pd.to_datetime(values.index, errors="coerce").date)
    values = values.groupby(level=0).mean()
    aligned = values.reindex(days)
    aligned = aligned.fillna(fill) if fill is not None else aligned.ffill().bfill()
    aligned = aligned.fillna(0.0)
    return [float(value) for value in aligned.tolist()]


def _sparkline_index(start: date, end: date) -> pd.Index:
    window_end = end
    window_start = max(start, window_end - timedelta(days=SPARKLINE_DAYS - 1))
    return pd.Index([window_start + timedelta(days=offset) for offset in range((window_end - window_start).days + 1)])


def _success_rate(outcomes: pd.Series) -> float | None:
    completed = outcomes.isin([OUTCOME_SUCCEEDED, OUTCOME_FAILED])
    completed_count = int(completed.sum())
    if completed_count == 0:
        return None
    return float((outcomes[completed] == OUTCOME_SUCCEEDED).mean() * 100)


def _share_percent(part: int, total: int) -> float | None:
    if total <= 0:
        return None
    return (part / total) * 100


def _week_bounds(today: date) -> tuple[date, date]:
    this_week_start = today - timedelta(days=today.weekday())
    last_week_start = this_week_start - timedelta(days=7)
    return last_week_start, this_week_start


def _pr_url(pr_number: Any) -> str | None:
    if pr_number is None or pd.isna(pr_number):
        return None
    return f"https://github.com/streamlit/streamlit/pull/{int(pr_number)}"


def _selected_period_timestamp(value: Any, grouping: str) -> pd.Timestamp:
    selected_ts = pd.Timestamp(value)
    if selected_ts.tzinfo is not None:
        selected_ts = selected_ts.tz_convert("UTC").tz_localize(None)
    return selected_ts.to_period(GROUPING_FREQ[grouping]).to_timestamp()


def _with_series_colors(option: dict[str, Any], colors: dict[str, str]) -> dict[str, Any]:
    option["color"] = [colors.get(series["name"], "#8B8E97") for series in option["series"]]
    return option


def _selected_period(event: EChartsState, option: dict[str, Any]) -> datetime | None:
    source = option["dataset"]["source"]
    rows = [row for row in ec.selected_rows(event) if row < len(source)]
    if not rows:
        return None
    return pd.Timestamp(source.iloc[rows[0]]["period"]).to_pydatetime()


def _as_str_list(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


def _resolve_date_bounds(
    window: str,
    custom_range: DateInputValue,
    *,
    min_available: date,
    max_available: date,
    today: date,
) -> tuple[date, date]:
    end = min(max_available, today) if max_available <= today else max_available
    if window == "30D":
        return max(min_available, today - timedelta(days=29)), max(end, today)
    if window == "90D":
        return max(min_available, today - timedelta(days=89)), max(end, today)
    if window == "6M":
        return max(min_available, today - timedelta(days=180)), max(end, today)
    if window == "Custom":
        custom_start, custom_end = normalize_date_range(custom_range)
        return custom_start or min_available, custom_end or max_available
    return min_available, max_available


# ---------------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------------
title_row = st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center")
with title_row:
    st.title("AI automation", icon=":material/smart_toy:")
    actions = st.container(horizontal=True, vertical_alignment="center", width="content")
    with actions:
        filters_slot = st.container(width="content")
        if st.button(":material/refresh: Refresh data", type="tertiary"):
            fetch_ai_workflow_runs.clear()
            fetch_develop_pr_approvals.clear()

st.caption(
    "Overview of Streamlit's GitHub Actions AI automation efforts across "
    f"all {len(WORKFLOW_SPECS)} AI workflows in `streamlit/streamlit` and PRs merged into `develop` "
    "based on AI approval (`github-actions[bot]`). "
    "Skipped label triggers and no-op `prepare` gate runs are excluded."
)

# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------
runs, run_errors = fetch_ai_workflow_runs()
prs, pr_errors = fetch_develop_pr_approvals()

for error in [*run_errors, *pr_errors]:
    st.warning(error)

if not runs and not prs:
    st.info("No AI workflow runs or merged PR data found.")
    st.stop()

today = date.today()

if runs:
    runs_df = pd.DataFrame(runs)
    runs_df["created_at"] = _as_naive_utc(runs_df["created_at"])
    runs_df["run_started_at"] = _as_naive_utc(runs_df["run_started_at"])
    runs_df["updated_at"] = _as_naive_utc(runs_df["updated_at"])
    runs_df["duration_seconds"] = pd.to_numeric(runs_df["duration_seconds"], errors="coerce")
    runs_df = runs_df.dropna(subset=["created_at"])
    runs_df["created_date"] = runs_df["created_at"].dt.date
    runs_df["target_url"] = runs_df["pr_number"].map(_pr_url)
    runs_df["run_url"] = runs_df["html_url"]
else:
    runs_df = pd.DataFrame(
        columns=[
            "id",
            "workflow",
            "category",
            "outcome",
            "created_at",
            "created_date",
            "duration_seconds",
            "display_title",
            "trigger",
            "actor",
            "target_url",
            "run_url",
        ]
    )

if prs:
    prs_df = pd.DataFrame(prs)
    prs_df["merged_at"] = _as_naive_utc(prs_df["merged_at"])
    prs_df["created_at"] = _as_naive_utc(prs_df["created_at"])
    prs_df = prs_df.dropna(subset=["merged_at"])
    prs_df["merged_date"] = prs_df["merged_at"].dt.date
else:
    prs_df = pd.DataFrame(
        columns=[
            "number",
            "title",
            "url",
            "created_at",
            "merged_at",
            "merged_date",
            "author",
            "author_is_bot",
            "is_dependabot",
            "is_bot_pr",
            "merged_by",
            "merged_by_bot",
            "approval_category",
            "has_ai_approval",
            "has_dependabot_ci_approval",
            "has_human_approval",
            "human_approvers",
        ]
    )

all_min_dates = [
    *[d for d in [runs_df["created_date"].min() if not runs_df.empty else None] if d is not None],
    *[d for d in [prs_df["merged_date"].min() if not prs_df.empty else None] if d is not None],
]
all_max_dates = [
    *[d for d in [runs_df["created_date"].max() if not runs_df.empty else None] if d is not None],
    *[d for d in [prs_df["merged_date"].max() if not prs_df.empty else None] if d is not None],
]
min_available_date = min(all_min_dates) if all_min_dates else today - timedelta(days=90)
max_available_date = max(all_max_dates) if all_max_dates else today

# ---------------------------------------------------------------------------
# Filters & toolbar
# ---------------------------------------------------------------------------
toolbar_row = st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center")
with toolbar_row:
    time_window = st.segmented_control(
        "Time window",
        options=list(TIME_WINDOWS),
        default="90D",
        required=True,
        label_visibility="collapsed",
        width="content",
        key="ai_automation_time_window",
    )
    grouping = st.segmented_control(
        "Group by",
        options=list(GROUPING_FREQ),
        default="Week",
        required=True,
        label_visibility="collapsed",
        width="content",
        key="ai_usage_grouping",
    )

if time_window is None:
    time_window = "90D"
if grouping is None:
    grouping = "Week"

with filters_slot:
    with st.popover("Filters", icon=":material/filter_list:", type="tertiary", width="content"):
        selected_categories = st.pills(
            "Workflow categories",
            options=list(WORKFLOW_CATEGORIES),
            default=list(WORKFLOW_CATEGORIES),
            selection_mode="multi",
            key="ai_usage_categories",
        )
        category_list = _as_str_list(selected_categories) or list(WORKFLOW_CATEGORIES)
        available_workflows = [spec.label for spec in WORKFLOW_SPECS if spec.category in category_list]
        selected_workflows = st.pills(
            "Workflows",
            options=available_workflows,
            default=available_workflows,
            selection_mode="multi",
            key="ai_usage_workflows",
        )
        selected_outcomes = st.pills(
            "Outcomes",
            options=list(OUTCOME_OPTIONS),
            default=[OUTCOME_SUCCEEDED, OUTCOME_FAILED],
            selection_mode="multi",
            key="ai_usage_outcomes",
        )
        ignore_cancelled = st.toggle(
            "Ignore cancelled runs",
            value=True,
            help=(
                "Cancelled runs are usually superseded by a newer run. Ignoring them keeps counts "
                "and runtimes from being skewed by short, incomplete jobs."
            ),
            key="ai_usage_ignore_cancelled",
        )
        custom_date_range = st.date_input(
            "Custom date range",
            value=(min_available_date, max_available_date),
            min_value=min_available_date,
            max_value=max(max_available_date, today),
            disabled=time_window != "Custom",
            help="Select Custom in the time window control to edit these dates.",
            key="ai_usage_date_range",
        )

selected_workflows = _as_str_list(selected_workflows) or available_workflows
selected_outcomes = _as_str_list(selected_outcomes)

start_date, end_date = _resolve_date_bounds(
    time_window,
    custom_date_range,
    min_available=min_available_date,
    max_available=max_available_date,
    today=today,
)

filtered_runs = runs_df[
    runs_df["workflow"].isin(selected_workflows)
    & runs_df["outcome"].isin(selected_outcomes)
    & (runs_df["created_date"] >= start_date)
    & (runs_df["created_date"] <= end_date)
].copy()
if ignore_cancelled:
    filtered_runs = filtered_runs[filtered_runs["outcome"] != OUTCOME_CANCELLED]

filtered_prs_all = prs_df[(prs_df["merged_date"] >= start_date) & (prs_df["merged_date"] <= end_date)].copy()

# ---------------------------------------------------------------------------
# Executive KPI row (overall AI automation snapshot)
# ---------------------------------------------------------------------------
last_week_start, this_week_start = _week_bounds(today)
sparkline_days = _sparkline_index(start_date, min(end_date, today))

this_week_runs = filtered_runs[filtered_runs["created_date"] >= this_week_start]
last_week_runs = filtered_runs[
    (filtered_runs["created_date"] >= last_week_start) & (filtered_runs["created_date"] < this_week_start)
]

runtime_df = filtered_runs[filtered_runs["duration_seconds"].notna() & (filtered_runs["duration_seconds"] >= 0)].copy()
runtime_df["duration_minutes"] = runtime_df["duration_seconds"] / 60
this_week_runtime = runtime_df[runtime_df["created_date"] >= this_week_start]
last_week_runtime = runtime_df[
    (runtime_df["created_date"] >= last_week_start) & (runtime_df["created_date"] < this_week_start)
]

overall_success_rate = _success_rate(filtered_runs["outcome"]) if not filtered_runs.empty else None
this_week_rate = _success_rate(this_week_runs["outcome"]) if not this_week_runs.empty else None
last_week_rate = _success_rate(last_week_runs["outcome"]) if not last_week_runs.empty else None
rate_delta = (
    f"{this_week_rate - last_week_rate:+.0f} pp vs last week"
    if this_week_rate is not None and last_week_rate is not None
    else None
)

avg_duration = runtime_df["duration_seconds"].mean() if not runtime_df.empty else None
median_duration = runtime_df["duration_seconds"].median() if not runtime_df.empty else None
this_week_median = this_week_runtime["duration_seconds"].median() if not this_week_runtime.empty else None
last_week_median = last_week_runtime["duration_seconds"].median() if not last_week_runtime.empty else None

total_merged_all = len(filtered_prs_all)
ai_only_all_count = int((filtered_prs_all["approval_category"] == APPROVAL_AI_ONLY).sum()) if total_merged_all else 0
ai_only_all_pct = _share_percent(ai_only_all_count, total_merged_all)

this_week_prs = filtered_prs_all[filtered_prs_all["merged_date"] >= this_week_start]
last_week_prs = filtered_prs_all[
    (filtered_prs_all["merged_date"] >= last_week_start) & (filtered_prs_all["merged_date"] < this_week_start)
]
this_week_ai_only = (
    int((this_week_prs["approval_category"] == APPROVAL_AI_ONLY).sum()) if not this_week_prs.empty else 0
)
last_week_ai_only = (
    int((last_week_prs["approval_category"] == APPROVAL_AI_ONLY).sum()) if not last_week_prs.empty else 0
)
this_week_ai_share = _share_percent(this_week_ai_only, len(this_week_prs))
last_week_ai_share = _share_percent(last_week_ai_only, len(last_week_prs))
ai_share_delta = (
    f"{this_week_ai_share - last_week_ai_share:+.1f} pp vs last week"
    if this_week_ai_share is not None and last_week_ai_share is not None
    else None
)

completed_runs_df = filtered_runs[filtered_runs["outcome"].isin([OUTCOME_SUCCEEDED, OUTCOME_FAILED])]
runs_sparkline = _sparkline(filtered_runs.groupby("created_date").size().sort_index(), sparkline_days, fill=0)
success_sparkline = _sparkline(
    (completed_runs_df["outcome"] == OUTCOME_SUCCEEDED)
    .groupby(completed_runs_df["created_date"])
    .mean()
    .mul(100)
    .sort_index()
    if not completed_runs_df.empty
    else pd.Series(dtype="float64"),
    sparkline_days,
)
median_duration_sparkline = _sparkline(
    runtime_df.groupby("created_date")["duration_seconds"].median().sort_index()
    if not runtime_df.empty
    else pd.Series(dtype="float64"),
    sparkline_days,
)
ai_only_daily_counts = (
    filtered_prs_all[filtered_prs_all["approval_category"] == APPROVAL_AI_ONLY]
    .groupby("merged_date")
    .size()
    .sort_index()
    if not filtered_prs_all.empty
    else pd.Series(dtype="float64")
)
ai_only_daily_share = (
    (filtered_prs_all["approval_category"] == APPROVAL_AI_ONLY)
    .groupby(filtered_prs_all["merged_date"])
    .mean()
    .mul(100)
    .sort_index()
    if not filtered_prs_all.empty
    else pd.Series(dtype="float64")
)

with st.container(horizontal=True):
    st.metric(
        "AI workflow runs",
        f"{len(filtered_runs):,}",
        delta=f"{len(this_week_runs) - len(last_week_runs):+} vs last week",
        delta_color="off",
        border=True,
        height=METRIC_CARD_HEIGHT,
        chart_data=runs_sparkline,
        chart_type="line",
        help=(
            f"Completed AI workflow runs from {start_date.strftime('%b %d, %Y')} to "
            f"{end_date.strftime('%b %d, %Y')} ({len(selected_workflows)} of {len(WORKFLOW_SPECS)} workflows)."
        ),
    )
    st.metric(
        "Workflow success rate",
        f"{overall_success_rate:.0f}%" if overall_success_rate is not None else "—",
        delta=rate_delta,
        delta_color="off",
        border=True,
        height=METRIC_CARD_HEIGHT,
        chart_data=success_sparkline,
        chart_type="line",
        help="Share of succeeded vs failed runs. Cancelled runs are excluded from this rate.",
    )
    st.metric(
        "Median runtime",
        _format_duration(median_duration),
        delta=_signed_duration_delta(this_week_median, last_week_median),
        delta_color="off",
        border=True,
        height=METRIC_CARD_HEIGHT,
        chart_data=median_duration_sparkline,
        chart_type="line",
        help=(
            f"Median job wall-clock runtime measured from GitHub check runs (mean: {_format_duration(avg_duration)})."
        ),
    )
    st.metric(
        "AI-only merged PRs",
        f"{ai_only_all_count:,}",
        delta=f"{this_week_ai_only - last_week_ai_only:+} vs last week",
        delta_color="off",
        border=True,
        height=METRIC_CARD_HEIGHT,
        chart_data=_sparkline(ai_only_daily_counts, sparkline_days, fill=0),
        chart_type="line",
        help=(
            "PRs merged into `develop` whose only approval came from AI final review "
            "(`github-actions[bot]`), with no human reviewer approval."
        ),
    )
    st.metric(
        "AI-only merge share",
        f"{ai_only_all_pct:.1f}%" if ai_only_all_pct is not None else "—",
        delta=ai_share_delta,
        delta_color="off",
        border=True,
        height=METRIC_CARD_HEIGHT,
        chart_data=_sparkline(ai_only_daily_share, sparkline_days),
        chart_type="line",
        help=(
            f"{ai_only_all_count:,} of {total_merged_all:,} PRs merged into `develop` in this window "
            "were approved solely by AI final review (`github-actions[bot]`)."
        ),
    )

# ---------------------------------------------------------------------------
# Section 1: PR merges into develop by approval source
# ---------------------------------------------------------------------------
st.divider()
pr_section_header = st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center")
with pr_section_header:
    st.subheader("PR merges into `develop` by approval source", anchor="pr-merges")
    exclude_dependabot = st.toggle(
        "Exclude Dependabot PRs",
        value=False,
        help="Hide Dependabot dependency update PRs so percentages reflect human and AI-authored code PRs.",
        key="ai_pr_exclude_dependabot",
    )

if filtered_prs_all.empty:
    st.info("No PRs merged into `develop` in the selected date range.")
else:
    pr_view_df = (
        filtered_prs_all[~filtered_prs_all["is_dependabot"]].copy() if exclude_dependabot else filtered_prs_all.copy()
    )
    total_prs = len(pr_view_df)
    ai_only_prs = int((pr_view_df["approval_category"] == APPROVAL_AI_ONLY).sum())
    ai_and_human_prs = int((pr_view_df["approval_category"] == APPROVAL_AI_AND_HUMAN).sum())
    dep_ci_prs = int((pr_view_df["approval_category"] == APPROVAL_DEPENDABOT_CI).sum())
    human_only_prs = int((pr_view_df["approval_category"] == APPROVAL_HUMAN_ONLY).sum())
    no_approval_prs = int((pr_view_df["approval_category"] == APPROVAL_NONE).sum())
    ai_bot_prs = int(pr_view_df["is_bot_pr"].sum())

    caption_parts = [
        (
            f"**{total_prs:,}** PRs merged into `develop` between "
            f"{start_date.strftime('%b %d, %Y')} and {end_date.strftime('%b %d, %Y')}"
        ),
    ]
    if ai_bot_prs:
        caption_parts.append(f"**{ai_bot_prs:,}** bot/AI-authored (`bot-pr`)")
    if no_approval_prs and not exclude_dependabot:
        caption_parts.append(f"**{no_approval_prs:,}** merged without approval")
    if start_date < AI_APPROVAL_LAUNCH_DATE:
        post_launch = pr_view_df[pr_view_df["merged_date"] >= AI_APPROVAL_LAUNCH_DATE]
        post_launch_ai_only = int((post_launch["approval_category"] == APPROVAL_AI_ONLY).sum())
        post_launch_pct = _share_percent(post_launch_ai_only, len(post_launch))
        if post_launch_pct is not None:
            caption_parts.append(
                f"AI final-review approval launched Aug 25, 2026 (**{post_launch_pct:.1f}%** AI-only since launch)"
            )
    st.caption(" · ".join(caption_parts))

    def _fmt_share(count: int, denom: int) -> str:
        pct = _share_percent(count, denom)
        return f"{pct:.1f}% of merged PRs" if pct is not None else "—"

    with st.container(horizontal=True):
        st.metric(
            "AI-only approval",
            f"{ai_only_prs:,}",
            delta=_fmt_share(ai_only_prs, total_prs),
            delta_color="off",
            border=True,
            height=COMPACT_CARD_HEIGHT,
            help="Approved solely by `github-actions[bot]` via AI final review, with no human approval.",
        )
        st.metric(
            "AI + human approval",
            f"{ai_and_human_prs:,}",
            delta=_fmt_share(ai_and_human_prs, total_prs),
            delta_color="off",
            border=True,
            height=COMPACT_CARD_HEIGHT,
            help="Approved by both `github-actions[bot]` and at least one human reviewer.",
        )
        if not exclude_dependabot:
            st.metric(
                "CI auto-approve (Dependabot)",
                f"{dep_ci_prs:,}",
                delta=_fmt_share(dep_ci_prs, total_prs),
                delta_color="off",
                border=True,
                height=COMPACT_CARD_HEIGHT,
                help=(
                    "Dependabot PRs approved solely by `github-actions[bot]` via the "
                    "`Autoapprove Dependabot PRs` CI check workflow (not AI review)."
                ),
            )
        else:
            st.metric(
                "No approval",
                f"{no_approval_prs:,}",
                delta=_fmt_share(no_approval_prs, total_prs),
                delta_color="off",
                border=True,
                height=COMPACT_CARD_HEIGHT,
                help="PRs merged without an active APPROVED review.",
            )
        st.metric(
            "Human-only approval",
            f"{human_only_prs:,}",
            delta=_fmt_share(human_only_prs, total_prs),
            delta_color="off",
            border=True,
            height=COMPACT_CARD_HEIGHT,
            help="Approved exclusively by human reviewers.",
        )

    pr_view_df["period"] = _period_start(pr_view_df["merged_at"], grouping)
    active_categories = [
        cat for cat in APPROVAL_CATEGORIES if not (exclude_dependabot and cat == APPROVAL_DEPENDABOT_CI)
    ]

    pr_period_counts = (
        pr_view_df.groupby(["period", "approval_category"], as_index=False)
        .size()
        .rename(columns={"size": "prs"})
        .sort_values("period")
    )
    period_totals = pr_period_counts.groupby("period")["prs"].transform("sum")
    pr_period_counts["share_pct"] = (pr_period_counts["prs"] / period_totals * 100).round(1)

    mix_df = pr_view_df.groupby("approval_category", as_index=False).size().rename(columns={"size": "prs"})
    category_rank = {name: idx for idx, name in enumerate(active_categories)}
    mix_df = mix_df[mix_df["approval_category"].isin(active_categories)].sort_values(
        "approval_category", key=lambda col: col.map(category_rank)
    )

    @st.fragment
    def render_pr_approvals_section() -> None:
        selected_pr_period: datetime | None = None
        left_col, right_col = st.columns([2, 1])

        with left_col.card(
            f"Merged PRs by {grouping.lower()}",
            icon=":material/merge:",
            caption="Click a bar in Count view to inspect PRs merged in that period.",
        ) as trend_card:
            pr_chart_mode = trend_card.header_extras.segmented_control(
                "PR chart metric",
                options=["Count", "% share"],
                default="Count",
                required=True,
                label_visibility="collapsed",
                key="ai_pr_chart_mode",
            )
            if pr_chart_mode == "% share":
                share_option = ec.cartesian_chart(
                    pr_period_counts,
                    x="period",
                    y="share_pct",
                    color="approval_category",
                    kind="line",
                    y_title="Share of merged PRs (%)",
                    value_format="%.1f%%",
                    axis_label_format="{value}%",
                    y_min=0,
                    y_max=100,
                    color_order=active_categories,
                    legend=True,
                )
                st.echarts_chart(
                    _with_series_colors(share_option, APPROVAL_COLORS),
                    key="ai_pr_approvals_share",
                    alt=f"Percentage share of merged develop PRs per {grouping.lower()} by approval source",
                )
            else:
                count_option = ec.cartesian_chart(
                    pr_period_counts,
                    x="period",
                    y="prs",
                    color="approval_category",
                    kind="bar",
                    stack=True,
                    y_title="Merged PRs",
                    select="single",
                    color_order=active_categories,
                    legend=True,
                )
                pr_selection = st.echarts_chart(
                    _with_series_colors(count_option, APPROVAL_COLORS),
                    on_select="rerun",
                    key="ai_pr_approvals_count",
                    alt=f"Merged develop PRs per {grouping.lower()} stacked by approval source",
                )
                selected_pr_period = _selected_period(pr_selection, count_option)

        with right_col.card(
            "Approval mix",
            icon=":material/donut_small:",
            caption="Share of merged PRs across the selected window.",
        ):
            mix_colors = [APPROVAL_COLORS.get(cat, "#8B8E97") for cat in mix_df["approval_category"]]
            donut_option = ec.pie_chart(
                mix_df,
                names="approval_category",
                values="prs",
                donut=True,
                value_format="%,d PRs",
                label="{b}: {d}%",
                colors=mix_colors,
            )
            st.echarts_chart(
                donut_option,
                alt="Breakdown of merged develop PRs by approval source",
            )

        with st.expander("Inspect merged PRs", icon=":material/list:", expanded=selected_pr_period is not None):
            table_prs = pr_view_df
            if selected_pr_period is not None:
                selected_ts = _selected_period_timestamp(selected_pr_period, grouping)
                table_prs = pr_view_df[pr_view_df["period"] == selected_ts]
                st.caption(_period_heading("Merged PRs", grouping, selected_ts.to_pydatetime()))

            chosen_pr_cats = st.pills(
                "Approval category",
                options=active_categories,
                default=[APPROVAL_AI_ONLY],
                selection_mode="multi",
                key="ai_pr_table_categories",
            )
            chosen_pr_cat_list = _as_str_list(chosen_pr_cats) or active_categories
            table_prs = table_prs[table_prs["approval_category"].isin(chosen_pr_cat_list)].sort_values(
                "merged_at", ascending=False
            )

            if table_prs.empty:
                st.info("No merged PRs match the selected approval filter.")
            else:
                pr_display = table_prs.head(200).copy()
                st.dataframe(
                    pr_display[
                        [
                            "merged_at",
                            "number",
                            "approval_category",
                            "title",
                            "author",
                            "merged_by",
                            "human_approvers",
                            "url",
                        ]
                    ],
                    column_config={
                        "merged_at": st.column_config.DatetimeColumn("Merged", format="MMM DD, YYYY HH:mm"),
                        "number": st.column_config.NumberColumn("PR", format="#%d"),
                        "approval_category": st.column_config.TextColumn("Approval"),
                        "title": st.column_config.TextColumn("Title", width="large"),
                        "author": st.column_config.TextColumn("Author"),
                        "merged_by": st.column_config.TextColumn("Merged by"),
                        "human_approvers": st.column_config.TextColumn("Human approvers"),
                        "url": st.column_config.LinkColumn("Link", display_text=":material/open_in_new:"),
                    },
                    hide_index=True,
                    width="stretch",
                    alt="Merged develop pull requests with approval classification, author, merger, and link",
                )
                if len(table_prs) > 200:
                    st.caption(f"Showing the 200 most recent of {len(table_prs):,} PRs in this selection.")

    render_pr_approvals_section()

# ---------------------------------------------------------------------------
# Section 2: AI workflows overview (all 10 workflows)
# ---------------------------------------------------------------------------
st.divider()
st.subheader("AI workflows overview", anchor="ai-workflows")

if filtered_runs.empty:
    st.info("No AI workflow runs match the selected filters.")
    st.stop()

# Category summary row (4 equal cards)
with st.container(horizontal=True):
    for category in WORKFLOW_CATEGORIES:
        cat_df = filtered_runs[filtered_runs["category"] == category]
        cat_rate = _success_rate(cat_df["outcome"]) if not cat_df.empty else None
        cat_sparkline = _sparkline(cat_df.groupby("created_date").size().sort_index(), sparkline_days, fill=0)
        st.metric(
            category,
            f"{len(cat_df):,}",
            delta=f"{cat_rate:.0f}% succeeded" if cat_rate is not None else "No runs in window",
            delta_color="off",
            border=True,
            height=METRIC_CARD_HEIGHT,
            chart_data=cat_sparkline,
            chart_type="line",
        )

# Per-workflow scorecard across all selected workflows
scorecard_rows: list[dict[str, Any]] = []
for spec in WORKFLOW_SPECS:
    if spec.label not in selected_workflows:
        continue
    wf_df = filtered_runs[filtered_runs["workflow"] == spec.label]
    wf_runtime = runtime_df[runtime_df["workflow"] == spec.label]
    wf_total = len(wf_df)
    wf_succeeded = int((wf_df["outcome"] == OUTCOME_SUCCEEDED).sum()) if wf_total else 0
    wf_failed = int((wf_df["outcome"] == OUTCOME_FAILED).sum()) if wf_total else 0
    wf_rate = _success_rate(wf_df["outcome"]) if wf_total else None
    wf_median = wf_runtime["duration_seconds"].median() if not wf_runtime.empty else None
    wf_avg = wf_runtime["duration_seconds"].mean() if not wf_runtime.empty else None
    wf_trend = _sparkline(wf_df.groupby("created_date").size().sort_index(), sparkline_days, fill=0) or []
    scorecard_rows.append(
        {
            "workflow": spec.label,
            "category": spec.category,
            "runs": wf_total,
            "succeeded": wf_succeeded,
            "failed": wf_failed,
            "success_rate": wf_rate,
            "median_runtime": _as_timedelta(wf_median),
            "avg_runtime": _as_timedelta(wf_avg),
            "trend": wf_trend,
            "trigger": spec.primary_trigger,
            "actions_url": WORKFLOW_ACTION_URLS[spec.label],
        }
    )

scorecard_df = pd.DataFrame(scorecard_rows).sort_values(["runs", "workflow"], ascending=[False, True])
scorecard_df["median_runtime"] = pd.to_timedelta(scorecard_df["median_runtime"])
scorecard_df["avg_runtime"] = pd.to_timedelta(scorecard_df["avg_runtime"])
st.dataframe(
    scorecard_df,
    column_config={
        "workflow": st.column_config.TextColumn("Workflow", pinned=True),
        "category": st.column_config.TextColumn("Category"),
        "runs": st.column_config.NumberColumn("Runs", format="%d"),
        "succeeded": st.column_config.NumberColumn("Succeeded", format="%d"),
        "failed": st.column_config.NumberColumn("Failed", format="%d"),
        "success_rate": st.column_config.ProgressColumn(
            "Success rate",
            min_value=0,
            max_value=100,
            format="%.0f%%",
        ),
        "median_runtime": st.column_config.NumberColumn("Median runtime", format="localized"),
        "avg_runtime": st.column_config.NumberColumn("Avg runtime", format="localized"),
        "trend": st.column_config.LineChartColumn(
            f"Runs ({len(sparkline_days)}d)",
            y_min=0,
        ),
        "trigger": st.column_config.TextColumn("Primary trigger"),
        "actions_url": st.column_config.LinkColumn("Actions", display_text=":material/open_in_new:"),
    },
    hide_index=True,
    width="stretch",
    alt="Scorecard of all selected AI workflows showing run counts, success rate, median and average runtimes, and trend",
)

# ---------------------------------------------------------------------------
# Section 3: Workflow trends & runtime diagnostics
# ---------------------------------------------------------------------------
st.subheader(f"Workflow trends by {grouping.lower()}", anchor="workflow-trends")

filtered_runs["period"] = _period_start(filtered_runs["created_at"], grouping)
completed_runs_df = filtered_runs[filtered_runs["outcome"].isin([OUTCOME_SUCCEEDED, OUTCOME_FAILED])]
runtime_df["period"] = _period_start(runtime_df["created_at"], grouping)

active_workflows_ordered = [wf for wf in WORKFLOW_LABELS if wf in set(filtered_runs["workflow"])]

workflow_counts = (
    filtered_runs.groupby(["period", "workflow"], as_index=False)
    .size()
    .rename(columns={"size": "runs"})
    .sort_values("period")
)
outcome_counts = (
    filtered_runs.groupby(["period", "outcome"], as_index=False)
    .size()
    .rename(columns={"size": "runs"})
    .sort_values("period")
)

if completed_runs_df.empty:
    success_rate_df = pd.DataFrame(columns=["period", "workflow", "success_rate"])
else:
    success_rate_df = (
        completed_runs_df.assign(is_success=completed_runs_df["outcome"] == OUTCOME_SUCCEEDED)
        .groupby(["period", "workflow"], as_index=False)
        .agg(total=("id", "count"), succeeded=("is_success", "sum"))
    )
    success_rate_df["success_rate"] = success_rate_df["succeeded"] / success_rate_df["total"] * 100

if runtime_df.empty:
    duration_by_period = pd.DataFrame(columns=["period", "workflow", "avg_minutes", "median_minutes"])
    duration_by_workflow = pd.DataFrame(columns=["workflow", "avg_minutes", "median_minutes", "runs"])
else:
    duration_by_period = runtime_df.groupby(["period", "workflow"], as_index=False).agg(
        avg_seconds=("duration_seconds", "mean"),
        median_seconds=("duration_seconds", "median"),
    )
    duration_by_period["avg_minutes"] = duration_by_period["avg_seconds"] / 60
    duration_by_period["median_minutes"] = duration_by_period["median_seconds"] / 60
    duration_by_workflow = runtime_df.groupby("workflow", as_index=False).agg(
        avg_seconds=("duration_seconds", "mean"),
        median_seconds=("duration_seconds", "median"),
        runs=("id", "count"),
    )
    duration_by_workflow["avg_minutes"] = duration_by_workflow["avg_seconds"] / 60
    duration_by_workflow["median_minutes"] = duration_by_workflow["median_seconds"] / 60


@st.fragment
def render_charts_and_recent_runs() -> None:
    chart_tab_workflow, chart_tab_outcome, chart_tab_rate, chart_tab_duration = st.tabs(
        ["By workflow", "By outcome", "Success rate", "Duration"]
    )

    selected_period_start: datetime | None = None

    with chart_tab_workflow:
        workflow_option = ec.cartesian_chart(
            workflow_counts,
            x="period",
            y="runs",
            color="workflow",
            kind="bar",
            stack=True,
            y_title="Runs",
            select="single",
            color_order=active_workflows_ordered,
            legend=True,
        )
        workflow_selection = st.echarts_chart(
            _with_series_colors(workflow_option, WORKFLOW_COLORS),
            on_select="rerun",
            key="ai_runs_by_workflow",
            alt=f"AI workflow runs per {grouping.lower()}, stacked by workflow",
        )
        st.caption(":material/web_traffic: Click a bar to inspect the runs in that period.")
        selected_period_start = _selected_period(workflow_selection, workflow_option)

    with chart_tab_outcome:
        outcome_option = ec.cartesian_chart(
            outcome_counts,
            x="period",
            y="runs",
            color="outcome",
            kind="bar",
            stack=True,
            y_title="Runs",
            select="single",
            color_order=list(OUTCOME_OPTIONS),
            legend=True,
        )
        outcome_selection = st.echarts_chart(
            _with_series_colors(outcome_option, OUTCOME_COLORS),
            on_select="rerun",
            key="ai_runs_by_outcome",
            alt=f"AI workflow runs per {grouping.lower()}, stacked by outcome",
        )
        st.caption(":material/web_traffic: Click a bar to inspect the runs in that period.")
        if selected_period_start is None:
            selected_period_start = _selected_period(outcome_selection, outcome_option)

    with chart_tab_rate:
        if success_rate_df.empty:
            st.info("No succeeded or failed runs in the selected filters.")
        else:
            rate_option = ec.cartesian_chart(
                success_rate_df,
                x="period",
                y="success_rate",
                color="workflow",
                y_title="Success rate (%)",
                value_format="%.1f%%",
                axis_label_format="{value}%",
                y_min=0,
                y_max=100,
                color_order=active_workflows_ordered,
                legend=True,
            )
            st.echarts_chart(
                _with_series_colors(rate_option, WORKFLOW_COLORS),
                alt=f"Success rate of AI workflow runs per {grouping.lower()}",
            )
            st.caption("Cancelled runs are excluded from the success rate.")

    with chart_tab_duration:
        if runtime_df.empty:
            st.info("No duration data for the selected filters.")
        else:
            duration_stat = st.segmented_control(
                "Runtime statistic",
                options=["Average", "Median"],
                default="Average",
                required=True,
                key="ai_runtime_statistic",
            )
            if duration_stat is None:
                duration_stat = "Average"
            duration_column = "avg_minutes" if duration_stat == "Average" else "median_minutes"
            duration_label = f"{duration_stat} duration (min)"
            cancelled_note = (
                "Cancelled runs are excluded."
                if ignore_cancelled
                else "Cancelled runs are included and are often shorter than completed runs."
            )
            st.caption(
                "Runtimes are measured from actual job start to completion via GitHub check runs "
                f"(ignoring later `updated_at` sweeps on historical runs). {cancelled_note}"
            )

            duration_option = ec.cartesian_chart(
                duration_by_period,
                x="period",
                y=duration_column,
                color="workflow",
                y_title=duration_label,
                value_format="%.1f min",
                y_min=0,
                color_order=active_workflows_ordered,
                legend=True,
            )
            st.echarts_chart(
                _with_series_colors(duration_option, WORKFLOW_COLORS),
                alt=f"{duration_stat} AI workflow runtime per {grouping.lower()}",
            )

            sorted_duration = duration_by_workflow.sort_values(duration_column, ascending=False).reset_index(drop=True)
            sorted_order = sorted_duration["workflow"].tolist()
            bar_height = max(280, 70 + 36 * len(sorted_order))

            dur_left, dur_right = st.columns(2)
            with dur_left:
                bar_option = ec.cartesian_chart(
                    sorted_duration,
                    x="workflow",
                    y=duration_column,
                    color="workflow",
                    kind="bar",
                    x_type="category",
                    horizontal=True,
                    stack=True,
                    title=f"{duration_stat} runtime by workflow",
                    y_title=duration_label,
                    value_format="%.1f min",
                    color_order=sorted_order,
                    legend=False,
                )
                bar_option["tooltip"]["trigger"] = "item"
                bar_option["dataset"]["source"] = bar_option["dataset"]["source"].sort_values(
                    "workflow", key=lambda col: col.map({name: idx for idx, name in enumerate(sorted_order)})
                )
                st.echarts_chart(
                    _with_series_colors(bar_option, WORKFLOW_COLORS),
                    height=bar_height,
                    alt=f"{duration_stat} runtime by AI workflow",
                )

            with dur_right:
                box_option = ec.boxplot_chart(
                    runtime_df,
                    x="workflow",
                    y="duration_minutes",
                    title="Runtime distribution",
                    y_title="Duration (min)",
                    value_format="%.1f min",
                    order=sorted_order,
                )
                box_option["xAxis"]["axisLabel"] = {"rotate": 25, "interval": 0}
                box_option.setdefault("grid", {})["bottom"] = 96
                st.echarts_chart(
                    box_option,
                    height=bar_height,
                    alt="Runtime distribution across AI workflows",
                )

    detail_df = filtered_runs
    if selected_period_start is not None:
        selected_ts = _selected_period_timestamp(selected_period_start, grouping)
        detail_df = filtered_runs[filtered_runs["period"] == selected_ts]
        st.markdown(f"##### {_period_heading('Runs', grouping, selected_ts.to_pydatetime())}")
    else:
        st.markdown("##### Recent runs")

    detail_view = detail_df.sort_values("created_at", ascending=False).head(200).copy()
    detail_view["Duration"] = pd.to_timedelta(
        detail_view["duration_seconds"].where(detail_view["duration_seconds"] >= 0).round(),
        unit="s",
    )
    detail_view["Started"] = detail_view["created_at"]

    st.dataframe(
        detail_view[
            [
                "Started",
                "workflow",
                "category",
                "outcome",
                "display_title",
                "trigger",
                "actor",
                "Duration",
                "target_url",
                "run_url",
            ]
        ],
        column_config={
            "Started": st.column_config.DatetimeColumn("Started", format="MMM DD, YYYY HH:mm"),
            "workflow": st.column_config.TextColumn("Workflow"),
            "category": st.column_config.TextColumn("Category"),
            "outcome": st.column_config.TextColumn("Outcome"),
            "display_title": st.column_config.TextColumn("Title", width="large"),
            "trigger": st.column_config.TextColumn("Trigger"),
            "actor": st.column_config.TextColumn("Triggered by"),
            "Duration": st.column_config.NumberColumn("Duration", format="localized"),
            "target_url": st.column_config.LinkColumn("PR", display_text="Open PR"),
            "run_url": st.column_config.LinkColumn("Run", display_text=":material/open_in_new:"),
        },
        hide_index=True,
        width="stretch",
        alt="Recent AI workflow runs with workflow name, category, outcome, trigger, actor, and duration",
    )

    if len(detail_df) > 200:
        st.caption(f"Showing the 200 most recent of {len(detail_df):,} runs in this selection.")


render_charts_and_recent_runs()
