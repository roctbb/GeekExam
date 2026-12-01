import json
import os
from pathlib import Path
import tempfile
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, ProxyHandler, HTTPSHandler
from urllib.error import HTTPError, URLError
import ssl
import threading
import requests

from .rci import NoRedirects, RouterError


def private_write(path, value):
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".guard-")
    try:
        with os.fdopen(descriptor, "w") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def private_read(path):
    path = Path(path).expanduser()
    if path.stat().st_mode & 0o077:
        raise RouterError("private_file_must_have_mode_0600")
    return json.loads(path.read_text())


class GuardClient:
    def __init__(self, origin, token=None, *, timeout=8):
        parsed = urlsplit(origin)
        local = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        if (parsed.scheme != "https" and not (local and parsed.scheme == "http")) or not parsed.hostname or parsed.username or parsed.password or parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            raise RouterError("guard_requires_https_origin")
        self.origin, self.token, self.timeout = origin.rstrip("/"), token, timeout
        self.local = threading.local()
        # Handler threads are short lived. Their independent Sessions share only
        # urllib3's thread-safe connection pool, never mutable cookies/headers.
        self.adapter = requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=32, pool_block=True, max_retries=0)

    def post(self, path, body):
        if path not in {"enroll", "sync", "report", "handover", "proofs/inspect", "proofs/complete", "network-login/inspect", "network-login/complete"}:
            raise RouterError("unsupported_agent_endpoint")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        if not hasattr(self.local, 'session'):
            self.local.session = requests.Session()
            self.local.session.trust_env = False
            self.local.session.mount('https://', self.adapter)
            self.local.session.mount('http://', self.adapter)
        try:
            with self.local.session.post(self.origin + '/api/v1/agent/' + path, json=body,
                    headers=headers, timeout=self.timeout, allow_redirects=False, stream=True) as response:
                chunks, size = [], 0
                for chunk in response.iter_content(65536):
                    size += len(chunk)
                    if size > 2*1024*1024:
                        raise RouterError('guard_response_too_large')
                    chunks.append(chunk)
                raw = b''.join(chunks)
                if response.status_code != 200 and response.status_code != 201:
                    error = RouterError('guard_http_' + str(response.status_code))
                    try:
                        code = json.loads(raw[:1024]).get('error')
                        if code in {'invalid_or_expired_proof', 'endpoint_changed', 'origin_mismatch', 'forbidden', 'not_found', 'identity_refresh_required', 'fresh_observation_required', 'unique_lan_device_required', 'connection_changed', 'proof_already_completed', 'device_has_another_user', 'student_network_required', 'router_unavailable'}:
                            error.proof_code = code
                    except (ValueError, TypeError, AttributeError):
                        pass
                    raise error
                return json.loads(raw)
        except (requests.RequestException, OSError, ValueError):
            raise RouterError('guard_network_or_json_error') from None
