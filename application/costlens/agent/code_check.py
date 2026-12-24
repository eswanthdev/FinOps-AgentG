"""Would the code pass? Terraform files and CloudFormation templates, read into the same facts as live resources.

A written policy compares facts of a resource (policy_language). Live, the facts come from AWS (policy_facts). Here they come
from the code that will create the resource, so the same saved policies can be checked before anything is deployed. Nothing is
run, no state file and no plan is read, and the text of the code is not kept: a repository's content is data, never an instruction.

What the code does not say is left out, and a comparison with a missing fact is "not known", never "passes". A value that comes
from a variable's or a parameter's default is used and named, because a pipeline can set another value.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal

from ..query import code_prices
from ..query.topology import references
from . import policy_facts, policy_language, policy_usage

MAX_FILES, MAX_FILE_CHARS, MAX_ROWS, MAX_NODES, MAX_DEPTH = 400, 300_000, 600, 200_000, 40
WHAT = {"ec2": "server", "ebs": "disk", "rds": "database", "lambda": "function", "dynamodb": "table", "s3": "bucket", "nat_gateway": "NAT gateway",
        "public_ip": "public address", "elb": "load balancer", "virtual_machine": "Azure virtual machine", "disk": "Azure managed disk",
        "storage_account": "Azure storage account", "app_service_plan": "Azure App Service plan", "web_app": "Azure web app", "function_app": "Azure function app",
        "sql_database": "Azure SQL database", "container_registry": "Azure container registry", "key_vault": "Azure key vault", "aks_cluster": "AKS cluster",
        "cosmos_db": "Azure Cosmos DB account", "log_analytics_workspace": "Log Analytics workspace", "load_balancer": "Azure load balancer",
        "redis_cache": "Azure Cache for Redis", "snapshot": "Azure disk snapshot", "compute_instance": "Google VM", "compute_disk": "Google persistent disk",
        "compute_address": "Google static IP address", "compute_snapshot": "Google disk snapshot", "storage_bucket": "Cloud Storage bucket",
        "sqladmin_instance": "Cloud SQL instance", "container_cluster": "GKE cluster", "run_service": "Cloud Run service", "cloudfunctions_function": "Cloud Function"}
# Terraform type -> kind, attributes that live facts know under another name, and what AWS uses when the code says nothing.
TERRAFORM = {
    "aws_instance": ("ec2", {}, {}),
    "aws_ebs_volume": ("ebs", {"type": "volume_type", "size": "size_gib"}, {"volume_type": "gp2"}),
    "aws_db_instance": ("rds", {"instance_class": "db_instance_class"}, {"multi_az": False, "publicly_accessible": False, "deletion_protection": False, "storage_encrypted": False}),
    "aws_lambda_function": ("lambda", {}, {"memory_size": 128, "timeout": 3, "package_type": "Zip"}),
    "aws_dynamodb_table": ("dynamodb", {"read_capacity": "provisioned_throughput_read_capacity_units", "write_capacity": "provisioned_throughput_write_capacity_units"},
                           {"billing_mode": "PROVISIONED", "table_class": "STANDARD", "deletion_protection_enabled": False}),
    "aws_s3_bucket": ("s3", {}, {}),
    "aws_nat_gateway": ("nat_gateway", {}, {"connectivity_type": "public"}),
    "aws_eip": ("public_ip", {}, {}),
    "aws_lb": ("elb", {"load_balancer_type": "type"}, {"type": "application"}),
    "aws_alb": ("elb", {"load_balancer_type": "type"}, {"type": "application"}),
}
# Terraform azurerm type -> Azure kind (azure_facts), attributes under the fact names Azure Resource Graph gives them, and Azure's
# default when the code says nothing. The kind and the names match the live facts, so the same Azure policies check code and resources.
AZURERM = {
    "azurerm_linux_virtual_machine": ("virtual_machine", {"size": "vm_size", "license_type": "license_type", "priority": "priority"}, {"os_type": "Linux", "priority": "Regular"}),
    "azurerm_windows_virtual_machine": ("virtual_machine", {"size": "vm_size", "license_type": "license_type", "priority": "priority"}, {"os_type": "Windows", "priority": "Regular"}),
    "azurerm_virtual_machine": ("virtual_machine", {"vm_size": "vm_size", "license_type": "license_type"}, {}),
    "azurerm_managed_disk": ("disk", {"storage_account_type": "sku_name", "disk_size_gb": "disk_size_gb", "create_option": "creation_data_create_option"}, {}),
    "azurerm_snapshot": ("snapshot", {"disk_size_gb": "disk_size_gb"}, {}),
    "azurerm_public_ip": ("public_ip", {"sku": "sku_name", "allocation_method": "public_ip_allocation_method"}, {"sku_name": "Standard"}),
    "azurerm_service_plan": ("app_service_plan", {"worker_count": "sku_capacity"}, {}),
    "azurerm_linux_web_app": ("web_app", {"client_certificate_enabled": "client_cert_enabled"}, {"https_only": False, "client_cert_enabled": False}),
    "azurerm_windows_web_app": ("web_app", {"client_certificate_enabled": "client_cert_enabled"}, {"https_only": False, "client_cert_enabled": False}),
    "azurerm_linux_function_app": ("function_app", {}, {"https_only": False}),
    "azurerm_windows_function_app": ("function_app", {}, {"https_only": False}),
    "azurerm_storage_account": ("storage_account", {"account_kind": "kind", "min_tls_version": "minimum_tls_version", "https_traffic_only_enabled": "supports_https_traffic_only",
                                                    "enable_https_traffic_only": "supports_https_traffic_only", "allow_nested_items_to_be_public": "allow_blob_public_access",
                                                    "access_tier": "access_tier"},
                                {"kind": "StorageV2", "minimum_tls_version": "TLS1_2", "supports_https_traffic_only": True}),
    "azurerm_mssql_database": ("sql_database", {"max_size_gb": "max_size_gb", "license_type": "license_type"}, {"zone_redundant": False}),
    "azurerm_container_registry": ("container_registry", {"sku": "sku_name", "admin_enabled": "admin_user_enabled"}, {"admin_user_enabled": False}),
    "azurerm_key_vault": ("key_vault", {"purge_protection_enabled": "enable_purge_protection", "enable_rbac_authorization": "enable_rbac_authorization",
                                        "rbac_authorization_enabled": "enable_rbac_authorization"}, {"enable_purge_protection": False, "enable_soft_delete": True}),
    "azurerm_log_analytics_workspace": ("log_analytics_workspace", {"sku": "sku_name", "retention_in_days": "retention_in_days"}, {}),
    "azurerm_kubernetes_cluster": ("aks_cluster", {"sku_tier": "sku_tier"}, {}),
    "azurerm_cosmosdb_account": ("cosmos_db", {"automatic_failover_enabled": "enable_automatic_failover", "enable_automatic_failover": "enable_automatic_failover"}, {}),
    "azurerm_lb": ("load_balancer", {"sku": "sku_name"}, {"sku_name": "Standard"}),
    "azurerm_nat_gateway": ("nat_gateway", {"sku_name": "sku_name"}, {}),
    "azurerm_redis_cache": ("redis_cache", {"sku_name": "sku_name", "family": "sku_family", "capacity": "sku_capacity"}, {}),
}
# Terraform google type -> the kind Google's resource list gives it (gcp_policy.kind_of), attributes under the fact names the resource list
# uses, and what Google uses when the code says nothing.
GOOGLE = {
    "google_compute_instance": ("compute_instance", {}, {"state": "RUNNING"}),
    "google_compute_disk": ("compute_disk", {"type": "disk_type", "size": "size_gb"}, {"disk_type": "pd-standard"}),
    "google_compute_region_disk": ("compute_disk", {"type": "disk_type", "size": "size_gb"}, {"disk_type": "pd-standard"}),
    "google_compute_address": ("compute_address", {}, {"address_type": "EXTERNAL"}),
    "google_compute_global_address": ("compute_address", {}, {"address_type": "EXTERNAL"}),
    "google_compute_snapshot": ("compute_snapshot", {}, {}),
    "google_storage_bucket": ("storage_bucket", {}, {"storage_class": "STANDARD"}),
    "google_sql_database_instance": ("sqladmin_instance", {}, {}),
    "google_container_cluster": ("container_cluster", {}, {}),
    "google_cloud_run_v2_service": ("run_service", {}, {}),
    "google_cloud_run_service": ("run_service", {}, {}),
    "google_cloudfunctions2_function": ("cloudfunctions_function", {}, {}),
    "google_cloudfunctions_function": ("cloudfunctions_function", {}, {}),
}
GOOGLE_RUNNING = re.compile(r"^(age_days|state|status|stopped_days|unattached_days|users|cost_30d|owner|environment|created|stopped_at|detached_at)$")
# Facts only a running Azure resource has (azure_facts): a policy on one of these is decided once the resource exists.
AZURE_RUNNING = re.compile(r"^(age_days|power_state|deallocated_days|stopped_days|unattached_days|apps|apps_running|apps_stopped|cost_30d|has_lifecycle_policy|owner|environment)$"
                           r"|_age_days$|_(average|maximum|minimum|total)_\d{1,2}d$")
CLOUDFORMATION = {
    "AWS::EC2::Instance": ("ec2", {}), "AWS::EC2::Volume": ("ebs", {"volume_type": "gp2"}),
    "AWS::RDS::DBInstance": ("rds", {"multi_az": False, "deletion_protection": False, "storage_encrypted": False}),
    "AWS::Lambda::Function": ("lambda", {"memory_size": 128, "timeout": 3, "package_type": "Zip"}),
    "AWS::Serverless::Function": ("lambda", {"memory_size": 128, "timeout": 3, "package_type": "Zip"}),
    "AWS::DynamoDB::Table": ("dynamodb", {"billing_mode": "PROVISIONED", "table_class": "STANDARD", "deletion_protection_enabled": False}),
    "AWS::S3::Bucket": ("s3", {}), "AWS::EC2::NatGateway": ("nat_gateway", {"connectivity_type": "public"}), "AWS::EC2::EIP": ("public_ip", {}),
    "AWS::ElasticLoadBalancingV2::LoadBalancer": ("elb", {"type": "application", "scheme": "internet-facing"}),
}
NUMBERS = {"size", "size_gib", "iops", "throughput", "allocated_storage", "memory_size", "timeout", "backup_retention_period", "volume_size",
           "provisioned_throughput_read_capacity_units", "provisioned_throughput_write_capacity_units"}
SWITCHES = {"multi_az", "storage_encrypted", "publicly_accessible", "deletion_protection", "encrypted", "monitoring", "deletion_protection_enabled"}
# The two disk policies saved under a name before written policies had a spec of their own.
OLDER = {"gp2_rule": {"service": "ebs", "any_of": [[{"field": "volume_type", "op": "eq", "value": "gp2"}]]},
         "attachment_rule": {"service": "ebs", "any_of": [[{"field": "attached", "op": "eq", "value": "false"}]]}}
# Facts only a running resource has: a policy on one of these cannot be checked before deployment.
RUNNING = re.compile(r"_age_days$|^stopped_days$|^state$|_status$|^item_count$|_bytes$|^storage_gib$|_percent$|^code_size$")
SECRET = re.compile(r"password|secret|token|private_key|user_?data", re.I)  # never kept, even as a fact nobody reads
TOP = re.compile(r'^[ \t]*(resource|variable|locals|provider|module|data|output|terraform|check|moved|import|removed)\b([^\n{=]*)\{', re.M)  # a block at the top of a file
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
_NUMBER = re.compile(r"-?\d+(\.\d+)?(?![A-Za-z0-9_.])")
_WORD = re.compile(r"(true|false|null)(?![A-Za-z0-9_.-])")
_REF = re.compile(r"(var|local)\.([A-Za-z_][A-Za-z0-9_-]*)(?![A-Za-z0-9_.\[(-])")
_WHOLE = re.compile(r"\$\{\s*(var|local)\.([A-Za-z_][A-Za-z0-9_-]*)\s*\}")
_HEREDOC = re.compile(r"<<-?([A-Za-z_][A-Za-z0-9_]*)[^\n]*\n")


class _Unknown:
    """A value the code does not give as plain text: a reference, a function, a condition."""
    def __repr__(self):
        return "UNKNOWN"

    def __bool__(self):
        return False


UNKNOWN = _Unknown()


class Ref:
    """A variable, a local or a template parameter, filled in later."""
    __slots__ = ("kind", "name")

    def __init__(self, kind: str, name: str):
        self.kind, self.name = kind, name


class Merge:
    """merge(a, b): the maps laid over each other, when each one is known."""
    __slots__ = ("parts",)

    def __init__(self, parts: list):
        self.parts = parts


_NO_YAML = object()


class _TooBig(Exception):
    pass


class _Hcl:
    """Reads the attributes and nested blocks of one Terraform block. Expressions are not worked out: they are UNKNOWN."""

    def __init__(self, text: str, at: int = 0):
        self.t, self.i, self.n, self.lost = text, at, len(text), 0

    def _space(self, lines: bool = True) -> None:
        t = self.t
        while self.i < self.n:
            ch = t[self.i]
            if ch in " \t\r" or (lines and ch in "\n,"):
                self.i += 1
            elif ch == "#" or t.startswith("//", self.i):
                end = t.find("\n", self.i)
                self.i = self.n if end < 0 else end
            elif t.startswith("/*", self.i):
                end = t.find("*/", self.i)
                self.i = self.n if end < 0 else end + 2
            else:
                break

    def _string(self) -> tuple[str, bool]:
        """The quoted text that starts here, and whether it is plain: no ${...} or %{...} inside."""
        t, at, plain, out = self.t, self.i + 1, True, []
        while at < self.n and t[at] not in '"\n':
            if t[at] == "\\" and at + 1 < self.n:
                out.append({"n": "\n", "t": "\t"}.get(t[at + 1], t[at + 1]))
                at += 2
            elif t[at] in "$%" and t.startswith("{", at + 1):
                plain, depth, at = False, 1, at + 2
                while at < self.n and depth:  # the inside can hold quotes and braces of its own
                    if t[at] == '"':
                        at += 1
                        while at < self.n and t[at] not in '"\n':
                            at += 2 if t[at] == "\\" else 1
                    elif t[at] == "{":
                        depth += 1
                    elif t[at] == "}":
                        depth -= 1
                    at += 1
            else:
                out.append(t[at])
                at += 1
        self.i = min(at + 1, self.n)
        return "".join(out), plain

    def _rest(self) -> None:
        """Skip to the end of this expression: the line end, a comma, or a bracket it did not open."""
        t, depth = self.t, 0
        while self.i < self.n:
            ch = t[self.i]
            if ch == '"':
                self._string()
                continue
            if ch == "#" or t.startswith("//", self.i) or t.startswith("/*", self.i):
                before = self.i
                self._space(lines=False)
                if self.i == before:
                    self.i += 1
                continue
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                if depth == 0:
                    return
                depth -= 1
            elif ch in "\n," and depth == 0:
                return
            self.i += 1

    def _several(self, closing: str, depth: int) -> list:
        found = []
        while True:
            self._space()
            if self.i >= self.n:
                break
            if self.t[self.i] == closing:
                self.i += 1
                break
            at = self.i
            found.append(self.value(depth + 1))
            if self.i == at:  # always move on
                self.i += 1
        return found

    def value(self, depth: int = 0):
        self._space(lines=False)
        t = self.t
        if self.i >= self.n or depth > MAX_DEPTH:
            self._rest()
            return UNKNOWN
        ch = t[self.i]
        if ch == '"':
            start = self.i + 1
            text, plain = self._string()
            whole = None if plain else _WHOLE.fullmatch(t[start:self.i - 1])
            found = text if plain else Ref(whole[1], whole[2]) if whole else UNKNOWN
        elif ch == "{":
            self.i += 1
            before = self.lost
            attrs, blocks = self.body(depth + 1)
            found = attrs if self.lost == before and not blocks else UNKNOWN
        elif ch == "[":
            self.i += 1
            found = self._several("]", depth)
        elif t.startswith("<<", self.i):
            opened = _HEREDOC.match(t, self.i)
            closed = re.compile(rf"^[ \t]*{opened[1]}[ \t]*$", re.M).search(t, opened.end()) if opened else None
            self.i = closed.end() if closed else self.n
            return UNKNOWN
        elif _NUMBER.match(t, self.i):
            m = _NUMBER.match(t, self.i)
            self.i, found = m.end(), float(m[0]) if "." in m[0] else int(m[0])
        elif _WORD.match(t, self.i):
            m = _WORD.match(t, self.i)
            self.i, found = m.end(), {"true": True, "false": False, "null": None}[m[1]]
        elif _REF.match(t, self.i):
            m = _REF.match(t, self.i)
            self.i, found = m.end(), Ref(m[1], m[2])
        elif t.startswith("merge(", self.i):
            self.i += 6
            found = Merge(self._several(")", depth))
        else:
            self._rest()
            return UNKNOWN
        self._space(lines=False)
        if self.i < self.n and t[self.i] not in "\n,}])":  # more follows: an expression, which is not worked out
            self._rest()
            return UNKNOWN
        return found

    def body(self, depth: int = 0) -> tuple[dict, dict]:
        """(attributes, nested blocks by name) up to the closing brace."""
        attrs, blocks, t = {}, {}, self.t
        while True:
            self._space()
            if self.i >= self.n:
                break
            if t[self.i] == "}":
                self.i += 1
                break
            if t[self.i] == '"':
                key = self._string()[0]
            else:
                m = _IDENT.match(t, self.i)
                if not m:  # not something this reader knows: step over it
                    self.i += 1
                    self.lost += 1
                    continue
                key, self.i = m[0], m.end()
            self._space(lines=False)
            ch = t[self.i] if self.i < self.n else ""
            if ch in "=:" and not t.startswith("==", self.i):
                self.i += 1
                attrs[key] = self.value(depth + 1)
            elif ch and (ch in '{"' or _IDENT.match(t, self.i)):  # a block, perhaps with labels
                while self.i < self.n and t[self.i] not in "{\n":
                    if t[self.i] == '"':
                        self._string()
                    else:
                        self.i += 1
                if self.i < self.n and t[self.i] == "{" and depth < MAX_DEPTH:
                    self.i += 1
                    blocks.setdefault(key, []).append(self.body(depth + 1))
                else:
                    self.lost += 1
                    self._rest()
            else:
                self.lost += 1
                self._rest()
        return attrs, blocks


def _settle(value, scope: dict, used: set, budget: list, depth: int = 0):
    """A value with its variables, locals and parameters filled in. What cannot be worked out is UNKNOWN."""
    budget[0] -= 1
    if budget[0] < 0:
        raise _TooBig
    if depth > MAX_DEPTH:
        return UNKNOWN
    if isinstance(value, Ref):
        found = scope.get(value.kind, {}).get(value.name, UNKNOWN)
        found = _settle(found, scope, used, budget, depth + 1)
        if value.kind != "local" and found is not UNKNOWN:
            used.add(value.name)
        return found
    if isinstance(value, Merge):
        out = {}
        for part in value.parts:
            part = _settle(part, scope, used, budget, depth + 1)
            if not isinstance(part, dict):
                return UNKNOWN
            out.update(part)
        return out
    if isinstance(value, dict):
        if len(value) == 1:  # CloudFormation's long form: {"Ref": "X"}, {"Fn::Sub": "..."}
            (key, inner), = value.items()
            if key == "Ref" and isinstance(inner, str):
                return _settle(Ref("param", inner), scope, used, budget, depth + 1)
            if isinstance(key, str) and key.startswith("Fn::"):
                return inner if key == "Fn::Sub" and isinstance(inner, str) and "${" not in inner else UNKNOWN
        return {k: _settle(v, scope, used, budget, depth + 1) for k, v in value.items() if isinstance(k, str)}
    if isinstance(value, list):
        return [_settle(v, scope, used, budget, depth + 1) for v in value]
    if value is None or value is UNKNOWN or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)  # a date in a template


def _plain(value) -> bool:
    return isinstance(value, (bool, int, float, str))


def _counts(value) -> bool:
    """Whether a value is one a fact is made from: plain, or a short list or map of plain values."""
    if isinstance(value, dict):
        return bool(value) and all(_plain(v) for v in value.values())
    if isinstance(value, list):
        return bool(value) and all(_plain(v) for v in value)
    return _plain(value)


def _tags(row: dict, *maps) -> None:
    """tag_<key> facts. tags_read says the code gives every tag as plain text, so a tag that is not there is known to be missing."""
    known = True
    for tags in maps:
        if tags is None:
            continue
        if not isinstance(tags, dict):
            known = False
            continue
        for key, value in tags.items():
            if _plain(value):
                row["tag_" + policy_facts.snake(str(key))] = str(value)
            else:
                known = False
    row["tags_read"] = known


def _family(row: dict, size) -> None:
    size = str(size or "").removeprefix("db.")
    if "." in size:
        row["instance_family"], row["instance_size"] = size.split(".", 1)


def _disk(base: dict, owner: str, which: str, found: dict) -> dict:
    """A disk declared inside a server: it is created and deleted with it."""
    row = {**base, "service": "ebs", "resource_id": f"{owner} {which}", "attached": True}
    for name, fact in (("volume_type", "volume_type"), ("volume_size", "size_gib"), ("volume_size", "size"), ("iops", "iops"), ("throughput", "throughput"), ("encrypted", "encrypted")):
        if _plain(found.get(name)):
            row[fact] = found[name]
    return row


def _coerce(row: dict) -> None:
    for name in NUMBERS & set(row):
        if isinstance(row[name], str) and re.fullmatch(r"\d{1,9}", row[name]):
            row[name] = int(row[name])
    for name in SWITCHES & set(row):
        if isinstance(row[name], str) and row[name].lower() in ("true", "false"):
            row[name] = row[name].lower() == "true"


def terraform(files: dict[str, str]) -> tuple[list[dict], list[str]]:
    """One row of facts per resource of a known kind in the .tf files, and what could not be read."""
    folders: dict[str, dict] = {}
    for path in sorted(files)[:MAX_FILES]:
        text = files[path]
        if not path.endswith(".tf") or not isinstance(text, str) or len(text) > MAX_FILE_CHARS:
            continue
        folder = folders.setdefault(path.rsplit("/", 1)[0] if "/" in path else "", {"blocks": [], "var": {}, "local": {}, "providers": [], "modules": 0, "google": {}})
        end = 0
        for m in TOP.finditer(text):
            if m.start() < end:  # inside another block: a script or a nested block, not a block of its own
                continue
            reader = _Hcl(text, m.end())
            attrs, blocks = reader.body()
            end, labels = reader.i, re.findall(r'"([^"]*)"', m[2])
            if m[1] == "resource" and len(labels) == 2 and re.fullmatch(r"[a-z0-9_]+", labels[0]) and re.fullmatch(r"[A-Za-z0-9_-]+", labels[1]):
                folder["blocks"].append((labels[0], labels[1], attrs, blocks, path, text.count("\n", 0, m.start()) + 1, text[m.end():end]))
            elif m[1] == "variable" and len(labels) == 1 and "default" in attrs:
                folder["var"][labels[0]] = attrs["default"]
            elif m[1] == "locals":
                folder["local"].update(attrs)
            elif m[1] == "provider" and labels == ["aws"]:
                folder["providers"].append((attrs, blocks))
            elif m[1] == "provider" and labels == ["google"] and "alias" not in attrs:
                folder["google"] = attrs
            elif m[1] == "module":
                folder["modules"] += 1
    rows, notes, modules = [], [], 0
    for name, folder in folders.items():
        scope, modules = {"var": folder["var"], "local": folder["local"]}, modules + folder["modules"]
        try:
            rows += _terraform_folder(folder, scope)
        except _TooBig:
            notes.append(f"The Terraform in {name or 'the top folder'} is too large to read in one go.")
    if modules:
        notes.append(f"{modules} Terraform module{'s are' if modules != 1 else ' is'} not read: what a module creates is not in these files.")
    return rows[:MAX_ROWS], notes


def _terraform_folder(folder: dict, scope: dict) -> list[dict]:
    budget, rows = [MAX_NODES], []
    region, default_tags = None, None
    for attrs, blocks in folder["providers"]:
        if "alias" in attrs:
            continue
        found = _settle(attrs.get("region"), scope, set(), budget)
        region = found if isinstance(found, str) and code_prices.REGION.fullmatch(found) else region
        for inner, _ in blocks.get("default_tags", []):
            default_tags = _settle(inner.get("tags", UNKNOWN), scope, set(), budget)
    mentions = [(kind, set(re.findall(r"(?<![A-Za-z0-9_.\"])((?:aws|azurerm|google)_[a-z0-9_]+\.[A-Za-z0-9_-]+)", raw)), attrs, blocks) for kind, _, attrs, blocks, _, _, raw in folder["blocks"]]

    def mentioned_by(me: str, kinds=None):
        return [(attrs, blocks) for kind, names, attrs, blocks in mentions if me in names and (kinds is None or kind in kinds)]

    for kind, name, attrs, blocks, path, line, _ in folder["blocks"]:
        if kind in AZURERM:
            rows += _azurerm(kind, name, attrs, blocks, path, line, scope, budget, mentioned_by)
            continue
        if kind in GOOGLE:
            rows += _google(kind, name, attrs, blocks, path, line, scope, budget, mentioned_by, folder.get("google") or {})
            continue
        if kind not in TERRAFORM:
            continue
        service, renames, defaults = TERRAFORM[kind]
        used, known = set(), {}
        for key, value in attrs.items():
            mine: set = set()
            known[key] = _settle(value, scope, mine, budget)
            if _counts(known[key]):  # a variable's default that became a fact is named; one buried in a script or a policy is not
                used |= mine
        count = known.get("count", 1)
        if count == 0 and "count" in attrs:
            continue
        me = f"{kind}.{name}"
        base = {"account": None, "file": path, "line": line, "source": "Terraform", "quantity": count if isinstance(count, int) and not isinstance(count, bool) and 0 < count <= 1000 else 1}
        if region:
            base["region"] = region
        if "for_each" in attrs or ("count" in attrs and not isinstance(count, int)):
            base["many"] = True  # how many of it there will be is not in the files
        row = {**base, "service": service, "resource_id": me}
        for key, value in known.items():
            if key in ("count", "for_each", "tags", "tags_all", "provider", "depends_on", "lifecycle") or SECRET.search(key):
                continue
            if _plain(value):
                row[key] = value
            elif isinstance(value, list) and value:
                row[key + "_count"] = len(value)
                if len(value) == 1 and isinstance(value[0], str):
                    row[key] = value[0]
        for old, new in renames.items():
            if old in row:
                row[new] = row[old]
        for key, value in defaults.items():
            if key not in row and not any(old in attrs for old, new in renames.items() if new == key) and key not in attrs:
                row[key] = value
        _tags(row, default_tags, known.get("tags"))
        inner = lambda block: {k: _settle(v, scope, used, budget) for k, v in block[0].items()}
        if service == "ec2":
            _family(row, row.get("instance_type"))
            if "monitoring" not in attrs or isinstance(known.get("monitoring"), bool):
                row["monitoring_state"] = "enabled" if known.get("monitoring") else "disabled"
            for which in ("root_block_device", "ebs_block_device"):
                for n, block in enumerate(blocks.get(which, []), 1):
                    rows.append(_disk({**base, "tags_read": False}, me, "root disk" if which == "root_block_device" else f"extra disk {n}", inner(block)))
        elif service == "ebs":
            if mentioned_by(me, {"aws_volume_attachment"}):
                row["attached"] = True
        elif service == "rds":
            _family(row, row.get("db_instance_class"))
        elif service == "lambda":
            if "architectures" not in attrs:
                row["architecture"] = "x86_64"
            elif isinstance(row.get("architectures"), str):
                row["architecture"] = row["architectures"]
        elif service == "dynamodb":
            recovery = [inner(b).get("enabled") for b in blocks.get("point_in_time_recovery", [])]
            if not recovery or isinstance(recovery[0], bool):
                row["point_in_time_recovery"] = "Enabled" if recovery and recovery[0] else "Disabled"
        elif service == "s3":
            status = [inner(v).get("status", UNKNOWN) for _, more in mentioned_by(me, {"aws_s3_bucket_versioning"}) for v in more.get("versioning_configuration", [])]
            old = [inner(b).get("enabled") for b in blocks.get("versioning", [])]
            if status:
                if isinstance(status[0], str):
                    row["versioning"] = status[0] if status[0] in ("Enabled", "Suspended") else "Off"
            elif not old or isinstance(old[0], bool):
                row["versioning"] = "Enabled" if old and old[0] else "Off"
            row["lifecycle_rule_count"] = sum(len(more.get("rule", [])) for _, more in mentioned_by(me, {"aws_s3_bucket_lifecycle_configuration"})) + len(blocks.get("lifecycle_rule", []))
        elif service == "public_ip":
            if "instance" in attrs or "network_interface" in attrs or mentioned_by(me):
                row["associated"] = True
        elif service == "elb":
            if "internal" not in attrs or isinstance(known.get("internal"), bool):
                row["scheme"] = "internal" if known.get("internal") else "internet-facing"
        if used:
            row["assumed"] = sorted(used)
        rows.append(row)
    return rows


def _azurerm(kind, name, attrs, blocks, path, line, scope, budget, mentioned_by) -> list[dict]:
    """One azurerm resource as the facts Azure would give it (azure_facts), so the Azure workspace's policies check it."""
    service, renames, defaults = AZURERM[kind]
    used, known = set(), {}
    for key, value in attrs.items():
        mine: set = set()
        known[key] = _settle(value, scope, mine, budget)
        if _counts(known[key]):
            used |= mine
    count = known.get("count", 1)
    if count == 0 and "count" in attrs:
        return []
    me = f"{kind}.{name}"
    row = {"account": None, "file": path, "line": line, "source": "Terraform", "cloud": "azure", "service": service, "resource_id": me, "tags_read": True,
           "quantity": count if isinstance(count, int) and not isinstance(count, bool) and 0 < count <= 1000 else 1}
    if "for_each" in attrs or ("count" in attrs and not isinstance(count, int)):
        row["many"] = True
    location = known.get("location")
    if isinstance(location, str) and re.fullmatch(r"[A-Za-z0-9 ]{2,40}", location):
        row["region"] = row["location"] = location.replace(" ", "").lower()
    if isinstance(known.get("resource_group_name"), str):
        row["resource_group"] = known["resource_group_name"]
    for key, value in known.items():
        if key in ("count", "for_each", "tags", "provider", "depends_on", "lifecycle", "location", "resource_group_name") or SECRET.search(key):
            continue
        if _plain(value):
            row[key] = value
        elif isinstance(value, list) and value:
            row[key + "_count"] = len(value)
    for old, new in renames.items():
        if old in row:
            row[new] = row.pop(old) if old != new else row[old]
    for key, value in defaults.items():
        if key not in row and not any(old in attrs for old, new in renames.items() if new == key) and key not in attrs:
            row[key] = value
    tags = known.get("tags")
    if isinstance(tags, dict):
        for key, value in tags.items():
            if _plain(value):
                row["tag_" + re.sub(r"[^a-z0-9]+", "_", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(key)).lower()).strip("_")] = str(value)
        row["tag_count"] = len(tags)
    elif "tags" in attrs:
        row["tags_read"] = False  # tags from a variable or a function: not known
    inner = lambda block: {k: _settle(v, scope, used, budget) for k, v in block[0].items()}  # noqa: E731
    if service == "virtual_machine":
        for disk in blocks.get("os_disk", []) + blocks.get("storage_os_disk", []):
            found = inner(disk).get("storage_account_type") or inner(disk).get("managed_disk_type")
            if isinstance(found, str):
                row["storage_profile_os_disk_managed_disk_storage_account_type"] = found
        if kind == "azurerm_virtual_machine":
            row.setdefault("os_type", "Windows" if blocks.get("os_profile_windows_config") else "Linux" if blocks.get("os_profile_linux_config") else None)
            if row["os_type"] is None:
                row.pop("os_type")
    elif service == "storage_account":
        tier, copies = known.get("account_tier"), known.get("account_replication_type")
        if isinstance(tier, str) and isinstance(copies, str):
            row["sku_name"] = f"{tier}_{copies}"
        row["has_lifecycle_policy"] = bool(mentioned_by(me, {"azurerm_storage_management_policy"}))
    elif service == "disk":
        row["attached"] = bool(mentioned_by(me, {"azurerm_virtual_machine_data_disk_attachment"})) or None
        if row["attached"] is None:
            row.pop("attached")
    elif service == "public_ip":
        if mentioned_by(me):
            row["associated"] = True
    elif service == "aks_cluster":
        for pool in blocks.get("default_node_pool", []):
            size = inner(pool).get("vm_size")
            if isinstance(size, str):
                row["vm_size"] = size
    if used:
        row["assumed"] = sorted(used)
    return [row]


