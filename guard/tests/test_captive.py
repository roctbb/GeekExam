from datetime import datetime, timezone
from unittest.mock import Mock
import time

from guard_agent.captive import CaptiveEnforcer
from guard_agent.rci import RouterError
import pytest


def driver_with_session():
    driver=CaptiveEnforcer.__new__(CaptiveEnforcer)
    driver.bridge,driver.chilli,driver.nas_id,driver.listen='Bridge1','Chilli0','room-409','192.168.2.62'
    driver.proof_port=18766
    driver.guard_https=False
    driver.router_ip='192.168.2.1'
    driver.dns_router_ip='192.168.2.1'
    driver.traffic_acl=Mock()
    driver.radius=Mock();driver.radius.grant.return_value=('temporary-user','temporary-password')
    driver.renewed={'02:00:00:00:00:01':(('10.1.30.2','current'),time.monotonic())}
    sessions=[{'mac':'02:00:00:00:00:01','ip':'10.1.30.2','session-id':'same-native-session'}]
    commands=[]
    def api(path,payload=None):
        if path=='/rci/show/ipv6/route':return {'route6':[]}
        if path=='/rci/interface/Chilli0':return {'chilli':{'dhcpif':'Bridge1','radiusnasid':'room-409','uamallowed':['tcp:195.133.49.12:443','tcp:192.168.2.62:18766']},'ip':{'address':{'address':'10.1.30.1','mask':'255.255.255.0'}}}
        if path=='/rci/interface/Bridge1/ip':return {'address':{'address':'10.1.30.1','mask':'255.255.255.0'}}
        if payload.startswith('show '):return {'host':list(sessions)}
        commands.append(payload)
        if ' logout ' in payload:sessions.clear()
        return {}
    driver.api=api
    return driver,commands


@pytest.mark.parametrize('restricted,fresh,exception,authorized,full',[
    (False,True,False,True,True),(True,True,False,True,False),
    (False,False,False,False,False),(True,False,True,True,True),
])
def test_native_authorization_and_traffic_permission_are_independent(restricted,fresh,exception,authorized,full):
    driver,commands=driver_with_session()
    observed={'mac':'02:00:00:00:00:01','ip':'10.1.30.2','epoch':'current','interface':'Bridge1'}
    choices=([{'profile':'full','when':'always','expires_at':None,'requires_session':False}] if exception else [])
    choices += [{'profile':'full','when':'unrestricted','expires_at':None,'requires_session':True},
                {'profile':'platform_only','when':'restricted','expires_at':None,'requires_session':True}]
    policy={'manual_restriction':restricted,'restrictions':[],'resources':[{'ip':'195.133.49.12','port':443}],'devices':[{**observed,'choices':choices}]}
    driver.apply(policy,[observed],datetime.now(timezone.utc),session_grants=fresh)
    assert any(' logout ' in x for x in commands) is not authorized
    assert not any(' login ' in x for x in commands)
    assert driver.traffic_acl.apply_traffic.call_args.args[1]==(['10.1.30.2'] if full else [])
    retained=driver.radius.retain.call_args.args[0]
    assert bool(retained) is authorized


def test_study_mode_round_trip_preserves_native_session_without_reauthentication():
    driver,commands=driver_with_session()
    observed={'mac':'02:00:00:00:00:01','ip':'10.1.30.2','epoch':'current','interface':'Bridge1'}
    policy={'manual_restriction':False,'restrictions':[],'resources':[{'ip':'195.133.49.12','port':443}],
            'devices':[{**observed,'choices':[
                {'profile':'platform_only','when':'restricted','expires_at':None,'requires_session':True},
                {'profile':'full','when':'unrestricted','expires_at':None,'requires_session':True}]}]}
    for restricted in [False,True,False,True]:
        policy['manual_restriction']=restricted
        driver.apply(policy,[observed],datetime.now(timezone.utc))
        assert driver.sessions()[0]['session-id']=='same-native-session'
    assert commands==[]
    assert [call.args[1] for call in driver.traffic_acl.apply_traffic.call_args_list]==[
        ['10.1.30.2'],[],['10.1.30.2'],[]]


