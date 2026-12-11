"""Build small synthetic 10-K HTML documents and XBRL payloads for tests.

The HTML copies the *structure* problems of real EDGAR filings: a hidden inline-XBRL
header, a table of contents that repeats item headings, headings marked only with CSS,
italic group headings, a running page footer, and the next item after Risk Factors.
The wording is invented for testing.
"""

from html import escape

GROUP_A = "Macroeconomic and Industry Risks"
GROUP_B = "Business Risks"

R_ECONOMY = (
    "Our results depend significantly on economic conditions in the regions where we sell.",
    "Weak consumer confidence, inflation and higher interest rates can reduce demand for our "
    "products. Slower growth in any major market can lower our revenue and margins.",
)
R_EVENTS = (
    "Political events, trade disputes, conflicts, natural disasters and public health issues "
    "can disrupt our business.",
    "Such events can interrupt manufacturing, shipping and retail operations. Our insurance "
    "may not cover all resulting losses.",
)
R_SUPPLIERS = (
    "We depend on outsourcing partners for component manufacturing and logistics, many of "
    "them outside the United States.",
    "A small number of partners assemble most of our products. A disruption at any of them "
    "could delay shipments.",
)
R_SUPPLIERS_V2 = (
    R_SUPPLIERS[0],
    "A small number of partners assemble most of our products. A disruption at any of them "
    "could delay shipments. New tariffs on components imported from several countries "
    "increased our costs this year and may increase them further.",
)
R_DEVELOPERS = (
    "Our future performance depends in part on support from third-party software developers.",
    "Developers may stop creating applications for our platforms if they do not find them "
    "commercially attractive, which would make our devices less appealing.",
)
R_CREDIT = (
    "We are exposed to credit risk on our trade receivables.",
    "Some customers buy on credit terms and may fail to pay amounts they owe us when due.",
)
R_AI = (
    "Our use of artificial intelligence in products and services may cause reputational "
    "harm, liability or regulatory action.",
    "Artificial intelligence features can produce inaccurate or harmful output. New laws "
    "on artificial intelligence may require costly changes to our products.",
)

PRIOR_RISKS = [GROUP_A, R_ECONOMY, R_EVENTS, GROUP_B, R_SUPPLIERS, R_DEVELOPERS, R_CREDIT]
CURRENT_RISKS = [GROUP_A, R_EVENTS, R_ECONOMY, GROUP_B, R_SUPPLIERS_V2, R_DEVELOPERS, R_AI]


def build_10k(year: int, risks: list) -> str:
    footer = f"<div>Example Corp. | {year} Form 10-K | {{page}}</div>"
    parts = [
        "<html><head><title>10-K</title><style>.x{}</style></head><body>",
        '<div style="display:none"><ix:header><ix:hidden>dei:DocumentType 10-K</ix:hidden>'
        "</ix:header></div>",
        "<table>",
        "<tr><td>Item 1.</td><td>Business</td><td>1</td></tr>",
        "<tr><td>Item 1A.</td><td>Risk Factors</td><td>5</td></tr>",
        "<tr><td>Item 1B.</td><td>Unresolved Staff Comments</td><td>17</td></tr>",
        "<tr><td>Item 2.</td><td>Properties</td><td>18</td></tr>",
        "</table>",
        footer.format(page=1),
        '<div><span style="font-weight:700">PART I</span></div>',
        '<div><span style="font-weight:700">Item 1. Business</span></div>',
        "<p>Example Corp. designs and sells consumer devices and related services.</p>",
        footer.format(page=2),
        '<div><span style="font-weight:700">Item 1A.</span></div>',
        '<div><span style="font-weight:700">Risk Factors</span></div>',
        "<p>The following risks could materially affect our business, results of operations "
        "and financial condition.</p>",
    ]
    for page, risk in enumerate(risks, start=3):
        if isinstance(risk, str):
            parts.append(
                f'<p><span style="font-weight:bold;font-style:italic">{escape(risk)}</span></p>'
            )
        else:
            heading, body = risk
            parts.append(f'<p><span style="font-weight:700">{escape(heading)}</span></p>')
            parts.append(f"<p>{escape(body)}</p>")
        parts.append(footer.format(page=page))
    parts += [
        '<div><span style="font-weight:700">Item 1B. Unresolved Staff Comments</span></div>',
        "<p>None.</p>",
        '<div><span style="font-weight:700">Item 2. Properties</span></div>',
        "<p>Our headquarters are in Example City.</p>",
        footer.format(page=99),
        "</body></html>",
    ]
    return "\n".join(parts)


def fact(val, end, accn, filed, fy, start=None, form="10-K", fp="FY"):
    obs = {"end": end, "val": val, "accn": accn, "fy": fy, "fp": fp, "form": form, "filed": filed}
    if start:
        obs["start"] = start
    return obs


def build_companyfacts(cik: int = 320193) -> dict:
    """Two 10-Ks (FY2024, FY2025) with comparatives, a tag switch and a restatement."""
    a24, a25 = "0000320193-24-000123", "0000320193-25-000079"
    return {
        "cik": cik,
        "entityName": "Example Corp.",
        "facts": {
            "us-gaap": {
                # Old tag, only in the older years
                "SalesRevenueNet": {
                    "units": {
                        "USD": [
                            fact(
                                350.0,
                                "2022-09-24",
                                "0000320193-22-000108",
                                "2022-10-28",
                                2022,
                                "2021-09-26",
                            ),
                        ]
                    }
                },
                "RevenueFromContractWithCustomerExcludingAssessedTax": {
                    "units": {
                        "USD": [
                            fact(380.0, "2023-09-30", a24, "2024-11-01", 2024, "2022-10-02"),
                            fact(390.0, "2024-09-28", a24, "2024-11-01", 2024, "2023-10-01"),
                            fact(
                                391.0, "2024-09-28", a25, "2025-10-31", 2025, "2023-10-01"
                            ),  # restated
                            fact(410.0, "2025-09-27", a25, "2025-10-31", 2025, "2024-09-29"),
                            fact(
                                100.0,
                                "2025-06-28",
                                a25,
                                "2025-08-01",
                                2025,
                                "2025-03-30",
                                form="10-Q",
                                fp="Q3",
                            ),
                        ]
                    }
                },
                "CashAndCashEquivalentsAtCarryingValue": {
                    "units": {
                        "USD": [
                            fact(60.0, "2023-09-30", a24, "2024-11-01", 2024),
                            fact(50.0, "2024-09-28", a24, "2024-11-01", 2024),
                            fact(50.0, "2024-09-28", a25, "2025-10-31", 2025),
                            fact(25.0, "2025-09-27", a25, "2025-10-31", 2025),
                        ]
                    }
                },
                "NetIncomeLoss": {
                    "units": {
                        "USD": [
                            fact(95.0, "2024-09-28", a24, "2024-11-01", 2024, "2023-10-01"),
                            fact(110.0, "2025-09-27", a25, "2025-10-31", 2025, "2024-09-29"),
                        ]
                    }
                },
            }
        },
    }
