"""
graph.py — The content graph (LangGraph)
=========================================
Connects the agents from "what should I make?" to finished scripts. Each agent
runs only when it is needed:

    START ─ topic given? ── no ──→ trend_agent ─┐
                └─ yes ─────────────────────────┴→ plan_facts ─ factual? ── no ──→ scripting_agent → END
                                                                   └─ yes → fact_agent ──┘

  trend_agent      What to make: trending topics from YouTube (agents/research_agent.py).
  plan_facts       Is the topic factual? A skit or a vlog needs no sources.
  fact_agent       What is true: sourced facts from the web (agents/fact_agent.py).
  scripting_agent  Three variants in the creator's voice, built on those facts.
                   Inside it, each finished script goes back to the Fact Agent's
                   check, and lines without a source are rewritten.

In the app the creator looks at the trends and picks a topic (or types their
own), so the server starts the graph with a topic. Without one the graph takes
the Trend Agent's best topic and runs on its own.
"""

from __future__ import annotations

from functools import lru_cache

from langgraph.graph import END, START, StateGraph

from pipeline.agents import fact_agent, research_agent, scripting_agent
from pipeline.state import PipelineState

# Progress steps shown by the UI while scripts are made (ScriptScreen.jsx GEN_STEPS)
STEP_PLAN, STEP_FACTS, STEP_WRITE = 1, 2, 3          # STEP_WRITE + n = variant n


def _progress(state: PipelineState, step: int, detail: str = "") -> None:
    """Report the current step, if anyone is listening."""
    if state.get("on_progress"):
        state["on_progress"](step, detail)


# ─── Nodes ─────────────────────────────────────────────────────────────────────

def trend_node(state: PipelineState) -> dict:
    """Trend Agent: pick the best trend as the topic."""
    out = research_agent.research_agent(state)
    best = out["research_output"]
    return {**out, "topic": best["topic"],
            "trend": {"why_trending": best.get("why_trending", ""), "suggested_angle": best.get("suggested_angle", ""),
                      "evidence": [{"title": e["video_title"]} for e in best["supporting_evidence"]]}}


def plan_facts_node(state: PipelineState) -> dict:
    """Decide whether the topic needs web facts."""
    _progress(state, STEP_PLAN)
    niche = (state.get("creator_profile") or {}).get("creator_niche") or state.get("creator_niche", "")
    return {"facts": fact_agent.plan_facts(state["topic"], niche, state.get("trend"))}


def fact_node(state: PipelineState) -> dict:
    """Fact Agent: find and check the facts."""
    _progress(state, STEP_FACTS)
    return {"facts": fact_agent.research_facts(state["facts"])}


def scripting_node(state: PipelineState) -> dict:
    """Scripting Agent: write and score the scripts."""
    facts = state["facts"]
    note = (f"{len(facts['facts'])} sourced facts found" if facts["facts"] else
            "No web facts needed for this topic" if facts["status"] == "not_needed" else "")
    return {"scripts": scripting_agent.generate_variants(
        state["topic"], trend=state.get("trend"), profile=state.get("creator_profile"),
        paths=state.get("creator_paths"), facts=facts, mode=state.get("script_mode") or "full_pipeline",
        on_variant=lambda n: _progress(state, STEP_WRITE + n, note))}


# ─── Conditions ────────────────────────────────────────────────────────────────

def has_topic(state: PipelineState) -> str:
    """Route: did the caller already choose a topic?"""
    return "topic" if state.get("topic") else "no_topic"


def needs_search(state: PipelineState) -> str:
    """Not factual, fact search off, or already in the cache → straight to writing."""
    return "search" if state["facts"]["status"] == "planned" else "write"


@lru_cache(maxsize=1)
def content_graph():
    """Build and compile the graph."""
    graph = StateGraph(PipelineState)
    graph.add_node("trend_agent", trend_node)
    graph.add_node("plan_facts", plan_facts_node)
    graph.add_node("fact_agent", fact_node)
    graph.add_node("scripting_agent", scripting_node)
    graph.add_conditional_edges(START, has_topic, {"topic": "plan_facts", "no_topic": "trend_agent"})
    graph.add_edge("trend_agent", "plan_facts")
    graph.add_conditional_edges("plan_facts", needs_search, {"search": "fact_agent", "write": "scripting_agent"})
    graph.add_edge("fact_agent", "scripting_agent")
    graph.add_edge("scripting_agent", END)
    return graph.compile()


def run_content_graph(profile: dict, topic: str = "", trend: dict | None = None, niche: str = "",
                      paths=None, on_progress=None, mode: str = "full_pipeline") -> PipelineState:
    """
    Run the graph; the result's "scripts" is generate_variants()' list.

    Raises:
        LocalLLMError, SafetyBlocked: from the Scripting Agent, as before.
    """
    return content_graph().invoke({
        "creator_profile": profile, "creator_niche": niche or profile.get("creator_niche", ""),
        "topic": topic, "trend": trend, "creator_paths": paths, "on_progress": on_progress,
        "script_mode": mode})
