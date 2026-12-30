from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import requests

from app.utils.github_utils import get_headers


def append_to_performance_scores(
    performance_scores: dict[str, dict[str, float]],
    timestamp: str,
    app_name: str,
    score: float,
) -> None:
    if timestamp not in performance_scores:
        performance_scores[timestamp] = {}
    performance_scores[timestamp][app_name] = score


def get_commit_hashes_for_branch_name(
    branch_name: str,
    limit: int = 50,
    until_date: str | None = None,
) -> list[str]:
    """Get the commit hashes for a specific branch name."""
    url = "https://api.github.com/repos/streamlit/streamlit/commits"
    params: dict[str, Any] = {"sha": branch_name, "per_page": limit}
    if until_date:
        params["until"] = f"{until_date}T23:59:59Z"

    response = requests.get(url, headers=get_headers(), params=params, timeout=30)
    response.raise_for_status()
    commits = response.json()
    return [commit["sha"] for commit in commits]


def get_check_run_by_name(workflow_runs: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    return next((run for run in workflow_runs if run["name"] == name), None)


def get_shortest_check_run_by_name(workflow_runs: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    shortest_check_run = None
    shortest_duration = float("inf")

    for check_run in workflow_runs:
        if check_run["name"] == name and check_run["status"] == "completed":
            started_at = datetime.strptime(check_run["started_at"], "%Y-%m-%dT%H:%M:%SZ")
            completed_at = datetime.strptime(check_run["completed_at"], "%Y-%m-%dT%H:%M:%SZ")
            duration = (completed_at - started_at).total_seconds()
            if duration < shortest_duration:
                shortest_duration = duration
                shortest_check_run = check_run

    return shortest_check_run


def get_build_from_github(commit_hash: str) -> dict[str, Any] | None:
    """Get Performance Suite runs for a commit. Fall back to older workflows."""
    try:
        actions_url = "https://api.github.com/repos/streamlit/streamlit/actions"
        params = {"head_sha": commit_hash}
        headers = get_headers()
        response = requests.get(
            f"{actions_url}/workflows/performance.yml/runs", headers=headers, params=params, timeout=30
        )
        response.raise_for_status()
        workflow_runs = response.json().get("workflow_runs", [])
        if not workflow_runs:
            response = requests.get(f"{actions_url}/runs", headers=headers, params=params, timeout=30)
            response.raise_for_status()
            workflow_runs = response.json().get("workflow_runs", [])

        return {
            "status": "completed" if workflow_runs else "not_found",
            "workflow_runs": [
                {
                    "name": run["name"],
                    "status": run["status"],
                    "started_at": run.get("run_started_at") or run.get("created_at"),
                    "completed_at": run.get("updated_at"),
                    "details_url": run["html_url"],
                }
                for run in workflow_runs
            ],
        }
    except Exception:
        return None


def get_playwright_performance_artifact(
    build_data: dict[str, Any],
) -> dict[str, Any] | None:
    performance_run = get_check_run_by_name(build_data["workflow_runs"], "Performance Suite")

    # NOTE: As of 1/17/2025 we have a single Performance suite in CI. Before
    # this, we had a few other scattered job names. Keep these for legacy.
    if not performance_run:
        performance_run = get_check_run_by_name(build_data["workflow_runs"], "playwright-performance")

    if not performance_run:
        performance_run = get_shortest_check_run_by_name(build_data["workflow_runs"], "playwright-e2e-tests")

    if not performance_run:
        print("Error finding performance check run")
        return None

    return performance_run


def extract_run_id_from_url(url: str) -> str | None:
    match = re.search(r"/runs/(\d+)", url)
    return match.group(1) if match else None


def get_artifact_by_name(
    artifacts: list[dict[str, Any]], name: str, starts_with: bool = False
) -> dict[str, Any] | None:
    if starts_with:
        return next((a for a in artifacts if a["name"].startswith(name)), None)
    return next((a for a in artifacts if a["name"] == name), None)
