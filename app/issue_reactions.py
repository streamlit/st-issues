from __future__ import annotations

import operator
import pathlib

import pandas as pd
import streamlit as st

from app.utils import echarts as ec
from app.utils.github_utils import get_all_github_issues
from app.utils.issue_formatting import get_issue_type, reactions_to_str
from app.utils.streamlit_date_input import normalize_date_range

DEFAULT_ISSUES_FOLDER = "issues"
PATH_OF_SCRIPT = pathlib.Path(__file__).parent.resolve()
PATH_TO_ISSUES = pathlib.Path(PATH_OF_SCRIPT).parent.joinpath(DEFAULT_ISSUES_FOLDER).resolve()

st.set_page_config(
    page_title="Issue reactions",
    page_icon=":material/add_reaction:",
)

title_row = st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center")
with title_row:
    st.title("Issue reactions", icon=":material/add_reaction:")
    if st.button(":material/refresh: Refresh Data", type="tertiary"):
        get_all_github_issues.clear()
st.caption("This page analyzes user reactions on Github issues (emoji reaction or comment).")


# Process the data
all_issues_df = pd.DataFrame([issue for issue in get_all_github_issues() if "pull_request" not in issue])


all_issues_df["closed_at"] = pd.to_datetime(all_issues_df["closed_at"])
all_issues_df["total_reactions"] = all_issues_df["reactions"].apply(operator.itemgetter("total_count"))

chart_container = st.container(gap=None)
row = chart_container.container(horizontal=True, horizontal_alignment="left", vertical_alignment="bottom")
title_container = row.container(gap=None)

with row.popover("Modify", width="content"):
    # Allow user to select time grouping
    time_grouping = st.selectbox("Group reactions by", options=["Day", "Week", "Month", "Year"], index=2)

    # Allow user to select date range
    date_range = st.date_input(
        "Select date range",
        value=(
            all_issues_df["closed_at"].min().date(),
            all_issues_df["closed_at"].max().date(),
        ),
        min_value=all_issues_df["closed_at"].min().date(),
        max_value=all_issues_df["closed_at"].max().date(),
    )

    # Filter who closed the issue:
    closed_by_filter = st.text_input("Closed by", key="closed_by", bind="query-params")

    # Streamlit can temporarily return partial tuples while a range is being edited.
    start_date, end_date = normalize_date_range(date_range)
    if start_date and end_date:
        df_filtered = all_issues_df[
            (all_issues_df["closed_at"].dt.date >= start_date) & (all_issues_df["closed_at"].dt.date <= end_date)
        ]
    else:
        df_filtered = all_issues_df

    if closed_by_filter:
        # Closed by contains a json string, we need to extract the name from it in the login
        df_filtered = df_filtered[
            df_filtered["closed_by"].apply(
                lambda x: closed_by_filter.lower() in x.get("login", "").lower() if x else False
            )
        ]

with title_container:
    st.markdown(
        f"##### Total Reactions on Closed Issues (Grouped by {time_grouping})",
    )
    st.caption(":material/web_traffic: Click on a bar to view the issues closed in that time period.")


# Group data based on selected time grouping
if time_grouping == "Day":
    df_grouped = df_filtered.groupby(df_filtered["closed_at"].dt.date)["total_reactions"].sum().reset_index()
elif time_grouping == "Week":
    df_grouped = df_filtered.groupby(df_filtered["closed_at"].dt.to_period("W"))["total_reactions"].sum().reset_index()
    df_grouped["closed_at"] = df_grouped["closed_at"].dt.start_time
elif time_grouping == "Month":
    df_grouped = df_filtered.groupby(df_filtered["closed_at"].dt.to_period("M"))["total_reactions"].sum().reset_index()
    df_grouped["closed_at"] = df_grouped["closed_at"].dt.start_time
else:  # Year
    df_grouped = df_filtered.groupby(df_filtered["closed_at"].dt.year)["total_reactions"].sum().reset_index()
    df_grouped["closed_at"] = pd.to_datetime(df_grouped["closed_at"], format="%Y")


