"""Terraform code from a connected GitHub repository, drawn like a CloudFormation stack. Read-only: resources and references only."""
import io
import json
import tarfile

import pytest

from costlens.query import terraform
from costlens.workflow import repositories

from .test_server import call, server  # noqa: F401 - fixtures

MAIN = '''
terraform { required_version = ">= 1.5" }
# resource "aws_instance" "commented_out" {}
resource "aws_apigatewayv2_api" "http" { name = "shop" }
resource "aws_lambda_permission" "api" {
  function_name = aws_lambda_function.web.function_name
  source_arn    = "${aws_apigatewayv2_api.http.execution_arn}/*/*"
}
resource "aws_lambda_function" "web" {
  role = aws_iam_role.web.arn
  environment { variables = { TABLE = aws_dynamodb_table.orders.name, NOTE = "a } brace in text, and password=never-shown" } }
}
resource "aws_iam_role" "web" { name = "web" }
resource "aws_iam_role_policy" "web" {
  role   = aws_iam_role.web.id
  policy = jsonencode({ Statement = [{ Resource = "${module.uploads.s3_bucket_arn}/*" }] })
}
resource "aws_dynamodb_table" "orders" { name = "orders" }
data "aws_caller_identity" "current" {}
resource "random_pet" "name" {}
module "uploads" {
  source = "terraform-aws-modules/s3-bucket/aws"
  bucket = "shop-uploads"
}
module "web_role_extra" { source = "terraform-aws-modules/iam/aws//modules/iam-policy" }
'''
NETWORK = 'module "vpc" { source = "git::https://github.com/acme/terraform-aws-vpc.git?ref=v5" }\nresource "aws_eip" "nat" { vpc = true }\n'
FILES = {"main.tf": MAIN, "modules/network/main.tf": NETWORK, "docs/readme.md": "resource \"aws_instance\" \"x\" {}", "big.tf": "x" * 400_000}


def test_resources_modules_and_mentions_are_read_from_the_code():
    found = terraform.folders(FILES)
    assert sorted(found) == ["", "modules/network"]
    shown = {r["logical"]: (r["label"], r["kind"], r["hidden"]) for r in found[""]["resources"]}
    assert shown == {"aws_apigatewayv2_api.http": ("http", "API", False), "aws_lambda_permission.api": ("api", "lambda permission", True), "aws_lambda_function.web": ("web", "function", False),
                     "aws_iam_role.web": ("web", "iam role", True), "aws_iam_role_policy.web": ("web", "iam role policy", True), "aws_dynamodb_table.orders": ("orders", "table", False),
                     "module.uploads": ("uploads", "bucket", False), "module.web_role_extra": ("web_role_extra", "module", True)}  # no data source, no other provider, nothing commented out
    assert found[""]["refs"] == [("aws_iam_role_policy.web", "aws_iam_role.web"), ("aws_iam_role_policy.web", "module.uploads"), ("aws_lambda_function.web", "aws_dynamodb_table.orders"),
                                 ("aws_lambda_function.web", "aws_iam_role.web"), ("aws_lambda_permission.api", "aws_apigatewayv2_api.http"), ("aws_lambda_permission.api", "aws_lambda_function.web")]
    assert "never-shown" not in json.dumps(found)
    assert [(r["label"], r["kind"]) for r in found["modules/network"]["resources"]] == [("nat", "public address"), ("vpc", "network")]
    assert terraform.module_kind("terraform-aws-modules/eks/aws")[0] == "container cluster" and terraform.module_kind("../modules/addons")[0] == "module" and terraform.module_kind("aws-ia/eks-blueprints-addons/aws")[0] == "module"


def archive(files, top="shop-abc123"):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for path, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"{top}/{path}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo(f"{top}/evil.tf")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        tar.addfile(link)
    return out.getvalue()


def test_a_repository_becomes_one_topology_per_terraform_folder():
    asked = []
    fetch = lambda repo: asked.append(repo) or archive(FILES)
    repo = repositories.parse({"repository": "https://github.com/acme/shop.git"})
    assert repo == {"owner": "acme", "name": "shop", "branch": "", "folder": ""} and repositories.parse({"repository": "acme/shop/tree/release/v2", "folder": "/infra/"})["branch"] == "release/v2"
    made = repositories.topologies(repo, fetch)
    assert [(t["name"], t["resources"]) for t in made] == [("acme/shop", 8), ("acme/shop/modules/network", 2)]
    assert made[0]["description"] == "A function behind an API, using a bucket and a table. 8 resources in the Terraform folder acme/shop, 4 of them permissions and other glue that is not drawn."
    names = {b["id"]: b["label"] for b in made[0]["boxes"]}
    assert sorted(tuple(sorted(names[x] for x in e)) for e in made[0]["edges"]) == [("http", "web"), ("orders", "web"), ("uploads", "web")]  # the bucket through the role's policy
    assert repositories.terraform_files(archive(FILES), "modules/network").keys() == {"modules/network/main.tf"}
    assert set(repositories.terraform_files(archive(FILES))) == {"main.tf", "modules/network/main.tf"}  # not the link, the oversized file or the readme
    for bad in ({"repository": "acme"}, {"repository": "acme/shop", "branch": "../x"}, {"repository": "acme/shop; rm -rf"}, {"repository": "https://evil.example/acme/shop"}, {"repository": "acme/shop", "token": "x"}, "acme/shop"):
        with pytest.raises(repositories.RepositoryError):
            repositories.parse(bad)
    with pytest.raises(repositories.RepositoryError, match="could not be read as an archive"):
        repositories.terraform_files(b"not an archive")

    def refuse(repo):
        raise repositories.RepositoryError("GitHub did not give this repository.")
    found, unknown = repositories.read([repo, {"owner": "acme", "name": "private", "branch": "", "folder": ""}], lambda r: refuse(r) if r["name"] == "private" else archive(FILES))
    assert len(found) == 2 and found[0]["repository"] == "acme/shop" and unknown == ["acme/private: GitHub did not give this repository."]


