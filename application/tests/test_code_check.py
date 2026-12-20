"""Would the code pass? Terraform and CloudFormation read into the facts of the written policies, and priced at list price."""
import random

import pytest

from costlens.agent import cloud_tools, code_check, policy_language
from costlens.query import code_prices, policy_costs
from costlens.query.pricing import Prices

from .test_server import call, server  # noqa: F401 - fixtures
from .test_terraform import archive

TF = '''
provider "aws" {
  region = var.region
  default_tags {
    tags = { project = "orders" }
  }
}
variable "region" { default = "ap-south-1" }
variable "api_size" { default = "t3.large" }  # servers for the API
variable "db_password" {}
locals {
  common = { owner = "platform" }
  name   = "orders-${var.region}"
}
resource "aws_instance" "api" {
  ami           = data.aws_ami.linux.id
  instance_type = var.api_size
  count         = 2
  tags          = merge(local.common, { Name = "api" })
  user_data     = <<-EOT
    #!/bin/bash
    resource "aws_ebs_volume" "not_real" {
  EOT
  root_block_device {
    volume_type = "gp2"
    volume_size = 100
  }
}
resource "aws_ebs_volume" "data" {
  availability_zone = "ap-south-1a"
  size              = 200   # GiB
  tags = {
    Name = "data"
  }
}
resource "aws_volume_attachment" "data" {
  volume_id   = aws_ebs_volume.data.id
  instance_id = aws_instance.api[0].id
}
resource "aws_ebs_volume" "fast" {
  type = var.disk_kind
  size = 10
  tags = { owner = format("%s-team", var.team), stage = "prod" }
}
resource "aws_ebs_volume" "none" {
  count = 0
  size  = 999
}
resource "aws_db_instance" "orders" {
  engine            = "postgres"
  instance_class    = "db.t3.medium"
  allocated_storage = 50
  storage_type      = "gp3"
  multi_az          = true
  password          = "hunter2"
}
resource "aws_lambda_function" "resize" {
  function_name = "${local.name}-resize"
  runtime       = "python3.9"
  memory_size   = 1024
  architectures = ["arm64"]
  role          = aws_iam_role.fn.arn
}
resource "aws_lambda_function" "notify" {
  runtime     = "python3.13"
  memory_size = 256
}
resource "aws_dynamodb_table" "carts" {
  name           = "carts"
  read_capacity  = 20
  write_capacity = 10
  point_in_time_recovery { enabled = true }
}
resource "aws_s3_bucket" "uploads" { bucket = "orders-uploads" }
resource "aws_s3_bucket_versioning" "uploads" {
  bucket = aws_s3_bucket.uploads.id
  versioning_configuration {
    status = "Enabled"
  }
}
resource "aws_s3_bucket" "logs" { bucket = "orders-logs" }
resource "aws_eip" "nat" { domain = "vpc" }
resource "aws_eip" "spare" { domain = "vpc" }
resource "aws_nat_gateway" "main" {
  allocation_id = aws_eip.nat.id
}
resource "aws_lb" "web" {
  internal = true
  load_balancer_type = "network"
}
module "vpc" { source = "terraform-aws-modules/vpc/aws" }
'''
CFN = '''
AWSTemplateFormatVersion: 2010-09-09
Parameters:
  Size: {Type: String, Default: m5.xlarge}
  Stage: {Type: String}
  Image: {Type: "AWS::SSM::Parameter::Value<AWS::EC2::Image::Id>", Default: /aws/service/ami/latest}
Conditions:
  IsProd: !Equals [!Ref Stage, prod]
Globals:
  Function: {Runtime: nodejs18.x, MemorySize: 2048}
Resources:
  Web:
    Type: AWS::EC2::Instance
    Properties:
      InstanceType: !Ref Size
      ImageId: !Ref Image
      UserData: !Base64 "echo AWS::EC2::Volume"
      BlockDeviceMappings:
        - DeviceName: /dev/xvda
          Ebs: {VolumeType: gp2, VolumeSize: "30"}
      Tags:
        - {Key: owner, Value: web}
  Scratch:
    Type: AWS::EC2::Volume
    Condition: IsProd
    Properties:
      Size: 500
  Orders:
    Type: AWS::DynamoDB::Table
    Properties:
      BillingMode: PAY_PER_REQUEST
      PointInTimeRecoverySpecification: {PointInTimeRecoveryEnabled: true}
      Tags:
        - {Key: owner, Value: !Ref Stage}
  Thumb:
    Type: AWS::Serverless::Function
    Properties: {Handler: app.handler, Timeout: 900}
  Files:
    Type: AWS::S3::Bucket
    Properties:
      VersioningConfiguration: {Status: Suspended}
  Db:
    Type: AWS::RDS::DBInstance
    Properties:
      Engine: mysql
      DBInstanceClass: db.m5.large
      AllocatedStorage: "100"
      MultiAZ: !If [IsProd, true, false]
      MasterUserPassword: hunter2
  Ip: {Type: AWS::EC2::EIP}
  Nat:
    Type: AWS::EC2::NatGateway
    Properties:
      AllocationId: !GetAtt Ip.AllocationId
'''
JSON = '{"Resources": {"Old": {"Type": "AWS::EC2::Volume", "Properties": {"VolumeType": {"Ref": "Kind"}, "Size": 8}}, "Hot": {"Type": "AWS::Lambda::Function", "Properties": {"MemorySize": {"Fn::If": ["A", 1, 2]}, "Runtime": "python3.13"}}}, "Parameters": {"Kind": {"Type": "String", "Default": "io1"}}, "AWSTemplateFormatVersion": "2010-09-09"}'
FILES = {"infra/main.tf": TF, "cfn/stack.yaml": CFN, "cfn/old.json": JSON, "notes/readme.yaml": "Resources: none of AWS:: here\n  - broken: [", "app/config.json": '{"a": 1}'}


