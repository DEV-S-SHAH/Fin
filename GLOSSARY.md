# India Company Graph

A chat-first product that gathers Indian company documents from NSE, BSE, MCA, and SEBI into a just-in-time graph, answers natural-language questions with provenance-tagged evidence, then destroys the graph when the session ends. Since ADR-0001 it is FinGraph's default market (India-first, every NSE/BSE-listed company), served from `ui/fingraph`.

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
A graph that exists only for the duration of a session and is destroyed when the session ends or times out. Never persisted, not even by the company cache.
_Avoid_: cache, store, repository

**Session TTL**:
The inactivity period after which a session graph is destroyed.
_Avoid_: expiry, timeout, retention

**JIT build**:
Building the session graph lazily, on the user's first question about a company.
_Avoid_: preload, eager load, warm-up

**Company isolation**:
The rule that one session graph holds exactly one company; cross-company questions in a single-company session are refused. Peer comparison builds one isolated session graph per company and never merges them.
_Avoid_: multi-tenant graph, cross-company graph, global graph

**Provenance tag**:
The evidence quality label assigned by retrieval code (STATED, DERIVED, INFERRED, EXTERNAL, GAP), never by the model.
_Avoid_: confidence score, citation grade, quality flag

**Direct answer**:
An answer to a question that needs no graph analysis (a greeting, the company catalogue, or a finance concept with no issuer, period or figure in it), served on the `GENERAL` route without reading any filing. Every sentence is tagged EXTERNAL, so it reduces to QUALIFIED (ADR-0003).
_Avoid_: chit-chat mode, LLM fallback, general route answer

**Graph analysis**:
Answering from an issuer's own filings in the knowledge graph: the KNOWN route (fact resolver or model over retrieved evidence) or the COLD_START route. Required whenever a question names an issuer, a period or a filed figure.
_Avoid_: RAG, search, lookup

**Fiscal year end**:
The last day of a company's financial year. Default March 31 for Indian companies; per-company override allowed.
_Avoid*: financial year close, accounting year end

**NIFTY 50**:
The 50 most liquid NSE-listed companies. Formerly the launch scope; since ADR-0001 only the offline directory fallback and the beta benchmark (`^NSEI`).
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

**Market**:
Which pipeline a request belongs to: `US` (SEC, `sandbox_engine`, LadybugDB) or `IN` (`india_graph`). Selected in the UI; selects a pipeline, never merges them.
_Avoid_: region, exchange, country mode

**India company identity**:
The tuple (CIN, NSE symbol, BSE code, ISIN) for one Indian listed company. CIN is canonical; the rest are aliases and may be blank, except ISIN.
_Avoid_: ticker (alone), company ID

**Canonical key**:
The string that names an Indian company everywhere on disk and in the graph: its CIN, or `ISIN:<isin>` when the CIN is unresolved.
_Avoid_: primary key, company slug

**CIN unresolved**:
A flag on a company bound by ISIN because no CIN could be resolved. A CIN is never guessed; MCA facts for it are GAP.
_Avoid_: unknown CIN, placeholder CIN

**BSE code**:
The six-digit BSE scrip code (e.g., 500325). An alias for a CIN.
_Avoid_: scrip ID, BSE ticker

**Company directory**:
The merged list of every NSE (main board + SME) and BSE listed equity, keyed by ISIN, used for typeahead and resolution.
_Avoid_: universe, master list, resolver cache

**Company cache**:
The optional on-disk, per-company store of metadata and parsed Source records with a TTL per source. It holds no graphs, answers, provenance tags or raw payloads, and it is written atomically.
_Avoid_: session cache, graph cache, database

**Cache TTL**:
How long one source's cached records for one company count as fresh before they are fetched again. Distinct from session TTL.
_Avoid_: expiry, session TTL

**FY label**:
A period label derived by code from period-end dates and the fiscal calendar: `Q1FY26`, `H1FY26`, `9MFY26`, `FY26`. FY26 ends 31 Mar 2026 by default.
_Avoid_: fiscal quarter string, calendar quarter

**Indian number format**:
INR display with Indian digit grouping (1,23,45,678) and lakh (L, 10^5) or crore (Cr, 10^7) units. Values are stored in rupees.
_Avoid_: millions/billions for INR, lacs

**IST**:
India Standard Time (UTC+05:30, `Asia/Kolkata`), the display time zone for market = IN.
_Avoid_: local time, server time

**Standalone / consolidated basis**:
Whether a result filing covers the listed entity alone or its whole group. The two are separate series and are never mixed.
_Avoid_: group vs solo, combined

**Shareholding pattern**:
The quarterly split of holdings into promoter, FII, DII and public, plus the promoter pledge %, as filed with an exchange.
_Avoid_: ownership, cap table

**Corporate action**:
An exchange-filed event that changes shares or pays holders: dividend, split, bonus, buyback.
_Avoid_: event, distribution

**Market-data source**:
A source of prices (daily OHLCV), currently Yahoo Finance (`SYMBOL.NS`, then `.BO`). Its facts are always EXTERNAL.
_Avoid_: price feed, quote API

**Indicator**:
A technical measure (SMA, EMA, RSI, MACD, Bollinger, ATR, beta, drawdown) computed locally from price data. It is DERIVED and records its formula and inputs.
_Avoid_: signal, technical rating

**News source**:
A source of dated headlines and articles from outlets or RSS feeds. A news item is evidence only if it names the bound company, and it is always EXTERNAL.
_Avoid_: media feed, sentiment feed

**Research view**:
The multi-agent analysis of one company: analyst reports, bull/bear debate, research stance, risk panel, GAP list and research disclaimer. It is research, not advice.
_Avoid_: recommendation, rating, trade idea, signal

**Analyst agent**:
One LLM role in the research view (fundamentals, technical, news/sentiment, filings/governance) that writes a report over the shared evidence block. Its sentences are graded and never become evidence.
_Avoid_: bot, advisor, analyst (alone, which suggests a human)

**Research debate**:
The bounded rounds (default 2) in which a bull researcher and a bear researcher argue over the analyst reports, citing only evidence tags.
_Avoid_: discussion, chat

**Research manager**:
The role that turns the research debate into the research stance and lists the key evidence.
_Avoid_: portfolio manager, trader, decision maker

**Research stance**:
Bullish, Neutral or Bearish, with a Low/Medium/High confidence. It replaces any BUY/SELL/HOLD rating; a malformed stance fails closed to Neutral.
_Avoid_: rating, call, recommendation, target

**Risk panel**:
Aggressive, neutral and conservative reviewers who list risks and what would change the research stance. They never size positions.
_Avoid_: risk management, trade sizing

**GAP list**:
The ungrounded sentences removed from a research output, listed with the role that wrote them: what the corpus could not answer.
_Avoid_: errors, hallucinations

**Research disclaimer**:
The fixed SEBI "research, not investment advice" notice appended to every research output, export and saved report.
_Avoid_: legal footer, fine print

**Research report**:
A saved, dated research view for one canonical key, written atomically and idempotent on (key, date, config hash).
_Avoid_: memory, reflection, trade log

**Report diff**:
"What changed since last report": stance, key metrics and new announcements compared across two research reports. DERIVED.
_Avoid_: reflection, performance review

**SAMPLE data**:
Fixture records used when live sources fail. Always labelled SAMPLE DATA in the UI and never written to the company cache.
_Avoid_: demo data, mock data (in user-facing text)
