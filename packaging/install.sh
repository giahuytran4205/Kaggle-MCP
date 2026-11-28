#!/bin/sh
set -eu
if ! command -v python3 >/dev/null 2>&1; then
    echo 'Python 3.11 or newer is required. See INSTALL.md.' >&2
    exit 1
fi
exec python3 -I "$(dirname "$0")/install.py" "$@"
