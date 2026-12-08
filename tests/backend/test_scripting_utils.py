"""
test_scripting_utils.py
=======================
Tests for pure utility functions in server.py and pipeline/agents/scripting_agent.py

Tests _parse_timecode, _scene_to_frontend, _script_to_variant,
_extract_style_params — no API keys, no models needed.
"""

import sys
import pytest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent.resolve()))


# ── Import utilities from server.py ───────────────────────────────────────────

from server import _parse_timecode, _scene_to_frontend, _script_to_variant


class TestParseTimecode:
    """Reading "0:03-0:08" timecodes."""

    def test_standard_format(self):
        """Standard format."""
        start, end = _parse_timecode("0:03-0:08")
        assert start == "00:03"
        assert end   == "00:08"

    def test_double_digit_minutes(self):
        """Double digit minutes."""
        start, end = _parse_timecode("1:30-1:45")
        assert start == "01:30"
        assert end   == "01:45"

    def test_em_dash_separator(self):
        """Em dash separator."""
        start, end = _parse_timecode("0:00–0:05")
        assert start == "00:00"
        assert end   == "00:05"

    def test_invalid_returns_fallback(self):
        """Invalid returns fallback."""
        start, end = _parse_timecode("invalid")
        assert start == "00:00"
        assert end   == "00:05"

    def test_zero_start(self):
        """Zero start."""
        start, end = _parse_timecode("0:00-0:03")
        assert start == "00:00"
        assert end   == "00:03"

    def test_padding_single_digit_minutes(self):
        """Padding single digit minutes."""
        start, _ = _parse_timecode("0:05-0:10")
        assert start == "00:05"


class TestSceneToFrontend:
    """Converting a scene for the frontend."""

    def test_returns_dict_with_required_keys(self):
        """Returns dict with required keys."""
        scene = {
            "timecode":  "0:00-0:03",
            "clip_idea": "Talking head footage",
            "caption":   "TEST CAPTION",
            "voiceover": "This is a test voiceover.",
        }
        result = _scene_to_frontend(scene, 0, 5)
        required = {"id", "startTime", "endTime", "segment", "voiceover", "caption", "shot", "visual"}
        assert required.issubset(result.keys())

    def test_timecode_parsed_correctly(self):
        """Timecode parsed correctly."""
        scene = {"timecode": "0:08-0:15", "clip_idea": "", "caption": "", "voiceover": ""}
        result = _scene_to_frontend(scene, 2, 5)
        assert result["startTime"] == "00:08"
        assert result["endTime"]   == "00:15"

    def test_segment_hook_for_index_0(self):
        """Segment hook for index 0."""
        scene = {"timecode": "0:00-0:03", "clip_idea": "", "caption": "", "voiceover": ""}
        result = _scene_to_frontend(scene, 0, 5)
        assert result["segment"] == "HOOK"

    def test_segment_conclusion_for_last(self):
        """Segment conclusion for last."""
        scene = {"timecode": "0:22-0:27", "clip_idea": "", "caption": "", "voiceover": ""}
        result = _scene_to_frontend(scene, 4, 5)
        assert result["segment"] == "CONCLUSION"

    def test_talking_head_shot_detection(self):
        """Talking head shot detection."""
        scene = {"timecode": "0:00-0:03", "clip_idea": "talking head footage", "caption": "", "voiceover": ""}
        result = _scene_to_frontend(scene, 0, 5)
        assert "talking head" in result["shot"].lower()

    def test_screen_recording_shot_detection(self):
        """Screen recording shot detection."""
        scene = {"timecode": "0:00-0:03", "clip_idea": "screen recording of code", "caption": "", "voiceover": ""}
        result = _scene_to_frontend(scene, 0, 5)
        assert "screen" in result["shot"].lower()

    def test_voiceover_and_caption_preserved(self):
        """Voiceover and caption preserved."""
        scene = {
            "timecode":  "0:00-0:03",
            "clip_idea": "",
            "caption":   "MY CAPTION",
            "voiceover": "My voiceover text.",
        }
        result = _scene_to_frontend(scene, 0, 5)
        assert result["caption"]   == "MY CAPTION"
        assert result["voiceover"] == "My voiceover text."