reactions_option = ec.cartesian_chart(
    df_grouped,
    x="closed_at",
    y="total_reactions",
    kind="bar",
    x_title="Closed date",
    y_title="Total reactions",
    select="single",
    series_names={"total_reactions": "Total reactions"},
)


@st.fragment
def render_reactions_over_time_chart() -> None:
    event_data = st.echarts_chart(
        reactions_option,
        on_select="rerun",
        key="issue_reactions_over_time",
        alt=f"Total reactions on closed issues per {time_grouping.lower()}",
    )

    # Show issues for selected month when a bar is clicked
    reactions_source = reactions_option["dataset"]["source"]
    selected_rows = [row for row in ec.selected_rows(event_data) if row < len(reactions_source)]
    if selected_rows:
        selected_date = pd.to_datetime(reactions_source.iloc[selected_rows[0]]["closed_at"])

        # Filter issues based on time grouping
        if time_grouping == "Day":
            selected_issues = df_filtered[df_filtered["closed_at"].dt.date == selected_date.date()]
        elif time_grouping == "Week":
            # Convert to pandas Timestamp to handle timezone issues
            week_start = pd.Timestamp(selected_date)
            week_end = week_start + pd.Timedelta(days=6)

            # Convert datetime to date for comparison to avoid timezone issues
            selected_issues = df_filtered[
                (df_filtered["closed_at"].dt.date >= week_start.date())
                & (df_filtered["closed_at"].dt.date <= week_end.date())
            ]
        elif time_grouping == "Month":
            month_start = pd.to_datetime(selected_date)
            selected_issues = df_filtered[
                (df_filtered["closed_at"].dt.year == month_start.year)
                & (df_filtered["closed_at"].dt.month == month_start.month)
            ]
        else:  # Year
            selected_issues = df_filtered[df_filtered["closed_at"].dt.year == selected_date.year]

        # Create a dataframe with the required columns
        if not selected_issues.empty:
            issues_df = pd.DataFrame(
                {
                    "Title": selected_issues["title"],
                    "Reactions": selected_issues["total_reactions"],
                    "Type": selected_issues["labels"].apply(get_issue_type),
                    "Closed on": selected_issues["closed_at"].dt.date,
                    "Link": selected_issues["html_url"],
                }
            )

            # Sort by reactions in descending order
            issues_df = issues_df.sort_values("Reactions", ascending=False)

            # Create appropriate header based on time grouping
            if time_grouping == "Day":
                header_text = f"##### Issues closed on {selected_date.strftime('%B %d, %Y')}"
            elif time_grouping == "Week":
                week_end = pd.Timestamp(selected_date) + pd.Timedelta(days=6)
                header_text = f"##### Issues closed between {selected_date.strftime('%b %d')} and {week_end.strftime('%b %d, %Y')}"
            elif time_grouping == "Month":
                header_text = f"##### Issues closed in {selected_date.strftime('%B %Y')}"
            else:  # Year
                header_text = f"##### Issues closed in {selected_date.strftime('%Y')}"

            st.markdown(header_text)
            st.dataframe(
                issues_df,
                column_config={
                    "Title": st.column_config.TextColumn(
                        width="large",
                    ),
                    "Link": st.column_config.LinkColumn(
                        display_text="issues/([0-9]+)",
                    ),
                    "Type": st.column_config.ListColumn(),
                },
                hide_index=True,
                alt="Issues closed during the selected time period",
            )
        else:
            st.info(f"No issues found for the selected {time_grouping.lower()}.")


with chart_container:
    render_reactions_over_time_chart()

# Create the bar chart
col1, col2, col3 = st.columns(3)

with col1:
    st.metric("Total issues", len(df_filtered))
with col2:
    st.metric("Total reactions", df_filtered["total_reactions"].sum())
with col3:
    st.metric(
        "Average reactions per issue",
        f"{df_filtered['total_reactions'].mean():.2f}",
    )

st.divider()


