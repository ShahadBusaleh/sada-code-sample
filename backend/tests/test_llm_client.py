import pytest

from backend.agents import llm_client


class QuotaError(Exception):
    code = 429


class FakeModels:
    def __init__(self, key, log, exhausted):
        self.key, self.log, self.exhausted = key, log, exhausted

    def generate_content(self, model, contents, config):
        self.log.append((self.key, model))
        if (self.key, model) in self.exhausted:
            raise QuotaError("429 RESOURCE_EXHAUSTED")
        return type("R", (), {"text": f'{{"by": "{self.key}/{model}"}}'})()


@pytest.fixture()
def fake(monkeypatch):
    log, exhausted = [], set()
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "k1, k2")
    monkeypatch.setenv("GEMINI_MODEL", "flash")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "lite")
    monkeypatch.setattr(llm_client, "_load_env", lambda: None)
    monkeypatch.setattr(llm_client, "_exhausted", {})
    monkeypatch.setattr(llm_client, "_slow", {})
    monkeypatch.setattr(llm_client, "_client_for", lambda key: type("C", (), {"models": FakeModels(key, log, exhausted)})())
    return log, exhausted


def test_rotates_to_next_key_then_fallback_model(fake):
    log, exhausted = fake
    assert llm_client.generate_json("p") == '{"by": "k1/flash"}'

    exhausted.add(("k1", "flash"))
    assert llm_client.generate_json("p") == '{"by": "k2/flash"}'
    log.clear()
    assert llm_client.generate_json("p") == '{"by": "k2/flash"}'
    assert log == [("k2", "flash")]  # the exhausted key is skipped, not retried every call

    exhausted.add(("k2", "flash"))
    assert llm_client.generate_json("p") == '{"by": "k1/lite"}'


def test_all_exhausted_raises_clear_error(fake):
    _, exhausted = fake
    exhausted.update({("k1", "flash"), ("k2", "flash"), ("k1", "lite"), ("k2", "lite")})
    with pytest.raises(llm_client.QuotaExhaustedError):
        llm_client.generate_json("p")


def test_missing_key(monkeypatch):
    monkeypatch.setattr(llm_client, "_load_env", lambda: None)
    monkeypatch.setenv("GEMINI_API_KEY", " ")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(llm_client.MissingApiKeyError):
        llm_client.get_keys()


def test_overloaded_model_is_retried_then_skipped(fake, monkeypatch):
    log, _ = fake
    monkeypatch.setattr(llm_client, "OVERLOAD_BACKOFF_S", 0)

    class Busy(Exception):
        code = 503

    calls = {"n": 0}
    original = llm_client._client_for

    def busy_once(key):
        client = original(key)
        real = client.models.generate_content

        def flaky(model, contents, config):
            calls["n"] += 1
            if calls["n"] == 1:
                raise Busy("503 UNAVAILABLE")
            return real(model, contents, config)

        client.models.generate_content = flaky
        return client

    monkeypatch.setattr(llm_client, "_client_for", busy_once)
    assert llm_client.generate_json("p") == '{"by": "k1/flash"}'  # one short retry, same key/model
    assert llm_client._exhausted == {}  # a spike is not treated as an exhausted quota


def test_timed_out_model_is_skipped_for_every_key(fake, monkeypatch):
    log, _ = fake
    monkeypatch.setattr(llm_client, "OVERLOAD_BACKOFF_S", 0)
    original = llm_client._client_for

    class ReadTimeout(Exception):  # the shape httpx raises
        pass

    def slow_k1(key):
        client = original(key)
        if key == "k1":
            def hang(model, contents, config):
                log.append((key, model))
                raise ReadTimeout("timed out")
            client.models.generate_content = hang
        return client

    monkeypatch.setattr(llm_client, "_client_for", slow_k1)
    # A model that ran out of time is slow for every key: the next model answers instead of k2 waiting too.
    # k1 also times out on "lite", the last model, which is still tried with k2.
    assert llm_client.generate_json("p") == '{"by": "k2/lite"}'
    assert log == [("k1", "flash"), ("k1", "lite"), ("k2", "lite")]
    assert llm_client._exhausted == {}  # a timeout is not an exhausted quota
    log.clear()
    assert llm_client.generate_json("p") == '{"by": "k2/lite"}'  # flash is cooling down: not waited on again
    assert ("k1", "flash") not in log


def test_rotation_stops_at_the_deadline(fake, monkeypatch):
    monkeypatch.setattr(llm_client, "DEADLINE_S", -1)
    with pytest.raises(llm_client.DeadlineExceededError):
        llm_client.generate_json("p")


