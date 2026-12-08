"""Fact agent: search planning, quote verification, script check. No network, no LLM."""

from types import SimpleNamespace

import pytest
import requests

import pipeline.agents.fact_agent as fa
import pipeline.agents.scripting_agent as sa
from pipeline.local_llm import LocalLLMError

TEXT = "Sleeping on the left side clears acid 2.5 times faster. About 1,000 adults took part in the trial."
PLAN = {"factual": True, "kind": "health", "query": "reflux sleep side", "latest_query": "reflux study",
        "paper_query": "reflux sleep"}
FACT = {"fact": "Acid clears 2.5 times faster on your left side.",
        "quote": "Sleeping on the left side clears acid 2.5 times faster."}


def _src(text=TEXT, url="https://www.nhs.uk/reflux"):
    """A sample web source."""
    return fa._source("Reflux", url, text)


def _script(*voiceovers):
    """A script with these voiceover lines."""
    return SimpleNamespace(scenes=[SimpleNamespace(voiceover=v, caption="", timecode="0:00-0:03") for v in voiceovers])


def _found(kind="health"):
    """A Fact Agent result with one checked fact."""
    return {"status": "ok", "kind": kind, "topic": "Waking at 3 AM", "facts": fa.verify_facts([FACT], [_src()])}


@pytest.fixture
def online(monkeypatch, tmp_path):
    """Fact search on, Wikipedia and papers faked, Tavily without a key."""
    monkeypatch.setenv("FACT_SEARCH", "1")
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setattr(fa, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(fa, "search_wikipedia", lambda q: [_src()])
    monkeypatch.setattr(fa, "search_papers", lambda q: [])


def test_numbers():
    """Numbers."""
    assert fa.numbers("1,000 people, 2.50 times, 70%") == {"1000", "2.5", "70"}
    assert fa.numbers("100 and 10") == {"100", "10"}


def test_only_facts_really_in_a_source_are_kept():
    """Only facts really in a source are kept."""
    facts = fa.verify_facts([
        FACT,
        {"fact": "Acid clears 4 times faster.", "quote": FACT["quote"]},                   # wrong number
        {"fact": "Coffee cures reflux.", "quote": "Coffee cures reflux in every single patient."},   # invented
        {"fact": "Short.", "quote": "left side"}, "junk", None], [_src()])
    assert [f["fact"] for f in facts] == [FACT["fact"]]
    assert facts[0]["url"] == "https://www.nhs.uk/reflux" and facts[0]["site"] == "nhs.uk"


def test_links_must_be_http():
    """Links must be http."""
    assert _src(url="javascript:alert(1)") is None


def test_find_facts_and_cache(online, monkeypatch):
    """Find facts and cache."""
    answers = [PLAN, {"facts": [FACT]}, {"checks": [{"id": 1, "same": True, "relevant": True}]}]
    monkeypatch.setattr(fa, "chat_json", lambda *a, **k: answers.pop(0))
    found = fa.find_facts("Acid reflux at night")
    assert found["status"] == "ok" and len(found["facts"]) == 1
    assert fa.find_facts("Acid reflux at night") == found      # no LLM answers left: from the cache


def test_health_topics_are_always_searched(monkeypatch):
    """Health topics are always searched."""
    monkeypatch.setattr(fa, "chat_json", lambda *a, **k: {"factual": False, "kind": "health"})
    assert fa.plan_search("Acid Reflux and Heartburn")["factual"] is True
    monkeypatch.setattr(fa, "chat_json", lambda *a, **k: {"factual": True, "kind": "entertainment"})
    assert fa.plan_search("Skit: me vs my alarm clock")["factual"] is False


def test_focus_keeps_the_closest_sentences(monkeypatch):
    """Focus keeps the closest sentences."""
    text = " ".join(f"Filler sentence number {i} talks about other things entirely." for i in range(60))
    text += " Lying on your left side really helps with reflux."
    monkeypatch.setattr(fa, "embed_texts", lambda t: fa.np.array([[1.0] if "left side" in x or x == "q" else [0.1]
                                                                  for x in t]))
    short = fa.focus(text, "q")
    assert "left side" in short and len(short) < len(text) / 2


def test_pubmed_abstract_is_parsed(monkeypatch):
    """Pubmed abstract is parsed."""
    xml = (b"<S><PubmedArticle><PMID>7</PMID><ArticleTitle>Reflux <i>review</i></ArticleTitle><Abstract><AbstractText>"
           b"Left side sleeping lowers <b>acid</b> exposure.</AbstractText></Abstract></PubmedArticle></S>")
    monkeypatch.setattr(fa.requests, "get", lambda url, **k: SimpleNamespace(
        raise_for_status=lambda: None, content=xml, json=lambda: {"esearchresult": {"idlist": ["7"]}}))
    paper = fa.search_papers("reflux")[0]
    assert paper["title"] == "Reflux review" and paper["url"].endswith("/7/")
    assert paper["text"] == "Left side sleeping lowers acid exposure."


def test_audit_drops_facts_that_do_not_match_their_quote(monkeypatch):
    """Audit drops facts that do not match their quote."""
    facts = [{"id": i, "fact": f"f{i}", "quote": "q", "title": "t"} for i in (1, 2, 3, 4)]
    monkeypatch.setattr(fa, "chat_json", lambda *a, **k: {"checks": [
        {"id": 1, "same": False, "relevant": True}, {"id": 2, "same": True, "relevant": False},
        {"id": 3, "same": True, "relevant": True}]})            # 4 was not checked: dropped too
    assert [(f["id"], f["fact"]) for f in fa.audit_facts("T", facts)] == [(1, "f3")]


def test_non_factual_topic_is_not_searched(online, monkeypatch):
    """Non factual topic is not searched."""
    monkeypatch.setattr(fa, "chat_json", lambda *a, **k: {"factual": False})
    monkeypatch.setattr(fa, "search_all", lambda plan: pytest.fail("searched"))
    assert fa.find_facts("When your mom finds your snacks")["status"] == "not_needed"


def test_offline_and_llm_down_never_raise(online, monkeypatch):
    """Offline and LLM down never raise."""
    def down(*a, **k):
        raise requests.ConnectionError("offline")
    monkeypatch.setattr(fa, "chat_json", lambda *a, **k: PLAN)
    monkeypatch.setattr(fa, "search_wikipedia", down)
    monkeypatch.setattr(fa, "search_papers", down)
    found = fa.find_facts("Reflux")
    assert found["status"] == "unavailable" and "Do not state numbers" in fa.facts_prompt(found)

    def no_llm(*a, **k):
        raise LocalLLMError("down")
    monkeypatch.setattr(fa, "chat_json", no_llm)
    assert fa.find_facts("Reflux")["status"] == "unavailable"


def test_tavily_health_search_uses_trusted_sites(monkeypatch):
    """Tavily health search uses trusted sites."""
    sent = {}

    def post(url, json, timeout, headers):
        sent.update(json, auth=headers["Authorization"])
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {
            "results": [{"title": "T", "url": "https://nhs.uk/x", "content": TEXT}]})
    monkeypatch.setenv("TAVILY_API_KEY", "k")
    monkeypatch.setattr(fa.requests, "post", post)
    assert fa.search_tavily("reflux", "health", latest=True)[0]["site"] == "nhs.uk"
    assert "nhs.uk" in sent["include_domains"] and sent["time_range"] == "year" and sent["auth"] == "Bearer k"


