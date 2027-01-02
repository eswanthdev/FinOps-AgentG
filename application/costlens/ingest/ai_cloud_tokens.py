"""How many tokens Azure and Google Cloud served, hour by hour, within minutes (owner's decision, 2 January 2027).

Neither cloud gives a cost figure before its bill, but both count tokens as they are served: Azure Monitor for each Azure OpenAI or
Foundry account (`ProcessedPromptTokens`, `GeneratedTokens`), Cloud Monitoring for the project's publisher models
(`aiplatform.googleapis.com/publisher/online_serving/token_count`). Two job steps read the last 48 hours with the read-only identities
CostLens already has (Azure's Reader role, Google's Monitoring Viewer) and keep the hourly counts in the state database. Nothing is
priced here: `query/ai_live.py` prices them at the bill's own recent rate, and says that it is an estimate."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import urllib.parse

HOURS = 48
MAX_ACCOUNTS = 200
AZURE_METRICS = {"ProcessedPromptTokens": "input", "GeneratedTokens": "output"}
AZURE_KINDS = ("openai", "aiservices")
GCP_METRIC = "aiplatform.googleapis.com/publisher/online_serving/token_count"


def window(now: datetime) -> tuple[datetime, datetime]:
    """The last 48 whole hours and the hour that is running."""
    end = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return end - timedelta(hours=HOURS), end


def _stamp(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def azure_counts(answer: dict) -> dict:
    """{(hour, direction): tokens} from one account's answer of Azure Monitor's metrics API."""
    found: dict = {}
    for metric in (answer or {}).get("value") or []:
        direction = AZURE_METRICS.get(((metric.get("name") or {}).get("value")) or "")
        if not direction:
            continue
        for series in metric.get("timeseries") or []:
            for point in series.get("data") or []:
                total, at = point.get("total"), str(point.get("timeStamp") or "")
                if total and len(at) >= 13:
                    key = (at[:13] + ":00:00Z", direction)
                    found[key] = found.get(key, 0) + int(round(float(total)))
    return found


def azure_read(arm, now: datetime) -> dict:
    """Every Azure OpenAI and Foundry account the reader sees, in every subscription. {"counts", "accounts", "errors"}."""
    from .azure_advisor import ARM, AdvisorError, subscriptions
    start, end = window(now)
    counts, accounts, errors = {}, 0, []
    for sub in subscriptions(arm):
        listed = [a for a in arm.pages(f"{ARM}/subscriptions/{sub['id']}/providers/Microsoft.CognitiveServices/accounts?api-version=2023-05-01", "the Azure AI accounts")
                  if str(a.get("kind") or "").lower() in AZURE_KINDS and str(a.get("id") or "").startswith("/subscriptions/")]
        for account in listed[:MAX_ACCOUNTS - accounts]:
            accounts += 1
            query = urllib.parse.urlencode({"api-version": "2023-10-01", "metricnames": ",".join(AZURE_METRICS), "timespan": f"{_stamp(start)}/{_stamp(end)}", "interval": "PT1H", "aggregation": "Total"})
            try:
                answer = arm.get(f"{ARM}{account['id']}/providers/Microsoft.Insights/metrics?{query}", "the token metrics of an Azure AI account")
            except AdvisorError as exc:  # one account that does not answer must not hide the others
                errors.append(str(exc)[:200])
                continue
            for key, tokens in azure_counts(answer).items():
                counts[key] = counts.get(key, 0) + tokens
    return {"counts": counts, "accounts": accounts, "errors": errors[:10]}


def gcp_counts(series: list[dict]) -> dict:
    """{(hour, direction): tokens} from Cloud Monitoring's time series, aligned by the hour. The hour is the one a point's interval ends."""
    found: dict = {}
    for one in series or []:
        kind = str(((one.get("metric") or {}).get("labels") or {}).get("type") or "").lower()
        direction = "input" if kind in ("input", "prompt") else "output" if kind in ("output", "candidates", "completion") else None
        if not direction:
            continue
        for point in one.get("points") or []:
            value, end = point.get("value") or {}, str((point.get("interval") or {}).get("endTime") or "")
            number = value.get("int64Value", value.get("doubleValue"))
            if number is None or len(end) < 19:
                continue
            hour = datetime.strptime(end[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc) - timedelta(hours=1)
            key = (_stamp(hour.replace(minute=0, second=0)), direction)
            found[key] = found.get(key, 0) + int(round(float(number)))
    return found


def gcp_read(google, project: str, now: datetime) -> dict:
    from .gcp_resources import MONITORING
    start, end = window(now)
    series, token = [], None
    for _ in range(10):
        query = [("filter", f'metric.type="{GCP_METRIC}"'), ("interval.startTime", _stamp(start)), ("interval.endTime", _stamp(min(end, now.astimezone(timezone.utc)))),
                 ("aggregation.alignmentPeriod", "3600s"), ("aggregation.perSeriesAligner", "ALIGN_SUM"), ("pageSize", "1000"), *([("pageToken", token)] if token else [])]
        page = google.call(f"{MONITORING}/projects/{project}/timeSeries?" + urllib.parse.urlencode(query))
        series += page.get("timeSeries") or []
        token = page.get("nextPageToken")
        if not token:
            break
    return {"counts": gcp_counts(series), "accounts": 1, "errors": []}


def keep(conn, cloud: str, read: dict, now: datetime) -> dict:
    """Replace the cloud's hours of the window with what was just read, and note when."""
    start, _ = window(now)
    with conn:
        conn.execute("DELETE FROM ai_cloud_tokens WHERE cloud = ? AND hour >= ?", (cloud, _stamp(start)))
        conn.execute("DELETE FROM ai_cloud_tokens WHERE cloud = ? AND hour < ?", (cloud, _stamp(start - timedelta(days=7))))
        conn.executemany("INSERT OR REPLACE INTO ai_cloud_tokens (cloud, hour, direction, tokens) VALUES (?, ?, ?, ?)", [(cloud, h, d, n) for (h, d), n in read["counts"].items()])
        conn.execute("INSERT OR REPLACE INTO ai_cloud_tokens_read (cloud, read_at, accounts, errors) VALUES (?, ?, ?, ?)", (cloud, _stamp(now.astimezone(timezone.utc)), read["accounts"], len(read["errors"])))
    return {"hours": len({h for h, _ in read["counts"]}), "tokens": sum(read["counts"].values()), "accounts": read["accounts"], "errors": read["errors"]}


def azure_run(conn) -> dict:
    """The scheduled step for Azure: read the counts as the CostLens reader identity and keep them."""
    from .azure_advisor import Arm, reader_secret
    now = datetime.now(timezone.utc)
    return keep(conn, "azure", azure_read(Arm(reader_secret()), now), now)


def gcp_run(conn) -> dict:
    """The scheduled step for Google Cloud: read the counts as costlens-reader and keep them."""
    from .gcp_export import GcpCallError, GcpError
    from .gcp_resources import config, connect
    settings = config()
    now = datetime.now(timezone.utc)
    try:
        read = gcp_read(connect(settings), settings["project"], now)
    except GcpCallError as exc:
        if exc.code == 403:  # Google's own reason says which: the Monitoring API off, or the role missing
            why = "turn on the Cloud Monitoring API in the project" if exc.disabled else "give costlens-reader Monitoring Viewer"
            raise GcpError(f"the reader may not read token counts; {why} (Google: {exc.reason[:200]})") from None
        raise
    return keep(conn, "gcp", read, now)
