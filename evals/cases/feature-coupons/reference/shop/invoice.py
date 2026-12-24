"""What an order costs."""

from .money import share

VAT = 19


def totals(lines: list[dict], discount: int = 0, off: int = 0) -> dict[str, int]:
    """The sums of an invoice. Prices are without VAT, and ``discount`` is a percentage of each line.

    Each line is rounded, because each line is printed. VAT is rounded once, on the sum. ``off`` comes
    off that sum, down to nothing.
    """
    net = sum(share(line["count"] * line["price"], 100 - discount) for line in lines)
    net = max(0, net - off) if off else net
    vat = share(net, VAT)
    return {"net": net, "vat": vat, "total": net + vat}
