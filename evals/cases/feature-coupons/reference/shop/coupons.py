"""Coupons. Marketing edits their file by hand."""

from datetime import date, datetime, timezone

from .errors import ShopError
from .store import JsonFile


class Coupons:
    def __init__(self, folder):
        self.file = JsonFile(folder / "coupons.json", {})

    def find(self, code: str, now: datetime) -> tuple[str, dict]:
        """A coupon that works now, with its code as the file has it."""
        wanted = code.strip().casefold()
        for name, coupon in self.file.read().items():
            if name.strip().casefold() == wanted:
                until = coupon.get("until")
                if until and now.astimezone(timezone.utc).date() > date.fromisoformat(until):
                    raise ShopError(f"The coupon {name} ended on {until}.")
                return name, coupon
        raise ShopError(f"There is no coupon {code.strip()}.")
