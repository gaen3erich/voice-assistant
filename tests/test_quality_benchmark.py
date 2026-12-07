"""The evaluation oracle must not hide duplicate lines or misassigned discounts."""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP

from scripts.quality_benchmark import load_cases, score


def reference_proposal(case):
    return {
        "items": [dict(zip(("sku", "quantity", "unit_price", "discount_percent"), row)) for row in case["items"]],
        "draft": {"global_discount_percent": case["global_discount"]},
        "grand_total": case["total"],
        "warnings": [],
    }


def test_reference_totals_are_consistent_with_demo_tax():
    for case in load_cases():
        def cents(value):
            return value.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
        subtotal = sum(cents(Decimal(q) * Decimal(p) * (1 - Decimal(d) / 100)) for _, q, p, d in case["items"])
        net = subtotal - cents(subtotal * Decimal(case["global_discount"]) / 100)
        assert net + cents(net * Decimal(".20")) == Decimal(case["total"]), case["id"]


def test_row_order_and_decimal_format_are_not_errors():
    case = load_cases()[2]
    proposal = reference_proposal(case)
    proposal["items"].reverse()
    proposal["items"][0]["quantity"] += ".00"
    assert score(case, proposal)["financial_ok"]


def test_duplicate_line_is_not_hidden_by_set_comparison():
    case = load_cases()[0]
    proposal = reference_proposal(case)
    proposal["items"].append(deepcopy(proposal["items"][0]))
    assert not score(case, proposal)["financial_ok"]


def test_correct_total_does_not_hide_wrong_discount_scope():
    case = load_cases()[2]
    proposal = reference_proposal(case)
    proposal["items"][1]["discount_percent"] = "0"
    proposal["draft"]["global_discount_percent"] = "10"
    errors = score(case, proposal)["financial_errors"]
    assert {error["field"] for error in errors} == {"items(sku,quantity,price,discount)", "global_discount"}


def test_warning_does_not_make_financial_error_a_pass():
    case = load_cases()[0]
    proposal = reference_proposal(case)
    proposal["items"][0]["quantity"] = "1"
    assert score(case, proposal)["silent_financial_error"]
    proposal["warnings"] = ["Проверьте"]
    result = score(case, proposal)
    assert not result["financial_ok"]
    assert not result["silent_financial_error"]


def test_missing_term_marker_requires_manual_review():
    case = load_cases()[0]
    result = score(case, reference_proposal(case))
    assert result["financial_ok"]
    assert set(result["terms_review"]) == {"payment_terms", "delivery_terms"}
