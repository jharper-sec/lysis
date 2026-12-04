from shop.config import Shipping


def test_shipping_fee():
    assert Shipping.fee(2) == 9