class TestExtractStyleParams:
    """Reading style settings from a profile."""

    def test_returns_required_keys(self):
        """Returns required keys."""
        from pipeline.agents.scripting_agent import _extract_style_params
        profile = {
            "signature_hooks":   ["Contrarian", "Bold Claim"],
            "dominant_tone":     "Inspirational",
            "avg_pacing":        "Fast-paced",
            "typical_structure": "Hook → Explanation",
            "target_audience":   "Young adults",
        }
        params = _extract_style_params(profile)
        assert "hook_type"  in params
        assert "structure"  in params
        assert "tone"       in params
        assert "pacing"     in params

    def test_picks_first_hook(self):
        """Picks first hook."""
        from pipeline.agents.scripting_agent import _extract_style_params
        profile = {"signature_hooks": ["Contrarian", "Bold Claim"]}
        params = _extract_style_params(profile)
        assert params["hook_type"] == "Contrarian"

    def test_handles_empty_profile(self):
        """Handles empty profile."""
        from pipeline.agents.scripting_agent import _extract_style_params
        params = _extract_style_params({})
        assert isinstance(params, dict)


class TestScriptToVariant:
    """Converting a script into a variant card."""

    META = {
        "mode": "full_pipeline",
        "structure": "Hook → Explanation",
        "regen_triggered": False,
        "evaluator_scores": {
            "style_match": 8.0, "timing": 10.0, "structure": 6.0,
            "hook_strength": 7.5, "overall": 7.88, "feedback": ["Cut 10 words."],
        },
    }

    def test_labels_follow_variant_index(self):
        """Labels follow variant index."""
        script = {"concept_name": "Test", "hook_type": "Contrarian", "scenes": []}
        labels = [_script_to_variant(script, self.META, "T", i)["label"] for i in range(3)]
        assert labels == ["VARIANT A", "VARIANT B", "VARIANT C"]

    def test_scores_are_evaluator_scores_times_ten(self):
        """Scores are evaluator scores times ten."""
        script = {"concept_name": "Test", "hook_type": "Contrarian", "scenes": []}
        result = _script_to_variant(script, self.META, "Test", 0)
        assert result["styleConsistency"] == 80
        assert result["timingFit"] == 100
        assert result["structureAlignment"] == 60
        assert result["hookAlignment"] == 75
        assert result["overall"] == 79
        assert result["feedback"] == ["Cut 10 words."]

    def test_unmeasured_metric_stays_none(self):
        """Unmeasured metric stays none."""
        script = {"concept_name": "Test", "hook_type": "Contrarian", "scenes": []}
        meta = {**self.META, "evaluator_scores": {**self.META["evaluator_scores"], "style_match": None}}
        assert _script_to_variant(script, meta, "Test", 0)["styleConsistency"] is None

    def test_no_invented_scores_without_evaluation(self):
        """No invented scores without evaluation."""
        script = {"concept_name": "Test", "hook_type": "Contrarian", "scenes": []}
        result = _script_to_variant(script, {}, "Test", 0)
        assert result["overall"] is None and result["styleConsistency"] is None

    def test_scores_clamped_0_to_100(self):
        """Scores clamped 0 to 100."""
        script = {"concept_name": "Test", "hook_type": "Contrarian", "scenes": []}
        meta = {"evaluator_scores": {"style_match": 999, "hook_strength": -5,
                                     "structure": 7, "timing": 5, "overall": 5}}
        result = _script_to_variant(script, meta, "Test", 0)
        for key in ("styleConsistency", "hookAlignment", "structureAlignment", "timingFit", "overall"):
            assert 0 <= result[key] <= 100

    def test_topic_and_regen_flag_preserved(self):
        """Topic and regen flag preserved."""
        script = {"concept_name": "Test", "hook_type": "Contrarian", "scenes": []}
        result = _script_to_variant(script, {**self.META, "regen_triggered": True}, "My Topic", 0)
        assert result["topic"] == "My Topic"
        assert result["regenTriggered"] is True
