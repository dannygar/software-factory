"""What an order costs."""

VAT = 19


def totals(lines: list[dict], discount: int = 0) -> dict[str, int]:
    """The sums of an invoice. Prices are without VAT, and ``discount`` is a percentage of each line."""
    full = sum(line["count"] * line["price"] for line in lines)
    net = round(full * (100 - discount) / 100)
    vat = round(net * VAT / 100)
    return {"net": net, "vat": vat, "total": net + vat}
