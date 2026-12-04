"""The synthetic demo dataset (backend/sample_data.py): the agents must recover the signal baked into it."""

from datetime import datetime, timezone

from backend import sample_data
from backend.agents import alerts_diagnosis_agent, audience_agent, behavior_analysis_agent, trend_prediction_agent

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def test_generation_is_deterministic():
    assert sample_data.generate(NOW) == sample_data.generate(NOW)


def test_load_is_a_no_op_once_there_are_posts():
    assert sample_data.load(now=NOW)["videos"] > 1000
    assert sample_data.load(now=NOW) == {}


def test_agents_find_the_baked_in_signal(tmp_path, monkeypatch):
    monkeypatch.setattr(behavior_analysis_agent, "STORE_PATH", tmp_path / "pattern_store.json")
    sample_data.load()  # dated relative to the real clock, as the agents read it
    patterns = behavior_analysis_agent.run()
    titles = " ".join(p["title"] for p in patterns)
    assert "المقاطع القصيرة" in titles  # shorts beat long videos
    assert "مناسبات وطنية" in titles  # national-event posts outperform

    accuracy = trend_prediction_agent.model_accuracy()
    assert accuracy["status"] == "ok" and accuracy["beats_baseline"]

    kinds = {a["kind"] for a in alerts_diagnosis_agent.alerts(7)}
    assert kinds == {"spike", "drop"}

    assert audience_agent.accuracy()["n"] == 120
