import pytest

from secdelta.config import ParseSettings
from secdelta.parse.html import Block, html_to_blocks
from secdelta.parse.pipeline import extract_filing
from secdelta.parse.sections import extract_section
from secdelta.parse.units import split_units
from tests.filing_builder import CURRENT_RISKS, GROUP_A, PRIOR_RISKS, R_ECONOMY, build_10k

# ---- html_to_blocks ------------------------------------------------------------------


def test_hidden_xbrl_header_and_head_are_dropped():
    texts = [b.text for b in html_to_blocks(build_10k(2025, PRIOR_RISKS))]
    assert not any("dei:DocumentType" in t for t in texts)
    assert not any(t == ".x{}" for t in texts)


def test_running_footer_repeated_on_every_page_is_removed():
    texts = [b.text for b in html_to_blocks(build_10k(2025, PRIOR_RISKS))]
    assert not any("Form 10-K |" in t for t in texts)


def test_css_bold_and_italic_mark_blocks_as_emphasized():
    blocks = html_to_blocks(build_10k(2025, PRIOR_RISKS))
    by_text = {b.text: b for b in blocks}
    assert by_text[GROUP_A].emphasized
    assert by_text[R_ECONOMY[0]].emphasized
    assert not by_text[R_ECONOMY[1]].emphasized


def test_table_rows_become_one_block():
    blocks = html_to_blocks("<table><tr><td>Item 1A.</td><td>Risk Factors</td></tr></table>")
    assert [b.text for b in blocks] == ["Item 1A. Risk Factors"]


def test_bold_lead_in_sentence_is_captured():
    html = "<p><b>We may lose key customers to competitors.</b> Body of the risk follows.</p>"
    [block] = html_to_blocks(html)
    assert not block.emphasized
    assert block.lead == "We may lose key customers to competitors."


def test_page_numbers_are_dropped():
    assert html_to_blocks("<p>12</p><p>iv</p><p>Real text here.</p>") == [Block("Real text here.")]


# ---- extract_section -----------------------------------------------------------------


def test_risk_factors_found_and_table_of_contents_skipped():
    blocks = html_to_blocks(build_10k(2025, PRIOR_RISKS))
    result = extract_section(blocks, "1A", min_chars=200)
    assert result.status == "ok"
    assert result.method == "item_heading"
    assert result.confidence == pytest.approx(0.95)
    assert result.blocks[0].text.startswith("The following risks")  # title block skipped
    assert "Unresolved Staff Comments" not in result.text
    assert "Example Corp. designs" not in result.text


def test_end_heading_missing_lowers_confidence():
    blocks = [Block("Item 1A. Risk Factors", True)] + [Block("x" * 300)] * 3
    result = extract_section(blocks, "1A", min_chars=200)
    assert result.confidence == pytest.approx(0.6)
    assert result.warnings


def test_short_cross_reference_falls_back_to_title_heading():
    blocks = [
        Block("Item 1A. Risk Factors", True),
        Block(
            "The information required by this item is incorporated by reference to "
            "the section Risk Factors on pages 8-30."
        ),
        Block("Item 1B. Unresolved Staff Comments", True),
        Block("None."),
        Block("Risk Factors", True),
        *[Block(f"Bank risk paragraph {i}. " + "y" * 200) for i in range(5)],
        Block("Supervision and Regulation", True),
        Block("Regulatory text."),
    ]
    result = extract_section(blocks, "1A", min_chars=500)
    assert result.status == "ok"
    assert result.method == "title_fallback"
    assert "Regulatory text." not in result.text
    assert len(result.blocks) == 5


def test_short_cross_reference_without_fallback_is_flagged():
    blocks = [
        Block("Item 1A. Risk Factors", True),
        Block(
            "See the section captioned Risk Factors in the Annual Report, "
            "incorporated by reference."
        ),
        Block("Item 1B. Unresolved Staff Comments", True),
    ]
    result = extract_section(blocks, "1A", min_chars=500)
    assert result.status == "cross_reference"
    assert result.confidence == pytest.approx(0.2)


def test_missing_section_is_reported_not_silently_empty():
    result = extract_section([Block("Nothing relevant here.")], "1A")
    assert result.status == "not_found"
    assert result.confidence == 0.0
    assert result.warnings


def test_item_7_does_not_match_item_7a():
    blocks = [
        Block("Item 7A. Quantitative and Qualitative Disclosures About Market Risk", True),
        Block("Market risk text " * 50),
        Block("Item 7. Management's Discussion and Analysis", True),
        Block("MD&A text " * 50),
        Block("Item 7A. Quantitative and Qualitative Disclosures", True),
    ]
    result = extract_section(blocks, "7", min_chars=100)
    assert result.status == "ok"
    assert "MD&A text" in result.text and "Market risk" not in result.text


