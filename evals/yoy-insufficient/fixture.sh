#!/usr/bin/env bash
# Runs in the empty workspace before the session (needs --scaffold).
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../_lib/scaffold.sh"
copy_fixture orders_flat_401d.csv
prepare_engine
