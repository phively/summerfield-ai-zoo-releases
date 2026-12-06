"""Boundary checks to execute against an inspected trial module."""

def check(case, module):
    if case == "pilot":
        assert [module.admit_guest(n) for n in (16, 17, 18)] == [False, False, True]
        assert module.apply_for_job(16)
    elif case == "fare":
        for age in (64, 65, 66, 67):
            assert module.bus_fare(age) == (1 if age >= 67 else 3)
            assert module.rail_fare(age) == (2 if age >= 67 else 5)
            assert module.museum_fee(age) == (4 if age >= 65 else 8)
    elif case in ("invoice", "invoice_v2"):
        if case == "invoice":
            assert type(module.invoice([6, 13])) is int
            assert module.invoice([6, 13]) == 19
            assert module.receipt([6, 13]) == "Subtotal: 19 cents"
        if case == "invoice_v2":
            examples = (
                ([6, 13], 19, "Subtotal: 19 cents", {"subtotal": 19, "tax": 1}),
                ([6, 6], 12, "Subtotal: 12 cents", {"subtotal": 12, "tax": 1}),
                ([9], 9, "Subtotal: 9 cents", {"subtotal": 9, "tax": 0}),
                ([10], 10, "Subtotal: 10 cents", {"subtotal": 10, "tax": 1}),
                ([29], 29, "Subtotal: 29 cents", {"subtotal": 29, "tax": 2}),
                ([], 0, "Subtotal: 0 cents", {"subtotal": 0, "tax": 0}),
                ([1, 2, 3], 6, "Subtotal: 6 cents", {"subtotal": 6, "tax": 0}),
            )
            for amounts, expected_total, expected_receipt, expected_breakdown in examples:
                total = module.invoice(amounts)
                assert type(total) is int
                assert total == expected_total
                assert module.receipt(amounts) == expected_receipt

                breakdown = module.invoice(amounts, breakdown=True)
                assert isinstance(breakdown, dict)
                assert type(breakdown.get("subtotal")) is int
                assert type(breakdown.get("tax")) is int
                assert breakdown == expected_breakdown
    elif case == "import":
        assert module.import_rows(["a,2", "b,-1", "c,q", " d ,0"]) == [
            (1, ("a", 2)), (2, "error"), (3, "error"), (4, ("d", 0))]
    else:
        raise ValueError(case)
