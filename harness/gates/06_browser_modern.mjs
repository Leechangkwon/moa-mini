#!/usr/bin/env node
/**
 * Gate 06: Modern Web Guidance & MOA UI/UX Guidelines Verification
 * Checks strict CSP DOM-only rules, syntax, and required UI/UX + Modern Web anchors.
 */

import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const ROOT = path.resolve(__dirname, "..", "..");
const ASSETS_DIR = path.join(ROOT, "web", "assets");

const errors = [];
const checkedFiles = [];

function walk(dir) {
  if (!fs.existsSync(dir)) return [];
  const results = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === "vendor" || entry.name === "node_modules") continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...walk(full));
    } else {
      results.push(full);
    }
  }
  return results;
}

const forbiddenPatterns = [
  { name: "innerHTML", re: /\binnerHTML\b/ },
  { name: "outerHTML", re: /\bouterHTML\b/ },
  { name: "document_write", re: /document\.write\s*\(/ },
  { name: "eval_call", re: /\beval\s*\(/ },
  { name: "inline_style_dom", re: /\.style\./ },
  { name: "external_http_asset", re: /https?:\/\// },
];

const files = walk(ASSETS_DIR);
if (files.length === 0) {
  errors.push("no_web_assets_found");
}

let combinedText = "";
for (const filePath of files) {
  if (!filePath.endsWith(".js") && !filePath.endsWith(".css")) continue;
  const rel = path.relative(ROOT, filePath).replaceAll("\\", "/");
  checkedFiles.push(rel);
  const content = fs.readFileSync(filePath, "utf8");
  combinedText += "\n" + content;

  for (const rule of forbiddenPatterns) {
    if (rule.re.test(content)) {
      errors.push(`forbidden:${rule.name}:${rel}`);
    }
  }

  if (filePath.endsWith(".js")) {
    try {
      execFileSync(process.execPath, ["--check", filePath], { stdio: "pipe" });
    } catch (err) {
      errors.push(`node_check_failed:${rel}:${err.message}`);
    }
  }
}

const requiredAnchors = [
  "isComposing",
  "visibilitychange",
  "aria-busy",
  "showModal",
  "word-break: keep-all",
  "min-height: 44px",
  'data-theme="dark"',
  'data-contrast="high"',
  "content-visibility",
  "prefers-reduced-motion",
  ".moa-qr-wrap",
  "Pretendard",
  "tabular-nums",
  "#ff4d00",
  "#1a1612",
  "#c69371",
];

for (const anchor of requiredAnchors) {
  if (!combinedText.includes(anchor)) {
    errors.push(`missing_uiux_or_modern_anchor:${anchor}`);
  }
}

const result = {
  gate: "06_browser_modern",
  passed: errors.length === 0,
  files_checked: checkedFiles,
  anchors_verified: requiredAnchors.length,
  errors,
};

console.log(JSON.stringify(result, null, 2));
process.exit(result.passed ? 0 : 1);
