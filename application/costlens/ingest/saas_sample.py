"""Sample data for the SaaS workspace, so its pages can be tried before any vendor is connected (owner's decision, 26 December 2026).

Everything here is made up, dated to the last 90 days, and kept in its own database file in the temporary folder: never in the
operator's state database, never mixed with real data, and shown only behind the page's "Sample data" switch. The patterns:

  Elastic Cloud  logs-prod moves more data between its own nodes than it takes in (too many shards); search-prod is steady;
                 apm-staging keeps its capacity though little arrives.
  Datadog        hosts and APM inside the commitment; logs indexed grow and spill onto on-demand prices in the last weeks.
  Snowflake      warehouses on the capacity commitment until 12 days ago, overage since; a little data transfer between regions.
  MongoDB Atlas  read as FOCUS: instances, backups and data transfer by cluster.
  Fastly         an uploaded FOCUS file: bandwidth and requests by service.
"""
from __future__ import annotations

import os
import random
import tempfile
import threading
from datetime import date, datetime, timedelta, timezone

from ..store import connect
from . import saas as source

_lock = threading.Lock()


def connection(today: date | None = None):
    today = today or datetime.now(timezone.utc).date()
    path = os.path.join(tempfile.gettempdir(), f"costlens-saas-sample-{today.isoformat()}.sqlite")
    with _lock:
        if not os.path.exists(path):
            building = path + f".{os.getpid()}.building"
            if os.path.exists(building):
                os.remove(building)
            conn = connect(building, local=True)  # its own file, never the shared application database
            try:
                build(conn, today)
            finally:
                conn.close()
            os.replace(building, path)
    return connect(path, local=True)


