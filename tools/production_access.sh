#!/bin/bash
# 개발 Mac에서 실행한다. 운영 호스트와 키 경로는 앱 및 저장소 밖에서 지정한다.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
result=$(ssh -T -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes \
    -o ConnectTimeout=8 -o ServerAliveInterval=10 -o ServerAliveCountMax=2 \
    -i "${LCOM_ACCESS_KEY:?}" "${LCOM_ACCESS_HOST:?}" \
    'docker exec -i -e PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=5000" lcomfine-mes-v2-db-1 psql -XqAt -v ON_ERROR_STOP=1 -U lcomfine -d lcomfine_db' \
    < tools/access.sql)
MES_TIMES=$(ssh -T -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes \
    -o ConnectTimeout=8 -o ServerAliveInterval=10 -o ServerAliveCountMax=2 \
    -i "$LCOM_ACCESS_KEY" "$LCOM_ACCESS_HOST" 'timeout 25 python3 -' < tools/screen_times.py) || MES_TIMES='{}'
export MES_TIMES
printf '%s\n' "$result" | .venv/bin/python tools/collect_access.py 운영 data
