const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function setup() {
  function h(tag, attrs, ...children) {
    return { tag, attrs, children: children.flat(Infinity).filter(child => child != null && child !== false) };
  }
  const window = { CostLensUI: { h } };
  const script = fs.readFileSync(path.join(__dirname, "..", "costlens", "web", "optimize.js"), "utf8")
    .replace('window.CostLensOptimize =', 'render = () => {}; window.testOptimize = { nav, v2 }; window.CostLensOptimize =');
  vm.runInNewContext(script, { window, document: {} });
  return window.testOptimize;
}

const data = { tabs: [
  { key: "ec2", label: "EC2", recommendation_count: 100 },
  { key: "s3", label: "S3", recommendation_count: 0 },
] };

test("service selector includes the overview and every service with its count", () => {
  const { nav } = setup();
  const navigation = nav(data);
  const selector = navigation.children[0].children[1];
  assert.equal(selector.tag, "select");
  assert.equal(selector.attrs.id, "opt-service-select");
  assert.equal(selector.value, "overview");
  assert.deepEqual(Array.from(selector.children, option => option.attrs.value), ["overview", "service:ec2", "service:s3"]);
  assert.equal(selector.children[1].attrs.text, "EC2 (100)");
  assert.equal(selector.children[2].attrs.text, "S3");
});

test("choosing a service resets filters", () => {
  const { nav, v2 } = setup();
  v2.source = "aws_native";
  v2.component = "storage";
  v2.open.add("finding");
  const navigation = nav(data);
  const selector = navigation.children[0].children[1];
  selector.attrs.onchange({ target: { value: "service:ec2" } });
  assert.equal(v2.view, "service:ec2");
  assert.equal(v2.source, "all");
  assert.equal(v2.component, "all");
  assert.equal(v2.open.size, 0);
  assert.equal(nav(data).children[0].children[1].value, "service:ec2");
  assert.equal(navigation.children.length, 1);  // commitments have their own page in the sidebar
});