def test_script_check_code_overrules_the_llm(monkeypatch):
    """Script check code overrules the LLM."""
    monkeypatch.setattr(fa, "chat_json", lambda *a, **k: {"claims": [
        {"scene": 1, "text": "Your left side clears acid 2.5 times faster", "facts": [1]},
        {"scene": 2, "text": "It clears acid 9 times faster", "facts": [1]},
        {"scene": 5, "text": "Follow us for more science.", "facts": []},
        {"scene": 5, "text": "Can you see your nose?", "facts": []}]})
    check = fa.check_script(_script("Your left side clears acid 2.5 times faster.", "It clears acid 9 times faster.",
                                    "And 80% of people sleep wrong.", "Take 20 mg tonight.", "Up at 3 AM?"), _found())
    assert [c["factIds"] for c in check["claims"]] == [[1], []]
    assert [u["scene"] for u in check["unverified"]] == [2, 3, 4]


def test_a_claim_hidden_in_a_question_is_checked_as_a_claim(monkeypatch):
    """A claim hidden in a question is checked as a claim."""
    seen = []
    monkeypatch.setattr(fa, "chat_json", lambda prompt, **k: seen.append(prompt) or {"claims": []})
    fa.check_script(_script("Did you know 3 AM is the most common wake-up time?", "Why do we wake up?",
                            "Many doubt it, but what if I told you it regrows in a month?"), _found())
    assert "Scene 1: 3 AM is the most common wake-up time." in seen[0] and "Scene 2: Why do we wake up?" in seen[0]
    assert "Many doubt it, It regrows in a month." in seen[0]


def test_amounts_in_words_need_a_source_and_plain_questions_do_not(monkeypatch):
    """Amounts in words need a source and plain questions do not."""
    monkeypatch.setattr(fa, "chat_json", lambda *a, **k: {"claims": [
        {"scene": 1, "text": "Why do some wake at 3 AM?", "facts": []},       # 3 is in the topic
        {"scene": 2, "text": "It heals in just a month", "facts": [1]}]})
    check = fa.check_script(_script("Why do some wake at 3 AM?", "It heals in just a month.", "It affects millions."),
                            _found())
    assert [u["scene"] for u in check["unverified"]] == [2, 3]


