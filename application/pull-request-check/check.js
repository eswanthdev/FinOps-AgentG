// The CostLens code check for a pull request. No packages: Node 20 or newer.
//
// It sends the Terraform files and CloudFormation templates of the pull request, before and after the change, to your CostLens.
// CostLens answers with the policy breaches the change adds and the change in monthly cost. Nothing is run and no plan or state is read.
"use strict";
const fs = require("fs");
const path = require("path");
const { execFileSync } = require("child_process");

const MAX_FILES = 400, MAX_FILE = 300000, MAX_SIDE = 1400000, MARK = "<!-- costlens-code-check -->";
const WANTED = /\.(tf|ya?ml|json|template)$/, SKIPPED = /(^|\/)(\.git|\.github|\.terraform|node_modules|cdk\.out)(\/|$)/, NAME = /^[A-Za-z0-9_./ @+=,-]{1,300}$/;
const input = name => (process.env["INPUT_" + name.toUpperCase()] || "").trim();  // GitHub passes the inputs with their dashes kept
const say = (kind, text, where) => console.log(`::${kind}${where ? " " + where : ""}::${String(text).replace(/%/g, "%25").replace(/\r/g, "%0D").replace(/\n/g, "%0A")}`);

// A file is sent when it can declare AWS resources: Terraform, or YAML and JSON that is a CloudFormation template.
function keep(name, text) {
  return name.endsWith(".tf") || (text.includes("AWS::") && text.includes("Resources"));
}

function take(files, name, read, left) {
  if (!WANTED.test(name) || SKIPPED.test(name) || !NAME.test(name) || name.includes("..")) return;
  let text;
  try { text = read(); } catch (e) { return; }
  if (text.length > MAX_FILE || !keep(name, text)) return;
  if (Object.keys(files).length >= MAX_FILES || left.chars + text.length > MAX_SIDE) { left.out += 1; return; }
  left.chars += text.length;
  files[name] = text;
}

