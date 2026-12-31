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
