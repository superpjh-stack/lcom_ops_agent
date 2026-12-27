import time
from datetime import datetime, timezone

from lcompro import watch
from lcompro.store import Store
from tests.fixtures import server  # noqa: F401


def test_503_opens_then_recovery_closes(server, tmp_path):
    s = Store(tmp_path / "l.db")
    server.mode = "down"
    _, ev = watch.run_check(server.base, s, now=datetime(2026, 12, 27, 0, 0, tzinfo=timezone.utc))
    assert [(e["type"], e["key"]) for e in ev] == [("opened", "health-down")]
    server.mode = "ok"
    _, ev = watch.run_check(server.base, s, now=datetime(2026, 12, 27, 0, 5, tzinfo=timezone.utc))
    assert [(e["type"], e["key"]) for e in ev] == [("closed", "health-down")]


def test_second_check_in_the_same_slot_changes_nothing(server, tmp_path):
    s = Store(tmp_path / "l.db")
    server.mode = "ok"
    watch.run_check(server.base, s, now=datetime(2026, 12, 27, 0, 0, tzinfo=timezone.utc))
    server.mode = "down"
    _, ev = watch.run_check(server.base, s, now=datetime(2026, 12, 27, 0, 1, tzinfo=timezone.utc))
    assert ev == [] and s.open_incidents() == {} and len(s.recent_checks(5)) == 1


def test_watcher_checks_right_away_and_stops(server, tmp_path):
    s = Store(tmp_path / "l.db")
    server.mode = "ok"
    w = watch.Watcher(server.base, s)
    w.start()
    deadline = time.monotonic() + 3
    while s.last_check() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    started = time.monotonic()
    w.stop()
    assert s.last_check() is not None
    assert time.monotonic() - started < 2 and not w.alive()


def test_watcher_survives_an_error_and_records_it(server, tmp_path, monkeypatch, capsys):
    s = Store(tmp_path / "l.db")
    calls = []

    def boom(base, store, *, now=None):
        calls.append(1)
        raise RuntimeError("boom")

    monkeypatch.setattr(watch, "run_check", boom)
    w = watch.Watcher(server.base, s, interval=0.05)
    w.start()
    deadline = time.monotonic() + 3
    while len(calls) < 2 and time.monotonic() < deadline:
        time.sleep(0.05)
    w.stop()
    assert len(calls) >= 2                                  # 죽지 않고 다시 돈다
    assert "RuntimeError" in capsys.readouterr().err
    assert s.recent_events(5)[0]["type"] == "watch-error"
