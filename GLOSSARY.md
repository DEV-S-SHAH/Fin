# India Company Graph

A chat-first product that gathers Indian company documents from NSE, BSE, MCA, and SEBI into a just-in-time graph, answers natural-language questions with provenance-tagged evidence, then destroys the graph when the session ends.

## Language

**CIN**:
The MCA Corporate Identification Number — the canonical legal identifier for one Indian company.
_Avoid_: ticker, symbol, company code, registry ID

**Ticker symbol**:
The exchange trading symbol (e.g., RELIANCE on NSE/BSE). An alias for a CIN, not the company identity itself.
_Avoid_: stock code, scrip code, company ID

**ISIN**:
International Securities Identification Number. An alias for a CIN.
_Avoid_: security ID, ticker

**Session graph**:
The in-memory graph built just-in-time for one user session, scoped to exactly one company (one CIN).
_Avoid_: company graph, persistent graph, database

**Ephemeral graph**:
A graph that exists only for the duration of a session and is destroyed when the session ends or times out.
_Avoid_: cache, store, repository

**Session TTL**:
The inactivity period after which a session graph is destroyed.
_Avoid_: expiry, timeout, retention

**JIT build**:
Building the session graph lazily, on the user's first question about a company.
_Avoid_: preload, eager load, warm-up

**Company isolation**:
The rule that one session graph holds exactly one company; cross-company questions are refused.
_Avoid_: multi-tenant graph, cross-company graph, global graph

**Provenance tag**:
The evidence quality label assigned by retrieval code (STATED, DERIVED, INFERRED, EXTERNAL, GAP), never by the model.
_Avoid_: confidence score, citation grade, quality flag

**Fiscal year end**:
The last day of a company's financial year. Default March 31 for Indian companies; per-company override allowed.
_Avoid*: financial year close, accounting year end

**NIFTY 50**:
The initial launch scope — the 50 most liquid NSE-listed companies.
_Avoid*: Nifty, NSE 50, top 50

**Source**:
One origin of company facts (NSE, BSE, MCA, Yahoo Finance, Google Finance) behind a single `fetch(company) -> records` interface. Sources yield typed records and never touch the session graph.
_Avoid_: scraper (the HTTP helper a source may use), feed, provider

**Aggregator source**:
A source that republishes market data rather than disclosing it (Yahoo Finance, Google Finance). Its facts are always EXTERNAL.
_Avoid_: secondary exchange, fallback NSE

**Board meeting**:
An exchange intimation that a company's board will meet on a date for a stated purpose (e.g., financial results, dividend). Distinct from the announcement of its outcome.
_Avoid_: AGM, board outcome

**Result filing**:
An exchange filing of financial results for one period (quarterly, half-yearly, annual), carrying its period dates, audit and consolidation status. Its fiscal year comes from the company's fiscal year end.
_Avoid_: earnings, report

**Exchange document**:
A PDF attached to an announcement or board meeting (outcome letters, results, annual reports), fetched only from allow-listed exchange archive hosts.
_Avoid_: attachment blob, file

**Document chunk**:
A citable span of one page of an exchange document, keeping its page number and whether its text came from OCR.
_Avoid_: passage, snippet, embedding

**OCR page**:
A page whose text was transcribed by an OCR model (LiteParse's ocria-nano or Tesseract) instead of read from the PDF's text layer. Its chunks are INFERRED, never STATED.
_Avoid_: scanned text, image text
