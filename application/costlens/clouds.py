"""Which cloud a request is about. The browser names it in the X-CostLens-Cloud header; AWS is the default.

AWS and Azure are separate workspaces: an Azure request reads only the Azure cost export, and what a person saves in one
(conversations, reports, dashboards, business groups) is listed only in that one. Saved items stay in their existing tables;
the few that belong to Azure are named in cloud_items, so nothing that existed before Azure changes.
"""
from __future__ import annotations

from contextvars import ContextVar

CLOUDS = ("aws", "azure")
CLOUD: ContextVar[str] = ContextVar("costlens_cloud", default="aws")
CURRENCY: ContextVar[str] = ContextVar("costlens_currency", default="USD")  # the currency of the answer being checked
HEADER = "X-CostLens-Cloud"
KINDS = ("conversation", "report", "dashboard", "vtag", "memory")  # memory: separate per workspace (owner's decision, 23 December 2026)
SYMBOLS = {"USD": "$", "INR": "₹", "EUR": "€", "GBP": "£"}
# Words the answer check may meet for each billing currency; any other currency word is still rejected.
WORDS = {"USD": {"usd", "dollar", "dollars"}, "INR": {"inr", "rupee", "rupees", "₹"}, "EUR": {"eur", "euro", "euros", "€"}, "GBP": {"gbp", "£"}}


def parse(value: str | None) -> str:
    cloud = (value or "aws").strip().lower()
    if cloud not in CLOUDS:
        raise ValueError("Unknown cloud. Use aws or azure.")
    return cloud


def current() -> str:
    return CLOUD.get()


def is_azure() -> bool:
    return CLOUD.get() == "azure"


def name() -> str:
    return "Azure" if is_azure() else "AWS"


class bill:
    """Within it, amounts are written in this currency: the Azure export's (often INR). Without one, US dollars stay."""
    def __init__(self, currency: str | None):
        self.currency = currency or None

    def __enter__(self):
        self.token = CURRENCY.set(self.currency) if self.currency else None
        return self

    def __exit__(self, *_):
        if self.token is not None:
            CURRENCY.reset(self.token)


def symbol(currency: str | None = None) -> str:
    code = currency or CURRENCY.get()
    return SYMBOLS.get(code, code + " ")


def mark(conn, kind: str, item_id) -> None:
    """Record that an item made in the Azure workspace belongs to Azure. AWS items need no record."""
    if kind not in KINDS:
        raise ValueError("unknown item kind")
    if is_azure():
        conn.execute("INSERT OR REPLACE INTO cloud_items(kind, item_id, cloud) VALUES (?, ?, 'azure')", (kind, str(item_id)))


def forget(conn, kind: str, item_id) -> None:
    conn.execute("DELETE FROM cloud_items WHERE kind = ? AND item_id = ?", (kind, str(item_id)))


def azure_ids(conn, kind: str) -> set[str]:
    return {row[0] for row in conn.execute("SELECT item_id FROM cloud_items WHERE kind = ? AND cloud = 'azure'", (kind,))}


def owner(conn, kind: str, item_id) -> str:
    return "azure" if str(item_id) in azure_ids(conn, kind) else "aws"


def keep(conn, kind: str, items, key="id"):
    """Only the items of the cloud being used, in their order."""
    azure = azure_ids(conn, kind)
    get = key if callable(key) else (lambda item: item[key])
    return [item for item in items if (str(get(item)) in azure) == is_azure()]
