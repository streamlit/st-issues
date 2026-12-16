from __future__ import annotations

import math
import warnings
from typing import TYPE_CHECKING, Any, Literal

import pandas as pd
from scipy import stats

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

ChangeStatus = Literal["Regression", "Improved", "Stable"]

STATUS_OPTIONS: tuple[ChangeStatus, ...] = ("Regression", "Improved", "Stable")
STATUS_COLORS: tuple[str, ...] = ("#e53935", "#2e7d32", "#757575")


def format_timestamp_short(timestamp: str) -> str:
    """Format an ISO-8601 UTC timestamp like ``2026-12-15T18:22:11Z`` cleanly."""
    if not timestamp:
        return ""
    return timestamp.replace("T", " ").rstrip("Z")[:16]


def format_duration_seconds(seconds: float | None) -> str:
    """Format a benchmark duration in seconds using adaptive units (us, ms, s)."""
    if seconds is None or math.isnan(seconds):
        return "—"
    abs_val = abs(seconds)
    if abs_val == 0:
        return "0 ms"
    if abs_val < 1e-3:
        return f"{seconds * 1e6:.1f} us"
    if abs_val < 1.0:
        return f"{seconds * 1e3:.2f} ms"
    return f"{seconds:.3f} s"


def duration_unit_scale(max_seconds: float) -> tuple[float, str]:
    """Choose a consistent multiplier and unit label for a benchmark's chart axis."""
    if max_seconds < 1e-3:
        return 1e6, "us"
    if max_seconds < 1.0:
        return 1e3, "ms"
    return 1.0, "s"


def format_playwright_metric_name(metric_key: str) -> str:
    """Convert a raw Playwright metric key into a readable sentence-cased label."""
    if metric_key == "long_animation_frames_duration_ms":
        return "Long animation frames (ms)"

    parts = metric_key.split("__")
    if len(parts) == 3:
        profile, phase, measure = parts
        phase_label = phase.replace("-", " ")
        if measure == "duration_ms":
            return f"{profile} · {phase_label} duration (ms)"
        if measure == "count":
            return f"{profile} · {phase_label} count"
        return f"{profile} · {phase_label} {measure.replace('_', ' ')}"

    formatted = metric_key.replace("duration_ms", "duration (ms)").replace(
        "long_animation_frames", "Long animation frames"
    )
    return formatted.replace("__", " · ").replace("_", " ")


def playwright_metric_category(metric_key: str) -> str:
    """Categorize a Playwright metric key for quick filtering."""
    if "long_animation_frame" in metric_key:
        return "Long animation frames"
    if metric_key.endswith("_duration_ms") or "duration" in metric_key:
        return "Duration"
    if metric_key.endswith("_count") or "count" in metric_key:
        return "Counts"
    return "Other"


def format_playwright_metric_value(value: float | None, metric_key: str) -> str:
    """Format a Playwright metric value with appropriate precision and unit."""
    if value is None or math.isnan(value):
        return "—"
    if metric_key.endswith("_ms") or "duration" in metric_key:
        return f"{value:.1f} ms"
    if metric_key.endswith("_count") or "count" in metric_key:
        return f"{value:.1f}" if not float(value).is_integer() else f"{int(value)}"
    return f"{value:.2f}"


def compute_pct_change(baseline: float, current: float) -> float | None:
    """Return percentage change from ``baseline`` to ``current``, or ``None`` if undefined."""
    if math.isnan(baseline) or math.isnan(current):
        return None
    if baseline == 0:
        if current == 0:
            return 0.0
        return None
    return ((current - baseline) / abs(baseline)) * 100.0


def classify_change(pct_change: float | None, *, threshold_pct: float = 10.0) -> ChangeStatus:
    """Classify a percentage change where higher values are slower (worse)."""
    if pct_change is None or math.isnan(pct_change):
        return "Stable"
    if pct_change >= threshold_pct:
        return "Regression"
    if pct_change <= -threshold_pct:
        return "Improved"
    return "Stable"


def format_delta_badge(pct_change: float | None, *, threshold_pct: float = 10.0) -> str:
    """Format a colored Streamlit Markdown badge for a percentage performance change."""
    if pct_change is None or math.isnan(pct_change):
        return ":gray-badge[n/a]"
    status = classify_change(pct_change, threshold_pct=threshold_pct)
    sign = "+" if pct_change > 0 else ""
    label = f"{sign}{pct_change:.1f}%"
    if status == "Regression":
        return f":red-badge[{label}]"
    if status == "Improved":
        return f":green-badge[{label}]"
    return f":gray-badge[{label}]"


