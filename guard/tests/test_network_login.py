from datetime import timedelta
import time
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest

from guard_service.models import db, Device, DeviceOverride, LocalProofEndpoint, NetworkLogin, NetworkSession, Room, Router, User
from conftest import observation


def prepare(app, enroll):
    headers,_ = enroll('router-a')
    client = app.test_client()
    assert client.post('/api/v1/agent/sync',json=observation(),headers=headers).status_code == 200
    with app.app_context():
        db.session.add(LocalProofEndpoint(router_id='router-a',origin='https://lan.example.test:18766',enabled=True))
        db.session.commit()
    return client,headers


def begin(client):
    return client.post('/api/v1/network-login/start',json={'router_id':'router-a'},headers={'X-CSRF-Token':'test-csrf'})


def complete(agent,headers,token,**changes):
    payload={'token':token,'origin':'http://127.0.0.1:8088','endpoint_origin':'https://lan.example.test:18766',
             'peer_ip':'192.0.2.139','mac':'02:00:00:00:00:01','epoch':'connection-1','boot_id':'boot-one','source_age_seconds':0}
    return agent.post('/api/v1/agent/network-login/complete',json={**payload,**changes},headers=headers)


def test_portal_retries_reuse_pending_challenge_without_extending_expiry(app, login, enroll):
    agent, headers = prepare(app, enroll)
    client = login(4)
    proof = begin(client).json
    assert complete(agent, headers, proof['token'], peer_ip='192.0.2.140').status_code == 409
    for _ in range(12):
        response = begin(client)
        assert response.status_code == 201
        assert response.json == proof
    app.clock.value += timedelta(seconds=10)
    retry = begin(client).json
    assert retry == {**proof, 'expires_in_seconds': 35}
    assert complete(agent, headers, retry['token']).status_code == 200
    with app.app_context():
        assert NetworkLogin.query.count() == 1


def test_successful_portal_logins_do_not_exhaust_pending_challenge_limit(app, login, enroll):
    agent, headers = prepare(app, enroll)
    client = login(4)
    for _ in range(12):
        response = begin(client)
        assert response.status_code == 201
        assert complete(agent, headers, response.json['token']).status_code == 200
    with app.app_context():
        assert NetworkSession.query.count() == 1


def test_portal_limits_distinct_pending_challenges_and_recovers_after_expiry(app, login, enroll):
    agent, headers = prepare(app, enroll)
    clients = [login(4) for _ in range(8)]
    proofs = [begin(client) for client in clients]
    assert all(proof.status_code == 201 for proof in proofs)
    blocked = login(4)
    response = begin(blocked)
    assert response.status_code == 429
    assert response.json == {'error': 'too_many_login_attempts'}
    assert begin(clients[0]).json == proofs[0].json
    assert begin(login(5)).status_code == 201
    app.clock.value += timedelta(seconds=46)
    assert agent.post('/api/v1/agent/sync', json=observation(sequence=1), headers=headers).status_code == 200
    assert begin(blocked).status_code == 201
    assert complete(agent, headers, proofs[0].json['token']).status_code == 409


@pytest.mark.parametrize('change', ['user', 'router', 'endpoint', 'expired', 'missing_token'])
def test_portal_does_not_reuse_a_challenge_outside_its_browser_context(app, login, enroll, change):
    agent, headers = prepare(app, enroll)
    client = login(4)
    proof = begin(client).json
    router_id = 'router-a'
    if change == 'user':
        with client.session_transaction() as state:
            state['user_id'] = 5
    elif change == 'router':
        router_id = 'router-a2'
        other_headers, _ = enroll(router_id)
        assert agent.post('/api/v1/agent/sync', json=observation(), headers=other_headers).status_code == 200
        with app.app_context():
            db.session.add(LocalProofEndpoint(router_id=router_id, origin='https://other.example.test:18766', enabled=True))
            db.session.commit()
    elif change == 'endpoint':
        with app.app_context():
            db.session.get(LocalProofEndpoint, router_id).origin = 'https://other.example.test:18766'
            db.session.commit()
    elif change == 'expired':
        app.clock.value += timedelta(seconds=46)
        assert agent.post('/api/v1/agent/sync', json=observation(sequence=1), headers=headers).status_code == 200
    else:
        with client.session_transaction() as state:
            state.pop('network_login_token', None)
    response = client.post('/api/v1/network-login/start', json={'router_id': router_id},
                           headers={'X-CSRF-Token': 'test-csrf'})
    assert response.status_code == 201
    assert response.json['id'] != proof['id']
    assert response.json['token'] != proof['token']
    assert response.json['expires_in_seconds'] == 45


@pytest.mark.parametrize('user_id,role',[(1,'admin'),(2,'teacher'),(4,'student')])
def test_portal_assigns_actual_role_and_owner(app,login,enroll,user_id,role):
    agent,headers=prepare(app,enroll)
    client=login(user_id); proof=begin(client)
    assert proof.status_code==201
    assert complete(agent,headers,proof.json['token']).status_code==200
    state=client.get('/api/v1/network-login/'+proof.json['id']).json
    assert state['state']=='authenticated'
    assert state['device']['user']=={'id':user_id,'name':state['device']['user']['name'],'role':role}
    assert state['device']['profile']=='full'
    assert state['device']['binding_method']=='codingprojects_portal'
    other=login(5 if user_id!=5 else 4)
    assert other.get('/api/v1/network-login/'+proof.json['id']).status_code==404


