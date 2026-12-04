"""Who a request comes from: our own signed session tokens.

A token is base64url(json payload) + "." + base64url(hmac_sha256(payload)), and names its tenant.
(The full project also accepts Supabase Auth JWTs; that path is left out of this sample.)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import time

from fastapi import Header, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from backend import config, tenancy
from backend.channel_registry import DEMO_TENANT_ID

logger = logging.getLogger("sada.auth")

# Fallback key for local development when auth is enabled but no secret was
# configured; tokens then simply stop validating after a server restart.
_signing_key = (config.SECRET_KEY or secrets.token_urlsafe(48)).encode()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _sign(payload: bytes) -> str:
    return _b64(hmac.new(_signing_key, payload, hashlib.sha256).digest())


def issue_token(tenant_id: str = DEMO_TENANT_ID) -> tuple[str, int]:
    """`tenant_id` is the tenant every request with this token acts for."""
    expires_at = int(time.time() + config.TOKEN_TTL_HOURS * 3600)
    payload = json.dumps({"exp": expires_at, "jti": secrets.token_hex(8), "tid": tenancy.validate(tenant_id)}).encode()
    return f"{_b64(payload)}.{_sign(payload)}", expires_at


def verify_token(token: str) -> dict | None:
    try:
        payload_b64, signature = token.split(".", 1)
        payload = _unb64(payload_b64)
    except (ValueError, TypeError):
        return None
    if not hmac.compare_digest(signature, _sign(payload)):
        return None
    try:
        claims = json.loads(payload)
    except json.JSONDecodeError:
        return None
    if claims.get("exp", 0) < time.time():
        return None
    return claims


def _unauthorized(detail: str = "Not authenticated") -> HTTPException:
    return HTTPException(status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"})


def _tenant_for_token(token: str) -> str | None:
    """The tenant a bearer token acts for, or None when it isn't valid. Blocking: run off the event loop."""
    claims = verify_token(token)
    if claims is None:
        return None
    tenant_id = claims.get("tid")  # every token we issue names its tenant
    if not isinstance(tenant_id, str):
        return None
    try:
        tenancy.validate(tenant_id)
    except ValueError:
        return None
    # Suspending a tenant must lock out all its sessions.
    if tenancy.tenant_status(tenant_id) != "active":
        raise _unauthorized("This account's access to Sada is not active.")
    return tenant_id


async def require_auth(authorization: str | None = Header(default=None)) -> None:
    """FastAPI dependency guarding every /api route except the public ones, and binding the request to its tenant.

    Async on purpose: it runs in the request's own context, so the tenant it sets is what the
    (threadpool) endpoint sees. A sync dependency would set it in a copy that is thrown away.

    A valid token always decides the tenant - also when auth is off locally, so a test tenant's
    session works in development. Without one, auth-off requests act as the demo tenant.
    """
    scheme, _, token = (authorization or "").partition(" ")
    tenant_id = await run_in_threadpool(_tenant_for_token, token) if scheme.lower() == "bearer" and token else None
    if tenant_id is None:
        if config.AUTH_ENABLED:
            raise _unauthorized()
        tenancy.set_current(DEMO_TENANT_ID)
        return
    tenancy.set_current(tenant_id)


# Where a platform's own proxies live: RFC 1918, carrier-grade NAT, loopback, link-local, IPv6 unique-local.
_INTERNAL_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "::1/128", "fc00::/7", "fe80::/10",
))


def _is_internal(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in net for net in _INTERNAL_NETWORKS if net.version == ip.version)


_logged_forwarding = False


def client_ip(request: Request) -> str:
    """The client address the rate limits key on.

    Render (and most PaaS) terminate TLS at a proxy that appends the real client to X-Forwarded-For.
    Read from the right: the leftmost entries are client-controlled. The platform's own internal hops
    (private addresses) are skipped first - no client can append after them - so a load balancer
    added behind the edge can't make every client look like one address (and share one budget).
    TRUSTED_PROXY_HOPS then counts the public proxies: 1 on Render, more behind Cloudflare too.
    """
    global _logged_forwarding
    forwarded = [h.strip() for h in request.headers.get("x-forwarded-for", "").split(",") if h.strip()]
    if not _logged_forwarding and forwarded:
        _logged_forwarding = True  # once per process: shows the real chain, to check TRUSTED_PROXY_HOPS against
        logger.info("X-Forwarded-For carries %d address(es), %d of them internal; trusted proxy hops = %d",
                    len(forwarded), sum(map(_is_internal, forwarded)), config.TRUSTED_PROXY_HOPS)
    if forwarded and config.TRUSTED_PROXY_HOPS > 0:
        while len(forwarded) > 1 and _is_internal(forwarded[-1]):
            forwarded.pop()
        return forwarded[-min(config.TRUSTED_PROXY_HOPS, len(forwarded))]
    return request.client.host if request.client else "unknown"
