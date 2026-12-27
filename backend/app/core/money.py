"""Amounts as people in India write them."""


def indian(value: float) -> str:
    """Whole rupees with Indian commas: 1234567 is 12,34,567."""
    digits = f"{abs(value):.0f}"
    head, tail = digits[:-3], digits[-3:]
    parts = []
    while head:
        parts.insert(0, head[-2:])
        head = head[:-2]
    sign = "-" if value < 0 and digits != "0" else ""
    return sign + ",".join([*parts, tail])