# ---- split_units ---------------------------------------------------------------------


def _section_blocks(risks):
    return extract_section(html_to_blocks(build_10k(2025, risks)), "1A", min_chars=200).blocks


def test_units_split_on_headings_with_group_labels():
    units = split_units(_section_blocks(PRIOR_RISKS))
    assert units[0].heading == ""  # the introduction paragraph
    risks = units[1:]
    assert [u.method for u in risks] == ["heading"] * 5
    assert risks[0].heading == R_ECONOMY[0]
    assert risks[0].body == R_ECONOMY[1]
    assert risks[0].group == GROUP_A
    assert risks[2].group == "Business Risks"


def test_group_headings_are_not_units():
    headings = [u.heading for u in split_units(_section_blocks(CURRENT_RISKS))]
    assert GROUP_A not in headings


def test_lead_in_headings_split_units():
    blocks = [
        Block(
            "We face strong competition from larger firms. Details one.",
            lead="We face strong competition from larger firms.",
        ),
        Block(
            "Our systems may be breached by attackers. Details two.",
            lead="Our systems may be breached by attackers.",
        ),
        Block("Further detail about breaches."),
        Block(
            "Key staff could leave the company at any time. Details three.",
            lead="Key staff could leave the company at any time.",
        ),
    ]
    units = split_units(blocks)
    assert [u.heading for u in units] == [b.lead for b in blocks if b.lead]
    assert units[1].body == "Details two.\nFurther detail about breaches."


def test_falls_back_to_paragraphs_without_headings():
    blocks = [
        Block("Plain paragraph number one, long enough to keep."),
        Block("short"),
        Block("Plain paragraph number two, also long enough to keep."),
    ]
    units = split_units(blocks, min_headings=3, min_paragraph_chars=40)
    assert [u.method for u in units] == ["paragraph", "paragraph"]


def test_text_hash_ignores_whitespace_and_punctuation():
    a = split_units([Block("Some heading text here", True), Block("Body,  text.")] * 3)[0]
    b = split_units([Block("Some heading text here", True), Block("Body text")] * 3)[0]
    assert a.text_hash == b.text_hash


def test_plural_part_page_footer_is_dropped():
    assert html_to_blocks("<p>Parts I and II</p><p>Real text here.</p>") == [
        Block("Real text here.")
    ]


# ---- lessons from real filings -------------------------------------------------------


def test_normal_weight_span_inside_bold_paragraph_is_not_bold():
    html = (
        '<p style="font-weight:bold">We may have excessive outages and data losses.'
        '<span style="font-weight:normal"> Our user traffic keeps growing.</span></p>'
    )
    [block] = html_to_blocks(html)
    assert not block.emphasized
    assert block.lead == "We may have excessive outages and data losses."


def test_heading_marked_only_by_font_size_is_emphasized():
    body = (
        '<div><span style="font-size:9pt">' + "Body text of the risk factor. " * 5 + "</span></div>"
    )
    html = '<div><span style="font-size:12pt">We face strong competition.</span></div>' + body
    assert [b.emphasized for b in html_to_blocks(html)] == [True, False]


def test_section_title_that_is_only_a_page_header_is_kept_once():
    page = "<p>Risk Factors</p><p>Paragraph {} of the section.</p>"
    texts = [b.text for b in html_to_blocks("".join(page.format(i) for i in range(6)))]
    assert texts.count("Risk Factors") == 1
    assert texts[0] == "Risk Factors"


def test_group_label_above_bold_lead_in_is_not_a_unit():
    lead = "Outages could disrupt our online services."
    blocks = [Block("OPERATIONAL RISKS", True), Block(f"{lead} Details.", lead=lead)] * 3
    units = split_units(blocks)
    assert [u.heading for u in units] == [lead] * 3
    assert {u.group for u in units} == {"OPERATIONAL RISKS"}


def test_exhibit_13_is_used_when_the_10k_only_points_to_it(tmp_path):
    wrapper = tmp_path / "10k.htm"
    wrapper.write_text(
        "<p>Item 1A. Risk Factors</p><p>Incorporated by reference to the Annual Report.</p>"
        "<p>Item 1B. Unresolved Staff Comments</p>"
    )
    report = tmp_path / "ex13.htm"
    risks = "".join(
        f"<p><b>Risk number {i} could hurt us.</b></p><p>{'text ' * 200}</p>" for i in range(4)
    )
    report.write_text(f"<p>Risk Factors</p>{risks}<p>Critical Accounting Policies</p><p>Other.</p>")
    [(result, units)] = extract_filing([str(wrapper), str(report)], ["1A"], ParseSettings())
    assert (result.status, result.method) == ("ok", "exhibit13_title_fallback")
    assert len(units) == 4