# Process data for feature labels
# Only use issues with state "open"
open_issues_df = all_issues_df[all_issues_df["state"] == "open"]
feature_labels = open_issues_df[
    open_issues_df["labels"].apply(lambda x: any(label["name"].startswith("feature:") for label in x))
]
label_reactions: list[dict[str, object]] = []

for labels, total_reactions in zip(feature_labels["labels"], feature_labels["total_reactions"], strict=True):
    label_reactions.extend(
        {"label": label["name"], "reactions": total_reactions}
        for label in labels
        if label["name"].startswith("feature:")
    )

label_df = pd.DataFrame(label_reactions)

# Get the number of unique labels:
unique_labels = len(label_df["label"].unique())


@st.fragment
def render_feature_label_reactions() -> None:
    label_chart_container = st.container(gap=None)
    label_row = label_chart_container.container(
        horizontal=True, horizontal_alignment="left", vertical_alignment="bottom"
    )
    label_title_container = label_row.container(gap=None)

    with label_row.popover("Modify", width="content"):
        top_x = st.slider("Show top", min_value=1, max_value=unique_labels, value=15, key="feature_labels_top_x")

    with label_title_container:
        st.markdown(f"##### Top {top_x} Feature Labels by Reactions")
        st.caption(":material/web_traffic: Click on a bar to view all open issues with that label.")

    top_labels = label_df.groupby("label")["reactions"].sum().nlargest(top_x).reset_index()
    labels_option = ec.cartesian_chart(
        top_labels,
        x="label",
        y="reactions",
        kind="bar",
        x_type="category",
        x_title="Feature label",
        y_title="Total reactions",
        select="single",
        series_names={"reactions": "Total reactions"},
    )
    labels_option["xAxis"]["axisLabel"] = {"rotate": 45, "interval": 0}

    # Display the chart
    feature_event_data = label_chart_container.echarts_chart(
        labels_option,
        on_select="rerun",
        key="feature_label_reactions",
        alt=f"Top {top_x} feature labels by total reactions on open issues",
    )

    # Show issues for selected feature label when a bar is clicked
    labels_source = labels_option["dataset"]["source"]
    selected_label_rows = [row for row in ec.selected_rows(feature_event_data) if row < len(labels_source)]
    if selected_label_rows:
        selected_label = labels_source.iloc[selected_label_rows[0]]["label"]

        # Filter issues with the selected feature label
        selected_feature_issues = open_issues_df[
            open_issues_df["labels"].apply(lambda x: any(label["name"] == selected_label for label in x))
        ]

        # Create a dataframe with the required columns
        if not selected_feature_issues.empty:
            feature_issues_df = pd.DataFrame(
                {
                    "Title": selected_feature_issues["title"],
                    "Reactions": selected_feature_issues["total_reactions"],
                    "Type": selected_feature_issues["labels"].apply(get_issue_type),
                    "Created on": pd.to_datetime(selected_feature_issues["created_at"]).dt.date,
                    "Link": selected_feature_issues["html_url"],
                }
            )

            # Sort by reactions in descending order
            feature_issues_df = feature_issues_df.sort_values("Reactions", ascending=False)

            st.markdown(f"##### Issues with label: {selected_label}")
            st.dataframe(
                feature_issues_df,
                column_config={
                    "Title": st.column_config.TextColumn(
                        width="large",
                    ),
                    "Link": st.column_config.LinkColumn(
                        display_text="issues/([0-9]+)",
                    ),
                    "Type": st.column_config.ListColumn(),
                },
                hide_index=True,
                alt=f"Open issues labeled {selected_label} sorted by reactions",
            )
        else:
            st.info("No issues found with the selected feature label.")


render_feature_label_reactions()

st.divider()

# Closers who closed issues with the most reactions
closers_df = df_filtered.copy()
closers_df["closed_by_login"] = closers_df["closed_by"].apply(
    lambda x: x.get("login", "") if isinstance(x, dict) else ""
)
# Remove entries without a valid closer
closers_df = closers_df[closers_df["closed_by_login"] != ""]


