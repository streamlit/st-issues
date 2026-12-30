"""Data fetching functions for the interrupt rotation dashboard.

Contains all GitHub-specific business logic for analyzing issues, PRs, and CI metrics.
"""

from __future__ import annotations

import json
import pathlib
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from io import BytesIO
from typing import Any, NamedTuple
from zipfile import ZipFile

import pandas as pd
import requests
import streamlit as st

from app.utils.agent_wiki import fetch_wiki_issue_repros, get_synced_wiki_repo_path
from app.utils.github_utils import (
    _request_json,
    download_artifact,
    fetch_artifacts,
    fetch_dependabot_alerts,
    fetch_develop_commit_checks,
    fetch_workflow_run_annotations,
    fetch_workflow_run_jobs,
    fetch_workflow_runs,
    fetch_workflow_runs_ids,
    get_all_github_issues,
    get_all_github_prs,
    is_community_author,
)
from app.utils.playwright_stats import get_runner_count

# Path to the issues folder
DEFAULT_ISSUES_FOLDER = "issues"
PATH_OF_SCRIPT = pathlib.Path(__file__).parent.parent.resolve()
PATH_TO_ISSUES = pathlib.Path(PATH_OF_SCRIPT).parent.joinpath(DEFAULT_ISSUES_FOLDER).resolve()
STREAMLIT_REPO = "streamlit/streamlit"
CONDA_FORGE_STREAMLIT_FEEDSTOCK = "conda-forge/streamlit-feedstock"
PYPI_STREAMLIT_JSON_URL = "https://pypi.org/pypi/streamlit/json"
PYPI_STREAMLIT_PROJECT_URL = "https://pypi.org/project/streamlit"
ANACONDA_STREAMLIT_API_URL = "https://api.anaconda.org/package/anaconda/streamlit"
ANACONDA_STREAMLIT_OVERVIEW_URL = "https://anaconda.org/channels/anaconda/packages/streamlit/overview"
DOCS_RELEASE_NOTES_URL = "https://docs.streamlit.io/develop/quick-reference/release-notes"
ISSUE_TRIAGE_URL = "https://github.com/streamlit/streamlit/blob/develop/wiki/issue-triage.md"
RELEASE_PROCESS_URL = "https://github.com/streamlit/streamlit/blob/develop/wiki/release-process.md"
RELEASE_PROCESS_TAG_SECTION_URL = f"{RELEASE_PROCESS_URL}#4-create-the-tag-and-merge-back-pr"
RELEASE_PROCESS_CDN_SECTION_URL = f"{RELEASE_PROCESS_URL}#5-deploy-static-assets-for-sis-streamlit-in-snowflake"
RELEASE_PROCESS_PUBLISH_SECTION_URL = f"{RELEASE_PROCESS_URL}#6-build-and-publish"
RELEASE_PROCESS_DOCS_SECTION_URL = f"{RELEASE_PROCESS_URL}#7-update-the-documentation"
RELEASE_PROCESS_CLOSEOUT_SECTION_URL = f"{RELEASE_PROCESS_URL}#8-verify-and-close-out"
SNOWFLAKE_CDN_HOSTS: tuple[tuple[str, str], ...] = (
    ("preprod", "preprod.app.snowflake.com"),
    ("production", "app.snowflake.com"),
)
SNOWFLAKE_CDN_ASSET_PATHS: tuple[tuple[str, str], ...] = (
    ("static/css/index.css", "css"),
    ("static/js/index.js", "javascript"),
)
GITHUB_MILESTONES_URL = f"https://github.com/{STREAMLIT_REPO}/milestones"
GITHUB_TAGS_URL = f"https://github.com/{STREAMLIT_REPO}/tags"
GITHUB_RELEASES_URL = f"https://github.com/{STREAMLIT_REPO}/releases"
_HTTP_USER_AGENT = "st-issues-interrupt/1.0 (+https://github.com/streamlit/st-issues)"
_DOCS_LATEST_HEADING_RE = re.compile(r"Version\s+(\d+\.\d+\.\d+)\s*\(\s*latest\s*\)", re.IGNORECASE)
_DOCS_LATEST_VERSION_JSON_RE = re.compile(r'"LATEST_VERSION"\s*:\s*"(\d+\.\d+\.\d+)"')
_RELEASE_VERSION_RE = re.compile(r"^v?(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)")
GITHUB_ACTIONS_LOGIN = "github-actions[bot]"
BOT_PR_LOGINS = frozenset({"dependabot[bot]", GITHUB_ACTIONS_LOGIN})
MONITORED_INTERRUPT_REPOS: tuple[str, ...] = (
    "streamlit/gallery",
    "streamlit/component-template",
    "streamlit/streamlit-pdf",
    "streamlit/agent-skills",
    "streamlit/st-issues",
)
# Repos that are not fully monitored, but whose Dependabot and GitHub Actions PRs
# should still appear in the important-repos table. Repos already listed in
# MONITORED_INTERRUPT_REPOS are skipped during the extra fetch to avoid duplicates.
BOT_PR_INTERRUPT_REPOS: tuple[str, ...] = (
    "streamlit/docs",
    "streamlit/streamlit-pivot-table",
    "streamlit/streamlit-pdf",
    "streamlit/blank-app-template",
)

# Title prefix of the automated release PRs that bump the version identifiers
# (for example "[chore] Release v1.61.0").
RELEASE_PR_TITLE_PREFIX = "[chore] Release"

# Window used by the interrupt CI-check metric: newest commits on `develop`.
DEVELOP_COMMIT_WINDOW = 10
_FAILED_CHECK_CONCLUSIONS: frozenset[str] = frozenset({"failure", "timed_out", "startup_failure"})
_FAILED_STATUS_STATES: frozenset[str] = frozenset({"failure", "error"})

# Jobs that supply annotations for Interrupt rotation.
PYTHON_TESTS_WORKFLOW = "python-tests.yml"
PYTHON_UNIT_TESTS_MAX_JOB = "py-unit-tests (max)"
JS_TESTS_WORKFLOW = "js-tests.yml"
JS_UNIT_TESTS_JOB = "js-unit-tests"
JS_STATIC_CHECKS_JOB = "js-static-checks"
JS_TEST_SHARD_PREFIX = "js-test-shards ("
NIGHTLY_WORKFLOW = "nightly.yml"
_ANNOTATION_LEVEL_LABELS: dict[str, str] = {
    "failure": "error",
    "warning": "warning",
    "notice": "notice",
}
_ANNOTATION_LEVEL_SORT: dict[str, int] = {"error": 0, "warning": 1, "notice": 2}
_DEPENDABOT_SEVERITY_SORT: dict[str, int] = {"critical": 0, "high": 1, "medium": 2, "low": 3}
_DEPENDABOT_ALERT_COLUMNS: tuple[str, ...] = (
    "Severity",
    "Package",
    "Ecosystem",
    "Manifest",
    "Summary",
    "Advisory",
    "Patched",
    "Created",
    "URL",
)
_HEX_OBJECT_ID_RE = re.compile(r"0x[0-9a-fA-F]+")
_CI_TEST_ANNOTATION_COLUMNS: tuple[str, ...] = ("Level", "Job", "Message", "Location", "Count", "URL")


def _issue_row(issue: dict[str, Any], labels: set[str]) -> dict[str, Any]:
    return {
        "Title": issue["title"],
        "URL": issue["html_url"],
        "Created": issue["created_at"],
        "Author": issue["user"]["login"],
        "Labels": list(labels),
    }


def _is_streamlit_repo_pr(pr: dict[str, Any]) -> bool:
    return f"github.com/{STREAMLIT_REPO}/" in pr.get("html_url", "")


def _pr_row(pr: dict[str, Any], labels: set[str], author: str | None) -> dict[str, Any]:
    return {
        "Title": pr["title"],
        "URL": pr["html_url"],
        "Created": pr["created_at"],
        "Author": author,
        "Labels": list(labels),
    }


def _release_pr_row(pr: dict[str, Any], repo: str) -> dict[str, Any]:
    return {
        "Title": pr["title"],
        "Repository": repo,
        "URL": pr["html_url"],
        "Created": pr["created_at"],
        "Author": pr.get("user", {}).get("login"),
    }


def _http_get(url: str, *, accept: str | None = None) -> tuple[requests.Response | None, str | None]:
    headers = {"User-Agent": _HTTP_USER_AGENT}
    if accept:
        headers["Accept"] = accept
    try:
        response = requests.get(url, headers=headers, timeout=30)
    except Exception as exc:
        return None, f"Failed to fetch {url}: {exc}"
    if response.status_code != 200:
        return None, f"Failed to fetch {url}: HTTP {response.status_code}"
    return response, None


def _parse_pypi_streamlit_version(payload: dict[str, Any]) -> str | None:
    info = payload.get("info")
    if not isinstance(info, dict):
        return None
    version = info.get("version")
    if isinstance(version, str) and version.strip():
        return version.strip()
    return None