def _baseline_from_series(values: list[float], *, window: int = 5) -> float:
    """Compute baseline median from earlier runs (excluding the latest when possible)."""
    if not values:
        return float("nan")
    if len(values) == 1:
        return float(values[0])
    prior = values[:-1]
    reference = prior[-window:] if len(prior) > window else prior
    return float(pd.Series(reference, dtype="float64").median())


def compute_pytest_summary(
    df: pd.DataFrame,
    *,
    regression_threshold_pct: float = 10.0,
    baseline_window: int = 5,
) -> pd.DataFrame:
    """Summarize each pytest benchmark across runs (oldest first)."""
    if df.empty:
        return pd.DataFrame(
            columns=[
                "test_name",
                "latest_median_s",
                "baseline_median_s",
                "delta_s",
                "delta_pct",
                "iqr_s",
                "stddev_s",
                "runs",
                "trend",
                "status_label",
                "status",
            ]
        )

    rows: list[dict[str, Any]] = []
    for test_name, group in df.sort_values("run_index").groupby("test_name", sort=True):
        medians = group["median"].astype(float).tolist()
        latest_row = group.iloc[-1]
        latest_median = float(latest_row["median"])
        baseline_median = _baseline_from_series(medians, window=baseline_window)
        delta_s = latest_median - baseline_median
        delta_pct = compute_pct_change(baseline_median, latest_median)
        status_label = classify_change(delta_pct, threshold_pct=regression_threshold_pct)
        rows.append(
            {
                "test_name": str(test_name),
                "latest_median_s": latest_median,
                "baseline_median_s": baseline_median,
                "delta_s": delta_s,
                "delta_pct": delta_pct,
                "iqr_s": float(latest_row["iqr"]),
                "stddev_s": float(latest_row["stddev"]),
                "runs": len(group),
                "trend": medians,
                "status_label": status_label,
                "status": [status_label],
            }
        )

    summary_df = pd.DataFrame(rows)
    return summary_df.sort_values(
        by=["delta_pct", "latest_median_s"],
        ascending=[False, False],
        na_position="last",
    ).reset_index(drop=True)


def compute_pytest_commit_comparison(
    df: pd.DataFrame,
    baseline_sha: str,
    target_sha: str,
    *,
    threshold_pct: float = 10.0,
) -> pd.DataFrame:
    """Compare pytest benchmark medians between two commit SHAs."""
    base_df = df[df["commit_sha_full"] == baseline_sha][["test_name", "median", "iqr"]].rename(
        columns={"median": "baseline_median_s", "iqr": "baseline_iqr_s"}
    )
    target_df = df[df["commit_sha_full"] == target_sha][["test_name", "median", "iqr"]].rename(
        columns={"median": "target_median_s", "iqr": "target_iqr_s"}
    )
    merged = base_df.merge(target_df, on="test_name", how="inner")
    if merged.empty:
        return pd.DataFrame(
            columns=[
                "test_name",
                "baseline_median_s",
                "target_median_s",
                "delta_s",
                "delta_pct",
                "status_label",
                "status",
            ]
        )

    merged["delta_s"] = merged["target_median_s"] - merged["baseline_median_s"]
    merged["delta_pct"] = [
        compute_pct_change(float(b), float(t))
        for b, t in zip(merged["baseline_median_s"], merged["target_median_s"], strict=True)
    ]
    merged["status_label"] = [classify_change(pct, threshold_pct=threshold_pct) for pct in merged["delta_pct"]]
    merged["status"] = [[label] for label in merged["status_label"]]
    return merged.sort_values(by="delta_pct", ascending=False, na_position="last").reset_index(drop=True)


