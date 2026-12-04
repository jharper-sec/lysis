from shop.net import connect, fetch_rate


def test_connect_zero_means_non_blocking():
    assert connect(0) == 0


def test_connect_default():
    assert connect() == 10


def test_fetch_rate_retries_transient_failures():
    calls = []

    def flaky_source():
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError
        return 1.25

    assert fetch_rate(flaky_source) == 1.25
