"""How small amounts are written. $0.00 would hide an amount that exists."""
from .athena import display


def money(n: int) -> str:
    from ..clouds import CURRENCY, symbol
    currency = CURRENCY.get()
    if currency != "USD":  # an Azure bill, set for the request with clouds.bill
        from .azure_costs import money as written
        return ("-" if n < 0 else "") + "<" + symbol(currency) + "0.01" if 0 < abs(n) <= 5_000_000 else written(n, currency)
    return ("-" if n < 0 else "") + "<$0.01" if 0 < abs(n) <= 5_000_000 else display(n)
