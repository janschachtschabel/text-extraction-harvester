#!/usr/bin/env bash
# Install the Chromium of Playwright for the tests marked `browser`, on a runner of GitHub.
#
# The runner has the libraries that Chromium needs. `playwright install --with-deps` still asks apt
# each time, for fonts that no test needs, and on a slow day that took all the time of the job. So
# apt is only asked when Chromium does not start. Each installation has a limit and a second try.
set -euo pipefail

download() {
  timeout --kill-after=10 180 uv run --no-sync playwright install --only-shell chromium
}

libraries() {
  # What a try that was stopped has left half done.
  sudo dpkg --configure -a || true
  # As root from the start: a user cannot stop the apt that sudo has started.
  sudo timeout --kill-after=10 240 "$PWD/.venv/bin/playwright" install-deps chromium
}

starts() {
  uv run --no-sync python -c '
from playwright.sync_api import sync_playwright

with sync_playwright() as playwright:
    print("Chromium", playwright.chromium.launch().version, "starts")
'
}

twice() {
  "$1" && return
  echo "install_chromium: once more ($1)" >&2
  "$1"
}

cd "$(dirname "$0")/.."
twice download
if ! starts; then
  twice libraries
  starts
fi
