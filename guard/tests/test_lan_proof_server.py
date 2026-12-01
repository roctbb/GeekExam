import ipaddress
import json
import ssl
import subprocess
import socket
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, HTTPSHandler, Request

import pytest

from guard_agent.browser_proof import LanProofServer, validated_settings
from guard_agent.batched_read import BatchedRead
from guard_agent.rci import RouterError


@pytest.fixture
def tls(tmp_path):
    key,cert=tmp_path/'key.pem',tmp_path/'cert.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',str(key),'-out',str(cert),
        '-days','1','-subj','/CN=127.0.0.1','-addext','subjectAltName=IP:127.0.0.1'],
        check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    key.chmod(0o600)
    return key,cert


def test_production_listener_requires_private_bind_tls_and_explicit_student_subnets(tls):
    key,cert=tls
    config={'listen':'192.168.2.54','port':18766,'origin':'https://lan-409.guard.geekclass.ru:18766',
        'student_subnets':['192.168.2.0/24'],'allowed_origins':['https://exam.geekclass.ru'],
        'tls_cert_file':str(cert),'tls_key_file':str(key)}
    assert validated_settings(config)['listen']=='192.168.2.54'
    for changes in [{'listen':'0.0.0.0'},{'listen':'127.0.0.1'},{'listen':'8.8.8.8'},
                    {'origin':'http://lan.local:18766'},{'student_subnets':['0.0.0.0/0']},
                    {'allowed_origins':['*']}]:
        with pytest.raises(RouterError):validated_settings({**config,**changes})
    key.chmod(0o644)
    with pytest.raises(RouterError,match='tls_key_must'):validated_settings(config)


def test_stalled_tls_handshake_does_not_block_another_pupils_login(tls):
    key, cert = tls
    class Cloud:
        def post(self, path, body):
            return {'id': 'proved'}
    settings = dict(listen='127.0.0.1', port=0, networks=[ipaddress.IPv4Network('127.0.0.0/24')],
                    allowed_origins={'https://exam.test'}, cert=str(cert), key=str(key))
    with patch('guard_agent.browser_proof.validated_settings', return_value=settings):
        server = LanProofServer({}, Cloud(), lambda: [dict(ip='127.0.0.1', mac='02:00:00:00:00:01', epoch='current')], 'boot')
    port = server.server.server_port
    settings.update(host=f'127.0.0.1:{port}', listen='192.168.2.54', origin=f'https://127.0.0.1:{port}')
    context = ssl.create_default_context(cafile=str(cert))
    server.start()
    stalled = socket.create_connection(('127.0.0.1', port), timeout=2)
    try:
        opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context))
        request = Request(settings['origin'] + '/v1/browser-proof', data=json.dumps({'token': 'a'*43}).encode(),
                          headers={'Origin': 'https://exam.test', 'Content-Type': 'application/json'})
        with opener.open(request, timeout=2) as reply:
            assert json.load(reply)['id'] == 'proved'
    finally:
        # Finish this handshake before closing, without a noisy TLS EOF in logs.
        context.wrap_socket(stalled, server_hostname='127.0.0.1').close()
        server.stop()


def test_classroom_burst_completes_individual_tls_proofs_from_one_observation(tls):
    key, cert = tls
    classroom = Barrier(24)
    class Cloud:
        def post(self, path, data):
            if path == 'proofs/inspect':
                classroom.wait(timeout=8)
            return {'id': data['token']}
    settings = dict(listen='127.0.0.1', port=0, networks=[ipaddress.IPv4Network('127.0.0.0/24')],
                    allowed_origins={'https://exam.test'}, cert=str(cert), key=str(key))
    observe = Mock(return_value=[dict(ip='127.0.0.1', mac='02:00:00:00:00:01', epoch='current')])
    with patch('guard_agent.browser_proof.validated_settings', return_value=settings):
        server = LanProofServer({}, Cloud(), BatchedRead(observe), 'boot')
    host = '127.0.0.1:' + str(server.server.server_port)
    settings.update(host=host, listen='127.0.0.2', origin='https://' + host)
    context = ssl.create_default_context(cafile=str(cert))
    def prove(token):
        opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context))
        request = Request(settings['origin'] + '/v1/browser-proof', data=json.dumps({'token': token}).encode(),
                          headers={'Origin': 'https://exam.test', 'Content-Type': 'application/json'})
        with opener.open(request, timeout=10) as reply:
            return json.load(reply)['id']
    tokens = [f'{number:043d}' for number in range(classroom.parties)]
    server.start()
    try:
        with ThreadPoolExecutor(len(tokens)) as pool:
            assert list(pool.map(prove, tokens)) == tokens
        assert observe.call_count == 1
    finally:
        server.stop()


