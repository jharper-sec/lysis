from shop.native import buffer_size


def test_buffer_size():
    assert buffer_size(0) == 1
    assert buffer_size(10) == 11