def _google(kind, name, attrs, blocks, path, line, scope, budget, mentioned_by, provider) -> list[dict]:
    """One google resource as the facts Google's resource list would give it (gcp_policy.facts), so the Google Cloud workspace's policies check it."""
    service, renames, defaults = GOOGLE[kind]
    used, known = set(), {}
    for key, value in attrs.items():
        mine: set = set()
        known[key] = _settle(value, scope, mine, budget)
        if _counts(known[key]):
            used |= mine
    count = known.get("count", 1)
    if count == 0 and "count" in attrs:
        return []
    me = f"{kind}.{name}"
    row = {"account": None, "file": path, "line": line, "source": "Terraform", "cloud": "gcp", "service": service, "resource_id": me, "tags_read": True,
           "quantity": count if isinstance(count, int) and not isinstance(count, bool) and 0 < count <= 1000 else 1}
    if "for_each" in attrs or ("count" in attrs and not isinstance(count, int)):
        row["many"] = True
    settle = lambda v: _settle(v, scope, set(), budget)  # noqa: E731
    zone, region = known.get("zone"), known.get("region")
    if not isinstance(zone, str) and not isinstance(region, str) and service in ("compute_instance", "compute_disk"):
        zone = settle(provider.get("zone")) if "zone" in provider else None
    if not isinstance(region, str) and not isinstance(zone, str) and "region" in provider:
        region = settle(provider.get("region"))
    if isinstance(zone, str) and re.fullmatch(r"[a-z]+-[a-z]+\d{1,2}-[a-z]", zone):
        row["location"], row["region"] = zone, zone.rsplit("-", 1)[0]
    elif isinstance(region, str) and re.fullmatch(r"[a-z]+-[a-z]+\d{1,2}", region):
        row["location"] = row["region"] = region
    elif isinstance(known.get("location"), str) and re.fullmatch(r"[A-Za-z0-9-]{2,40}", known["location"]):
        row["location"] = known["location"].lower()
    elif kind == "google_compute_global_address":
        row["location"] = "global"
    for key, value in known.items():
        if key in ("count", "for_each", "labels", "provider", "depends_on", "lifecycle", "zone", "region", "location", "project") or SECRET.search(key):
            continue
        if _plain(value):
            row[key] = value
        elif isinstance(value, list) and value:
            row[key + "_count"] = len(value)
    for old, new in renames.items():
        if old in row:
            row[new] = row.pop(old)
    if isinstance(row.get("size_gb"), (int, float)) and not isinstance(row["size_gb"], bool):
        row["size_gb"] = str(int(row["size_gb"]))  # the resource list gives sizes as text
    for key, value in defaults.items():
        if key not in row and not any(old in attrs for old, new in renames.items() if new == key) and key not in attrs:
            row[key] = value
    labels = known.get("labels")
    if isinstance(labels, dict):
        lower = {}
        for key, value in labels.items():
            if _plain(value):
                row["tag_" + re.sub(r"[^a-z0-9]+", "_", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(key)).lower()).strip("_")[:64]] = str(value)
                lower[str(key).lower()] = str(value)
        row["label_count"] = len(labels)
        owner = next((lower[k] for k in ("owner", "createdby", "created_by", "team", "contact") if lower.get(k)), "")
        row.update(owner=owner, has_owner=bool(owner))
    elif "labels" in attrs:
        row["tags_read"] = False  # labels from a variable or a function: not known
    else:
        row.update(label_count=0, owner="", has_owner=False)
    inner = lambda block: {k: _settle(v, scope, used, budget) for k, v in block[0].items()}  # noqa: E731
    if service == "compute_instance":
        for disk in blocks.get("boot_disk", []):
            for params in disk[1].get("initialize_params", []):
                found = inner(params)
                if isinstance(found.get("type"), str):
                    row["boot_disk_type"] = found["type"]
                if isinstance(found.get("size"), int):
                    row["boot_disk_gb"] = found["size"]
        for policy in blocks.get("scheduling", []):
            found = inner(policy)
            if isinstance(found.get("provisioning_model"), str):
                row["provisioning_model"] = found["provisioning_model"]
            if isinstance(found.get("preemptible"), bool):
                row["preemptible"] = found["preemptible"]
        row["has_external_ip"] = any(n[1].get("access_config") for n in blocks.get("network_interface", []))
        if known.get("desired_status") == "TERMINATED":
            row["state"] = "TERMINATED"
    elif service == "compute_disk":
        attached = mentioned_by(me, {"google_compute_attached_disk", "google_compute_instance"})
        row["attached"] = bool(attached)
    elif service == "compute_address":
        row["status"] = "IN_USE" if mentioned_by(me) else "RESERVED"
    elif service == "storage_bucket":
        row["has_lifecycle_policy"] = bool(blocks.get("lifecycle_rule"))
    if used:
        row["assumed"] = sorted(used)
    return [row]