def test_portal_authentication_upgrades_an_existing_exam_only_binding(app, login, enroll):
    agent, headers = prepare(app, enroll)
    with app.app_context():
        device = Device.query.filter_by(router_id='router-a').one()
        db.session.add(NetworkSession(device_id=device.id, user_id=4, boot_id='boot-one', epoch=device.epoch,
            expires_at=app.clock() + timedelta(hours=1), method='browser_lan_proof', created_by=2))
        db.session.commit()
    client = login(4)
    proof = begin(client).json
    assert complete(agent, headers, proof['token']).status_code == 200
    assert client.get('/api/v1/network-login/' + proof['id']).json['device']['binding_method'] == 'codingprojects_portal'
    with app.app_context():
        assert NetworkSession.query.count() == 1


def test_portal_displays_own_verified_access_while_another_login_is_pending(app, login, enroll):
    agent, headers = prepare(app, enroll)
    devices = observation()['devices']
    devices.append({**devices[0], 'mac': '02:00:00:00:00:02', 'ip': '192.0.2.140', 'epoch': 'second'})
    def sync(sequence, profiles):
        rows = [{**row, 'portal_profile': profile} for row, profile in zip(devices, profiles)]
        response = agent.post('/api/v1/agent/sync', headers=headers,
                              json=observation(sequence, devices=rows, mode='enforce'))
        assert response.status_code == 200
        return response.json

    sync(1, ['pending', 'pending'])
    pupils = []
    for user_id, row in zip((4, 5), devices):
        client = login(user_id)
        proof = begin(client).json
        assert complete(agent, headers, proof['token'], peer_ip=row['ip'], mac=row['mac'], epoch=row['epoch']).status_code == 200
        pupils.append((client, '/api/v1/network-login/'+proof['id']))
    def states():
        return [client.get(url).json for client, url in pupils]

    snapshot = sync(2, ['full', 'pending'])
    report = dict(id='pending-two-devices', boot_id='boot-one', revision=snapshot['policy']['revision'],
                  policy_hash=snapshot['policy_hash'], mode='enforce', verified=False,
                  connections_revoked=False, error='captive_login_pending')
    assert agent.post('/api/v1/agent/report', headers=headers, json=report).status_code == 200
    first, second = states()
    assert first['router']['status'] == second['router']['status'] == 'pending'
    assert first['access_confirmed'] and not second['access_confirmed']
    sync(3, ['full', 'full'])
    assert all(state['access_confirmed'] for state in states())
    sync(4, ['platform_only', 'full'])
    assert [state['access_confirmed'] for state in states()] == [False, True]
    app.clock.value += timedelta(minutes=1)
    assert not any(state['access_confirmed'] for state in states())


def test_portal_with_legacy_agent_requires_applied_revision(app, login, enroll):
    agent, headers = prepare(app, enroll)
    pupil = login(4)
    proof = begin(pupil).json
    url = '/api/v1/network-login/' + proof['id']
    assert complete(agent, headers, proof['token']).status_code == 200
    result = agent.post('/api/v1/agent/sync', headers=headers, json=observation(1, mode='enforce')).json
    assert not pupil.get(url).json['access_confirmed']
    report = dict(id='legacy-report', boot_id='boot-one', revision=result['policy']['revision'],
                  policy_hash=result['policy_hash'], mode='enforce', verified=True, connections_revoked=False)
    assert agent.post('/api/v1/agent/report', headers=headers, json=report).status_code == 200
    assert pupil.get(url).json['access_confirmed']


def test_restricted_student_and_admin_device_exception(app,login,enroll):
    agent,headers=prepare(app,enroll)
    client=login(4); proof=begin(client).json
    with app.app_context():
        db.session.get(Room,'room-a').manual_restriction=True;db.session.commit()
    assert complete(agent,headers,proof['token']).status_code==200
    url='/api/v1/network-login/'+proof['id']
    state=client.get(url).json
    assert state['device']['profile']=='platform_only'
    device=state['device']['id']
    assert client.put(f'/api/v1/devices/{device}/override',json={'reason':'self grant'},headers={'X-CSRF-Token':'test-csrf'}).status_code==403
    with app.app_context():
        db.session.add(DeviceOverride(device_id=device,created_by=1,reason='Принтер'));db.session.commit()
    assert client.get(url).json['device']['profile']=='full'


@pytest.mark.parametrize('changes',[
    {'peer_ip':'192.0.2.140'}, {'mac':'02:00:00:00:00:02'}, {'epoch':'old'},
    {'boot_id':'old'}, {'source_age_seconds':11}, {'origin':'https://attacker.test'},
    {'endpoint_origin':'https://attacker.test'},
])
def test_portal_rejects_changed_or_forged_lan_evidence(app,login,enroll,changes):
    agent,headers=prepare(app,enroll)
    proof=begin(login(4)).json
    assert complete(agent,headers,proof['token'],**changes).status_code in (400,403,409)
    with app.app_context():assert db.session.get(NetworkLogin,proof['id']).session_id is None


