"""High-signal section slicing and text normalization for Tier 1 Cold Start.

Extracts core narrative sections (Item 1 Business for 10-K, Item 2 MD&A for 10-Q,
Item 4 Information on the Company for 20-F, the Prospectus Summary for an IPO
prospectus or registration statement), strips markup, boilerplate, and tables, and enforces an input token budget.
"""

from __future__ import annotations

import html
import re

from .ufgs_extract import extract_sections, item_slice


class SectionNotFoundError(Exception):
    """Raised when the target section cannot be located or extracted."""
    pass


_SCRIPT_STYLE_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE)
_SVG_TABLE_RE = re.compile(r"<(svg|table)[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE)
_BLOCK_TAG_RE = re.compile(
    r"</?(?:p|div|h[1-6]|li|blockquote|section|article|br|tr)[^>]*>",
    re.IGNORECASE,
)
_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"[ \t\r\f\v]+")
_SENTENCE_BOUNDARY_RE = re.compile(r"[.!?](?:\s+|$)")

#: Forms whose narrative is a prospectus rather than numbered Items.
PROSPECTUS_FORMS: frozenset[str] = frozenset({
    "424B1", "424B4", "S-1", "S-1/A", "F-1", "F-1/A",
})
#: The heading as the whole text of its element (">Prospectus Summary<"), so a
#: prose mention ("... following this prospectus summary.") never matches.
_PROSPECTUS_SUMMARY_RE = re.compile(
    r">(?:\s|&#160;|&nbsp;)*(prospectus\s+summary)(?:\s|&#160;|&nbsp;)*<", re.IGNORECASE
)
#: A contents-page entry is followed by its page number. Rendered filings put
#: hundreds of bytes of positioned markup between the two, so the check is on
#: the text of the next few kilobytes, not on raw bytes.
_PAGE_NUMBER_AFTER_RE = re.compile(r"^\s*\d{1,3}\b")
_CONTENTS_LOOKAHEAD_BYTES = 4000
#: Raw-HTML window cleaned after the summary heading. Filing HTML runs about
#: ten bytes of markup per character of text; the window is a multiple of the
#: text budget so the cleaner never regex-scans a 15 MB prospectus whole.
_RAW_BYTES_PER_TEXT_CHAR = 25


def _prospectus_summary_slice(html_content: str, max_chars: int) -> str:
    """Raw HTML from the body's Prospectus Summary heading onward.

    The heading also appears on the cover and in the table of contents;
    those copies are followed by a page number, the body heading by prose.
    """
    for match in _PROSPECTUS_SUMMARY_RE.finditer(html_content):
        after_raw = html_content[match.end(1):match.end(1) + _CONTENTS_LOOKAHEAD_BYTES]
        after = html.unescape(_TAG_RE.sub(" ", after_raw)).replace("\xa0", " ")
        if _PAGE_NUMBER_AFTER_RE.match(after):
            continue
        start = match.start() + 1  # just past the '>' that opens the heading text
        return html_content[start:start + max_chars * _RAW_BYTES_PER_TEXT_CHAR]
    return ""


#: Below this, a cleaned Item slice is a contents-page entry ("Item 1. Business
#: 3"), not the section: no real Item 1 is shorter.
_MIN_SECTION_CHARS = 1000

#: The body heading of each narrative item, and the heading that ends it.
_BODY_ITEM_START = {
    "1": re.compile(r"\bitem\s*1\s*[.:\-–—]?\s*business\b", re.I),
    "2": re.compile(r"\bitem\s*2\s*[.:\-–—]?\s*management", re.I),
    "4": re.compile(r"\bitem\s*4\s*[.:\-–—]?\s*information\s+on\s+the\s+company", re.I),
}
_BODY_ITEM_END = {
    "1": re.compile(r"\bitem\s*1a\s*[.:\-–—]?\s*risk\s+factors", re.I),
    "2": re.compile(r"\bitem\s*3\s*[.:\-–—]?\s*quantitative", re.I),
    "4": re.compile(r"\bitem\s*(?:4a|5)\s*[.:\-–—]?\s*(?:unresolved|operating)", re.I),
}


#: A contents-page row and nothing else: an item heading ending in its page number.
_CONTENTS_ROW_RE = re.compile(r"item\s*\d+[a-z]?\b[^\n]{0,80}?\s\d{1,3}", re.I)