def _template(text: str):
    """A CloudFormation template as plain data, or None. The short forms (!Ref, !Sub, !If) are kept as what they are, not worked out."""
    try:
        if text.lstrip().startswith("{"):
            return json.loads(text)
        try:
            import yaml
        except ImportError:
            return _NO_YAML

        class Loader(yaml.SafeLoader):
            pass

        def short(loader, suffix, node):
            if isinstance(node, yaml.ScalarNode):
                if suffix == "Ref":
                    return Ref("param", node.value)
                if suffix == "Sub" and "${" not in node.value:
                    return node.value
            return UNKNOWN

        Loader.add_multi_constructor("!", short)
        return yaml.load(text, Loader=Loader)  # noqa: S506 - a SafeLoader with the CloudFormation tags added
    except Exception:  # noqa: BLE001 - a file that is not a readable template is not a template
        return None


def cloudformation(files: dict[str, str], now: datetime | None = None) -> tuple[list[dict], list[str]]:
    """One row of facts per resource of a known kind in the CloudFormation (and SAM) templates."""
    now, rows, notes = now or datetime.now(timezone.utc), [], []
    for path in sorted(files)[:MAX_FILES]:
        text = files[path]
        if not path.endswith((".yaml", ".yml", ".json", ".template")) or not isinstance(text, str) or len(text) > MAX_FILE_CHARS or "AWS::" not in text or "Resources" not in text:
            continue
        doc = _template(text)
        if doc is _NO_YAML:
            notes.append("CloudFormation templates written in YAML are not read here: the YAML reader is not installed.")
            break
        resources = doc.get("Resources") if isinstance(doc, dict) else None
        if not isinstance(resources, dict):
            continue
        parameters = doc.get("Parameters") if isinstance(doc.get("Parameters"), dict) else {}
        scope = {"param": {name: p["Default"] for name, p in parameters.items() if isinstance(p, dict) and _plain(p.get("Default")) and not str(p.get("Type", "")).startswith("AWS::")}}  # a default that is a lookup path is not a value
        shared = doc.get("Globals", {}).get("Function", {}) if isinstance(doc.get("Globals"), dict) else {}
        logicals = [name for name, r in resources.items() if isinstance(name, str) and isinstance(r, dict)]
        try:
            pairs = references(text if not text.lstrip().startswith("{") else doc, logicals)
        except Exception:  # noqa: BLE001 - without the references, what uses what is simply not known
            pairs = []
        used_by = {b: {a for a, other in pairs if other == b} for _, b in pairs}
        start = max(text.find("Resources"), 0)
        budget = [MAX_NODES]
        try:
            for logical in logicals:
                resource = resources[logical]
                kind, defaults = CLOUDFORMATION.get(resource.get("Type") if isinstance(resource.get("Type"), str) else "", (None, None))
                if not kind:
                    continue
                used: set = set()
                given = resource.get("Properties") if isinstance(resource.get("Properties"), dict) else {}
                if resource["Type"] == "AWS::Serverless::Function" and isinstance(shared, dict):
                    given = {**shared, **given}
                props = {}
                for key, value in given.items():
                    mine: set = set()
                    props[key] = _settle(value, scope, mine, budget)
                    if _counts(props[key]) or key == "Tags":
                        used |= mine
                found = re.compile(rf"^[ \t]+[\"']?{re.escape(logical)}[\"']?[ \t]*:", re.M).search(text, start)
                base = {"account": None, "file": path, "line": text.count("\n", 0, found.start()) + 1 if found else 1, "source": "CloudFormation", "quantity": 1}
                if "Condition" in resource:
                    base["conditional"] = True
                tags = as_map = props.get("Tags")  # a list of Key and Value, or for SAM a map
                if isinstance(tags, list):
                    as_map = {t["Key"]: t.get("Value", UNKNOWN) for t in tags if isinstance(t, dict) and isinstance(t.get("Key"), str)}
                    if len(as_map) != len(tags):  # an entry that is not plain: the tags are not all known
                        as_map = UNKNOWN
                clean = {k: v for k, v in props.items() if k != "Tags" and v is not UNKNOWN and v is not None and not SECRET.search(k)}
                clean = {k: ({i: j for i, j in v.items() if j is not UNKNOWN and j is not None} if isinstance(v, dict) else v) for k, v in clean.items()}
                row = {**base, **policy_facts.flatten(clean, now), "service": kind, "resource_id": logical}
                _coerce(row)
                _tags(row, as_map)
                asked = {policy_facts.snake(k) for k in given}
                for key, value in defaults.items():
                    if key not in asked:
                        row.setdefault(key, value)
                if kind == "ec2":
                    _family(row, row.get("instance_type"))
                    if "monitoring" not in asked or isinstance(row.get("monitoring"), bool):
                        row["monitoring_state"] = "enabled" if row.get("monitoring") else "disabled"
                    for n, device in enumerate(props.get("BlockDeviceMappings") if isinstance(props.get("BlockDeviceMappings"), list) else [], 1):
                        disk = device.get("Ebs") if isinstance(device, dict) else None
                        if isinstance(disk, dict):
                            extra = _disk({**base, "tags_read": False}, logical, f"disk {n}", {policy_facts.snake(k): v for k, v in disk.items()})
                            _coerce(extra)
                            rows.append(extra)
                elif kind == "ebs":
                    if "size" in row:
                        row["size_gib"] = row["size"]
                    if any(resources[a].get("Type") == "AWS::EC2::VolumeAttachment" for a in used_by.get(logical, ())):
                        row["attached"] = True
                elif kind == "rds":
                    _family(row, row.get("db_instance_class"))
                elif kind == "lambda":
                    if "architectures" not in asked:
                        row["architecture"] = "x86_64"
                    elif isinstance(row.get("architectures"), str):
                        row["architecture"] = row["architectures"]
                elif kind == "dynamodb":
                    on = row.get("point_in_time_recovery_specification_point_in_time_recovery_enabled")
                    if "point_in_time_recovery_specification" not in asked or isinstance(on, bool):
                        row["point_in_time_recovery"] = "Enabled" if on else "Disabled"
                elif kind == "s3":
                    status = row.get("versioning_configuration_status")
                    if "versioning_configuration" not in asked or isinstance(status, str):
                        row["versioning"] = status if status in ("Enabled", "Suspended") else "Off"
                    rules = (props.get("LifecycleConfiguration") or {}).get("Rules") if isinstance(props.get("LifecycleConfiguration"), dict) else []
                    if isinstance(rules, list):
                        row["lifecycle_rule_count"] = len(rules)
                elif kind == "public_ip":
                    if "instance_id" in asked or used_by.get(logical):
                        row["associated"] = True
                if used:
                    row["assumed"] = sorted(used)
                rows.append(row)
        except _TooBig:
            notes.append(f"{path} is too large to read in one go.")
    return rows[:MAX_ROWS], notes