@st.fragment
def render_top_closers() -> None:
    closers_container = st.container(gap=None)
    closers_row = closers_container.container(horizontal=True, horizontal_alignment="left", vertical_alignment="bottom")
    closers_title_container = closers_row.container(gap=None)

    filtered_closers_df = closers_df

    if filtered_closers_df.empty:
        with closers_title_container:
            st.markdown("##### Closers by Reactions on Closed Issues")
            st.caption(":material/person: No issues found for the current filters and closer selection.")
    else:
        closers_stats = (
            filtered_closers_df.groupby("closed_by_login")
            .agg(
                total_reactions=("total_reactions", "sum"),
                issues_closed=("total_reactions", "count"),
            )
            .reset_index()
            .rename(
                columns={
                    "closed_by_login": "Closer",
                    "total_reactions": "Total reactions",
                    "issues_closed": "Issues closed",
                }
            )
        )
        closers_stats["Average reactions per issue"] = closers_stats["Total reactions"] / closers_stats["Issues closed"]
        closers_stats = closers_stats.sort_values("Total reactions", ascending=False).reset_index(drop=True)

        unique_closers = len(closers_stats)

        # Now render the top-k slider inside the same popover location
        with closers_row.popover("Modify", width="content"):
            top_k = st.slider(
                "Show top",
                min_value=1,
                max_value=unique_closers,
                value=min(15, unique_closers),
                key="closers_top_k",
            )

        with closers_title_container:
            st.markdown(f"##### Top {top_k} Closers by Reactions on Closed Issues")
            st.caption(
                ":material/person: Sorted by total reactions on issues they closed within the selected date range."
            )

        selection = st.dataframe(
            closers_stats.head(top_k),
            column_config={
                "Closer": st.column_config.LinkColumn(display_text="github.com/([^/]+)"),
                "Total reactions": st.column_config.NumberColumn(),
                "Issues closed": st.column_config.NumberColumn(),
                "Average reactions per issue": st.column_config.NumberColumn(format="%.2f"),
            },
            hide_index=True,
            on_select="rerun",
            selection_mode="single-row",
            key="issue_reactions_top_closers",
            alt="Top issue closers ranked by total reactions on closed issues",
        )

        if selection["selection"]["rows"]:
            selected_index = selection["selection"]["rows"][0]
            selected_closer = closers_stats.iloc[selected_index]["Closer"]

            # Filter issues closed by the selected user
            # We need to go back to the filtered_closers_df which has the raw data
            closer_issues = filtered_closers_df[filtered_closers_df["closed_by_login"] == selected_closer].copy()

            if not closer_issues.empty:
                st.divider()
                st.markdown(f"##### Issues closed by {selected_closer}")

                # Prepare the detailed dataframe
                detailed_df = pd.DataFrame(
                    {
                        "Title": closer_issues["title"],
                        "Reactions": closer_issues["total_reactions"],
                        "Type": closer_issues["labels"].apply(get_issue_type),
                        "Closed on": closer_issues["closed_at"].dt.date,
                        "Link": closer_issues["html_url"],
                        "Comments": closer_issues["comments"],
                        "Reaction Types": closer_issues["reactions"].apply(reactions_to_str),
                    }
                )

                # Sort by date
                detailed_df = detailed_df.sort_values("Closed on", ascending=False)

                st.dataframe(
                    detailed_df,
                    column_config={
                        "Title": st.column_config.TextColumn(width="large"),
                        "Link": st.column_config.LinkColumn(display_text="Open Issue"),
                        "Type": st.column_config.ListColumn(),
                        "Closed on": st.column_config.DateColumn(format="MMM DD, YYYY"),
                        "Reactions": st.column_config.NumberColumn(format="%d 🫶", help="Total number of reactions"),
                        "Comments": st.column_config.NumberColumn(format="%d 💬"),
                    },
                    hide_index=True,
                    alt=f"Issues closed by {selected_closer}",
                )


render_top_closers()
