from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from app.perf.utils.perf_analysis import (
    classify_change,
    compute_playwright_commit_comparison,
    compute_playwright_summary,
    compute_pytest_commit_comparison,
    compute_pytest_summary,
    duration_unit_scale,
    format_delta_badge,
    format_duration_seconds,
    format_playwright_metric_name,
    format_playwright_metric_value,
    format_timestamp_short,
    playwright_metric_category,
)


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0.0, "0 ms"),
        (0.00025, "250.0 us"),
        (0.0425, "42.50 ms"),
        (1.2345, "1.234 s"),
        (None, "—"),
    ],
)
def test_format_duration_seconds(seconds: float | None, expected: str) -> None:
    assert format_duration_seconds(seconds) == expected


def test_duration_unit_scale() -> None:
    assert duration_unit_scale(0.0005) == (1e6, "us")
    assert duration_unit_scale(0.25) == (1e3, "ms")
    assert duration_unit_scale(2.5) == (1.0, "s")


def test_format_playwright_metric_name_and_category() -> None:
    assert format_playwright_metric_name("long_animation_frames_duration_ms") == "Long animation frames (ms)"
    assert format_playwright_metric_name("App__mount__duration_ms") == "App · mount duration (ms)"
    assert format_playwright_metric_name("App__nested-update__count") == "App · nested update count"

    assert playwright_metric_category("long_animation_frames_duration_ms") == "Long animation frames"
    assert playwright_metric_category("App__mount__duration_ms") == "Duration"
    assert playwright_metric_category("App__update__count") == "Counts"
    assert playwright_metric_category("js_heap_size") == "Other"


def test_format_playwright_metric_value_and_timestamp() -> None:
    assert format_playwright_metric_value(12.34, "App__mount__duration_ms") == "12.3 ms"
    assert format_playwright_metric_value(3.0, "App__mount__count") == "3"
    assert format_playwright_metric_value(2.5, "App__mount__count") == "2.5"
    assert format_timestamp_short("2026-12-15T18:22:11Z") == "2026-12-15 18:22"


def test_classify_change_and_badge() -> None:
    assert classify_change(15.0, threshold_pct=10.0) == "Regression"
    assert classify_change(-12.0, threshold_pct=10.0) == "Improved"
    assert classify_change(3.0, threshold_pct=10.0) == "Stable"
    assert classify_change(None) == "Stable"

    assert format_delta_badge(15.2) == ":red-badge[+15.2%]"
    assert format_delta_badge(-11.0) == ":green-badge[-11.0%]"
    assert format_delta_badge(1.2) == ":gray-badge[+1.2%]"
    assert format_delta_badge(None) == ":gray-badge[n/a]"


def test_compute_pytest_summary_and_comparison() -> None:
    df = pd.DataFrame(
        [
            {
                "test_name": "test_fast",
                "run_index": 0,
                "commit_sha_full": "aaaaaaa1111111",
                "median": 0.10,
                "iqr": 0.01,
                "stddev": 0.005,
            },
            {
                "test_name": "test_fast",
                "run_index": 1,
                "commit_sha_full": "bbbbbbb2222222",
                "median": 0.08,
                "iqr": 0.01,
                "stddev": 0.004,
            },
            {
                "test_name": "test_slow",
                "run_index": 0,
                "commit_sha_full": "aaaaaaa1111111",
                "median": 0.20,
                "iqr": 0.02,
                "stddev": 0.01,
            },
            {
                "test_name": "test_slow",
                "run_index": 1,
                "commit_sha_full": "bbbbbbb2222222",
                "median": 0.25,
                "iqr": 0.03,
                "stddev": 0.015,
            },
        ]
    )

    summary = compute_pytest_summary(df, regression_threshold_pct=10.0)
    assert list(summary["test_name"]) == ["test_slow", "test_fast"]
    assert summary.iloc[0]["status_label"] == "Regression"
    assert summary.iloc[0]["delta_pct"] == pytest.approx(25.0)
    assert summary.iloc[1]["status_label"] == "Improved"
    assert summary.iloc[1]["delta_pct"] == pytest.approx(-20.0)

    comparison = compute_pytest_commit_comparison(df, "aaaaaaa1111111", "bbbbbbb2222222", threshold_pct=10.0)
    assert list(comparison["test_name"]) == ["test_slow", "test_fast"]
    assert comparison.iloc[0]["delta_pct"] == pytest.approx(25.0)