def read(files: dict[str, str], now: datetime | None = None) -> tuple[list[dict], list[str]]:
    found, notes = terraform(files)
    more, extra = cloudformation(files, now)
    return (found + more)[:MAX_ROWS], notes + extra


def _parts(row: dict, home: str):
    """What makes up the monthly price of one resource: ([(ask, how many units a month)], what is left out). None: billed by use."""
    kind, region = row["service"], row.get("region") or home
    hours = code_prices.HOURS_PER_MONTH
    if row.get("cloud") == "azure":  # first: Azure shares some kind names with AWS (public_ip, nat_gateway)
        return _azure_parts(row, hours)
    if row.get("cloud") == "gcp":
        return _gcp_parts(row, hours)
    number = lambda value: value if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None
    if kind == "ec2" and isinstance(row.get("instance_type"), str):
        return [({"what": "ec2", "region": region, "size": row["instance_type"]}, hours)], "Linux, on demand; disks and data transfer are extra"
    if kind == "ebs" and row.get("volume_type") in code_prices.DISKS and number(row.get("size_gib")):
        return [({"what": "ebs", "region": region, "size": row["volume_type"]}, row["size_gib"])], "storage only"
    if kind == "rds" and isinstance(row.get("db_instance_class"), str) and row.get("engine") in code_prices.ENGINES and isinstance(row.get("multi_az"), bool):
        parts = [({"what": "rds", "region": region, "size": row["db_instance_class"], "engine": row["engine"], "multi_az": row["multi_az"]}, hours)]
        if row.get("storage_type") in code_prices.DB_DISKS and number(row.get("allocated_storage")):
            return parts + [({"what": "rds_storage", "region": region, "size": row["storage_type"], "multi_az": row["multi_az"]}, row["allocated_storage"])], "backups are extra"
        return parts, "the server only; storage and backups are extra"
    if kind == "nat_gateway":
        return [({"what": "nat", "region": region}, hours)], "plus a charge per GB that passes through"
    if kind == "public_ip":
        return [({"what": "ip", "region": region}, hours)], ""
    if kind == "elb" and row.get("type") in ("application", "network"):
        return [({"what": "alb" if row["type"] == "application" else "nlb", "region": region}, hours)], "plus a charge for the traffic"
    if kind == "dynamodb" and row.get("billing_mode") == "PROVISIONED":
        read_units, write_units = number(row.get("provisioned_throughput_read_capacity_units")), number(row.get("provisioned_throughput_write_capacity_units"))
        if read_units is not None and write_units is not None:
            return [({"what": "ddb_read", "region": region}, read_units * hours), ({"what": "ddb_write", "region": region}, write_units * hours)], "capacity only; storage is extra"
    if kind in ("lambda", "s3") or (kind == "dynamodb" and row.get("billing_mode") == "PAY_PER_REQUEST"):
        return None
    return [], ""


