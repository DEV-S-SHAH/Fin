You are running the **improve-codebase-architecture** skill as an unattended nightly job.

Load the skill now — `@improve-codebase-architecture` — and follow its process. This file overrides it only where a headless CI run differs from an interactive session in a terminal.

## Overrides for this run

1. **No HTML, no browser.** Skip the skill's HTML report and its "open the file" step. Do not try to launch anything.
2. **Do not write files.** The job is read-only. Your report is your final message; the workflow captures stdout and publishes it. Never edit, create, move or delete a repository file, and do not run git commands that write.
3. **Scope.** Unless a focus is appended below, choose the hot spots yourself from `git log --oneline -50` (the checkout is shallow but carries 60 commits). If the history has no clear hot spot, widen the net.
4. **Output.** Your final message must be the report itself: GitHub-flavoured Markdown, ready to paste into an issue body, under ~250 lines. Begin with the `# Architecture review — YYYY-MM-DD` heading — never open with "The review is complete" or "Here's a summary". GitHub renders Mermaid inside ```` ```mermaid ```` fences, so use Mermaid for the before/after diagrams and plain tables/lists for everything else. Do not restate the findings in a summary or sign-off afterwards — the report is the last thing you write, and it ends with the fingerprint comment.
5. **Three to five candidates.** Depth over coverage — a shallow module you can name precisely beats a survey.

## Read before proposing

- `AGENTS.md` — the invariants you must not weaken (provenance assignment, company isolation, deterministic SEC parsing, idempotency, the Tier-1 SLA).
- `GLOSSARY.md` — use its domain terms for domain concepts.
- `docs/adr/` — do not re-litigate an accepted ADR unless the friction is real, and then say so explicitly.

A candidate that would weaken an invariant is not a candidate. Say nothing rather than proposing one.

## Report shape

```markdown
# Architecture review — YYYY-MM-DD

## Candidates

### 1. <short title, names the deepening>

| | |
| --- | --- |
| **Strength** | Strong / Worth exploring / Speculative |
| **Files** | `path/one.py`, `path/two.py` |

**Problem** — one sentence on the friction.

**Solution** — plain English, no interfaces yet.

**Benefits** — is it locality, leverage, test surface, or all three? Be specific about which test gets easier.

```mermaid
flowchart LR
  subgraph before [Before]
    ...
  end
  subgraph after [After]
    ...
  end
```

### 2. ...

## Top recommendation

Which candidate to tackle first, and the one-sentence reason.

<!-- architecture-review-fingerprint: candidate-slug-one,candidate-slug-two -->
```

## The fingerprint line

The last line of the report must be exactly that HTML comment, with the candidate slugs in kebab-case, sorted alphabetically, comma-separated, no spaces. It is the only dedupe signal: when the findings are unchanged it must stay byte-identical so the workflow suppresses the notification. Do not put anything after it.

## Vocabulary

Architecture terms come from the `codebase-design` skill: **module**, **interface**, **implementation**, **depth**, **seam**, **adapter**, **leverage**, **locality**, plus the deletion test and "the interface is the test surface". Do not drift into "component", "service", "API" or "boundary".
