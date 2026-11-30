"""Versioned, user-authored company and product context.

These records describe intent and constraints, never observed AWS configuration.
The workspace is an installation boundary; product reads additionally require
access to every account and team represented by the record.
"""
import re
from urllib.parse import urlsplit
from uuid import uuid4

from . import storage
from .actions import text

COMPANY_FIELDS = {"name": 200, "description": 4000, "business_priorities": 4000,
                  "compliance_requirements": 4000}
PRODUCT_FIELDS = {"name": 200, "description": 4000, "owner": 128, "team": 128,
                  "environment": 128, "business_metric": 500, "availability_target": 500,
                  "performance_requirements": 2000, "recovery_requirements": 2000,
                  "maintenance_window": 500, "repository_url": 2048, "iac_path": 500, "notes": 4000}


def company_id(context):
    return storage.digest([context.workspace_id, "company"])[:32]


def company(conn, context):
    context.require("read")
    if not context.unrestricted or context.teams:
        return dict(record=None, can_edit=False, reason="Company-wide context requires access to all accounts and teams.")
    row = storage.get(conn, "company_context", company_id(context))
    return dict(record=row, history=history(conn, "company_context", row["id"]) if row else [],
                can_edit=context.role == "administrator")


def check_product(context, row, capability="read"):
    context.check(row, capability)
    if row.get("workspace_id") != context.workspace_id or not row.get("account_ids") or not all(
            context.permits(account, row.get("team", "")) for account in row["account_ids"]):
        raise PermissionError("This product includes accounts or teams outside your authorized scope.")


def products(conn, context):
    context.require("read")
    result = []
    for row in storage.objects(conn, "product_context", context):
        try:
            check_product(context, row)
            result.append(row)
        except PermissionError:
            continue
    return result


def history(conn, kind, identity):
    return [dict(r) for r in conn.execute(
        "SELECT version,actor,created_at FROM wf_revisions WHERE kind=? AND id=? ORDER BY version DESC",
        (kind, identity))]


def strings(raw, fields):
    if not isinstance(raw, dict) or set(raw)-set(fields):
        raise ValueError("Provide supported context fields only.")
    return {key: text(raw.get(key, ""), limit) for key, limit in fields.items()}


def product_metadata(context, data):
    if not isinstance(data, dict) or set(data)-set(PRODUCT_FIELDS)-{"account_ids", "archived"}:
        raise ValueError("Provide supported product fields only.")
    row = strings({k: v for k, v in data.items() if k in PRODUCT_FIELDS}, PRODUCT_FIELDS)
    if not row["name"] or not row["owner"]:
        raise ValueError("A product name and owner are required.")
    accounts = data.get("account_ids")
    if not isinstance(accounts, list) or not 1 <= len(accounts) <= 1000 or any(
            not isinstance(a, str) or not re.fullmatch(r"\d{12}", a) for a in accounts):
        raise ValueError("Provide the 12-digit AWS account IDs for this product.")
    if type(data.get("archived", False)) is not bool:
        raise ValueError("Archived must be true or false.")
    if row["repository_url"]:
        link = urlsplit(row["repository_url"])
        if (link.scheme != "https" or not link.hostname or link.username or link.password
                or link.query or link.fragment or any(ord(c) < 32 for c in row["repository_url"])):
            raise ValueError("Use an HTTPS repository URL without credentials, query parameters or fragments.")
    path = row["iac_path"].replace("\\", "/")
    if path.startswith("/") or ":" in path or ".." in path.split("/"):
        raise ValueError("Use a relative IaC directory within the repository.")
    row.update(account_ids=sorted(set(accounts)), account_id=sorted(set(accounts))[0],
               archived=data.get("archived", False), workspace_id=context.workspace_id,
               evidence_type="documented", iac_path=path)
    check_product(context, row, "write")
    return row


def validate_diagram_product(conn, context, diagram):
    """A product association cannot widen the diagram's visibility."""
    identity = diagram.get("product_id", "")
    if not identity:
        return None
    row = storage.get(conn, "product_context", identity)
    check_product(context, row)
    if row["archived"]:
        raise ValueError("Select an active product.")
    if not set(diagram["account_ids"]) <= set(row["account_ids"]) or diagram.get("team", "") != row["team"]:
        raise ValueError("A linked diagram must use the product's team and a subset of its accounts.")
    return row


def product_evidence(conn, context, identity):
    row = storage.get(conn, "product_context", identity)
    check_product(context, row)
    if row["archived"]:
        return None
    return {k: row[k] for k in ("id", "version", "account_id", "account_ids", "team", "workspace_id", "name", "description", "owner", "environment",
            "business_metric", "availability_target", "performance_requirements", "recovery_requirements",
            "maintenance_window", "notes", "updated_at", "evidence_type")}


