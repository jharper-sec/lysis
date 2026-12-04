"""Pricing rules. Contains two memoising caches: module state that outlives a test."""
import functools

from shop.config import FREE_SHIPPING_THRESHOLD, TAX_RATE, Shipping

_tax_cache = {}


def order_total(items, code=""):
    """Subtotal less any promo discount, plus tax on the net amount."""
    net = subtotal(items) * (1 - discount_rate(code))
    return net + tax(net)


@functools.lru_cache(maxsize=None)
def discount_rate(code):
    """Discount for a promo code (lru_cache: the cache outlives a test)."""
    if code == "VIP":
        return 0.1
    return 0.0


def tax(amount):
    """Tax due on an amount (memoised)."""
    if amount not in _tax_cache:
        _tax_cache[amount] = round(amount * TAX_RATE, 2)
    return _tax_cache[amount]


def subtotal(items):
    """Sum of price * quantity over (price, quantity) pairs."""
    total = 0
    for price, qty in items:
        total += price * qty
    return total


def shipping(total, weight_kg):
    """Shipping is free at or above the threshold."""
    if total >= FREE_SHIPPING_THRESHOLD:
        return 0
    return Shipping.fee(weight_kg)


def installments(total, per):
    """Number of instalments of at most `per` needed to pay `total`."""
    n = 0
    paid = 0
    while paid < total:
        paid += per
        n += 1
    return n


def line_totals(items):
    """Generator: yields each line total and *returns* the grand total."""
    grand = 0
    for price, qty in items:
        line = price * qty
        grand += line
        yield line
    return grand


def receipt(items):
    """Line totals followed by the grand total, relying on `yield from` semantics."""
    grand = yield from line_totals(items)
    yield grand
