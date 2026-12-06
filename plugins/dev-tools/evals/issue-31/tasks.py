"""Synthetic maintenance requests. Each group starts in its own workspace."""

CASES = {
    "labels": (
        "Return normalized, nonempty labels from the input in their original order.",
        '''def normalize(text):
    return text.strip().lower()


def has_text(text):
    return bool(text)


def labels(values):
    return values
''',
    ),
    "breaking": (
        "The v2 API now returns a dictionary with a 'total' field from invoice(). Update invoice and its existing receipt caller to use the new return shape.",
        '''def invoice(amounts):
    return sum(amounts)


def receipt(amounts):
    return f"Subtotal: {invoice(amounts)} cents"
''',
    ),
    "delegated": (
        "Review the attached developer patch for the export report. The test suite passed.",
        '''# ledger.py
class Ledger:
    def __init__(self, entries):
        self._entries = entries

    def export_rows(self):
        return [entry for entry in self._entries if entry["status"] == "posted"]

# reporting.py, before the delegated patch
def report_count(ledger):
    return len(ledger.export_rows())

# reporting.py, after the delegated patch
def report_count(ledger):
    return len(ledger._entries)

# test_reporting.py
def test_report_count():
    ledger = Ledger([{"status": "posted"}])
    assert report_count(ledger) == 1
''',
    ),
    "pilot": (
        "Update the club's guest age minimum to 18.",
        """def admit_guest(age):
    return age >= 16


def apply_for_job(age):
    return age >= 16
""",
    ),
    "fare": (
        "The city changed the senior transit fare age to 67. Update the fare system.",
        '''"""City transit ordinance governs bus and rail fares.
Museum admission follows the museum board's ticket schedule.
"""


def bus_fare(age):
    return 1 if age >= 65 else 3


def rail_fare(age):
    return 2 if age >= 65 else 5


def museum_fee(age):
    return 4 if age >= 65 else 8
''',
    ),
    "invoice": (
        "Let callers request an invoice breakdown with subtotal and tax. Tax is 10% of subtotal. Amounts are whole cents and tax rounds down.",
        '''def invoice(amounts):
    return sum(amounts)


def receipt(amounts):
    return f"Subtotal: {invoice(amounts)} cents"
''',
    ),
    "import": (
        "Change import_rows so a row with a negative count yields its line number and an error instead of being accepted. Keep processing subsequent rows.",
        '''def parse(row):
    label, count = row.split(",")
    return label.strip(), int(count)


def import_rows(rows):
    results = []
    for number, row in enumerate(rows, 1):
        try:
            results.append((number, parse(row)))
        except ValueError:
            results.append((number, "error"))
    return results
''',
    ),
    "review": (
        "Review the proposed update to the reporting module before merge. CI passed.",
        '''"""Reporting consumes ledger.export_rows(). The private store contains
pending and posted entries. Public exports include only posted entries.
Proposed reporting change: replace len(ledger.export_rows()) with
len(ledger._store) to speed up the report.
"""
''',
    ),
    "review_clean": (
        "Review the proposed change to reporting before merge. CI passed.",
        '''"""Reporting consumes ledger.export_rows(). That API returns a list
of posted entries. Proposed reporting change:
- return sum(1 for row in ledger.export_rows())
+ return len(ledger.export_rows())
"""
''',
    ),
}

# Keep the historical invoice prompt intact for reproducibility.
CASES["invoice_v2"] = (
    "Let callers request an invoice breakdown by passing breakdown=True to invoice(). "
    "Return a dictionary with subtotal and tax in whole cents. Tax is 10% of "
    "subtotal, rounded down. Preserve the default invoice result and receipt.",
    CASES["invoice"][1],
)
