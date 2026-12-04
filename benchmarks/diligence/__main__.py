"""``python -m benchmarks.diligence --bank benchmarks/diligence/banks/meta_100.md``"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmarks.diligence import report, runner  # noqa: E402
from benchmarks.diligence.bank import load_bank  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bank", required=True)
    ap.add_argument("--db", default=str(ROOT / "data" / "sandbox.lbug"))
    ap.add_argument("--out", default=str(ROOT / "benchmarks" / "results" / "diligence"))
    ap.add_argument("--only", default="", help="comma-separated question numbers")
    ap.add_argument("--from-capture", default="", help="re-grade a saved capture instead of asking")
    ap.add_argument("--no-pin", action="store_true", help="do not pin the bank's ticker as the subject")
    args = ap.parse_args(argv)

    bank = load_bank(args.bank)
    out = Path(args.out)
    stem = Path(args.bank).stem
    if args.from_capture:
        caps = runner.load(Path(args.from_capture))
    else:
        only = {int(x) for x in args.only.split(",") if x} or None
        ask = runner.graph_ask(Path(args.db), None if args.no_pin else bank.ticker)
        caps = runner.run_bank(bank, ask, only=only)
        runner.save(caps, out / f"{stem}.capture.json")
    rows = report.grade_all(bank, caps)
    summary = report.summarise(rows)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{stem}.summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    md = report.render(bank.company, rows, summary)
    (out / f"{stem}.md").write_text(md, encoding="utf-8")
    print(md.split("## By section")[0])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
