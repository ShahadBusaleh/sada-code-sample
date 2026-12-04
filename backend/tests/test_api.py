import pytest
from fastapi.testclient import TestClient

from backend import auth, config
from backend.agents import llm_client
from backend.api import app
from backend.rate_limit import account_limiter, llm_limiter

@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    llm_limiter.reset()
    account_limiter.reset()
    with TestClient(app) as c:
        yield c


def _login(client) -> dict:
    token, _ = auth.issue_token()
    return {"Authorization": f"Bearer {token}"}


def test_health_is_public(client):
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"


def test_api_routes_require_token(client):
    assert client.get("/api/patterns").status_code == 401
    assert client.get("/api/patterns", headers={"Authorization": "Bearer garbage"}).status_code == 401


def test_the_shared_password_login_is_gone(client):
    assert client.post("/api/auth/login", json={"password": "anything"}).status_code in (404, 405)


def test_login_then_access(client):
    headers = _login(client)
    res = client.get("/api/patterns", headers=headers)
    assert res.status_code == 200
    assert isinstance(res.json(), list)  # startup built the store (empty here: the test database has no posts)


def test_tampered_and_expired_tokens_rejected(client, monkeypatch):
    token, _ = auth.issue_token()
    payload, sig = token.split(".")
    assert auth.verify_token(f"{payload}.{sig[:-2]}xx") is None

    monkeypatch.setattr(config, "TOKEN_TTL_HOURS", -1)
    expired, _ = auth.issue_token()
    assert auth.verify_token(expired) is None


def test_heavy_routes_are_rate_limited_per_tenant(client, monkeypatch):
    from backend.agents import behavior_analysis_agent

    monkeypatch.setattr(behavior_analysis_agent, "run", lambda: [])
    owner, other = _login(client), {"Authorization": f"Bearer {auth.issue_token('dev-other')[0]}"}
    from backend import db, tenancy
    from sqlalchemy import insert

    with db.get_engine().begin() as conn:
        conn.execute(insert(db.tenants).values(tenant_id="dev-other", name_ar="x", status="active", created_at=db.utcnow()))
    tenancy.forget_status()

    statuses = [client.post("/api/patterns/refresh", headers=owner).status_code for _ in range(config.HEAVY_RATE_LIMIT_PER_HOUR + 1)]
    assert statuses[:-1] == [200] * config.HEAVY_RATE_LIMIT_PER_HOUR
    assert statuses[-1] == 429
    assert client.post("/api/collector/run", headers=owner).status_code == 429  # one budget across both routes
    assert client.post("/api/patterns/refresh", headers=other).status_code == 200  # another tenant isn't affected


def test_rate_limiter_forgets_idle_clients(monkeypatch):
    from backend import rate_limit

    clock = iter(range(0, 10_000, 10))  # each hit 10 s after the last
    monkeypatch.setattr(rate_limit.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(rate_limit, "_PRUNE_ABOVE_KEYS", 3)
    limiter = rate_limit.SlidingWindowLimiter(limit=5, window_seconds=5)
    for i in range(50):
        limiter.check(f"ip-{i}")
    assert len(limiter._hits) <= 5


def test_llm_routes_rate_limited_and_map_missing_key_to_503(client, monkeypatch):
    def no_key(*_args):
        raise llm_client.MissingApiKeyError("no key")

    monkeypatch.setattr("backend.agents.content_optimizer_agent.run", no_key)
    headers = _login(client)
    draft = {"content_type": "video", "topic": "national_event", "platform_options": ["x"]}

    statuses = [
        client.post("/api/optimize", json=draft, headers=headers).status_code
        for _ in range(config.LLM_RATE_LIMIT_PER_MINUTE + 2)
    ]
    assert statuses[0] == 503
    assert statuses[-1] == 429


def test_llm_unexpected_error_returns_502(client, monkeypatch):
    def boom(*_args):
        raise RuntimeError("upstream exploded")

    monkeypatch.setattr("backend.agents.content_optimizer_agent.run", boom)
    headers = _login(client)
    draft = {"content_type": "video", "topic": "national_event"}
    res = client.post("/api/optimize", json=draft, headers=headers)
    assert res.status_code == 502
    assert "exploded" not in res.text


def test_spoofed_forwarded_for_does_not_change_client_key(monkeypatch):
    from starlette.requests import Request

    monkeypatch.setattr(config, "TRUSTED_PROXY_HOPS", 1)
    scope = {
        "type": "http",
        "headers": [(b"x-forwarded-for", b"6.6.6.6, 203.0.113.9")],
        "client": ("10.0.0.1", 1234),
    }
    assert auth.client_ip(Request(scope)) == "203.0.113.9"


@pytest.mark.parametrize("chain, expected", [
    (b"203.0.113.9, 10.1.2.3", "203.0.113.9"),                 # an internal load balancer behind the edge
    (b"6.6.6.6, 203.0.113.9, 10.1.2.3, 172.16.0.4", "203.0.113.9"),
    (b"10.0.0.5, 203.0.113.9", "203.0.113.9"),                 # a client claiming a private address: ignored
    (b"10.9.9.9", "10.9.9.9"),                                 # only internal hops: keep one rather than none
])
def test_internal_proxy_hops_are_skipped(monkeypatch, chain, expected):
    from starlette.requests import Request

    monkeypatch.setattr(config, "TRUSTED_PROXY_HOPS", 1)
    scope = {"type": "http", "headers": [(b"x-forwarded-for", chain)], "client": ("10.0.0.1", 1234)}
    assert auth.client_ip(Request(scope)) == expected
