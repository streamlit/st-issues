from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any, Final

import streamlit as st

from app.utils.github_graphql_utils import GitHubGraphQLError, _run_graphql_query

GITHUB_OWNER: Final[str] = "streamlit"
GITHUB_NAME: Final[str] = "streamlit"
GITHUB_REPO: Final[str] = f"{GITHUB_OWNER}/{GITHUB_NAME}"
DEFAULT_BASE_BRANCH: Final[str] = "develop"

APPROVAL_AI_ONLY: Final[str] = "AI-only"
APPROVAL_AI_AND_HUMAN: Final[str] = "AI + human"
APPROVAL_DEPENDABOT_CI: Final[str] = "CI auto-approve (Dependabot)"
APPROVAL_HUMAN_ONLY: Final[str] = "Human-only"
APPROVAL_NONE: Final[str] = "No approval"

APPROVAL_CATEGORIES: Final[tuple[str, ...]] = (
    APPROVAL_AI_ONLY,
    APPROVAL_AI_AND_HUMAN,
    APPROVAL_DEPENDABOT_CI,
    APPROVAL_HUMAN_ONLY,
    APPROVAL_NONE,
)

# Date when AI final review auto-approval first landed on develop.
AI_APPROVAL_LAUNCH_DATE: Final[date] = date(2026, 8, 25)

_GITHUB_ACTIONS_LOGINS: Final[frozenset[str]] = frozenset({"github-actions", "github-actions[bot]"})
_DEPENDABOT_LOGINS: Final[frozenset[str]] = frozenset({"dependabot", "dependabot[bot]"})
_AI_BOT_AUTHORS: Final[frozenset[str]] = frozenset({"streamlit-automation", "streamlit-automation[bot]"})
_DEPENDABOT_CI_APPROVAL_PREFIX: Final[str] = "auto-approved: all ci passed"

_DEFAULT_LOOKBACK_DAYS: Final[int] = 270
_PAGE_SIZE: Final[int] = 100
_MAX_PAGES: Final[int] = 45

# Paginate `repository.pullRequests` ordered by UPDATED_AT DESC rather than the
# GitHub search API: search has a strict 30 req/min secondary rate limit,
# whereas `repository.pullRequests` uses the standard 5,000 req/hr budget and
# is guaranteed to see every PR merged on/after `cutoff` because merging updates
# `updatedAt >= mergedAt`.
_MERGED_PRS_APPROVAL_QUERY: Final[str] = """
query DevelopMergedPRApprovals($owner: String!, $name: String!, $baseRef: String!, $pageSize: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(
      states: MERGED
      baseRefName: $baseRef
      first: $pageSize
      after: $cursor
      orderBy: { field: UPDATED_AT, direction: DESC }
    ) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        number
        title
        url
        createdAt
        mergedAt
        updatedAt
        author {
          __typename
          ... on User { login }
          ... on Bot { login }
        }
        mergedBy {
          __typename
          ... on User { login }
          ... on Bot { login }
        }
        labels(first: 20) {
          nodes { name }
        }
        reviews(states: [APPROVED], first: 50) {
          nodes {
            submittedAt
            body
            author {
              __typename
              ... on User { login }
              ... on Bot { login }
            }
          }
        }
      }
    }
  }
}
"""


def _parse_iso_utc(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value).astimezone(UTC)
    except ValueError:
        return None


def _is_bot_actor(actor: dict[str, Any] | None) -> bool:
    if not isinstance(actor, dict):
        return False
    typename = str(actor.get("__typename") or "")
    login = str(actor.get("login") or "")
    return typename == "Bot" or login.endswith("[bot]")


def _is_github_actions_actor(actor: dict[str, Any] | None) -> bool:
    if not isinstance(actor, dict):
        return False
    login = str(actor.get("login") or "").lower()
    return login in _GITHUB_ACTIONS_LOGINS


def classify_pr_approval(reviews: list[dict[str, Any]]) -> dict[str, Any]:
    """Classify a merged PR's approval source from its APPROVED reviews.

    Distinguishes `github-actions[bot]` AI final-review approvals from
    `autoapprove-dependabot-prs.yml` CI-pass approvals and human approvals.
    """
    human_approvers: set[str] = set()
    has_ai_approval = False
    has_dependabot_ci_approval = False

    for review in reviews:
        if not isinstance(review, dict):
            continue
        author = review.get("author")
        if not isinstance(author, dict):
            continue
        login = author.get("login")
        if not isinstance(login, str) or not login:
            continue

        if _is_github_actions_actor(author):
            body = str(review.get("body") or "").strip().lower()
            if body.startswith(_DEPENDABOT_CI_APPROVAL_PREFIX):
                has_dependabot_ci_approval = True
            else:
                has_ai_approval = True
        elif not _is_bot_actor(author):
            human_approvers.add(login)

    has_human_approval = bool(human_approvers)
    has_ga_approval = has_ai_approval or has_dependabot_ci_approval

    if has_ai_approval and not has_human_approval:
        category = APPROVAL_AI_ONLY
    elif has_dependabot_ci_approval and not has_ai_approval and not has_human_approval:
        category = APPROVAL_DEPENDABOT_CI
    elif has_ga_approval and has_human_approval:
        category = APPROVAL_AI_AND_HUMAN
    elif has_human_approval:
        category = APPROVAL_HUMAN_ONLY
    else:
        category = APPROVAL_NONE

    return {
        "approval_category": category,
        "has_ai_approval": has_ai_approval,
        "has_dependabot_ci_approval": has_dependabot_ci_approval,
        "has_human_approval": has_human_approval,
        "human_approvers": sorted(human_approvers),
    }


