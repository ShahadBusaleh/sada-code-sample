"""Shared test helpers."""

from sqlalchemy import select

from backend import db
from backend.channel_registry import DEMO_TENANT_ID


def link_to_owner(conn) -> None:
    """Make every stored channel the demo tenant's, as the collectors do - reads only see the current tenant's channels."""
    db.link_channels(conn, DEMO_TENANT_ID, conn.execute(select(db.channels.c.channel_id)).scalars().all(), db.utcnow())
