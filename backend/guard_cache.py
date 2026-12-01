"""Short, non-sliding LAN admissions; Redis failure always requires a fresh proof."""
import hashlib
import json
import os
import time
from functools import lru_cache

from flask import current_app, g

GENERATION = 'guard:admission:generation:v1'

@lru_cache(maxsize=4)
def client(url):
    import redis
    return redis.Redis.from_url(url, decode_responses=True, socket_connect_timeout=.2, socket_timeout=.3)

def backend():
    url = current_app.config.get('GUARD_REALTIME_REDIS_URL') or os.getenv('GUARD_REALTIME_REDIS_URL')
    return client(url) if url else None

def key(context):
    raw = json.dumps(context, separators=(',', ':'), default=str).encode()
    return 'guard:admission:v1:' + hashlib.sha256(raw).hexdigest()

def get(context):
    try:
        cache = backend()
        if cache is None:
            return None
        with cache.pipeline() as pipe:
            pipe.get(GENERATION); pipe.get(key(context))
            generation, raw = pipe.execute()
        value = json.loads(raw) if raw else None
        if value and generation and value['generation'] == generation and time.time() < value['until']:
            g.guard_cache_hit = True
            return value['evidence']
    except Exception:
        pass
    return None

def put(context, evidence):
    try:
        from datetime import datetime
        cache = backend()
        generation = evidence.get('cache_generation')
        if cache is None or not generation:
            return
        parse = lambda value: datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
        until = min(parse(evidence['cache_until']), parse(evidence['proved_at']) + 10,
                    parse(evidence['last_confirmed_at']) + 20)
        ttl = until - time.time()
        if ttl <= 0 or cache.get(GENERATION) != generation:
            return
        cache.set(key(context), json.dumps({'generation': generation, 'until': until, 'evidence': evidence}),
                  px=max(1, int(ttl * 1000)))
    except Exception:
        pass
