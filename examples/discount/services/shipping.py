"""Shipping fees in integer cents."""


def shipping_fee(tier: str, express: bool) -> int:
    if tier == "GOLD":
        return 0
    return 1500 if express else 500