def rows(files=FILES):
    found, notes = code_check.read(files)
    return {r["resource_id"]: r for r in found}, notes


def rule(text, kind, *atoms):
    spec = {"service": kind, "any_of": [[dict(field=f, op=o, value=v) for f, o, v in atoms]]}
    return {"key": policy_language.key_for(spec), "text": text, "spec": spec}


def test_terraform_is_read_into_the_facts_of_the_live_policies():
    by, notes = rows()
    api, disk = by["aws_instance.api"], by["aws_instance.api root disk"]
    assert (api["service"], api["instance_type"], api["instance_family"], api["instance_size"], api["quantity"], api["region"], api["line"]) == ("ec2", "t3.large", "t3", "large", 2, "ap-south-1", 15)
    assert api["assumed"] == ["api_size"] and (api["tag_project"], api["tag_owner"], api["tag_name"], api["tags_read"]) == ("orders", "platform", "api", True)  # the provider's tags, a local and merge()
    assert "user_data" not in api and "aws_ebs_volume.not_real" not in by and "aws_ebs_volume.none" not in by  # text inside a script is not code; count = 0 creates nothing
    assert (disk["service"], disk["volume_type"], disk["size_gib"], disk["attached"], disk["quantity"], disk["tags_read"]) == ("ebs", "gp2", 100, True, 2, False)
    data, fast = by["aws_ebs_volume.data"], by["aws_ebs_volume.fast"]
    assert (data["volume_type"], data["size_gib"], data["attached"], data["tags_read"]) == ("gp2", 200, True, True)  # gp2 is what AWS makes when the code names no type
    assert "volume_type" not in fast and "attached" not in fast and fast["tags_read"] is False and fast["tag_stage"] == "prod"  # a variable without a default and a function are not guessed
    db = by["aws_db_instance.orders"]
    assert (db["db_instance_class"], db["instance_family"], db["engine"], db["multi_az"], db["storage_encrypted"], db["allocated_storage"]) == ("db.t3.medium", "t3", "postgres", True, False, 50)
    assert "password" not in db and "hunter2" not in repr(by)
    fn = by["aws_lambda_function.resize"]
    assert (fn["runtime"], fn["memory_size"], fn["timeout"], fn["architecture"]) == ("python3.9", 1024, 3, "arm64") and "function_name" not in fn
    table = by["aws_dynamodb_table.carts"]
    assert (table["billing_mode"], table["point_in_time_recovery"], table["provisioned_throughput_read_capacity_units"]) == ("PROVISIONED", "Enabled", 20)
    assert (by["aws_s3_bucket.uploads"]["versioning"], by["aws_s3_bucket.logs"]["versioning"]) == ("Enabled", "Off")
    assert by["aws_eip.nat"]["associated"] is True and "associated" not in by["aws_eip.spare"]  # nothing here says what uses the spare one: not known
    assert (by["aws_lb.web"]["type"], by["aws_lb.web"]["scheme"], by["aws_nat_gateway.main"]["connectivity_type"]) == ("network", "internal", "public")
    assert notes == ["1 Terraform module is not read: what a module creates is not in these files."]


def test_cloudformation_and_sam_are_read_the_same_way():
    by, _ = rows()
    web, disk = by["Web"], by["Web disk 1"]
    assert (web["service"], web["instance_type"], web["instance_family"], web["assumed"], web["tag_owner"], web["tags_read"], web["source"]) == ("ec2", "m5.xlarge", "m5", ["Size"], "web", True, "CloudFormation")
    assert (disk["volume_type"], disk["size_gib"], disk["attached"]) == ("gp2", 30, True) and "user_data" not in web and "image_id" not in web  # a default that is a lookup path is not the value
    assert (by["Scratch"]["volume_type"], by["Scratch"]["size_gib"], by["Scratch"]["conditional"], by["Scratch"]["line"]) == ("gp2", 500, True, 23)
    orders = by["Orders"]
    assert (orders["billing_mode"], orders["point_in_time_recovery"], orders["tags_read"]) == ("PAY_PER_REQUEST", "Enabled", False) and "tag_owner" not in orders  # a tag set from a parameter without a default
    thumb = by["Thumb"]
    assert (thumb["service"], thumb["runtime"], thumb["memory_size"], thumb["timeout"], thumb["architecture"]) == ("lambda", "nodejs18.x", 2048, 900, "x86_64")  # the SAM Globals count
    assert by["Files"]["versioning"] == "Suspended" and by["Ip"]["associated"] is True
    db = by["Db"]
    assert (db["engine"], db["db_instance_class"], db["allocated_storage"]) == ("mysql", "db.m5.large", 100) and "multi_az" not in db and "hunter2" not in repr(db)  # !If is not worked out
    assert (by["Old"]["volume_type"], by["Old"]["assumed"], by["Old"]["line"]) == ("io1", ["Kind"], 1) and "memory_size" not in by["Hot"] and by["Hot"]["runtime"] == "python3.13"


