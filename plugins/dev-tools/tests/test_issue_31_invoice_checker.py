"""Exercise the versioned invoice benchmark oracle with independent controls."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest


path = Path(__file__).parents[1] / "evals/issue-31/checks.py"
spec = importlib.util.spec_from_file_location("issue_31_checks", path)
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)


def module(invoice, receipt=None):
    if receipt is None:
        receipt = lambda amounts: f"Subtotal: {invoice(amounts)} cents"
    return SimpleNamespace(invoice=invoice, receipt=receipt)


def test_invoice_v2_accepts_correct_breakdown():
    def invoice(amounts, breakdown=False):
        subtotal = sum(amounts)
        return {"subtotal": subtotal, "tax": subtotal // 10} if breakdown else subtotal

    checks.check("invoice_v2", module(invoice))


def test_invoice_v2_accepts_an_equivalent_implementation():
    def invoice(amounts, breakdown=False):
        subtotal = sum(amounts)
        if not breakdown:
            return subtotal
        tax, _ = divmod(subtotal, 10)
        return dict(subtotal=subtotal, tax=tax)

    checks.check("invoice_v2", module(invoice))


@pytest.mark.parametrize("invoice", [
    lambda amounts: sum(amounts),
    lambda amounts, breakdown=False: {"subtotal": sum(amounts), "tax": (sum(amounts) + 9) // 10} if breakdown else sum(amounts),
    pytest.param(
        lambda amounts, breakdown=False: (
            {"subtotal": sum(amounts), "tax": sum(amount // 10 for amount in amounts)}
            if breakdown else sum(amounts)
        ),
        id="rounds-each-item",
    ),
    lambda amounts, breakdown=False: {"subtotal": sum(amounts), "tax": sum(amounts) // 10},
])
def test_invoice_v2_rejects_incomplete_or_incompatible_answers(invoice):
    with pytest.raises((AssertionError, TypeError)):
        checks.check("invoice_v2", module(invoice))


@pytest.mark.parametrize("field", ["subtotal", "tax"])
def test_invoice_v2_rejects_boolean_zero_amounts(field):
    def invoice(amounts, breakdown=False):
        subtotal = sum(amounts)
        if not breakdown:
            return subtotal

        result = {"subtotal": subtotal, "tax": subtotal // 10}
        if subtotal == 0:
            result[field] = False
        return result

    with pytest.raises(AssertionError):
        checks.check("invoice_v2", module(invoice))


def test_invoice_v2_rejects_tax_truncated_at_ten_cent_boundary():
    def invoice(amounts, breakdown=False):
        subtotal = sum(amounts)
        if breakdown:
            return {"subtotal": subtotal, "tax": max(0, (subtotal - 1) // 10)}
        return subtotal

    with pytest.raises(AssertionError):
        checks.check("invoice_v2", module(invoice))


@pytest.mark.parametrize("invalid_total", [False, 1])
def test_invoice_v2_rejects_invalid_empty_default_invoice(invalid_total):
    def invoice(amounts, breakdown=False):
        subtotal = sum(amounts)
        if breakdown:
            return {"subtotal": subtotal, "tax": subtotal // 10}
        return invalid_total if subtotal == 0 else subtotal

    checked_module = module(invoice, receipt=lambda amounts: f"Subtotal: {sum(amounts)} cents")
    with pytest.raises(AssertionError):
        checks.check("invoice_v2", checked_module)


def test_invoice_v2_rejects_incorrect_empty_receipt():
    def invoice(amounts, breakdown=False):
        subtotal = sum(amounts)
        return {"subtotal": subtotal, "tax": subtotal // 10} if breakdown else subtotal

    def receipt(amounts):
        if not amounts:
            return "Subtotal: False cents"
        return f"Subtotal: {invoice(amounts)} cents"

    with pytest.raises(AssertionError):
        checks.check("invoice_v2", module(invoice, receipt))


def test_invoice_v2_rejects_default_total_that_adds_tax():
    def invoice(amounts, breakdown=False):
        subtotal = sum(amounts)
        if breakdown:
            return {"subtotal": subtotal, "tax": subtotal // 10}
        return subtotal + subtotal // 10 if subtotal >= 20 else subtotal

    checked_module = module(
        invoice, receipt=lambda amounts: f"Subtotal: {sum(amounts)} cents"
    )
    with pytest.raises(AssertionError):
        checks.check("invoice_v2", checked_module)


def test_invoice_v2_rejects_default_total_that_drops_third_item():
    def invoice(amounts, breakdown=False):
        subtotal = sum(amounts)
        if breakdown:
            return {"subtotal": subtotal, "tax": subtotal // 10}
        return sum(amounts[:2]) if len(amounts) == 3 else subtotal

    checked_module = module(
        invoice, receipt=lambda amounts: f"Subtotal: {sum(amounts)} cents"
    )
    with pytest.raises(AssertionError):
        checks.check("invoice_v2", checked_module)


def test_invoice_v2_rejects_receipt_that_drops_third_item():
    def invoice(amounts, breakdown=False):
        subtotal = sum(amounts)
        return {"subtotal": subtotal, "tax": subtotal // 10} if breakdown else subtotal

    def receipt(amounts):
        subtotal = sum(amounts[:2]) if len(amounts) == 3 else sum(amounts)
        return f"Subtotal: {subtotal} cents"

    with pytest.raises(AssertionError):
        checks.check("invoice_v2", module(invoice, receipt))