def _summarize_pr(node: dict[str, Any]) -> dict[str, Any] | None:
    pr_number = node.get("number")
    merged_at = node.get("mergedAt")
    if not isinstance(pr_number, int) or not isinstance(merged_at, str) or not merged_at:
        return None

    author_info = node.get("author") if isinstance(node.get("author"), dict) else None
    author_login = str(author_info.get("login") or "") if author_info else ""
    merged_by_info = node.get("mergedBy") if isinstance(node.get("mergedBy"), dict) else None
    merged_by_login = str(merged_by_info.get("login") or "") if merged_by_info else ""

    labels_conn = node.get("labels") or {}
    labels = [
        str(label["name"])
        for label in (labels_conn.get("nodes") or [])
        if isinstance(label, dict) and isinstance(label.get("name"), str)
    ]

    reviews_conn = node.get("reviews") or {}
    reviews = [item for item in (reviews_conn.get("nodes") or []) if isinstance(item, dict)]
    approval = classify_pr_approval(reviews)

    author_lower = author_login.lower()
    is_dependabot = author_lower in _DEPENDABOT_LOGINS
    is_ai_bot_pr = author_lower in _AI_BOT_AUTHORS or ("bot-pr" in labels and not is_dependabot)

    return {
        "number": pr_number,
        "title": str(node.get("title") or ""),
        "url": str(node.get("url") or f"https://github.com/{GITHUB_REPO}/pull/{pr_number}"),
        "created_at": node.get("createdAt"),
        "merged_at": merged_at,
        "author": author_login or "unknown",
        "author_is_bot": _is_bot_actor(author_info),
        "is_dependabot": is_dependabot,
        "is_bot_pr": is_ai_bot_pr,
        "merged_by": merged_by_login or "unknown",
        "merged_by_bot": _is_bot_actor(merged_by_info),
        "labels": labels,
        "approval_category": approval["approval_category"],
        "has_ai_approval": approval["has_ai_approval"],
        "has_dependabot_ci_approval": approval["has_dependabot_ci_approval"],
        "has_human_approval": approval["has_human_approval"],
        "human_approvers": ", ".join(approval["human_approvers"]),
    }


@st.cache_data(ttl=60 * 60 * 6, show_spinner="Fetching merged PR approvals...", refresh_mode="background")
def fetch_develop_pr_approvals(
    lookback_days: int = _DEFAULT_LOOKBACK_DAYS,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Fetch PRs merged into `develop` within `lookback_days` with approval classification."""
    cutoff_date = date.today() - timedelta(days=lookback_days)
    deduped: dict[int, dict[str, Any]] = {}
    errors: list[str] = []
    cursor: str | None = None

    for _page in range(_MAX_PAGES):
        try:
            data = _run_graphql_query(
                _MERGED_PRS_APPROVAL_QUERY,
                {
                    "owner": GITHUB_OWNER,
                    "name": GITHUB_NAME,
                    "baseRef": DEFAULT_BASE_BRANCH,
                    "pageSize": _PAGE_SIZE,
                    "cursor": cursor,
                },
            )
        except GitHubGraphQLError as exc:
            errors.append(f"Failed fetching merged PRs from GraphQL: {exc!s}")
            break

        repo_block = data.get("repository")
        if not isinstance(repo_block, dict):
            errors.append("Unexpected GraphQL repository payload while fetching merged PRs.")
            break

        pr_conn = repo_block.get("pullRequests") or {}
        nodes = pr_conn.get("nodes") or []
        if not nodes:
            break

        reached_cutoff = False
        for node in nodes:
            if not isinstance(node, dict):
                continue
            updated_dt = _parse_iso_utc(node.get("updatedAt"))
            if updated_dt is not None and updated_dt.date() < cutoff_date:
                reached_cutoff = True
                break
            merged_dt = _parse_iso_utc(node.get("mergedAt"))
            if merged_dt is None or merged_dt.date() < cutoff_date:
                continue
            summary = _summarize_pr(node)
            if summary is not None:
                deduped[int(summary["number"])] = summary

        if reached_cutoff:
            break

        page_info = pr_conn.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break
        next_cursor = page_info.get("endCursor")
        if not isinstance(next_cursor, str) or not next_cursor:
            break
        cursor = next_cursor

    result = list(deduped.values())
    result.sort(key=lambda pr: str(pr.get("merged_at") or ""), reverse=True)
    return result, errors
