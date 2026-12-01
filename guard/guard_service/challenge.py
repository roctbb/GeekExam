"""Router-scoped challenge hints. The final completion still checks database state."""
import base64
import hashlib
import hmac
import json
from datetime import timezone


def signed_challenge(router, row, origin, operation):
    if not router.capabilities.get('signed_proofs'):
        return {}
    data = {'router_id': router.id, 'digest': row.token_digest, 'origin': origin,
            'endpoint_origin': row.endpoint_origin, 'operation': operation,
            'expires': row.expires_at.replace(tzinfo=timezone.utc).timestamp()}
    raw = base64.urlsafe_b64encode(json.dumps(data, separators=(',', ':')).encode()).decode().rstrip('=')
    signature = hmac.new(router.token_digest.encode(), raw.encode(), hashlib.sha256).hexdigest()
    return {'challenge': raw + '.' + signature}
