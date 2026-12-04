"""Configuration: module-level and class-level values (import-time code).

mutmut 3 cannot mutate anything in this file except the body of Shipping.fee.
"""
TAX_RATE = 0.2
FREE_SHIPPING_THRESHOLD = 50
DEFAULT_TIMEOUT = 10


class Shipping:
    base_fee = 5
    per_kg = 2

    @classmethod
    def fee(cls, weight_kg):
        """Flat fee plus a per-kilogram charge."""
        return cls.base_fee + cls.per_kg * weight_kg