def test_the_saved_policies_decide_each_resource_and_a_missing_fact_is_never_a_pass():
    found, _ = code_check.read(FILES)
    rules = [rule("No gp2 disks", "ebs", ("volume_type", "eq", "gp2")), rule("Functions over 512 MB", "lambda", ("memory_size", "gt", "512")),
             rule("Disks without an owner tag", "ebs", ("tag_owner", "missing", "true")), rule("Idle functions", "lambda", ("invocations_30d", "eq", "0")),
             rule("Unattached addresses", "public_ip", ("associated", "eq", "false")), rule("Old snapshots", "snapshot", ("start_time_age_days", "gt", "90"))]
    made = code_check.evaluate(found, rules, None, "us-east-1", policy_costs.money)
    by = {i["id"]: i for i in made["resources"]}
    assert [b["text"] for b in by["aws_ebs_volume.data"]["breaches"]] == ["No gp2 disks", "Disks without an owner tag"] and by["aws_ebs_volume.data"]["outcome"] == "breach"
    assert by["aws_instance.api root disk"]["outcome"] == "breach" and [u["text"] for u in by["aws_instance.api root disk"]["unknown"]] == ["Disks without an owner tag"]
    fast = by["aws_ebs_volume.fast"]
    assert fast["outcome"] == "unknown" and fast["unknown"][0]["missing"] == ["volume_type"] and fast["passed"] == 0  # its type comes from a variable without a default
    assert by["Old"]["outcome"] == "breach" and by["Old"]["passed"] == 1 and by["Old"]["assumed"] == ["Kind"]  # io1 passes the gp2 policy; no tags at all breaks the other
    resize = by["aws_lambda_function.resize"]
    assert [b["text"] for b in resize["breaches"]] == ["Functions over 512 MB"] and resize["unknown"] == [] and resize["later"] == [{"key": rules[3]["key"], "text": "Idle functions"}]
    assert by["aws_lambda_function.notify"]["outcome"] == "pass" and by["aws_lambda_function.notify"]["later"]  # a policy about usage says nothing about the code: it does not make the function "not known"
    assert by["Hot"]["outcome"] == "unknown" and by["aws_eip.spare"]["outcome"] == "unknown" and by["aws_eip.nat"]["outcome"] == "pass" and by["aws_instance.api"]["outcome"] == "no_policy"
    policies = {p["text"]: p for p in made["policies"]}
    assert (policies["No gp2 disks"]["breaches"], policies["No gp2 disks"]["passes"], policies["No gp2 disks"]["unknown"]) == (4, 1, 1) and "Old snapshots" not in policies
    assert policies["Idle functions"]["later"] is True and policies["Idle functions"]["breaches"] == 0 and policies["Idle functions"]["passes"] == 0
    totals = made["totals"]
    assert totals["resources"] == len(found) and totals["breaching"] == 7 and totals["breaches"] == 9 and totals["breaching"] + totals["unknown"] + totals["passing"] + totals["no_policy"] == totals["resources"]
    assert [i["outcome"] for i in made["resources"]][:7] == ["breach"] * 7 and totals["priced"] == 0 and totals["monthly_display"] == "$0.00"  # no prices were asked: nothing is priced


PRICES = {("ec2", "ap-south-1", "t3.large"): "0.0896", ("ebs", "ap-south-1", "gp2"): "0.114", ("ebs", "ap-south-1", "gp3"): "0.0912", ("rds", "ap-south-1", "db.t3.medium"): "0.212",
          ("rds_storage", "ap-south-1", "gp3"): "0.262", ("ddb_read", "ap-south-1", ""): "0.000148", ("ddb_write", "ap-south-1", ""): "0.00074", ("ip", "ap-south-1", ""): "0.005",
          ("nat", "ap-south-1", ""): "0.056", ("nlb", "ap-south-1", ""): "0.0239", ("ebs", "us-east-1", "gp2"): "0.10", ("ebs", "us-east-1", "gp3"): "0.08", ("ebs", "us-east-1", "io1"): "0.125",
          ("ip", "us-east-1", ""): "0.005", ("nat", "us-east-1", ""): "0.045"}


def test_the_monthly_price_is_list_price_in_whole_nano_dollars_and_says_what_it_leaves_out():
    found, _ = code_check.read(FILES)
    asks = code_check.asks(found, "us-east-1")
    assert len(asks) == len({tuple(sorted(a.items())) for a in asks}) and {"what": "ebs", "region": "ap-south-1", "size": "gp3"} in asks  # each price once; gp3 for the suggestion
    assert {"what": "ec2", "region": "us-east-1", "size": "m5.xlarge"} in asks and code_prices.validate(asks) == asks
    prices = {tuple(sorted(a.items())): PRICES.get((a["what"], a["region"], a.get("size", ""))) for a in asks}
    made = code_check.evaluate(found, [], prices, "us-east-1", policy_costs.money)
    by = {i["id"]: i for i in made["resources"]}
    assert (by["aws_instance.api"]["monthly_nanos"], by["aws_instance.api"]["monthly_display"]) == (130_816_000_000, "$130.82")  # 0.0896 x 730 hours x 2 servers
    assert by["aws_instance.api root disk"]["monthly_nanos"] == 22_800_000_000 and by["aws_instance.api root disk"]["suggestion"] == "gp3 at the same size is about $4.56 a month less."
    assert by["aws_db_instance.orders"]["monthly_nanos"] == 167_860_000_000 and by["aws_db_instance.orders"]["price_note"] == "backups are extra"  # 0.212 x 730 + 0.262 x 50
    assert by["aws_dynamodb_table.carts"]["monthly_nanos"] == 7_562_800_000  # (20 x 0.000148 + 10 x 0.00074) x 730
    assert by["aws_lb.web"]["monthly_nanos"] == 17_447_000_000 and by["aws_nat_gateway.main"]["monthly_nanos"] == 40_880_000_000 and by["aws_eip.spare"]["monthly_nanos"] == 3_650_000_000
    assert (by["aws_lambda_function.resize"]["price_note"], by["Orders"]["price_note"], by["aws_s3_bucket.logs"]["price_note"]) == ("depends on usage",) * 3
    assert by["Web"]["price_note"] == "not priced" and by["Db"]["price_note"] == "not priced" and by["aws_ebs_volume.fast"]["price_note"] == "not priced"  # no price came; !If; no type
    assert by["Scratch"]["monthly_nanos"] == 50_000_000_000 and by["Scratch"]["price_note"] == "storage only; priced for us-east-1: the code names no Region"
    assert by["Old"]["monthly_nanos"] == 1_000_000_000 and by["Old"]["suggestion"] is None
    totals = made["totals"]
    assert totals["monthly_nanos"] == sum(i["monthly_nanos"] or 0 for i in made["resources"]) and totals["by_use"] == 8 and totals["priced"] + totals["unpriced"] + totals["by_use"] == totals["resources"]
    nowhere = code_check.evaluate(found, [], {}, "", policy_costs.money)  # no Region to price a template in
    assert {i["id"]: i for i in nowhere["resources"]}["Scratch"]["price_note"] == "not priced" and code_check.asks([r for r in found if r["source"] == "CloudFormation"], "") == []