def _parse_docs_latest_version(html: str) -> str | None:
    heading_match = _DOCS_LATEST_HEADING_RE.search(html)
    if heading_match:
        return heading_match.group(1)
    json_match = _DOCS_LATEST_VERSION_JSON_RE.search(html)
    if json_match:
        return json_match.group(1)
    return None


def _fetch_pypi_streamlit_version() -> tuple[str | None, str | None]:
    response, error = _http_get(PYPI_STREAMLIT_JSON_URL, accept="application/json")
    if error or response is None:
        return None, error
    try:
        payload = response.json()
    except ValueError as exc:
        return None, f"Failed to parse PyPI JSON: {exc}"
    if not isinstance(payload, dict):
        return None, "Unexpected PyPI JSON payload."
    version = _parse_pypi_streamlit_version(payload)
    if version is None:
        return None, "Could not parse the latest Streamlit version from PyPI."
    return version, None


def _fetch_docs_latest_version() -> tuple[str | None, str | None]:
    response, error = _http_get(DOCS_RELEASE_NOTES_URL)
    if error or response is None:
        return None, error
    version = _parse_docs_latest_version(response.text)
    if version is None:
        return None, "Could not parse the latest version from the docs release notes."
    return version, None


def _monitored_pr_row(pr: dict[str, Any], repo: str) -> dict[str, Any]:
    return {
        "Repository": repo,
        "Title": pr["title"],
        "URL": pr["html_url"],
        "Created": pr["created_at"],
        "Updated": pr["updated_at"],
        "Author": pr.get("user", {}).get("login"),
        "Draft": pr.get("draft", False),
    }