def _azure_parts(row: dict, hours: int):
    """An Azure resource's monthly list price in US dollars, from the Azure retail price list (azure_prices)."""
    from ..query import azure_prices
    kind, region = row["service"], row.get("region")
    if not region:
        return [], ""
    if kind == "virtual_machine" and isinstance(row.get("vm_size"), str):
        return [({"what": "azure_vm", "region": region, "size": row["vm_size"], "os": "windows" if row.get("os_type") == "Windows" else "linux"}, hours)], "pay-as-you-go; disks are extra"
    if kind == "disk" and isinstance(row.get("sku_name"), str) and isinstance(row.get("disk_size_gb"), int):
        tier = azure_prices.disk_tier(row["sku_name"], row["disk_size_gb"])
        return ([({"what": "azure_disk", "region": region, "size": tier}, 1)], "the disk tier for its size") if tier else ([], "")
    if kind == "app_service_plan" and isinstance(row.get("sku_name"), str):
        count = row.get("sku_capacity") if isinstance(row.get("sku_capacity"), int) and row["sku_capacity"] > 0 else 1
        return [({"what": "azure_plan", "region": region, "size": row["sku_name"], "os": str(row.get("os_type") or "Linux").lower()}, hours * count)], ""
    if kind == "public_ip":
        return [({"what": "azure_ip", "region": region, "size": str(row.get("sku_name") or "Standard")}, hours)], ""
    if kind == "container_registry" and isinstance(row.get("sku_name"), str):
        return [({"what": "azure_registry", "region": region, "size": row["sku_name"]}, hours / 24)], "storage above the included amount is extra"
    if kind in ("storage_account", "function_app", "key_vault", "log_analytics_workspace", "cosmos_db", "snapshot"):
        return None
    return [], ""


