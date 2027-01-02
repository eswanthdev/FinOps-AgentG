"""Terraform code to the same boxes and lines as a CloudFormation stack (query.topology).

Only two things are read from the code: which resources and modules a folder declares (`resource "aws_lambda_function" "web"`,
`module "eks"` with its source), and which of them a block mentions (`aws_s3_bucket.uploads.arn`, `module.vpc.vpc_id`). Nothing is run, no state file is read, and no text of the code is
kept or returned: a repository's content is data, never an instruction. Each folder with resources is one topology, because a folder
is what Terraform plans and applies together.
"""
from __future__ import annotations

import re

from .topology import DATA, ENTRY, RUNS, SUPPORT

MAX_FILES, MAX_FILE_CHARS, MAX_FOLDERS, MAX_RESOURCES = 400, 300_000, 30, 400
KIND = {"aws_api_gateway_rest_api": ("API", ENTRY), "aws_apigatewayv2_api": ("API", ENTRY), "aws_lb": ("load balancer", ENTRY), "aws_alb": ("load balancer", ENTRY), "aws_elb": ("load balancer", ENTRY),
        "aws_cloudfront_distribution": ("content delivery", ENTRY), "aws_cognito_user_pool": ("sign-in", ENTRY), "aws_cloudwatch_event_rule": ("event rule", ENTRY), "aws_scheduler_schedule": ("schedule", ENTRY),
        "aws_sns_topic": ("topic", ENTRY), "aws_sqs_queue": ("queue", ENTRY), "aws_route53_record": ("DNS name", ENTRY), "aws_eip": ("public address", ENTRY), "aws_nat_gateway": ("NAT gateway", ENTRY),
        "aws_api_gateway_domain_name": ("web address", ENTRY), "aws_apigatewayv2_domain_name": ("web address", ENTRY),
        "aws_lambda_function": ("function", RUNS), "aws_instance": ("server", RUNS), "aws_ecs_service": ("container service", RUNS), "aws_ecs_cluster": ("container cluster", RUNS), "aws_eks_cluster": ("container cluster", RUNS),
        "aws_eks_node_group": ("server group", RUNS), "aws_autoscaling_group": ("server group", RUNS), "aws_codebuild_project": ("build", RUNS), "aws_sfn_state_machine": ("workflow", RUNS), "aws_glue_job": ("data job", RUNS),
        "aws_glue_crawler": ("crawler", RUNS), "aws_batch_job_definition": ("data job", RUNS), "aws_apprunner_service": ("container service", RUNS),
        "aws_s3_bucket": ("bucket", DATA), "aws_dynamodb_table": ("table", DATA), "aws_db_instance": ("database", DATA), "aws_rds_cluster": ("database", DATA), "aws_kinesis_stream": ("stream", DATA),
        "aws_glue_catalog_database": ("data catalog", DATA), "aws_glue_catalog_table": ("catalog table", DATA), "aws_athena_workgroup": ("query workgroup", DATA), "aws_ecr_repository": ("image repository", DATA),
        "aws_ebs_volume": ("disk", DATA), "aws_cloudtrail": ("activity trail", DATA), "aws_elasticache_cluster": ("cache", DATA), "aws_elasticache_replication_group": ("cache", DATA), "aws_opensearch_domain": ("search index", DATA),
        "aws_efs_file_system": ("disk", DATA), "aws_redshift_cluster": ("database", DATA), "aws_msk_cluster": ("stream", DATA),
        "aws_kms_key": ("key", SUPPORT), "aws_secretsmanager_secret": ("secret", SUPPORT), "aws_cloudwatch_metric_alarm": ("alarm", SUPPORT), "aws_budgets_budget": ("budget", SUPPORT), "aws_vpc": ("network", SUPPORT),
        "aws_subnet": ("subnet", SUPPORT), "aws_security_group": ("firewall rule", SUPPORT), "aws_acm_certificate": ("certificate", SUPPORT), "aws_wafv2_web_acl": ("firewall rule", SUPPORT)}
# Glue between other resources: not drawn, but what it connects is drawn as connected.
GLUE = re.compile(r"^aws_iam_|_polic(y|ies)$|_permission$|_attachment$|_association$|_rule$(?<!event_rule)|^aws_route|_route$|^aws_api_gateway_(?!rest_api$|domain_name$)|^aws_apigatewayv2_(?!api$|domain_name$)"
                  r"|^aws_lambda_(?!function$)|^aws_cognito_(?!user_pool$)|^aws_cloudwatch_log_|^aws_s3_bucket_|^aws_s3_object$|^aws_lb_|^aws_alb_|^aws_launch_template$|^aws_internet_gateway$|^aws_kms_alias$"
                  r"|^aws_db_subnet_group$|^aws_elasticache_subnet_group$|_version$|^aws_sns_topic_subscription$|^aws_ecs_task_definition$|^aws_acm_certificate_validation$|^aws_sqs_queue_redrive")
