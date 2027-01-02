const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function setup() {
  function h(tag, attrs, ...children) {
    return { tag, attrs, style: {}, children: children.flat(Infinity).filter(child => child != null && child !== false) };
  }
  const window = { CostLensUI: { h } };
  const script = fs.readFileSync(path.join(__dirname, "..", "costlens", "web", "optimize.js"), "utf8")
    .replace('window.CostLensOptimize =', 'render = () => {}; window.testOptimize = { nav, v2 }; window.CostLensOptimize =');
  vm.runInNewContext(script, { window, document: {} });
  return window.testOptimize;
}

const sections = [
  { id: "compute", name: "Compute", services: [{ key: "ec2", component: null, name: "EC2" }] },
  { id: "storage", name: "Storage", services: [{ key: "ec2_other", component: "EBS volumes", name: "Disks" }, { key: "s3", component: null, name: "S3" }] },
  { id: "network", name: "Network", services: [{ key: "ec2_other", component: "Public IPv4", name: "Public IP addresses" }] },
];
const text = button => button.children.filter(c => typeof c === "string").join("");
const on = row => Array.from(row.children).filter(b => b.attrs["aria-pressed"] === "true").map(text);

test("the kinds of service come first, and their services follow when one is open", () => {
  const { nav, v2 } = setup();
  const all = nav({ view: "overview", sections });
  assert.equal(all.children.length, 1);
  assert.deepEqual(Array.from(all.children[0].children, text), ["All", "Compute", "Storage", "Network"]);
  assert.deepEqual(on(all.children[0]), ["All"]);
  v2.source = "aws_native";
  v2.open.add("finding");
  all.children[0].children[2].attrs.onclick();
  assert.equal(v2.view, "section:storage");
  assert.equal(v2.source, "all");
  assert.equal(v2.open.size, 0);
  const storage = nav({ view: "section", section: sections[1], sections });
  assert.deepEqual(Array.from(storage.children[1].children, text), ["All storage", "Disks", "S3"]);
  assert.deepEqual([on(storage.children[0]), on(storage.children[1])], [["Storage"], ["All storage"]]);
});

test("a part of EC2-Other opens in the kind of service it belongs to", () => {
  const { nav, v2 } = setup();
  const network = nav({ view: "section", section: sections[2], sections });
  network.children[1].children[1].attrs.onclick();
  assert.equal(v2.view, "service:ec2_other");
  assert.equal(v2.component, "Public IPv4");
  const open = nav({ view: "service", service: { key: "ec2_other" }, sections });
  assert.deepEqual([on(open.children[0]), on(open.children[1])], [["Network"], ["Public IP addresses"]]);
});
