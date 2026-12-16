from sandbox_engine import related, yahoo


def story(title, tagged, link="https://finance.yahoo.com/news/a"):
    return {"title": title, "publisher": "Reuters", "link": link, "related_tickers": tagged,
            "provider_publish_time": 1_790_000_000}


def test_only_stories_about_the_issuer_are_linked(monkeypatch):
    monkeypatch.setattr(yahoo, "news", lambda ticker, **kw: [
        story("about it", ["AAPL"]),
        story("someone else", ["MSFT"]),
        story("only mentions it", ["GOOG", "AAPL"]),
        story("unsafe link", ["AAPL"], link="javascript:alert(1)"),
    ])
    assert [x["title"] for x in related.links("aapl")] == ["AAPL quote and profile", "about it"]


def test_quote_page_stays_when_yahoo_returns_nothing(monkeypatch):
    monkeypatch.setattr(yahoo, "news", lambda ticker, **kw: [])
    assert [x["kind"] for x in related.links("AAPL")] == ["quote"]


def test_a_value_that_is_not_a_ticker_is_not_looked_up(monkeypatch):
    monkeypatch.setattr(yahoo, "news", lambda *a, **kw: 1 / 0)
    assert related.links("AAPL&q=x") == []
    assert related.links("") == []