function now(root, folder) {
  const files = {}, left = { chars: 0, out: 0 };
  (function walk(dir) {
    for (const entry of fs.readdirSync(path.join(root, dir), { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
      const name = dir ? dir + "/" + entry.name : entry.name;
      if (entry.isSymbolicLink() || SKIPPED.test(name)) continue;
      if (entry.isDirectory()) walk(name);
      else if (entry.isFile() && fs.statSync(path.join(root, name)).size <= MAX_FILE) take(files, name, () => fs.readFileSync(path.join(root, name), "utf8"), left);
    }
  })(folder === "." ? "" : folder.replace(/^\.\/|\/$/g, ""));
  return { files, out: left.out };
}

function before(root, sha, folder) {
  const git = (...args) => execFileSync("git", args, { cwd: root, encoding: "utf8", maxBuffer: 64 * 1024 * 1024, stdio: ["ignore", "pipe", "pipe"] });
  try { git("cat-file", "-e", sha + "^{commit}"); }
  catch (e) { git("fetch", "--no-tags", "--depth=1", "origin", sha); }  // a shallow checkout has only the newest commit
  const files = {}, left = { chars: 0, out: 0 }, prefix = folder === "." ? "" : folder.replace(/^\.\/|\/$/g, "") + "/";
  for (const line of git("ls-tree", "-r", "-l", "-z", sha).split("\0")) {
    const found = /^\d+ blob [0-9a-f]+ +(\d+)\t([\s\S]+)$/.exec(line);
    if (!found || Number(found[1]) > MAX_FILE || !found[2].startsWith(prefix)) continue;
    take(files, found[2], () => git("show", `${sha}:${found[2]}`), left);
  }
  return { files, out: left.out };
}

async function github(token, method, url, body) {
  const answer = await fetch("https://api.github.com" + url, { method, body: body ? JSON.stringify(body) : undefined,
    headers: { Authorization: "Bearer " + token, Accept: "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "costlens-code-check" } });
  if (!answer.ok) throw new Error(`GitHub answered ${answer.status} to ${method} ${url.split("?")[0]}`);
  return answer.json();
}

async function comment(token, repository, number, text) {
  let mine = null;
  for (let page = 1; page <= 5 && !mine; page++) {
    const batch = await github(token, "GET", `/repos/${repository}/issues/${number}/comments?per_page=100&page=${page}`);
    mine = batch.find(c => typeof c.body === "string" && c.body.startsWith(MARK)) || null;
    if (batch.length < 100) break;
  }
  if (mine) await github(token, "PATCH", `/repos/${repository}/issues/comments/${mine.id}`, { body: text });
  else await github(token, "POST", `/repos/${repository}/issues/${number}/comments`, { body: text });
}

async function main() {
  const address = input("costlens-url").replace(/\/+$/, ""), key = input("costlens-key"), folder = input("path") || ".";
  const event = JSON.parse(fs.readFileSync(process.env.GITHUB_EVENT_PATH, "utf8")), pull = event.pull_request;
  if (!pull) { say("notice", "The CostLens code check runs on pull requests only. Nothing was checked."); return; }
  if (!key) { say("notice", "No CostLens key is available here, as for a pull request from a fork. Nothing was checked."); return; }
  if (!/^https:\/\/[A-Za-z0-9.-]+(:\d+)?$/.test(address)) throw new Error("costlens-url must be an https address without a path, such as https://costlens.example.com");
  if (/[^A-Za-z0-9_./-]/.test(folder) || folder.includes("..")) throw new Error("path must be a folder inside the repository");
  const root = process.env.GITHUB_WORKSPACE || process.cwd(), repository = process.env.GITHUB_REPOSITORY;
  const author = pull.user && /^[A-Za-z0-9][A-Za-z0-9-]{0,38}(\[bot\])?$/.test(pull.user.login || "") ? pull.user.login : "";  // who gets the credit in CostLens
  const send = body => fetch(address + "/pipeline/code-check", { method: "POST", headers: { "Content-Type": "application/json", Authorization: "Bearer " + key },
    body: JSON.stringify({ version: 1, repository, pull_request: pull.number, author, ...body }) });
  if (event.action === "closed") {  // merged or closed: nothing to check. CostLens counts the credit of a merged pull request.
    const told = await send({ event: "closed", merged: pull.merged === true });
    console.log(`CostLens: pull request ${pull.merged ? "merged" : "closed"} (${told.status}).`);
    return;
  }
  const head = now(root, folder), base = before(root, pull.base.sha, folder);
  const answer = await send({ base: { files: base.files }, head: { files: head.files } });
  let made = null;
  try { made = await answer.json(); } catch (e) { /* not JSON */ }
  if (!answer.ok || !made || typeof made.markdown !== "string") throw new Error(`CostLens answered ${answer.status}: ${(made && made.error) || "no result"}`);
  const left = head.out + base.out;
  const text = made.markdown + (left ? `\n\n<sub>${left} files were not sent because the code is larger than one check takes.</sub>` : "");
  for (const note of Array.isArray(made.annotations) ? made.annotations : []) {
    if (typeof note.file === "string" && NAME.test(note.file) && Number.isInteger(note.line)) say(note.level === "error" ? "error" : "warning", note.message, `file=${note.file},line=${note.line},title=CostLens policy`);
  }
  if (process.env.GITHUB_STEP_SUMMARY) fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, text + "\n");
  if (input("comment") !== "false") {
    try { await comment(input("github-token"), repository, pull.number, text); }
    catch (e) { say("warning", `The result could not be written as a comment (${e.message}). The workflow needs "pull-requests: write" under permissions. The result is in the job summary.`); }
  }
  console.log(`CostLens: ${made.result}. New breaches: ${made.summary.new_breaches}. Avoided: ${made.summary.avoided || 0}. Monthly change: ${made.summary.monthly_change || "not estimated"}.`);
  if (made.result === "fail") { say("error", "A policy that blocks the merge would be broken by this change. See the CostLens comment."); process.exitCode = 1; }
}

if (require.main === module) main().catch(e => { say("error", "CostLens code check: " + e.message); process.exitCode = 1; });
module.exports = { now, before, keep, MARK };