def test_tls_request_uses_actual_socket_peer_and_rejects_browser_ip_claims(tls):
    key,cert=tls
    calls=[]
    class Cloud:
        def post(self,path,body):calls.append((path,body));return {'id':'proof-one'}
    settings={'listen':'127.0.0.1','port':0,'origin':'https://127.0.0.1','host':'127.0.0.1',
        'networks':[ipaddress.IPv4Network('127.0.0.0/24')],'allowed_origins':{'https://exam.geekclass.ru'},
        'cert':str(cert),'key':str(key)}
    with patch('guard_agent.browser_proof.validated_settings',return_value=settings):
        server=LanProofServer({},Cloud(),lambda:[{'ip':'127.0.0.1','mac':'02:00:00:00:00:01','epoch':'epoch'}],'boot')
    port=server.server.server_address[1]
    server.settings['host']=f'127.0.0.1:{port}';server.settings['origin']=f'https://127.0.0.1:{port}'
    server.start()
    opener=build_opener(ProxyHandler({}),HTTPSHandler(context=ssl.create_default_context(cafile=str(cert))))
    url=f'https://127.0.0.1:{port}/v1/browser-proof'
    def request(data,origin='https://exam.geekclass.ru',method=None):
        headers={'Content-Type':'application/json','Origin':origin,'X-Forwarded-For':'192.168.2.200'}
        if method=='OPTIONS':headers['Access-Control-Request-Method']='POST'
        try:
            with opener.open(Request(url,data=json.dumps(data).encode() if method!='OPTIONS' else None,headers=headers,method=method),timeout=5) as response:
                return response.status,response.headers,response.read()
        except HTTPError as error:return error.code,error.headers,error.read()
    try:
        # The agent host (or a same-host reverse proxy) cannot stand in for a pupil.
        assert request({'token':'a'*43})[0]==403
        # The loopback client now represents a separate LAN device in this test.
        server.settings['listen']='192.168.2.54'
        assert request({'token':'a'*43},origin='https://evil.example')[0]==403
        assert request({'token':'a'*43,'peer_ip':'192.168.2.200'})[0]==400
        status,headers,_=request({},method='OPTIONS')
        assert status==204 and headers['Access-Control-Allow-Origin']=='https://exam.geekclass.ru'
        status,_,body=request({'token':'a'*43})
        assert status==200 and json.loads(body)['id']=='proof-one'
        assert calls[-1][0]=='proofs/complete'
        assert calls[-1][1]['peer_ip']=='127.0.0.1'
        assert calls[-1][1]['mac']=='02:00:00:00:00:01'
    finally:server.stop()


def test_tunnel_nat_peer_requires_an_exact_mapping_before_any_cloud_proof(tls):
    key, cert = tls
    calls, mapping = [], [None]
    class Cloud:
        def post(self, path, body):
            calls.append((path, body)); return {'id': 'tunnel-proof'}
    settings = {'listen': '127.0.0.1', 'port': 0, 'origin': 'https://127.0.0.1', 'host': '127.0.0.1',
                'networks': [ipaddress.IPv4Network('10.1.30.0/24')], 'nat_peers': {'127.0.0.1'},
                'allowed_origins': {'https://exam.geekclass.ru'}, 'cert': str(cert), 'key': str(key)}
    with patch('guard_agent.browser_proof.validated_settings', return_value=settings):
        server = LanProofServer({}, Cloud(), lambda: [{'ip': '10.1.30.14', 'mac': '02:00:00:00:00:14', 'epoch': 'current'}],
                                'boot', resolve_peer=lambda *_: mapping[0])
    port = server.server.server_address[1]
    server.settings.update(listen='10.77.4.1', port=port, host=f'127.0.0.1:{port}', origin=f'https://127.0.0.1:{port}')
    server.start()
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context(cafile=str(cert))))
    def send():
        request = Request(f'https://127.0.0.1:{port}/v1/network-login', data=json.dumps({'token': 'a'*43}).encode(),
                          headers={'Content-Type': 'application/json', 'Origin': 'https://exam.geekclass.ru',
                                   'X-Forwarded-For': '10.1.30.99'})
        try:
            with opener.open(request, timeout=5) as result: return result.status
        except HTTPError as error: return error.code
    try:
        assert send() == 403 and calls == []
        mapping[0] = '192.168.2.62'
        assert send() == 403 and calls == []
        mapping[0] = '10.1.30.14'
        assert send() == 200
        assert calls[-1][0] == 'network-login/complete'
        assert calls[-1][1]['peer_ip'] == '10.1.30.14'
        assert calls[-1][1]['mac'] == '02:00:00:00:00:14'
    finally: server.stop()


