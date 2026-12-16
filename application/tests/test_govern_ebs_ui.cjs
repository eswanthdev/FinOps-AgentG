const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function setup() {
  function h(tag, attrs, ...children) {
    return { tag, attrs, children: children.flat(Infinity).filter(child => child != null && child !== false),
      replaceChildren(...items) { this.children = items; },
      appendChild(item) { this.children.push(item); } };
  }
  const window = { CostLensUI: { h } };
  const script = fs.readFileSync(path.join(__dirname, "..", "costlens", "web", "govern.js"), "utf8")
    .replace("window.CostLensGovern =", "window.testGovern = { ruleEditor, resourceRows }; window.CostLensGovern =");
  vm.runInNewContext(script, { window, document: {} });
  return window.testGovern;
}

function texts(node) {
  if (typeof node === "string") return [node];
  return [node.attrs?.text, ...(node.children || []).flatMap(texts)].filter(Boolean);
}

test("resource checks show each volume's own account, region and observation", () => {
  const { resourceRows } = setup();
  const rows = resourceRows({ volume_checks: { source: "CUR storage usage", as_of: "2026-10-31", volumes: [
    { volume_id: "vol-1", account: "123", region: "eu-west-1", observed_at: "2026-10-30",
      volume_type: "gp2", gp2_rule: "Non-compliant", attachment_rule: "Unknown" },
  ] } });
  assert.equal(rows[0].account, "123");
  assert.equal(rows[0].region, "eu-west-1");
  assert.equal(rows[0].status, "Non-compliant");
  assert.match(rows[0].evidence, /2026-10-30.*gp2/);
  assert.equal(rows[1].status, "Unknown");
});

test("guardrail shows partial coverage instead of passing when results are truncated", () => {
  const { ruleEditor } = setup();
  const editor = ruleEditor([{ instruction: "Avoid gp2", checked: 1, failed: [], unknown: 0,
    truncated: true, total_observed: 5, limitation: "Billing evidence is incomplete." }], () => {});
  const displayed = texts(editor.list).join(" ");
  assert.match(displayed, /Partial coverage/);
  assert.match(displayed, /Only 1 of 5 volumes/);
  assert.match(displayed, /Billing evidence is incomplete/);
});

test("guardrails distinguish no resources, missing evidence and partial failures", () => {
  const { ruleEditor } = setup();
  const editor = ruleEditor([
    { instruction: "Empty", checked: 0, failed: [], unknown: 0, status: "evaluated" },
    { instruction: "Unknown", checked: 0, failed: [], unknown: 0, status: "awaiting_evidence", truncated: true },
    { instruction: "ELB", checked: 1, failed: ["lb-1 (123, eu-west-1)"], unknown: 0,
      truncated: true, limitation: "Target groups unavailable." },
  ], () => {});
  const displayed = texts(editor.list).join(" ");
  assert.match(displayed, /No resources found in the registered scope/);
  assert.match(displayed, /Awaiting evidence/);
  assert.match(displayed, /Inventory coverage is incomplete/);
  assert.match(displayed, /lb-1 \(123, eu-west-1\) · Non-compliant/);
  assert.match(displayed, /Target groups unavailable/);
});
