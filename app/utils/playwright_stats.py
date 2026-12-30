from typing import Any


def get_runner_count(stats: dict[str, Any]) -> int:
    """Return the number of runners that supplied Playwright stats."""
    shard_durations = stats.get("shard_durations")
    return len(shard_durations) if isinstance(shard_durations, list) and shard_durations else 1


def format_runner_count(runner_count: int) -> str:
    """Format the Playwright runner count for display."""
    return f"{runner_count} {'runner' if runner_count == 1 else 'runners'}"
