"""Content graph (LangGraph): which agents run for which topic. No network, no LLM."""

import pytest

pytest.importorskip("langgraph")

import pipeline.graph as g
from pipeline.local_llm import LocalLLMError

FOUND = {"status": "ok", "kind": "science", "facts": [{"id": 1}], "topic": "t"}


@pytest.fixture
def ran(monkeypatch):
    """Fake agents that record the order they run in; topics with 'skit' are not factual."""
    calls = []

    def trend(state):
        calls.append("trend")
        return {"research_output": {"topic": "liver facts", "supporting_evidence": [{"video_title": "v"}]},
                "research_error": None}

    def plan(topic, niche, trend):
        calls.append("plan")
        return {"status": "not_needed" if "skit" in topic else "planned", "facts": [], "topic": topic}

    def write(topic, facts=None, on_variant=None, **kwargs):
        calls.append(("write", topic, facts["status"]))
        on_variant(0)
        return ["script"]

    monkeypatch.setattr(g.research_agent, "research_agent", trend)
    monkeypatch.setattr(g.fact_agent, "plan_facts", plan)
    monkeypatch.setattr(g.fact_agent, "research_facts", lambda planned: calls.append("facts") or FOUND)
    monkeypatch.setattr(g.scripting_agent, "generate_variants", write)
    return calls


def test_factual_topic_goes_through_the_fact_agent(ran):
    """Factual topic goes through the fact agent."""
    steps = []
    out = g.run_content_graph({}, "liver", on_progress=lambda step, detail: steps.append((step, detail)))
    assert ran == ["plan", "facts", ("write", "liver", "ok")] and out["scripts"] == ["script"]
    assert steps == [(1, ""), (2, ""), (3, "1 sourced facts found")]


def test_script_mode_reaches_the_writer(ran, monkeypatch):
    """Script mode reaches the writer (the app's comparison switch)."""
    modes = []
    monkeypatch.setattr(g.scripting_agent, "generate_variants", lambda topic, mode, **k: modes.append(mode) or [])
    g.run_content_graph({}, "liver")
    g.run_content_graph({}, "liver", mode="no_history")
    assert modes == ["full_pipeline", "no_history"]


def test_skit_skips_the_fact_agent(ran):
    """Skit skips the fact agent."""
    g.run_content_graph({}, "office skit")
    assert ran == ["plan", ("write", "office skit", "not_needed")]


def test_without_a_topic_the_trend_agent_picks_one(ran):
    """Without a topic the trend agent picks one."""
    g.run_content_graph({}, niche="Science")
    assert ran == ["trend", "plan", "facts", ("write", "liver facts", "ok")]


def test_agent_errors_reach_the_caller(ran, monkeypatch):
    """Agent errors reach the caller."""
    def down(*a, **k):
        raise LocalLLMError("Ollama down")
    monkeypatch.setattr(g.scripting_agent, "generate_variants", down)
    with pytest.raises(LocalLLMError, match="Ollama down"):
        g.run_content_graph({}, "liver")
