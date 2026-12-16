import operator
import re
import subprocess  # ruff:ignore[suspicious-subprocess-import]
import tempfile
from datetime import date
from typing import Any

import pandas as pd
import streamlit as st
from streamlit.typing import EChartsState

from app.utils import echarts as ec
from app.utils.github_graphql_utils import fetch_merged_pr_metrics
from app.utils.github_utils import (
    ACTIVE_STREAMLIT_TEAM_MEMBERS,
    GITHUB_ACCOUNT_ALIASES,
    STREAMLIT_TEAM_MEMBERS,
    get_all_github_issues,
    get_count_issues_commented_by_user,
)
from app.utils.issue_formatting import get_issue_type, labels_to_type_emoji, reactions_to_str

# Define the repo URL
GITHUB_REPO = "streamlit/streamlit"

st.set_page_config(page_title="GitHub stats", page_icon=":material/bar_chart:", layout="wide")


LOC_COLORS = {"Additions": "#28a745", "Deletions": "#dc3545"}

# Minimum merged PRs per month for a contributor to count as active.
MIN_MONTHLY_PRS_FOR_ACTIVE = 5
ACTIVE_CORE_CONTRIBUTOR_HELP = (
    "An active core contributor is a Streamlit team member who has merged at least "
    f"{MIN_MONTHLY_PRS_FOR_ACTIVE} PRs in a given month."
)


def get_issue_emoji(labels: list) -> str:
    return labels_to_type_emoji([label["name"] for label in labels])


def canonical_login(login: str) -> str:
    """Return the primary account for logins that belong to the same person."""
    return GITHUB_ACCOUNT_ALIASES.get(login, login)


def login_aliases(login: str) -> tuple[str, ...]:
    return tuple(alias for alias, primary in GITHUB_ACCOUNT_ALIASES.items() if primary == login)


def search_qualifiers(qualifier: str, login: str) -> str:
    """Build a URL-encoded GitHub search fragment matching any account of the person.

    Repeated user qualifiers are combined with OR by GitHub search.
    """
    return "+".join(f"{qualifier}%3A{account}" for account in (login, *login_aliases(login)))


def get_selected_row(event: EChartsState, option: dict[str, Any]) -> pd.Series | None:
    """Return the dataset row of the first selected point, if it still exists."""
    source = option["dataset"]["source"]
    rows = [row for row in ec.selected_rows(event) if row < len(source)]
    return source.iloc[rows[0]] if rows else None


def loc_changes_option(df: pd.DataFrame, *, title: str) -> dict[str, Any]:
    option = ec.cartesian_chart(df, x="Date", y=list(LOC_COLORS), kind="bar", stack=True, title=title)
    for series in option["series"]:
        series["itemStyle"] = {"color": LOC_COLORS[series["name"]]}
    return option


@st.cache_data(
    ttl=60 * 60 * 24,
    show_spinner="Cloning and analyzing repository...",
    refresh_mode="background",
)  # cache for 24 hours
def get_git_fame_stats() -> dict:
    # Use a temporary directory
    with tempfile.TemporaryDirectory() as temp_dir:
        # Clone the repository
        subprocess.run(  # ruff:ignore[subprocess-without-shell-equals-true]
            ["git", "clone", "https://github.com/" + GITHUB_REPO, temp_dir],  # ruff:ignore[start-process-with-partial-path]
            check=True,
            capture_output=True,
        )

        import gitfame._gitfame

        # Run git-fame
        # churn=gitfame._gitfame.CHURN_SLOC is needed to calculate surviving LOC
        stats = gitfame._gitfame._get_auth_stats(
            temp_dir,
            include_files=re.compile(r".*"),
            exclude_files=re.compile(r".*yarn\.lock|.*uv\.lock|NOTICES"),
            churn=gitfame._gitfame.CHURN_SLOC,
            show={"name", "email"},
        )

    return stats


@st.cache_data(
    ttl=60 * 60 * 72,
    max_entries=32,
    show_spinner="Fetching PR metrics (this may take a couple of minutes)...",
    refresh_mode="background",
)
def fetch_pr_metrics(merged_since: date, merged_until: date | None = None) -> pd.DataFrame:
    return fetch_merged_pr_metrics(merged_since=merged_since, merged_until=merged_until)