def test_partial_native_login_confirms_only_current_matching_sessions():
    driver, _ = driver_with_session()
    devices = [
        dict(mac='02:00:00:00:00:01', ip='10.1.30.2', epoch='current', interface='Bridge1'),
        dict(mac='02:00:00:00:00:02', ip='10.1.30.3', epoch='new', interface='Bridge1'),
    ]
    choices = [dict(profile='full', when='always', expires_at=None, requires_session=True)]
    policy = dict(manual_restriction=False, restrictions=[], resources=[{'ip':'195.133.49.12','port':443}],
                  devices=[{**row, 'choices': choices} for row in devices])
    with pytest.raises(RouterError, match='captive_login_pending'):
        driver.apply(policy, devices, datetime.now(timezone.utc))
    assert [r['portal_profile'] for r in driver.portal_observations(devices)] == ['full', 'pending']
    for change in ({'ip': '10.1.30.9'}, {'epoch': 'reconnected'}):
        assert driver.portal_observations([{**devices[0], **change}])[0]['portal_profile'] == 'pending'
    assert 'portal_profile' not in devices[0]
    driver.portal_checked_at -= 11
    assert driver.portal_observations(devices)[0]['portal_profile'] == 'pending'

    driver.sessions = Mock(side_effect=[[devices[0]], [{**devices[0], 'ip': '10.1.30.9'}]])
    with pytest.raises(RouterError, match='captive_login_pending'):
        driver.apply(policy, devices[:1], datetime.now(timezone.utc))
    assert driver.portal_observations(devices)[0]['portal_profile'] == 'pending'


def test_tunnel_control_address_does_not_replace_pupil_dns_server():
    driver,_=driver_with_session()
    driver.router_ip='10.77.4.2'
    policy={'manual_restriction':True,'restrictions':[],
            'resources':[{'ip':'195.133.49.12','port':443}], 'devices':[]}
    driver.apply(policy,[],datetime.now(timezone.utc))
    assert driver.traffic_acl.apply_traffic.call_args.args[3]=='192.168.2.1'


def test_failed_login_diagnostic_does_not_include_temporary_credentials():
    driver=CaptiveEnforcer.__new__(CaptiveEnforcer)
    driver.chilli='Chilli0'
    driver.bridge='Bridge1'
    driver._exchange=Mock(return_value=(200,{},b'{"status":"error"}'))
    with pytest.raises(RouterError,match='^captive_login_command_error$'):
        driver.api('/rci/parse','interface Chilli0 chilli login 02:00:00:00:00:01 username secret-user password secret-password')


def test_rejected_address_probe_cannot_reuse_old_ip_or_invalidate_other_stations():
    driver,_=driver_with_session()
    driver.probed={};driver.session_cache=(time.monotonic(),[])
    driver.api=Mock(side_effect=RouterError('captive_login_command_error'))
    assert driver.address_for('02:00:00:00:00:99','Bridge1') is None
    driver.radius.forget_address.assert_called_once_with('02:00:00:00:00:99')
    driver.radius.address.assert_not_called()
    driver.api=Mock(side_effect=RouterError('network_error'));driver.probed={}
    with pytest.raises(RouterError,match='network_error'):
        driver.address_for('02:00:00:00:00:99','Bridge1')


def test_incomplete_sample_preserves_native_lease_without_renewal_and_honors_revocation():
    driver, commands = driver_with_session()
    mac = '02:00:00:00:00:01'
    device = dict(mac=mac, ip='10.1.30.2', epoch='current', choices=[
        dict(profile='full', when='always', expires_at=None, requires_session=True)])
    policy = dict(manual_restriction=False, restrictions=[], resources=[{'ip':'195.133.49.12','port':443}], devices=[device])
    driver.apply(policy, None, datetime.now(timezone.utc), session_grants=False)
    assert commands == []
    assert driver.traffic_acl.apply_traffic.call_args.args[1] == []
    driver.radius.retain.assert_called_once_with(set())
    driver.radius.grant.assert_not_called()
    assert driver.sessions()[0]['session-id'] == 'same-native-session'
    device['choices'] = []
    driver.apply(policy, None, datetime.now(timezone.utc), session_grants=False)
    assert driver.sessions() == []

    driver, commands = driver_with_session()
    driver.apply(policy, [], datetime.now(timezone.utc))
    assert driver.sessions() == []
