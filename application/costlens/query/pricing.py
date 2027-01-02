"""AWS Price List lookups for CostLens rule savings. Unknown prices stay unknown: callers report "not calculable"."""
from __future__ import annotations

import json
import time

TTL_SECONDS = 7 * 24 * 3600


class Prices:
    def __init__(self, client, store=None):
        self.client, self.store, self.memory, self.errors = client, store, {}, []

    def unit_price(self, service, filters, top=False):
        """First-tier on-demand USD price for the unique product matching all filters, or None. top: the last tier instead, past a free allowance."""
        key = "price-" + service + "-" + "-".join(f"{k}={v}" for k, v in sorted(filters.items())).replace("/", "_").replace(" ", "_") + ("-top" if top else "") + ".json"
        if key in self.memory:
            return self.memory[key]
        cached = self.store.get(key) if self.store else None
        if cached and time.time() - cached.get("epoch", 0) < TTL_SECONDS:
            self.memory[key] = cached["price"]
            return cached["price"]
        price = None
        if self.client is not None:
            try:
                response = self.client.get_products(ServiceCode=service, MaxResults=20,
                                                    Filters=[{"Type": "TERM_MATCH", "Field": k, "Value": v} for k, v in filters.items()])
                candidates = set()
                for item in response.get("PriceList", []):
                    product = json.loads(item)
                    for term in product.get("terms", {}).get("OnDemand", {}).values():
                        for dimension in term.get("priceDimensions", {}).values():
                            if (dimension.get("endRange") == "Inf" if top else str(dimension.get("beginRange", "0")) == "0") and dimension.get("pricePerUnit", {}).get("USD"):
                                candidates.add(float(dimension["pricePerUnit"]["USD"]))
                # Ambiguous matches are not guessed.
                price = candidates.pop() if len(candidates) == 1 else None
            except Exception as exc:  # noqa: BLE001 - pricing is optional evidence
                self.errors.append(f"Price List {service}: {type(exc).__name__}")
        self.memory[key] = price
        if self.store and price is not None:
            self.store.put(key, {"price": price, "epoch": time.time(), "filters": filters})
        return price
