#!/bin/bash
# 같은 호스트의 MES와 에이전트 사이에서 집계 JSON만 전달한다.
set -euo pipefail
cd "$(dirname "$0")/.."
result=$(docker exec -i -e PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=5000" \
    lcomfine-mes-v2-db-1 psql -XqAt -v ON_ERROR_STOP=1 -U lcomfine -d lcomfine_db < tools/access.sql)
times=$(timeout 25 python3 tools/screen_times.py) || times='{}'
printf '%s\n' "$result" | docker compose exec -T -e "MES_TIMES=$times" lcompro /app/.venv/bin/python \
    -c "$(cat tools/collect_access.py)" 운영 /app/data
