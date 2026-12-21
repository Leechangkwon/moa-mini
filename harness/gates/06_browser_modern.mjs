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
  { name: "legacy_v3_color", re: /#(?:0e292c|b88e43|fcfbf8)\b/i },
  { name: "low_contrast_gray", re: /#(?:9ca3af|d1d5db)\b/i },
];

const svgForbiddenPatterns = [
  { name: "inline_style_svg", re: /\bstyle\s*=\s*["']/i },
  { name: "script_tag_svg", re: /<script\b/i },
  { name: "event_handler_svg", re: /\bon[a-z]+\s*=/i },
];

const htmlTemplateFiles = [
  "apps/web/views.py",
  "apps/web/market_views.py",
  "apps/web/drive_views.py",
  "apps/web/markdown_view.py",
  "apps/reports/builder.py",
  "apps/reports/charts.py",
];
for (const relTpl of htmlTemplateFiles) {
  const fullTpl = path.join(ROOT, relTpl);
  if (!fs.existsSync(fullTpl)) continue;
  const tplText = fs.readFileSync(fullTpl, "utf8");
  checkedFiles.push(relTpl);
  if (/\bstyle\s*=\s*["'][^"']+["']/.test(tplText)) {
    errors.push(`forbidden:inline_style_template:${relTpl}`);
  }
  if (/#(?:0e292c|b88e43|fcfbf8|9ca3af|d1d5db)\b/i.test(tplText)) {
    errors.push(`forbidden:legacy_or_low_contrast_hex:${relTpl}`);
  }
}

const files = walk(ASSETS_DIR);
if (files.length === 0) {
  errors.push("no_web_assets_found");
}

let combinedText = "";
for (const filePath of files) {
  if (filePath.endsWith(".svg")) {
    const rel = path.relative(ROOT, filePath).replaceAll("\\", "/");
    checkedFiles.push(rel);
    const svgContent = fs.readFileSync(filePath, "utf8");
    for (const rule of svgForbiddenPatterns) {
      if (rule.re.test(svgContent)) {
        errors.push(`forbidden:${rule.name}:${rel}`);
      }
    }
    continue;
  }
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
  "keyCode === 229",
  "visibilitychange",
  "aria-busy",
  "showModal",
  "word-break: keep-all",
  "text-wrap: balance",
  "aspect-ratio",
  "min-height: 44px",
  'data-theme="dark"',
  'data-contrast="high"',
  "content-visibility",
  "prefers-reduced-motion",
  "@page",
  "@media print",
  "break-inside: avoid",
  ".table-wrap",
  '.tab-btn[aria-pressed="true"]',
  ".moa-qr-wrap",
  "Pretendard",
  "Condor",
  "tabular-nums",
  "#ff4d00",
  "#c23a00",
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