@st.fragment(parallel=True)
def _render_issue_closers_by_reactions_body(since_input: date, effective_until: date, period_label: str) -> None:
    # Process the data
    all_issues_df = pd.DataFrame([issue for issue in get_all_github_issues() if "pull_request" not in issue])

    all_issues_df["closed_at"] = pd.to_datetime(all_issues_df["closed_at"])
    all_issues_df["created_at"] = pd.to_datetime(all_issues_df["created_at"])

    all_issues_df["total_reactions"] = all_issues_df["reactions"].apply(operator.itemgetter("total_count"))

    # Closers who closed issues with the most reactions
    closers_df = all_issues_df.copy()
    closers_df = closers_df[
        (closers_df["closed_at"].dt.date >= since_input) & (closers_df["closed_at"].dt.date <= effective_until)
    ]

    closers_df["closed_by_login"] = closers_df["closed_by"].apply(
        lambda x: canonical_login(x.get("login", "")) if isinstance(x, dict) else ""
    )
    # Remove entries without a valid closer
    closers_df = closers_df[closers_df["closed_by_login"] != ""]

    # Calculate issue types
    closers_df["is_bug"] = closers_df["labels"].apply(lambda x: 1 if any(lbl["name"] == "type:bug" for lbl in x) else 0)
    closers_df["is_enhancement"] = closers_df["labels"].apply(
        lambda x: 1 if any(lbl["name"] == "type:enhancement" for lbl in x) else 0
    )
    closers_df["is_other"] = closers_df["labels"].apply(
        lambda x: 1 if not any(lbl["name"] in {"type:bug", "type:enhancement"} for lbl in x) else 0
    )

    closers_container = st.container(gap=None)
    row = closers_container.container(horizontal=True)
    title_container = row.container()

    filtered_closers_df = closers_df

    if filtered_closers_df.empty:
        with title_container:
            st.caption(":material/person: No issues found for the current filters and closer selection.")
    else:
        closers_stats = (
            filtered_closers_df.groupby("closed_by_login")
            .agg(
                total_reactions=("total_reactions", "sum"),
                issues_closed=("total_reactions", "count"),
                bugs_closed=("is_bug", "sum"),
                enhancements_closed=("is_enhancement", "sum"),
                others_closed=("is_other", "sum"),
            )
            .reset_index()
            .rename(
                columns={
                    "closed_by_login": "Closer",
                    "total_reactions": "Total reactions",
                    "issues_closed": "Issues closed",
                    "bugs_closed": "Bugs closed",
                    "enhancements_closed": "Enhancements closed",
                    "others_closed": "Others closed",
                }
            )
        )

        # Calculate percentage of total reactions
        total_closed_reactions = closers_stats["Total reactions"].sum()
        closers_stats["pct_total_reactions"] = (
            closers_stats["Total reactions"] / total_closed_reactions * 100 if total_closed_reactions > 0 else 0
        )

        closers_stats["Average reactions per issue"] = closers_stats["Total reactions"] / closers_stats["Issues closed"]
        closers_stats = closers_stats.sort_values("Total reactions", ascending=False).reset_index(drop=True)

        # Transform Closer to URL
        closers_stats["Closer"] = closers_stats["Closer"].apply(lambda x: f"https://github.com/{x}")

        with title_container:
            st.caption(
                f"GitHub users sorted by total reactions on issues they closed - via pull request or manual closing - {period_label}. "
                f"Total closed reactions: **{closers_stats['Total reactions'].sum()}**. Total closed issues: **{closers_stats['Issues closed'].sum()}**. "
                f"Total closed bugs: **{closers_stats['Bugs closed'].sum()}**. Total closed enhancements: **{closers_stats['Enhancements closed'].sum()}**. "
            )

        selection = st.dataframe(
            closers_stats,
            column_config={
                "Closer": st.column_config.LinkColumn(display_text="github.com/([^/]+)"),
                "Total reactions": st.column_config.NumberColumn(),
                "pct_total_reactions": st.column_config.NumberColumn("% of Total", format="%.1f%%"),
                "Issues closed": st.column_config.NumberColumn(),
                "Bugs": st.column_config.NumberColumn(),
                "Enhancements": st.column_config.NumberColumn(),
                "Others": st.column_config.NumberColumn(),
                "Average reactions per issue": st.column_config.NumberColumn(format="%.2f"),
            },
            column_order=[
                "Closer",
                "Total reactions",
                "pct_total_reactions",
                "Issues closed",
                "Bugs",
                "Enhancements",
                "Others",
                "Average reactions per issue",
            ],
            hide_index=True,
            on_select="rerun",
            selection_mode="single-row",
            key="github_stats_issue_closers",
            alt="GitHub users ranked by total reactions on issues they closed",
        )

        if selection["selection"]["rows"]:
            selected_index = selection["selection"]["rows"][0]
            selected_closer_url = closers_stats.iloc[selected_index]["Closer"]
            selected_closer = selected_closer_url.split("/")[-1]

            # Filter issues closed by the selected user
            # We need to go back to the filtered_closers_df which has the raw data
            closer_issues = filtered_closers_df[filtered_closers_df["closed_by_login"] == selected_closer].copy()

            if not closer_issues.empty:
                issues_container = st.container(gap=None)
                issues_row = issues_container.container(horizontal=True)
                issues_title_container = issues_row.container()

                with issues_row.popover("Modify", width="content"):
                    min_reactions = st.number_input("Minimum reactions", min_value=0, value=0, step=1)

                if min_reactions > 0:
                    closer_issues = closer_issues[closer_issues["total_reactions"] >= min_reactions]

                with issues_title_container:
                    st.markdown(f"##### Issues closed by {selected_closer}")

                # Prepare the detailed dataframe
                detailed_df = pd.DataFrame(
                    {
                        "Title": closer_issues.apply(
                            lambda x: f"{get_issue_emoji(x['labels'])} {x['title']}",
                            axis=1,
                        ),
                        "Reactions": closer_issues["total_reactions"],
                        "Closed on": closer_issues["closed_at"].dt.date,
                        "Link": closer_issues["html_url"],
                        "Comments": closer_issues["comments"],
                        "Reaction Types": closer_issues["reactions"].apply(reactions_to_str),
                        "Type": closer_issues["labels"].apply(get_issue_type),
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
                    alt=f"Issues closed by {selected_closer} in the selected period",
                )


def render_issue_closers_by_reactions(since_input: date, effective_until: date, period_label: str) -> None:
    st.markdown("#### :material/thumbs_up_double: Issue Closers by Reactions")
    with st.skeleton(height=440):
        _render_issue_closers_by_reactions_body(since_input, effective_until, period_label)


@st.fragment(parallel=True)
def _render_issue_authors_body(since_input: date, effective_until: date, period_label: str) -> None:
    # Calculate top issue authors
    all_issues_df = pd.DataFrame([issue for issue in get_all_github_issues() if "pull_request" not in issue])
    all_issues_df["created_at"] = pd.to_datetime(all_issues_df["created_at"])

    authors_df = all_issues_df.copy()
    authors_df["author"] = authors_df["user"].apply(
        lambda x: canonical_login(x.get("login", "")) if isinstance(x, dict) else ""
    )
    authors_df = authors_df[authors_df["author"] != ""]

    authors_df = authors_df[
        (authors_df["created_at"].dt.date >= since_input) & (authors_df["created_at"].dt.date <= effective_until)
    ]

    st.caption(
        f"GitHub users who created the most issues on `streamlit/streamlit` {period_label}. "
        f"Total issues created: **{len(authors_df)}**."
    )

    if not authors_df.empty:
        author_counts = (
            authors_df.groupby("author")
            .size()
            .reset_index(name="Issue Count")
            .sort_values("Issue Count", ascending=False)
            .reset_index(drop=True)
        )

        # Calculate percentage of total
        total_issues = author_counts["Issue Count"].sum()
        author_counts["% of Total"] = author_counts["Issue Count"] / total_issues * 100

        # Add links
        author_counts["Show Issues"] = author_counts["author"].apply(
            lambda x: f"https://github.com/streamlit/streamlit/issues?q=is%3Aissue+{search_qualifiers('author', x)}"
        )
        author_counts["author"] = author_counts["author"].apply(lambda x: f"https://github.com/{x}")

        st.dataframe(
            author_counts,
            column_config={
                "author": st.column_config.LinkColumn(display_text="github.com/([^/]+)"),
                "Issue Count": st.column_config.NumberColumn(format="%d 📝"),
                "% of Total": st.column_config.NumberColumn(format="%.1f%%"),
                "Show Issues": st.column_config.LinkColumn(display_text=":material/open_in_new:"),
            },
            hide_index=True,
            column_order=["author", "Issue Count", "% of Total", "Show Issues"],
            alt="GitHub users ranked by number of issues authored",
        )
    else:
        st.info("No issue authors found.")


def render_issue_authors(since_input: date, effective_until: date, period_label: str) -> None:
    st.markdown("#### :material/contract_edit: Issue Authors")
    with st.skeleton(height=300):
        _render_issue_authors_body(since_input, effective_until, period_label)


@st.fragment(parallel=True)
def _render_issue_commenters_body() -> None:
    # Fetch data for all team members
    comment_counts = []
    for member in ACTIVE_STREAMLIT_TEAM_MEMBERS:
        if member in GITHUB_ACCOUNT_ALIASES:
            continue
        count = get_count_issues_commented_by_user(member, login_aliases(member))
        if count > 0:
            comment_counts.append({"User": member, "Issues Commented On": count})

    # Create DataFrame
    commenters_df = pd.DataFrame(comment_counts)
    commenters_df["Show Issues"] = commenters_df["User"].apply(
        lambda x: f"https://github.com/streamlit/streamlit/issues?q=is%3Aissue+{search_qualifiers('commenter', x)}"
    )
    commenters_df["User"] = commenters_df["User"].apply(lambda x: f"https://github.com/{x}")

    if not commenters_df.empty:
        commenters_df = commenters_df.sort_values("Issues Commented On", ascending=False).reset_index(drop=True)
        st.dataframe(
            commenters_df,
            column_config={
                "User": st.column_config.LinkColumn(display_text="github.com/([^/]+)"),
                "Issues Commented On": st.column_config.NumberColumn(format="%d 💬"),
                "Show Issues": st.column_config.LinkColumn(display_text=":material/open_in_new:"),
            },
            hide_index=True,
            alt="Streamlit team members ranked by unique GitHub issues commented on",
        )
    else:
        st.info("No data found for team members.")


def render_issue_commenters() -> None:
    st.markdown("#### :material/comment: Issue Commenters")
    st.caption(
        "The number of unique [GitHub issues](https://github.com/streamlit/streamlit/issues) commented on by Streamlit team members."
    )
    with st.skeleton(height=260):
        _render_issue_commenters_body()


@st.fragment(parallel=True)
def _render_surviving_lines_of_code_body() -> None:
    stats = get_git_fame_stats()

    # Process stats into a DataFrame
    # stats is a dict where keys are authors and values are dicts with 'loc', 'commits', 'files'
    data = []
    total_loc = 0
    total_commits = 0
    total_files = 0

    # First pass to calculate totals
    for metrics in stats.values():
        total_loc += metrics.get("loc", 0)
        total_commits += metrics.get("commits", 0)
        total_files += len(metrics.get("files", []))

    for author_key, metrics in stats.items():
        # author_key is "Name <Email>"
        match = re.match(r"(.*) <(.*)>", author_key)
        name = match.group(1) if match else author_key

        loc = metrics.get("loc", 0)
        commits = metrics.get("commits", 0)
        files = len(metrics.get("files", []))

        loc_pct = (loc / total_loc * 100) if total_loc > 0 else 0
        commits_pct = (commits / total_commits * 100) if total_commits > 0 else 0
        files_pct = (files / total_files * 100) if total_files > 0 else 0

        data.append(
            {
                "User": name,
                "Surviving LOC": loc,
                "Surviving LOC %": round(loc_pct, 1),
                "Commits to Main": commits,
                "Commits to Main %": round(commits_pct, 1),
                "Touched Files": files,
                "Touched Files %": round(files_pct, 1),
            }
        )

    df = pd.DataFrame(data)
    if not df.empty:
        st.caption(
            "Surviving lines of code (LOC) measures the number of lines of code currently present "
            "in the [codebase](https://github.com/streamlit/streamlit) that were authored by each user. "
            "This is calculated by [git-fame](https://github.com/casperdcl/git-fame). "
            f"Total LOC: **{total_loc}**; Total Commits: **{total_commits}**."
        )
        df = df.sort_values(by="Surviving LOC", ascending=False).reset_index(drop=True)
        st.dataframe(
            df,
            width="stretch",
            column_config={
                "Surviving LOC %": st.column_config.NumberColumn(format="%.1f%%"),
                "Commits to Main %": st.column_config.NumberColumn(format="%.1f%%"),
                "Touched Files %": st.column_config.NumberColumn(format="%.1f%%"),
            },
            hide_index=True,
            alt="Surviving lines of code, commits, and touched files per author from git-fame",
        )
    else:
        st.warning("No data found.")


def render_surviving_lines_of_code() -> None:
    st.markdown("#### :material/donut_small: Surviving Lines of Code")
    with st.skeleton(height=400):
        _render_surviving_lines_of_code_body()


title_row = st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center")
with title_row:
    st.title("GitHub stats", icon=":material/bar_chart:")
    if st.button(":material/refresh: Refresh Data", type="tertiary"):
        get_git_fame_stats.clear()
        fetch_pr_metrics.clear()
        fetch_merged_pr_metrics.clear()
        get_all_github_issues.clear()
        get_count_issues_commented_by_user.clear()

st.caption("GitHub-based metrics aggregated from issue and pull request data.")

contribution_metrics = st.query_params.get("contribution", None)
selected_metrics = st.segmented_control(
    "Metric Collection",
    options=["Team Productivity Metrics", "Contribution Metrics"],
    label_visibility="collapsed",
    width="stretch",
    default="Team Productivity Metrics" if not contribution_metrics else "Contribution Metrics",
)

with st.sidebar:
    today = date.today()

    # Get since date from query params, default to 2022-04-01
    since_param = st.query_params.get("since", None)
    if since_param:
        try:
            default_since = date.fromisoformat(since_param)
        except ValueError:
            default_since = date.fromisoformat("2022-04-01")
    else:
        default_since = date.fromisoformat("2022-04-01")

    # Get until date from query params. When omitted, the range has no upper
    # bound and the input is left empty (optional).
    until_param = st.query_params.get("until", None)
    default_until: date | None = None
    if until_param:
        try:
            default_until = date.fromisoformat(until_param)
        except ValueError:
            default_until = None

    # Clamp the range so the "Until" date is never before the "Since" date.
    if default_until is not None:
        default_until = min(max(default_until, default_since), today)

    since_input = st.date_input(
        "Since",
        value=default_since,
        max_value=today,
        help="Include PRs and issues on or after this date.",
    )
    until_input = st.date_input(
        "Until",
        value=default_until,
        min_value=since_input,
        max_value=today,
        help="Include PRs and issues on or before this date. Optional - leave empty for no upper bound.",
    )

    # Allow configuring the bot PR toggle via the `exclude_bots` query param
    # (e.g. `?exclude_bots=false`). Defaults to excluding bot PRs.
    exclude_bots_param = st.query_params.get("exclude_bots", None)
    default_exclude_bots = (
        str(exclude_bots_param).strip().lower() in {"true", "1", "yes", "on"}
        if exclude_bots_param is not None
        else True
    )
    exclude_bot_prs = st.toggle("Exclude Bot PRs", value=default_exclude_bots)

# Effective upper bound used for filtering; today acts as a no-op bound when no
# explicit "Until" date is selected.
effective_until = until_input if until_input is not None else today

# Human-readable description of the selected time range, used in captions.
if until_input is not None:
    period_label = f"between {since_input.strftime('%Y/%m/%d')} and {until_input.strftime('%Y/%m/%d')}"
else:
    period_label = f"since {since_input.strftime('%Y/%m/%d')}"

# GitHub search query fragment for the selected merged-date range.
merged_query_suffix = f"merged%3A>={since_input.strftime('%Y-%m-%d')}"
if until_input is not None:
    merged_query_suffix += f"+merged%3A<={until_input.strftime('%Y-%m-%d')}"


try:
    merged_prs_df = fetch_pr_metrics(
        merged_since=since_input,
        merged_until=until_input,
    )
except Exception as ex:
    # The GitHub GraphQL API can occasionally fail transiently (e.g. non-JSON
    # responses, timeouts, or rate limiting). Show a friendly error and let the
    # user retry instead of crashing the whole app with a traceback.
    fetch_pr_metrics.clear()
    fetch_merged_pr_metrics.clear()
    st.error(
        "Failed to load PR metrics from the GitHub API. This is usually a "
        "temporary issue - please try refreshing.\n\n"
        f"Details: `{ex}`"
    )
    if st.button(":material/refresh: Retry"):
        st.rerun()
    st.stop()

if exclude_bot_prs and not merged_prs_df.empty:
    merged_prs_df = merged_prs_df[~merged_prs_df["from_bot"].fillna(False).astype(bool)]

if not merged_prs_df.empty:
    merged_prs_df = merged_prs_df.assign(
        author=merged_prs_df["author"].map(canonical_login),
        reviewers=merged_prs_df["reviewers"].apply(
            lambda reviewers: sorted({canonical_login(reviewer) for reviewer in reviewers})
        ),
    )

if selected_metrics == "Contribution Metrics":
    st.markdown("#### :material/merge: Merged PRs by Authors")

    st.caption(
        f"GitHub users who have authored the most merged pull requests on `streamlit/streamlit` merged into `develop` {period_label}. "
        f"Total merged PRs: **{len(merged_prs_df)}.**"
    )

    if not merged_prs_df.empty:
        # Calculate feature and bugfix flags
        merged_prs_df["is_feature"] = merged_prs_df["labels"].apply(
            lambda labels: 1 if "change:feature" in labels and "impact:users" in labels else 0
        )
        merged_prs_df["is_bugfix"] = merged_prs_df["labels"].apply(
            lambda labels: 1 if "change:bugfix" in labels and "impact:users" in labels else 0
        )

        # Group by author and calculate stats
        author_stats = (
            merged_prs_df.groupby("author")
            .agg(
                prs_merged=("pr_number", "count"),
                total_loc_changes=("loc_changes", "sum"),
                total_additions=("additions", "sum"),
                total_deletions=("deletions", "sum"),
                merged_features=("is_feature", "sum"),
                merged_bugfixes=("is_bugfix", "sum"),
            )
            .reset_index()
            .sort_values("prs_merged", ascending=False)
            .reset_index(drop=True)
        )

        # Calculate totals for percentages
        total_prs = len(merged_prs_df)
        total_features = merged_prs_df["is_feature"].sum()
        total_bugfixes = merged_prs_df["is_bugfix"].sum()
        total_loc = merged_prs_df["loc_changes"].sum()

        author_stats["pct_total_prs"] = author_stats["prs_merged"] / total_prs * 100
        author_stats["pct_total_features"] = (
            author_stats["merged_features"] / total_features * 100 if total_features > 0 else 0
        )
        author_stats["pct_total_bugfixes"] = (
            author_stats["merged_bugfixes"] / total_bugfixes * 100 if total_bugfixes > 0 else 0
        )
        author_stats["pct_total_loc"] = author_stats["total_loc_changes"] / total_loc * 100 if total_loc > 0 else 0

        # Add links
        author_stats["Show PRs"] = author_stats["author"].apply(
            lambda x: (
                f"https://github.com/streamlit/streamlit/pulls?q=is%3Apr+is%3Amerged+{search_qualifiers('author', x)}+{merged_query_suffix}"
            )
        )
        author_stats["author"] = author_stats["author"].apply(lambda x: f"https://github.com/{x}")

        st.dataframe(
            author_stats.head(20),
            column_config={
                "author": st.column_config.LinkColumn("Author", display_text="github.com/([^/]+)"),
                "prs_merged": st.column_config.NumberColumn("Merged PRs"),
                "pct_total_prs": st.column_config.NumberColumn("% of Total", format="%.1f%%"),
                "merged_features": st.column_config.NumberColumn("Feature PRs"),
                "pct_total_features": st.column_config.NumberColumn("% of Features", format="%.1f%%"),
                "merged_bugfixes": st.column_config.NumberColumn("Bugfix PRs"),
                "pct_total_bugfixes": st.column_config.NumberColumn("% of Bugfixes", format="%.1f%%"),
                "total_loc_changes": st.column_config.NumberColumn("LOC Changed"),
                "pct_total_loc": st.column_config.NumberColumn("% of LOC Changed", format="%.1f%%"),
                "total_additions": st.column_config.NumberColumn("LOC Additions"),
                "total_deletions": st.column_config.NumberColumn("LOC Deletions"),
                "Show PRs": st.column_config.LinkColumn(display_text=":material/open_in_new:"),
            },
            hide_index=True,
            column_order=[
                "author",
                "prs_merged",
                "pct_total_prs",
                "merged_features",
                "pct_total_features",
                "merged_bugfixes",
                "pct_total_bugfixes",
                "total_loc_changes",
                "pct_total_loc",
                "total_additions",
                "total_deletions",
                "Show PRs",
            ],
            alt="Top 20 pull request authors ranked by merged PRs and lines of code changed",
        )
    else:
        st.info("No merged PRs found for the selected period.")

    st.markdown("#### :material/rate_review: Merged PRs by Reviewers")

    st.caption(
        f"GitHub users who have reviewed the most pull requests on `streamlit/streamlit` merged into `develop` {period_label}. "
        f"Total merged PRs: **{len(merged_prs_df)} {'(including bot PRs)' if not exclude_bot_prs else ''}.**"
    )

    if not merged_prs_df.empty:
        # Explode reviewers to count each reviewer separately
        reviewers_exploded = merged_prs_df.copy().explode("reviewers")

        # Filter out None values if any
        reviewers_exploded = reviewers_exploded.dropna(subset=["reviewers"])

        # Exclude PRs where the reviewer is also the author
        reviewers_exploded = reviewers_exploded[reviewers_exploded["reviewers"] != reviewers_exploded["author"]]

        # Count reviews by reviewer
        reviewer_counts = (
            reviewers_exploded.groupby("reviewers")
            .size()
            .reset_index(name="PRs Reviewed")
            .sort_values("PRs Reviewed", ascending=False)
            .reset_index(drop=True)
        )

        # Calculate % of others' PRs reviewed
        total_prs = len(merged_prs_df)
        author_counts_map = merged_prs_df["author"].value_counts().to_dict()

        def calculate_percentage(row: dict) -> float:
            reviewer = row["reviewers"]
            prs_reviewed = row["PRs Reviewed"]
            prs_authored = author_counts_map.get(reviewer, 0)
            eligible_prs = total_prs - prs_authored
            if eligible_prs > 0:
                return prs_reviewed / eligible_prs
            return 0

        reviewer_counts["% of Others' PRs"] = reviewer_counts.apply(calculate_percentage, axis=1)

        # Add links
        reviewer_counts["Show PRs"] = reviewer_counts["reviewers"].apply(
            lambda x: (
                f"https://github.com/streamlit/streamlit/pulls?q=is%3Apr+is%3Amerged+{search_qualifiers('reviewed-by', x)}+{merged_query_suffix}"
            )
        )
        reviewer_counts["reviewers"] = reviewer_counts["reviewers"].apply(lambda x: f"https://github.com/{x}")

        @st.fragment
        def render_pr_reviewers_table(counts_df: pd.DataFrame, prs_df: pd.DataFrame) -> None:
            selection = st.dataframe(
                counts_df,
                column_config={
                    "reviewers": st.column_config.LinkColumn(display_text="github.com/([^/]+)"),
                    "% of Others' PRs": st.column_config.NumberColumn(
                        format="percent",
                        help="Percentage of PRs reviewed by the user that were not authored by the user",
                    ),
                    "Show PRs": st.column_config.LinkColumn(display_text=":material/open_in_new:"),
                },
                hide_index=True,
                on_select="rerun",
                selection_mode="single-row",
                key="github_stats_pr_reviewers",
                alt="GitHub users ranked by merged pull requests reviewed",
            )

            if selection["selection"]["rows"]:
                selected_index = selection["selection"]["rows"][0]
                selected_reviewer_url = counts_df.iloc[selected_index]["reviewers"]
                selected_reviewer = selected_reviewer_url.split("/")[-1]

                # Filter PRs reviewed by the selected user (excluding self-authored PRs)
                reviewer_prs = prs_df[
                    (prs_df["reviewers"].apply(lambda x: selected_reviewer in x))
                    & (prs_df["author"] != selected_reviewer)
                ].copy()

                if not reviewer_prs.empty:
                    st.markdown(f"##### PRs reviewed by {selected_reviewer}")

                    detailed_pr_df = pd.DataFrame(
                        {
                            "Title": reviewer_prs["title"],
                            "Link": reviewer_prs["url"],
                            "Merged on": reviewer_prs["merge_date"].dt.date,
                            "Author": reviewer_prs["author"].apply(lambda x: f"https://github.com/{x}"),
                        }
                    )

                    detailed_pr_df = detailed_pr_df.sort_values("Merged on", ascending=False)

                    st.dataframe(
                        detailed_pr_df,
                        column_config={
                            "Title": st.column_config.TextColumn(width="large"),
                            "Link": st.column_config.LinkColumn(display_text="Open PR"),
                            "Merged on": st.column_config.DateColumn(format="MMM DD, YYYY"),
                            "Author": st.column_config.LinkColumn(display_text="github.com/([^/]+)"),
                        },
                        hide_index=True,
                        alt=f"Merged pull requests reviewed by {selected_reviewer}",
                    )

        render_pr_reviewers_table(reviewer_counts, merged_prs_df)

    else:
        st.info("No merged PRs found for the selected period.")

    st.markdown("#### :material/crowdsource: Merged Community PRs by Reviewers")

    if not merged_prs_df.empty:
        # Filter for community PRs
        community_prs_df = merged_prs_df[~merged_prs_df["author"].isin(STREAMLIT_TEAM_MEMBERS)].copy()
        # Always exclude bot PRs
        community_prs_df = community_prs_df[~community_prs_df["from_bot"].fillna(False).astype(bool)]

        st.caption(
            f"GitHub users who have reviewed the most pull requests on `streamlit/streamlit` merged into `develop` {period_label} that were authored by community members. "
            f"Total merged community PRs: **{len(community_prs_df)}.**"
        )

        if not community_prs_df.empty:
            # Explode reviewers to count each reviewer separately
            community_reviewers_exploded = community_prs_df.explode("reviewers")

            # Filter out None values if any
            community_reviewers_exploded = community_reviewers_exploded.dropna(subset=["reviewers"])

            # Count reviews by reviewer
            community_reviewer_counts = (
                community_reviewers_exploded.groupby("reviewers")
                .size()
                .reset_index(name="PRs Reviewed")
                .sort_values("PRs Reviewed", ascending=False)
                .reset_index(drop=True)
            )

            # Add percentage of total
            total_community_prs = len(community_prs_df)
            community_reviewer_counts["% of Total"] = (
                community_reviewer_counts["PRs Reviewed"] / total_community_prs * 100
            ).round(1)

            # Add links
            community_reviewer_counts["Show PRs"] = community_reviewer_counts["reviewers"].apply(
                lambda x: (
                    f"https://github.com/streamlit/streamlit/pulls?q=is%3Apr+is%3Amerged+{search_qualifiers('reviewed-by', x)}+{merged_query_suffix}"
                )
            )
            community_reviewer_counts["reviewers"] = community_reviewer_counts["reviewers"].apply(
                lambda x: f"https://github.com/{x}"
            )

            @st.fragment
            def render_community_reviewers_table(counts_df: pd.DataFrame, prs_df: pd.DataFrame) -> None:
                community_selection = st.dataframe(
                    counts_df.head(20),
                    column_config={
                        "reviewers": st.column_config.LinkColumn("GitHub User", display_text="github.com/([^/]+)"),
                        "% of Total": st.column_config.NumberColumn(format="%.1f%%"),
                        "Show PRs": st.column_config.LinkColumn(display_text=":material/open_in_new:"),
                    },
                    hide_index=True,
                    on_select="rerun",
                    selection_mode="single-row",
                    key="community_reviewers_selection",
                    alt="Top 20 reviewers of merged community pull requests",
                )

                if community_selection["selection"]["rows"]:
                    selected_community_index = community_selection["selection"]["rows"][0]
                    selected_community_reviewer_url = counts_df.iloc[selected_community_index]["reviewers"]
                    selected_community_reviewer = selected_community_reviewer_url.split("/")[-1]

                    # Filter PRs reviewed by the selected user
                    community_reviewer_prs = prs_df[
                        prs_df["reviewers"].apply(lambda x: selected_community_reviewer in x)
                    ].copy()

                    if not community_reviewer_prs.empty:
                        st.markdown(f"##### Community PRs reviewed by {selected_community_reviewer}")

                        detailed_community_pr_df = pd.DataFrame(
                            {
                                "Title": community_reviewer_prs["title"],
                                "Link": community_reviewer_prs["url"],
                                "Merged on": community_reviewer_prs["merge_date"].dt.date,
                                "Author": community_reviewer_prs["author"].apply(lambda x: f"https://github.com/{x}"),
                            }
                        )

                        detailed_community_pr_df = detailed_community_pr_df.sort_values("Merged on", ascending=False)

                        st.dataframe(
                            detailed_community_pr_df,
                            column_config={
                                "Title": st.column_config.TextColumn(width="large"),
                                "Link": st.column_config.LinkColumn(display_text="Open PR"),
                                "Merged on": st.column_config.DateColumn(format="MMM DD, YYYY"),
                                "Author": st.column_config.LinkColumn(display_text="github.com/([^/]+)"),
                            },
                            hide_index=True,
                            alt=f"Merged community pull requests reviewed by {selected_community_reviewer}",
                        )

            render_community_reviewers_table(community_reviewer_counts, community_prs_df)
        else:
            st.info("No merged community PRs found for the selected period.")
    else:
        st.info("No merged PRs found for the selected period.")

    render_issue_closers_by_reactions(since_input, effective_until, period_label)

    render_issue_authors(since_input, effective_until, period_label)

    render_issue_commenters()

    @st.fragment
    def render_team_member_timeline() -> None:
        st.markdown("#### :material/person: Team Member Timeline")
        st.caption("View individual timeline metrics for Streamlit team members.")

        # Select a team member
        selected_member = st.selectbox(
            "Select Team Member",
            options=[member for member in STREAMLIT_TEAM_MEMBERS if member not in GITHUB_ACCOUNT_ALIASES],
            index=0,
            format_func=lambda x: f"@{x}",
        )

        if selected_member and not merged_prs_df.empty:
            # Filter PRs for the selected member
            member_prs_df = merged_prs_df[merged_prs_df["author"] == selected_member].copy()

            if not member_prs_df.empty:
                # Prepare monthly data
                member_prs_df["merge_month"] = member_prs_df["merge_date"].dt.to_period("M").dt.to_timestamp()

                # Calculate feature and bugfix flags if not already present
                if "is_feature" not in member_prs_df.columns:
                    member_prs_df["is_feature"] = member_prs_df["labels"].apply(
                        lambda labels: 1 if "change:feature" in labels and "impact:users" in labels else 0
                    )
                if "is_bugfix" not in member_prs_df.columns:
                    member_prs_df["is_bugfix"] = member_prs_df["labels"].apply(
                        lambda labels: 1 if "change:bugfix" in labels and "impact:users" in labels else 0
                    )

                # Monthly stats for the member
                member_monthly_stats = (
                    member_prs_df.groupby("merge_month")
                    .agg(
                        merged_prs=("pr_number", "count"),
                        total_additions=("additions", "sum"),
                        total_deletions=("deletions", "sum"),
                        merged_features=("is_feature", "sum"),
                        merged_bugfixes=("is_bugfix", "sum"),
                    )
                    .reset_index()
                    .rename(
                        columns={
                            "merge_month": "Date",
                            "merged_prs": "Merged PRs",
                            "total_additions": "Additions",
                            "total_deletions": "Deletions",
                            "merged_features": "Features",
                            "merged_bugfixes": "Bugfixes",
                        }
                    )
                )

                # Calculate weekly stats for the member
                member_prs_df["merge_week"] = member_prs_df["merge_date"].dt.to_period("W").dt.to_timestamp()
                member_weekly_stats = (
                    member_prs_df.groupby("merge_week")
                    .agg(merged_prs=("pr_number", "count"))
                    .reset_index()
                    .rename(columns={"merge_week": "Week", "merged_prs": "Merged PRs"})
                )

                # Display summary metrics
                total_member_prs = len(member_prs_df)
                total_member_loc = member_prs_df["loc_changes"].sum()
                total_member_features = member_prs_df["is_feature"].sum()
                total_member_bugfixes = member_prs_df["is_bugfix"].sum()
                avg_weekly_prs = member_weekly_stats["Merged PRs"].mean()

                col1, col2, col3, col4, col5 = st.columns(5)
                col1.metric("Merged PRs", total_member_prs, border=True)
                col2.metric("Total LOC Changed", f"{total_member_loc:,}", border=True)
                col3.metric("Features", int(total_member_features), border=True)
                col4.metric("Bugfixes", int(total_member_bugfixes), border=True)
                col5.metric("Avg Weekly PRs", f"{avg_weekly_prs:.1f}", border=True)

                # Tabs for timeline charts
                member_tab1, member_tab2, member_tab3, member_tab4 = st.tabs(
                    [
                        "Merged PRs over Time",
                        "Weekly PRs Trend",
                        "LOC Changes over Time",
                        "PR Types over Time",
                    ]
                )

                with member_tab1:
                    st.echarts_chart(
                        ec.cartesian_chart(
                            member_monthly_stats[["Date", "Merged PRs"]],
                            x="Date",
                            y="Merged PRs",
                            kind="bar",
                            title=f"Monthly Merged PRs by @{selected_member}",
                        ),
                        alt=f"Monthly merged PRs by @{selected_member}",
                    )

                with member_tab2:
                    weekly_prs_option = ec.cartesian_chart(
                        member_weekly_stats,
                        x="Week",
                        y="Merged PRs",
                        title=f"Weekly Merged PRs by @{selected_member}",
                        mark_lines=[{"yAxis": round(float(avg_weekly_prs), 2), "name": f"Avg: {avg_weekly_prs:.1f}"}],
                    )
                    weekly_prs_option["series"][0]["markLine"]["lineStyle"]["color"] = "#dc3545"
                    weekly_prs_option["series"][0]["markLine"]["label"]["position"] = "insideStartTop"
                    st.echarts_chart(
                        weekly_prs_option,
                        alt=f"Weekly merged PRs by @{selected_member} compared to the weekly average",
                    )

                with member_tab3:
                    st.echarts_chart(
                        loc_changes_option(
                            member_monthly_stats[["Date", *LOC_COLORS]],
                            title=f"Monthly LOC Changes by @{selected_member}",
                        ),
                        alt=f"Monthly lines of code added and deleted by @{selected_member}",
                    )

                with member_tab4:
                    st.echarts_chart(
                        ec.cartesian_chart(
                            member_monthly_stats[["Date", "Features", "Bugfixes"]],
                            x="Date",
                            y=["Features", "Bugfixes"],
                            kind="bar",
                            title=f"Monthly Features vs Bugfixes by @{selected_member}",
                        ),
                        alt=f"Monthly feature and bugfix PRs merged by @{selected_member}",
                    )
            else:
                st.info(f"No merged PRs found for @{selected_member} in the selected period.")
        elif merged_prs_df.empty:
            st.info("No merged PRs found for the selected period.")

    render_team_member_timeline()

    render_surviving_lines_of_code()
elif selected_metrics == "Team Productivity Metrics":
    # --- PR Metrics ---
    st.markdown("##### :material/merge: Pull Request Metrics")
    st.caption(f"Metrics based on merged pull requests on `streamlit/streamlit` merged into `develop` {period_label}.")

    if not merged_prs_df.empty:
        # Calculate PR metrics
        total_merged_prs = len(merged_prs_df)

        # Calculate medians
        median_open_to_merge = (merged_prs_df["time_open_to_merge"].dt.total_seconds() / 3600).median()

        median_open_to_first_review = (merged_prs_df["time_open_to_first_review"].dt.total_seconds() / 3600).median()

        total_loc_changed = merged_prs_df["loc_changes"].sum()

        col1, col2, col3, col4 = st.columns(4)
        col1.metric("Merged PRs", total_merged_prs, border=True)
        col2.metric("Median Time to Merge", f"{median_open_to_merge:.1f} h", border=True)
        col3.metric(
            "Median Time to First Review",
            f"{median_open_to_first_review:.1f} h",
            border=True,
        )
        col4.metric("Total LOC Changed", f"{total_loc_changed:,}", border=True)

        # Monthly PR Trends
        # Prepare data for monthly trends
        merged_prs_df["merge_month"] = merged_prs_df["merge_date"].dt.to_period("M").dt.to_timestamp()

        # Calculate feature and bugfix flags
        merged_prs_df["is_feature"] = merged_prs_df["labels"].apply(
            lambda labels: 1 if "change:feature" in labels and "impact:users" in labels else 0
        )
        merged_prs_df["is_bugfix"] = merged_prs_df["labels"].apply(
            lambda labels: 1 if "change:bugfix" in labels and "impact:users" in labels else 0
        )

        # Monthly PR Stats (Counts & LOC) - Full Data
        monthly_pr_stats = (
            merged_prs_df.groupby("merge_month")
            .agg(
                merged_prs=("pr_number", "count"),
                total_additions=("additions", "sum"),
                total_deletions=("deletions", "sum"),
                merged_features=("is_feature", "sum"),
                merged_bugfixes=("is_bugfix", "sum"),
                total_review_comments=("num_review_comments", "sum"),
                total_issue_comments=("num_issue_comments", "sum"),
                median_review_comments=("num_review_comments", "median"),
                median_issue_comments=("num_issue_comments", "median"),
            )
            .reset_index()
            .rename(
                columns={
                    "merge_month": "Date",
                    "merged_prs": "Merged PRs",
                    "total_additions": "Additions",
                    "total_deletions": "Deletions",
                    "merged_features": "Features",
                    "merged_bugfixes": "Bugfixes",
                    "total_review_comments": "Total Review Comments",
                    "total_issue_comments": "Total Issue Comments",
                    "median_review_comments": "Median Review Comments",
                    "median_issue_comments": "Median Issue Comments",
                }
            )
        )

        monthly_time_stats = (
            merged_prs_df.groupby("merge_month")
            .agg(
                median_time_to_merge=(
                    "time_open_to_merge",
                    lambda x: x.dt.total_seconds().median() / 3600,
                ),
                median_time_to_first_review=(
                    "time_open_to_first_review",
                    lambda x: x.dt.total_seconds().median() / 3600,
                ),
                median_time_first_review_to_merge=(
                    "time_first_review_to_merge_or_approval",
                    lambda x: x.dt.total_seconds().median() / 3600,
                ),
            )
            .reset_index()
            .rename(
                columns={
                    "merge_month": "Date",
                    "median_time_to_merge": "Median Time to Merge (h)",
                    "median_time_to_first_review": "Median Time to First Review (h)",
                    "median_time_first_review_to_merge": "Median Time First Review to Merge (h)",
                }
            )
        )

        @st.fragment
        def render_pr_trends_tabs() -> None:
            tab1, tab2, tab3, tab4, tab5, tab6, tab7, tab8 = st.tabs(
                [
                    "Merged PRs over Time",
                    "Time Trends",
                    "LOC Changes",
                    "PR Types",
                    "Active Contributors",
                    "Core Team PRs",
                    "Comments",
                    "Issue Reactions",
                ]
            )

            with tab1:
                st.echarts_chart(
                    ec.cartesian_chart(
                        monthly_pr_stats[["Date", "Merged PRs"]],
                        x="Date",
                        y="Merged PRs",
                        kind="bar",
                        title="Monthly Merged PRs",
                    ),
                    alt="Monthly merged PRs",
                )

            with tab2:
                st.caption("Excluding PRs open for more than 60 days.")
                st.echarts_chart(
                    ec.cartesian_chart(
                        monthly_time_stats,
                        x="Date",
                        y=[
                            "Median Time to Merge (h)",
                            "Median Time to First Review (h)",
                            "Median Time First Review to Merge (h)",
                        ],
                        title="Median Time Trends (Hours)",
                        value_format="%.1f h",
                    ),
                    alt="Monthly median hours to merge, to first review, and from first review to merge",
                )

            with tab3:
                show_avg_loc = st.toggle(
                    "Show average per active core contributor",
                    value=False,
                    key="loc_avg_toggle",
                    help=ACTIVE_CORE_CONTRIBUTOR_HELP,
                )

                if show_avg_loc:
                    # Filter for team members only
                    team_loc_df = merged_prs_df[merged_prs_df["author"].isin(STREAMLIT_TEAM_MEMBERS)].copy()

                    # Get active contributors per month
                    team_monthly_pr_counts = (
                        team_loc_df.groupby(["merge_month", "author"]).size().reset_index(name="pr_count")
                    )
                    active_contributors_per_month = (
                        team_monthly_pr_counts[team_monthly_pr_counts["pr_count"] >= MIN_MONTHLY_PRS_FOR_ACTIVE]
                        .groupby("merge_month")["author"]
                        .nunique()
                        .reset_index(name="active_count")
                    )

                    # Calculate total LOC per month for team members
                    team_monthly_loc = (
                        team_loc_df.groupby("merge_month")
                        .agg(
                            Additions=("additions", "sum"),
                            Deletions=("deletions", "sum"),
                        )
                        .reset_index()
                        .rename(columns={"merge_month": "Date"})
                    )

                    # Merge with active contributor counts
                    team_monthly_loc = team_monthly_loc.merge(
                        active_contributors_per_month,
                        left_on="Date",
                        right_on="merge_month",
                        how="left",
                    )
                    team_monthly_loc["active_count"] = team_monthly_loc["active_count"].fillna(1)

                    # Calculate average per active contributor
                    team_monthly_loc["Additions"] /= team_monthly_loc["active_count"]
                    team_monthly_loc["Deletions"] /= team_monthly_loc["active_count"]

                    loc_df = team_monthly_loc[["Date", *LOC_COLORS]]
                    chart_title = "Avg Monthly LOC Changes per Active Core Contributor"
                else:
                    loc_df = monthly_pr_stats[["Date", *LOC_COLORS]]
                    chart_title = "Monthly LOC Changes"

                st.echarts_chart(
                    loc_changes_option(loc_df, title=chart_title),
                    alt="Monthly lines of code added and deleted",
                )

            with tab4:
                st.echarts_chart(
                    ec.cartesian_chart(
                        monthly_pr_stats[["Date", "Features", "Bugfixes"]],
                        x="Date",
                        y=["Features", "Bugfixes"],
                        kind="bar",
                        title="Monthly Merged Features vs Bugfixes",
                    ),
                    alt="Monthly merged feature and bugfix PRs",
                )

            with tab5:
                row = st.container(horizontal=True, vertical_alignment="center")
                title_container = row.container()
                with row.popover("Modify", width="content"):
                    min_prs = st.number_input(
                        "Minimum merged PRs", min_value=1, value=MIN_MONTHLY_PRS_FOR_ACTIVE, step=1
                    )

                with title_container:
                    st.markdown(f"##### Monthly Active Contributors (>= {min_prs} Merged PRs)")

                # Calculate Active Contributors first (needed for both the chart and the JSON export)
                # Group by month and author to count PRs
                author_monthly_prs = (
                    merged_prs_df.groupby(["merge_month", "author"]).size().reset_index(name="pr_count")
                )

                # Filter for authors with >= min_prs in a month
                active_authors_monthly = author_monthly_prs[author_monthly_prs["pr_count"] >= min_prs]

                # Build JSON for active contributors by month
                if not active_authors_monthly.empty:
                    active_contributors_json: dict[str, list[str]] = {}
                    for merge_month, author in zip(
                        active_authors_monthly["merge_month"],
                        active_authors_monthly["author"],
                        strict=True,
                    ):
                        month_key = merge_month.strftime("%Y-%m")
                        active_contributors_json.setdefault(month_key, []).append(author)

                    # Sort by month (descending) and sort contributors within each month
                    active_contributors_json = dict(sorted(active_contributors_json.items(), reverse=True))
                    for month_key in active_contributors_json:
                        active_contributors_json[month_key] = sorted(active_contributors_json[month_key])

                    with row.popover(":material/data_object: JSON", width="content"):
                        st.json(active_contributors_json, expanded=True)

                st.caption(
                    f"Active contributors are users who have merged at least {min_prs} PRs in a given month. "
                    "Click on a bar to see the contributors for that month."
                )

                if not active_authors_monthly.empty:
                    # Count unique active authors per month
                    active_contributors_stats = (
                        active_authors_monthly.groupby("merge_month")["author"]
                        .nunique()
                        .reset_index(name="Active Contributors")
                        .rename(columns={"merge_month": "Date"})
                    )

                    active_option = ec.cartesian_chart(
                        active_contributors_stats,
                        x="Date",
                        y="Active Contributors",
                        kind="bar",
                        select="single",
                    )
                    active_chart_selection = st.echarts_chart(
                        active_option,
                        on_select="rerun",
                        key="active_contributors_chart",
                        alt=f"Monthly number of contributors with at least {min_prs} merged PRs",
                    )

                    # Show contributors when a bar is selected
                    selected_active_row = get_selected_row(active_chart_selection, active_option)
                    if selected_active_row is not None:
                        selected_active_month = selected_active_row["Date"]

                        # Get contributors for the selected month
                        month_active_contributors = active_authors_monthly[
                            active_authors_monthly["merge_month"] == selected_active_month
                        ].sort_values("pr_count", ascending=False)

                        st.markdown(f"##### Active Contributors for {selected_active_month.strftime('%B %Y')}")

                        # Create a dataframe with contributor details
                        active_contributors_df = pd.DataFrame(
                            {
                                "Contributor": month_active_contributors["author"].apply(
                                    lambda x: f"https://github.com/{x}"
                                ),
                                "Merged PRs": month_active_contributors["pr_count"],
                            }
                        )

                        st.dataframe(
                            active_contributors_df,
                            column_config={
                                "Contributor": st.column_config.LinkColumn(display_text="github.com/([^/]+)"),
                                "Merged PRs": st.column_config.NumberColumn(),
                            },
                            hide_index=True,
                            alt=f"Active contributors in {selected_active_month.strftime('%B %Y')}",
                        )
                else:
                    st.info("No active contributors found for the selected period.")

            with tab6:
                st.caption(
                    "Average merged PRs per active Streamlit core team member per month. "
                    f"Only team members with at least {MIN_MONTHLY_PRS_FOR_ACTIVE} merged PRs in a month are considered active. "
                    "Click on a bar to see the contributors for that month."
                )

                # Filter for team members only
                team_prs_df = merged_prs_df[merged_prs_df["author"].isin(STREAMLIT_TEAM_MEMBERS)].copy()

                if not team_prs_df.empty:
                    # Group by month and author
                    team_monthly_prs = (
                        team_prs_df.groupby(["merge_month", "author"]).size().reset_index(name="pr_count")
                    )

                    active_team_monthly = team_monthly_prs[team_monthly_prs["pr_count"] >= MIN_MONTHLY_PRS_FOR_ACTIVE]

                    if not active_team_monthly.empty:
                        # Calculate average PRs per active contributor per month
                        avg_prs_per_month = (
                            active_team_monthly.groupby("merge_month")
                            .agg(
                                avg_prs=("pr_count", "mean"),
                                active_contributors=("author", "count"),
                            )
                            .reset_index()
                        )

                        team_chart_df = avg_prs_per_month.round({"avg_prs": 2}).rename(
                            columns={
                                "merge_month": "Month",
                                "avg_prs": "Avg PRs per Contributor",
                                "active_contributors": "Active contributors",
                            }
                        )
                        team_chart_df["Month name"] = team_chart_df["Month"].dt.strftime("%B %Y")
                        team_option = ec.cartesian_chart(
                            team_chart_df,
                            x="Month",
                            y="Avg PRs per Contributor",
                            kind="bar",
                            title="Average Merged PRs per Active Core Contributor",
                            select="single",
                        )
                        team_option["tooltip"] = {
                            "trigger": "item",
                            "formatter": "{@Month name}<br/>Avg PRs per contributor: <b>{@Avg PRs per Contributor}</b>"
                            "<br/>Active contributors: <b>{@Active contributors}</b>",
                        }
                        chart_selection = st.echarts_chart(
                            team_option,
                            on_select="rerun",
                            key="core_team_prs_chart",
                            alt="Monthly average merged PRs per active core team member",
                        )

                        # Show contributors when a bar is selected
                        selected_team_row = get_selected_row(chart_selection, team_option)
                        if selected_team_row is not None:
                            selected_month = selected_team_row["Month"]

                            # Get contributors for the selected month
                            month_contributors = active_team_monthly[
                                active_team_monthly["merge_month"] == selected_month
                            ].sort_values("pr_count", ascending=False)

                            st.markdown(f"##### Active Contributors for {selected_month.strftime('%B %Y')}")

                            # Create a dataframe with contributor details
                            contributors_df = pd.DataFrame(
                                {
                                    "Contributor": month_contributors["author"].apply(
                                        lambda x: f"https://github.com/{x}"
                                    ),
                                    "Merged PRs": month_contributors["pr_count"],
                                }
                            )

                            st.dataframe(
                                contributors_df,
                                column_config={
                                    "Contributor": st.column_config.LinkColumn(display_text="github.com/([^/]+)"),
                                    "Merged PRs": st.column_config.NumberColumn(),
                                },
                                hide_index=True,
                                alt=f"Active core team contributors in {selected_month.strftime('%B %Y')}",
                            )
                    else:
                        st.info(
                            f"No active core contributors found with >= {MIN_MONTHLY_PRS_FOR_ACTIVE} PRs in any month."
                        )
                else:
                    st.info("No team member PRs found for the selected period.")

            with tab7:
                show_median = st.toggle("Show median per PR", value=False)

                if show_median:
                    value_vars = ["Median Review Comments", "Median Issue Comments"]
                    title = "Monthly Median PR Comments per PR (Review vs Issue)"
                else:
                    value_vars = ["Total Review Comments", "Total Issue Comments"]
                    title = "Monthly Total PR Comments (Review vs Issue)"

                st.echarts_chart(
                    ec.cartesian_chart(
                        monthly_pr_stats[["Date", *value_vars]],
                        x="Date",
                        y=value_vars,
                        kind="bar",
                        stack=not show_median,
                        title=title,
                    ),
                    alt="Monthly review and issue comments on merged PRs",
                )
                st.caption("Note: These metrics include comments from bots and automated systems.")

            with tab8:
                show_avg_reactions = st.toggle(
                    "Show average per active core contributor",
                    value=False,
                    key="reactions_avg_toggle",
                    help=ACTIVE_CORE_CONTRIBUTOR_HELP,
                )

                # Get issue data for reactions
                issues_for_reactions = [issue for issue in get_all_github_issues() if "pull_request" not in issue]
                reactions_issues_df = pd.DataFrame(issues_for_reactions)

                if not reactions_issues_df.empty:
                    reactions_issues_df["closed_at"] = pd.to_datetime(reactions_issues_df["closed_at"])
                    reactions_issues_df["total_reactions"] = reactions_issues_df["reactions"].apply(
                        operator.itemgetter("total_count")
                    )

                    # Filter to closed issues within the date range
                    closed_reactions_df = reactions_issues_df[
                        (reactions_issues_df["closed_at"].notna())
                        & (reactions_issues_df["closed_at"].dt.date >= since_input)
                        & (reactions_issues_df["closed_at"].dt.date <= effective_until)
                    ].copy()

                    if not closed_reactions_df.empty:
                        # Group by month
                        closed_reactions_df["close_month"] = (
                            closed_reactions_df["closed_at"].dt.to_period("M").dt.to_timestamp()
                        )

                        monthly_reactions = (
                            closed_reactions_df.groupby("close_month")["total_reactions"]
                            .sum()
                            .reset_index()
                            .rename(
                                columns={
                                    "close_month": "Month",
                                    "total_reactions": "Total Reactions",
                                }
                            )
                        )

                        if show_avg_reactions:
                            # Filter for team members only from merged PRs
                            team_prs_for_reactions = merged_prs_df[
                                merged_prs_df["author"].isin(STREAMLIT_TEAM_MEMBERS)
                            ].copy()

                            # Get active contributors per month
                            team_monthly_pr_counts_reactions = (
                                team_prs_for_reactions.groupby(["merge_month", "author"])
                                .size()
                                .reset_index(name="pr_count")
                            )
                            active_contributors_reactions = (
                                team_monthly_pr_counts_reactions[
                                    team_monthly_pr_counts_reactions["pr_count"] >= MIN_MONTHLY_PRS_FOR_ACTIVE
                                ]
                                .groupby("merge_month")["author"]
                                .nunique()
                                .reset_index(name="active_count")
                            )

                            # Merge with monthly reactions
                            monthly_reactions = monthly_reactions.merge(
                                active_contributors_reactions,
                                left_on="Month",
                                right_on="merge_month",
                                how="left",
                            )
                            monthly_reactions["active_count"] = monthly_reactions["active_count"].fillna(1)

                            # Calculate average per active contributor
                            monthly_reactions["Total Reactions"] /= monthly_reactions["active_count"]
                            chart_title = "Avg Monthly Reactions on Closed Issues per Active Core Contributor"
                            y_label = "Avg Reactions per Contributor"
                        else:
                            chart_title = "Monthly Total Reactions on Closed Issues"
                            y_label = "Total Reactions"

                        reactions_option = ec.cartesian_chart(
                            monthly_reactions[["Month", "Total Reactions"]],
                            x="Month",
                            y="Total Reactions",
                            kind="bar",
                            title=chart_title,
                            y_title=y_label,
                            series_names={"Total Reactions": y_label},
                            value_format="%.1f" if show_avg_reactions else None,
                            select="single",
                        )
                        reactions_chart_selection = st.echarts_chart(
                            reactions_option,
                            on_select="rerun",
                            key="issue_reactions_chart",
                            alt="Monthly reactions on issues closed in each month",
                        )

                        st.caption("Click on a bar to view the issues closed in that month.")

                        # Show issues when a bar is selected
                        selected_reactions_row = get_selected_row(reactions_chart_selection, reactions_option)
                        if selected_reactions_row is not None:
                            selected_reactions_month = selected_reactions_row["Month"]

                            # Filter issues for the selected month
                            month_issues = closed_reactions_df[
                                closed_reactions_df["close_month"] == selected_reactions_month
                            ].sort_values("total_reactions", ascending=False)

                            if not month_issues.empty:
                                st.markdown(f"##### Issues closed in {selected_reactions_month.strftime('%B %Y')}")

                                issues_detail_df = pd.DataFrame(
                                    {
                                        "Title": month_issues["title"],
                                        "Reactions": month_issues["total_reactions"],
                                        "Type": month_issues["labels"].apply(get_issue_type),
                                        "Closed on": month_issues["closed_at"].dt.date,
                                        "Link": month_issues["html_url"],
                                    }
                                )

                                st.dataframe(
                                    issues_detail_df,
                                    column_config={
                                        "Title": st.column_config.TextColumn(width="large"),
                                        "Link": st.column_config.LinkColumn(display_text="Open Issue"),
                                        "Type": st.column_config.ListColumn(),
                                        "Closed on": st.column_config.DateColumn(format="MMM DD, YYYY"),
                                        "Reactions": st.column_config.NumberColumn(format="%d 🫶"),
                                    },
                                    hide_index=True,
                                    alt=f"Issues closed in {selected_reactions_month.strftime('%B %Y')} sorted by reactions",
                                )
                    else:
                        st.info("No closed issues found for the selected period.")
                else:
                    st.info("No issues found.")

        render_pr_trends_tabs()

    else:
        st.info("No merged PRs found for the selected period.")

    # --- Issue Metrics ---
    st.markdown("##### :material/problem: Issue Metrics")

    # Prepare Issue Data
    # Reuse all_issues_df calculated previously if possible, but it's inside the other block.
    # So we recalculate it here or move it up.
    # To be safe and clean, I'll fetch it again or check if I can reuse the function call.
    # The previous block does:
    # all_issues_df = pd.DataFrame([issue for issue in get_all_github_issues() if "pull_request" not in issue])
    # Let's do that here too.

    all_issues_raw = [issue for issue in get_all_github_issues() if "pull_request" not in issue]
    all_issues_df = pd.DataFrame(all_issues_raw)

    if not all_issues_df.empty:
        all_issues_df["created_at"] = pd.to_datetime(all_issues_df["created_at"])
        all_issues_df["closed_at"] = pd.to_datetime(all_issues_df["closed_at"])

        # Filter by date for "Created" metrics
        created_in_period = all_issues_df[
            (all_issues_df["created_at"].dt.date >= since_input)
            & (all_issues_df["created_at"].dt.date <= effective_until)
        ]

        # Filter by date for "Closed" metrics
        closed_in_period = all_issues_df[
            (all_issues_df["closed_at"].notna())
            & (all_issues_df["closed_at"].dt.date >= since_input)
            & (all_issues_df["closed_at"].dt.date <= effective_until)
        ]

        total_created = len(created_in_period)
        total_closed = len(closed_in_period)

        st.caption(
            f"Metrics based on issues from `streamlit/streamlit` {period_label}. "
            f"Total issues created: **{total_created}**."
        )

        # Calculate Time to Close for issues closed in the period
        closed_in_period = closed_in_period.copy()  # Avoid SettingWithCopyWarning
        closed_in_period["time_to_close"] = closed_in_period["closed_at"] - closed_in_period["created_at"]
        median_time_to_close = (closed_in_period["time_to_close"].dt.total_seconds() / 3600 / 24).median()  # In days

        col1, col2, col3 = st.columns(3)
        col1.metric("Issues Created", total_created, border=True)
        col2.metric("Issues Closed", total_closed, border=True)
        col3.metric(
            "Median Time to Close",
            f"{median_time_to_close:.1f} days" if not pd.isna(median_time_to_close) else "—",
            border=True,
        )

        # Monthly Issue Trends
        # We want to show Created vs Closed over time
        # We need to aggregate by month for both created and closed dates

        # Created counts
        created_counts = (
            created_in_period.groupby(created_in_period["created_at"].dt.to_period("M"))
            .size()
            .reset_index(name="Created")
            .rename(columns={"created_at": "Month"})
        )

        # Closed counts
        closed_counts = (
            closed_in_period.groupby(closed_in_period["closed_at"].dt.to_period("M"))
            .size()
            .reset_index(name="Closed")
            .rename(columns={"closed_at": "Month"})
        )

        # Merge them
        issue_trends = created_counts.merge(closed_counts, on="Month", how="outer").fillna(0)
        issue_trends["Month"] = issue_trends["Month"].dt.to_timestamp()
        issue_trends = issue_trends.sort_values("Month")

        st.echarts_chart(
            ec.cartesian_chart(
                issue_trends,
                x="Month",
                y=["Created", "Closed"],
                kind="bar",
                title="Monthly Issues: Created vs Closed",
            ),
            alt="Monthly issues created and closed",
        )

        # --- New Visualization: Created Issues by Type ---
        created_by_type = created_in_period.copy()
        created_by_type["Type"] = created_by_type["labels"].apply(
            lambda labels: (
                "Bug"
                if any(label["name"] == "type:bug" for label in labels)
                else ("Feature" if any(label["name"] == "type:enhancement" for label in labels) else None)
            )
        )
        created_by_type = created_by_type.dropna(subset=["Type"])

        if not created_by_type.empty:
            created_by_type_monthly = (
                created_by_type.groupby([created_by_type["created_at"].dt.to_period("M"), "Type"])
                .size()
                .reset_index(name="Count")
                .rename(columns={"created_at": "Month"})
            )
            created_by_type_monthly["Month"] = created_by_type_monthly["Month"].dt.to_timestamp()

            st.echarts_chart(
                ec.cartesian_chart(
                    created_by_type_monthly,
                    x="Month",
                    y="Count",
                    color="Type",
                    kind="bar",
                    title="Monthly Created Issues: Bugs vs Features",
                    color_order=["Bug", "Feature"],
                ),
                alt="Monthly created bug and feature issues",
            )

        # Priority Bug Resolution Time
        st.markdown("##### :material/timer: Bug Resolution Time by Priority")

        # Filter for bugs with priority labels
        priority_bugs = closed_in_period.copy()

        # Extract priority
        def extract_priority(labels: list) -> str | None:
            for label in labels:
                if label["name"].startswith("priority:"):
                    return label["name"].split("priority:")[-1]
            return None

        priority_bugs["priority"] = priority_bugs["labels"].apply(extract_priority)

        # Filter for only rows with priority and is a bug
        priority_bugs["is_bug"] = priority_bugs["labels"].apply(lambda x: any(lbl["name"] == "type:bug" for lbl in x))
        priority_bugs = priority_bugs[(priority_bugs["priority"].notna()) & (priority_bugs["is_bug"])]

        if not priority_bugs.empty:
            # Calculate time to close in days
            priority_bugs["time_to_close_days"] = priority_bugs["time_to_close"].dt.total_seconds() / 3600 / 24

            # Sort order for priorities
            priority_order = ["P0", "P1", "P2", "P3", "P4"]

            priority_points = pd.DataFrame(
                {
                    "Priority": priority_bugs["priority"].astype(str),
                    "Days to Close": priority_bugs["time_to_close_days"].round(1),
                    "Title": priority_bugs["title"],
                }
            ).reset_index(drop=True)
            priority_option = ec.boxplot_chart(
                priority_points,
                x="Priority",
                y="Days to Close",
                title="Time to Close by Bug Priority (Days)",
                y_title="Days to Close",
                order=priority_order,
            )
            # Show every bug as a jittered point (not just outliers) with its title in the tooltip.
            priority_option["dataset"][1] = {"source": priority_points}
            priority_option["xAxis"]["jitter"] = 40
            priority_option["series"][1].update(
                {
                    "name": "Bugs",
                    "encode": {"x": "Priority", "y": "Days to Close", "tooltip": ["Title", "Days to Close"]},
                    "symbolSize": 5,
                    "itemStyle": {"opacity": 0.5},
                }
            )
            st.echarts_chart(priority_option, alt="Distribution of days to close bugs by priority")

            # Median Time to Close over Time
            priority_bugs["close_month"] = priority_bugs["closed_at"].dt.to_period("M").dt.to_timestamp()

            monthly_priority_stats = (
                priority_bugs.groupby(["close_month", "priority"])
                .agg(median_time_to_close=("time_to_close_days", "median"))
                .reset_index()
                .sort_values("close_month")
            )

            # Calculate rolling average
            monthly_priority_stats["rolling_median"] = monthly_priority_stats.groupby("priority")[
                "median_time_to_close"
            ].transform(lambda x: x.rolling(window=3, min_periods=1).mean())

            st.echarts_chart(
                ec.cartesian_chart(
                    monthly_priority_stats,
                    x="close_month",
                    y="rolling_median",
                    color="priority",
                    title="Median Time to Close over Time (3-month rolling avg)",
                    y_title="Median Days to Close",
                    value_format="%.1f days",
                    color_order=priority_order,
                ),
                alt="Rolling median days to close bugs over time by priority",
            )
        else:
            st.info("No priority bugs found in the selected period.")

    else:
        st.info("No issues found.")
