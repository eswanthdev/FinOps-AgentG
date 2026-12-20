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
