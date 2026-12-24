"""Sums of money, in whole cents."""


def share(cents: int, percent: int) -> int:
    """``percent`` of an amount, with half a cent rounded away from zero."""
    size = (abs(cents) * percent * 2 + 100) // 200
    return size if cents >= 0 else -size


def show(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) // 100}.{abs(cents) % 100:02}"