def compute_playwright_summary(
    processed_results: Mapping[str, Mapping[str, Mapping[str, list[float]]]],
    commit_hashes: Sequence[str],
    *,
    regression_threshold_pct: float = 10.0,
    baseline_window: int = 5,
) -> pd.DataFrame:
    """Summarize every ``(test_name, metric_key)`` across ordered Playwright runs."""
    series_by_pair: dict[tuple[str, str], list[tuple[float, int]]] = {}

    for commit_sha in commit_hashes:
        run_res = processed_results.get(commit_sha)
        if not run_res:
            continue
        for test_name, metrics in run_res.items():
            for metric_key, points in metrics.items():
                if not points:
                    continue
                mean_val = float(sum(points) / len(points))
                series_by_pair.setdefault((test_name, metric_key), []).append((mean_val, len(points)))

    if not series_by_pair:
        return pd.DataFrame(
            columns=[
                "test_name",
                "metric_key",
                "metric_label",
                "category",
                "latest_mean",
                "baseline_mean",
                "delta_abs",
                "delta_pct",
                "latest_samples",
                "runs",
                "trend",
                "status_label",
                "status",
            ]
        )

    rows: list[dict[str, Any]] = []
    for (test_name, metric_key), run_points in series_by_pair.items():
        means = [pt[0] for pt in run_points]
        latest_mean = means[-1]
        latest_samples = run_points[-1][1]
        baseline_mean = _baseline_from_series(means, window=baseline_window)
        delta_abs = latest_mean - baseline_mean
        delta_pct = compute_pct_change(baseline_mean, latest_mean)
        status_label = classify_change(delta_pct, threshold_pct=regression_threshold_pct)
        rows.append(
            {
                "test_name": test_name,
                "metric_key": metric_key,
                "metric_label": format_playwright_metric_name(metric_key),
                "category": playwright_metric_category(metric_key),
                "latest_mean": latest_mean,
                "baseline_mean": baseline_mean,
                "delta_abs": delta_abs,
                "delta_pct": delta_pct,
                "latest_samples": latest_samples,
                "runs": len(means),
                "trend": means,
                "status_label": status_label,
                "status": [status_label],
            }
        )

    summary_df = pd.DataFrame(rows)
    return summary_df.sort_values(
        by=["delta_pct", "latest_mean"],
        ascending=[False, False],
        na_position="last",
    ).reset_index(drop=True)


def compute_playwright_commit_comparison(
    baseline_run: Mapping[str, Mapping[str, list[float]]],
    target_run: Mapping[str, Mapping[str, list[float]]],
    *,
    test_filter: str | None = None,
    alpha: float = 0.05,
    threshold_pct: float = 10.0,
) -> pd.DataFrame:
    """Compare Playwright metrics between two commits using Welch's t-test."""
    rows: list[dict[str, Any]] = []
    common_tests = sorted(set(baseline_run.keys()).intersection(target_run.keys()))
    if test_filter:
        common_tests = [test for test in common_tests if test == test_filter]

    for test_name in common_tests:
        common_metrics = sorted(set(baseline_run[test_name].keys()).intersection(target_run[test_name].keys()))
        for metric_key in common_metrics:
            base_vals = baseline_run[test_name][metric_key]
            target_vals = target_run[test_name][metric_key]
            if not base_vals or not target_vals:
                continue

            base_mean = float(sum(base_vals) / len(base_vals))
            target_mean = float(sum(target_vals) / len(target_vals))
            delta_pct = compute_pct_change(base_mean, target_mean)

            p_value: float | None = None
            if len(base_vals) >= 2 and len(target_vals) >= 2:
                if len(set(base_vals)) == 1 and len(set(target_vals)) == 1 and base_vals[0] == target_vals[0]:
                    p_value = 1.0
                else:
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore")
                        _t_stat, raw_p = stats.ttest_ind(base_vals, target_vals, equal_var=False)
                    if not math.isnan(raw_p):
                        p_value = float(raw_p)

            significant = p_value is not None and p_value < alpha
            status_label = classify_change(delta_pct, threshold_pct=threshold_pct)
            rows.append(
                {
                    "test_name": test_name,
                    "metric_key": metric_key,
                    "metric_label": format_playwright_metric_name(metric_key),
                    "baseline_mean": base_mean,
                    "target_mean": target_mean,
                    "delta_abs": target_mean - base_mean,
                    "delta_pct": delta_pct,
                    "p_value": p_value,
                    "significant": significant,
                    "status_label": status_label,
                    "status": [status_label],
                }
            )

    if not rows:
        return pd.DataFrame(
            columns=[
                "test_name",
                "metric_key",
                "metric_label",
                "baseline_mean",
                "target_mean",
                "delta_abs",
                "delta_pct",
                "p_value",
                "significant",
                "status_label",
                "status",
            ]
        )

    return (
        pd.DataFrame(rows)
        .sort_values(by=["significant", "delta_pct"], ascending=[False, False], na_position="last")
        .reset_index(drop=True)
    )
