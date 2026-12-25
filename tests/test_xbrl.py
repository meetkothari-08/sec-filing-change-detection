from pathlib import Path

from secdelta.parse.xbrl import load_tag_map, normalize_company_facts
from tests.filing_builder import build_companyfacts, fact

TAG_MAP = load_tag_map(Path("config/xbrl_tag_map.csv"))


def by_key(facts):
    return {(f.metric, f.fiscal_year): f for f in facts}


def test_one_value_per_metric_and_year_despite_comparatives():
    facts = normalize_company_facts(build_companyfacts(), TAG_MAP)
    keys = [(f.metric, f.fiscal_year) for f in facts]
    assert len(keys) == len(set(keys))


def test_fiscal_year_comes_from_period_end_not_fy_field():
    facts = by_key(normalize_company_facts(build_companyfacts(), TAG_MAP))
    # reported in the FY2024 10-K (fy=2024) but covers the year ending 2023-09-30
    assert facts[("revenue", 2023)].value == 380.0


def test_restatement_latest_filed_value_wins_and_is_flagged():
    rev_2024 = by_key(normalize_company_facts(build_companyfacts(), TAG_MAP))[("revenue", 2024)]
    assert rev_2024.value == 391.0
    assert rev_2024.restated
    assert rev_2024.accession == "0000320193-25-000079"


def test_old_tag_used_when_preferred_tag_has_no_value():
    rev_2022 = by_key(normalize_company_facts(build_companyfacts(), TAG_MAP))[("revenue", 2022)]
    assert rev_2022.tag == "SalesRevenueNet"


def test_quarterly_values_are_ignored():
    facts = normalize_company_facts(build_companyfacts(), TAG_MAP)
    assert all(f.form.startswith("10-K") for f in facts)
    assert 100.0 not in {f.value for f in facts}


def test_higher_priority_tag_wins_over_lower():
    payload = {
        "cik": 1,
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [fact(10.0, "2024-12-31", "a", "2025-02-01", 2024, "2024-01-01")]
                    }
                },
                "RevenueFromContractWithCustomerExcludingAssessedTax": {
                    "units": {
                        "USD": [fact(9.0, "2024-12-31", "a", "2025-02-01", 2024, "2024-01-01")]
                    }
                },
            }
        },
    }
    [revenue] = normalize_company_facts(payload, TAG_MAP)
    assert revenue.value == 10.0  # the total, not just revenue from contracts
    assert revenue.n_candidates == 2


def test_duration_metric_needs_about_one_year():
    payload = {
        "cik": 1,
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [
                            fact(
                                5.0, "2024-12-31", "a", "2025-02-01", 2024, "2024-07-01"
                            ),  # half a year
                        ]
                    }
                }
            }
        },
    }
    assert normalize_company_facts(payload, TAG_MAP) == []


def _payload(**tags):
    return {
        "cik": 1,
        "facts": {"us-gaap": {tag: {"units": {"USD": obs}} for tag, obs in tags.items()}},
    }


def test_bank_revenue_is_net_interest_plus_noninterest_income():
    def year(value):
        return [fact(value, "2024-12-31", "a", "2025-02-01", 2024, "2024-01-01")]

    payload = _payload(
        InterestIncomeExpenseNet=year(30.0),
        NoninterestIncome=year(8.0),
        RevenueFromContractWithCustomerExcludingAssessedTax=year(5.0),
    )
    revenue = by_key(normalize_company_facts(payload, TAG_MAP))[("revenue", 2024)]
    assert revenue.value == 38.0


def test_year_end_balance_wins_over_other_dates_in_the_year():
    def balance(value, end):
        return fact(value, end, "a", "2019-02-01", 2018)

    payload = _payload(
        Assets=[
            balance(1.0, "2018-03-31"),
            balance(2.0, "2018-07-28"),
            balance(3.0, "2018-07-29"),  # opening balance under a new accounting rule
        ],
        NetIncomeLoss=[fact(9.0, "2018-07-28", "a", "2019-02-01", 2018, "2017-07-30")],
    )
    facts = normalize_company_facts(payload, TAG_MAP)
    assert [f.value for f in facts if f.metric == "total_assets"] == [2.0]


def test_total_revenue_tagged_by_the_bank_beats_the_sum():
    def year(value):
        return [fact(value, "2024-12-31", "a", "2025-02-01", 2024, "2024-01-01")]

    payload = _payload(
        InterestIncomeExpenseNet=year(30.0),
        NoninterestIncome=year(8.0),
        Revenues=year(37.0),  # includes a securities loss that sits outside both parts
    )
    revenue = by_key(normalize_company_facts(payload, TAG_MAP))[("revenue", 2024)]
    assert revenue.value == 37.0
