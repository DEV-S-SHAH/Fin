"""``chunk_body`` tags prose with the SEC item it sits under, with no <h1>-<h3>."""

from sandbox_engine.parser import chunk_body

LONG = "Net sales increased during the year because of higher demand for products. " * 3


def test_prose_follows_the_most_recent_item_heading():
    html = (
        "<div><div>Item 1A. Risk Factors</div></div>"
        f"<div><div>{LONG}risk text.</div></div>"
        "<div><div>Item 7. Management's Discussion and Analysis</div></div>"
        f"<div><div>{LONG}mdna text.</div></div>"
    )
    by_text = {("risk" if "risk text" in c.text else "mdna" if "mdna text" in c.text else "other"): c.section
               for c in chunk_body(html)}
    assert by_text["risk"].startswith("Item 1A")
    assert by_text["mdna"].startswith("Item 7")


def test_a_cross_reference_inside_a_sentence_is_not_a_heading():
    html = f"<div><div>{LONG}See Item 7 for more detail on this and other matters in the filing.</div></div>"
    assert {c.section for c in chunk_body(html)} == {"Document"}