def _gcp_parts(row: dict, hours: int):
    """A Google Cloud resource's monthly list price in US dollars, from Google's public price catalogue (gcp_prices)."""
    kind, region = row["service"], row.get("region")
    if not region:
        return [], ""
    number = lambda v: int(v) if isinstance(v, int) and not isinstance(v, bool) and v > 0 else int(v) if isinstance(v, str) and v.isdigit() and int(v) > 0 else None  # noqa: E731
    if kind == "compute_instance" and isinstance(row.get("machine_type"), str):
        if row.get("state") == "TERMINATED":
            parts, note = [], "stopped: only its disks are billed"
        elif row.get("preemptible") is True or str(row.get("provisioning_model") or "").upper() == "SPOT":
            return [], ""  # Spot prices change: not priced
        else:
            parts, note = [({"what": "gcp_vm", "region": region, "size": row["machine_type"]}, hours)], "on demand, before sustained use and committed use discounts"
        boot = row.get("boot_disk_gb") or 10
        parts.append(({"what": "gcp_disk", "region": region, "size": str(row.get("boot_disk_type") or "pd-standard")}, boot))
        return parts, note + "; the boot disk is included"
    if kind == "compute_disk" and number(row.get("size_gb")):
        return [({"what": "gcp_disk", "region": region, "size": str(row.get("disk_type") or "pd-standard")}, number(row["size_gb"]))], "storage only"
    if kind == "compute_address" and str(row.get("address_type") or "EXTERNAL").upper() == "EXTERNAL":
        return [({"what": "gcp_ip", "region": region}, hours)], "the price of an address that is not in use; in use it may cost less"
    if kind in ("storage_bucket", "run_service", "cloudfunctions_function", "compute_snapshot"):
        return None
    return [], ""


def _key(ask: dict) -> tuple:
    return tuple(sorted(ask.items()))


def asks(rows: list[dict], home: str) -> list[dict]:
    """Every price the rows need, each once. Empty when no Region is known to price in."""
    if not code_prices.REGION.fullmatch(home or ""):
        home = ""
    wanted: dict[tuple, dict] = {}
    for row in rows:
        if not (row.get("region") or home):
            continue
        parts = _parts(row, home)
        for ask, _ in (parts[0] if parts else []):
            wanted.setdefault(_key(ask), ask)
        if row["service"] == "ebs" and row.get("volume_type") == "gp2":  # for the suggestion: the same disk as gp3
            ask = {"what": "ebs", "region": row.get("region") or home, "size": "gp3"}
            wanted.setdefault(_key(ask), ask)
    return list(wanted.values())[:code_prices.MAX_ASKS]


def _nanos(usd: Decimal) -> int:
    return int((usd * 10**9).to_integral_value(ROUND_HALF_EVEN))