def _clean_markup(raw: str) -> str:
    """Markup to dense text: no scripts, styles, tables or tags; one block per line."""
    text = _SCRIPT_STYLE_RE.sub(" ", raw)
    text = _SVG_TABLE_RE.sub(" ", text)
    text = _BLOCK_TAG_RE.sub("\n", text)
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text).replace("\xa0", " ")
    lines = [_WHITESPACE_RE.sub(" ", line).strip() for line in text.splitlines()]
    dense = "\n".join(line for line in lines if line)
    return re.sub(r"\n{3,}", "\n\n", dense).strip()


def _body_item_text(html_content: str, item_code: str) -> str:
    """The item's body text, found by its heading in the document's own text.

    Used when the anchor-resolved slice turned out to be the contents-page
    entry. The heading appears on the contents page too; there it is followed
    by a page number or, within a few hundred characters, by the next item's
    heading. The body copy is followed by prose.
    """
    start_re = _BODY_ITEM_START.get(item_code)
    end_re = _BODY_ITEM_END.get(item_code)
    if start_re is None:
        return ""
    text = _clean_markup(html_content)
    for match in start_re.finditer(text):
        after = text[match.end():match.end() + 400]
        if _PAGE_NUMBER_AFTER_RE.match(after):
            continue
        nxt = end_re.search(text, match.end()) if end_re else None
        end = nxt.start() if nxt else len(text)
        if end - match.start() < _MIN_SECTION_CHARS:
            continue
        return text[match.start():end].strip()
    return ""


def _truncate_at_sentence(text: str, max_chars: int) -> str:
    """Enforce character cutoff while preserving complete sentences at boundary."""
    if len(text) <= max_chars:
        return text

    candidate = text[:max_chars]
    matches = list(_SENTENCE_BOUNDARY_RE.finditer(candidate))
    if matches:
        cut_pos = matches[-1].start() + 1
        if cut_pos >= max_chars // 2:
            return candidate[:cut_pos].strip()

    last_space = candidate.rfind(" ")
    if last_space >= max_chars // 2:
        return candidate[:last_space].strip()

    return candidate.strip()


def clean_and_truncate_section(
    html_content: str, form_type: str = "10-K", max_tokens: int = 6000
) -> str:
    """Extract the form's narrative section (see module docstring), clean HTML, and truncate to max_tokens.

    Parameters:
    - html_content: Raw filing HTML string.
    - form_type: "10-K", "10-Q", "20-F", or a prospectus form
      (424B4, 424B1, S-1, S-1/A, F-1, F-1/A).
    - max_tokens: Maximum tokens budget (1 token ~ 4 characters).

    Returns:
    Cleaned, dense narrative text capped at max_tokens * 4 characters.

    Raises:
    - SectionNotFoundError: If the section cannot be found or cleaned text is empty.
    """
    if not html_content or not isinstance(html_content, str):
        raise SectionNotFoundError("Empty HTML content provided")

    form = form_type.strip().upper()
    max_chars = max_tokens * 4

    # 1. Slice the narrative section: numbered Items via ufgs_extract, or a
    #    prospectus's summary, which has no Item numbering at all.
    if form in PROSPECTUS_FORMS:
        raw_slice = _prospectus_summary_slice(html_content, max_chars)
        section_desc = "Prospectus Summary"
    else:
        item_code = {"10-K": "1", "10-Q": "2", "20-F": "4"}.get(form, "1")
        sections = extract_sections(html_content, form)
        raw_slice = item_slice(html_content, sections, item_code)
        section_desc = f"Item {item_code}"

    if not raw_slice or not raw_slice.strip():
        raise SectionNotFoundError(
            f"Section {section_desc} not found in {form_type} filing"
        )

    # 2-7. Strip scripts, styles, tables and tags; unescape; compress whitespace.
    dense_text = _clean_markup(raw_slice)

    # A slice this short is the contents-page row ("Item 1. Business 3"): the
    # anchor resolved to the table of contents. Find the body heading instead.
    if form not in PROSPECTUS_FORMS and len(dense_text) < _MIN_SECTION_CHARS:
        body = _body_item_text(html_content, item_code)
        if body:
            dense_text = body
        elif _CONTENTS_ROW_RE.fullmatch(dense_text):
            # Only the contents row survived ("Item 1. Business 3"): the body
            # is not in this document -- for a cold start, usually because the
            # read stopped at its byte cap. A page number is not a section.
            raise SectionNotFoundError(
                f"Only the contents entry for {section_desc} was found in the {form_type} filing"
            )

    if not dense_text:
        raise SectionNotFoundError(
            f"Section {section_desc} resulted in empty text after cleaning"
        )

    # 8. Apply character cutoff: max_tokens * 4
    return _truncate_at_sentence(dense_text, max_chars)