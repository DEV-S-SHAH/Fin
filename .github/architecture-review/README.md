# Nightly architecture review

Runs the `improve-codebase-architecture` skill once a day and publishes the result as a GitHub issue, so the finding arrives as a notification instead of a local HTML file nobody opens.

- Workflow: [`.github/workflows/architecture-review.yml`](../workflows/architecture-review.yml)
- Instructions for the agent: [`prompt.md`](prompt.md)
- Report extractor: [`.github/scripts/extract_report.py`](../scripts/extract_report.py)
- Publisher: [`.github/scripts/publish_architecture_review.py`](../scripts/publish_architecture_review.py)
- Default schedule: `0 23 * * *` (23:00 UTC, 04:30 IST)

## What a run does

1. Checks out the last 60 commits, enough for the skill's hot-spot pass over `git log`.
2. Probes the model so a bad model or missing key fails in a minute, not in forty.
3. Runs `opencode run --agent plan --format json` with the skill and the CI overrides in `prompt.md`, then keeps the last assistant message that carries the fingerprint line (a trailing summary cannot shadow the report).
4. Refuses to publish if the agent touched the working tree.
5. Replaces the body of the single open `architecture-review` issue.

The job is read-only: `permissions: contents: read`, the `plan` agent, no commit, no push, no pull request.

## Staying quiet

The report ends with a fingerprint of its candidate slugs. The publisher compares it with the previous issue body and skips the edit when nothing changed, so a quiet week means no notifications.

## Model

The default is a free model, so the job works with no secrets configured. To use a stronger one, pick an id from `opencode models` and set it, along with the key for that provider:

```sh
gh variable set ARCH_REVIEW_MODEL --body "<provider>/<model>"
gh secret set ANTHROPIC_API_KEY   # or OPENAI_API_KEY / GEMINI_API_KEY / NVIDIA_API_KEY
```

Those four keys are passed through to the job when present. A model that cannot answer fails the run at the probe step with the model name in the error.

## Running it yourself

```sh
gh workflow run architecture-review.yml
gh workflow run architecture-review.yml -f scope=sandbox_engine
gh run watch
```

Locally, the same job is one command:

```sh
opencode run --agent plan --model opencode/nemotron-3.5-lightning-free \
  "$(cat .github/architecture-review/prompt.md)"
```

## Acting on a finding

The issue is a set of candidates, not a plan. Pick one, then come back to the skill interactively: it continues with a grilling loop and records any rejected candidate as an ADR so the next review does not re-suggest it.