def test_compute_playwright_summary_and_comparison() -> None:
    commits = ["sha1111111", "sha2222222"]
    processed = {
        "sha1111111": {
            "st_dataframe": {
                "long_animation_frames_duration_ms": [100.0, 102.0, 98.0],
                "App__mount__count": [1.0, 1.0, 1.0],
            }
        },
        "sha2222222": {
            "st_dataframe": {
                "long_animation_frames_duration_ms": [140.0, 142.0, 138.0],
                "App__mount__count": [1.0, 1.0, 1.0],
            }
        },
    }

    summary = compute_playwright_summary(processed, commits, regression_threshold_pct=10.0)
    assert len(summary) == 2
    assert summary.iloc[0]["metric_key"] == "long_animation_frames_duration_ms"
    assert summary.iloc[0]["status_label"] == "Regression"
    assert summary.iloc[0]["delta_pct"] == pytest.approx(40.0)
    assert summary.iloc[1]["status_label"] == "Stable"

    comp = compute_playwright_commit_comparison(
        processed["sha1111111"],
        processed["sha2222222"],
        test_filter="st_dataframe",
        threshold_pct=10.0,
    )
    assert len(comp) == 2
    assert comp.iloc[0]["metric_key"] == "long_animation_frames_duration_ms"
    assert bool(comp.iloc[0]["significant"]) is True
    assert comp.iloc[1]["p_value"] == pytest.approx(1.0)


def _mock_pytest_artifact(commit_hash: str, _artifact_type: str, **_kwargs: Any) -> tuple[dict[str, Any], str]:
    factor = 1.25 if commit_hash.startswith("bbb") else 1.0
    ts = "2026-12-15T12:00:00Z" if commit_hash.startswith("bbb") else "2026-12-14T12:00:00Z"
    return (
        {
            "benchmarks": [
                {
                    "name": "test_proto_serialization",
                    "stats": {
                        "min": 0.008 * factor,
                        "max": 0.015 * factor,
                        "mean": 0.011 * factor,
                        "stddev": 0.002,
                        "median": 0.010 * factor,
                        "iqr": 0.003,
                        "q1": 0.009 * factor,
                        "q3": 0.012 * factor,
                        "iterations": 100,
                    },
                },
                {
                    "name": "test_cache_lookup",
                    "stats": {
                        "min": 0.0002,
                        "max": 0.0005,
                        "mean": 0.0003,
                        "stddev": 0.00005,
                        "median": 0.0003,
                        "iqr": 0.0001,
                        "q1": 0.00025,
                        "q3": 0.00035,
                        "iterations": 1000,
                    },
                },
            ]
        },
        ts,
    )


def _mock_playwright_artifact(commit_hash: str, _artifact_type: str, **_kwargs: Any) -> tuple[dict[str, Any], str]:
    if commit_hash.startswith("bbb"):
        return (
            {
                "st_dataframe": {
                    "long_animation_frames_duration_ms": [140.0, 145.0, 138.0],
                    "App__mount__duration_ms": [24.0, 26.0, 25.0],
                },
                "st_slider": {
                    "long_animation_frames_duration_ms": [40.0, 42.0, 39.0],
                },
            },
            "2026-12-15T12:00:00Z",
        )
    return (
        {
            "st_dataframe": {
                "long_animation_frames_duration_ms": [100.0, 102.0, 99.0],
                "App__mount__duration_ms": [25.0, 24.0, 26.0],
            },
            "st_slider": {
                "long_animation_frames_duration_ms": [55.0, 54.0, 56.0],
            },
        },
        "2026-12-14T12:00:00Z",
    )


ENTRYPOINT = Path(__file__).resolve().parent.parent / "🚧_Streamlit_Issue_Explorer.py"


def test_pytest_benchmark_page_renders_without_exception() -> None:
    commits = ["bbbbbbb2222222", "aaaaaaa1111111"]
    with (
        patch("app.perf.utils.perf_github_artifacts.get_commit_hashes_for_branch_name", return_value=commits),
        patch("app.perf.utils.artifacts.get_artifact_results", side_effect=_mock_pytest_artifact),
    ):
        at = AppTest.from_file(ENTRYPOINT, default_timeout=15)
        at.secrets["github"] = {"token": "fake-token"}
        at.run()
        at.switch_page("app/perf/pytest_benchmark_runs.py").run()

    assert not at.exception, f"Unexpected exception: {at.exception}"
    metric_labels = [m.label for m in at.metric]
    assert "Runs analyzed" in metric_labels
    assert "Benchmarks tracked" in metric_labels
    assert "Regressions" in metric_labels
    assert len(at.echarts_chart) >= 2


def test_playwright_performance_page_renders_without_exception() -> None:
    commits = ["bbbbbbb2222222", "aaaaaaa1111111"]
    with (
        patch("app.perf.utils.perf_github_artifacts.get_commit_hashes_for_branch_name", return_value=commits),
        patch("app.perf.utils.artifacts.get_artifact_results", side_effect=_mock_playwright_artifact),
    ):
        at = AppTest.from_file(ENTRYPOINT, default_timeout=15)
        at.secrets["github"] = {"token": "fake-token"}
        at.run()
        at.switch_page("app/perf/playwright_performance_runs.py").run()

    assert not at.exception, f"Unexpected exception: {at.exception}"
    metric_labels = [m.label for m in at.metric]
    assert "Runs analyzed" in metric_labels
    assert "Tests tracked" in metric_labels
    assert "Suite regressions" in metric_labels
    assert len(at.echarts_chart) >= 2