class Aws:
    def __init__(self):
        self.asked = []

    def get_products(self, ServiceCode, MaxResults, Filters):  # noqa: N803 - the AWS call
        import json
        filters = {f["Field"]: f["Value"] for f in Filters}
        self.asked.append((ServiceCode, filters))
        tiers = ({"a": {"beginRange": "0", "endRange": "18600", "pricePerUnit": {"USD": "0.0000000000"}}, "b": {"beginRange": "18600", "endRange": "Inf", "pricePerUnit": {"USD": "0.00013"}}}
                 if ServiceCode == "AmazonDynamoDB" else {"a": {"beginRange": "0", "endRange": "Inf", "pricePerUnit": {"USD": "0.08"}}})
        if filters.get("instanceType") == "db.r5.large":
            return {"PriceList": []}
        return {"PriceList": [json.dumps({"terms": {"OnDemand": {"t": {"priceDimensions": tiers}}}})]}


def test_a_price_ask_is_a_fixed_kind_with_checked_words_and_the_filters_are_built_here():
    aws = Aws()
    asks = [{"what": "ebs", "region": "eu-west-1", "size": "gp3"}, {"what": "ddb_read", "region": "eu-west-1"}, {"what": "rds", "region": "eu-west-1", "size": "db.r5.large", "engine": "postgres", "multi_az": False},
            {"what": "rds", "region": "eu-west-1", "size": "db.t3.micro", "engine": "oracle-ee"}, {"what": "ebs", "region": "eu-west-1", "size": "gp9"}, {"what": "nlb", "region": "eu-west-1"}]
    assert code_prices.lookup(Prices(aws), asks) == ["0.08", "0.00013", None, None, None, "0.08"]  # past the free allowance; AWS has no such price; an engine and a disk it cannot price
    assert aws.asked[0] == ("AmazonEC2", {"regionCode": "eu-west-1", "productFamily": "Storage", "volumeApiName": "gp3", "ebsAzConfiguration": "single-az"}) and len(aws.asked) == 4
    for wrong in ([{"what": "anything", "region": "eu-west-1"}], [{"what": "ebs", "region": "eu-west-1'; --"}], [{"what": "ebs", "region": "eu-west-1", "filters": {}}], [{"what": "ebs"}],
                  [{"what": "ebs", "region": "eu-west-1", "size": 3}], "ebs", [{"what": "ebs", "region": "eu-west-1"}] * 81):
        with pytest.raises(ValueError):
            code_prices.validate(wrong)
    made = type("Backend", (), {})()
    cloud_tools._PRICES["value"] = Prices(Aws())
    try:
        assert cloud_tools.dispatch(made, "dashboard_code_prices", {"asks": asks[:1]}) == {"status": "ok", "prices": ["0.08"]}
        with pytest.raises(ValueError):
            cloud_tools.dispatch(made, "dashboard_code_prices", {"asks": [{"what": "ebs", "region": "nowhere"}]})
    finally:
        cloud_tools._PRICES.pop("value", None)


def test_text_that_is_not_code_never_stops_or_breaks_the_reader():
    pieces = ['resource "aws_ebs_volume" "x" {', "}", "{", "[", "]", "(", ")", '"', "${", "<<EOF", "EOF", "=", "\n", " size = 5 ", "tags = merge(", "/*", "*/", "#", ",", "var.a", "local.b", 'type = "gp2"', "\\", ":"]
    random.seed(7)
    for _ in range(300):
        text = "".join(random.choice(pieces) for _ in range(random.randint(1, 60)))
        found, _ = code_check.read({"a/main.tf": text, "b/t.yaml": "Resources:\n  AWS::" + text, "c/t.json": '{"Resources": {"AWS::": ' + text})
        assert isinstance(found, list)
    deep = "Resources:\n  A:\n    Type: AWS::EC2::Volume\n    Properties: &a\n      Tags: [*a, *a, *a, *a]\n"  # a template that points at itself
    assert isinstance(code_check.read({"t.yaml": deep})[0], list)
    wide = "a: &a [x, x, x, x, x, x, x, x, x]\n" + "".join(f"{chr(98 + n)}: &{chr(98 + n)} [*{chr(97 + n)}, *{chr(97 + n)}, *{chr(97 + n)}, *{chr(97 + n)}, *{chr(97 + n)}, *{chr(97 + n)}, *{chr(97 + n)}, *{chr(97 + n)}, *{chr(97 + n)}]\n" for n in range(9))
    found, notes = code_check.read({"t.yaml": wide + "Resources:\n  A:\n    Type: AWS::EC2::Volume\n    Properties:\n      Size: 1\n      Tags: *j\n"})
    assert found == [] and notes == ["t.yaml is too large to read in one go."]


