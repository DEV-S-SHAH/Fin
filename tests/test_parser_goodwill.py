"""A goodwill-by-segment table is named as goodwill, never as a bare segment figure."""

from sandbox_engine.parser import Number, TableCell, name_goodwill_breakdowns


def _cell(label, period, value, name=None):
    return TableCell(label=label, period=period, number=Number(value, False),
                     canonical_name=name or label, category="other", reported_label=period,
                     period_code="", period_start="", period_end=period, days_covered=0,
                     cumulative=False)


DATES = ("2025-06-30", "2026-06-30")


def _tables(total_label="Total"):
    sheet = [_cell("Goodwill", d, v) for d, v in zip(DATES, (300.0, 330.0))]
    note = [_cell("Cloud", d, v) for d, v in zip(DATES, (100.0, 110.0))]
    note += [_cell(total_label, d, v) for d, v in zip(DATES, (300.0, 330.0))]
    return [("balance_sheet", sheet), ("other", note)]


def test_rows_of_a_table_that_totals_to_goodwill_are_named_goodwill():
    _category, cells = name_goodwill_breakdowns(_tables())[1]

    assert {c.canonical_name for c in cells} == {"Goodwill: Cloud", "Goodwill"}
    assert {c.category for c in cells} == {"balance_sheet"}


def test_a_table_without_that_total_is_left_alone():
    tables = _tables(total_label="Total revenue")

    assert name_goodwill_breakdowns(tables) == tables
