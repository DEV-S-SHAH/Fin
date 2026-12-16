"""A balance split by segment is named after the balance, never as a bare segment figure."""

from sandbox_engine.parser import Number, TableCell, name_balance_breakdowns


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
    _category, cells = name_balance_breakdowns(_tables())[1]

    assert {c.canonical_name for c in cells} == {"Goodwill: Cloud", "Goodwill"}
    assert {c.category for c in cells} == {"balance_sheet"}


def test_a_table_without_that_total_is_left_alone():
    tables = _tables(total_label="Total revenue")

    assert name_balance_breakdowns(tables) == tables


def test_a_split_of_unearned_revenue_adds_the_current_and_long_term_rows():
    sheet = [_cell(label, d, v, "Unearned Revenue")
             for label, values in (("Short-term unearned revenue", (60.0, 70.0)),
                                   ("Long-term unearned revenue", (4.0, 5.0)))
             for d, v in zip(DATES, values)]
    note = [_cell("Cloud", d, v) for d, v in zip(DATES, (14.0, 15.0))]
    note += [_cell("Total", d, v) for d, v in zip(DATES, (64.0, 75.0))]

    _category, cells = name_balance_breakdowns([("balance_sheet", sheet), ("other", note)])[1]

    assert {c.canonical_name for c in cells} == {"Unearned Revenue: Cloud", "Unearned Revenue"}


def test_two_balance_dates_in_one_year_are_not_added_together():
    dates = ("2025-06-30", "2025-12-31")
    sheet = [_cell("Goodwill", d, v) for d, v in zip(dates, (300.0, 330.0))]
    note = [_cell("Total", d, v) for d, v in zip(dates, (300.0, 330.0))]

    _category, cells = name_balance_breakdowns([("balance_sheet", sheet), ("other", note)])[1]

    assert {c.canonical_name for c in cells} == {"Goodwill"}
