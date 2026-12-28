from services.discount import calculate_discount


def test_small_order_has_no_discount():
    assert calculate_discount(5000) == 0


def test_large_order_gets_ten_percent():
    # This passes with the wrong threshold, which is how the defect was missed.
    assert calculate_discount(20000) == 2000