def test_repositories_are_connected_listed_and_removed(server, monkeypatch):  # noqa: F811
    from costlens import server as app
    monkeypatch.setattr(app, "fetch_repository", lambda repo: archive(FILES))
    assert call(server, "GET", "/api/repositories")[1] == {"can_edit": True, "unknown": [], "repositories": [], "topologies": []}
    status, made, _ = call(server, "POST", "/api/repositories", {"repository": "acme/shop"})
    assert status == 201 and made["name"] == "acme/shop" and made["folders"] == 2
    assert call(server, "POST", "/api/repositories", {"repository": "acme/shop"})[1]["error"] == "This repository is already connected."
    assert call(server, "POST", "/api/repositories", {"repository": "not a repository"})[0] == 400
    status, listed, _ = call(server, "GET", "/api/repositories")
    assert [r["name"] for r in listed["repositories"]] == ["acme/shop"] and [t["name"] for t in listed["topologies"]] == ["acme/shop", "acme/shop/modules/network"] and listed["topologies"][0]["display"] is None
    monkeypatch.setattr(app, "fetch_repository", lambda repo: (_ for _ in ()).throw(repositories.RepositoryError("GitHub did not give this repository.")))
    assert call(server, "POST", "/api/repositories", {"repository": "acme/private"})[1]["error"] == "GitHub did not give this repository."  # nothing is kept when it cannot be read
    assert call(server, "GET", "/api/repositories")[1]["unknown"] == ["acme/shop: GitHub did not give this repository."]
    assert call(server, "DELETE", f"/api/repositories/{made['id']}", {})[0] == 200 and call(server, "DELETE", f"/api/repositories/{made['id']}", {})[0] == 404
    assert call(server, "GET", "/api/repositories")[1]["repositories"] == []


from .test_kpi_tracker import needs_browser  # noqa: E402
from .test_ui import app_url, browser, page  # noqa: E402,F401 - shared fixtures


@needs_browser
def test_connect_a_github_repository_on_the_topology_tab(page):  # noqa: F811
    import os
    made = repositories.topologies({"owner": "acme", "name": "shop", "branch": "", "folder": ""}, lambda repo: archive(FILES))
    shown = [{"name": t["name"], "repository": "acme/shop", "description": t["description"], "resources": t["resources"], "display": None, "boxes": t["boxes"], "edges": t["edges"]} for t in made]
    kept, sent = [], []

    def repos(route):
        if route.request.method == "POST":
            sent.append(json.loads(route.request.post_data))
            kept.append({"id": 1, "name": "acme/shop", "branch": "", "folder": "", "added_by": "me"})
            return route.fulfill(status=201, content_type="application/json", body=json.dumps({"id": 1, "name": "acme/shop", "folders": 2}))
        if route.request.method == "DELETE":
            kept.clear()
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"deleted": 1}))
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"can_edit": True, "unknown": [], "repositories": kept, "topologies": shown if kept else []}))
    page.route("**/api/topology**", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"account": "111111111111", "accounts": [{"id": "111111111111", "name": "shop-prod"}], "others": 0, "unknown": [], "topologies": []})))
    page.route("**/api/repositories**", repos)
    page.evaluate("window.CostLensUI.showView('memory')")
    page.locator(".mem-tabs").get_by_role("button", name="Topology").click()  # Topology is part of Memory
    page.get_by_text("No repository is connected.").wait_for()
    page.get_by_label("GitHub repository").fill("https://github.com/acme/shop")
    page.get_by_role("button", name="Connect GitHub repository").click()
    code = page.locator('[data-topology="acme/shop"]')
    code.wait_for()
    assert sent == [{"repository": "https://github.com/acme/shop"}] and page.locator('[data-repository="acme/shop"]').count() == 1
    assert "A function behind an API, using a bucket and a table." in code.inner_text() and "Terraform folder acme/shop" in code.inner_text()
    code.locator(".tp-row").click()
    assert code.locator("svg .tp-icon").evaluate_all("els => els.map(e => e.dataset.icon)") == ["API", "function", "bucket", "table"] and code.locator("svg .tp-lines path").count() == 3
    if os.environ.get("SHOTS"):
        for width in (1440, 390):
            page.set_viewport_size({"width": width, "height": 900})
            page.locator(".tp-code").scroll_into_view_if_needed()
            page.wait_for_timeout(300)
            page.screenshot(path=f"{os.environ['SHOTS']}/terraform-{width}.png")
        page.set_viewport_size({"width": 1280, "height": 900})
    page.get_by_role("button", name="Disconnect acme/shop").click()
    page.get_by_role("button", name="Disconnect acme/shop").click()
    page.get_by_text("No repository is connected.").wait_for()
    assert page.locator('[data-topology="acme/shop"]').count() == 0 and not page.errors