class OpenAIQuotaError(Exception):
    status_code = 429
    code = "insufficient_quota"  # OpenAI's .code is a string, not the HTTP status


def _fake_openai(monkeypatch, log, exhausted):
    def create(key):
        def _create(model, messages, response_format):
            log.append((key, model))
            if (key, model) in exhausted:
                raise OpenAIQuotaError("429")
            msg = type("M", (), {"content": f'{{"by": "{key}/{model}"}}'})()
            return type("R", (), {"choices": [type("Ch", (), {"message": msg})()]})()
        return _create

    completions = lambda key: type("X", (), {"create": staticmethod(create(key))})()
    monkeypatch.setattr(
        llm_client, "_openai_client_for",
        lambda key, base_url=None: type("O", (), {"chat": type("Chat", (), {"completions": completions(key)})()})(),
    )


def test_gemini_first_then_openai_fallback(fake, monkeypatch):
    log, exhausted = fake
    monkeypatch.setenv("OPENAI_API_KEY", "o1")
    monkeypatch.setenv("OPENAI_MODEL", "mini")
    monkeypatch.delenv("OPENAI_FALLBACK_MODEL", raising=False)
    _fake_openai(monkeypatch, log, exhausted)

    assert llm_client.get_model() == "flash"
    assert llm_client.generate_json("p") == '{"by": "k1/flash"}'
    assert ("o1", "mini") not in log  # OpenAI is not called while Gemini answers

    exhausted.update({("k1", "flash"), ("k2", "flash"), ("k1", "lite"), ("k2", "lite")})
    assert llm_client.generate_json("p") == '{"by": "o1/mini"}'  # every Gemini key/model out: OpenAI takes over


def test_openai_only_without_gemini_key(monkeypatch):
    log, exhausted = [], set()
    monkeypatch.setattr(llm_client, "_load_env", lambda: None)
    monkeypatch.setattr(llm_client, "_exhausted", {})
    monkeypatch.setattr(llm_client, "_slow", {})
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "o1")
    monkeypatch.setenv("OPENAI_MODEL", "mini")
    _fake_openai(monkeypatch, log, exhausted)
    assert llm_client.get_model() == "mini"
    assert llm_client.generate_json("p") == '{"by": "o1/mini"}'


def test_groq_first_then_gemini_once_groq_is_out(fake, monkeypatch):
    log, exhausted = fake
    monkeypatch.setenv("GROQ_API_KEY", "g1")
    monkeypatch.setenv("GROQ_MODEL", "oss")
    monkeypatch.setenv("GROQ_FALLBACK_MODEL", "")
    _fake_openai(monkeypatch, log, exhausted)

    assert llm_client.get_model() == "oss"
    assert llm_client.generate_json("p") == '{"by": "g1/oss"}'
    assert ("k1", "flash") not in log  # Gemini isn't called while Groq answers

    exhausted.add(("g1", "oss"))  # Groq's free quota is spent
    assert llm_client.generate_json("p") == '{"by": "k1/flash"}'


class BadJsonError(Exception):
    status_code = 400


def test_invalid_json_from_one_model_falls_back_without_cooldown(fake, monkeypatch):
    # Groq refuses a reply that isn't valid JSON with 400 json_validate_failed: the next model gets it.
    log, _ = fake
    calls = []

    class Models:
        def __init__(self, key):
            self.key = key

        def generate_content(self, model, contents, config):
            calls.append((self.key, model))
            if model == "flash":
                raise BadJsonError("Error code: 400 - {'error': {'code': 'json_validate_failed'}}")
            return type("R", (), {"text": f'{{"by": "{self.key}/{model}"}}'})()

    monkeypatch.setattr(llm_client, "_client_for", lambda key: type("C", (), {"models": Models(key)})())
    assert llm_client.generate_json("p") == '{"by": "k1/lite"}'
    assert llm_client.generate_json("p") == '{"by": "k1/lite"}'
    assert calls.count(("k1", "flash")) == 2  # a bad reply is not a dead key: still tried next time
    assert not llm_client._exhausted and not llm_client._slow


def test_other_bad_requests_still_fail_fast(fake, monkeypatch):
    class Models:
        def generate_content(self, model, contents, config):
            raise BadJsonError("Error code: 400 - prompt too long")

    monkeypatch.setattr(llm_client, "_client_for", lambda key: type("C", (), {"models": Models()})())
    with pytest.raises(BadJsonError):
        llm_client.generate_json("p")
