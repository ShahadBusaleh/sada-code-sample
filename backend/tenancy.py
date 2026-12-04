"""The tenant (db.tenants) a request or job acts for, and the filter that keeps its data apart.

API requests set it from the login token (auth.require_auth); everything else - the CLI,
the collectors, tests - runs as the demo tenant unless it says otherwise with `use()`. Every read of
posts, channels, comments or followers must go through `owns()`, and every in-memory cache
must include `current()` in its key, so one tenant never sees another's data.
"""

from __future__ import annotations

import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

from sqlalchemy import select
from sqlalchemy.sql import ColumnElement

from backend import db
from backend.channel_registry import DEMO_TENANT_ID

# Also safe as part of a file name (the pattern store).
_TENANT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")

_current: ContextVar[str] = ContextVar("sada_tenant_id", default=DEMO_TENANT_ID)

# The admin workspace: the demo tenant's data, kept for development and testing, on the uncapped "internal" plan.
# Admins are the users linked to it (python -m backend.users link <email> owner). It also unlocks the
# features that only run on the demo tenant's own sources (the simulated broadcast).
ADMIN_TENANT_ID = DEMO_TENANT_ID


def is_admin(tenant_id: str | None = None) -> bool:
    return (tenant_id or current()) == ADMIN_TENANT_ID


def validate(tenant_id: str) -> str:
    if not _TENANT_ID_RE.match(tenant_id or ""):
        raise ValueError(f"invalid tenant id: {tenant_id!r}")
    return tenant_id


def current() -> str:
    return _current.get()


def set_current(tenant_id: str) -> None:
    """For the request dependency: the value lives until the request's context ends."""
    _current.set(validate(tenant_id))


@contextmanager
def use(tenant_id: str) -> Iterator[None]:
    token = _current.set(validate(tenant_id))
    try:
        yield
    finally:
        _current.reset(token)


def owns(channel_id: ColumnElement, tenant_id: str | None = None) -> ColumnElement:
    """WHERE clause: `channel_id` is one of the current (or the given) tenant's channels."""
    t = db.tenant_channels.c
    return channel_id.in_(select(t.channel_id).where(t.tenant_id == (tenant_id or current())))


# --- Status, checked on every request ---------------------------------------------------------

_STATUS_TTL_SECONDS = 30
_status_cache: dict[str, tuple[float, str | None]] = {}


def tenant_status(tenant_id: str) -> str | None:
    """The tenant's status ("active", "suspended", "uninstalled"; None if unknown), cached briefly."""
    hit = _status_cache.get(tenant_id)
    if hit and time.monotonic() - hit[0] < _STATUS_TTL_SECONDS:
        return hit[1]
    with db.get_engine().connect() as conn:
        status = conn.execute(select(db.tenants.c.status).where(db.tenants.c.tenant_id == tenant_id)).scalar()
    _status_cache[tenant_id] = (time.monotonic(), status)
    return status


def forget_status(tenant_id: str | None = None) -> None:
    if tenant_id is None:
        _status_cache.clear()
    else:
        _status_cache.pop(tenant_id, None)
