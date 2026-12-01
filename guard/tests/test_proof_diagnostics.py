import io
import json
from urllib.error import HTTPError
from unittest.mock import patch, MagicMock

import pytest

from guard_agent.transport import GuardClient
from guard_agent.rci import RouterError


@pytest.mark.parametrize('path',['proofs/inspect','network-login/inspect','network-login/complete'])
@pytest.mark.parametrize('remote_code,expected',[
    ('connection_changed','connection_changed'),
    ('fresh_observation_required','fresh_observation_required'),
    ('secret-token-or-user-content',None),
])
def test_lan_diagnostics_expose_only_known_error_codes(remote_code,expected,path):
    client=GuardClient('https://guard.example.test','test-agent-token')
    response=MagicMock(status_code=409)
    response.__enter__.return_value=response
    response.iter_content.return_value=[json.dumps({'error':remote_code}).encode()]
    with patch('guard_agent.transport.requests.Session.post',return_value=response),pytest.raises(RouterError) as result:
        client.post(path,{'token':'opaque-test-token'})
    assert str(result.value)=='guard_http_409'
    assert getattr(result.value,'proof_code',None)==expected