# A module is somebody's packaged set of resources. Its source says what it makes: terraform-aws-modules/eks/aws makes a cluster.
MODULES = (("eks", "container cluster", RUNS), ("ecs", "container service", RUNS), ("lambda", "function", RUNS), ("ec2", "server", RUNS), ("autoscaling", "server group", RUNS), ("step-functions", "workflow", RUNS),
           ("batch", "data job", RUNS), ("app-runner", "container service", RUNS), ("rds", "database", DATA), ("aurora", "database", DATA), ("redshift", "database", DATA), ("dynamodb", "table", DATA), ("s3", "bucket", DATA),
           ("ecr", "image repository", DATA), ("elasticache", "cache", DATA), ("opensearch", "search index", DATA), ("msk", "stream", DATA), ("kinesis", "stream", DATA), ("efs", "disk", DATA), ("ebs", "disk", DATA),
           ("apigateway", "API", ENTRY), ("api-gateway", "API", ENTRY), ("alb", "load balancer", ENTRY), ("elb", "load balancer", ENTRY), ("cloudfront", "content delivery", ENTRY), ("sqs", "queue", ENTRY),
           ("sns", "topic", ENTRY), ("eventbridge", "event rule", ENTRY), ("route53", "DNS name", ENTRY), ("cognito", "sign-in", ENTRY), ("vpc", "network", SUPPORT), ("security-group", "firewall rule", SUPPORT),
           ("kms", "key", SUPPORT), ("secrets-manager", "secret", SUPPORT), ("acm", "certificate", SUPPORT), ("cloudwatch", "alarm", SUPPORT))
MODULE = re.compile(r'^[ \t]*module[ \t]+"([A-Za-z0-9_-]+)"[ \t]*\{', re.M)
BLOCK = re.compile(r'^[ \t]*resource[ \t]+"([a-z0-9_]+)"[ \t]+"([A-Za-z0-9_-]+)"[ \t]*\{', re.M)
MENTION = re.compile(r"(?<![A-Za-z0-9_.\"])(aws_[a-z0-9_]+)\.([A-Za-z0-9_-]+)")


def kind_of(kind: str) -> tuple[str, int]:
    return KIND.get(kind) or (kind.removeprefix("aws_").replace("_", " "), SUPPORT)


def module_kind(source: str) -> tuple[str, int, bool]:
    """What a module makes, from its source: (kind, column, is it only glue)."""
    words = re.sub(r"^([a-z0-9]+::)?[a-z][a-z0-9+.-]*://", "", re.sub(r"[?#].*$", "", source.lower())).replace("_", "-")
    name = words.split("//")[0].rstrip("/").split("/")[-2 if re.fullmatch(r"[\w-]+/[\w.-]+/[\w-]+(//.*)?", words) else -1].removeprefix("terraform-aws-").removesuffix(".git")
    sub = words.split("//")[1] if "//" in words else ""
    if re.search(r"(^|[-/])iam([-/]|$)", f"{name}/{sub}"):
        return "module", SUPPORT, True
    if "addon" in name:  # extras installed into a cluster, not the cluster
        return "module", SUPPORT, False
    for word, kind, column in MODULES:
        if re.search(rf"(^|[-/]){re.escape(word)}([-/]|$)", name):
            return kind, column, False
    return "module", SUPPORT, False


def _body(text: str, start: int) -> str:
    """The block that opens with the brace just before `start`: to its closing brace, not counting braces in strings and comments."""
    depth, at, n = 1, start, len(text)
    while at < n and depth:
        ch = text[at]
        if ch == '"':
            at += 1
            while at < n and text[at] != '"':
                at += 2 if text[at] == "\\" else 1
        elif ch == "#" or text.startswith("//", at):
            at = text.find("\n", at) if "\n" in text[at:] else n
        elif text.startswith("/*", at):
            at = text.find("*/", at) + 1 if "*/" in text[at:] else n
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        at += 1
    return text[start:at - 1]


def folders(files: dict[str, str]) -> dict[str, dict]:
    """folder -> its AWS resources and which of them mentions which, from the .tf files of that folder."""
    by: dict[str, list[tuple[str, str, str]]] = {}
    for path in sorted(files)[:MAX_FILES]:
        text = files[path]
        if not path.endswith(".tf") or not isinstance(text, str) or len(text) > MAX_FILE_CHARS:
            continue
        folder = path.rsplit("/", 1)[0] if "/" in path else ""
        for m in BLOCK.finditer(text):
            if m[1].startswith("aws_") and len(by.get(folder, [])) < MAX_RESOURCES:
                by.setdefault(folder, []).append((m[1], m[2], _body(text, m.end())))
        for m in MODULE.finditer(text):
            if len(by.get(folder, [])) < MAX_RESOURCES:
                by.setdefault(folder, []).append(("module", m[1], _body(text, m.end())))
    out = {}
    for folder, blocks in sorted(by.items(), key=lambda p: -len(p[1]))[:MAX_FOLDERS]:
        known = {(kind, name) for kind, name, _ in blocks}
        resources, refs = [], set()
        for kind, name, body in blocks:
            if kind == "module":
                source = re.search(r'^[ \t]*source[ \t]*=[ \t]*"([^"]{1,300})"', body, re.M)
                plain, column, hidden = module_kind(source[1] if source else "")
            else:
                (plain, column), hidden = kind_of(kind), bool(GLUE.search(kind))
            resources.append({"logical": f"{kind}.{name}", "label": name, "kind": plain, "column": column, "hidden": hidden, "end": f"terraform:{folder}:{kind}.{name}"})
            refs |= {(f"{kind}.{name}", f"{k}.{n}") for k, n in [*MENTION.findall(body), *(("module", n) for n in re.findall(r"(?<![A-Za-z0-9_.])module\.([A-Za-z0-9_-]+)", body))] if (k, n) in known and (k, n) != (kind, name)}
        out[folder] = {"resources": resources, "refs": sorted(refs)}
    return out
