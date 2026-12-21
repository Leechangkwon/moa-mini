#!/usr/bin/env node
'use strict';

/**
 * Antigravity PostToolUse log-trimmer and secret/PHI redactor for MOA-Mini.
 * Zero-dependency, cross-platform (Windows & macOS).
 * Emits strict protojson { overwriteResult: string } or {} on stdout, always exit 0.
 */

const fs = require('node:fs');
const path = require('node:path');

const MAX_CHARS = 12000;
const HEAD_CHARS = 6500;
const TAIL_CHARS = 4000;
const MAX_STDIN_BYTES = 4 * 1024 * 1024;

const REDACT_PATTERNS = [
  {
    re: /\b(?:sk|rk|pk)-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{16,}\b/g,
    repl: '[REDACTED_API_KEY]',
  },
  {
    re: /\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{24,})\b/g,
    repl: '[REDACTED_GITHUB_TOKEN]',
  },
  {
    re: /\bAIza[0-9A-Za-z_-]{20,}\b/g,
    repl: '[REDACTED_GOOGLE_KEY]',
  },
  {
    re: /\bAKIA[0-9A-Z]{16}\b/g,
    repl: '[REDACTED_AWS_KEY]',
  },
  {
    re: /(authorization\s*:\s*bearer\s+)(?!\[REDACTED)[A-Za-z0-9._~+/=-]{12,}/gi,
    repl: '$1[REDACTED_TOKEN]',
  },
  {
    re: /((?:password|passwd|secret|api_key|apikey|access_token|refresh_token|phi_salt_hex)\s*[=:]\s*['"]?)(?!\[REDACTED)[^\s'",;]{8,}/gi,
    repl: '$1[REDACTED]',
  },
  {
    re: /\b\d{6}-[1-4]\d{6}\b/g,
    repl: '[REDACTED_PHI_RRN]',
  },
];

function appendTelemetry(rawChars, redactHits, trimmedChars) {
  if (process.env.MOA_SCORECARD_PROBE === '1') return;
  try {
    const telDir = path.resolve(__dirname, '..', '..', 'harness', 'reports');
    fs.mkdirSync(telDir, { recursive: true });
    const rec = {
      ts: new Date().toISOString(),
      event: 'hook_post',
      raw_chars: rawChars,
      redacted: redactHits > 0,
      redact_hits: redactHits,
      trimmed_chars: trimmedChars,
    };
    fs.appendFileSync(path.join(telDir, 'ai_runtime_telemetry.jsonl'), JSON.stringify(rec) + '\n', 'utf8');
  } catch {
    // Fail-safe: never disrupt hook stdout JSON contract
  }
}

function readStdin() {
  return new Promise((resolve) => {
    let data = '';
    let aborted = false;
    process.stdin.setEncoding('utf8');
    process.stdin.on('data', (chunk) => {
      if (aborted) return;
      data += chunk;
      if (data.length > MAX_STDIN_BYTES) {
        aborted = true;
        resolve('');
      }
    });
    process.stdin.on('end', () => resolve(aborted ? '' : data));
    process.stdin.on('error', () => resolve(''));
  });
}

(async function main() {
  try {
    const raw = await readStdin();
    if (!raw || !raw.trim()) {
      process.stdout.write('{}\n');
      return;
    }
    const data = JSON.parse(raw);
    const result = data && typeof data.result === 'string' ? data.result : '';
    if (!result) {
      process.stdout.write('{}\n');
      return;
    }

    let out = result;
    let changed = false;
    let redactHits = 0;
    let trimmedChars = 0;
    for (const rule of REDACT_PATTERNS) {
      const next = out.replace(rule.re, (...args) => {
        redactHits += 1;
        if (typeof rule.repl === 'string' && rule.repl.includes('$1') && typeof args[1] === 'string') {
          return rule.repl.replace('$1', args[1]);
        }
        return rule.repl;
      });
      if (next !== out) {
        out = next;
        changed = true;
      }
    }

    if (out.length > MAX_CHARS) {
      const omitted = out.length - HEAD_CHARS - TAIL_CHARS;
      trimmedChars = omitted;
      out =
        out.slice(0, HEAD_CHARS) +
        '\n\n... [trimmed ' +
        omitted +
        ' chars by post-tool-trim.js] ...\n\n' +
        out.slice(-TAIL_CHARS);
      changed = true;
    }

    appendTelemetry(result.length, redactHits, trimmedChars);
    if (changed) {
      process.stdout.write(JSON.stringify({ overwriteResult: out }) + '\n');
    } else {
      process.stdout.write('{}\n');
    }
  } catch {
    process.stdout.write('{}\n');
  } finally {
    process.exitCode = 0;
  }
})();
