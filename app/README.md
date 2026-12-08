# The rebuilt platform (in progress)

See `docs/adr/0012-rebuild-on-postgresql.md` and `.scratch/adaptive-rag/spec.md`. The current web
app (`ui/`, `sandbox_engine/`) does not use this code yet.

```bash
pip install -r app/requirements.txt
docker compose -f app/compose.yaml up -d --wait
python -m app ingest                                   # the filings saved in the repo
python -m app search AAPL "How could tariffs hurt margins?"
python -m pytest tests/test_app_chunking.py tests/test_app_search.py -q
```

`FINRAG_DSN` points at another database. The search tests are skipped when none is reachable.

## Done

- Section-aware chunking, with tables kept with their headers and units
- Local embeddings
- Hybrid (keyword + meaning) search within one company

## Not yet

Figures from XBRL, live SEC fetch, accession numbers and links in citations, fiscal periods and
year ends, parent-section links, reranker, router, graph retrieval, written and verified answers,
web UI. CI has no PostgreSQL, so the search tests run only on a developer machine.
