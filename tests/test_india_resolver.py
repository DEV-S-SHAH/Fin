"""Tests for the ticker -> CIN resolver."""

import json
from datetime import datetime, timezone

from india_graph.config import IndiaConfig
from india_graph.resolver import TickerCINResolver


def test_resolve_cached_mapping(tmp_path):
    cache = tmp_path / "ticker_cin.json"
    cache.write_text(json.dumps({
        "loaded_at": datetime.now(timezone.utc).isoformat(),
        "symbol_to_cin": {"RELIANCE": "L17110MH1973PLC019786", "TCS": "L22210MH1995PLC084781"},
        "cin_to_symbol": {"L17110MH1973PLC019786": "RELIANCE", "L22210MH1995PLC084781": "TCS"},
    }))
    cfg = IndiaConfig(resolver_cache_path=cache)
    r = TickerCINResolver(cfg)
    assert r.resolve("RELIANCE") == "L17110MH1973PLC019786"
    assert r.resolve("tcs") == "L22210MH1995PLC084781"  # case-insensitive
    assert r.resolve("UNKNOWN") is None


def test_register_and_bulk_register():
    cfg = IndiaConfig()
    r = TickerCINResolver(cfg)
    r.register("INFY", "L85110KA1981PLC004174")
    assert r.resolve("INFY") == "L85110KA1981PLC004174"
    assert r.is_cached("INFY")

    r.bulk_register([("WIPRO", "L45101KA1945PLC020844"), ("HDFCBANK", "L99999MH1994PLC081704")])
    assert r.resolve("WIPRO") == "L45101KA1945PLC020844"
    assert r.resolve("HDFCBANK") == "L99999MH1994PLC081704"


def test_stats():
    cfg = IndiaConfig()
    r = TickerCINResolver(cfg)
    r.bulk_register([("A", "C1"), ("B", "C2")])
    s = r.stats()
    assert s["symbols_cached"] >= 2
    assert s["cins_cached"] >= 2


def test_reverse_resolve():
    cfg = IndiaConfig()
    r = TickerCINResolver(cfg)
    r.register("RELIANCE", "L17110MH1973PLC019786")
    assert r.reverse_resolve("L17110MH1973PLC019786") == "RELIANCE"
    assert r.reverse_resolve("L17110MH1973PLC019786".lower()) == "RELIANCE"
    assert r.reverse_resolve("L99999") is None


def test_load_seed(tmp_path):
    import json
    from datetime import datetime, timezone

    from india_graph.resolver import TickerCINResolver

    cache = tmp_path / "seed.json"
    cache.write_text(json.dumps({
        "loaded_at": datetime.now(timezone.utc).isoformat(),
        "symbol_to_cin": {"RELIANCE": "L17110MH1973PLC019786", "TCS": "L22210MH1995PLC084781"},
        "cin_to_symbol": {"L17110MH1973PLC019786": "RELIANCE", "L22210MH1995PLC084781": "TCS"},
    }))
    r = TickerCINResolver.load_seed(cache)
    assert r.resolve("RELIANCE") == "L17110MH1973PLC019786"
    assert r.resolve("TCS") == "L22210MH1995PLC084781"
    assert r.reverse_resolve("L17110MH1973PLC019786") == "RELIANCE"


def test_resolve_by_isin_from_cache(tmp_path):
    cache = tmp_path / "ticker_cin.json"
    cache.write_text(json.dumps({
        "loaded_at": datetime.now(timezone.utc).isoformat(),
        "symbol_to_cin": {},
        "cin_to_symbol": {},
        "isin_to_cin": {"ine002a01018": "L17110MH1973PLC019786"},
    }))
    r = TickerCINResolver(IndiaConfig(resolver_cache_path=cache))
    assert r.resolve_isin("INE002A01018") == "L17110MH1973PLC019786"
    assert r.resolve_isin("INE000000000") is None


def test_register_with_isin_survives_a_save(tmp_path):
    cache = tmp_path / "ticker_cin.json"
    r = TickerCINResolver(IndiaConfig(resolver_cache_path=cache))
    r.register("RELIANCE", "L17110MH1973PLC019786", isin="INE002A01018")
    r.bulk_register([("TCS", "L22210MH1995PLC084781")])  # persists to disk
    again = TickerCINResolver(IndiaConfig(resolver_cache_path=cache))
    assert again.resolve_isin("INE002A01018") == "L17110MH1973PLC019786"
