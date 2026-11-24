from datetime import timedelta

from conftest import observation
from test_service import bind, sync, device_id
from guard_service.models import WifiTransition
from guard_service.policy import stamp


def test_bound_history_distinguishes_departure_from_agent_outage(app, login, enroll):
    headers, _ = enroll('router-a')
    device, _ = bind(app, login, headers)
    url = f'/api/v1/devices/{device}/wifi-history'
    teacher = login(2)
    step = lambda seconds: setattr(app.clock, 'value', app.clock.value + timedelta(seconds=seconds))
    def sample(n, **fields):
        step(5)
        sync(app, headers, observation(n, **fields))
    sample(1)
    sample(2, devices=[], complete=False, source_error='router_timeout')
    sample(3)
    sample(4, devices=[])
    sample(5)
    sample(6)
    data = teacher.get(url + '?hours=1').json
    assert [s['state'] for s in data['segments']] == ['unknown', 'online', 'unknown', 'online', 'offline', 'online']
    assert [e['kind'] for e in data['events']] == ['bound']
    assert login(3).get(url).status_code == 404
    assert login(4).get(url).status_code == 403
    assert teacher.get(url + '?hours=0').status_code == 400
    expires = app.clock() + timedelta(seconds=app.config['PRESENCE_TTL_SECONDS'])
    step(100)
    assert teacher.get(url).json['segments'][-1]['start'] == stamp(expires)
    assert teacher.get(url).json['segments'][-1]['state'] == 'unknown'
    sample(7)
    assert [s['state'] for s in teacher.get(url).json['segments'][-2:]] == ['unknown', 'online']
    with app.app_context():
        assert WifiTransition.query.count() == 7


def test_unbound_device_has_no_history(app, login, enroll):
    headers, _ = enroll('router-a')
    sync(app, headers)
    device = device_id(app)
    assert login(1).get(f'/api/v1/devices/{device}/wifi-history').status_code == 404
    with app.app_context():
        assert WifiTransition.query.count() == 0
