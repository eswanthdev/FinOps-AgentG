"""Versioned architecture references, scoped to every account in a diagram.

Documents describe intended architecture. They are not live resource evidence and
are never fetched from external URLs, executed, or sent to a model by this module.
"""
import base64
import binascii
import hashlib
import os
import re
from datetime import date, timedelta
from urllib.parse import urlsplit
from uuid import uuid4

from . import storage
from .actions import text
from ..store import utc_now

MAX_BYTES = 5 * 1024 * 1024
CATEGORIES = {"product", "shared_network", "organization"}
MIMES = {"image/png", "image/jpeg", "image/webp", "application/pdf"}
FIELDS = {"title", "category", "product", "owner", "account_ids", "team", "services", "resource_ids",
          "notes", "url", "reviewed_on", "review_after_days", "archived"}


def check(context, row, capability="read"):
    context.check(row, capability)
    if row.get("workspace_id", os.environ.get("COSTLENS_WORKSPACE_ID", "local")) != context.workspace_id:
        raise PermissionError("This diagram belongs to a different workspace.")
    if not row.get("account_ids") or not all(context.permits(a, row.get("team", "")) for a in row["account_ids"]):
        raise PermissionError("This diagram includes accounts outside your authorized scope.")


def visible(conn, context):
    result = []
    for row in storage.objects(conn, "architecture", context):
        try:
            check(context, row)
            result.append(present(row))
        except PermissionError:
            continue
    return result


def present(row):
    overdue = date.fromisoformat(row["reviewed_on"]) + timedelta(days=row["review_after_days"]) < date.today()
    return dict(row, review_status="needs_review" if overdue else "reviewed", reference_only=True)


def tokens(value, field, maximum=100):
    if not isinstance(value, list) or len(value) > maximum or any(not isinstance(v, str) or not 1 <= len(v) <= 256 for v in value):
        raise ValueError(f"{field} must be a list of up to {maximum} non-empty values.")
    return sorted(set(value))


def validate(context, data):
    if not isinstance(data, dict) or set(data)-{"product_id"} != FIELDS:
        raise ValueError("Provide the architecture metadata fields only.")
    row = {key:text(data[key], limit) for key,limit in (("title",200),("product",128),("owner",128),("team",128),("notes",4000),("url",2048))}
    if not row["title"] or not row["owner"]:
        raise ValueError("A diagram title and owner are required.")
    if not isinstance(data["category"], str) or data["category"] not in CATEGORIES or type(data["archived"]) is not bool:
        raise ValueError("Choose Product, Shared network or Multi-account architecture.")
    accounts = tokens(data["account_ids"], "Account IDs", 1000)
    if not accounts or any(not re.fullmatch(r"\d{12}", a) for a in accounts):
        raise ValueError("List the 12-digit account IDs covered by this diagram.")
    days = data["review_after_days"]
    if type(days) is not int or not 1 <= days <= 365:
        raise ValueError("Review interval must be between 1 and 365 days.")
    if not isinstance(data["reviewed_on"], str):
        raise ValueError("Provide the last reviewed date.")
    reviewed = date.fromisoformat(data["reviewed_on"])
    if reviewed > date.today():
        raise ValueError("The reviewed date cannot be in the future.")
    if row["url"]:
        link = urlsplit(row["url"])
        if link.scheme != "https" or not link.hostname or link.username or link.password or any(ord(c)<32 for c in row["url"]):
            raise ValueError("Use an HTTPS document link without embedded credentials.")
    row.update(category=data["category"], account_ids=accounts, account_id=accounts[0],
               services=tokens(data["services"], "Services"), resource_ids=tokens(data["resource_ids"], "Resources"),
               reviewed_on=reviewed.isoformat(), review_after_days=days, archived=data["archived"])
    if "product_id" in data:
        row["product_id"] = text(data["product_id"], 32)
        if row["product_id"] and not re.fullmatch(r"[a-f0-9]{32}", row["product_id"]):
            raise ValueError("Select a registered product.")
    check(context, row, "write")
    return row