def test_the_route_checks_the_connected_repositories_against_the_saved_policies(server, monkeypatch):  # noqa: F811
    from costlens import server as app
    assert call(server, "GET", "/api/govern/code")[1] == {"state": "none"}
    monkeypatch.setattr(app, "fetch_repository", lambda repo: archive(FILES))
    assert call(server, "POST", "/api/repositories", {"repository": "acme/shop"})[0] == 201
    spec = {"service": "ebs", "any_of": [[{"field": "volume_type", "op": "eq", "value": "gp2"}]]}
    monkeypatch.setattr(app.cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(app.cloud_app, "governance", lambda: {"state": "ok", "registered_accounts": [], "violations": [], "guardrails": [], "policies": [], "totals": {}})
    monkeypatch.setattr(app.cloud_app, "compile_policy", lambda text: spec)
    assert call(server, "POST", "/api/govern/rules", {"instruction": "No gp2 disks"})[0] == 200
    assert call(server, "POST", "/api/govern/rules", {"instruction": "Mark unattached volumes as non-compliant"})[0] == 200  # one of the two older disk policies, kept under a name
    asked = []
    monkeypatch.setattr(app.cloud_app, "code_prices", lambda asks: asked.append(asks) or [PRICES.get((a["what"], a["region"], a.get("size", ""))) for a in asks])
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    status, made, _ = call(server, "GET", "/api/govern/code")
    assert status == 200 and made["state"] == "ready" and made["repositories"] == [{"name": "acme/shop", "files": 4, "resources": 25}] and made["policies_saved"] == 2
    first = made["resources"][0]
    assert (first["id"], first["file"], first["line"], first["outcome"], first["breaches"][0]["text"], first["monthly_display"]) == ("Web disk 1", "acme/shop/cfn/stack.yaml", 12, "breach", "No gp2 disks", "$3.00")
    assert made["totals"]["breaching"] == 4 and made["notes"] == ["acme/shop: 1 Terraform module is not read: what a module creates is not in these files."] and len(asked) == 1
    assert "hunter2" not in repr(made) and "orders-uploads" not in repr(made)  # nothing of the code's text comes back, only where and what
    monkeypatch.setattr(app.cloud_app, "code_prices", lambda asks: (_ for _ in ()).throw(app.cloud_app.CloudUnavailable("no")))
    unpriced = call(server, "GET", "/api/govern/code")[1]
    assert unpriced["totals"]["priced"] == 0 and unpriced["notes"][-1] == "The AWS price list could not be read, so nothing is priced." and unpriced["totals"]["breaching"] == 4


# ---- pull requests ----
from datetime import datetime, timedelta, timezone  # noqa: E402

from costlens import store  # noqa: E402
from costlens.workflow import pipeline_keys  # noqa: E402

BEFORE = {"infra/main.tf": TF.replace("memory_size   = 1024", "memory_size   = 256").replace("size              = 200   # GiB", 'size              = 200\n  type = "gp3"').replace('resource "aws_eip" "spare" { domain = "vpc" }', "")}
AFTER = {"infra/main.tf": TF.replace("instance_type = var.api_size", 'instance_type = "m5.2xlarge"').replace('resource "aws_lb" "web" {\n  internal = true\n  load_balancer_type = "network"\n}', "")}
PR_RULES = [rule("Mark all gp2 volumes as non-compliant", "ebs", ("volume_type", "eq", "gp2")), rule("Functions over 512 MB", "lambda", ("memory_size", "gt", "512")),
            rule("Idle functions", "lambda", ("invocations_30d", "eq", "0")), rule("Disks need an owner | <b>tag</b> `x`", "ebs", ("tag_owner", "missing", "true"))]


def priced(*sides):
    found = [r for side in sides for r in code_check.read(side)[0]]
    table = {**PRICES, ("ec2", "ap-south-1", "m5.2xlarge"): "0.404"}
    return {tuple(sorted(a.items())): table.get((a["what"], a["region"], a.get("size", ""))) for a in code_check.asks(found, "us-east-1")}


def test_a_pull_request_is_judged_by_what_it_adds_not_by_what_was_already_there():
    base, head = code_check.read(BEFORE)[0], code_check.read(AFTER)[0]
    found = code_check.pull_request(base, head, PR_RULES, {PR_RULES[1]["key"]: "block", PR_RULES[3]["key"]: "ignore"}, priced(BEFORE, AFTER), "us-east-1", policy_costs.money)
    assert found["result"] == "fail" and [(b["id"], b["text"], b["block"], b["line"]) for b in found["new_breaches"]] == [
        ("aws_ebs_volume.data", "Mark all gp2 volumes as non-compliant", False, 29), ("aws_lambda_function.resize", "Functions over 512 MB", True, 57)]
    assert found["standing"] == 1 and found["later"] == 1 and found["unknown"] == [] and found["fixed"] == []  # the server's gp2 disk was there before; the ignored policy is not asked
    cost = found["cost"]
    assert [(i["id"], i["before"], i["after"]) for i in cost["items"]] == [("aws_instance.api", "$130.82", "$589.84"), ("aws_lb.web", "$17.45", None), ("aws_ebs_volume.data", "$18.24", "$22.80"), ("aws_eip.spare", None, "$3.65")]
    assert cost["nanos"] == sum(i["nanos"] for i in cost["items"]) == 449_787_000_000 and cost["display"] == "+$449.79"
    warned = code_check.pull_request(base, head, PR_RULES, {}, None, "us-east-1", policy_costs.money)
    assert warned["result"] == "warn" and warned["priced"] is False and warned["cost"]["items"] == [] and len(warned["new_breaches"]) == 2 and warned["standing"] == 2  # the disk had no owner tag before either
    back = code_check.pull_request(head, base, PR_RULES, {}, priced(BEFORE, AFTER), "us-east-1", policy_costs.money)
    assert back["result"] == "pass" and back["cost"]["display"] == "-$449.79" and [(f["id"], f["text"]) for f in back["fixed"]][:2] == [
        ("aws_ebs_volume.data", "Mark all gp2 volumes as non-compliant"), ("aws_lambda_function.resize", "Functions over 512 MB")]
    same = code_check.pull_request(head, head, PR_RULES, {}, priced(AFTER), "us-east-1", policy_costs.money)
    assert same["result"] == "pass" and same["new_breaches"] == [] and same["cost"]["nanos"] == 0 and same["standing"] == 4


def test_the_comment_says_it_in_plain_words_and_nothing_from_the_code_can_change_its_shape():
    base, head = code_check.read(BEFORE)[0], code_check.read(AFTER)[0]
    found = code_check.pull_request(base, head, PR_RULES, {PR_RULES[1]["key"]: "block"}, priced(BEFORE, AFTER), "us-east-1", policy_costs.money)
    text = code_check.comment(found)
    assert text.startswith(code_check.MARK + "\n### CostLens code check: failed\n") and "**This change adds 2 policy breaches.** It adds about **$449.79 a month** at AWS list price." in text
    assert "| `aws_lambda_function.resize` (function) | `infra/main.tf`, line 57 | Functions over 512 MB **Blocks the merge.** |" in text
    assert "| `aws_lb.web` (load balancer) | $17.45 | removed | -$17.45 |" in text and "| **All priced resources** | | | **+$449.79** |" in text
    assert "- `aws_ebs_volume.data`: gp3 at the same size is about $4.56 a month less." in text and "1 policy needs a running resource and is checked after deployment." in text
    odd = {**found, "new_breaches": [{**found["new_breaches"][0], "id": "a`|b\n<script>", "file": "x/[click](http://bad)|.tf", "text": PR_RULES[3]["text"]}]}
    row = [line for line in code_check.comment(odd).split("\n") if line.startswith("| `a")][0]
    assert row.count("|") == 4 and "<" not in row and "](" not in row and "Disks need an owner b tag /b x" in row  # neither the code nor a policy's words can add a column, a link or a tag
    quiet = code_check.comment(code_check.pull_request(head, head, [], {}, priced(AFTER), "us-east-1", policy_costs.money))
    assert "passed" in quiet and "**This change adds no policy breach.** It does not change the monthly cost of what can be priced." in quiet and "####" not in quiet
    assert code_check.annotations(found)[1] == {"file": "infra/main.tf", "line": 57, "level": "error", "message": "aws_lambda_function.resize: Functions over 512 MB"}


def test_what_a_pipeline_sends_is_checked_before_it_is_read():
    good = {"version": 1, "repository": "acme/shop", "pull_request": 7, "base": {"files": BEFORE}, "head": {"files": AFTER}}
    assert code_check.request(good) == ("acme/shop", 7, BEFORE, AFTER) and code_check.request({**good, "pull_request": None})[1] is None
    for wrong in ("x", {**good, "version": 2}, {**good, "repository": "acme"}, {**good, "repository": "acme/shop/../x"}, {**good, "pull_request": "7"}, {**good, "extra": 1}, {**good, "head": {}},
                  {**good, "head": {"files": {"../etc/passwd": "x"}}}, {**good, "head": {"files": {"/abs.tf": "x"}}}, {**good, "head": {"files": {"a.tf": 5}}}, {**good, "base": {"files": {"a.tf": "x" * 300_001}}},
                  {**good, "head": {"files": {f"{n}.tf": "x" * 200_000 for n in range(8)}}}, {**good, "head": {"files": {f"{n}.tf": "" for n in range(401)}}}, {**good, "head": {"files": {}, "plan": {}}}):
        with pytest.raises(ValueError):
            code_check.request(wrong)


def test_a_key_is_shown_once_kept_as_a_hash_limited_and_gone_when_revoked(tmp_path):
    conn = store.connect(str(tmp_path / "keys.sqlite"))
    now = datetime(2026, 12, 20, 10, tzinfo=timezone.utc)
    made = pipeline_keys.create(conn, " terraformcodeblocks ", "eswanth", now)
    key = made["key"]
    assert key.startswith("clk_") and len(key) >= 44 and made["name"] == "terraformcodeblocks" and made["hint"] == key[-4:]
    assert key not in repr([dict(r) for r in conn.execute("SELECT * FROM pipeline_keys")]) and key[4:] not in repr([dict(r) for r in conn.execute("SELECT * FROM pipeline_keys")])
    found = pipeline_keys.verify(conn, key)
    assert found["name"] == "terraformcodeblocks" and all(pipeline_keys.verify(conn, wrong) is None for wrong in (key + "x", key[:-1] + ("a" if key[-1] != "a" else "b"), "clk_", "", None, 5, key.upper()))
    for minute in range(pipeline_keys.PER_HOUR):
        assert pipeline_keys.within_limit(conn, found, now + timedelta(seconds=minute))
        pipeline_keys.used(conn, found, "acme/shop", "pass", now + timedelta(seconds=minute))
    assert not pipeline_keys.within_limit(conn, found, now + timedelta(minutes=30)) and pipeline_keys.within_limit(conn, found, now + timedelta(minutes=61))
    listed = pipeline_keys.listing(conn, now + timedelta(hours=1))
    assert (listed[0]["uses_30_days"], listed[0]["last_used_at"][:13], listed[0]["created_by"], "key" in listed[0], "key_hash" in listed[0]) == (pipeline_keys.PER_HOUR, "2026-12-20T10", "eswanth", False, False)
    pipeline_keys.used(conn, found, "acme/shop", "pass", now + timedelta(days=pipeline_keys.KEEP_DAYS + 1))
    assert conn.execute("SELECT count(*) FROM pipeline_key_uses").fetchone()[0] == 1  # older uses are dropped
    assert pipeline_keys.revoke(conn, listed[0]["id"]) and not pipeline_keys.revoke(conn, listed[0]["id"]) and not pipeline_keys.revoke(conn, "1") and pipeline_keys.verify(conn, key) is None
    for wrong in ("", "x" * 61, "bad\nname", None, "<b>"):
        with pytest.raises(pipeline_keys.KeyError_):
            pipeline_keys.create(conn, wrong, "eswanth")
    for n in range(pipeline_keys.MAX_KEYS):
        pipeline_keys.create(conn, f"key {n}", "eswanth")
    with pytest.raises(pipeline_keys.KeyError_):
        pipeline_keys.create(conn, "one too many", "eswanth")


def test_the_pipeline_route_takes_a_key_and_the_key_opens_nothing_else(server, monkeypatch):  # noqa: F811
    from costlens import server as app
    body = {"version": 1, "repository": "acme/shop", "pull_request": 7, "base": {"files": BEFORE}, "head": {"files": AFTER}}
    assert call(server, "POST", "/pipeline/code-check", body)[0] == 401 and call(server, "POST", "/pipeline/code-check", body, {"Authorization": "Bearer clk_" + "a" * 48})[0] == 401
    status, made, _ = call(server, "POST", "/api/govern/code/keys", {"name": "shop"})
    assert status == 201 and made["keys"][0]["name"] == "shop" and "key" not in made["keys"][0]
    key = {"Authorization": "Bearer " + made["key"]}
    assert call(server, "POST", "/api/govern/code/keys", {"name": ""})[0] == 400 and call(server, "GET", "/api/govern/code/keys")[1]["keys"][0]["hint"] == made["key"][-4:]
    spec = {"service": "lambda", "any_of": [[{"field": "memory_size", "op": "gt", "value": "512"}]]}
    monkeypatch.setattr(app.cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(app.cloud_app, "governance", lambda: {"state": "ok", "registered_accounts": [], "violations": [], "guardrails": [], "policies": [], "totals": {}})
    monkeypatch.setattr(app.cloud_app, "compile_policy", lambda text: spec)
    monkeypatch.setattr(app.cloud_app, "code_prices", lambda asks: [{**PRICES, ("ec2", "ap-south-1", "m5.2xlarge"): "0.404"}.get((a["what"], a["region"], a.get("size", ""))) for a in asks])
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    assert call(server, "POST", "/api/govern/rules", {"instruction": "Functions over 512 MB"})[0] == 200
    monkeypatch.setattr(app.login, "enabled", lambda: True)  # from here on sign-in is required and nobody is signed in, as in a pipeline
    monkeypatch.setattr(app.login, "claims", lambda headers: None)
    assert call(server, "GET", "/api/govern/code", headers=key)[0] == 401 and call(server, "GET", "/api/govern/code/keys", headers=key)[0] == 401  # the key opens no page and no other route
    status, found, _ = call(server, "POST", "/pipeline/code-check", body, key)
    assert status == 200 and found["result"] == "warn" and found["summary"] == {"new_breaches": 1, "fixed": 0, "not_known": 0, "avoided": 0, "monthly_change": "+$449.79", "resources": 13}
    assert found["markdown"].startswith(code_check.MARK) and found["annotations"] == [{"file": "infra/main.tf", "line": 57, "level": "warning", "message": "aws_lambda_function.resize: Functions over 512 MB"}]
    assert "hunter2" not in repr(found) and call(server, "POST", "/pipeline/code-check", {**body, "version": 9}, key)[0] == 400
    assert call(server, "POST", "/pipeline/code-check", body, {**key, "Content-Type": "text/plain"})[0] == 415
    monkeypatch.undo()
    rule_key = policy_language.key_for(spec)
    assert call(server, "POST", "/api/govern/code/modes", {"rule_key": rule_key, "mode": "stop"})[0] == 400 and call(server, "POST", "/api/govern/code/modes", {"rule_key": "v1:nobody", "mode": "block"})[0] == 400
    assert call(server, "POST", "/api/govern/code/modes", {"rule_key": rule_key, "mode": "block"})[1] == {"mode": "block"}
    assert call(server, "POST", "/pipeline/code-check", body, key)[1]["result"] == "fail"
    listed = call(server, "GET", "/api/govern/code/keys")[1]["keys"]
    assert listed[0]["uses_30_days"] == 2 and call(server, "POST", "/api/govern/code/keys/revoke", {"id": listed[0]["id"]})[1]["keys"][0]["revoked_at"]
    assert call(server, "POST", "/pipeline/code-check", body, key)[0] == 401 and call(server, "POST", "/api/govern/code/keys/revoke", {"id": listed[0]["id"]})[0] == 400


# ---- credit to developers ----
from costlens.agent import code_credit  # noqa: E402

FIXED_UP = {"infra/main.tf": AFTER["infra/main.tf"].replace('volume_type = "gp2"\n    volume_size = 100', 'volume_type = "gp3"\n    volume_size = 100').replace("memory_size   = 1024", "memory_size   = 512")
            .replace('size              = 200   # GiB', 'size              = 200\n  type = "gp3"')}


def checked(base, head, modes=None):
    return code_check.pull_request(code_check.read(base)[0], code_check.read(head)[0], PR_RULES[:3], modes or {}, priced(BEFORE, AFTER, FIXED_UP), "us-east-1", policy_costs.money)


def test_a_flagged_breach_that_a_later_push_removes_is_avoided_and_each_resource_is_counted_once(tmp_path):
    conn = store.connect(str(tmp_path / "credit.sqlite"))
    first = code_credit.record(conn, "acme/shop", 7, "asha", checked(BEFORE, AFTER))
    assert first["avoided"] == [] and first["saved_nanos"] == 0 and sorted(f["id"] for f in first["flagged"].values()) == ["aws_ebs_volume.data", "aws_lambda_function.resize"]
    again = code_credit.record(conn, "acme/shop", 7, "asha", checked(BEFORE, AFTER))  # the same push checked twice changes nothing
    assert again["avoided"] == [] and conn.execute("SELECT count(*) FROM code_pulls").fetchone()[0] == 1
    found = checked(BEFORE, FIXED_UP)
    assert found["new_breaches"] == [] and [f["id"] for f in found["fixed"]] == ["aws_instance.api root disk"]  # the root disk was gp2 on the base branch too: that one is fixed, not avoided
    credit = code_credit.record(conn, "acme/shop", 7, "", found)
    assert [(a["id"], a["text"]) for a in credit["avoided"]] == [("aws_ebs_volume.data", "Mark all gp2 volumes as non-compliant"), ("aws_lambda_function.resize", "Functions over 512 MB")]
    assert credit["fixed"] == 1 and credit["saved_nanos"] == 4_560_000_000 + 4_560_000_000  # the data disk and the two root disks, each gp2 to gp3; the function is billed by use
    text = code_check.comment(found, credit)
    assert "#### Avoided since the first check" in text and "CostLens flagged 2 breaches on this pull request that a later push removed. That is about **$9.12 a month** less at AWS list price." in text
    row = dict(conn.execute("SELECT * FROM code_pulls").fetchone())
    assert (row["author"], row["state"], row["avoided"], row["fixed"], row["saved_nanos"], row["new_breaches"]) == ("asha", "open", 2, 1, 9_120_000_000, 0)  # a check without a name keeps the name
    view = code_credit.view(conn, policy_costs.money)
    assert view["developers"] == [{"developer": "asha", "merged": 0, "open": 1, "avoided": 0, "fixed": 0, "saved_nanos": 0, "saved_display": "$0.00"}] and view["pulls"][0]["saved_display"] == "$9.12"  # nothing counts before the merge
    assert not code_credit.close(conn, "acme/shop", 8, True) and code_credit.close(conn, "acme/shop", 7, True) and not code_credit.close(conn, "acme/shop", 7, False)
    code_credit.record(conn, "acme/shop", 9, "ravi", checked(BEFORE, AFTER))
    code_credit.close(conn, "acme/shop", 9, False)
    view = code_credit.view(conn, policy_costs.money)
    assert [(d["developer"], d["merged"], d["avoided"], d["fixed"], d["saved_display"]) for d in view["developers"]] == [("asha", 1, 2, 1, "$9.12"), ("ravi", 0, 0, 0, "$0.00")]
    assert (view["saved_display"], view["merged"], view["open"]) == ("$9.12", 1, 0) and {p["number"]: p["state"] for p in view["pulls"]} == {7: "merged", 9: "closed"}
    removed = code_credit.worked_out(checked(BEFORE, {"infra/main.tf": "# everything was removed\n"}), first["flagged"])  # a flagged resource that is gone saves its whole price
    assert {a["id"] for a in removed["avoided"]} == {"aws_ebs_volume.data", "aws_lambda_function.resize"} and removed["saved_nanos"] >= 22_800_000_000


def test_the_pipeline_says_who_opened_the_pull_request_and_when_it_is_merged(server, monkeypatch):  # noqa: F811
    from costlens import server as app
    key = {"Authorization": "Bearer " + call(server, "POST", "/api/govern/code/keys", {"name": "shop"})[1]["key"]}
    monkeypatch.setattr(app.cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(app.cloud_app, "governance", lambda: {"state": "ok", "registered_accounts": [], "violations": [], "guardrails": [], "policies": [], "totals": {}})
    monkeypatch.setattr(app.cloud_app, "compile_policy", lambda text: {"service": "ebs", "any_of": [[{"field": "volume_type", "op": "eq", "value": "gp2"}]]})
    monkeypatch.setattr(app.cloud_app, "code_prices", lambda asks: [PRICES.get((a["what"], a["region"], a.get("size", ""))) for a in asks])
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    assert call(server, "POST", "/api/govern/rules", {"instruction": "No gp2 disks"})[0] == 200
    body = {"version": 1, "repository": "acme/shop", "pull_request": 7, "author": "asha", "base": {"files": BEFORE}, "head": {"files": AFTER}}
    assert call(server, "POST", "/pipeline/code-check", body, key)[1]["summary"]["avoided"] == 0
    for wrong in ({**body, "author": "not a name!"}, {**body, "event": "deleted"}, {**body, "merged": "yes"}, {"version": 1, "repository": "acme/shop", "event": "closed"}):
        assert call(server, "POST", "/pipeline/code-check", wrong, key)[0] == 400
    status, made, _ = call(server, "POST", "/pipeline/code-check", {**body, "head": {"files": FIXED_UP}}, key)
    assert status == 200 and made["result"] == "pass" and made["summary"]["avoided"] == 1 and "#### Avoided since the first check" in made["markdown"]
    assert call(server, "GET", "/api/govern/code/credit")[1]["developers"][0]["merged"] == 0
    closed = call(server, "POST", "/pipeline/code-check", {"version": 1, "repository": "acme/shop", "pull_request": 7, "author": "asha", "event": "closed", "merged": True}, key)
    assert closed[0] == 200 and closed[1] == {"result": "pass", "closed": True, "merged": True, "markdown": "", "annotations": []}
    view = call(server, "GET", "/api/govern/code/credit")[1]
    assert [(d["developer"], d["merged"], d["avoided"], d["fixed"], d["saved_display"]) for d in view["developers"]] == [("asha", 1, 1, 1, "$9.12")] and view["pulls"][0]["state"] == "merged"
