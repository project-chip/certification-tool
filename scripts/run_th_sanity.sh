#!/usr/bin/env bash
# Release sanity harness for the Matter Test Harness. Same options as run_sanity.py; run ./scripts/run_th_sanity.sh --help.
#
#   ./scripts/run_th_sanity.sh --version-label v2.17-beta1     full run, the release verdict (about 10 min)
#   ./scripts/run_th_sanity.sh --only TC_ACE_1_2               one test (a test id, a suite name or an entry id)
#   ./scripts/run_th_sanity.sh --phase cli                     only the CLI commands
#   ./scripts/run_th_sanity.sh --list                          what --only and --phase accept
#
# It runs from the repository root whatever the current directory, so sanity_reports/ always ends up there.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if ! command -v python3 >/dev/null 2>&1; then
    echo "python3 is required (the harness uses only the standard library)" >&2
    exit 2
fi
cd "$root"
exec python3 scripts/sanity/run_sanity.py "$@"