def evaluate(rows: list[dict], rules: list[dict], prices: dict | None, home: str, money) -> dict:
    """Each resource in the code with what the saved policies decide and what it would cost a month at list price.

    rules: [{"key", "text", "spec"}]. prices: {ask as sorted items: unit price as decimal text or None}, or None when prices could not be asked.
    """
    home = home if code_prices.REGION.fullmatch(home or "") else ""
    policies, out, total, unpriced, by_use = [], [], 0, 0, 0
    for rule in rules:
        spec = rule["spec"]
        fields = sorted({a[k] for group in spec["any_of"] for a in group for k in ("field", "other_field") if k in a})
        azure, google = rule["key"].startswith("az1:"), rule["key"].startswith("gcp1:")
        later = [f for f in fields if (AZURE_RUNNING.search(f) if azure else GOOGLE_RUNNING.search(f) if google else RUNNING.search(f) or policy_usage.wanted(spec["service"], [f]))]
        policies.append({"key": rule["key"], "text": rule["text"], "kind": spec["service"], "fields": fields, "later": bool(later), "breaches": 0, "passes": 0, "unknown": 0})
    for row in rows:
        kind, breaches, unknown, later, passed = row["service"], [], [], [], 0
        for rule, policy in zip(rules, policies):
            azure_rule, google_rule = rule["key"].startswith("az1:"), rule["key"].startswith("gcp1:")
            if (("azure" if azure_rule else "gcp" if google_rule else "aws") != row.get("cloud", "aws")):
                continue  # a policy checks only code for its own cloud
            if policy["kind"] != kind and not ((azure_rule or google_rule) and policy["kind"] == "any_resource"):
                continue
            outcome = policy_language.matches(row, rule["spec"])
            if outcome is True:
                breaches.append({"key": rule["key"], "text": rule["text"]})
                policy["breaches"] += 1
            elif outcome is False:
                passed += 1
                policy["passes"] += 1
            elif policy["later"]:  # about usage, age or state: decided once the resource runs, so it says nothing about the code
                later.append({"key": rule["key"], "text": rule["text"]})
                policy["unknown"] += 1
            else:
                unknown.append({"key": rule["key"], "text": rule["text"], "missing": [f for f in policy["fields"] if row.get(f) is None and not f.startswith("tag_")][:6]})
                policy["unknown"] += 1
        item = {"id": row["resource_id"], "kind": kind, "cloud": row.get("cloud", "aws"), "what": WHAT.get(kind, kind), "file": row["file"], "line": row["line"], "source": row["source"],
                "quantity": row["quantity"], "many": bool(row.get("many")), "conditional": bool(row.get("conditional")), "assumed": row.get("assumed", []),
                "outcome": "breach" if breaches else "unknown" if unknown else "pass" if passed else "no_policy",
                "breaches": breaches, "unknown": unknown, "later": later, "passed": passed, "monthly_nanos": None, "monthly_display": None, "price_note": "", "suggestion": None}
        parts = _parts(row, home)
        region = row.get("region") or home
        if parts is None:
            item["price_note"], by_use = "depends on usage", by_use + 1
        elif not parts[0] or prices is None or not region:
            item["price_note"], unpriced = "not priced", unpriced + 1
        else:
            found = [prices.get(_key(ask)) for ask, _ in parts[0]]
            if any(p is None for p in found):
                item["price_note"], unpriced = "not priced", unpriced + 1
            else:
                nanos = _nanos(sum(Decimal(p) * Decimal(str(units)) for p, (_, units) in zip(found, parts[0])) * row["quantity"])
                item.update(monthly_nanos=nanos, monthly_display=money(nanos),
                            price_note="; ".join(filter(None, [parts[1], "" if row.get("region") else f"priced for {home}: the code names no Region"])))
                total += nanos
                if kind == "ebs" and row.get("volume_type") == "gp2":
                    other = prices.get(_key({"what": "ebs", "region": region, "size": "gp3"}))
                    less = _nanos((Decimal(found[0]) - Decimal(other)) * Decimal(str(row["size_gib"])) * row["quantity"]) if other is not None else 0
                    if less > 0:
                        item["suggestion"] = f"gp3 at the same size is about {money(less)} a month less."
        out.append(item)
    order = {"breach": 0, "unknown": 1, "pass": 2, "no_policy": 3}
    out.sort(key=lambda i: (order[i["outcome"]], i["file"], i["line"]))
    return {"resources": out, "policies": [p for p in policies if p["breaches"] or p["passes"] or p["unknown"]],
            "totals": {"resources": len(out), "breaching": sum(i["outcome"] == "breach" for i in out), "breaches": sum(len(i["breaches"]) for i in out),
                       "unknown": sum(i["outcome"] == "unknown" for i in out), "passing": sum(i["outcome"] == "pass" for i in out),
                       "no_policy": sum(i["outcome"] == "no_policy" for i in out), "later": sum(bool(i["later"]) for i in out), "monthly_nanos": total, "monthly_display": money(total),
                       "priced": sum(i["monthly_nanos"] is not None for i in out), "unpriced": unpriced, "by_use": by_use}}


# ---- a pull request: what a change adds and removes ----
MODES = ("warn", "block", "ignore")  # what a new breach of a policy does to a pull request; warn when nothing is set
MARK = "<!-- costlens-code-check -->"
MAX_SIDE_CHARS, MAX_LISTED = 1_500_000, 20
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
PATH = re.compile(r"[A-Za-z0-9_./ @+=,-]{1,300}")


def request(data) -> tuple[str, int | None, dict, dict]:
    """(repository, pull request number, files before, files after) of what a pipeline sent, checked. The files are data, never run."""
    if not isinstance(data, dict) or set(data) - {"version", "repository", "pull_request", "base", "head", "author", "event", "merged"} or data.get("version") != 1:
        raise ValueError("This request is not one the code check knows. Update the CostLens action.")
    repository, number = data.get("repository"), data.get("pull_request")
    if not isinstance(repository, str) or not REPOSITORY.fullmatch(repository) or not (number is None or type(number) is int and 0 < number < 10**9):
        raise ValueError("The request needs the repository as owner/name.")
    sides = []
    for side in ("base", "head"):
        files = data.get(side, {}).get("files") if isinstance(data.get(side), dict) and set(data[side]) == {"files"} else None
        if not isinstance(files, dict) or len(files) > MAX_FILES:
            raise ValueError(f"The request needs the files before and after the change, {MAX_FILES} at most on each side.")
        for path, text in files.items():
            if not isinstance(path, str) or not PATH.fullmatch(path) or ".." in path or path.startswith("/") or not isinstance(text, str) or len(text) > MAX_FILE_CHARS:
                raise ValueError("A file in the request has a name or a size the code check does not take.")
        if sum(len(t) for t in files.values()) > MAX_SIDE_CHARS:
            raise ValueError("The code is too large to check in one request.")
        sides.append(files)
    return repository, number, sides[0], sides[1]


AUTHOR = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?")


def who(data) -> tuple[str, str, bool]:
    """(GitHub name of who opened the pull request or "", "check" or "closed", merged) from what a pipeline sent."""
    if not isinstance(data, dict):
        raise ValueError("This request is not one the code check knows. Update the CostLens action.")
    author, event, merged = data.get("author", ""), data.get("event", "check"), data.get("merged", False)
    if not isinstance(author, str) or (author and not AUTHOR.fullmatch(author)) or event not in ("check", "closed") or not isinstance(merged, bool):
        raise ValueError("The request names its author or its event in a way the code check does not take.")
    return author, event, merged


def closed(data) -> tuple[str, int]:
    """(repository, pull request number) of a pull request that was closed or merged. No files are sent for this."""
    if set(data) - {"version", "repository", "pull_request", "author", "event", "merged"} or data.get("version") != 1:
        raise ValueError("This request is not one the code check knows. Update the CostLens action.")
    repository, number = data.get("repository"), data.get("pull_request")
    if not isinstance(repository, str) or not REPOSITORY.fullmatch(repository) or type(number) is not int or not 0 < number < 10**9:
        raise ValueError("The request needs the repository as owner/name and the number of the pull request.")
    return repository, number


def _place(item: dict) -> tuple:
    """Which resource this is in both versions of the code: its folder and its name. Moving lines within a file changes nothing."""
    return (item["file"].rsplit("/", 1)[0] if "/" in item["file"] else "", item["source"], item["id"])


