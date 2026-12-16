"""The answer memory: repeats are served, failures are never replayed."""
from sandbox_engine import answer_cache


def setup_function(_):
    answer_cache.clear()


GOOD = {"answer": "Revenue was **$1**. [E1]", "verdict": "SUPPORTED"}


def test_a_repeat_is_served_from_memory_and_marked():
    k = answer_cache.key("What is NVDA revenue?", "NVDA", "agents")
    answer_cache.put(k, GOOD)
    hit = answer_cache.get(answer_cache.key("  what is nvda   revenue ", "NVDA", "agents"))
    assert hit["answer"] == GOOD["answer"] and hit["from_memory"] is True
    assert "from_memory" not in GOOD  # the stored copy is not mutated


def test_a_different_mode_or_ticker_is_a_different_answer():
    answer_cache.put(answer_cache.key("q", "NVDA", "agents"), GOOD)
    assert answer_cache.get(answer_cache.key("q", "NVDA", "hybrid")) is None
    assert answer_cache.get(answer_cache.key("q", "AAPL", "agents")) is None


def test_failures_are_never_stored():
    k = answer_cache.key("q", "NVDA")
    for bad in ({"answer": "", "error": "503"}, {"answer": "x", "error": "boom"},
                {"answer": "x", "status": "error"}):
        answer_cache.put(k, bad)
        assert answer_cache.get(k) is None


def test_entries_expire(monkeypatch):
    k = answer_cache.key("q")
    answer_cache.put(k, GOOD)
    monkeypatch.setattr(answer_cache, "TTL_SECONDS", -1.0)
    assert answer_cache.get(k) is None


def test_oldest_goes_first(monkeypatch):
    monkeypatch.setattr(answer_cache, "MAX_ENTRIES", 2)
    for q in "abc":
        answer_cache.put(answer_cache.key(q), GOOD)
    assert answer_cache.get(answer_cache.key("a")) is None
    assert answer_cache.get(answer_cache.key("c")) is not None