@st.cache_data(ttl=60 * 10, max_entries=64, show_spinner=False, refresh_mode="background")
def get_interrupt_data_snapshot() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Fetch the open issue/PR snapshot used by the Interrupt Rotation page.

    Returns Streamlit issues, open ``streamlit/streamlit`` PRs, and open PRs from
    ``conda-forge/streamlit-feedstock`` (those also need to be merged as part of a
    Streamlit release).
    """
    issues = get_all_github_issues(state="open")
    prs = get_all_github_prs(state="open", repo=STREAMLIT_REPO)
    feedstock_prs = get_all_github_prs(state="open", repo=CONDA_FORGE_STREAMLIT_FEEDSTOCK)
    return issues, prs, feedstock_prs


@st.cache_data(ttl=60 * 10, max_entries=64, show_spinner=False, refresh_mode="background")
def get_monitored_repo_open_prs() -> pd.DataFrame:
    """Fetch open PRs from Streamlit-managed repos that the interrupt rotation should monitor.

    Includes every open PR in `MONITORED_INTERRUPT_REPOS`, plus Dependabot and GitHub Actions
    PRs from `BOT_PR_INTERRUPT_REPOS` (repos already fully monitored are not fetched twice).
    """
    rows: list[dict[str, Any]] = []
    fetched_repos: set[str] = set()

    for repo in MONITORED_INTERRUPT_REPOS:
        repo_prs = get_all_github_prs(state="open", repo=repo)
        rows.extend(_monitored_pr_row(pr, repo) for pr in repo_prs)
        fetched_repos.add(repo)

    for repo in BOT_PR_INTERRUPT_REPOS:
        if repo in fetched_repos:
            continue
        repo_prs = get_all_github_prs(state="open", repo=repo)
        rows.extend(_monitored_pr_row(pr, repo) for pr in repo_prs if pr.get("user", {}).get("login") in BOT_PR_LOGINS)
        fetched_repos.add(repo)

    monitored_prs = pd.DataFrame(rows)
    if monitored_prs.empty:
        return monitored_prs

    return monitored_prs.sort_values(
        by=["Updated", "Created", "Repository", "Title"],
        ascending=[False, False, True, True],
    ).reset_index(drop=True)


def _release_version_key(version: str) -> tuple[int, int] | None:
    """Return the major.minor key for a release version, ignoring the patch."""
    match = _RELEASE_VERSION_RE.match(version.strip())
    if match is None:
        return None
    return int(match.group("major")), int(match.group("minor"))


def _release_notes_are_behind(pypi_version: str | None, docs_version: str | None) -> bool:
    """Return whether docs release notes lag a newer minor or major PyPI release.

    Patch releases are not published in the release notes, so a PyPI version that
    stays on the same major.minor as the docs is not treated as outdated.
    """
    if not pypi_version or not docs_version:
        return False
    pypi_key = _release_version_key(pypi_version)
    docs_key = _release_version_key(docs_version)
    if pypi_key is None or docs_key is None:
        return pypi_version != docs_version
    return pypi_key > docs_key


@st.cache_data(ttl=60 * 10, max_entries=8, show_spinner=False, refresh_mode="background")
def get_docs_release_status() -> dict[str, str | bool | None]:
    """Compare the latest PyPI Streamlit version to the docs release notes.

    ``is_outdated`` is true only when PyPI is on a newer minor or major release.
    Patch releases do not get release notes, so a patch-only difference is ignored.
    """
    pypi_version, pypi_error = _fetch_pypi_streamlit_version()
    docs_version, docs_error = _fetch_docs_latest_version()
    errors = [error for error in (pypi_error, docs_error) if error]
    return {
        "pypi_version": pypi_version,
        "docs_version": docs_version,
        "error": " ".join(errors) if errors else None,
        "is_outdated": _release_notes_are_behind(pypi_version, docs_version),
    }


def _pypi_milestone_title(version: str) -> str:
    """Map a PyPI version like 1.63.0 to the GitHub milestone title 1.63."""
    parts = version.strip().lstrip("v").split(".")
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
        return f"{parts[0]}.{parts[1]}"
    return version.strip()


def _find_pypi_milestone(milestones: list[dict[str, Any]], pypi_version: str) -> dict[str, Any] | None:
    """Return the milestone for a PyPI version, preferring an exact title match."""
    exact: dict[str, Any] | None = None
    major_minor: dict[str, Any] | None = None
    target_major_minor = _pypi_milestone_title(pypi_version)
    normalized_pypi = pypi_version.strip().lstrip("v")
    for milestone in milestones:
        title = milestone.get("title")
        if not isinstance(title, str):
            continue
        normalized_title = title.strip().lstrip("v")
        if normalized_title == normalized_pypi:
            exact = milestone
        elif normalized_title == target_major_minor:
            major_minor = milestone
    return exact or major_minor


def _fetch_open_github_milestones() -> tuple[list[dict[str, Any]], str | None]:
    payload, error, _status = _request_json(
        f"https://api.github.com/repos/{STREAMLIT_REPO}/milestones",
        params={"state": "open", "per_page": 100},
    )
    if error:
        return [], error
    if not isinstance(payload, list):
        return [], "Unexpected GitHub milestones payload."
    return [item for item in payload if isinstance(item, dict)], None


@st.cache_data(ttl=60 * 10, max_entries=8, show_spinner=False, refresh_mode="background")
def get_pypi_milestone_status() -> dict[str, str | bool | int | None]:
    """Check whether the GitHub milestone for the latest PyPI version is still open."""
    pypi_version, pypi_error = _fetch_pypi_streamlit_version()
    empty: dict[str, str | bool | int | None] = {
        "pypi_version": pypi_version,
        "milestone_title": None,
        "milestone_url": None,
        "open_issue_count": None,
        "is_open": False,
        "error": pypi_error,
    }
    if pypi_error or not pypi_version:
        return empty

    milestones, milestone_error = _fetch_open_github_milestones()
    if milestone_error:
        empty["error"] = milestone_error
        return empty

    milestone = _find_pypi_milestone(milestones, pypi_version)
    if milestone is None:
        return empty

    title = milestone.get("title")
    url = milestone.get("html_url")
    open_issues = milestone.get("open_issues")
    return {
        "pypi_version": pypi_version,
        "milestone_title": title if isinstance(title, str) else _pypi_milestone_title(pypi_version),
        "milestone_url": url if isinstance(url, str) else GITHUB_MILESTONES_URL,
        "open_issue_count": open_issues if isinstance(open_issues, int) else None,
        "is_open": True,
        "error": None,
    }


def _snowflake_cdn_asset_url(host: str, version: str, asset_path: str) -> str:
    """Build the Snowflake CDN URL for a Streamlit static asset."""
    normalized_version = version.strip().lstrip("v")
    return f"https://{host}/static/streamlit/{normalized_version}/{asset_path}"


def _is_expected_cdn_content_type(content_type: str, expected_kind: str) -> bool:
    """Return whether an HTTP Content-Type header matches the expected asset kind."""
    mime_type = content_type.split(";", maxsplit=1)[0].strip().lower()
    if expected_kind == "css":
        return mime_type == "text/css"
    if expected_kind == "javascript":
        return mime_type in {"application/javascript", "text/javascript", "application/x-javascript"}
    return False


def _check_snowflake_cdn_asset(url: str, expected_kind: str) -> tuple[bool, str | None, str | None]:
    """Check whether a static asset is published on the Snowflake CDN.

    Returns ``(is_missing, missing_detail, fetch_error)``:
    - HTTP 200 with matching CSS/JS ``content-type`` -> ``(False, None, None)``
    - HTTP 403/404, or HTTP 200 with non-matching ``content-type`` (for example
      ``text/html``) -> ``(True, detail, None)``
    - Network failures or unexpected HTTP status codes -> ``(False, None, error)``
    """
    try:
        response = requests.head(
            url,
            headers={"User-Agent": _HTTP_USER_AGENT},
            timeout=30,
            allow_redirects=True,
        )
    except Exception as exc:
        return False, None, f"Failed to check {url}: {exc}"

    if response.status_code == 200:
        content_type = response.headers.get("content-type") or ""
        if _is_expected_cdn_content_type(content_type, expected_kind):
            return False, None, None
        mime_type = content_type.split(";", maxsplit=1)[0].strip() or "missing content-type"
        return True, f"HTTP 200, {mime_type}", None

    if response.status_code in {403, 404}:
        return True, f"HTTP {response.status_code}", None

    return False, None, f"Failed to check {url}: HTTP {response.status_code}"


@st.cache_data(ttl=60 * 10, max_entries=8, show_spinner=False, refresh_mode="background")
def get_snowflake_cdn_status() -> dict[str, Any]:
    """Check whether the latest PyPI Streamlit version is available on preprod and production Snowflake CDNs.

    Verifies both ``static/css/index.css`` and ``static/js/index.js`` on
    ``preprod.app.snowflake.com`` and ``app.snowflake.com`` for every release
    (including patch releases).
    """
    pypi_version, pypi_error = _fetch_pypi_streamlit_version()
    if pypi_error or not pypi_version:
        return {
            "pypi_version": pypi_version,
            "missing_assets": [],
            "environment_errors": {},
            "is_missing": False,
            "error": pypi_error,
        }

    checks = [
        (environment, host, asset_path, expected_kind, _snowflake_cdn_asset_url(host, pypi_version, asset_path))
        for environment, host in SNOWFLAKE_CDN_HOSTS
        for asset_path, expected_kind in SNOWFLAKE_CDN_ASSET_PATHS
    ]

    def _run_check(
        item: tuple[str, str, str, str, str],
    ) -> tuple[str, str, str, str, bool, str | None, str | None]:
        environment, host, asset_path, expected_kind, url = item
        is_missing, detail, fetch_error = _check_snowflake_cdn_asset(url, expected_kind)
        return environment, host, asset_path, url, is_missing, detail, fetch_error

    with ThreadPoolExecutor(max_workers=len(checks)) as executor:
        results = list(executor.map(_run_check, checks))

    missing_assets: list[dict[str, str]] = []
    errors: list[str] = []
    env_error_lists: dict[str, list[str]] = {}
    for environment, host, asset_path, url, is_missing, detail, fetch_error in results:
        if is_missing:
            missing_assets.append(
                {
                    "environment": environment,
                    "host": host,
                    "path": asset_path,
                    "url": url,
                    "detail": detail or "missing",
                }
            )
        if fetch_error:
            errors.append(fetch_error)
            env_error_lists.setdefault(environment, []).append(fetch_error)

    environment_errors = {env: " ".join(env_errors) for env, env_errors in env_error_lists.items()}

    return {
        "pypi_version": pypi_version,
        "missing_assets": missing_assets,
        "environment_errors": environment_errors,
        "is_missing": bool(missing_assets),
        "error": " ".join(errors) if errors else None,
    }


def _parse_anaconda_streamlit_versions(payload: dict[str, Any]) -> tuple[str | None, list[str]]:
    """Extract the latest version and all published versions from an Anaconda package payload."""
    raw_latest = payload.get("latest_version")
    latest_version = raw_latest.strip() if isinstance(raw_latest, str) and raw_latest.strip() else None
    raw_versions = payload.get("versions")
    versions: list[str] = []
    if isinstance(raw_versions, list):
        versions = [v.strip() for v in raw_versions if isinstance(v, str) and v.strip()]
    if latest_version is None and versions:
        latest_version = versions[-1]
    return latest_version, versions


def _fetch_anaconda_streamlit_versions() -> tuple[str | None, list[str], str | None]:
    response, error = _http_get(ANACONDA_STREAMLIT_API_URL, accept="application/json")
    if error or response is None:
        return None, [], error
    try:
        payload = response.json()
    except ValueError as exc:
        return None, [], f"Failed to parse Anaconda JSON: {exc}"
    if not isinstance(payload, dict):
        return None, [], "Unexpected Anaconda JSON payload."
    latest_version, versions = _parse_anaconda_streamlit_versions(payload)
    if latest_version is None and not versions:
        return None, [], "Could not parse Streamlit versions from the Anaconda API."
    return latest_version, versions, None


@st.cache_data(ttl=60 * 10, max_entries=8, show_spinner=False, refresh_mode="background")
def get_anaconda_release_status() -> dict[str, str | bool | None]:
    """Check whether the latest PyPI Streamlit version is available on the Anaconda `anaconda` channel."""
    pypi_version, pypi_error = _fetch_pypi_streamlit_version()
    if pypi_error or not pypi_version:
        return {
            "pypi_version": pypi_version,
            "anaconda_version": None,
            "is_missing": False,
            "error": pypi_error,
        }

    anaconda_version, versions, anaconda_error = _fetch_anaconda_streamlit_versions()
    if anaconda_error:
        return {
            "pypi_version": pypi_version,
            "anaconda_version": anaconda_version,
            "is_missing": False,
            "error": anaconda_error,
        }

    normalized_pypi = pypi_version.strip().lstrip("v")
    published_versions = {version.strip().lstrip("v") for version in versions}
    if anaconda_version:
        published_versions.add(anaconda_version.strip().lstrip("v"))

    return {
        "pypi_version": pypi_version,
        "anaconda_version": anaconda_version,
        "is_missing": normalized_pypi not in published_versions,
        "error": None,
    }


def _fetch_github_tag_exists(tag: str) -> tuple[bool, str | None]:
    """Return ``(exists, error)`` for an exact Git tag in ``streamlit/streamlit``."""
    payload, error, status = _request_json(
        f"https://api.github.com/repos/{STREAMLIT_REPO}/git/ref/tags/{tag}",
        expected_statuses={200, 404},
    )
    if status == 404:
        return False, None
    if error:
        return False, error
    expected_ref = f"refs/tags/{tag}"
    if isinstance(payload, dict):
        return payload.get("ref") == expected_ref, None
    if isinstance(payload, list):
        return any(isinstance(item, dict) and item.get("ref") == expected_ref for item in payload), None
    return False, "Unexpected GitHub tag ref payload."


def _fetch_github_release_info(tag: str) -> tuple[bool, str | None, str | None]:
    """Return ``(exists, release_url, error)`` for a published GitHub release."""
    payload, error, status = _request_json(
        f"https://api.github.com/repos/{STREAMLIT_REPO}/releases/tags/{tag}",
        expected_statuses={200, 404},
    )
    if status == 404:
        return False, None, None
    if error:
        return False, None, error
    if not isinstance(payload, dict):
        return False, None, "Unexpected GitHub release payload."
    if payload.get("draft"):
        return False, None, None
    html_url = payload.get("html_url")
    release_url = html_url if isinstance(html_url, str) and html_url else f"{GITHUB_RELEASES_URL}/tag/{tag}"
    return True, release_url, None


@st.cache_data(ttl=60 * 10, max_entries=8, show_spinner=False, refresh_mode="background")
def get_github_release_status() -> dict[str, Any]:
    """Check whether the GitHub tag and published GitHub release exist for the latest PyPI version."""
    pypi_version, pypi_error = _fetch_pypi_streamlit_version()
    if pypi_error or not pypi_version:
        return {
            "pypi_version": pypi_version,
            "tag_name": None,
            "tag_url": None,
            "tag_exists": False,
            "tag_error": pypi_error,
            "release_exists": False,
            "release_url": None,
            "release_error": pypi_error,
            "is_missing": False,
            "error": pypi_error,
        }

    tag_name = pypi_version.strip().lstrip("v")
    tag_exists, tag_error = _fetch_github_tag_exists(tag_name)
    release_exists, release_url, release_error = _fetch_github_release_info(tag_name)

    errors = [err for err in (tag_error, release_error) if err]
    tag_missing = not tag_exists and tag_error is None
    release_missing = not release_exists and release_error is None
    return {
        "pypi_version": pypi_version,
        "tag_name": tag_name,
        "tag_url": f"https://github.com/{STREAMLIT_REPO}/tree/{tag_name}",
        "tag_exists": tag_exists,
        "tag_error": tag_error,
        "release_exists": release_exists,
        "release_url": release_url or f"{GITHUB_RELEASES_URL}/tag/{tag_name}",
        "release_error": release_error,
        "is_missing": tag_missing or release_missing,
        "error": " ".join(errors) if errors else None,
    }


def build_release_checks_table(
    *,
    github_release_status: dict[str, Any],
    docs_status: dict[str, str | bool | None],
    milestone_status: dict[str, str | bool | int | None],
    cdn_status: dict[str, Any],
    anaconda_status: dict[str, str | bool | None],
) -> pd.DataFrame:
    """Build a summary table of post-release checks for the latest PyPI Streamlit version."""
    rows: list[dict[str, str]] = []

    # 1. GitHub tag
    gh_pypi = github_release_status.get("pypi_version")
    tag_name = github_release_status.get("tag_name")
    tag_url = github_release_status.get("tag_url") or GITHUB_TAGS_URL
    if github_release_status.get("tag_exists") and isinstance(tag_name, str):
        rows.append(
            {
                "Check": "GitHub tag",
                "Status": ":green-badge[:material/check: Exists]",
                "Details": f"Tag [`{tag_name}`]({tag_url}) exists on `{STREAMLIT_REPO}`",
            }
        )
    elif github_release_status.get("tag_error") or not isinstance(gh_pypi, str):
        rows.append(
            {
                "Check": "GitHub tag",
                "Status": ":gray-badge[:material/help: Error]",
                "Details": f"Could not verify [GitHub tags]({GITHUB_TAGS_URL})",
            }
        )
    else:
        rows.append(
            {
                "Check": "GitHub tag",
                "Status": ":red-badge[:material/close: Missing]",
                "Details": (
                    f"Tag `{tag_name}` not found ([tags]({GITHUB_TAGS_URL}), "
                    f"[process]({RELEASE_PROCESS_TAG_SECTION_URL}))"
                ),
            }
        )

    # 2. GitHub release
    release_url = github_release_status.get("release_url") or GITHUB_RELEASES_URL
    if github_release_status.get("release_exists") and isinstance(tag_name, str):
        rows.append(
            {
                "Check": "GitHub release",
                "Status": ":green-badge[:material/check: Published]",
                "Details": f"Release [`{tag_name}`]({release_url}) published on `{STREAMLIT_REPO}`",
            }
        )
    elif github_release_status.get("release_error") or not isinstance(gh_pypi, str):
        rows.append(
            {
                "Check": "GitHub release",
                "Status": ":gray-badge[:material/help: Error]",
                "Details": f"Could not verify [GitHub releases]({GITHUB_RELEASES_URL})",
            }
        )
    else:
        rows.append(
            {
                "Check": "GitHub release",
                "Status": ":red-badge[:material/close: Missing]",
                "Details": (
                    f"Release `{tag_name}` not published ([releases]({GITHUB_RELEASES_URL}), "
                    f"[process]({RELEASE_PROCESS_PUBLISH_SECTION_URL}))"
                ),
            }
        )

    # 3. GitHub release milestone
    milestone_pypi = milestone_status.get("pypi_version")
    if milestone_status.get("is_open"):
        title = milestone_status.get("milestone_title")
        url = milestone_status.get("milestone_url") or GITHUB_MILESTONES_URL
        open_issues = milestone_status.get("open_issue_count")
        open_text = ""
        if isinstance(open_issues, int):
            word = "issue" if open_issues == 1 else "issues"
            open_text = f" ({open_issues} open {word})"
        rows.append(
            {
                "Check": "GitHub milestone",
                "Status": ":red-badge[:material/close: Open]",
                "Details": f"[`{title}` milestone]({url}) is still open{open_text}",
            }
        )
    elif milestone_status.get("error") or not isinstance(milestone_pypi, str):
        rows.append(
            {
                "Check": "GitHub milestone",
                "Status": ":gray-badge[:material/help: Error]",
                "Details": f"Could not verify [GitHub milestones]({GITHUB_MILESTONES_URL})",
            }
        )
    else:
        milestone_label = _pypi_milestone_title(milestone_pypi)
        rows.append(
            {
                "Check": "GitHub milestone",
                "Status": ":green-badge[:material/check: Closed]",
                "Details": f"`{milestone_label}` milestone is closed ([milestones]({GITHUB_MILESTONES_URL}))",
            }
        )

    # 4. Docs release notes
    docs_pypi = docs_status.get("pypi_version")
    docs_version = docs_status.get("docs_version")
    if docs_status.get("is_outdated"):
        rows.append(
            {
                "Check": "Docs release notes",
                "Status": ":red-badge[:material/close: Behind]",
                "Details": (
                    f"[Release notes]({DOCS_RELEASE_NOTES_URL}) list `{docs_version}` instead of `{docs_pypi}` "
                    f"([process]({RELEASE_PROCESS_DOCS_SECTION_URL}))"
                ),
            }
        )
    elif docs_status.get("error") or not isinstance(docs_pypi, str):
        rows.append(
            {
                "Check": "Docs release notes",
                "Status": ":gray-badge[:material/help: Error]",
                "Details": f"Could not verify [release notes]({DOCS_RELEASE_NOTES_URL})",
            }
        )
    else:
        patch_note = " (patch release)" if docs_version and docs_version != docs_pypi else ""
        rows.append(
            {
                "Check": "Docs release notes",
                "Status": ":green-badge[:material/check: Up to date]",
                "Details": f"`{docs_version}` on [release notes]({DOCS_RELEASE_NOTES_URL}){patch_note}",
            }
        )

    # 5 & 6. Snowflake CDN (preprod and production)
    cdn_pypi = cdn_status.get("pypi_version")
    cdn_missing_assets = cdn_status.get("missing_assets") or []
    cdn_env_errors = cdn_status.get("environment_errors") or {}
    for environment, host in SNOWFLAKE_CDN_HOSTS:
        check_label = f"Snowflake CDN ({environment})"
        env_missing = [asset for asset in cdn_missing_assets if asset.get("environment") == environment]
        env_error = cdn_env_errors.get(environment)
        if env_missing:
            missing_summary = ", ".join(
                f"[`{asset['path'].rsplit('/', maxsplit=1)[-1]}`]({asset['url']}) ({asset['detail']})"
                for asset in env_missing
            )
            rows.append(
                {
                    "Check": check_label,
                    "Status": ":red-badge[:material/close: Missing]",
                    "Details": f"Missing {missing_summary} ([process]({RELEASE_PROCESS_CDN_SECTION_URL}))",
                }
            )
        elif env_error or not isinstance(cdn_pypi, str):
            rows.append(
                {
                    "Check": check_label,
                    "Status": ":gray-badge[:material/help: Error]",
                    "Details": f"Could not check `{host}`",
                }
            )
        else:
            asset_links = " and ".join(
                f"[`{path.rsplit('/', maxsplit=1)[-1]}`]({_snowflake_cdn_asset_url(host, cdn_pypi, path)})"
                for path, _kind in SNOWFLAKE_CDN_ASSET_PATHS
            )
            rows.append(
                {
                    "Check": check_label,
                    "Status": ":green-badge[:material/check: Available]",
                    "Details": f"{asset_links} on `{host}`",
                }
            )

    # 7. Anaconda channel
    anaconda_pypi = anaconda_status.get("pypi_version")
    anaconda_version = anaconda_status.get("anaconda_version")
    if anaconda_status.get("is_missing"):
        latest_detail = f"latest is `{anaconda_version}`" if anaconda_version else "version not listed yet"
        rows.append(
            {
                "Check": "Anaconda channel",
                "Status": ":orange-badge[:material/warning: Missing]",
                "Details": (
                    f"[Anaconda channel]({ANACONDA_STREAMLIT_OVERVIEW_URL}) {latest_detail} "
                    f"([process]({RELEASE_PROCESS_CLOSEOUT_SECTION_URL}))"
                ),
            }
        )
    elif anaconda_status.get("error") or not isinstance(anaconda_pypi, str):
        rows.append(
            {
                "Check": "Anaconda channel",
                "Status": ":gray-badge[:material/help: Error]",
                "Details": f"Could not check [Anaconda channel]({ANACONDA_STREAMLIT_OVERVIEW_URL})",
            }
        )
    else:
        rows.append(
            {
                "Check": "Anaconda channel",
                "Status": ":green-badge[:material/check: Available]",
                "Details": f"`{anaconda_pypi}` on [Anaconda channel]({ANACONDA_STREAMLIT_OVERVIEW_URL})",
            }
        )

    return pd.DataFrame(rows, columns=["Check", "Status", "Details"])


def _build_interrupt_action_items(
    issues: list[dict[str, Any]],
    prs: list[dict[str, Any]],
    since_date: date,
    feedstock_prs: list[dict[str, Any]],
) -> dict[str, pd.DataFrame]:
    needs_triage: list[dict[str, Any]] = []
    missing_label_issues: list[dict[str, Any]] = []
    waiting_for_team_response: list[dict[str, Any]] = []
    unprioritized: list[dict[str, Any]] = []
    high_priority_bugs: list[dict[str, Any]] = []
    bugs_without_repro: list[dict[str, Any]] = []
    missing_label_prs: list[dict[str, Any]] = []
    needs_approval_prs: list[dict[str, Any]] = []
    ready_for_review: list[dict[str, Any]] = []
    bot_prs: list[dict[str, Any]] = []
    release_prs: list[dict[str, Any]] = []

    for issue in issues:
        if "pull_request" in issue:
            continue

        labels = {label["name"] for label in issue["labels"]}
        issue_common = _issue_row(issue, labels)

        if "status:needs-triage" in labels:
            needs_triage.append(
                {
                    "Title": issue_common["Title"],
                    "URL": issue_common["URL"],
                    "Author": issue_common["Author"],
                    "Created": issue_common["Created"],
                }
            )

        if not any(label.startswith(("feature:", "area:")) or label == "type:kudos" for label in labels):
            missing_label_issues.append(issue_common)

        if "status:awaiting-team-response" in labels:
            waiting_for_team_response.append(issue_common)

        if "type:bug" in labels and "status:confirmed" in labels:
            has_priority = any(label.startswith("priority:P") for label in labels)
            if not has_priority:
                unprioritized.append(
                    {
                        "Title": issue_common["Title"],
                        "URL": issue_common["URL"],
                        "Created": issue_common["Created"],
                        "Author": issue_common["Author"],
                    }
                )

            if any(label in {"priority:P0", "priority:P1", "priority:P2"} for label in labels):
                priority = next((label for label in labels if label.startswith("priority:P")), "Unknown")
                high_priority_bugs.append(
                    {
                        "Title": issue_common["Title"],
                        "URL": issue_common["URL"],
                        "Created": issue_common["Created"],
                        "Assignees": [assignee["login"] for assignee in issue.get("assignees", [])],
                        "Priority": priority,
                        "Labels": issue_common["Labels"],
                        "Author": issue_common["Author"],
                    }
                )

            # Multipage app bugs are not easy to reproduce in the issues app.
            if "feature:multipage-apps" not in labels:
                created_at = datetime.fromisoformat(issue["created_at"]).date()
                if created_at >= since_date and not get_reproducible_example_exists(issue["number"]):
                    bugs_without_repro.append(
                        {
                            "Title": issue_common["Title"],
                            "URL": issue_common["URL"],
                            "Created": issue_common["Created"],
                            "Author": issue_common["Author"],
                        }
                    )

    for pr in prs:
        author = pr.get("user", {}).get("login")
        labels = {label["name"] for label in pr["labels"]}

        # Mirrors the GitHub search `is:pr "[chore] Release" author:app/github-actions is:open`,
        # where `app/github-actions` is the `github-actions[bot]` login in the REST payload.
        is_release_pr = (
            author == GITHUB_ACTIONS_LOGIN
            and pr["title"].startswith(RELEASE_PR_TITLE_PREFIX)
            and _is_streamlit_repo_pr(pr)
        )
        if is_release_pr:
            release_prs.append(_release_pr_row(pr, STREAMLIT_REPO))
        elif author and author.endswith("[bot]") and "do-not-merge" not in labels and _is_streamlit_repo_pr(pr):
            # Dependabot, github-actions, and other bots from streamlit/streamlit only.
            # Release PRs are listed separately above; docs bot PRs are in important repos.
            bot_prs.append(
                {
                    "Title": pr["title"],
                    "URL": pr["html_url"],
                    "Created": pr["created_at"],
                    "Author": author,
                }
            )

        if not author or not is_community_author(author):
            continue

        pr_common = _pr_row(pr, labels, author)
        has_change = any(label.startswith("change:") for label in labels)
        has_impact = any(label.startswith("impact:") for label in labels)

        if not has_change or not has_impact:
            missing_label_prs.append(pr_common)

        has_required_labels = "change:feature" in labels and "impact:users" in labels
        has_status_labels = (
            "status:needs-product-approval" in labels or "status:product-approved" in labels or "do-not-merge" in labels
        )
        if has_required_labels and not has_status_labels:
            needs_approval_prs.append(pr_common)

        if pr.get("draft", False):
            continue
        if "[WIP]" in pr.get("title", "").upper():
            continue
        blocking_labels = {
            "do-not-merge",
            "status:needs-product-approval",
            "status:awaiting-user-response",
        }
        if any(label in blocking_labels for label in labels):
            continue
        if not has_change or not has_impact:
            continue

        ready_for_review.append(
            {
                "Title": pr_common["Title"],
                "URL": pr_common["URL"],
                "Assignees": [assignee["login"] for assignee in pr.get("assignees", [])],
                "Created": pr_common["Created"],
                "Updated": pr["updated_at"],
                "Labels": pr_common["Labels"],
                "Author": author,
            }
        )

    release_prs.extend(_release_pr_row(pr, CONDA_FORGE_STREAMLIT_FEEDSTOCK) for pr in feedstock_prs)
    release_prs_df = pd.DataFrame(release_prs)
    if not release_prs_df.empty:
        release_prs_df = release_prs_df.sort_values(
            by=["Created", "Title"],
            ascending=[False, True],
        ).reset_index(drop=True)

    return {
        "needs_triage": pd.DataFrame(needs_triage),
        "missing_labels_issues": pd.DataFrame(missing_label_issues),
        "waiting_for_team_response": pd.DataFrame(waiting_for_team_response),
        "unprioritized_bugs": pd.DataFrame(unprioritized),
        "high_priority_bugs": pd.DataFrame(high_priority_bugs),
        "missing_labels_prs": pd.DataFrame(missing_label_prs),
        "prs_needing_approval": pd.DataFrame(needs_approval_prs),
        "open_bot_prs": pd.DataFrame(bot_prs),
        "open_release_prs": release_prs_df,
        "community_prs_ready_for_review": pd.DataFrame(ready_for_review),
        "confirmed_bugs_without_repro": pd.DataFrame(bugs_without_repro),
    }


@st.cache_data(ttl=60 * 5, max_entries=64, show_spinner=False, refresh_mode="background")
def build_interrupt_action_items(since_date: date) -> dict[str, pd.DataFrame]:
    """Build all interrupt action-item tables from a shared issue/PR snapshot."""
    issues, prs, feedstock_prs = get_interrupt_data_snapshot()
    return _build_interrupt_action_items(
        issues=issues,
        prs=prs,
        since_date=since_date,
        feedstock_prs=feedstock_prs,
    )


@st.cache_data(
    ttl=60 * 60 * 6, show_spinner="Fetching python test coverage...", refresh_mode="background"
)  # cache for 6 hours
def get_python_test_coverage_metrics(since_date: date) -> tuple[float, float]:
    """Get the python test coverage and the change over a period."""
    runs_in_period = fetch_workflow_runs("python-tests.yml", since=since_date)

    def get_coverage(run_id: int) -> float:
        artifacts = fetch_artifacts(run_id)
        artifact = next((a for a in artifacts if a["name"] == "combined_coverage_json"), None)
        if not artifact:
            return 0.0
        content = download_artifact(artifact["archive_download_url"])
        if not content:
            return 0.0
        with ZipFile(BytesIO(content)) as z:
            with z.open("coverage.json") as f:
                data = json.load(f)
                return data["totals"]["percent_covered"]

    if not runs_in_period:
        # If there are no runs in the selected period, just get the latest one
        # to show the current coverage.
        latest_run = fetch_workflow_runs("python-tests.yml", limit=1)
        if not latest_run:
            return 0.0, 0.0
        latest_coverage = get_coverage(latest_run[0]["id"])
        return latest_coverage, 0.0

    latest_coverage = get_coverage(runs_in_period[0]["id"])

    if len(runs_in_period) < 2:
        return latest_coverage, 0.0

    oldest_coverage = get_coverage(runs_in_period[-1]["id"])

    return latest_coverage, latest_coverage - oldest_coverage


@st.cache_data(
    ttl=60 * 60 * 6, show_spinner="Fetching frontend test coverage...", refresh_mode="background"
)  # cache for 6 hours
def get_frontend_test_coverage_metrics(since_date: date) -> tuple[float, float]:
    """Get the frontend test coverage and the change over a period."""
    runs_in_period = fetch_workflow_runs("js-tests.yml", since=since_date)

    def get_coverage(run_id: int) -> float:
        artifacts = fetch_artifacts(run_id)
        artifact = next((a for a in artifacts if a["name"] == "vitest_coverage_json"), None)
        if not artifact:
            return 0.0
        content = download_artifact(artifact["archive_download_url"])
        if not content:
            return 0.0
        with ZipFile(BytesIO(content)) as z:
            json_file = next((f for f in z.namelist() if f.endswith(".json")), None)
            if json_file:
                with z.open(json_file) as f:
                    data = json.load(f)
                    return data.get("total", {}).get("lines", {}).get("pct", 0.0)
        return 0.0

    if not runs_in_period:
        # If there are no runs in the selected period, just get the latest one
        # to show the current coverage.
        latest_run = fetch_workflow_runs("js-tests.yml", limit=1)
        if not latest_run:
            return 0.0, 0.0
        latest_coverage = get_coverage(latest_run[0]["id"])
        return latest_coverage, 0.0

    latest_coverage = get_coverage(runs_in_period[0]["id"])

    if len(runs_in_period) < 2:
        return latest_coverage, 0.0

    oldest_coverage = get_coverage(runs_in_period[-1]["id"])

    return latest_coverage, latest_coverage - oldest_coverage


@st.cache_data(ttl=60 * 60 * 6, show_spinner="Fetching wheel size...", refresh_mode="background")  # cache for 6 hours
def get_wheel_size_metrics(since_date: date) -> tuple[int, int]:
    """Get the wheel size and the change over a period."""
    runs_in_period = fetch_workflow_runs("pr-preview.yml", since=since_date)

    def get_size(run_id: int) -> int:
        artifacts = fetch_artifacts(run_id)
        artifact = next((a for a in artifacts if a["name"] == "whl_file"), None)
        return artifact["size_in_bytes"] if artifact else 0

    if not runs_in_period:
        # If there are no runs in the selected period, just get the latest one
        # to show the current wheel size.
        latest_run = fetch_workflow_runs("pr-preview.yml", limit=1)
        if not latest_run:
            return 0, 0
        latest_size = get_size(latest_run[0]["id"])
        return latest_size, 0

    latest_size = get_size(runs_in_period[0]["id"])

    if len(runs_in_period) < 2:
        return latest_size, 0

    oldest_size = get_size(runs_in_period[-1]["id"])

    return latest_size, latest_size - oldest_size


@st.cache_data(
    ttl=60 * 60 * 6, show_spinner="Fetching bundle size metrics...", refresh_mode="background"
)  # cache for 6 hours
def get_bundle_size_metrics(since_date: date) -> tuple[int, int, int, int]:
    """Get the total and entry gzip size and the change over a period.

    Returns: (total_gzip, total_gzip_change, entry_gzip, entry_gzip_change).
    """
    runs_in_period = fetch_workflow_runs("pr-preview.yml", since=since_date)

    def get_sizes(run_id: int) -> tuple[int, int]:
        artifacts = fetch_artifacts(run_id)
        artifact = next((a for a in artifacts if a["name"] == "bundle_analysis_json"), None)

        if not artifact:
            return 0, 0

        content = download_artifact(artifact["archive_download_url"])
        if not content:
            return 0, 0

        try:
            with ZipFile(BytesIO(content)) as z:
                for name in z.namelist():
                    if name.endswith(".json"):
                        with z.open(name) as f:
                            bundle_data = json.load(f)
                            total_gzip = 0
                            entry_gzip = 0

                            for item in bundle_data:
                                total_gzip += item.get("gzipSize", 0)
                                if item.get("isEntry"):
                                    entry_gzip += item.get("gzipSize", 0)

                            return total_gzip, entry_gzip
        except Exception:
            return 0, 0

        return 0, 0

    if not runs_in_period:
        # If there are no runs in the selected period, just get the latest one
        latest_run = fetch_workflow_runs("pr-preview.yml", limit=1)
        if not latest_run:
            return 0, 0, 0, 0
        latest_total, latest_entry = get_sizes(latest_run[0]["id"])
        return latest_total, 0, latest_entry, 0

    latest_total, latest_entry = get_sizes(runs_in_period[0]["id"])

    if len(runs_in_period) < 2:
        return latest_total, 0, latest_entry, 0

    oldest_total, oldest_entry = get_sizes(runs_in_period[-1]["id"])

    return (
        latest_total,
        latest_total - oldest_total,
        latest_entry,
        latest_entry - oldest_entry,
    )


@st.cache_data(ttl=60 * 60 * 6, max_entries=64, show_spinner=False, refresh_mode="background")
def _load_playwright_test_stats(run_id: int) -> dict[str, Any] | None:
    """Download and parse the Playwright test-stats JSON for a workflow run."""
    artifacts = fetch_artifacts(run_id)
    artifact = next((a for a in artifacts if a["name"].startswith("playwright_test_stats")), None)
    if not artifact:
        return None
    content = download_artifact(artifact["archive_download_url"])
    if not content:
        return None
    try:
        with ZipFile(BytesIO(content)) as z:
            for name in z.namelist():
                if name.endswith(".json"):
                    with z.open(name) as f:
                        data = json.load(f)
                        return data if isinstance(data, dict) else None
    except Exception:
        return None
    return None


def _check_failed(check: dict[str, Any]) -> bool | None:
    """Return True if the check failed, False if it passed, None if it should be ignored."""
    kind = check.get("kind")
    if kind == "check_run":
        if check.get("status") != "completed":
            return None
        conclusion = check.get("conclusion")
        if conclusion in _FAILED_CHECK_CONCLUSIONS:
            return True
        if conclusion == "success":
            return False
        return None
    if kind == "status":
        state = check.get("state")
        if state in _FAILED_STATUS_STATES:
            return True
        if state == "success":
            return False
        return None
    return None


def _compute_ci_failed_check_metrics(
    commits: list[dict[str, Any]],
) -> tuple[float, int, int]:
    """Compute the failed-check rate across GitHub checks on the given commits.

    `commits` is newest-first. Returns (percentage, failing_check_count, total_check_count).
    """
    failing = 0
    total = 0
    for commit in commits:
        for check in commit.get("checks") or []:
            if check.get("kind") == "check_run":
                # GitHub prefixes jobs in reusable workflows with the caller job name.
                name = str(check.get("name") or "").rsplit(" / ", 1)[-1]
                if name in {JS_STATIC_CHECKS_JOB, "plan-playwright-shards"} or name.startswith(
                    (JS_TEST_SHARD_PREFIX, "playwright-shard (")
                ):
                    continue
            outcome = _check_failed(check)
            if outcome is None:
                continue
            total += 1
            if outcome:
                failing += 1

    if total == 0:
        return 0.0, 0, 0
    return 100.0 * failing / total, failing, total


@st.cache_data(
    ttl=60 * 60 * 6, show_spinner="Fetching failed CI checks...", refresh_mode="background"
)  # cache for 6 hours
def get_ci_failing_test_run_metrics(_result_version: int = 3) -> tuple[float, int, int]:
    """Get the failed-check rate on develop, using aggregate checks for sharded suites."""
    _ = _result_version  # Invalidate the result when the check count changes.
    commits = fetch_develop_commit_checks(limit=DEVELOP_COMMIT_WINDOW)
    return _compute_ci_failed_check_metrics(commits)


def _compute_nightly_run_metrics(runs: list[dict[str, Any]]) -> tuple[float, int, int]:
    """Compute failed `nightly.yml` runs among completed eligible runs.

    Skipped, cancelled, and in-progress runs are ignored. Returns
    (percentage, failing_count, total_eligible_count).
    """
    failing = 0
    total = 0
    for run in runs:
        if run.get("status") not in {None, "completed"}:
            continue
        conclusion = run.get("conclusion")
        if conclusion in _FAILED_CHECK_CONCLUSIONS:
            total += 1
            failing += 1
        elif conclusion == "success":
            total += 1
    if total == 0:
        return 0.0, 0, 0
    return 100.0 * failing / total, failing, total


@st.cache_data(ttl=60 * 60 * 6, show_spinner=False, refresh_mode="background")
def get_nightly_run_metrics(since_date: date) -> tuple[float, int, int]:
    """Failed `nightly.yml` runs on `develop` in the selected timeframe."""
    runs = fetch_workflow_runs(NIGHTLY_WORKFLOW, since=since_date, status=None)
    return _compute_nightly_run_metrics(runs)


@st.cache_data(
    ttl=60 * 60 * 6, show_spinner="Fetching Playwright test count...", refresh_mode="background"
)  # cache for 6 hours
def get_playwright_test_count_metrics(since_date: date) -> tuple[int, int]:
    """Get the Playwright E2E test count and the change over a period."""
    runs_in_period = fetch_workflow_runs("playwright.yml", since=since_date)

    def get_test_count(run_id: int) -> int:
        data = _load_playwright_test_stats(run_id)
        if not data:
            return 0
        return int(data.get("summary", {}).get("total_tests", 0) or 0)

    if not runs_in_period:
        latest_run = fetch_workflow_runs("playwright.yml", limit=1)
        if not latest_run:
            return 0, 0
        latest_count = get_test_count(latest_run[0]["id"])
        return latest_count, 0

    latest_count = get_test_count(runs_in_period[0]["id"])

    if len(runs_in_period) < 2:
        return latest_count, 0

    oldest_count = get_test_count(runs_in_period[-1]["id"])

    return latest_count, latest_count - oldest_count


def _playwright_memory_mb_and_median_s(stats: dict[str, Any] | None) -> tuple[float, float]:
    """Extract total RSS memory (MB) and median test duration (seconds)."""
    if not stats:
        return 0.0, 0.0
    memory = stats.get("memory")
    duration = stats.get("duration")
    memory_mb = memory.get("total_rss_mb", 0) if isinstance(memory, dict) else 0
    median_s = duration.get("median_duration_seconds", 0) if isinstance(duration, dict) else 0
    return float(memory_mb or 0), float(median_s or 0)


def _latest_and_oldest_playwright_stats(
    runs: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None]:
    """Return the newest stats, oldest stats, and oldest stats with comparable memory."""
    for index, run in enumerate(runs):
        stats = _load_playwright_test_stats(run["id"])
        if stats:
            latest = stats
            older_runs = runs[index + 1 :]
            break
    else:
        return None, None, None

    runner_count = get_runner_count(latest)
    oldest = None
    oldest_memory = None
    for run in reversed(older_runs):
        stats = _load_playwright_test_stats(run["id"])
        if stats:
            if oldest is None:
                oldest = stats
            if get_runner_count(stats) == runner_count and _playwright_memory_mb_and_median_s(stats)[0] > 0:
                oldest_memory = stats
                break
    return latest, oldest or latest, oldest_memory


class PlaywrightResourceMetrics(NamedTuple):
    """Resource metrics and changes for the latest successful Playwright run."""

    memory_mb: float
    memory_delta_mb: float | None
    median_s: float
    median_delta_s: float
    runner_count: int


@st.cache_data(ttl=60 * 60 * 6, show_spinner="Fetching Playwright E2E metrics...", refresh_mode="background")
def get_playwright_e2e_resource_metrics(since_date: date) -> PlaywrightResourceMetrics:
    """Compare the latest Playwright run with the oldest eligible runs in the window."""
    runs_in_period = fetch_workflow_runs("playwright.yml", since=since_date)
    if not runs_in_period:
        runs_in_period = fetch_workflow_runs("playwright.yml", limit=1)

    latest_stats, oldest_stats, oldest_memory_stats = _latest_and_oldest_playwright_stats(runs_in_period)
    if latest_stats is None:
        return PlaywrightResourceMetrics(0.0, None, 0.0, 0.0, 0)

    latest_memory, latest_median = _playwright_memory_mb_and_median_s(latest_stats)
    _, oldest_median = _playwright_memory_mb_and_median_s(oldest_stats)
    oldest_memory, _ = _playwright_memory_mb_and_median_s(oldest_memory_stats)
    return PlaywrightResourceMetrics(
        latest_memory,
        latest_memory - oldest_memory if latest_memory > 0 and oldest_memory > 0 else None,
        latest_median,
        latest_median - oldest_median,
        get_runner_count(latest_stats),
    )


def get_bug_metrics(since_date: date) -> tuple[int, int]:
    """Get the total number of open bugs and closed bugs in the period.

    Returns:
        Tuple of (open_bug_count, closed_bugs_in_period)
    """
    all_issues = get_all_github_issues(state="all")
    open_bugs = 0
    closed_bugs_in_period = 0

    for i in all_issues:
        if "pull_request" in i:
            continue
        labels = {label["name"] for label in i["labels"]}
        if "type:bug" not in labels:
            continue

        if i["state"] == "open":
            open_bugs += 1
        elif i.get("closed_at"):
            closed_at = datetime.fromisoformat(i["closed_at"])
            if closed_at.date() >= since_date:
                closed_bugs_in_period += 1

    return open_bugs, closed_bugs_in_period


@st.cache_data(ttl=60 * 10, max_entries=64, show_spinner=False, refresh_mode="background")
def get_reported_bugs(since_date: date) -> pd.DataFrame:
    """Get all bugs (`type:bug`) reported in the given timeframe, regardless of state.

    Includes both open and closed issues, filtered by their creation date.
    """
    all_issues = get_all_github_issues(state="all")

    rows: list[dict[str, Any]] = []
    for issue in all_issues:
        if "pull_request" in issue:
            continue
        labels = {label["name"] for label in issue["labels"]}
        if "type:bug" not in labels:
            continue
        created_at = datetime.fromisoformat(issue["created_at"]).date()
        if created_at < since_date:
            continue
        rows.append(
            {
                "Title": issue["title"],
                "URL": issue["html_url"],
                "State": [issue["state"]],
                "Priority": sorted(label for label in labels if label.startswith("priority:P")),
                "Confirmed": "status:confirmed" in labels,
                "Created": issue["created_at"],
                "Author": issue["user"]["login"],
                "Labels": list(labels),
            }
        )

    reported_bugs = pd.DataFrame(rows)
    if reported_bugs.empty:
        return reported_bugs

    return reported_bugs.sort_values(by="Created", ascending=False).reset_index(drop=True)


def get_reproducible_example_exists(issue_number: int) -> bool:
    """Check if a reproducible example exists for an issue.

    Considers both local reproductions merged into st-issues and reproductions
    published in the agent wiki.
    """
    issue_folder_name = f"gh-{issue_number}"
    if PATH_TO_ISSUES.joinpath(issue_folder_name).is_dir():
        return True

    wiki_repros, _ = fetch_wiki_issue_repros()
    return issue_number in wiki_repros


def get_needs_triage_issues() -> pd.DataFrame:
    """Get issues that need triage."""
    data = build_interrupt_action_items(date.today())
    return data["needs_triage"].copy()


def get_missing_labels_issues() -> pd.DataFrame:
    """Get issues missing feature/area labels."""
    data = build_interrupt_action_items(date.today())
    return data["missing_labels_issues"].copy()


def get_issue_waiting_for_team_response() -> pd.DataFrame:
    """Get issues waiting for team response."""
    data = build_interrupt_action_items(date.today())
    return data["waiting_for_team_response"].copy()


def get_missing_labels_prs() -> pd.DataFrame:
    """Get community PRs missing change/impact labels."""
    data = build_interrupt_action_items(date.today())
    return data["missing_labels_prs"].copy()


def get_prs_needing_product_approval() -> pd.DataFrame:
    """Get community PRs with feature changes that need product approval."""
    data = build_interrupt_action_items(date.today())
    return data["prs_needing_approval"].copy()


def get_community_prs_ready_for_review() -> pd.DataFrame:
    """Get community PRs that are ready for review."""
    data = build_interrupt_action_items(date.today())
    return data["community_prs_ready_for_review"].copy()


def get_unprioritized_bugs() -> pd.DataFrame:
    """Get confirmed bugs without a priority."""
    data = build_interrupt_action_items(date.today())
    return data["unprioritized_bugs"].copy()


def get_high_priority_bugs() -> pd.DataFrame:
    """Get all high-priority (P0, P1, P2) bugs."""
    data = build_interrupt_action_items(date.today())
    return data["high_priority_bugs"].copy()


def get_confirmed_bugs_without_repro_script(since_date: date) -> pd.DataFrame:
    """Get confirmed bugs created since a date that don't have a repro script."""
    data = build_interrupt_action_items(since_date)
    return data["confirmed_bugs_without_repro"].copy()


