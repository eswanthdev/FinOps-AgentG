const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function parse(message) {
  const window = { CostCharts: {} };
  const document = { addEventListener() {} };
  const app = fs.readFileSync(path.join(__dirname, "..", "costlens", "web", "app.js"), "utf8")
    .replace('document.addEventListener("DOMContentLoaded", boot);',
      'window.testCostBreakdown = parseCostBreakdown;');
  vm.runInNewContext(app, { window, document });
  return window.testCostBreakdown(message);
}

test("parses a complete usage-type breakdown and reconciles the total", () => {
  const result = parse([
    "AmazonFSx costs for October 2026 by usage type:",
    "**Total: $2,227.51**",
    "Breakdown:",
    "- **(untagged)**: $355.66",
    "- **EUC1-BackupUsage**: $1,358.83",
    "- **EUC1-Storage:HDD**: $441.60",
    "- **EUC1-ThroughputCapacity**: $71.24",
    "- **EUN1-BackupUsage.MultiAZ**: $0.18",
    "Billing finality is unknown for October.",
  ].join("\n"));

  assert.equal(result.totalCents, 222751);
  assert.equal(result.listedCents, 222751);
  assert.equal(result.unitemizedCents, 0);
  assert.equal(result.groupLabel, "usage type");
  assert.equal(result.periodLabel, "October 2026");
  assert.equal(result.entries[0].name, "EUC1-BackupUsage");
  assert.equal(result.billingFinalityUnknown, true);
});

test("keeps a partial service list distinct from its derived balance", () => {
  const result = parse([
    "Cost by service for October 2026:",
    "Total October cost: $142,732.38",
    "Breakdown:",
    "- **AmazonEC2**: $63,022.28",
    "- **AWSSupportEnterprise**: $7,853.35",
  ].join("\n"));

  assert.equal(result.groupLabel, "service");
  assert.equal(result.listedCents, 7087563);
  assert.equal(result.unitemizedCents, 7185675);
});

test("rejects text without an explicit total and itemized breakdown", () => {
  assert.equal(parse("AmazonFSx costs increased to $2,227.51."), null);
});

test("rejects duplicate entries and entries that exceed the declared total", () => {
  const duplicate = parse([
    "Cost by service for October 2026",
    "Total: $20.00",
    "Breakdown:",
    "- AmazonEC2: $10.00",
    "- **AmazonEC2**: $5.00",
  ].join("\n"));
  const exceedsTotal = parse([
    "Cost by service for October 2026",
    "Total: $10.00",
    "Breakdown:",
    "- AmazonEC2: $12.00",
  ].join("\n"));

  assert.equal(duplicate, null);
  assert.equal(exceedsTotal, null);
});
