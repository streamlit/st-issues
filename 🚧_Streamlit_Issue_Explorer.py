from pathlib import Path

import streamlit as st

# We cannot change the script name since its not possible to change the main script on community cloud.
ASSETS_FOLDER = Path(__file__).parent / "app" / "assets"

st.logo(ASSETS_FOLDER / "streamlit-logo.svg", size="small")
page = st.navigation(
    {
        "Issue management": [
            st.Page(
                "./app/issue_explorer.py",
                title="Issue explorer",
                icon=":material/construction:",
                default=True,
                help=(
                    "Run interactive reproduction apps for GitHub issues and agent wiki entries. "
                    "Inspect the issue summary, steps to reproduce, and source code."
                ),
            ),
            st.Page(
                "./app/open_issues.py",
                title="Open issues",
                icon=":material/inbox:",
                url_path="Open_Issues",
                help=(
                    "Browse and filter all open Streamlit GitHub issues by label, views, reactions, "
                    "importance score, and category breakdown."
                ),
            ),
            st.Page(
                "./app/bug_explorer.py",
                title="Bug prioritization",
                icon=":material/bug_report:",
                help=(
                    "Prioritize open bug reports ranked by engagement, reactions, views, and priority "
                    "labels to decide what to fix next."
                ),
            ),
            st.Page(
                "./app/issue_reactions.py",
                title="Issue reactions",
                icon=":material/add_reaction:",
                help=(
                    "Track community reactions on closed issues over time, broken down by feature "
                    "label and top issue closers."
                ),
            ),
            st.Page(
                "./app/company_requests.py",
                title="Company requests",
                icon=":material/apartment:",
                help=(
                    "Analyze GitHub issue engagement by organization by inspecting reactors and "
                    "commenters' company metadata."
                ),
            ),
        ],
        "Operations dashboard": [
            st.Page(
                "./app/interrupt_rotation.py",
                title="Interrupt rotation",
                icon=":material/stethoscope:",
                help=(
                    "Daily triage dashboard for the engineer on Interrupt: CI health metrics, "
                    "SLA-breaching bugs, flaky tests, Dependabot alerts, and release checks."
                ),
            ),
            st.Page(
                "./app/ai_workflow_usage.py",
                title="AI automation",
                icon=":material/smart_toy:",
                url_path="ai_workflow_usage",
                help=(
                    "Overview of Streamlit's AI automation efforts: all GitHub Actions AI workflows, "
                    "outcomes, runtimes, and PRs merged into develop based on AI approval."
                ),
            ),
        ],
        "Test health": [
            st.Page(
                "./app/flaky_tests.py",
                title="Flaky tests",
                icon=":material/flaky:",
                help=(
                    "Identify recurring flaky CI tests from workflow annotations and monitor the "
                    "rolling share of flaky runs over time."
                ),
            ),
            st.Page(
                "./app/test_coverage_python.py",
                title="Python test coverage",
                icon=":material/umbrella:",
                url_path="Test_Coverage_(Python)",
                help=(
                    "Track Python line coverage across develop commits, compare PR coverage diffs, "
                    "or upload a local coverage.py JSON report."
                ),
            ),
            st.Page(
                "./app/test_coverage_frontend.py",
                title="Frontend test coverage",
                icon=":material/umbrella:",
                url_path="Test_Coverage_(Frontend)",
                help=(
                    "Track frontend Vitest lines, functions, and branches coverage across develop "
                    "commits, compare PRs, or inspect uploaded JSON summaries."
                ),
            ),
            st.Page(
                "./app/playwright_test_stats.py",
                title="Playwright test stats",
                icon=":material/theater_comedy:",
                url_path="playwright_stats",
                help=(
                    "Explore Playwright E2E test counts, browser mix, session duration, reruns, "
                    "and worker memory usage across develop CI runs."
                ),
            ),
        ],
        "Performance and size": [
            st.Page(
                "./app/perf/playwright_performance_runs.py",
                title="Playwright performance",
                icon=":material/theater_comedy:",
                url_path="playwright",
                help=(
                    "Analyze Playwright runtime performance benchmarks across develop commits, "
                    "inspect trace timelines, and compare two runs."
                ),
            ),
            st.Page(
                "./app/perf/pytest_benchmark_runs.py",
                title="Pytest performance",
                icon=":material/science:",
                url_path="pytest",
                help=(
                    "Track Python pytest benchmark distributions across develop commits and inspect "
                    "per-commit regressions."
                ),
            ),
            st.Page(
                "./app/perf/lighthouse_runs.py",
                title="Lighthouse performance",
                icon=":material/lightbulb:",
                url_path="lighthouse",
                help=(
                    "Monitor Lighthouse web performance scores across develop commits, pull "
                    "requests, and individual workflow runs."
                ),
            ),
            st.Page(
                "./app/frontend_bundle_analysis.py",
                title="Frontend bundle analysis",
                icon=":material/inventory_2:",
                help=(
                    "Track frontend gzip, brotli, and parsed bundle sizes across develop commits, "
                    "compare PR deltas, and browse per-release size history."
                ),
            ),
            st.Page(
                "./app/wheel_size.py",
                title="Wheel size",
                icon=":material/package_2:",
                help=(
                    "Monitor the Streamlit Python wheel size across PR preview builds and inspect "
                    "the largest commit-to-commit size changes."
                ),
            ),
            st.Page(
                "./app/load_testing.py",
                title="Load testing",
                icon=":material/bolt:",
                help=(
                    "Inspect server load-testing session latency, RSS memory, and CPU metrics over "
                    "time or compare a pull request against develop."
                ),
            ),
        ],
        "Collaboration insights": [
            st.Page(
                "./app/community_prs.py",
                title="Community PRs",
                icon=":material/groups:",
                help=(
                    "Review external community pull requests over time, merge velocity, top "
                    "mergers, and PR breakdowns by category."
                ),
            ),
            st.Page(
                "./app/github_stats.py",
                title="GitHub stats",
                icon=":material/bar_chart:",
                help=(
                    "Explore repository-wide PR, review, issue, and contributor statistics across "
                    "customizable time ranges and team filters."
                ),
            ),
        ],
        "Tools": [
            st.Page(
                "./app/spec_renderer.py",
                title="Spec renderer",
                icon=":material/build:",
                help=(
                    "Read approved and in-review Streamlit product specs with rich markdown and "
                    "inline GitHub issue previews."
                ),
            ),
            st.Page(
                "./app/agent_wiki_explorer.py",
                title="Agent wiki explorer",
                icon=":material/menu_book:",
                help=(
                    "Browse agent-generated documentation, assets, and reproduction scripts from "
                    "the streamlit/streamlit.wiki repository."
                ),
            ),
        ],
    }
)
page.run()
