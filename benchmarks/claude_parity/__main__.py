"""Claude-parity benchmark: does FinGraph answer the way Claude's reference answer does?

Every question in ``questions.py`` has an answer Claude wrote and the checks drawn from it. The runner
asks a live server's ``/api/ask``, judges each answer against its checks, and writes the two answers
side by side so a miss can be read, not just counted.

    python -m benchmarks.claude_parity [--base URL] [--only id,id] [--category c] [--horizon h]
                                       [--workers N] [--min-pass 0.9]

Questions about *now* read a fresh quote or filing date from a source that is not FinGraph (``live.py``);
when that source cannot be reached the question is reported SKIP, never passed. Writes
``benchmarks/results/claude_parity.{json,md}``; exits non-zero below ``--min-pass`` (skips excluded).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmarks.claude_parity.client import BASE, Client  # noqa: E402
from benchmarks.claude_parity.compare import judge, similarity  # noqa: E402
from benchmarks.claude_parity.live import Live  # noqa: E402
from benchmarks.claude_parity.questions import AS_OF, QUESTIONS  # noqa: E402

OUT = ROOT / "benchmarks" / "results"


@dataclass
class Row:
    id: str
    category: str
    horizon: str
    question: str
    reference: str
    answer: str
    status: str            # PASS | FAIL | SKIP
    why: str
    similarity: float
    seconds: float
    route: str
    verdict: str


def run(base: str, questions: list[dict[str, Any]], workers: int) -> list[Row]:
    client = Client(base)
    client.login()
    live = Live()

    def one(q: dict[str, Any]) -> Row:
        t0 = time.time()
        res = client.ask(q["question"])
        seconds = time.time() - t0
        answer = str(res.get("answer") or res.get("text") or res.get("error") or "")
        verdict = judge(q["checks"], answer, live) if "error" not in res else None
        status = "FAIL" if verdict is None else {True: "PASS", False: "FAIL", None: "SKIP"}[verdict.passed]
        grade = res.get("grade") if isinstance(res.get("grade"), dict) else {}
        return Row(q["id"], q["category"], q["horizon"], q["question"], q["reference"], answer, status,
                   res.get("error") if verdict is None else verdict.why, round(similarity(q["reference"], answer), 2),
                   round(seconds, 1), str(res.get("route") or ""), str(res.get("verdict") or grade.get("verdict") or ""))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(one, questions))


def render(rows: list[Row]) -> str:
    graded = [r for r in rows if r.status != "SKIP"]
    passed = sum(r.status == "PASS" for r in rows)
    lines = [f"# Claude-parity benchmark ({len(rows)} questions, references written {AS_OF})", "",
             f"**{passed}/{len(graded)} pass**" + (f", {len(rows) - len(graded)} skipped" if len(rows) != len(graded) else ""), "",
             "| horizon | category | pass | total |", "|---|---|---|---|"]
    for h in ("past", "present", "future"):
        for c in sorted({r.category for r in rows if r.horizon == h}):
            sel = [r for r in rows if r.horizon == h and r.category == c and r.status != "SKIP"]
            lines.append(f"| {h} | {c} | {sum(r.status == 'PASS' for r in sel)} | {len(sel)} |")
    lines += ["", "## Misses", ""]
    for r in rows:
        if r.status == "PASS":
            continue
        lines += [f"### {r.id} [{r.status}] {r.question}", f"- why: {r.why}",
                  f"- **Claude:** {r.reference}", f"- **FinGraph** ({r.route} {r.verdict}, {r.seconds}s): "
                  + r.answer.replace("\n", " ")[:600], ""]
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--only", default="")
    ap.add_argument("--category", default="")
    ap.add_argument("--horizon", default="")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--min-pass", type=float, default=0.0)
    args = ap.parse_args(argv)

    only = {x for x in args.only.split(",") if x}
    chosen = [q for q in QUESTIONS
              if (not only or q["id"] in only) and (not args.category or q["category"] == args.category)
              and (not args.horizon or q["horizon"] == args.horizon)]
    rows = run(args.base, chosen, args.workers)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "claude_parity.json").write_text(json.dumps([asdict(r) for r in rows], indent=1))
    md = render(rows)
    (OUT / "claude_parity.md").write_text(md)
    print(md)
    graded = [r for r in rows if r.status != "SKIP"]
    rate = sum(r.status == "PASS" for r in graded) / max(1, len(graded))
    return 0 if rate >= args.min_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
