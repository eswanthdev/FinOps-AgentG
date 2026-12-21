// The GitHub Action gathers the files that can declare AWS resources, before and after a change, and nothing else.
const test = require("node:test");
const assert = require("node:assert");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { execFileSync } = require("child_process");
const action = require("../pull-request-check/check.js");

test("the files before and after a change are gathered, and only those that can declare AWS resources", () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "costlens-check-"));
  const git = (...args) => execFileSync("git", args, { cwd: root, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
  const write = (name, text) => { fs.mkdirSync(path.dirname(path.join(root, name)), { recursive: true }); fs.writeFileSync(path.join(root, name), text); };
  git("init", "-q", ".");
  write("infra/main.tf", 'resource "aws_ebs_volume" "a" {\n  size = 5\n}\n');
  write("stack.yaml", "Resources:\n  B:\n    Type: AWS::S3::Bucket\n");
  write("app/package.json", '{"a": 1}');
  write("docs/notes.yaml", "title: nothing about resources");
  write("node_modules/x/main.tf", 'resource "x" "y" {}');
  write(".github/workflows/ci.yml", "on: pull_request");
  git("add", "-A");
  git("-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "-m", "base");
  const base = git("rev-parse", "HEAD").trim();
  write("infra/main.tf", 'resource "aws_ebs_volume" "a" {\n  size = 50\n}\n');
  write("infra/new.tf", 'resource "aws_eip" "n" {}');
  write("infra/big.tf", "#".repeat(300001));
  fs.rmSync(path.join(root, "stack.yaml"));
  fs.symlinkSync("/etc/passwd", path.join(root, "infra/link.tf"));
  const head = action.now(root, "."), before = action.before(root, base, ".");
  assert.deepStrictEqual(Object.keys(head.files), ["infra/main.tf", "infra/new.tf"]);  // no package file, no notes, no vendored code, no link, nothing too large
  assert.deepStrictEqual(Object.keys(before.files), ["infra/main.tf", "stack.yaml"]);
  assert.ok(before.files["infra/main.tf"].includes("size = 5\n") && head.files["infra/main.tf"].includes("size = 50"));
  assert.deepStrictEqual(Object.keys(action.before(root, base, "./infra/").files), ["infra/main.tf"]);  // one folder only
  assert.deepStrictEqual(Object.keys(action.now(root, "infra").files), ["infra/main.tf", "infra/new.tf"]);
  assert.strictEqual(action.MARK, "<!-- costlens-code-check -->");
  fs.rmSync(root, { recursive: true, force: true });
});
