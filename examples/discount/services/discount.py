"""Order pricing. The threshold below is deliberately wrong. The BRD says 10000."""

THRESHOLD_CENTS = 15000


# @requirement BR-004
def calculate_discount(amount_cents: int) -> int:
    if amount_cents > THRESHOLD_CENTS:
        return amount_cents * 10 // 100
    return 0