def test_no_csrf_role_spoof_or_silent_account_switch(app,login,enroll):
    agent,headers=prepare(app,enroll)
    client=login(4)
    assert client.post('/api/v1/network-login/start',json={'router_id':'router-a'}).status_code==403
    assert client.post('/api/v1/network-login/start',json={'router_id':'router-a','role':'admin'},headers={'X-CSRF-Token':'test-csrf'}).status_code==400
    proof=begin(client).json
    assert complete(agent,headers,proof['token']).status_code==200
    second=begin(login(1)).json
    assert complete(agent,headers,second['token']).status_code==409
    app.clock.value += __import__('datetime').timedelta(seconds=46)
    assert complete(agent,headers,proof['token']).status_code==409


def test_portal_csp_allows_its_lan_endpoint(app,login,enroll):
    prepare(app,enroll)
    client=login(4)
    response=client.get('/connect/router-a')
    assert "connect-src 'self' https://lan.example.test:18766;" in response.headers['Content-Security-Policy']


@pytest.mark.parametrize('portal_returns_first', [True, False])
def test_sso_keeps_portal_destination_when_another_tab_also_signs_in(app, enroll, portal_returns_first):
    prepare(app, enroll)
    client = app.test_client()
    attempts = []
    for start, destination in (('/auth/login?network=router-a&redirect=https://attacker.test', '/connect/router-a'),
                               ('/auth/login', '/')):
        response = client.get(start)
        callback = urlsplit(parse_qs(urlsplit(response.location).query)['redirect_url'][0])
        attempts.append((callback, destination))
    if not portal_returns_first:
        attempts.reverse()
    for callback, destination in attempts:
        claims = {'id': 4, 'name': 'Ученик', 'role': 'student', 'iat': int(time.time()),
                  'iss': 'codingprojects', 'purpose': 'service-login', 'service_origin': app.config['PUBLIC_URL'],
                  'jti': destination}
        token = jwt.encode(claims, app.config['CP_JWT_SECRET'], algorithm='HS256')
        response = client.get(f'{callback.path}?{callback.query}&token={token}')
        assert response.status_code == 302
        assert response.location == destination


def test_logout_cancels_pending_sso_attempts(login):
    client = login(4)
    start = client.get('/auth/login')
    callback = urlsplit(parse_qs(urlsplit(start.location).query)['redirect_url'][0])
    assert client.post('/auth/logout', headers={'X-CSRF-Token': 'test-csrf'}).status_code == 200
    response = client.get(f'{callback.path}?{callback.query}')
    assert response.json == {'error': 'invalid_login_state'}


def test_logout_revokes_this_browser_network_session(app,login,enroll):
    agent,headers=prepare(app,enroll)
    client=login(4); proof=begin(client).json
    assert complete(agent,headers,proof['token']).status_code==200
    assert client.post('/auth/logout',headers={'X-CSRF-Token':'test-csrf'}).status_code==200
    state=login(1).get('/api/v1/rooms/room-a').json
    assert state['devices'][0]['user'] is None
    assert state['devices'][0]['profile']=='bootstrap'


def test_logout_cancels_an_automatic_confirmation_still_in_flight(app,login,enroll):
    agent,headers=prepare(app,enroll)
    client=login(4);proof=begin(client).json
    assert client.post('/auth/logout',headers={'X-CSRF-Token':'test-csrf'}).status_code==200
    assert complete(agent,headers,proof['token']).status_code==409
    assert login(1).get('/api/v1/rooms/room-a').json['devices'][0]['user'] is None


def test_same_origin_transport_is_explicitly_enabled_per_router(app,login,enroll):
    prepare(app,enroll)
    client=login(4)
    assert begin(client).json['url']=='https://lan.example.test:18766/v1/network-login'
    app.config['LAN_PROXY_ROUTERS']={'different-router'}
    assert begin(client).json['url']=='https://lan.example.test:18766/v1/network-login'
    app.config['LAN_PROXY_ROUTERS']={'router-a'}
    assert begin(client).json['url']=='/lan/router-a/network-login'


def test_room_study_mode_changes_only_access_and_keeps_the_student_login(app,login,enroll):
    agent,headers=prepare(app,enroll)
    pupil=login(4);proof=begin(pupil).json
    assert complete(agent,headers,proof['token']).status_code==200
    teacher=login(2)
    original=pupil.get('/api/v1/network-login/'+proof['id']).json
    session_id=original['device']['session_id']
    for restricted in [True,False,True]:
        room=teacher.get('/api/v1/rooms/room-a').json
        response=teacher.patch('/api/v1/rooms/room-a',json={'manual_restriction':restricted,'version':room['version']},headers={'X-CSRF-Token':'test-csrf'})
        assert response.status_code==200
        state=pupil.get('/api/v1/network-login/'+proof['id']).json
        assert state['state']=='authenticated'
        assert state['device']['session_id']==session_id
        assert state['device']['profile']==('platform_only' if restricted else 'full')
