"""Per-thread keep-alive pools for machine-to-machine HTTP."""
import threading
import requests

_local = threading.local()

def session():
    if not hasattr(_local, 'session'):
        value = requests.Session()
        value.mount('https://', requests.adapters.HTTPAdapter(pool_connections=8, pool_maxsize=8, max_retries=0))
        value.mount('http://', requests.adapters.HTTPAdapter(pool_connections=8, pool_maxsize=8, max_retries=0))
        _local.session = value
    return _local.session

def post(*args, **kwargs):
    return session().post(*args, **kwargs)
