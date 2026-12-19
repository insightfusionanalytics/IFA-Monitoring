#!/bin/sh
# Runs the tests, then the app on this computer with the made-up Todoist data from the tests.
set -e
cd "$(dirname "$0")/.."
python3 -m pytest -q tests/test_app.py
