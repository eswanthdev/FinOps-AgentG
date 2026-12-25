"""Which cloud a request is about. The browser names it in the X-CostLens-Cloud header; AWS is the default.

AWS, Azure and Google Cloud are separate workspaces: an Azure request reads only the Azure cost export, a GCP request only the
Google Cloud billing export, and what a person saves in one (conversations, reports, dashboards, business groups) is listed only
in that one. Saved items stay in their existing tables; the ones that belong to Azure or GCP are named in cloud_items, so nothing
that existed before changes.
"""
from __future__ import annotations

from contextvars import ContextVar

CLOUDS = ("aws", "azure", "gcp")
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
        raise ValueError("Unknown cloud. Use aws, azure or gcp.")
    return cloud


def current() -> str:
    return CLOUD.get()


class using:
    """Within it, the request is about this cloud: the first page and the Kubernetes workspace read every cloud in one request."""
    def __init__(self, cloud: str):
        self.cloud = parse(cloud)

    def __enter__(self):
        self.token = CLOUD.set(self.cloud)
        return self

    def __exit__(self, *_):
        CLOUD.reset(self.token)


def is_azure() -> bool:
    return CLOUD.get() == "azure"


def is_gcp() -> bool:
    return CLOUD.get() == "gcp"


def name() -> str:
    return {"azure": "Azure", "gcp": "Google Cloud"}.get(CLOUD.get(), "AWS")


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
    """Record that an item made in the Azure or GCP workspace belongs there. AWS items need no record."""
    if kind not in KINDS:
        raise ValueError("unknown item kind")
    if CLOUD.get() in ("azure", "gcp"):
        conn.execute("INSERT OR REPLACE INTO cloud_items(kind, item_id, cloud) VALUES (?, ?, ?)", (kind, str(item_id), CLOUD.get()))


def forget(conn, kind: str, item_id) -> None:
    conn.execute("DELETE FROM cloud_items WHERE kind = ? AND item_id = ?", (kind, str(item_id)))


def azure_ids(conn, kind: str) -> set[str]:
    return {row[0] for row in conn.execute("SELECT item_id FROM cloud_items WHERE kind = ? AND cloud = 'azure'", (kind,))}


def owners(conn, kind: str) -> dict:
    """item id -> the cloud it was made in, for the items not made in AWS."""
    return {row[0]: row[1] for row in conn.execute("SELECT item_id, cloud FROM cloud_items WHERE kind = ?", (kind,))}


def owner(conn, kind: str, item_id) -> str:
    return owners(conn, kind).get(str(item_id), "aws")


def keep(conn, kind: str, items, key="id"):
    """Only the items of the cloud being used, in their order."""
    made = owners(conn, kind)
    get = key if callable(key) else (lambda item: item[key])
    return [item for item in items if made.get(str(get(item)), "aws") == CLOUD.get()]