def build(conn, today: date) -> None:
    r = random.Random(2026)
    days = [today - timedelta(days=89 - i) for i in range(90)]
    start, end = days[0], today + timedelta(days=1)
    now = min(datetime.now(timezone.utc), datetime(today.year, today.month, today.day, 23, tzinfo=timezone.utc))
    row = source._row

    def noise(x):
        return x * r.uniform(0.85, 1.15)

    def grow(d, rate=0.3):
        return 1 + rate * (d - start).days / 90

    elastic = []
    for d in days:
        for dep, ram_hours, rate, data_in, internode, out, snap in (("logs-prod", 24 * 64, 0.0085, 420, 1100, 35, 2600),
                                                                    ("search-prod", 24 * 32, 0.0095, 60, 90, 140, 800),
                                                                    ("apm-staging", 24 * 16, 0.0085, 2, 4, 1, 120)):
            g = grow(d, 0.25 if dep == "logs-prod" else 0.05)
            if dep == "logs-prod" and d > today - timedelta(days=5):
                internode *= 1.8  # a new index with too many shards: data between nodes jumps this week
            elastic += [row(d, "elasticsearch", "Capacity: aws.es.datahot.i3", dep, "hours", 24, noise(ram_hours * rate * g), "USD"),
                        row(d, "kibana", "Capacity: aws.kibana.c5d", dep, "hours", 24, noise(1.2), "USD"),
                        row(d, "data transfer and storage", "Data in", dep, "GB", round(noise(data_in * g), 1), 0, "USD"),
                        row(d, "data transfer and storage", "Data inter-node", dep, "GB", q := round(noise(internode * g), 1), q * 0.032, "USD"),
                        row(d, "data transfer and storage", "Data out", dep, "GB", q2 := round(noise(out * g), 1), q2 * 0.032, "USD"),
                        row(d, "data transfer and storage", "Snapshot storage size", dep, "GB-month", round(snap * g / 30, 1), snap * g * 0.033 / 30, "USD"),
                        row(d, "data transfer and storage", "Snapshot API requests", dep, "requests", int(noise(9000)), 9000 * 0.0018 / 1000 * 30, "USD")]

    datadog = []
    for i, d in enumerate(days):
        g = grow(d, 0.5)
        late = i >= 70  # logs grew past the commitment in the last three weeks
        datadog += [row(d, "Datadog", "infra_host", "acme-prod", "", None, noise(118), "USD", paid_from="commitment"),
                    row(d, "Datadog", "apm_host", "acme-prod", "", None, noise(96), "USD", paid_from="commitment"),
                    row(d, "Datadog", "logs_ingested", "acme-prod", "", None, noise(31 * g), "USD", paid_from="commitment"),
                    row(d, "Datadog", "logs_indexed_15day", "acme-prod", "", None, noise(62 * g), "USD", paid_from="commitment"),
                    row(d, "Datadog", "custom_metrics", "acme-prod", "", None, noise(44 * g), "USD", paid_from="commitment"),
                    row(d, "Datadog", "synthetics_api_tests", "acme-prod", "", None, noise(9), "USD", paid_from="commitment"),
                    row(d, "Datadog", "rum_sessions", "acme-prod", "", None, noise(14), "USD", paid_from="commitment")]
        if late:
            datadog.append(row(d, "Datadog", "logs_indexed_15day", "acme-prod", "", None, noise(38), "USD", paid_from="on demand"))

    snowflake = []
    for i, d in enumerate(days):
        paid = "on demand" if i >= 78 else "commitment"
        weekday = d.weekday() < 5
        for acct, credits in (("PROD_ANALYTICS", 210 if weekday else 70), ("DATA_SCIENCE", 85 if weekday else 10)):
            c = noise(credits * grow(d, 0.2))
            snowflake += [row(d, "compute", "warehouse metering", acct, "credits", round(c, 2), c * 3.0, "USD", paid_from=paid),
                          row(d, "compute", "cloud services", acct, "credits", round(c * 0.12, 2), c * 0.02 * 3.0, "USD", paid_from=paid),
                          row(d, "storage", "storage", acct, "TB", round(42 * grow(d, 0.1) / 30, 3), 42 * grow(d, 0.1) * 23 / 30, "USD", paid_from=paid)]
        snowflake.append(row(d, "data transfer", "data transfer", "PROD_ANALYTICS", "TB", round(noise(0.4), 3), noise(0.4) * 20, "USD", paid_from=paid))

    mongodb = []
    for d in days:
        for cluster, instance, size in (("orders-prod", "Atlas AWS Instance M40", 27.3), ("analytics", "Atlas AWS Instance M30", 13.0)):
            mongodb += [row(d, "Clusters", instance, cluster, "Hours", 24, noise(size), "USD", list_cost=size),
                        row(d, "Backup", "Atlas Backup Snapshot Storage", cluster, "GB-Days", round(noise(380), 1), noise(2.6), "USD"),
                        row(d, "Data Transfer", "Atlas AWS Data Transfer (Internet)", cluster, "GB", q := round(noise(55 if cluster == "orders-prod" else 8), 1),
                            q * 0.09, "USD"),
                        row(d, "Data Transfer", "Atlas AWS Data Transfer (Same Region)", cluster, "GB", q3 := round(noise(240), 1), q3 * 0.01, "USD")]

    fastly = []
    for d in days[-60:]:
        fastly += [row(d, "Delivery", "Bandwidth North America", "www", "GB", q := round(noise(900 * grow(d)), 1), q * 0.12, "USD"),
                   row(d, "Delivery", "Requests North America", "www", "10K requests", q4 := round(noise(1800), 0), q4 * 0.0075, "USD")]

    for vendor, name, src, rows in (("elastic", "Elastic Cloud", "api", elastic), ("datadog", "Datadog", "api", datadog),
                                    ("snowflake", "Snowflake", "api", snowflake), ("mongodb", "MongoDB Atlas", "api", mongodb),
                                    ("file-fastly", "Fastly", "file", fastly)):
        source.save(conn, vendor, name, src, start, end, rows, now)
