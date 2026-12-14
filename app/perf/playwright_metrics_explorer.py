import datetime as dt
import json
from typing import Any

import streamlit as st

from app.perf.utils.charting import make_gantt_entry
from app.perf.utils.docs import METRIC_DEFINITIONS
from app.perf.utils.perf_traces import (
    get_phases_for_all_profiles,
    sum_long_animation_frames,
)

TITLE = "Playwright metrics explorer"

DOCS = """
Every Performance job in CI, and any run of a performance job locally outputs json file artifacts that contain the captured traces from the Playwright run. This tool allows you to upload one of these json files and visualize the captured traces in a Gantt chart as well as understand the meaning of the key metrics.
"""


def render_metrics_explorer() -> None:
    with st.container(width="content"):
        st.markdown(DOCS)

    st.divider()

    json_file = st.file_uploader("Upload JSON File", type=["json"])

    if not json_file:
        st.stop()

    json_file_as_dict = json.loads(json_file.getvalue().decode("utf-8"))

    with st.expander("View JSON File"):
        st.json(json_file_as_dict)

    json_file_calculations: dict[str, Any] = {
        "long_animation_frames": sum_long_animation_frames(json_file_as_dict),
        "phases": get_phases_for_all_profiles(json_file_as_dict),
    }

    @st.cache_data(ttl=60 * 60 * 12, max_entries=8, show_spinner="Parsing trace JSON...", refresh_mode="background")
    def get_json_data(the_file: Any) -> dict:
        return json.load(the_file)

    data = get_json_data(json_file)

    @st.cache_data(
        ttl=60 * 60 * 12, max_entries=8, show_spinner="Building performance timeline...", refresh_mode="background"
    )
    def get_gantt_data(the_data: dict) -> dict:
        timestamp_parsed = dt.datetime.strptime(json_file.name.split("_")[0], "%Y%m%d%H%M%S")

        # Extract relevant data for the Gantt chart
        gantt_data = []

        for phase in the_data["capturedTraces"]["profiles"]:
            for entry in the_data["capturedTraces"]["profiles"][phase]["entries"]:
                start_time = timestamp_parsed + dt.timedelta(milliseconds=entry["startTime"])
                finish_time = timestamp_parsed + dt.timedelta(milliseconds=entry["startTime"] + entry["actualDuration"])
                gantt_data.append(
                    {
                        "Task": entry["phase"],
                        "Start": start_time,
                        "Finish": finish_time,
                        "Location": phase,
                    }
                )

        gantt_data.extend(
            make_gantt_entry(timestamp_parsed, measurement, "script-run-cycle", "Global")
            for measurement in the_data["capturedTraces"]["measure"]
            if measurement["name"] == "script-run-cycle"
        )

        traces = ["long-animation-frame"]

        for trace in traces:
            if trace in the_data["capturedTraces"]:
                gantt_data.extend(
                    make_gantt_entry(timestamp_parsed, measurement, trace, "Global")
                    for measurement in the_data["capturedTraces"][trace]
                )

        return {"gantt_data": gantt_data}

    gantt_data = get_gantt_data(data)

    gantt_rows: list[dict[str, Any]] = gantt_data["gantt_data"]
    if gantt_rows:
        tasks = list(dict.fromkeys(str(entry["Task"]) for entry in gantt_rows))
        locations = list(dict.fromkeys(str(entry["Location"]) for entry in gantt_rows))
        min_start: dt.datetime = min(entry["Start"] for entry in gantt_rows)
        max_finish: dt.datetime = max(entry["Finish"] for entry in gantt_rows)
        series = [
            {
                "type": "lines",
                "name": location,
                "coordinateSystem": "cartesian2d",
                "lineStyle": {"width": 14, "opacity": 1},
                "data": [
                    {
                        "name": (
                            f"{entry['Task']}<br/>Location: {location}"
                            f"<br/>Duration: {(entry['Finish'] - entry['Start']).total_seconds() * 1000:.1f} ms"
                            f"<br/>Start: {entry['Start'].strftime('%H:%M:%S.%f')[:-3]}"
                            f"<br/>Finish: {entry['Finish'].strftime('%H:%M:%S.%f')[:-3]}"
                        ),
                        "coords": [
                            [entry["Start"].isoformat(), str(entry["Task"])],
                            [entry["Finish"].isoformat(), str(entry["Task"])],
                        ],
                    }
                    for entry in gantt_rows
                    if str(entry["Location"]) == location
                ],
            }
            for location in locations
        ]
        st.echarts_chart(
            {
                "title": {"text": "Performance metrics", "left": 0},
                "legend": {"type": "scroll", "top": 32, "left": "center"},
                "grid": {"top": 72},
                "tooltip": {"trigger": "item", "formatter": "{b}"},
                "xAxis": {
                    "type": "time",
                    "name": "Time",
                    "min": min_start.isoformat(),
                    "max": max_finish.isoformat(),
                },
                "yAxis": {"type": "category", "name": "Measurement", "data": tasks},
                "series": series,
            },
            height=max(320, 60 + 28 * len(tasks)),
            alt="Timeline of captured performance phases by measurement and location",
        )

    st.divider()

    with st.container(width="content"):
        with st.expander("Metric Definitions"):
            st.markdown(METRIC_DEFINITIONS)

    def check_mount_count(phase_values: dict, profile_id: str) -> str:
        st.write("#### Mount")
        res = f"""
Total time spent in mount: `{round(phase_values["actualDuration"], 2)}ms`
"""

        if phase_values["count"] > 1:
            res += f"""
:material/cancel: {phase_values["count"]} mounts detected

This is problematic because it means that the entire `{profile_id}` subtree is
being unmounted and remounted. This is expensive and most likely unnecessary,
unless we are dealing with a full page transition/reload.
"""
        else:
            res += """
:material/check_circle: Single mount detected
"""

        return res

    def check_nested_update(phase_values: dict, _profile_id: str) -> str:
        st.write("#### Nested Update")
        res = f"""
Total time spent in nested updates: `{round(phase_values["actualDuration"], 2)}ms`
"""

        if phase_values["count"] > 0:
            res += f"""
:material/cancel: {phase_values["count"]} nested updates detected

Nested updates are likely to cause performance issues since they are
synchronous. Expand the Metric Definitions section above for more information.
"""
        else:
            res += ":material/check_circle: Single nested update detected"

        return res

    def check_update(phase_values: dict, _profile_id: str) -> str:
        st.write("#### Update")
        res = f"""
Total time spent in updates: `{round(phase_values["actualDuration"], 2)}ms`
"""

        if phase_values["count"] > 1:
            res += f"""
{phase_values["count"]} updates detected

Having updates is expected. But having too many updates could point to
performance issues. Expand the Metric Definitions section above for more
information.
"""
        else:
            res += ":material/check_circle: Single update detected"

        return res

    checks = {
        "mount": check_mount_count,
        "update": check_update,
        "nested-update": check_nested_update,
    }

    profiles_grid = st.container(horizontal=True, gap="medium")

    for profile_id, values in json_file_calculations["phases"].items():
        tile = profiles_grid.container(border=False, width=500)
        with tile:
            st.write(f"### {profile_id}")
            for phase, phase_values in values.items():
                check = checks.get(phase)
                if check:
                    st.markdown(check(phase_values, phase))


def _standalone() -> None:
    st.set_page_config(page_title=TITLE, layout="wide")
    st.header(TITLE)
    render_metrics_explorer()


if __name__ == "__main__":
    _standalone()
