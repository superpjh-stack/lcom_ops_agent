"""감시 — 점검 한 번(`run_check`)과, 그것을 5분마다 돌리는 스레드(`Watcher`).

판정은 규칙이고 AI 를 쓰지 않는다. 한 바퀴가 실패해도 스레드는 죽지 않는다 —
죽어서 조용해지면 화면이 「이상 없음」 으로 보이기 때문이다.
"""
from __future__ import annotations

import sys
import threading
import time
import traceback
from collections.abc import Callable
from datetime import datetime, timezone

from . import probe, rules
from .store import Store, iso


def run_check(base: str, store: Store, *, now: datetime | None = None) -> tuple[dict, list[dict]]:
    """관측 → 기록 → 판정 → 사고 열기/닫기. `(관측, 이번에 생긴 이벤트)`."""
    obs = probe.observe(base, now=now)
    if not store.add_check(obs):
        return obs, []                   # 같은 5분 칸을 이미 점검했다 — 판정을 두 번 하지 않는다
    findings = rules.evaluate(store.recent_checks(3))
    open_now, events = rules.sync(store.open_incidents(), findings, obs["at"], hold=rules.holds(obs))
    store.apply(open_now, events)
    return obs, events


class Watcher:
    def __init__(self, base: str, store: Store, *, interval: float = rules.INTERVAL_S,
                 on_events: Callable[[list[dict]], object] | None = None):
        self.base, self.store, self.interval = base, store, interval
        self.on_events = on_events       # 점검할 때마다 부른다(이벤트가 없으면 빈 목록) — 에이전트가 장애 건을 만든다
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="lcompro-watch", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2)

    def alive(self) -> bool:
        return self._thread.is_alive()

    def once(self) -> None:
        """점검 한 번 — 이번에 생긴 사고 이벤트를 `on_events` 로 넘긴다. 없어도 부른다(놓친 사고를 그때 메운다)."""
        _, events = run_check(self.base, self.store)
        if self.on_events:
            self.on_events(events)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.once()
            except Exception as exc:  # noqa: BLE001 — 한 바퀴의 실패로 감시를 멈추지 않는다
                traceback.print_exc(file=sys.stderr)
                try:
                    self.store.add_event({"at": iso(datetime.now(timezone.utc)), "type": "watch-error", "key": "",
                                          "level": rules.WARN, "text": type(exc).__name__})
                except Exception:  # noqa: BLE001 — 기록조차 못 해도 계속 돈다
                    traceback.print_exc(file=sys.stderr)
            self._stop.wait(self.interval - (time.time() % self.interval))   # 간격의 다음 배수 시각까지
