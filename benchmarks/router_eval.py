"""Hand-labelled evaluation of ``classify_question`` (ticket 11).

Labels are written by a person reading each question, not produced by the
classifier. ``qa_eval`` labels are by index into ``qa_eval.QUESTIONS``;
``claude_parity`` labels follow the question's category. A company-profile question
(which exchange, when does the fiscal year end) has no QuestionType yet, so it is
labelled ``other`` on purpose.

    python -m benchmarks.router_eval            # per-type precision / recall
"""

from __future__ import annotations

import argparse
import collections

from benchmarks.claude_parity.questions import QUESTIONS as PARITY
from sandbox_engine.qa_eval import QUESTIONS
from sandbox_engine.question_type import QuestionType as T, classify_question

_F, _C, _S, _N, _R = T.FIGURE, T.CORPUS_EVENT, T.STRUCTURAL, T.NARRATIVE, T.RELATIONSHIP

#: index into qa_eval.QUESTIONS -> true type
QA_LABELS: dict[int, T] = {
    **{i: _F for i in range(0, 25)},
    25: _F, 26: _C, 27: _C, 28: _C, 29: _C, 30: _F, 31: _F,
    32: _S, 33: _S, 34: _S, 35: _S, 36: _S, 37: _S,
    38: _N, 39: _N, 40: _N, 41: _R, 42: _R, 43: _N, 44: _R,
    45: _F, 46: _F, 47: _F, 48: _F, 49: _C, 50: T.GENERAL, 51: _S,
    52: _F, 53: _F, 54: _F, 55: _F, 56: _F, 57: T.MARKET_DATA, 58: T.MARKET_DATA,
    59: _F, 60: _F, 61: _F,
}

#: claude_parity category -> true type, by hand. A forward-looking or live-price question is
#: ``market_data`` whatever its category; the ids below are the ones that differ from their category.
_CATEGORY = {"profile": T.OTHER, "calendar": T.OTHER, "figure": _F, "derived": _F, "comparison": _F,
             "refuse": _F}
_BY_ID = {"i01": T.CROSS_COMPANY, "i02": T.CROSS_COMPANY,
          "n01": T.MARKET_DATA, "n02": T.MARKET_DATA, "n05": T.MARKET_DATA,
          "n03": _C, "n04": _C, "n06": _C,
          "f01": T.MARKET_DATA, "f02": T.MARKET_DATA, "f03": T.MARKET_DATA, "f04": T.MARKET_DATA,
          "f05": T.MARKET_DATA}
_COMPANIES = {"i01": 2, "i02": 2}


#: Written after the rules were tuned on the two sets above, and not used to
#: tune them: (question, company_count, true type). Non-Apple, and covering the
#: types the two sets lack.
HELD_OUT: list[tuple[str, int, T]] = [
    ("What did Microsoft's CFO say about cloud margins on the latest earnings call?", 1, T.MANAGEMENT_COMMENTARY),
    ("Summarize management's prepared remarks about Tesla's delivery outlook", 1, T.MANAGEMENT_COMMENTARY),
    ("Did Nvidia's export-control risk language change between its last two 10-Ks?", 1, T.CHANGE_OVER_TIME),
    ("Which risk factors did Amazon add after its restatement 8-K?", 1, T.CHANGE_OVER_TIME),
    ("Who are Tesla's main suppliers?", 1, T.RELATIONSHIP),
    ("Which subsidiaries does Alphabet list in its 10-K?", 1, T.RELATIONSHIP),
    ("Does Netflix's 10-K mention content licensing costs as a risk?", 1, T.NARRATIVE),
    ("Why does Boeing say its production slowed?", 1, T.NARRATIVE),
    ("How many Form 4 filings did Meta's directors submit in 2025?", 1, T.CORPUS_EVENT),
    ("Which part of the 10-K covers legal proceedings?", 1, T.STRUCTURAL),
    ("Compare Pfizer and Merck net income in fiscal 2024", 2, T.CROSS_COMPANY),
    ("What is Intel's 52-week high?", 1, T.MARKET_DATA),
    ("Is Costco stock overvalued?", 1, T.MARKET_DATA),
    ("What is an 8-K?", 1, T.GENERAL),
    ("How much did Home Depot spend on capital expenditures in fiscal 2024?", 1, T.FIGURE),
    ("What was PepsiCo's free cash flow last fiscal year?", 1, T.FIGURE),
]


def labelled() -> list[tuple[str, str, int, T]]:
    """(set, question, company_count, true type)."""
    assert len(QUESTIONS) == len(QA_LABELS), "label every qa_eval question"
    rows = [("qa_eval", q[1], 1, QA_LABELS[i]) for i, q in enumerate(QUESTIONS)]
    for q in PARITY:
        rows.append(("claude_parity", q["question"], _COMPANIES.get(q["id"], 1),
                     _BY_ID.get(q["id"], _CATEGORY.get(q["category"], _F))))
    return rows


def score() -> tuple[dict, list]:
    rows = labelled()
    tp, fp, fn = (collections.Counter() for _ in range(3))
    wrong = []
    for src, q, n, truth in rows:
        got = classify_question(q, company_count=n).type
        if got is truth:
            tp[truth] += 1
        else:
            fp[got] += 1
            fn[truth] += 1
            wrong.append((src, q, truth.value, got.value))
    out = {}
    for t in T:
        p = tp[t] / (tp[t] + fp[t]) if tp[t] + fp[t] else None
        r = tp[t] / (tp[t] + fn[t]) if tp[t] + fn[t] else None
        out[t.value] = {"support": tp[t] + fn[t], "precision": p, "recall": r}
    out["_accuracy"] = sum(tp.values()) / len(rows)
    out["_n"] = len(rows)
    return out, wrong


def score_held_out() -> tuple[float, list]:
    wrong = []
    for q, n, truth in HELD_OUT:
        got = classify_question(q, company_count=n).type
        if got is not truth:
            wrong.append((q, truth.value, got.value))
    return 1 - len(wrong) / len(HELD_OUT), wrong


def main() -> None:
    argparse.ArgumentParser().parse_args()
    res, wrong = score()
    fmt = lambda x: "  -  " if x is None else f"{x:5.2f}"
    print(f"{'type':24}{'n':>4}  prec   recall")
    for t in T:
        r = res[t.value]
        print(f"{t.value:24}{r['support']:>4}  {fmt(r['precision'])}  {fmt(r['recall'])}")
    print(f"\naccuracy {res['_accuracy']:.3f} over {res['_n']} questions")
    for w in wrong:
        print(" MISS", w)
    acc, hw = score_held_out()
    print(f"\nheld-out accuracy {acc:.3f} over {len(HELD_OUT)} questions")
    for w in hw:
        print(" MISS", w)


if __name__ == "__main__":
    main()
