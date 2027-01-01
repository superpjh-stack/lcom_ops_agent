"""VPS에서만 실행한다. 전용 형식만 읽고 화면별 응답 통계만 출력한다."""
import json
import math
import re
import subprocess
from collections import defaultdict


def aggregate(lines):
    samples = defaultdict(list)
    for line in lines:
        match = re.fullmatch(rb"MES_TIMING [0-9]+\.[0-9]+ ([A-Z]{2,5}-[0-9]{3}) ([0-9]+\.[0-9]+)\n?", line)
        if match:
            samples[match[1].decode()].append(round(float(match[2])*1000))
    result = {}
    for key, values in samples.items():
        values.sort()
        n = len(values)
        result[key] = [n, round(sum(values)/n), values[math.ceil(n*.95)-1]]
    return result


if __name__ == "__main__":
    with subprocess.Popen(["docker", "logs", "--since", "24h", "lcomfine-mes-v2-gateway"],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as gateway:
        stats = aggregate(gateway.stdout)
    if gateway.returncode:
        raise SystemExit("게이트웨이 응답 통계 읽기 실패")
    print(json.dumps(stats))