def test_same_origin_proxy_requires_authenticated_local_ingress_and_exact_router_tuple(tls):
    key,cert=tls
    calls,tuples,mapping=[],[],[None]
    class Cloud:
        def post(self,path,body):calls.append((path,body));return {'id':'proxy-proof'}
    def resolve(*args):tuples.append(args);return mapping[0]
    settings={'listen':'127.0.0.1','port':0,'origin':'https://127.0.0.1','host':'127.0.0.1',
        'networks':[ipaddress.IPv4Network('10.1.30.0/24')],'nat_peers':{'192.168.2.1'},
        'allowed_origins':{'https://guard.example.test'},'cert':str(cert),'key':str(key),
        'proxy':{'peer_ip':'127.0.0.1','local_port':443,'secret':'s'*64}}
    with patch('guard_agent.browser_proof.validated_settings',return_value=settings):
        server=LanProofServer({},Cloud(),lambda:[{'ip':'10.1.30.14','mac':'02:00:00:00:00:14','epoch':'current'}],
                              'boot',resolve_peer=resolve)
    port=server.server.server_address[1]
    server.settings.update(port=port,host=f'127.0.0.1:{port}',origin=f'https://127.0.0.1:{port}')
    server.start()
    opener=build_opener(ProxyHandler({}),HTTPSHandler(context=ssl.create_default_context(cafile=str(cert))))
    trusted={'Content-Type':'application/json','Origin':'https://guard.example.test','X-Guard-Lan-Auth':'s'*64,
        'X-Guard-Lan-Peer':'192.168.2.1','X-Guard-Lan-Peer-Port':'43210','X-Guard-Lan-Local':'127.0.0.1',
        'X-Guard-Lan-Port':'443','X-Forwarded-For':'10.1.30.99'}
    def send(changes=None,path='/v1/network-login'):
        headers={**trusted,**(changes or {})};headers={k:v for k,v in headers.items() if v is not None}
        req=Request(f'https://127.0.0.1:{port}'+path,data=json.dumps({'token':'a'*43}).encode(),headers=headers)
        try:
            with opener.open(req,timeout=5) as response:return response.status
        except HTTPError as error:return error.code
    try:
        for changes in [{'X-Guard-Lan-Auth':None},{'X-Guard-Lan-Auth':'wrong'},
                        {'X-Guard-Lan-Local':'195.133.49.12'},{'X-Guard-Lan-Port':'18766'},
                        {'X-Guard-Lan-Peer':'8.8.8.8'}]:
            assert send(changes)==403 and calls==[]
        assert send({'X-Guard-Lan-Peer-Port':'0'})==400 and calls==[]
        assert send(path='/v1/browser-proof')==403 and calls==[]
        server.settings['proxy']['peer_ip']='10.77.4.1'
        assert send()==403 and calls==[]
        server.settings['proxy']['peer_ip']='127.0.0.1'
        assert send()==403 and calls==[]
        assert tuples[-1]==('192.168.2.1',43210,'127.0.0.1',443)
        mapping[0]='192.168.2.62'
        assert send()==403 and calls==[]
        mapping[0]='10.1.30.14'
        assert send()==200
        assert calls[-1][0]=='network-login/complete'
        assert calls[-1][1]['peer_ip']=='10.1.30.14'
        assert calls[-1][1]['mac']=='02:00:00:00:00:14'
    finally:server.stop()
