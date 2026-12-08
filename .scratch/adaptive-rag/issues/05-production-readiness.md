# Make `app/` production ready

Status: needs-triage

Nothing added after the first slice has been run or tested, at the owner's request.

- [ ] Run and test: on-demand SEC fetch, graph build, PDF finding, LiteParse parsing, private documents
- [ ] Measure time per stage on real companies before optimising further
- [ ] PostgreSQL in CI so the database tests run there
- [ ] Web API and UI on `app/`, with a background worker for fetching and embedding
- [ ] The 2.5 s budget for live answers (ADR-0012)
- [ ] Users, authentication and keeping one user's private documents from another
- [ ] Schema migrations, backups, structured logs, error monitoring
- [ ] Pinned dependency versions
- [ ] Licence review: OCRia-nano-1, web PDFs