def _empty_ci_test_annotations_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Level": pd.Series(dtype="string"),
            "Job": pd.Series(dtype="string"),
            "Message": pd.Series(dtype="string"),
            "Location": pd.Series(dtype="string"),
            "Count": pd.Series(dtype="int64"),
            "URL": pd.Series(dtype="string"),
        }
    )


def _annotation_first_line(message: str) -> str:
    return message.strip().split("\n", maxsplit=1)[0]


def _annotation_identity_message(message: str) -> str:
    """Collapse volatile object ids so the same warning is not listed twice."""
    return _HEX_OBJECT_ID_RE.sub("0x…", _annotation_first_line(message))


def _format_annotation_location(path: str, start_line: object) -> str:
    if path and isinstance(start_line, int):
        return f"{path}#L{start_line}"
    return path


def _unique_annotation_rows(
    annotations: list[dict[str, Any]],
    *,
    job_name: str,
    job_url: str,
) -> list[dict[str, Any]]:
    """Deduplicate check-run annotations for a single job."""
    grouped: dict[tuple[object, ...], dict[str, Any]] = {}
    for annotation in annotations:
        if not isinstance(annotation, dict):
            continue
        raw_level = str(annotation.get("annotation_level") or "notice")
        level = _ANNOTATION_LEVEL_LABELS.get(raw_level, raw_level)
        path = str(annotation.get("path") or "")
        start_line = annotation.get("start_line")
        message = str(annotation.get("message") or "")
        identity = (level, job_name, path, start_line, _annotation_identity_message(message))
        existing = grouped.get(identity)
        if existing is not None:
            existing["Count"] += 1
            continue
        grouped[identity] = {
            "Level": level,
            "Job": job_name,
            "Message": _annotation_first_line(message),
            "Location": _format_annotation_location(path, start_line),
            "Count": 1,
            "URL": job_url,
        }
    return list(grouped.values())


