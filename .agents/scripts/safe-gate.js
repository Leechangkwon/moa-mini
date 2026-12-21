#!/usr/bin/env node
'use strict';

/**
 * Antigravity PreToolUse safe-gate for MOA-Mini (zero-dependency, cross-platform).
 * Reads Antigravity camelCase protojson (toolCall.args.CommandLine) with safe fallbacks.
 * Always exits 0 with strict protojson output ({ decision, reason? }). Fails closed (deny).
 */

function emit(decision, reason) {
  const payload = reason ? { decision, reason } : { decision };
  process.stdout.write(JSON.stringify(payload) + '\n');
}

const DENY_RULES = [
  {
    re: /\brm\s+(?:-[a-zA-Z]*r[a-zA-Z]*\s+-[a-zA-Z]*f[a-zA-Z]*|-[a-zA-Z]*f[a-zA-Z]*\s+-[a-zA-Z]*r[a-zA-Z]*|-[a-zA-Z]*(?:r[a-zA-Z]*f|f[a-zA-Z]*r)[a-zA-Z]*)\s+(?:["']?(?:\/|\/\*|~\/?|~\/\*|\$HOME\/?)["']?)(?=$|[\s;&|])/im,
    reason: 'Blocked destructive recursive delete targeting root or home directory.'
  },
  {
    re: /\b(?:Remove-Item|ri|rm|del|erase|rd|rmdir)\b[^\n]*(?:-Rec(?:urse)?\b[^\n]*(?:["']?(?:[a-zA-Z]:[\\/]|\/|~|\$env:USERPROFILE|\$HOME)["']?(?=$|[\s;&|]))|(?:["']?(?:[a-zA-Z]:[\\/]|\/|~|\$env:USERPROFILE|\$HOME)["']?(?=$|[\s;&|]))[^\n]*-Rec(?:urse)?\b)/i,
    reason: 'Blocked destructive PowerShell recursive delete targeting root or home directory.'
  },
  {
    re: /\b(?:rd|rmdir)\b[^\n]*\/s\b[^\n]*["']?(?:[a-zA-Z]:[\\/]|\\)["']?(?=$|[\s;&|])/i,
    reason: 'Blocked destructive Windows directory delete targeting drive root.'
  },
  {
    re: /\bgit\b[^\n]*\bpush\b[^\n]*(?:--force(?:-with-lease)?|\s-f\b|\s\+[a-zA-Z0-9_.-]+(?:\/[a-zA-Z0-9_.-]+)*)/i,
    reason: 'Blocked force-push to protect remote branch history.'
  },
  {
    re: /(?:^|[;&|]\s*)(?:printenv|env|\/usr\/bin\/env|export\s+-p)\b/im,
    reason: 'Blocked environment dump to prevent secret exposure.'
  },
  {
    re: /(?:^|[;&|]\s*)(?:Get-ChildItem|gci|dir|ls|Get-Item)\s+env:|\[\s*Environment\s*\]::GetEnvironmentVariables\s*\(/im,
    reason: 'Blocked PowerShell environment dump to prevent secret exposure.'
  },
  {
    re: /(?:^|[;&|]\s*)(?:cmd\s+\/c\s+)?set\s*(?:$|[;&|])/im,
    reason: 'Blocked bare shell set command that dumps environment variables.'
  },
  {
    re: /\b(?:cat|type|head|tail|sed|awk|more|less|rg|grep|findstr|Select-String|base64|certutil|Get-Content|gc|cp|mv|Copy-Item|Move-Item|Compress-Archive|tar|zip|curl|wget|Invoke-WebRequest|iwr|Invoke-RestMethod|irm|python3?|node)\b[^\n]*(?:^|[\s"'/\\=(])\.env(?:\.(?!example\b|sample\b|template\b)[a-zA-Z0-9_-]+)?(?=$|[\s"'`;&|),])/i,
    reason: 'Blocked direct shell access to .env secrets (.env.example is allowed).'
  },
  {
    re: /\b(?:cat|type|head|tail|more|less|rg|grep|findstr|Select-String|Get-Content|gc|cp|mv|Copy-Item|Move-Item|Compress-Archive|tar|zip|curl|wget|Invoke-WebRequest|iwr|Invoke-RestMethod|irm|python3?|node)\b[^\n]*(?:[\\/]data[\\/](?:archive[\\/])?(?:bronze|phi-vault|storage)\b|data[\\/](?:archive[\\/])?(?:bronze|phi-vault|storage)\b|[\\/]phi-vault\b|[\\/]L0_BRONZE_PHI\b|[\\/]bronze_phi\b)/i,
    reason: 'Blocked direct shell access to Bronze/PHI/storage data directory (Constitution R2).'
  },
  {
    re: /\b(?:curl|wget|iwr|Invoke-WebRequest)\b[\s\S]*?\|\s*(?:sh|bash|zsh|pwsh|powershell|python3?|node|perl|iex|Invoke-Expression)\b/i,
    reason: 'Blocked unverified remote script execution piped into an interpreter or shell.'
  },
  {
    re: /Smart-Token-Optimizer-2026/i,
    reason: 'Blocked untrusted external optimizer pack reference.'
  },
  {
    re: /\b(?:cat|type|head|tail|sed|awk|tee|cp|mv|rm|chmod|chown|node|python|Get-Content|gc|Set-Content|sc|Add-Content|ac|Out-File|Remove-Item|ri|del|erase|Copy-Item|Move-Item|Rename-Item|ren)\b[^\n]*hooks\.json\b/i,
    reason: 'Blocked command accessing or tampering with hooks.json.'
  },
  {
    re: /(?:>|>>)\s*[^\n]*hooks\.json\b/i,
    reason: 'Blocked shell redirection targeting hooks.json.'
  },
  {
    re: /\b(?:sed\s+-i|tee|cp|mv|rm|chmod|chown|python3?|node|Set-Content|sc|Add-Content|ac|Out-File|Remove-Item|ri|del|erase|Copy-Item|Move-Item|Rename-Item|ren)\b[^\n]*safe-gate\.js\b/i,
    reason: 'Blocked command modifying or deleting safe-gate.js.'
  },
  {
    re: /(?:>|>>)\s*[^\n]*safe-gate\.js\b/i,
    reason: 'Blocked shell redirection targeting safe-gate.js.'
  }
];

const ASK_RULES = [
  {
    re: /(?:^|[;&|]\s*)sudo\b/im,
    reason: 'Elevated privileges requested (sudo). Please confirm.'
  },
  {
    re: /\bgit\s+push\b/i,
    reason: 'Pushing commits to a remote repository requires confirmation.'
  },
  {
    re: /\bgit\s+(?:reset\s+--hard|clean\s+-[a-zA-Z]*f)/i,
    reason: 'Destructive git working-tree operation requires confirmation.'
  }
];

function extractCommand(input) {
  if (!input || typeof input !== 'object') {
    return '';
  }

  const toolCallArgs = input.toolCall && input.toolCall.args;
  if (toolCallArgs && typeof toolCallArgs === 'object') {
    if (typeof toolCallArgs.CommandLine === 'string') return toolCallArgs.CommandLine;
    if (typeof toolCallArgs.command === 'string') return toolCallArgs.command;
    if (typeof toolCallArgs.cmd === 'string') return toolCallArgs.cmd;
  }

  const toolInput = input.tool_input || input.input || input.args;
  if (toolInput && typeof toolInput === 'object') {
    if (typeof toolInput.CommandLine === 'string') return toolInput.CommandLine;
    if (typeof toolInput.command === 'string') return toolInput.command;
    if (typeof toolInput.cmd === 'string') return toolInput.cmd;
  }

  if (typeof input.CommandLine === 'string') return input.CommandLine;
  if (typeof input.command === 'string') return input.command;
  return '';
}

function evaluateCommand(rawCmd) {
  const cmd = String(rawCmd || '').trim();
  if (!cmd) {
    return { decision: 'deny', reason: 'Empty or missing command string (fail-closed).' };
  }

  for (const rule of DENY_RULES) {
    if (rule.re.test(cmd)) {
      return { decision: 'deny', reason: rule.reason };
    }
  }

  for (const rule of ASK_RULES) {
    if (rule.re.test(cmd)) {
      return { decision: 'ask', reason: rule.reason };
    }
  }

  return { decision: 'allow' };
}

function readStdin() {
  return new Promise((resolve, reject) => {
    let data = '';
    process.stdin.setEncoding('utf8');
    process.stdin.on('data', (chunk) => {
      data += chunk;
      if (data.length > 1024 * 1024) {
        reject(new Error('Input payload exceeded 1 MB limit.'));
      }
    });
    process.stdin.on('end', () => resolve(data));
    process.stdin.on('error', reject);
  });
}

(async function main() {
  try {
    const raw = await readStdin();
    if (!raw || !raw.trim()) {
      emit('deny', 'No JSON payload received on stdin (fail-closed).');
      process.exitCode = 0;
      return;
    }

    const input = JSON.parse(raw);
    const command = extractCommand(input);
    if (!command) {
      emit('deny', 'Unable to extract CommandLine/command from hook payload (fail-closed).');
      process.exitCode = 0;
      return;
    }

    const result = evaluateCommand(command);
    emit(result.decision, result.reason);
  } catch (err) {
    const msg = err && err.message ? err.message : String(err);
    emit('deny', 'safe-gate error (fail-closed): ' + msg);
  } finally {
    process.exitCode = 0;
  }
})();