def pull_request(base_rows: list[dict], head_rows: list[dict], rules: list[dict], modes: dict, prices: dict | None, home: str, money) -> dict:
    """What a change does: the policy breaches it adds and removes, what stays not known, and what it adds to the monthly list price."""
    rules = [r for r in rules if modes.get(r["key"], "warn") != "ignore"]
    before, after = evaluate(base_rows, rules, prices, home, money), evaluate(head_rows, rules, prices, home, money)
    old, new = {_place(i): i for i in before["resources"]}, {_place(i): i for i in after["resources"]}
    added, fixed, unknown, items, standing, delta, unpriced, by_use = [], [], [], [], 0, 0, 0, 0
    for place, item in new.items():
        was = old.get(place)
        had = {b["key"] for b in was["breaches"]} if was else set()
        for breach in item["breaches"]:
            if breach["key"] in had:
                standing += 1
            else:
                added.append({"id": item["id"], "what": item["what"], "file": item["file"], "line": item["line"], "text": breach["text"], "key": breach["key"],
                              "block": modes.get(breach["key"]) == "block", "suggestion": item["suggestion"], "place": "|".join(place), "nanos": item["monthly_nanos"]})
        missed = {u["key"] for u in was["unknown"]} if was else set()
        unknown += [{"id": item["id"], "file": item["file"], "line": item["line"], "text": u["text"], "missing": u["missing"]} for u in item["unknown"] if u["key"] not in missed]
        if was is None and item["monthly_nanos"] is None:
            unpriced, by_use = unpriced + (item["price_note"] == "not priced"), by_use + (item["price_note"] == "depends on usage")
        then, now = (was["monthly_nanos"] if was else 0), item["monthly_nanos"]
        if then is not None and now is not None and then != now:
            delta += now - then
            items.append({"id": item["id"], "what": item["what"], "file": item["file"], "line": item["line"], "before": money(then) if was else None, "after": money(now), "nanos": now - then})
        elif was is not None and (then is None) != (now is None):
            unpriced += 1  # it could be priced on one side only: its change is not known
    for place, was in old.items():
        item = new.get(place)
        still = {b["key"] for b in item["breaches"]} if item else set()
        fixed += [{"id": was["id"], "text": b["text"], "removed": item is None, "place": "|".join(place), "before": was["monthly_nanos"], "after": item["monthly_nanos"] if item else 0}
                  for b in was["breaches"] if b["key"] not in still]
        if item is None and was["monthly_nanos"]:
            delta -= was["monthly_nanos"]
            items.append({"id": was["id"], "what": was["what"], "file": was["file"], "line": was["line"], "before": money(was["monthly_nanos"]), "after": None, "nanos": -was["monthly_nanos"]})
    items.sort(key=lambda i: -abs(i["nanos"]))
    result = "fail" if any(b["block"] for b in added) else "warn" if added else "pass"
    sign = "+" if delta > 0 else "-" if delta < 0 else ""
    return {"result": result, "new_breaches": added, "fixed": fixed, "standing": standing, "unknown": unknown, "resources": after["totals"]["resources"],
            "azure": any(i.get("cloud") == "azure" for i in before["resources"] + after["resources"]),
            "gcp": any(i.get("cloud") == "gcp" for i in before["resources"] + after["resources"]),
            "later": sum(1 for p in after["policies"] if p["later"]), "priced": prices is not None,
            "head_costs": {"|".join(place): item["monthly_nanos"] for place, item in new.items()},
            "head_breaches": sorted("|".join(place) + "|" + b["key"] for place, item in new.items() for b in item["breaches"]),
            "cost": {"nanos": delta, "display": sign + money(abs(delta)), "items": items, "unpriced": unpriced, "by_use": by_use}}


def _code(text) -> str:
    """A name or a path from the code, safe inside a comment: only plain characters, shown as code."""
    return "`" + re.sub(r"[^A-Za-z0-9_./ :@+=,-]", "?", str(text))[:160] + "`"


def _words(text) -> str:
    """A sentence a person wrote in CostLens, safe inside a table of a comment."""
    return re.sub(r"\s+", " ", re.sub(r"[`|<>\[\]\\*_#!]", " ", str(text))).strip()[:240]


def comment(found: dict, credit: dict | None = None) -> str:
    """The pull request comment, in Markdown. One comment per pull request: the mark at its top is how the action finds it again."""
    added, cost = found["new_breaches"], found["cost"]
    count = lambda n, one, many: f"{n} {one if n == 1 else many}"
    lines = [MARK, "### CostLens code check: " + {"pass": "passed", "warn": "warning", "fail": "failed"}[found["result"]], ""]
    first = f"This change adds {count(len(added), 'policy breach', 'policy breaches')}." if added else "This change adds no policy breach."
    others = [c for c, on in (("Azure", found.get("azure")), ("Google Cloud", found.get("gcp"))) if on]
    listed = f"list prices (AWS and {' and '.join(others)}, in US dollars)" if others else "AWS list price"
    if not found["priced"]:
        second = ("The price lists could not be read" if others else "The AWS price list could not be read") + ", so the cost is not estimated."
    elif cost["nanos"] > 0:
        second = f"It adds about **{cost['display'].lstrip('+')} a month** at {listed}."
    elif cost["nanos"] < 0:
        second = f"It lowers the monthly cost by about **{cost['display'].lstrip('-')}** at {listed}."
    else:
        second = "It does not change the monthly cost of what can be priced."
    lines += [f"**{first}** {second}", ""]
    if added:
        lines += ["#### New policy breaches", "", "| Resource | Where | Policy |", "|---|---|---|"]
        lines += [f"| {_code(b['id'])} ({b['what']}) | {_code(b['file'])}, line {b['line']} | {_words(b['text'])}{' **Blocks the merge.**' if b['block'] else ''} |" for b in added[:MAX_LISTED]]
        if len(added) > MAX_LISTED:
            lines.append(f"\nAnd {len(added) - MAX_LISTED} more.")
        tips = list(dict.fromkeys(f"- {_code(b['id'])}: {_words(b['suggestion'])}" for b in added if b["suggestion"]))
        lines += [""] + (tips[:MAX_LISTED] + [""] if tips else [])
    if cost["items"]:
        lines += ["#### Monthly cost", "", "| Resource | Before | After | Change |", "|---|---:|---:|---:|"]
        lines += [f"| {_code(i['id'])} ({i['what']}) | {i['before'] or 'new'} | {i['after'] or 'removed'} | {'+' if i['nanos'] > 0 else '-'}{_usd(abs(i['nanos']))} |" for i in cost["items"][:MAX_LISTED]]
        lines += [f"| **All priced resources** | | | **{cost['display']}** |", ""]
    if found["fixed"]:
        lines += ["#### Fixed by this change", ""] + [f"- {_code(f['id'])}{' (removed)' if f['removed'] else ''}: {_words(f['text'])}" for f in found["fixed"][:MAX_LISTED]] + [""]
    if credit and credit["avoided"]:
        saved = f" That is about **{_usd(credit['saved_nanos'])} a month** less at {listed}." if credit["saved_nanos"] else ""
        lines += ["#### Avoided since the first check", "", f"CostLens flagged {count(len(credit['avoided']), 'breach', 'breaches')} on this pull request that a later push removed.{saved}", ""]
        lines += [f"- {_code(a['id'])}: {_words(a['text'])}" for a in credit["avoided"][:MAX_LISTED]] + [""]
    if found["unknown"]:
        lines += ["#### Not known from the code", "", "These are not counted as passing.", ""]
        lines += [f"- {_code(u['id'])}, {_code(u['file'])} line {u['line']}: {_words(u['text'])}" + (f" (the code does not give {', '.join(_code(m) for m in u['missing'])})" if u["missing"] else "") for u in found["unknown"][:MAX_LISTED]] + [""]
    notes = ["The cost is the AWS on-demand list price for a full month, before discounts, Savings Plans and the free tier."
             + (" Azure resources are priced at the Azure retail pay-as-you-go price, in US dollars, before reservations and savings plans." if found.get("azure") else "")
             + (" Google Cloud resources are priced at Google's on-demand list price, in US dollars, before sustained use and committed use discounts." if found.get("gcp") else "")]
    if cost["by_use"]:
        notes.append(f"{count(cost['by_use'], 'new resource is', 'new resources are')} billed by use and not priced.")
    if cost["unpriced"]:
        notes.append(f"{count(cost['unpriced'], 'resource', 'resources')} could not be priced.")
    if found["standing"]:
        notes.append(f"{count(found['standing'], 'breach was', 'breaches were')} already there before this change.")
    if found["later"]:
        notes.append(f"{count(found['later'], 'policy needs', 'policies need')} a running resource and {'is' if found['later'] == 1 else 'are'} checked after deployment.")
    lines.append("<sub>" + " ".join(notes) + f" {count(found['resources'], 'resource', 'resources')} read from the files; a value set by a variable uses its default.</sub>")
    return "\n".join(lines)


def _usd(nanos: int) -> str:
    return f"${(Decimal(nanos) / 10**9).quantize(Decimal('0.01'), ROUND_HALF_EVEN):,}"


def annotations(found: dict) -> list[dict]:
    """One note per new breach, for the line of the file it is on."""
    return [{"file": b["file"], "line": b["line"], "level": "error" if b["block"] else "warning", "message": f"{b['id']}: {_words(b['text'])}"} for b in found["new_breaches"][:MAX_LISTED]]