def dispatch(conn, context, method, parts, data, query=None):
    context.require("read")
    name = parts[0] if parts else ""
    if name == "products" and len(parts) == 3 and parts[2] == "memory":
        from . import product_memory
        if method == "GET":
            return product_memory.status(conn, context, parts[1])
        if method == "POST" and set(data) == {"version", "request_key"}:
            return product_memory.request_publish(conn, context, parts[1], data["version"], data["request_key"])
        raise ValueError("Provide a product version and request key for memory publication.")
    if name in ("accounts", "topology"):
        from . import discovery
        if method == "GET" and len(parts) == 1:
            if name == "topology":
                query = query or {}
                selected = query.get("account", [])
                if set(query)-{"account"} or not isinstance(selected, list) or len(selected) > 1 or any(
                        not isinstance(a, str) or not re.fullmatch(r"\d{12}", a) for a in selected):
                    raise ValueError("Select one 12-digit discovery account.")
                return discovery.inventory(conn, context, selected[0] if selected else None)
            return dict(records=discovery.registrations(conn, context),
                        can_edit=context.role == "administrator" and not context.teams,
                        can_discover=context.role != "viewer" and not context.teams)
        if name == "accounts" and method == "POST":
            if len(parts) == 3 and parts[2] == "discover":
                if set(data) != {"request_key"}:
                    raise ValueError("Provide a discovery request key only.")
                return discovery.request_scan(conn, context, parts[1], request_key=data.get("request_key"))
            context.require("admin")
            if len(parts) not in (1, 2):
                raise ValueError("Unknown linked account operation.")
            version = validate_mutation(data)
            metadata = data.get("metadata")
            if not isinstance(metadata, dict) or (len(parts) == 2 and metadata.get("account_id") != parts[1]):
                raise ValueError("The linked account ID cannot change.")
            if len(parts) == 1 and version != 0:
                raise ValueError("New accounts must use version zero.")
            # Register rechecks access and CAS inside the transaction. Secrets
            # appear only in the fingerprint hash, not request replies/events.
            return storage.mutate(conn, context, data.get("request_key"),
                                  dict(route=parts, data=data),
                                  lambda: discovery.register(conn, context, metadata, expected=version))
        raise ValueError("Unknown discovery operation.")
    if method == "GET":
        if parts == ["company"]:
            return company(conn, context)
        if parts == ["products"]:
            return dict(records=products(conn, context), can_edit=context.role != "viewer")
        if name == "products" and len(parts) == 2:
            row = storage.get(conn, "product_context", parts[1])
            check_product(context, row)
            return dict(record=row, history=history(conn, "product_context", row["id"]), can_edit=context.role != "viewer")
        raise ValueError("Unknown context view.")
    context.require("write")
    if method != "POST" or name not in ("company", "products") or len(parts) > 2 or (name == "company" and len(parts) != 1):
        raise ValueError("Unknown context operation.")
    version = validate_mutation(data)
    if name == "company":
        context.require("admin")
        if not context.unrestricted or context.teams:
            raise PermissionError("Company changes require an administrator with access to all accounts and teams.")
        row = strings(data.get("metadata"), COMPANY_FIELDS)
        if not row["name"]:
            raise ValueError("A company name is required.")
        row.update(workspace_id=context.workspace_id, evidence_type="documented")
        kind, identity = "company_context", company_id(context)
    else:
        row = product_metadata(context, data.get("metadata"))
        kind, identity = "product_context", parts[1] if len(parts) == 2 else uuid4().hex
        if len(parts) == 1 and version != 0:
            raise ValueError("New products must use version zero.")

    def operation():
        old = storage.get(conn, kind, identity)
        if name == "products" and len(parts) == 2:
            check_product(context, old, "write")
            if old["account_ids"] != row["account_ids"] or old["team"] != row["team"]:
                linked = conn.execute("SELECT 1 FROM wf_objects WHERE kind='architecture' AND json_extract(payload,'$.product_id')=? LIMIT 1", (identity,)).fetchone()
                if linked:
                    raise ValueError("Unlink product diagrams before changing the product's account or team scope.")
        saved = storage.put(conn, kind, identity, row, context.user_id, version)
        if name == "products":
            from .product_memory import auto_enqueue
            auto_enqueue(conn, context, identity)
        return saved
    return storage.mutate(conn, context, data.get("request_key"), dict(route=parts, data=data), operation)


def validate_mutation(data):
    if not isinstance(data, dict) or set(data) != {"metadata", "version", "request_key"}:
        raise ValueError("Provide metadata, version and request_key.")
    if type(data["version"]) is not int or data["version"] < 0:
        raise ValueError("A non-negative record version is required.")
    return data["version"]
