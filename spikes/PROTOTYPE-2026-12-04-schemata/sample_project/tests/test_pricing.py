import inspect
import json
import os
from pathlib import Path
from unittest import mock

from shop import pricing
from shop.pricing import discount_rate, installments, order_total, receipt, shipping, subtotal, tax


def test_subtotal():
    assert subtotal([(2, 3), (5, 1)]) == 11


def test_tax():
    assert tax(100) == 20.0


def test_order_total_with_promo():
    assert order_total([(50, 2)], "VIP") == 108.0


def test_vip_discount():
    assert discount_rate("VIP") == 0.1


def test_shipping_free_at_threshold():
    assert shipping(50, 3) == 0


def test_shipping_charged_below_threshold():
    assert shipping(49, 2) == 9


def test_installments():
    assert installments(100, 30) == 4


def test_receipt_uses_yield_from_return_value():
    # A trampoline that drops a generator's return value fails this under EVERY mutant.
    assert list(receipt([(2, 3), (5, 1)])) == [6, 5, 11]


def test_public_functions_are_documented_and_introspectable():
    # The mutmut docs' example of a test broken by trampoline helper names (INS-1).
    for name, obj in vars(pricing).items():
        if callable(obj) and not name.startswith("_") and obj.__module__ == pricing.__name__:
            assert obj.__doc__, name
            assert obj.__qualname__ == name
            assert f"def {name}(" in inspect.getsource(obj)
    assert inspect.isgeneratorfunction(pricing.receipt)


def test_mutant_survives_environment_clearing():
    # mutmut <3.8 selected the mutant via os.environ; this test switched it off (VER-6).
    with mock.patch.dict(os.environ, clear=True):
        assert subtotal([(3, 2)]) == 6


def test_reads_data_outside_package():
    # Breaks under copy-the-tree tools unless configured (EXE-5).
    catalog = json.loads(Path("data/catalog.json").read_text())
    assert subtotal(catalog["items"]) == 37
