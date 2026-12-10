#!/usr/bin/env sh
set -eu
catalog_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
exec "${AGENT_SKILLS_PYTHON:-python3}" "$catalog_dir/tools/install.py" "$@"
