import json
from datetime import datetime, timedelta

from fastapi.testclient import TestClient
from lcompro import access, summary
from lcompro.web import create_app
from tests.test_auth import PASSWORD, make_cfg


def test_access(tmp_path):
    app = create_app(make_cfg(tmp_path))
    now = datetime(2026,12,31,10,0,tzinfo=summary.KST)
    app.state.clock = lambda: now
    client = TestClient(app, follow_redirects=False)
    assert client.get('/access').headers['location'] == '/login'
    client.post('/login', data=dict(username='operator',password=PASSWORD))
    assert 'MES 접속 통계 미수집' in client.get('/access').text
    data = dict(source='개발', at=now.isoformat(), active=2, users=4, ok=7, fail=1, logout=3,
                hours=[[2,7,1]]*24, login_id='hidden-user')
    path = tmp_path/'mes-access.json'
    path.write_text(json.dumps(data))
    assert 'href="/access"' in client.get('/').text
    html = client.get('/access').text
    assert '개발 MES' in html and 'hidden-user' not in html and '성공 1회' in html
    assert '12-30 11시' in html and '12-31 10시' in html and '갱신 지연' not in html
    assert access.read_snapshot(path, now+timedelta(minutes=11))['stale']
    path.write_text('{}')
    assert 'MES 접속 통계 미수집' in client.get('/access').text


def test_screen_timing_and_ranked_table(tmp_path):
    from tools.screen_times import aggregate
    samples = [f"MES_TIMING 10.000 HOME-010 0.{i:03d}\n".encode() for i in range(1, 21)]
    stats = aggregate(samples + [b"GET /other", b"MES_TIMING 10.000 other 0.020"])
    assert stats == {"HOME-010": [20, 10, 19]}
    app = create_app(make_cfg(tmp_path))
    client = TestClient(app)
    client.post('/login', data=dict(username='operator',password=PASSWORD))
    data = dict(source='운영',at=app.state.clock().isoformat(),active=0,users=3,ok=1,fail=0,logout=0,
                hours=[[0,0,0]]*24,top=[
                    dict(screen_id='HOME-010', users=3, hits=21, latest='12-31 10:00', timing=stats['HOME-010']),
                    dict(screen_id='WO-010', users=2, hits=10, latest='12-31 09:00', timing=None)])
    path = tmp_path/'mes-access.json'
    path.write_text(json.dumps(data))
    html = client.get('/access').text
    assert '내 할 일' in html and '19 ms' in html and '표본 20건' in html and '표본 0건' in html
    data['top'][0]['timing'] = [1, -1, 5]
    path.write_text(json.dumps(data))
    assert access.read_snapshot(path, app.state.clock()) is None
