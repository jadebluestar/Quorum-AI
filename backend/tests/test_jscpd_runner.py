from app.services.jscpd_runner import run_jscpd

CLEAN_SOURCE = "def add(a, b):\n    return a + b\n"

DUPLICATE_SOURCE = """def process_order(order):
    total = 0
    for item in order.items:
        total += item.price * item.quantity
    tax = total * 0.08
    shipping = 5.99
    if total > 50:
        shipping = 0
    return total + tax + shipping


def process_invoice(invoice):
    total = 0
    for item in invoice.items:
        total += item.price * item.quantity
    tax = total * 0.08
    shipping = 5.99
    if total > 50:
        shipping = 0
    return total + tax + shipping
"""


def test_clean_snippet_has_no_duplicates():
    assert run_jscpd(CLEAN_SOURCE, "clean.py") == []


def test_detects_duplicated_block():
    duplicates = run_jscpd(DUPLICATE_SOURCE, "sample.py")

    assert len(duplicates) >= 1
    assert duplicates[0]["lines"] >= 6
