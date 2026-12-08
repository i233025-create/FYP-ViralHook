"""E4 ablation: data handling and paired statistics — no models, no LLM."""

import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import ablation  # noqa: E402

REELS = [{"asr": "hum daray kar rahay hain farsh bait", "clean": "hum try kar rahe hain first bite"},
         {"asr": "bhati armi pakhir raglay nihari", "clean": "Bhatti Army pakher raghle"}]


def test_topic_of_strips_episode_and_team_credits():
    """Topic of strips episode and team credits."""
    assert ablation.topic_of("(Ep 10-30). Haji Fazal Tikka shop, Ashraf Road, Peshawar Kushbu laga kai Team- @x.mp4") \
        == "Haji Fazal Tikka shop, Ashraf Road, Peshawar"
    assert ablation.topic_of("Mutton pulao supremacy 🤌🏻Location- @hnfoodspk.mp4").startswith("Mutton pulao supremacy")


def test_asr_only_vocab_keeps_asr_errors_drops_shared_and_topic_words():
    """Asr only vocab keeps asr errors drops shared and topic words."""
    vocab = ablation.asr_only_vocab(REELS, ["Lahore ki nihari"])
    assert {"daray", "farsh", "bait", "bhati", "armi"} <= vocab
    assert "hum" not in vocab and "kar" not in vocab     # in the clean text too
    assert "nihari" not in vocab                         # topic word, not an ASR error


def test_leak_counts_per_100_words():
    """Leak counts per 100 words."""
    vocab = frozenset({"farsh", "bait"})
    pct, hits = ablation.leak("aaj farsh bait karo bhai", vocab)
    assert pct == 40.0 and hits == ["farsh", "bait"]
    assert ablation.leak("", vocab) == (0.0, [])


def test_paired_deltas_only_complete_pairs():
    """Paired deltas only complete pairs."""
    recs = [{"model": "m", "topic": "t", "hook": "h", "run": 1, "arm": "asr", "overall": 70},
            {"model": "m", "topic": "t", "hook": "h", "run": 1, "arm": "clean", "overall": 80},
            {"model": "m", "topic": "t", "hook": "h", "run": 2, "arm": "asr", "overall": 75}]
    assert ablation.paired_deltas(recs, "overall") == {"m": [10]}
    assert ablation.paired_deltas(recs, "human") == {}


def test_load_reels_and_examples(tmp_path):
    """Load reels and examples."""
    creator = tmp_path / "Hamza"
    creator.mkdir()
    (creator / "transcripts_small_en.json").write_text(
        json.dumps({"a.mp4": {"text": "we try kebab"}, "b.mp4": {"text": "pulao here"}}), encoding="utf-8")
    sheet = tmp_path / "sheet.csv"
    with sheet.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["creator", "file", "reel_url", "small", "largev3", "draft_from", "reference"])
        w.writerow(["Hamza", "a.mp4", "", "hum daray", "hum tray", "small", "hum try"])
        w.writerow(["Hamza", "b.mp4", "", "plao", "pulao", "small", "pulao"])
        w.writerow(["Hamza", "c.mp4", "", "x", "y", "small", ""])            # not labelled → skipped
        w.writerow(["Hamza", "d.mp4", "", "x", "y", "small", "z"])           # no English → skipped
    reels = []
    try:
        ablation.load_reels(sheet, "small", tmp_path)
    except SystemExit:      # only 2 usable reels (< 3)
        reels = None
    assert reels is None
    with sheet.open("a", encoding="utf-8-sig", newline="") as fh:
        csv.writer(fh).writerow(["Hamza", "a.mp4", "", "dubara", "", "small", "dobara"])
    reels = ablation.load_reels(sheet, "small", tmp_path)
    assert [r["asr"] for r in reels] == ["hum daray", "plao", "dubara"]
    ex = ablation.examples(reels, "clean")
    assert ex[0]["transcript_roman"] == "hum try" and ex[0]["transcript"] == "we try kebab"
