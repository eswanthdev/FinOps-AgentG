"""How small amounts are written. $0.00 would hide an amount that exists."""
from .athena import display


def money(n: int) -> str:
    return ("-" if n < 0 else "") + "<$0.01" if 0 < abs(n) <= 5_000_000 else display(n)