def decode_file(value):
    if not isinstance(value, dict) or set(value) != {"name", "mime", "data"}:
        raise ValueError("Provide an image or PDF attachment.")
    name = text(value["name"], 200)
    if not name or any(c in name for c in ("/", "\\", "\r", "\n")) or not isinstance(value["mime"], str) or value["mime"] not in MIMES:
        raise ValueError("Upload a PNG, JPEG, WebP or PDF file with a plain filename.")
    encoded = value["data"]
    if not isinstance(encoded, str) or len(encoded) > ((MAX_BYTES+2)//3)*4:
        raise ValueError("Diagrams must be at most 5 MiB.")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("Invalid diagram upload.") from None
    valid = {"image/png": raw.startswith(b"\x89PNG\r\n\x1a\n"), "image/jpeg": raw.startswith(b"\xff\xd8\xff"),
             "image/webp": raw.startswith(b"RIFF") and raw[8:12] == b"WEBP", "application/pdf": raw.startswith(b"%PDF-")}
    if not 0 < len(raw) <= MAX_BYTES or not valid[value["mime"]]:
        raise ValueError("The file contents do not match a supported image or PDF.")
    return dict(name=name, mime=value["mime"], size=len(raw), sha256=hashlib.sha256(raw).hexdigest()), raw


def related(conn, context, account, service, resource_id):
    from ..optimization_catalog import service_key
    rows = [r for r in visible(conn, context) if not r["archived"] and account in r["account_ids"]
            and (not r["services"] or service_key(service) in {service_key(s) for s in r["services"]})
            and (not r["resource_ids"] or resource_id in r["resource_ids"])]
    # Never send file contents to triage, publication or model contexts.
    records = []
    for row in rows[:10]:
        record = {k:row[k] for k in ("id","version","title","category","product","owner","notes","reviewed_on","review_status")}
        if row.get("product_id"):
            from .context import product_evidence
            try:
                product = product_evidence(conn, context, row["product_id"])
                if product is not None:
                    record["product_context"] = product
                    from .diagram_interpretation import accepted_for_product
                    accepted = next((r for r in accepted_for_product(conn, context, row["product_id"])
                                     if r["diagram_id"] == row["id"]), None)
                    if accepted:
                        record["interpretation"] = {k: accepted[k] for k in
                            ("id", "version", "source_sha256", "reviewed_at", "evidence_type")}
            except PermissionError:
                pass
        records.append(record)
    return dict(records=records, truncated=len(rows)>10)


def file_content(conn, context, identity):
    row = storage.get(conn, "architecture", identity)
    check(context, row)
    if not row.get("attachment"):
        raise ValueError("This architecture entry has no uploaded file.")
    result = conn.execute("SELECT mime,data FROM wf_files WHERE sha256=?", (row["attachment"]["sha256"],)).fetchone()
    if result is None:
        raise ValueError("The diagram attachment is unavailable.")
    return result["mime"], bytes(result["data"])


def dispatch(conn, context, method, parts, data):
    context.require("read")
    if len(parts) >= 2 and parts[1] in {"interpretation", "interpret"}:
        from . import diagram_interpretation as interpretation
        if method == "GET" and parts[1:] == ["interpretation"]:
            return interpretation.status(conn, context, parts[0])
        if method == "POST" and parts[1:] == ["interpret"]:
            if set(data) != {"version", "request_key"}:
                raise ValueError("Provide the diagram version and request key.")
            return interpretation.request_interpretation(conn, context, parts[0],
                expected_diagram_version=data["version"], request_key=data["request_key"])
        if method == "POST" and parts[1:] == ["interpretation", "review"]:
            required = {"interpretation_id", "version", "decision", "request_key"}
            if not required <= set(data) or set(data)-required-{"extraction", "reason"}:
                raise ValueError("Provide the interpretation, version, review decision and request key.")
            return interpretation.review(conn, context, parts[0], data["interpretation_id"], expected=data["version"],
                decision=data["decision"], request_key=data["request_key"], extraction=data.get("extraction"), reason=data.get("reason", ""))
        raise ValueError("Unknown diagram interpretation operation.")
    if method == "GET":
        if not parts:
            return dict(records=visible(conn, context), can_edit=context.role != "viewer")
        if len(parts) != 1:
            raise ValueError("Unknown architecture view.")
        row = storage.get(conn, "architecture", parts[0])
        check(context, row)
        history = [dict(r) for r in conn.execute("SELECT version,actor,created_at FROM wf_revisions WHERE kind='architecture' AND id=? ORDER BY version DESC", (row["id"],))]
        return dict(record=present(row), history=history, can_edit=context.role != "viewer")
    context.require("write")
    if method != "POST" or len(parts) > 1 or set(data)-{"metadata","attachment","version","request_key"}:
        raise ValueError("Unsupported architecture operation.")
    if type(data.get("version")) is not int or data["version"] < 0:
        raise ValueError("A record version is required.")
    prepared = validate(context, data.get("metadata") or {})
    from .context import validate_diagram_product
    validate_diagram_product(conn, context, prepared)
    attachment = decode_file(data["attachment"]) if data.get("attachment") is not None else None
    identity = parts[0] if parts else uuid4().hex
    # Hash attachments in request fingerprints; avoid duplicating raw files in requests/history.
    request = dict(id=parts, metadata=prepared, version=data["version"], attachment=attachment[0] if attachment else None,
                   attachment_supplied="attachment" in data)
    def operation():
        old = storage.get(conn, "architecture", identity)
        if parts:
            check(context, old, "write")
        if (old["version"] if old else 0) != data["version"]:
            raise storage.Conflict("Architecture changed. Reload before saving.")
        metadata = dict(prepared, attachment=(old or {}).get("attachment"), workspace_id=context.workspace_id)
        # Preserve associations for older clients that do not send product_id.
        if "product_id" not in prepared and (old or {}).get("product_id"):
            metadata["product_id"] = old["product_id"]
        validate_diagram_product(conn, context, metadata)
        if "attachment" in data:
            metadata["attachment"] = attachment[0] if attachment else None
        if not metadata["attachment"] and not metadata["url"]:
            raise ValueError("Upload a diagram or provide an HTTPS document link.")
        if attachment:
            conn.execute("INSERT OR IGNORE INTO wf_files VALUES (?,?,?,?)",
                         (attachment[0]["sha256"],attachment[0]["mime"],attachment[1],utc_now()))
        saved = storage.put(conn, "architecture", identity, metadata, context.user_id, data["version"])
        from .diagram_interpretation import auto_enqueue
        auto_enqueue(conn, context, saved)
        return saved
    return storage.mutate(conn, context, data.get("request_key"), request, operation)
