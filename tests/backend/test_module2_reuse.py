"""Module 2 reuses Module 1's transcript + profile instead of a second Whisper pass."""

import pytest

mp = pytest.importorskip("module2_multimodal_rag.multimodal_profiler")


class FakeEmbedder:
    """Returns the same vector for every text."""

    def embed_query(self, text):
        return [0.1] * 384


def test_process_video_reuses_module1(monkeypatch, tmp_path):
    """Process video reuses module1."""
    def no_whisper(*a, **k):
        raise AssertionError("Whisper must not run when Module 1 has the transcript")
    monkeypatch.setattr(mp, "_transcribe_and_profile", no_whisper)
    monkeypatch.setattr(mp, "_text_embedder", lambda: FakeEmbedder())
    stored = {"transcript": "Aaj hum chapli kabab try kar rahe hain",
              "profile": {"topic": "Chapli kabab", "content_format": "Food tasting",
                          "transcript_summary": "Tasting chapli kabab in Peshawar."}}
    result = mp.process_video(video_path=str(tmp_path / "missing.mp4"), video_index=1, total_videos=1,
                              qdrant_client=None, groq_api_key="", module1_video=stored, verbose=False)
    assert result["transcript"] == stored["transcript"]
    assert result["text_profile"]["content_format"] == "Food tasting"
    assert result["text_vector"] == [0.1] * 384
    assert not any("Text branch" in e for e in result["errors"])


def test_process_video_falls_back_without_module1(monkeypatch, tmp_path):
    """Process video falls back without module1."""
    calls = []
    monkeypatch.setattr(mp, "_transcribe_and_profile",
                        lambda *a, **k: calls.append(1) or ("hello", {"topic": "x"}))
    monkeypatch.setattr(mp, "_text_embedder", lambda: FakeEmbedder())
    result = mp.process_video(video_path=str(tmp_path / "missing.mp4"), video_index=1, total_videos=1,
                              qdrant_client=None, groq_api_key="", module1_video=None, verbose=False)
    assert calls == [1] and result["transcript"] == "hello"