def _sort_annotation_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        rows,
        key=lambda row: (
            _ANNOTATION_LEVEL_SORT.get(str(row["Level"]), 99),
            str(row["Job"]),
            str(row["Message"]),
        ),
    )


def _annotations_for_latest_jobs(
    workflow_name: str, job_name: str
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Load annotations from the latest successful develop run and retain each job link."""
    source = {
        "workflow": workflow_name,
        "job": job_name,
        "job_url": "",
        "run_url": "",
        "created_at": "",
    }
    runs = fetch_workflow_runs(workflow_name, limit=1, status="success", branch="develop")
    if not runs:
        return [], [source]

    run = runs[0]
    source["run_url"] = str(run.get("html_url") or "")
    source["created_at"] = str(run.get("created_at") or "")
    rows: list[dict[str, Any]] = []
    sources = []
    for job in fetch_workflow_run_jobs(run["id"]):
        name = str(job.get("name") or "")
        if name == job_name or (
            workflow_name == JS_TESTS_WORKFLOW
            and (name == JS_STATIC_CHECKS_JOB or name.startswith(JS_TEST_SHARD_PREFIX))
        ):
            job_url = str(job.get("html_url") or "")
            annotations = fetch_workflow_run_annotations(job["id"])
            rows.extend(_unique_annotation_rows(annotations, job_name=name, job_url=job_url))
            sources.append({**source, "job": name, "job_url": job_url})
    return rows, sources or [source]


@st.cache_data(ttl=60 * 60 * 6, show_spinner=False, refresh_mode="background")  # cache for 6 hours
def get_ci_test_annotations() -> tuple[pd.DataFrame, list[dict[str, str]]]:
    """Return unique job annotations from the latest successful Python and JavaScript runs."""
    python_rows, python_sources = _annotations_for_latest_jobs(PYTHON_TESTS_WORKFLOW, PYTHON_UNIT_TESTS_MAX_JOB)
    js_rows, js_sources = _annotations_for_latest_jobs(JS_TESTS_WORKFLOW, JS_UNIT_TESTS_JOB)
    sources = [*python_sources, *js_sources]
    rows = _sort_annotation_rows([*python_rows, *js_rows])
    if not rows:
        return _empty_ci_test_annotations_df(), sources
    return pd.DataFrame(rows, columns=list(_CI_TEST_ANNOTATION_COLUMNS)), sources


def _empty_dependabot_alerts_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Severity": pd.Series(dtype="string"),
            "Package": pd.Series(dtype="string"),
            "Ecosystem": pd.Series(dtype="string"),
            "Manifest": pd.Series(dtype="string"),
            "Summary": pd.Series(dtype="string"),
            "Advisory": pd.Series(dtype="string"),
            "Patched": pd.Series(dtype="string"),
            "Created": pd.Series(dtype="string"),
            "URL": pd.Series(dtype="string"),
        }
    )


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _dependabot_alert_row(alert: dict[str, Any]) -> dict[str, Any]:
    advisory = _as_dict(alert.get("security_advisory"))
    vulnerability = _as_dict(alert.get("security_vulnerability"))
    dependency = _as_dict(alert.get("dependency"))
    package = _as_dict(dependency.get("package"))
    patched = vulnerability.get("first_patched_version")
    patched_id = ""
    if isinstance(patched, dict):
        patched_id = str(patched.get("identifier") or "")
    cve_id = advisory.get("cve_id")
    ghsa_id = advisory.get("ghsa_id")
    return {
        "Severity": str(advisory.get("severity") or vulnerability.get("severity") or ""),
        "Package": str(package.get("name") or ""),
        "Ecosystem": str(package.get("ecosystem") or ""),
        "Manifest": str(dependency.get("manifest_path") or ""),
        "Summary": str(advisory.get("summary") or ""),
        "Advisory": str(cve_id or ghsa_id or ""),
        "Patched": patched_id,
        "Created": str(alert.get("created_at") or ""),
        "URL": str(alert.get("html_url") or ""),
    }


@st.cache_data(ttl=60 * 15, max_entries=8, show_spinner=False, refresh_mode="background")
def get_dependabot_alerts() -> pd.DataFrame:
    """Open Dependabot alerts for `streamlit/streamlit`."""
    alerts = fetch_dependabot_alerts(STREAMLIT_REPO)
    rows = [_dependabot_alert_row(alert) for alert in alerts if isinstance(alert, dict)]
    if not rows:
        return _empty_dependabot_alerts_df()
    alerts_df = pd.DataFrame(rows, columns=list(_DEPENDABOT_ALERT_COLUMNS))
    alerts_df["_severity_sort"] = alerts_df["Severity"].map(_DEPENDABOT_SEVERITY_SORT).fillna(99)
    return (
        alerts_df.sort_values(by=["_severity_sort", "Created"], ascending=[True, False])
        .drop(columns=["_severity_sort"])
        .reset_index(drop=True)
    )


@st.cache_data(ttl=60 * 60 * 6, show_spinner=False, refresh_mode="background")  # cache for 6 hours
def get_flaky_tests(since_date: date, min_failures: int = 10) -> pd.DataFrame:
    """Get flaky tests with >= min_failures."""
    flaky_tests_counter: Counter[str] = Counter()
    example_run: dict[str, str] = {}
    last_failure_date: dict[str, date] = {}

    workflow_runs = fetch_workflow_runs("playwright.yml", since=since_date, status="success", branch=None, limit=200)

    for run in workflow_runs:
        check_run_ids = fetch_workflow_runs_ids(run["check_suite_id"])
        for check_run_id in check_run_ids:
            annotations = fetch_workflow_run_annotations(check_run_id)
            for annotation in annotations:
                if annotation["path"].startswith("e2e_playwright/"):
                    test_name = (
                        f"{annotation['path'].replace('e2e_playwright/', '')}::"
                        + annotation["message"].split("\n\n")[0]
                    )
                    flaky_tests_counter.update([test_name])
                    if test_name not in example_run:
                        example_run[test_name] = run["html_url"]

                    if test_name not in last_failure_date:
                        last_failure_date[test_name] = date.fromisoformat(run["created_at"][:10])

    data = [
        {
            "Test": test,
            "Failures": count,
            "Workflow Run": example_run[test],
            "Last Failure Date": last_failure_date[test],
        }
        for test, count in flaky_tests_counter.items()
        # Should be atleast min_failures and the last failure should be in the last 4 days
        if count >= min_failures and last_failure_date[test] > date.today() - timedelta(days=4)
    ]
    return pd.DataFrame(data)


def get_open_bot_prs() -> pd.DataFrame:
    """Get open bot PRs from `streamlit/streamlit` without 'do-not-merge' label.

    Automated release PRs are excluded; use `get_open_release_prs` for those.
    Dependabot and GitHub Actions PRs from other Streamlit repos appear in the
    important-repos table instead.
    """
    data = build_interrupt_action_items(date.today())
    return data["open_bot_prs"].copy()


def get_open_release_prs() -> pd.DataFrame:
    """Get open automated Streamlit release PRs and conda-forge feedstock PRs."""
    data = build_interrupt_action_items(date.today())
    return data["open_release_prs"].copy()


def clear_interrupt_caches() -> None:
    """Drop interrupt-page caches, including nested GitHub fetches they depend on.

    Call this from the Interrupt Refresh button. Clearing only the page wrappers
    would still return stale workflow runs, issues, and annotations from the
    inner ``@st.cache_data`` helpers.
    """
    page_caches = (
        get_interrupt_data_snapshot,
        get_monitored_repo_open_prs,
        get_docs_release_status,
        get_github_release_status,
        get_pypi_milestone_status,
        get_snowflake_cdn_status,
        get_anaconda_release_status,
        build_interrupt_action_items,
        get_python_test_coverage_metrics,
        get_frontend_test_coverage_metrics,
        get_wheel_size_metrics,
        get_bundle_size_metrics,
        get_ci_failing_test_run_metrics,
        get_nightly_run_metrics,
        get_playwright_test_count_metrics,
        get_playwright_e2e_resource_metrics,
        _load_playwright_test_stats,
        get_reported_bugs,
        get_ci_test_annotations,
        get_dependabot_alerts,
        get_flaky_tests,
    )
    nested_caches = (
        get_all_github_issues,
        get_all_github_prs,
        fetch_dependabot_alerts,
        fetch_develop_commit_checks,
        fetch_workflow_runs,
        fetch_workflow_run_jobs,
        fetch_workflow_run_annotations,
        fetch_workflow_runs_ids,
        fetch_artifacts,
        download_artifact,
        fetch_wiki_issue_repros,
        get_synced_wiki_repo_path,
    )
    for cached in (*page_caches, *nested_caches):
        cached.clear()
