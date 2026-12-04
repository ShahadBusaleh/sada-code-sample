"""Tenants (db.tenants / db.tenant_channels): the demo tenant is the first tenant and owns the accounts it collects."""

from sqlalchemy import insert, select

from backend import db, db_tools
from backend.channel_registry import DEMO_TENANT_ID


def _channel(channel_id: str, entity_key: str) -> dict:
    return {"channel_id": channel_id, "platform": "youtube", "entity_key": entity_key, "handle": f"@{channel_id}",
            "name_ar": channel_id, "updated_at": db.utcnow()}


def _links(engine) -> set[tuple[str, str]]:
    with engine.connect() as conn:
        return set(conn.execute(select(db.tenant_channels.c.tenant_id, db.tenant_channels.c.channel_id)).all())


def test_a_fresh_database_has_the_default_tenant():
    with db.get_engine().connect() as conn:
        row = conn.execute(select(db.tenants)).mappings().one()
    assert row["tenant_id"] == DEMO_TENANT_ID and row["status"] == "active"


def test_link_channels_is_idempotent():
    engine = db.get_engine()
    now = db.utcnow()
    with engine.begin() as conn:
        conn.execute(insert(db.channels), _channel("UC1", "demo"))
        db.link_channels(conn, DEMO_TENANT_ID, ["UC1"], now)
        db.link_channels(conn, DEMO_TENANT_ID, ["UC1"], now)
    assert _links(engine) == {(DEMO_TENANT_ID, "UC1")}


def test_one_channel_can_be_tracked_by_two_tenants():
    # Stored once, linked twice: collecting it never costs twice.
    engine = db.get_engine()
    now = db.utcnow()
    with engine.begin() as conn:
        conn.execute(insert(db.tenants), {"tenant_id": "demo-42", "name_ar": "متجر",
                                          "status": "active", "created_at": now})
        conn.execute(insert(db.channels), _channel("UC1", "demo"))
        db.link_channels(conn, DEMO_TENANT_ID, ["UC1"], now)
        db.link_channels(conn, "demo-42", ["UC1"], now)
    assert _links(engine) == {(DEMO_TENANT_ID, "UC1"), ("demo-42", "UC1")}


def test_seed_roundtrip_keeps_tenants(tmp_path):
    engine = db.get_engine()
    now = db.utcnow()
    with engine.begin() as conn:
        conn.execute(insert(db.tenants), {"tenant_id": "demo-42", "name_ar": "متجر",
                                          "status": "active", "created_at": now})
        conn.execute(insert(db.channels), _channel("UC1", "demo"))
        db.link_channels(conn, "demo-42", ["UC1"], now)
    path = tmp_path / "seed.json.gz"
    db_tools.export(path)
    db.drop_db(engine)
    db.init_db(engine)
    db_tools.import_(path)
    assert db_tools.import_(path)["tenant_channels"] == 1  # idempotent
    assert _links(engine) == {("demo-42", "UC1")}


def test_a_seed_from_before_tenants_links_its_channels_to_the_default_tenant(tmp_path):
    import gzip
    import json

    path = tmp_path / "old_seed.json.gz"
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump({"channels": [{**_channel("UC9", "demo"), "updated_at": db.utcnow().isoformat()}]}, f)
    db_tools.import_(path)
    assert _links(db.get_engine()) == {(DEMO_TENANT_ID, "UC9")}
