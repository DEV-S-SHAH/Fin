"""Synthetic SEC Company Facts payloads (no network)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any


def entry(val: Any, end: str, *, start: str | None = None, form: str = "10-K", fy: int = 2025,
          fp: str = "FY", accn: str = "0000320193-25-000079", filed: str = "2025-10-31",
          decimals: Any = -6) -> dict[str, Any]:
    row: dict[str, Any] = {"end": end, "val": Decimal(str(val)) if not isinstance(val, Decimal) else val,
                           "accn": accn, "fy": fy, "fp": fp, "form": form, "filed": filed}
    if start:
        row["start"] = start
    if decimals is not None:
        row["decimals"] = decimals
    return row


def payload(cik: int, facts: dict[str, dict[str, list[dict[str, Any]]]], name: str = "Co") -> dict[str, Any]:
    """``facts = {tag: {unit: [entries]}}``."""
    return {"cik": cik, "entityName": name,
            "facts": {"us-gaap": {t: {"label": t, "units": u} for t, u in facts.items()}}}


REV = "RevenueFromContractWithCustomerExcludingAssessedTax"


def apple() -> dict[str, Any]:
    """Apple: fiscal year ends the last Saturday of September (Sep 28 2024, Sep 27 2025)."""
    fy24 = dict(accn="0000320193-24-000123", filed="2024-11-01", fy=2024)
    fy25 = dict(accn="0000320193-25-000079", filed="2025-10-31", fy=2025)
    q1_25 = dict(form="10-Q", fp="Q1", accn="0000320193-25-000008", filed="2025-01-31", fy=2025)
    q2_25 = dict(form="10-Q", fp="Q2", accn="0000320193-25-000057", filed="2025-05-02", fy=2025)
    q1_24 = dict(form="10-Q", fp="Q1", accn="0000320193-24-000006", filed="2024-02-02", fy=2024)
    return payload(320193, {
        REV: {"USD": [
            entry(383285000000, "2023-09-30", start="2022-10-02", accn="0000320193-23-000106", filed="2023-11-03", fy=2023),
            entry(391035000000, "2024-09-28", start="2023-10-01", **fy24),
            # the FY2025 10-K prints FY2024 again, still labelled fy=2025 by SEC
            entry(391035000000, "2024-09-28", start="2023-10-01", **fy25),
            entry(416161000000, "2025-09-27", start="2024-09-29", **fy25),
            entry(119575000000, "2023-12-30", start="2023-09-25", **q1_24),
            entry(124300000000, "2024-12-28", start="2024-09-29", **q1_25),
            entry(95359000000, "2025-03-29", start="2024-12-29", **q2_25),
            entry(219659000000, "2025-03-29", start="2024-09-29", **q2_25),  # six months to date
        ]},
        "GrossProfit": {"USD": [entry(180683000000, "2024-09-28", start="2023-10-01", **fy24),
                                entry(195201000000, "2025-09-27", start="2024-09-29", **fy25)]},
        "AssetsCurrent": {"USD": [entry(152987000000, "2024-09-28", **fy24)]},
        "LiabilitiesCurrent": {"USD": [entry(176392000000, "2024-09-28", **fy24)]},
        "EarningsPerShareDiluted": {"USD/shares": [entry("6.08", "2024-09-28", start="2023-10-01", decimals=2, **fy24)]},
        "SomeCustomTag": {"USD": [entry(1, "2024-09-28", start="2023-10-01", **fy24)]},
    }, "Apple Inc.")


def microsoft() -> dict[str, Any]:
    fy25 = dict(accn="0000789019-25-000100", filed="2025-07-30", fy=2025)
    q1_25 = dict(form="10-Q", fp="Q1", accn="0000789019-24-000200", filed="2024-10-30", fy=2025)
    return payload(789019, {
        REV: {"USD": [entry(245122000000, "2024-06-30", start="2023-07-01", accn="0000789019-24-000100",
                            filed="2024-07-30", fy=2024),
                      entry(281724000000, "2025-06-30", start="2024-07-01", **fy25),
                      entry(65585000000, "2024-09-30", start="2024-07-01", **q1_25)]},
    }, "Microsoft Corp")
