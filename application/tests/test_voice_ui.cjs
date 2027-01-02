const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

class Element extends EventTarget {
  constructor() {
    super();
    this.attributes = {};
    this.disabled = false;
    this.textContent = "";
    this.value = "";
    this.selectionStart = 0;
    this.selectionEnd = 0;
    this.maxLength = 500;
  }
  setAttribute(name, value) { this.attributes[name] = value; }
  setRangeText(text, start, end) {
    this.value = this.value.slice(0, start) + text + this.value.slice(end);
    this.selectionStart = this.selectionEnd = start + text.length;
  }
  click() { if (!this.disabled) this.dispatchEvent(new Event("click")); }
}

function setup({ supported = true, secure = true } = {}) {
  const button = new Element(), status = new Element(), textarea = new Element();
  const sessions = [];
  class Recognition {
    constructor() { sessions.push(this); }
    start() { this.started = true; if (this.onstart) this.onstart(); }
    stop() { this.stopped = true; }
    abort() { this.aborted = true; }
  }
  const window = new EventTarget();
  window.isSecureContext = secure;
  if (supported) window.SpeechRecognition = Recognition;
  const document = {
    documentElement: { lang: "en" },
    getElementById: id => ({ voiceBtn: button, voiceStatus: status })[id],
    addEventListener() {},
  };
  const app = fs.readFileSync(path.join(__dirname, "..", "costlens", "web", "app.js"), "utf8")
    .replace('document.addEventListener("DOMContentLoaded", boot);',
      'window.testVoice = { wireVoice, cancel: () => cancelVoice() };');
  vm.runInNewContext(app, { window, document, navigator: { language: "en-US" }, Event });
  window.testVoice.wireVoice(textarea);
  return { button, status, textarea, sessions, cancel: window.testVoice.cancel };
}

function result(text, isFinal = true) {
  const entry = [{ transcript: text }];
  entry.isFinal = isFinal;
  return entry;
}

test("inserts final speech at the cursor without submitting or duplicating it", () => {
  const { button, status, textarea, sessions } = setup();
  textarea.value = "Show costs";
  textarea.selectionStart = textarea.selectionEnd = textarea.value.length;
  let changes = 0;
  textarea.addEventListener("input", () => changes++);
  button.click();
  const recognition = sessions[0];
  assert.equal(recognition.started, true);
  assert.equal(recognition.interimResults, true);
  assert.equal(button.attributes["aria-pressed"], "true");
  recognition.onresult({ resultIndex: 0, results: [result("for EC2")] });
  recognition.onresult({ resultIndex: 0, results: [result("for EC2"), result("last month")] });
  assert.equal(textarea.value, "Show costs for EC2 last month");
  assert.equal(changes, 2);
  button.click();
  assert.equal(recognition.stopped, true);
  assert.equal(button.disabled, true);
  recognition.onend();
  assert.equal(button.disabled, false);
  assert.match(status.textContent, /Review your text/);
});

test("updates interim speech in place, then replaces it with final speech", () => {
  const { button, textarea, sessions } = setup();
  textarea.value = "Show costs today";
  textarea.selectionStart = 11;
  textarea.selectionEnd = textarea.value.length;
  button.click();
  const recognition = sessions[0];
  recognition.onresult({ resultIndex: 0, results: [result("last", false)] });
  assert.equal(textarea.value, "Show costs last");
  recognition.onresult({ resultIndex: 0, results: [result("last week", false)] });
  assert.equal(textarea.value, "Show costs last week");
  recognition.onresult({ resultIndex: 0, results: [result("last month")] });
  assert.equal(textarea.value, "Show costs last month");
  recognition.onresult({ resultIndex: 1, results: [result("last month"), result("by service", false)] });
  assert.equal(textarea.value, "Show costs last month by service");
  recognition.onresult({ resultIndex: 1, results: [result("last month"), result("by account")] });
  assert.equal(textarea.value, "Show costs last month by account");
});

test("typing while listening preserves edits and cancels late speech", () => {
  const { button, textarea, sessions, status } = setup();
  button.click();
  const recognition = sessions[0];
  recognition.onresult({ resultIndex: 0, results: [result("show cost", false)] });
  textarea.value = "show EC2 cost";
  textarea.dispatchEvent(new Event("input"));
  assert.equal(recognition.aborted, true);
  assert.match(status.textContent, /stopped while editing/);
  recognition.onresult({ resultIndex: 0, results: [result("late")] });
  assert.equal(textarea.value, "show EC2 cost");
});

test("revises interim text even if it temporarily exceeds the limit", () => {
  const { button, textarea, sessions, status } = setup();
  textarea.value = "x".repeat(494);
  textarea.selectionStart = textarea.selectionEnd = 494;
  button.click();
  const recognition = sessions[0];
  recognition.onresult({ resultIndex: 0, results: [result("too many words", false)] });
  assert.equal(textarea.value.length, 500);
  assert.equal(recognition.stopped, undefined);
  assert.match(status.textContent, /limited to 500/);
  recognition.onresult({ resultIndex: 0, results: [result("tiny")] });
  assert.equal(textarea.value, "x".repeat(494) + " tiny");
});

test("cancellation prevents late results from changing the question", () => {
  const { button, textarea, sessions, cancel } = setup();
  button.click();
  const recognition = sessions[0];
  cancel();
  assert.equal(recognition.aborted, true);
  recognition.onresult({ resultIndex: 0, results: [result("late result")] });
  recognition.onend();
  assert.equal(textarea.value, "");
  assert.equal(button.attributes["aria-pressed"], "false");
});

test("reports microphone errors and allows retry", () => {
  const { button, status, sessions } = setup();
  button.click();
  sessions[0].onerror({ error: "not-allowed" });
  assert.match(status.textContent, /access was denied/);
  button.click();
  assert.equal(sessions.length, 2);
});

test("enforces the question length limit", () => {
  const { button, status, textarea, sessions } = setup();
  textarea.value = "x".repeat(498);
  textarea.selectionStart = textarea.selectionEnd = 498;
  button.click();
  sessions[0].onresult({ resultIndex: 0, results: [result("many words")] });
  assert.equal(textarea.value.length, 500);
  assert.equal(sessions[0].stopped, true);
  sessions[0].onend();
  assert.match(status.textContent, /500-character limit/);
});

test("explains unsupported browsers and insecure contexts", () => {
  const unsupported = setup({ supported: false });
  assert.equal(unsupported.button.disabled, true);
  assert.match(unsupported.status.textContent, /not supported/);
  const insecure = setup({ secure: false });
  assert.equal(insecure.button.disabled, true);
  assert.match(insecure.status.textContent, /HTTPS or localhost/);
});
