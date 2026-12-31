#!/bin/bash
set -eo pipefail
cd "$(dirname "$0")/.."
docker exec -i lcomfine-mes-dev-db psql -XqAt -v ON_ERROR_STOP=1 -U lcomfine -d lcomfine_db < tools/access.sql |
    .venv/bin/python tools/collect_access.py 개발 data
