"""Model loads from several server threads at once must not break (meta-tensor race)."""
import threading

from pipeline import embeddings


def test_concurrent_first_loads_are_serialised_and_loaded_once(monkeypatch):
    """Concurrent first loads are serialised and loaded once."""
    active, peak, created = [0], [0], []
    gate = threading.Lock()

    class FakeST:
        def __init__(self, name, device=None):
            with gate:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            threading.Event().wait(0.05)          # a slow load: overlapping threads would collide here
            created.append(name)
            with gate:
                active[0] -= 1

    import sentence_transformers
    monkeypatch.setattr(sentence_transformers, "SentenceTransformer", FakeST)
    monkeypatch.setattr(embeddings, "_models", {})

    names = ["a", "b", "a", "c", "b", "a"]
    threads = [threading.Thread(target=embeddings._model, args=(n,)) for n in names]
    [t.start() for t in threads]
    [t.join() for t in threads]

    assert peak[0] == 1                            # never two loads at the same time
    assert sorted(created) == ["a", "b", "c"]      # each model loaded exactly once
