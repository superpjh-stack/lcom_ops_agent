"""외부에서 5분마다 실행. 표준 입력은 access.sql의 집계 JSON 한 줄이다."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
from datetime import datetime, timezone

from lcompro.access import read_snapshot


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", choices=["개발", "운영"])
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    data = json.load(sys.stdin)
    data["source"] = args.source
    times = json.loads(os.getenv("MES_TIMES") or "{}")
    for screen in data["top"]:
        screen["timing"] = times.get(screen["screen_id"])
    with tempfile.NamedTemporaryFile(dir=args.directory, delete=False, mode="w") as f:
        path = Path(f.name)
        json.dump(data, f)
    try:
        if not read_snapshot(path, datetime.now(timezone.utc)) or set(data) != {
            "at", "hours", "source", "active", "users", "ok", "fail", "logout", "top"
        }:
            raise ValueError("접속 통계 형식 오류")
        os.replace(path, args.directory / "mes-access.json")
    finally:
        path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