def test_medicine_advice_is_never_allowed_in_health_scripts(monkeypatch):
    """Medicine advice is never allowed in health scripts."""
    monkeypatch.setattr(fa, "chat_json", lambda *a, **k: {"claims": [
        {"scene": 1, "text": "Avoid long-term use of PPIs", "facts": [1]}]})      # "sourced" does not matter
    check = fa.check_script(_script("Avoid long-term use of PPIs.", "Natural remedies might be safer.",
                                    "Acid flows back.", "Magnesium can help.", "Ask your doctor."), _found())
    assert [(u["scene"], u["medical"]) for u in check["unverified"]] == [(1, True), (2, True), (4, True)]
    capsule = {"kind": "health", "topic": "Why your capsule floats"}
    assert not fa.medical_advice("Your capsule floats on water.", capsule)
    assert fa.medical_advice("Stop taking capsules.", capsule)


def test_a_claim_can_combine_two_facts(monkeypatch):
    """A claim can combine two facts."""
    found = {"status": "ok", "kind": "other", "topic": "Hiccups", "facts": [
        {"id": 1, "fact": "He hiccuped for 68 years.", "quote": "for 68 years"},
        {"id": 2, "fact": "It began in 1922.", "quote": "In 1922 a hog fell on him"}]}
    monkeypatch.setattr(fa, "chat_json", lambda *a, **k: {"claims": [
        {"scene": 1, "text": "From 1922 he hiccuped 68 years", "facts": [1, 2]}]})
    assert fa.check_script(_script("From 1922 he hiccuped 68 years"), found)["unverified"] == []


def _bad(text="Coffee cures it", scene=2):
    """A check result with one unverified line."""
    return {"claims": [], "unverified": [{"text": text, "scene": scene}]}


CLEAN = {"claims": [], "unverified": []}


def test_line_without_a_source_is_replaced(monkeypatch):
    """Line without a source is replaced."""
    checks = [_bad(), CLEAN]
    monkeypatch.setattr(fa, "check_script", lambda *a: checks.pop(0))
    monkeypatch.setattr(fa, "look_up", lambda *a: [])
    monkeypatch.setattr(fa, "chat_json", lambda *a, **k: {"scenes": [
        {"scene": 1, "voiceover": "must not change this", "caption": ""},
        {"scene": 2, "voiceover": "Your left side clears acid faster.", "caption": "Left side"}]})
    script = _script("Reflux at night?", "Coffee cures it.")
    fixed, _, check = fa.ground_script(script, _found())
    assert [s.voiceover for s in fixed.scenes] == ["Reflux at night?", "Your left side clears acid faster."]
    assert check == CLEAN and script.scenes[1].voiceover == "Coffee cures it."


def test_source_found_later_keeps_the_line(monkeypatch):
    """Source found later keeps the line."""
    checks = [_bad("Acid rises"), CLEAN]
    monkeypatch.setattr(fa, "check_script", lambda *a: checks.pop(0))
    monkeypatch.setattr(fa, "look_up", lambda *a: [{"id": 1, "fact": "Acid rises.", "quote": "q"}])
    monkeypatch.setattr(fa, "fix_lines", lambda *a: pytest.fail("line had a source"))
    script = _script("a", "Acid rises.")
    same, found, _ = fa.ground_script(script, _found())
    assert same is script and [f["id"] for f in found["facts"]] == [1, 2]


def test_grounded_script_reaches_the_result(monkeypatch):
    """Grounded script reaches the result."""
    prompts, script, fixed = [], _script("a"), _script("b")
    scores = {"overall": 8.0, "style_match": 8.0, "timing": 8.0, "structure": 8.0, "hook_strength": 8.0,
              "original": True, "language_ok": True, "feedback": []}
    found = {**_found(), "sources": [_src()]}
    monkeypatch.setattr(sa, "generate_script", lambda prompt, *a: prompts.append(prompt) or script)
    monkeypatch.setattr(sa, "evaluate_script", lambda *a: dict(scores))
    monkeypatch.setattr(sa.fact_agent, "ground_script", lambda s, f: (fixed, f, CLEAN))
    monkeypatch.setattr(sa.safety, "check_script", lambda s: sa.safety.Verdict(True))
    context = {"profile": {}, "baseline": sa.build_style_baseline([], {}), "examples": []}
    best, meta = sa.run_mode("full_pipeline", "T", context, [], "Contrarian", facts=found)
    assert best is fixed and FACT["fact"] in prompts[0]
    assert meta["facts"]["check"] == CLEAN and "sources" not in meta["facts"]


def test_percent_sign_survives_the_voiceover_cleanup():
    """Percent sign survives the voiceover cleanup."""
    assert sa._clean_spoken("It loses 75% of its tissue! #liver") == "It loses 75 percent of its tissue!"


def test_transcription_loops_are_dropped():
    """Transcription loops are dropped."""
    assert sa.is_transcription_loop("I'm not sure what to do here. I guess I'll go back to the first level. " * 5)
    assert not sa.is_transcription_loop("The top one was directed and the bottom one was described, same idea and "
                                        "same model, so it is not the tool, it is the direction you give it today.")
