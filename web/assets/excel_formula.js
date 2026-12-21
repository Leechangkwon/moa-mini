/**
 * MOA-Mini Pure-JS Cross-Sheet Excel Formula Parser, Dynamic Array Spill Engine & Intellisense
 * Strict CSP compliant: deterministic recursive-descent AST evaluator, zero dynamic code execution.
 * Supports 115+ Excel functions, 2D array broadcasting, dynamic array spilling (FILTER/UNIQUE/SORT/SEQUENCE),
 * OOXML _xlfn./_xlws. compatibility, A2# spill-range refs, @ implicit intersection, {1,2;3,4} array literals,
 * and live formula Intellisense (prefix autocomplete + active parameter calltip).
 */

export function colLettersToIndex(letters) {
  let col = 0;
  const up = String(letters || "").toUpperCase();
  for (let i = 0; i < up.length; i += 1) {
    col = col * 26 + (up.charCodeAt(i) - 64);
  }
  return col - 1;
}

export function normalizeFunctionName(rawName) {
  let s = String(rawName || "").trim().toUpperCase();
  while (s.startsWith("_XLFN.") || s.startsWith("_XLWS.") || s.startsWith("__XLUDF.")) {
    if (s.startsWith("_XLFN.")) s = s.slice(6);
    else if (s.startsWith("_XLWS.")) s = s.slice(6);
    else if (s.startsWith("__XLUDF.")) s = s.slice(8);
  }
  return s;
}

export function normalizeFormulaExpression(rawExpr) {
  const trimmed = String(rawExpr ?? "").trim();
  if (!trimmed.startsWith("=")) return trimmed;
  let inQuotes = false;
  let openParens = 0;
  for (let i = 0; i < trimmed.length; i += 1) {
    const ch = trimmed[i];
    if (ch === '"') {
      if (inQuotes && trimmed[i + 1] === '"') {
        i += 1;
      } else {
        inQuotes = !inQuotes;
      }
    } else if (!inQuotes) {
      if (ch === "(") openParens += 1;
      else if (ch === ")" && openParens > 0) openParens -= 1;
    }
  }
  return openParens > 0 ? trimmed + ")".repeat(openParens) : trimmed;
}

export function formatExcelNumberJs(num, fmtToken) {
  if (!Number.isFinite(num)) return "";
  if (fmtToken === "pct") {
    return Math.round(num * 100).toLocaleString("ko-KR") + "%";
  }
  if (fmtToken === "pct1") {
    return (num * 100).toLocaleString("ko-KR", { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + "%";
  }
  if (fmtToken === "krw") {
    return "₩" + Math.round(num).toLocaleString("ko-KR");
  }
  if (fmtToken === "dec2") {
    return num.toLocaleString("ko-KR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  if (fmtToken === "dec1") {
    return num.toLocaleString("ko-KR", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  }
  if (Math.abs(num - Math.round(num)) < 1e-6) {
    const rounded = Math.round(num);
    return fmtToken === "int" || Math.abs(rounded) >= 1000 ? rounded.toLocaleString("ko-KR") : String(rounded);
  }
  return num.toLocaleString("ko-KR", { maximumFractionDigits: 2 });
}

class FormulaError extends Error {
  constructor(code) {
    super(code);
    this.code = code;
  }
}

function isErr(val) {
  return val instanceof FormulaError;
}

function toNum(val) {
  if (val instanceof FormulaError) throw val;
  if (typeof val === "number") return Number.isFinite(val) ? val : 0;
  if (typeof val === "boolean") return val ? 1 : 0;
  if (val === null || val === undefined || val === "") return 0;
  const s = String(val).trim().replaceAll(",", "");
  if (!s || s === "-") return 0;
  if (s.endsWith("%")) {
    const p = Number(s.slice(0, -1));
    if (Number.isFinite(p)) return p / 100;
  }
  const clean = s.startsWith("₩") ? s.slice(1) : s;
  const n = Number(clean);
  if (!Number.isFinite(n)) {
    throw new FormulaError("#VALUE!");
  }
  return n;
}

function tryNum(val) {
  if (typeof val === "number" && Number.isFinite(val)) return val;
  if (val === null || val === undefined || val === "") return null;
  const s = String(val).trim().replaceAll(",", "");
  if (!s || s === "-") return null;
  if (s.endsWith("%")) {
    const p = Number(s.slice(0, -1));
    return Number.isFinite(p) ? p / 100 : null;
  }
  const clean = s.startsWith("₩") ? s.slice(1) : s;
  const n = Number(clean);
  return Number.isFinite(n) ? n : null;
}

function toBool(val) {
  if (isErr(val)) throw val;
  if (typeof val === "boolean") return val;
  if (typeof val === "number") return val !== 0;
  const s = String(val ?? "").trim().toUpperCase();
  if (s === "TRUE") return true;
  if (s === "FALSE" || s === "") return false;
  return toNum(val) !== 0;
}

function isTruthyMask(val) {
  if (isErr(val)) throw val;
  if (typeof val === "boolean") return val;
  const n = tryNum(val);
  if (n !== null) return n !== 0;
  const s = String(val ?? "").trim().toUpperCase();
  return s === "TRUE";
}

function parseDateValue(val) {
  if (typeof val === "number" && val > 1000 && val < 90000) {
    const utcMs = (val - 25569) * 86400 * 1000;
    return new Date(utcMs);
  }
  const s = String(val || "").trim();
  const m = /^(\d{4})[-./](\d{1,2})(?:[-./](\d{1,2}))?/.exec(s);
  if (m) {
    return new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3] || "1")));
  }
  const dt = new Date(s);
  return Number.isNaN(dt.getTime()) ? null : dt;
}

function dateToExcelSerial(dt) {
  return Math.floor(dt.getTime() / (86400 * 1000)) + 25569;
}

function tokenizeFormula(expr) {
  const src = expr.startsWith("=") ? expr.slice(1) : expr;
  const tokens = [];
  let i = 0;
  const len = src.length;

  while (i < len) {
    const ch = src[i];
    if (ch === " " || ch === "\t" || ch === "\n" || ch === "\r") {
      i += 1;
      continue;
    }
    if (ch === '"') {
      let str = "";
      i += 1;
      while (i < len) {
        if (src[i] === '"' && src[i + 1] === '"') {
          str += '"';
          i += 2;
        } else if (src[i] === '"') {
          i += 1;
          break;
        } else {
          str += src[i];
          i += 1;
        }
      }
      tokens.push({ t: "STR", v: str });
      continue;
    }
    if (ch === "'") {
      let sh = "";
      i += 1;
      while (i < len) {
        if (src[i] === "'" && src[i + 1] === "'") {
          sh += "'";
          i += 2;
        } else if (src[i] === "'") {
          i += 1;
          break;
        } else {
          sh += src[i];
          i += 1;
        }
      }
      if (src[i] === "!") {
        i += 1;
        tokens.push({ t: "SHEET", v: sh });
      } else {
        tokens.push({ t: "STR", v: sh });
      }
      continue;
    }
    if (ch === "#") {
      const errM = /^#(?:N\/A|DIV\/0!|VALUE!|REF!|NAME\?|NUM!|NULL!|SPILL!|CALC!)/i.exec(src.slice(i));
      if (errM) {
        tokens.push({ t: "ERR", v: errM[0].toUpperCase() });
        i += errM[0].length;
        continue;
      }
      tokens.push({ t: "#", v: "#" });
      i += 1;
      continue;
    }
    if ((ch >= "0" && ch <= "9") || (ch === "." && src[i + 1] >= "0" && src[i + 1] <= "9")) {
      const numM = /^\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/.exec(src.slice(i));
      if (numM) {
        tokens.push({ t: "NUM", v: Number(numM[0]) });
        i += numM[0].length;
        continue;
      }
    }
    const two = src.slice(i, i + 2);
    if (two === "<=" || two === ">=" || two === "<>") {
      tokens.push({ t: "OP", v: two });
      i += 2;
      continue;
    }
    if (ch === "@") {
      tokens.push({ t: "OP", v: "@" });
      i += 1;
      continue;
    }
    if ("{} ;".includes(ch)) {
      tokens.push({ t: ch, v: ch });
      i += 1;
      continue;
    }
    if ("+-*/^&=<>(),:%".includes(ch)) {
      tokens.push({ t: ch === "(" || ch === ")" || ch === "," || ch === ":" ? ch : "OP", v: ch });
      i += 1;
      continue;
    }
    let id = "";
    while (
      i < len &&
      !" \t\n\r\"'+-*/^&=<>(),:%!{};@#".includes(src[i])
    ) {
      id += src[i];
      i += 1;
    }
    if (src[i] === "!") {
      i += 1;
      tokens.push({ t: "SHEET", v: id });
      continue;
    }
    if (!id) {
      i += 1;
      continue;
    }
    tokens.push({ t: "ID", v: id });
  }
  return tokens;
}

const CELL_REF_RE = /^\$?([A-Za-z]{1,3})\$?(\d{1,5})$/;
const COL_ONLY_RE = /^\$?([A-Za-z]{1,3})$/;

function parseAst(tokens) {
  let pos = 0;
  const peek = () => tokens[pos] || null;
  const consume = () => {
    const tok = tokens[pos];
    pos += 1;
    return tok;
  };

  function parseComparison() {
    let left = parseConcat();
    while (peek() && peek().t === "OP" && ["=", "<>", "<", "<=", ">", ">="].includes(peek().v)) {
      const op = consume().v;
      const right = parseConcat();
      left = { k: "bin", op, l: left, r: right };
    }
    return left;
  }

  function parseConcat() {
    let left = parseAddSub();
    while (peek() && peek().t === "OP" && peek().v === "&") {
      consume();
      left = { k: "bin", op: "&", l: left, r: parseAddSub() };
    }
    return left;
  }

  function parseAddSub() {
    let left = parseMulDiv();
    while (peek() && peek().t === "OP" && (peek().v === "+" || peek().v === "-")) {
      const op = consume().v;
      left = { k: "bin", op, l: left, r: parseMulDiv() };
    }
    return left;
  }

  function parseMulDiv() {
    let left = parsePower();
    while (peek() && peek().t === "OP" && (peek().v === "*" || peek().v === "/")) {
      const op = consume().v;
      left = { k: "bin", op, l: left, r: parsePower() };
    }
    return left;
  }

  function parsePower() {
    let left = parseUnary();
    while (peek() && peek().t === "OP" && peek().v === "^") {
      consume();
      left = { k: "bin", op: "^", l: left, r: parseUnary() };
    }
    return left;
  }

  function parseUnary() {
    if (peek() && peek().t === "OP" && peek().v === "@") {
      consume();
      return { k: "single", arg: parseUnary() };
    }
    if (peek() && peek().t === "OP" && (peek().v === "+" || peek().v === "-")) {
      const op = consume().v;
      return { k: "un", op, arg: parseUnary() };
    }
    let node = parsePrimary();
    while (peek() && peek().t === "OP" && peek().v === "%") {
      consume();
      node = { k: "pct", arg: node };
    }
    return node;
  }

  function parseRefOrCall(sheetName) {
    const idTok = consume();
    if (!idTok || idTok.t !== "ID") {
      throw new FormulaError("#REF!");
    }
    const name = idTok.v;

    if (!sheetName && peek() && peek().t === "(") {
      consume();
      const args = [];
      if (peek() && peek().t !== ")") {
        while (true) {
          if (peek() && (peek().t === "," || peek().t === ")")) {
            args.push({ k: "lit", v: "" });
          } else {
            args.push(parseComparison());
          }
          if (peek() && peek().t === ",") {
            consume();
          } else {
            break;
          }
        }
      }
      if (peek() && peek().t === ")") consume();
      return { k: "call", fn: normalizeFunctionName(name), args };
    }

    const m1 = CELL_REF_RE.exec(name);
    if (m1) {
      const c1 = colLettersToIndex(m1[1]);
      const r1 = Number(m1[2]) - 1;
      if (peek() && peek().t === "#") {
        consume();
        return { k: "spill_ref", sheet: sheetName, r: r1, c: c1 };
      }
      if (peek() && peek().t === ":") {
        consume();
        if (peek() && peek().t === "SHEET") consume();
        const endTok = consume();
        const m2 = endTok && endTok.t === "ID" ? CELL_REF_RE.exec(endTok.v) : null;
        if (!m2) throw new FormulaError("#REF!");
        const c2 = colLettersToIndex(m2[1]);
        const r2 = Number(m2[2]) - 1;
        return {
          k: "range",
          sheet: sheetName,
          r1: Math.min(r1, r2),
          c1: Math.min(c1, c2),
          r2: Math.max(r1, r2),
          c2: Math.max(c1, c2),
        };
      }
      return { k: "cell", sheet: sheetName, r: r1, c: c1 };
    }

    const mc1 = COL_ONLY_RE.exec(name);
    if (mc1 && peek() && peek().t === ":") {
      consume();
      if (peek() && peek().t === "SHEET") consume();
      const endColTok = consume();
      const mc2 = endColTok && endColTok.t === "ID" ? COL_ONLY_RE.exec(endColTok.v) : null;
      if (mc2) {
        const c1 = colLettersToIndex(mc1[1]);
        const c2 = colLettersToIndex(mc2[1]);
        return {
          k: "range",
          sheet: sheetName,
          r1: 0,
          c1: Math.min(c1, c2),
          r2: 1999,
          c2: Math.max(c1, c2),
        };
      }
    }

    const up = name.toUpperCase();
    if (up === "TRUE") return { k: "lit", v: true };
    if (up === "FALSE") return { k: "lit", v: false };
    return { k: "sym", name: up };
  }

  function parseArrayLiteral() {
    consume(); // {
    const rows = [];
    let curRow = [];
    while (peek() && peek().t !== "}") {
      curRow.push(parseComparison());
      if (peek() && peek().t === ",") {
        consume();
      } else if (peek() && peek().t === ";") {
        consume();
        rows.push(curRow);
        curRow = [];
      } else {
        break;
      }
    }
    if (curRow.length > 0) rows.push(curRow);
    if (peek() && peek().t === "}") consume();
    return { k: "arr", rows: rows.length > 0 ? rows : [[{ k: "lit", v: "" }]] };
  }

  function parsePrimary() {
    const tok = peek();
    if (!tok) return { k: "lit", v: 0 };
    if (tok.t === "NUM" || tok.t === "STR") {
      consume();
      return { k: "lit", v: tok.v };
    }
    if (tok.t === "ERR") {
      consume();
      return { k: "err", code: tok.v };
    }
    if (tok.t === "{") {
      return parseArrayLiteral();
    }
    if (tok.t === "(") {
      consume();
      const inner = parseComparison();
      if (peek() && peek().t === ")") consume();
      return inner;
    }
    if (tok.t === "SHEET") {
      const sh = consume().v;
      return parseRefOrCall(sh);
    }
    if (tok.t === "ID") {
      return parseRefOrCall(null);
    }
    throw new FormulaError("#VALUE!");
  }

  return parseComparison();
}

function compareScalars(a, b) {
  const na = tryNum(a);
  const nb = tryNum(b);
  if (na !== null && nb !== null) {
    return na - nb;
  }
  return String(a === null || a === undefined ? "" : a)
    .toLowerCase()
    .localeCompare(String(b === null || b === undefined ? "" : b).toLowerCase());
}

function matchesCriteria(cellVal, criteriaRaw) {
  if (criteriaRaw === null || criteriaRaw === undefined || criteriaRaw === "") {
    return cellVal === "" || cellVal === null || cellVal === undefined;
  }
  if (typeof criteriaRaw === "number") {
    const cn = tryNum(cellVal);
    return cn !== null && Math.abs(cn - criteriaRaw) < 1e-9;
  }
  const crit = String(criteriaRaw).trim();
  const opM = /^(<>|<=|>=|<|>|=)(.*)$/.exec(crit);
  if (opM) {
    const op = opM[1];
    const rhs = opM[2].trim();
    const rhsNum = tryNum(rhs);
    const cellNum = tryNum(cellVal);
    if (rhsNum !== null && cellNum !== null) {
      if (op === "=") return Math.abs(cellNum - rhsNum) < 1e-9;
      if (op === "<>") return Math.abs(cellNum - rhsNum) >= 1e-9;
      if (op === "<") return cellNum < rhsNum;
      if (op === "<=") return cellNum <= rhsNum;
      if (op === ">") return cellNum > rhsNum;
      if (op === ">=") return cellNum >= rhsNum;
    }
    const cs = String(cellVal ?? "").toLowerCase();
    const rs = rhs.toLowerCase();
    if (op === "=") return cs === rs;
    if (op === "<>") return cs !== rs;
    return compareScalars(cs, rs) < 0 ? op.includes("<") : op.includes(">");
  }
  const critNum = tryNum(crit);
  const cNum = tryNum(cellVal);
  if (critNum !== null && cNum !== null) {
    return Math.abs(cNum - critNum) < 1e-9;
  }
  if (crit.includes("*") || crit.includes("?")) {
    const escaped = crit
      .replace(/[.+^${}()|[\]\\]/g, "\\$&")
      .replaceAll("*", ".*")
      .replaceAll("?", ".");
    return new RegExp("^" + escaped + "$", "i").test(String(cellVal ?? ""));
  }
  return String(cellVal ?? "").trim().toLowerCase() === crit.toLowerCase();
}

function flattenValues(val) {
  if (Array.isArray(val)) {
    const out = [];
    for (const row of val) {
      if (Array.isArray(row)) {
        for (const item of row) out.push(item);
      } else {
        out.push(row);
      }
    }
    return out;
  }
  return [val];
}

function as2D(val) {
  if (Array.isArray(val)) {
    if (val.length === 0) return [[""]];
    return Array.isArray(val[0]) ? val : [val];
  }
  return [[val]];
}

function scalarKey(v) {
  if (isErr(v)) return `ERR:${v.code}`;
  if (v === null || v === undefined || v === "") return "STR:";
  if (typeof v === "number") return `NUM:${Number(v.toFixed(9))}`;
  if (typeof v === "boolean") return `BOOL:${v}`;
  return `STR:${String(v).trim().toLowerCase()}`;
}

export function recalculateWorkbook(sheets) {
  if (!Array.isArray(sheets) || sheets.length === 0) return 0;

  const sheetIdxByName = new Map();
  sheets.forEach((sh, idx) => {
    sheetIdxByName.set(String(sh.name || "").trim().toLowerCase(), idx);
  });

  // Clear previously spilled child cells before recalculation
  for (const sh of sheets) {
    if (!sh.formulas || typeof sh.formulas !== "object") sh.formulas = {};
    if (!sh.raw_nums || typeof sh.raw_nums !== "object") sh.raw_nums = {};
    if (!sh.num_fmts || typeof sh.num_fmts !== "object") sh.num_fmts = {};
    if (sh.spill_cells && typeof sh.spill_cells === "object") {
      for (const tKey of Object.keys(sh.spill_cells)) {
        if (sh.formulas[tKey]) continue;
        const [rs, cs] = tKey.split(",");
        const rr = Number(rs);
        const cc = Number(cs);
        if (sh.rows && sh.rows[rr] && cc < sh.rows[rr].length) {
          sh.rows[rr][cc] = "";
        }
        delete sh.raw_nums[tKey];
      }
    }
    sh.spill_cells = {};
    sh.spill_ranges = {};
  }

  const origCached = new Map();
  sheets.forEach((sh, shIdx) => {
    if (!sh.formulas || typeof sh.formulas !== "object") return;
    for (const ckey of Object.keys(sh.formulas)) {
      const [rs, cs] = ckey.split(",");
      const rr = Number(rs);
      const cc = Number(cs);
      const hasRaw = sh.raw_nums && typeof sh.raw_nums[ckey] === "number" && Number.isFinite(sh.raw_nums[ckey]);
      const txt = sh.rows && sh.rows[rr] && sh.rows[rr][cc] !== undefined ? String(sh.rows[rr][cc]) : "";
      if (hasRaw || (txt !== "" && !txt.startsWith("#"))) {
        origCached.set(`${shIdx}:${ckey}`, {
          hasRaw,
          rawNum: hasRaw ? sh.raw_nums[ckey] : null,
          text: txt,
        });
      }
    }
  });

  function tryFallbackCached(sh, shIdx, r, c, ckey, formulaStr, fErr) {
    if (
      (fErr.code === "#REF!" && formulaStr.includes("[")) ||
      (fErr.code === "#NAME?" && /\b(?:GETPIVOTDATA|IMPORTRANGE|DUMMYFUNCTION)\b/i.test(formulaStr))
    ) {
      const snap = origCached.get(`${shIdx}:${ckey}`);
      if (snap) {
        if (snap.hasRaw) {
          sh.raw_nums[ckey] = snap.rawNum;
          const fmt = sh.num_fmts[ckey] || (Math.abs(snap.rawNum) >= 1000 ? "int" : "");
          sh.rows[r][c] = formatExcelNumberJs(snap.rawNum, fmt);
        } else {
          delete sh.raw_nums[ckey];
          sh.rows[r][c] = snap.text;
        }
        return true;
      }
    }
    return false;
  }

  const astCache = new Map();
  const evalMemo = new Map();
  const rawResultMemo = new Map();
  const visiting = new Set();

  function resolveSheetIndex(sheetName, fallbackIdx) {
    if (!sheetName) return fallbackIdx;
    const clean = String(sheetName).trim().toLowerCase();
    if (clean.includes("[") || clean.includes("]")) {
      throw new FormulaError("#REF!");
    }
    if (sheetIdxByName.has(clean)) {
      return sheetIdxByName.get(clean);
    }
    throw new FormulaError("#REF!");
  }

  function evaluateFormulaRaw(shIdx, r, c) {
    const sh = sheets[shIdx];
    if (!sh) throw new FormulaError("#REF!");
    const ckey = `${r},${c}`;
    const memoKey = `${shIdx}:${ckey}`;
    if (rawResultMemo.has(memoKey)) {
      const cached = rawResultMemo.get(memoKey);
      if (cached instanceof FormulaError) throw cached;
      return cached;
    }
    const formulaStr = sh.formulas && sh.formulas[ckey];
    if (!formulaStr || typeof formulaStr !== "string" || !formulaStr.startsWith("=")) {
      return getCellValue(shIdx, r, c);
    }
    if (visiting.has(memoKey)) {
      throw new FormulaError("#CYCLE!");
    }
    visiting.add(memoKey);
    try {
      const normFormula = normalizeFormulaExpression(formulaStr);
      let ast = astCache.get(normFormula);
      if (!ast) {
        ast = parseAst(tokenizeFormula(normFormula));
        astCache.set(normFormula, ast);
      }
      const result = evalAst(ast, shIdx, r, c, null);
      rawResultMemo.set(memoKey, result);
      visiting.delete(memoKey);
      if (result instanceof FormulaError) throw result;
      return result;
    } catch (err) {
      visiting.delete(memoKey);
      const fErr = err instanceof FormulaError ? err : new FormulaError("#VALUE!");
      rawResultMemo.set(memoKey, fErr);
      throw fErr;
    }
  }

  function getCellValue(shIdx, r, c) {
    const sh = sheets[shIdx];
    if (!sh) throw new FormulaError("#REF!");
    const maxR = Array.isArray(sh.rows) ? sh.rows.length : 0;
    const maxC = maxR > 0 && Array.isArray(sh.rows[0]) ? sh.rows[0].length : 0;
    if (r < 0 || c < 0 || r >= maxR || c >= maxC) {
      return "";
    }
    const ckey = `${r},${c}`;
    const memoKey = `${shIdx}:${ckey}`;
    if (evalMemo.has(memoKey)) {
      const cached = evalMemo.get(memoKey);
      if (cached instanceof FormulaError) throw cached;
      return cached;
    }

    const formulaStr = sh.formulas && sh.formulas[ckey];
    if (formulaStr && typeof formulaStr === "string" && formulaStr.startsWith("=")) {
      try {
        let result = evaluateFormulaRaw(shIdx, r, c);
        if (Array.isArray(result)) {
          const mat = as2D(result);
          result = mat[0] && mat[0].length > 0 ? mat[0][0] : "";
        }
        evalMemo.set(memoKey, result);
        if (result instanceof FormulaError) throw result;
        return result;
      } catch (err) {
        if (sh.raw_nums && typeof sh.raw_nums[ckey] === "number") {
          evalMemo.set(memoKey, sh.raw_nums[ckey]);
          return sh.raw_nums[ckey];
        }
        const existingTxt = sh.rows[r] && sh.rows[r][c] !== undefined ? sh.rows[r][c] : "";
        if (existingTxt !== "" && !String(existingTxt).startsWith("#")) {
          const parsedExisting = tryNum(existingTxt);
          const fb = parsedExisting !== null ? parsedExisting : existingTxt;
          evalMemo.set(memoKey, fb);
          return fb;
        }
        const fErr = err instanceof FormulaError ? err : new FormulaError("#VALUE!");
        evalMemo.set(memoKey, fErr);
        throw fErr;
      }
    }

    if (sh.raw_nums && Object.prototype.hasOwnProperty.call(sh.raw_nums, ckey)) {
      const rn = sh.raw_nums[ckey];
      if (typeof rn === "number" && Number.isFinite(rn)) {
        evalMemo.set(memoKey, rn);
        return rn;
      }
    }
    const rawTxt = sh.rows[r] && sh.rows[r][c] !== undefined ? String(sh.rows[r][c]) : "";
    if (rawTxt === "") {
      evalMemo.set(memoKey, "");
      return "";
    }
    const maybeNum = tryNum(rawTxt);
    const val = maybeNum !== null && !(rawTxt.length > 1 && rawTxt.startsWith("0") && !rawTxt.startsWith("0.")) ? maybeNum : rawTxt;
    evalMemo.set(memoKey, val);
    return val;
  }

  function getRangeMatrix(shIdx, r1, c1, r2, c2) {
    const sh = sheets[shIdx];
    if (!sh) throw new FormulaError("#REF!");
    const maxR = Array.isArray(sh.rows) ? sh.rows.length : 0;
    const maxC = maxR > 0 && Array.isArray(sh.rows[0]) ? sh.rows[0].length : 0;
    const endR = Math.min(r2, Math.max(0, maxR - 1));
    const endC = Math.min(c2, Math.max(0, maxC - 1));
    const mat = [];
    for (let r = Math.max(0, r1); r <= endR; r += 1) {
      const row = [];
      for (let c = Math.max(0, c1); c <= endC; c += 1) {
        try {
          row.push(getCellValue(shIdx, r, c));
        } catch (err) {
          row.push(err instanceof FormulaError ? err : new FormulaError("#VALUE!"));
        }
      }
      mat.push(row);
    }
    return mat.length > 0 ? mat : [[""]];
  }

  function parseIndirectCoordinates(refText, fallbackShIdx) {
    let s = String(refText ?? "").trim();
    if (!s) throw new FormulaError("#REF!");
    let sheetName = null;
    const bangIdx = s.lastIndexOf("!");
    if (bangIdx > 0) {
      sheetName = s.slice(0, bangIdx).trim();
      if (sheetName.startsWith("'") && sheetName.endsWith("'")) {
        sheetName = sheetName.slice(1, -1).replaceAll("''", "'");
      }
      s = s.slice(bangIdx + 1).trim();
    }
    const targetSh = resolveSheetIndex(sheetName, fallbackShIdx);
    const parts = s.split(":");
    const m1 = CELL_REF_RE.exec(parts[0].trim());
    if (!m1) throw new FormulaError("#REF!");
    const c1 = colLettersToIndex(m1[1]);
    const r1 = Number(m1[2]) - 1;
    if (parts.length === 1) {
      return { shIdx: targetSh, r1, c1, r2: r1, c2: c1 };
    }
    const m2 = CELL_REF_RE.exec(parts[1].trim());
    if (!m2) throw new FormulaError("#REF!");
    const c2 = colLettersToIndex(m2[1]);
    const r2 = Number(m2[2]) - 1;
    return {
      shIdx: targetSh,
      r1: Math.min(r1, r2),
      c1: Math.min(c1, c2),
      r2: Math.max(r1, r2),
      c2: Math.max(c1, c2),
    };
  }

  function resolveReferenceCoords(node, shIdx, curR, curC, env) {
    if (!node) throw new FormulaError("#REF!");
    if (node.k === "cell") {
      return {
        shIdx: resolveSheetIndex(node.sheet, shIdx),
        r1: node.r,
        c1: node.c,
        r2: node.r,
        c2: node.c,
      };
    }
    if (node.k === "spill_ref") {
      const targetSh = resolveSheetIndex(node.sheet, shIdx);
      const tSh = sheets[targetSh];
      const spRange = tSh && tSh.spill_ranges && tSh.spill_ranges[`${node.r},${node.c}`];
      const h = spRange ? spRange[0] : 1;
      const w = spRange ? spRange[1] : 1;
      return {
        shIdx: targetSh,
        r1: node.r,
        c1: node.c,
        r2: node.r + h - 1,
        c2: node.c + w - 1,
      };
    }
    if (node.k === "range") {
      return {
        shIdx: resolveSheetIndex(node.sheet, shIdx),
        r1: node.r1,
        c1: node.c1,
        r2: node.r2,
        c2: node.c2,
      };
    }
    if (node.k === "call" && node.fn === "INDIRECT") {
      const refTxt = evalAst(node.args[0], shIdx, curR, curC, env);
      return parseIndirectCoordinates(refTxt, shIdx);
    }
    if (node.k === "call" && node.fn === "OFFSET") {
      const a = node.args;
      if (a.length < 3) throw new FormulaError("#VALUE!");
      const base = resolveReferenceCoords(a[0], shIdx, curR, curC, env);
      const dRow = Math.trunc(toNum(evalAst(a[1], shIdx, curR, curC, env)));
      const dCol = Math.trunc(toNum(evalAst(a[2], shIdx, curR, curC, env)));
      const baseH = base.r2 - base.r1 + 1;
      const baseW = base.c2 - base.c1 + 1;
      const hasH = a[3] && !(a[3].k === "lit" && a[3].v === "");
      const hasW = a[4] && !(a[4].k === "lit" && a[4].v === "");
      const h = hasH ? Math.trunc(toNum(evalAst(a[3], shIdx, curR, curC, env))) : baseH;
      const w = hasW ? Math.trunc(toNum(evalAst(a[4], shIdx, curR, curC, env))) : baseW;
      if (h < 1 || w < 1) throw new FormulaError("#VALUE!");
      const nr1 = base.r1 + dRow;
      const nc1 = base.c1 + dCol;
      if (nr1 < 0 || nc1 < 0) throw new FormulaError("#REF!");
      return {
        shIdx: base.shIdx,
        r1: nr1,
        c1: nc1,
        r2: nr1 + h - 1,
        c2: nc1 + w - 1,
      };
    }
    throw new FormulaError("#REF!");
  }

  function applyScalarBinary(op, lv, rv) {
    if (isErr(lv)) return lv;
    if (isErr(rv)) return rv;
    if (op === "&") return String(lv ?? "") + String(rv ?? "");
    if (["=", "<>", "<", "<=", ">", ">="].includes(op)) {
      const cmp = compareScalars(lv, rv);
      if (op === "=") return cmp === 0;
      if (op === "<>") return cmp !== 0;
      if (op === "<") return cmp < 0;
      if (op === "<=") return cmp <= 0;
      if (op === ">") return cmp > 0;
      if (op === ">=") return cmp >= 0;
    }
    try {
      const ln = toNum(lv);
      const rn = toNum(rv);
      if (op === "+") return ln + rn;
      if (op === "-") return ln - rn;
      if (op === "*") return ln * rn;
      if (op === "/") {
        if (Math.abs(rn) < 1e-15) return new FormulaError("#DIV/0!");
        return ln / rn;
      }
      if (op === "^") return Math.pow(ln, rn);
    } catch (err) {
      return err instanceof FormulaError ? err : new FormulaError("#VALUE!");
    }
    return new FormulaError("#VALUE!");
  }

  function evalAst(node, shIdx, curR = 0, curC = 0, env = null) {
    if (!node) return 0;
    if (node.k === "lit") return node.v;
    if (node.k === "err") throw new FormulaError(node.code);
    if (node.k === "sym") {
      if (env && env.has(node.name)) return env.get(node.name);
      throw new FormulaError("#NAME?");
    }
    if (node.k === "arr") {
      return node.rows.map((r) => r.map((el) => evalAst(el, shIdx, curR, curC, env)));
    }
    if (node.k === "single") {
      const v = evalAst(node.arg, shIdx, curR, curC, env);
      return Array.isArray(v) ? (as2D(v)[0]?.[0] ?? "") : v;
    }
    if (node.k === "cell") {
      const targetSh = resolveSheetIndex(node.sheet, shIdx);
      return getCellValue(targetSh, node.r, node.c);
    }
    if (node.k === "spill_ref") {
      const targetSh = resolveSheetIndex(node.sheet, shIdx);
      return evaluateFormulaRaw(targetSh, node.r, node.c);
    }
    if (node.k === "range") {
      const targetSh = resolveSheetIndex(node.sheet, shIdx);
      return getRangeMatrix(targetSh, node.r1, node.c1, node.r2, node.c2);
    }
    if (node.k === "un") {
      const av = evalAst(node.arg, shIdx, curR, curC, env);
      if (Array.isArray(av)) {
        return as2D(av).map((row) =>
          row.map((cell) => {
            if (isErr(cell)) return cell;
            try {
              const n = toNum(cell);
              return node.op === "-" ? -n : n;
            } catch (e) {
              return e instanceof FormulaError ? e : new FormulaError("#VALUE!");
            }
          })
        );
      }
      const v = toNum(av);
      return node.op === "-" ? -v : v;
    }
    if (node.k === "pct") {
      const av = evalAst(node.arg, shIdx, curR, curC, env);
      if (Array.isArray(av)) {
        return as2D(av).map((row) =>
          row.map((cell) => {
            if (isErr(cell)) return cell;
            try {
              return toNum(cell) / 100;
            } catch (e) {
              return e instanceof FormulaError ? e : new FormulaError("#VALUE!");
            }
          })
        );
      }
      return toNum(av) / 100;
    }
    if (node.k === "bin") {
      const lv = evalAst(node.l, shIdx, curR, curC, env);
      const rv = evalAst(node.r, shIdx, curR, curC, env);
      const op = node.op;
      if (Array.isArray(lv) || Array.isArray(rv)) {
        const mL = as2D(lv);
        const mR = as2D(rv);
        const h1 = mL.length;
        const w1 = mL[0] ? mL[0].length : 1;
        const h2 = mR.length;
        const w2 = mR[0] ? mR[0].length : 1;
        const H = Math.max(h1, h2);
        const W = Math.max(w1, w2);
        const out = [];
        for (let r = 0; r < H; r += 1) {
          const row = [];
          for (let c = 0; c < W; c += 1) {
            const a = h1 === 1 ? (w1 === 1 ? mL[0][0] : c < w1 ? mL[0][c] : new FormulaError("#N/A")) : r < h1 ? (w1 === 1 ? mL[r][0] : c < w1 ? mL[r][c] : new FormulaError("#N/A")) : new FormulaError("#N/A");
            const b = h2 === 1 ? (w2 === 1 ? mR[0][0] : c < w2 ? mR[0][c] : new FormulaError("#N/A")) : r < h2 ? (w2 === 1 ? mR[r][0] : c < w2 ? mR[r][c] : new FormulaError("#N/A")) : new FormulaError("#N/A");
            row.push(applyScalarBinary(op, a, b));
          }
          out.push(row);
        }
        return H === 1 && W === 1 ? out[0][0] : out;
      }
      const res = applyScalarBinary(op, lv, rv);
      if (isErr(res)) throw res;
      return res;
    }
    if (node.k === "call") {
      return evalFunction(node.fn, node.args, shIdx, curR, curC, env);
    }
    throw new FormulaError("#VALUE!");
  }

  function matchModeCompare(val, target, matchMode, allowWildcard) {
    if (isErr(val)) return false;
    if (matchMode === 2 || (matchMode === 0 && allowWildcard)) {
      return matchesCriteria(val, target);
    }
    if (matchMode === 0) {
      if (typeof target === "number") {
        const vn = tryNum(val);
        return vn !== null && Math.abs(vn - target) < 1e-9;
      }
      const tNum = tryNum(target);
      const vNum = tryNum(val);
      if (tNum !== null && vNum !== null) return Math.abs(vNum - tNum) < 1e-9;
      return String(val ?? "").trim().toLowerCase() === String(target ?? "").trim().toLowerCase();
    }
    return false;
  }

  function evalFunction(fn, args, shIdx, curR = 0, curC = 0, env = null) {
    const evArg = (idx, fallback = "") => (args[idx] ? evalAst(args[idx], shIdx, curR, curC, env) : fallback);
    const hasArg = (idx) => Boolean(args[idx] && !(args[idx].k === "lit" && args[idx].v === ""));

    // --- LET (Lexical Scoping) ---
    if (fn === "LET") {
      if (args.length < 3 || args.length % 2 === 0) throw new FormulaError("#VALUE!");
      const nextEnv = new Map(env || []);
      for (let i = 0; i < args.length - 1; i += 2) {
        const nameNode = args[i];
        const varName =
          nameNode.k === "sym"
            ? nameNode.name
            : nameNode.k === "lit"
              ? String(nameNode.v).trim().toUpperCase()
              : "";
        if (!varName) throw new FormulaError("#NAME?");
        const val = evalAst(args[i + 1], shIdx, curR, curC, nextEnv);
        nextEnv.set(varName, val);
      }
      return evalAst(args[args.length - 1], shIdx, curR, curC, nextEnv);
    }

    // --- Reference & Positioning ---
    if (fn === "OFFSET" || fn === "INDIRECT") {
      const coords = resolveReferenceCoords({ k: "call", fn, args }, shIdx, curR, curC, env);
      if (coords.r1 === coords.r2 && coords.c1 === coords.c2) {
        return getCellValue(coords.shIdx, coords.r1, coords.c1);
      }
      return getRangeMatrix(coords.shIdx, coords.r1, coords.c1, coords.r2, coords.c2);
    }
    if (fn === "ROW") {
      if (!hasArg(0)) return curR + 1;
      return resolveReferenceCoords(args[0], shIdx, curR, curC, env).r1 + 1;
    }
    if (fn === "COLUMN") {
      if (!hasArg(0)) return curC + 1;
      return resolveReferenceCoords(args[0], shIdx, curR, curC, env).c1 + 1;
    }
    if (fn === "ROWS") {
      try {
        const rc = resolveReferenceCoords(args[0], shIdx, curR, curC, env);
        return rc.r2 - rc.r1 + 1;
      } catch {
        return as2D(evArg(0)).length;
      }
    }
    if (fn === "COLUMNS") {
      try {
        const rc = resolveReferenceCoords(args[0], shIdx, curR, curC, env);
        return rc.c2 - rc.c1 + 1;
      } catch {
        const m = as2D(evArg(0));
        return m[0] ? m[0].length : 1;
      }
    }
    if (fn === "FORMULATEXT") {
      const rc = resolveReferenceCoords(args[0], shIdx, curR, curC, env);
      const tSh = sheets[rc.shIdx];
      const f = tSh && tSh.formulas && tSh.formulas[`${rc.r1},${rc.c1}`];
      if (!f) throw new FormulaError("#N/A");
      return f;
    }
    if (fn === "ISFORMULA") {
      try {
        const rc = resolveReferenceCoords(args[0], shIdx, curR, curC, env);
        const tSh = sheets[rc.shIdx];
        return Boolean(tSh && tSh.formulas && tSh.formulas[`${rc.r1},${rc.c1}`]);
      } catch {
        return false;
      }
    }

    // --- Dynamic Array Functions ---
    if (fn === "SINGLE") {
      const v = evArg(0);
      return Array.isArray(v) ? (as2D(v)[0]?.[0] ?? "") : v;
    }
    if (fn === "FILTER") {
      const mat = as2D(evArg(0));
      const inc = as2D(evArg(1));
      const out = [];
      if (mat.length === inc.length && inc[0].length === 1) {
        for (let r = 0; r < mat.length; r += 1) {
          if (isTruthyMask(inc[r][0])) out.push([...mat[r]]);
        }
      } else if (mat[0].length === inc[0].length && inc.length === 1) {
        const keepCols = [];
        for (let c = 0; c < mat[0].length; c += 1) {
          if (isTruthyMask(inc[0][c])) keepCols.push(c);
        }
        if (keepCols.length > 0) {
          for (let r = 0; r < mat.length; r += 1) {
            out.push(keepCols.map((c) => mat[r][c]));
          }
        }
      } else if (mat.length === inc.length && mat[0].length === inc[0].length) {
        for (let r = 0; r < mat.length; r += 1) {
          if (inc[r].some((cell) => isTruthyMask(cell))) out.push([...mat[r]]);
        }
      } else {
        throw new FormulaError("#VALUE!");
      }
      if (out.length === 0) {
        if (hasArg(2)) return evArg(2);
        throw new FormulaError("#CALC!");
      }
      return out.length === 1 && out[0].length === 1 ? out[0][0] : out;
    }
    if (fn === "UNIQUE") {
      const mat = as2D(evArg(0));
      const byCol = hasArg(1) ? toBool(evArg(1)) : false;
      const exactlyOnce = hasArg(2) ? toBool(evArg(2)) : false;
      const items = byCol
        ? Array.from({ length: mat[0].length }, (_, c) => mat.map((row) => row[c]))
        : mat.map((row) => [...row]);
      const counts = new Map();
      const keys = items.map((vec) => vec.map(scalarKey).join("|"));
      keys.forEach((k) => counts.set(k, (counts.get(k) || 0) + 1));
      const seen = new Set();
      const kept = [];
      items.forEach((vec, idx) => {
        const k = keys[idx];
        if (exactlyOnce && counts.get(k) !== 1) return;
        if (!seen.has(k)) {
          seen.add(k);
          kept.push(vec);
        }
      });
      if (kept.length === 0) throw new FormulaError("#CALC!");
      if (byCol) {
        const h = kept[0].length;
        return Array.from({ length: h }, (_, r) => kept.map((colVec) => colVec[r]));
      }
      return kept;
    }
    if (fn === "SORT") {
      const mat = as2D(evArg(0)).map((r) => [...r]);
      const sortIdx = hasArg(1) ? Math.trunc(toNum(evArg(1))) - 1 : 0;
      const sortOrder = hasArg(2) ? Math.trunc(toNum(evArg(2))) : 1;
      const byCol = hasArg(3) ? toBool(evArg(3)) : false;
      const dir = sortOrder < 0 ? -1 : 1;
      if (byCol) {
        const cols = Array.from({ length: mat[0].length }, (_, c) => mat.map((r) => r[c]));
        if (sortIdx < 0 || sortIdx >= mat.length) throw new FormulaError("#VALUE!");
        cols.sort((a, b) => compareScalars(a[sortIdx], b[sortIdx]) * dir);
        return Array.from({ length: mat.length }, (_, r) => cols.map((col) => col[r]));
      }
      if (sortIdx < 0 || sortIdx >= mat[0].length) throw new FormulaError("#VALUE!");
      mat.sort((a, b) => compareScalars(a[sortIdx], b[sortIdx]) * dir);
      return mat;
    }
    if (fn === "SORTBY") {
      const mat = as2D(evArg(0));
      const pairs = [];
      for (let i = 1; i < args.length; i += 2) {
        const byVec = flattenValues(evArg(i));
        const order = i + 1 < args.length ? Math.trunc(toNum(evArg(i + 1))) : 1;
        pairs.push({ byVec, dir: order < 0 ? -1 : 1 });
      }
      const indices = Array.from({ length: mat.length }, (_, i) => i);
      indices.sort((ia, ib) => {
        for (const p of pairs) {
          const c = compareScalars(p.byVec[ia] ?? "", p.byVec[ib] ?? "") * p.dir;
          if (c !== 0) return c;
        }
        return ia - ib;
      });
      return indices.map((idx) => [...mat[idx]]);
    }
    if (fn === "SEQUENCE") {
      const rCnt = Math.max(1, Math.min(2000, Math.trunc(toNum(evArg(0, 1)))));
      const cCnt = hasArg(1) ? Math.max(1, Math.min(64, Math.trunc(toNum(evArg(1, 1))))) : 1;
      const start = hasArg(2) ? toNum(evArg(2, 1)) : 1;
      const step = hasArg(3) ? toNum(evArg(3, 1)) : 1;
      let cur = start;
      const out = [];
      for (let r = 0; r < rCnt; r += 1) {
        const row = [];
        for (let c = 0; c < cCnt; c += 1) {
          row.push(cur);
          cur += step;
        }
        out.push(row);
      }
      return out.length === 1 && out[0].length === 1 ? out[0][0] : out;
    }
    if (fn === "TAKE" || fn === "DROP") {
      let mat = as2D(evArg(0));
      if (hasArg(1)) {
        const rArg = Math.trunc(toNum(evArg(1)));
        if (fn === "TAKE") {
          mat = rArg >= 0 ? mat.slice(0, rArg) : mat.slice(Math.max(0, mat.length + rArg));
        } else {
          mat = rArg >= 0 ? mat.slice(rArg) : mat.slice(0, Math.max(0, mat.length + rArg));
        }
      }
      if (hasArg(2) && mat.length > 0) {
        const cArg = Math.trunc(toNum(evArg(2)));
        mat = mat.map((row) =>
          fn === "TAKE"
            ? cArg >= 0 ? row.slice(0, cArg) : row.slice(Math.max(0, row.length + cArg))
            : cArg >= 0 ? row.slice(cArg) : row.slice(0, Math.max(0, row.length + cArg))
        );
      }
      if (mat.length === 0 || (mat[0] && mat[0].length === 0)) throw new FormulaError("#CALC!");
      return mat.length === 1 && mat[0].length === 1 ? mat[0][0] : mat;
    }
    if (fn === "CHOOSECOLS" || fn === "CHOOSEROWS") {
      const mat = as2D(evArg(0));
      const picks = [];
      for (let i = 1; i < args.length; i += 1) {
        for (const item of flattenValues(evArg(i))) {
          picks.push(Math.trunc(toNum(item)));
        }
      }
      if (picks.length === 0) throw new FormulaError("#VALUE!");
      if (fn === "CHOOSECOLS") {
        const w = mat[0].length;
        const idxList = picks.map((p) => {
          const idx = p > 0 ? p - 1 : w + p;
          if (idx < 0 || idx >= w) throw new FormulaError("#VALUE!");
          return idx;
        });
        return mat.map((row) => idxList.map((ci) => row[ci]));
      }
      const h = mat.length;
      return picks.map((p) => {
        const idx = p > 0 ? p - 1 : h + p;
        if (idx < 0 || idx >= h) throw new FormulaError("#VALUE!");
        return [...mat[idx]];
      });
    }
    if (fn === "TOCOL" || fn === "TOROW") {
      const mat = as2D(evArg(0));
      const ignore = hasArg(1) ? Math.trunc(toNum(evArg(1))) : 0;
      const byCol = hasArg(2) ? toBool(evArg(2)) : false;
      const items = [];
      const pushIfOk = (v) => {
        const blank = v === "" || v === null || v === undefined;
        const err = isErr(v);
        if ((ignore === 1 || ignore === 3) && blank) return;
        if ((ignore === 2 || ignore === 3) && err) return;
        items.push(v);
      };
      if (byCol) {
        for (let c = 0; c < mat[0].length; c += 1) {
          for (let r = 0; r < mat.length; r += 1) pushIfOk(mat[r][c]);
        }
      } else {
        for (let r = 0; r < mat.length; r += 1) {
          for (let c = 0; c < mat[0].length; c += 1) pushIfOk(mat[r][c]);
        }
      }
      if (items.length === 0) throw new FormulaError("#CALC!");
      return fn === "TOCOL" ? items.map((x) => [x]) : [items];
    }
    if (fn === "VSTACK") {
      const mats = args.map((_, i) => as2D(evArg(i)));
      const maxW = Math.max(...mats.map((m) => m[0].length));
      const out = [];
      for (const m of mats) {
        for (const r of m) {
          const row = [...r];
          while (row.length < maxW) row.push(new FormulaError("#N/A"));
          out.push(row);
        }
      }
      return out;
    }
    if (fn === "HSTACK") {
      const mats = args.map((_, i) => as2D(evArg(i)));
      const maxH = Math.max(...mats.map((m) => m.length));
      const out = [];
      for (let r = 0; r < maxH; r += 1) {
        const row = [];
        for (const m of mats) {
          const w = m[0].length;
          if (r < m.length) row.push(...m[r]);
          else for (let k = 0; k < w; k += 1) row.push(new FormulaError("#N/A"));
        }
        out.push(row);
      }
      return out;
    }
    if (fn === "TRANSPOSE") {
      const mat = as2D(evArg(0));
      const h = mat.length;
      const w = mat[0].length;
      return Array.from({ length: w }, (_, c) => Array.from({ length: h }, (_, r) => mat[r][c]));
    }
    if (fn === "EXPAND") {
      const mat = as2D(evArg(0));
      const targetR = hasArg(1) ? Math.trunc(toNum(evArg(1))) : mat.length;
      const targetC = hasArg(2) ? Math.trunc(toNum(evArg(2))) : mat[0].length;
      const pad = hasArg(3) ? evArg(3) : new FormulaError("#N/A");
      if (targetR < mat.length || targetC < mat[0].length) throw new FormulaError("#VALUE!");
      return Array.from({ length: targetR }, (_, r) =>
        Array.from({ length: targetC }, (_, c) => (r < mat.length && c < mat[0].length ? mat[r][c] : pad))
      );
    }

    // --- Logical & Error ---
    if (fn === "CHOOSE") {
      const idxRaw = evArg(0);
      if (Array.isArray(idxRaw)) {
        const picks = flattenValues(idxRaw).map((x) => Math.trunc(toNum(x)));
        const cols = picks.map((idx) => {
          if (idx < 1 || idx >= args.length) throw new FormulaError("#VALUE!");
          return as2D(evArg(idx));
        });
        const maxH = Math.max(...cols.map((m) => m.length));
        const out = [];
        for (let r = 0; r < maxH; r += 1) {
          const row = [];
          for (const m of cols) {
            if (r < m.length) row.push(...m[r]);
            else row.push(new FormulaError("#N/A"));
          }
          out.push(row);
        }
        return out;
      }
      const idx = Math.trunc(toNum(idxRaw));
      if (idx < 1 || idx >= args.length) throw new FormulaError("#VALUE!");
      return evArg(idx);
    }
    if (fn === "IF") {
      const condRaw = evArg(0);
      if (Array.isArray(condRaw)) {
        const mC = as2D(condRaw);
        const mT = args[1] ? as2D(evArg(1)) : [[true]];
        const mF = args[2] ? as2D(evArg(2)) : [[false]];
        const H = Math.max(mC.length, mT.length, mF.length);
        const W = Math.max(mC[0].length, mT[0].length, mF[0].length);
        const pick = (m, r, c) => m[m.length === 1 ? 0 : Math.min(r, m.length - 1)][m[0].length === 1 ? 0 : Math.min(c, m[0].length - 1)];
        return Array.from({ length: H }, (_, r) =>
          Array.from({ length: W }, (_, c) => {
            const cv = pick(mC, r, c);
            if (isErr(cv)) return cv;
            return isTruthyMask(cv) ? pick(mT, r, c) : pick(mF, r, c);
          })
        );
      }
      if (toBool(condRaw)) return args[1] ? evArg(1) : true;
      return args[2] ? evArg(2) : false;
    }
    if (fn === "IFS") {
      for (let i = 0; i + 1 < args.length; i += 2) {
        if (toBool(evArg(i))) return evArg(i + 1);
      }
      throw new FormulaError("#N/A");
    }
    if (fn === "SWITCH") {
      const expr = evArg(0);
      for (let i = 1; i + 1 < args.length; i += 2) {
        if (compareScalars(expr, evArg(i)) === 0) return evArg(i + 1);
      }
      if (args.length % 2 === 0) return evArg(args.length - 1);
      throw new FormulaError("#N/A");
    }
    if (fn === "IFERROR" || fn === "IFNA") {
      try {
        const v = evArg(0);
        if (Array.isArray(v)) {
          const fb = hasArg(1) ? evArg(1) : "";
          return as2D(v).map((row) =>
            row.map((cell) => (isErr(cell) && (fn === "IFERROR" || cell.code === "#N/A") ? fb : cell))
          );
        }
        if (isErr(v)) throw v;
        return v;
      } catch (err) {
        if (fn === "IFNA" && err instanceof FormulaError && err.code !== "#N/A") throw err;
        return args[1] ? evArg(1) : "";
      }
    }
    if (fn === "ISERROR") {
      try {
        return isErr(evArg(0));
      } catch {
        return true;
      }
    }
    if (fn === "ISERR") {
      try {
        const v = evArg(0);
        return isErr(v) && v.code !== "#N/A";
      } catch (e) {
        return !(e instanceof FormulaError && e.code === "#N/A");
      }
    }
    if (fn === "ISNA") {
      try {
        const v = evArg(0);
        return isErr(v) && v.code === "#N/A";
      } catch (e) {
        return e instanceof FormulaError && e.code === "#N/A";
      }
    }
    if (fn === "TRUE") return true;
    if (fn === "FALSE") return false;
    if (fn === "NA") throw new FormulaError("#N/A");
    if (fn === "ISNUMBER") {
      try {
        const v = evArg(0);
        return typeof v === "number" && Number.isFinite(v);
      } catch {
        return false;
      }
    }
    if (fn === "ISTEXT") {
      try {
        const v = evArg(0);
        return typeof v === "string" && v !== "";
      } catch {
        return false;
      }
    }
    if (fn === "ISNONTEXT") {
      try {
        const v = evArg(0);
        return typeof v !== "string" || v === "";
      } catch {
        return true;
      }
    }
    if (fn === "ISLOGICAL") {
      try {
        return typeof evArg(0) === "boolean";
      } catch {
        return false;
      }
    }
    if (fn === "ISBLANK") {
      const v = evArg(0);
      return v === "" || v === null || v === undefined;
    }
    if (fn === "N") {
      const v = evArg(0);
      if (typeof v === "number") return v;
      if (typeof v === "boolean") return v ? 1 : 0;
      return 0;
    }
    if (fn === "AND") {
      for (const a of args) {
        for (const item of flattenValues(evalAst(a, shIdx, curR, curC, env))) {
          if (item === "" || item === null) continue;
          if (!toBool(item)) return false;
        }
      }
      return true;
    }
    if (fn === "OR") {
      for (const a of args) {
        for (const item of flattenValues(evalAst(a, shIdx, curR, curC, env))) {
          if (item === "" || item === null) continue;
          if (toBool(item)) return true;
        }
      }
      return false;
    }
    if (fn === "XOR") {
      let trueCount = 0;
      for (const a of args) {
        for (const item of flattenValues(evalAst(a, shIdx, curR, curC, env))) {
          if (item === "" || item === null) continue;
          if (toBool(item)) trueCount += 1;
        }
      }
      return trueCount % 2 === 1;
    }
    if (fn === "NOT") return !toBool(evArg(0));

    // --- Math & Aggregation ---
    if (fn === "SUM") {
      let s = 0;
      for (const a of args) {
        const ev = evalAst(a, shIdx, curR, curC, env);
        if (Array.isArray(ev)) {
          for (const item of flattenValues(ev)) {
            if (isErr(item)) throw item;
            const n = tryNum(item);
            if (n !== null) s += n;
          }
        } else {
          s += toNum(ev);
        }
      }
      return s;
    }
    if (fn === "PRODUCT") {
      let prod = 1;
      let anyNum = false;
      for (const a of args) {
        for (const item of flattenValues(evalAst(a, shIdx, curR, curC, env))) {
          if (isErr(item)) throw item;
          const n = tryNum(item);
          if (n !== null) {
            prod *= n;
            anyNum = true;
          }
        }
      }
      return anyNum ? prod : 0;
    }
    if (fn === "AVERAGE" || fn === "AVERAGEA") {
      let s = 0;
      let c = 0;
      for (const a of args) {
        for (const item of flattenValues(evalAst(a, shIdx, curR, curC, env))) {
          if (isErr(item)) throw item;
          const n = tryNum(item);
          if (n !== null) {
            s += n;
            c += 1;
          } else if (fn === "AVERAGEA" && item !== "" && item !== null) {
            s += typeof item === "boolean" ? (item ? 1 : 0) : 0;
            c += 1;
          }
        }
      }
      if (c === 0) throw new FormulaError("#DIV/0!");
      return s / c;
    }
    if (fn === "MIN" || fn === "MAX" || fn === "MINA" || fn === "MAXA") {
      const nums = [];
      for (const a of args) {
        for (const item of flattenValues(evalAst(a, shIdx, curR, curC, env))) {
          if (isErr(item)) throw item;
          const n = tryNum(item);
          if (n !== null) nums.push(n);
          else if ((fn === "MINA" || fn === "MAXA") && typeof item === "boolean") nums.push(item ? 1 : 0);
        }
      }
      if (nums.length === 0) return 0;
      return fn.startsWith("MIN") ? Math.min(...nums) : Math.max(...nums);
    }
    if (fn === "COUNT" || fn === "COUNTA" || fn === "COUNTBLANK") {
      let cnt = 0;
      for (const a of args) {
        for (const item of flattenValues(evalAst(a, shIdx, curR, curC, env))) {
          if (fn === "COUNT") {
            if (tryNum(item) !== null) cnt += 1;
          } else if (fn === "COUNTBLANK") {
            if (item === "" || item === null || item === undefined) cnt += 1;
          } else if (item !== "" && item !== null && item !== undefined) {
            cnt += 1;
          }
        }
      }
      return cnt;
    }
    if (fn === "SUBTOTAL" || fn === "AGGREGATE") {
      const rawCode = Math.trunc(toNum(evArg(0)));
      const code = rawCode > 100 ? rawCode - 100 : rawCode;
      const startIdx = fn === "AGGREGATE" ? 2 : 1;
      const refArgs = args.slice(startIdx);
      const subMap = {
        1: "AVERAGE", 2: "COUNT", 3: "COUNTA", 4: "MAX", 5: "MIN",
        6: "PRODUCT", 9: "SUM", 10: "VAR.S", 11: "VAR.P",
        7: "STDEV.S", 8: "STDEV.P", 12: "MEDIAN", 14: "LARGE", 15: "SMALL",
      };
      const targetFn = subMap[code];
      if (!targetFn) throw new FormulaError("#VALUE!");
      return evalFunction(targetFn, refArgs, shIdx, curR, curC, env);
    }
    if (fn === "ROUND" || fn === "ROUNDUP" || fn === "ROUNDDOWN" || fn === "TRUNC") {
      const num = toNum(evArg(0));
      const digits = hasArg(1) ? Math.trunc(toNum(evArg(1))) : 0;
      const factor = Math.pow(10, digits);
      if (fn === "ROUND") return Math.sign(num) * (Math.round(Math.abs(num) * factor) / factor);
      if (fn === "ROUNDUP") return Math.sign(num) * (Math.ceil(Math.abs(num) * factor - 1e-12) / factor);
      return Math.sign(num) * (Math.floor(Math.abs(num) * factor + 1e-12) / factor);
    }
    if (fn === "MROUND") {
      const num = toNum(evArg(0));
      const mult = toNum(evArg(1));
      if (mult === 0) return 0;
      if (num * mult < 0) throw new FormulaError("#NUM!");
      return Math.round(num / mult) * mult;
    }
    if (fn === "CEILING" || fn === "CEILING.MATH") {
      const num = toNum(evArg(0));
      const sig = hasArg(1) ? toNum(evArg(1)) : 1;
      if (sig === 0) return 0;
      return Math.ceil(num / sig) * sig;
    }
    if (fn === "FLOOR" || fn === "FLOOR.MATH") {
      const num = toNum(evArg(0));
      const sig = hasArg(1) ? toNum(evArg(1)) : 1;
      if (sig === 0) throw new FormulaError("#DIV/0!");
      return Math.floor(num / sig) * sig;
    }
    if (fn === "INT") return Math.floor(toNum(evArg(0)));
    if (fn === "ABS") return Math.abs(toNum(evArg(0)));
    if (fn === "SIGN") return Math.sign(toNum(evArg(0)));
    if (fn === "SQRT") {
      const n = toNum(evArg(0));
      if (n < 0) throw new FormulaError("#NUM!");
      return Math.sqrt(n);
    }
    if (fn === "EXP") return Math.exp(toNum(evArg(0)));
    if (fn === "LN") {
      const n = toNum(evArg(0));
      if (n <= 0) throw new FormulaError("#NUM!");
      return Math.log(n);
    }
    if (fn === "LOG10") {
      const n = toNum(evArg(0));
      if (n <= 0) throw new FormulaError("#NUM!");
      return Math.log10(n);
    }
    if (fn === "LOG") {
      const n = toNum(evArg(0));
      const base = hasArg(1) ? toNum(evArg(1)) : 10;
      if (n <= 0 || base <= 0 || base === 1) throw new FormulaError("#NUM!");
      return Math.log(n) / Math.log(base);
    }
    if (fn === "PI") return Math.PI;
    if (fn === "RAND") return Math.random();
    if (fn === "RANDBETWEEN") {
      const lo = Math.ceil(toNum(evArg(0)));
      const hi = Math.floor(toNum(evArg(1)));
      if (lo > hi) throw new FormulaError("#NUM!");
      return Math.floor(Math.random() * (hi - lo + 1)) + lo;
    }
    if (fn === "MOD") {
      const a = toNum(evArg(0));
      const b = toNum(evArg(1));
      if (Math.abs(b) < 1e-15) throw new FormulaError("#DIV/0!");
      return a - b * Math.floor(a / b);
    }
    if (fn === "QUOTIENT") {
      const a = toNum(evArg(0));
      const b = toNum(evArg(1));
      if (Math.abs(b) < 1e-15) throw new FormulaError("#DIV/0!");
      return Math.trunc(a / b);
    }
    if (fn === "POWER") return Math.pow(toNum(evArg(0)), toNum(evArg(1)));
    if (fn === "SUMPRODUCT") {
      const arrays = args.map((a) => flattenValues(evalAst(a, shIdx, curR, curC, env)));
      if (arrays.length === 0) return 0;
      const len = Math.min(...arrays.map((ar) => ar.length));
      let total = 0;
      for (let i = 0; i < len; i += 1) {
        let prod = 1;
        for (const ar of arrays) prod *= tryNum(ar[i]) ?? 0;
        total += prod;
      }
      return total;
    }

    // --- Statistical ---
    if (
      fn === "MEDIAN" || fn === "MODE" || fn === "MODE.SNGL" ||
      fn === "LARGE" || fn === "SMALL" || fn === "PERCENTILE" || fn === "PERCENTILE.INC" ||
      fn === "PERCENTILE.EXC" || fn === "QUARTILE" || fn === "QUARTILE.INC" ||
      fn === "STDEV" || fn === "STDEV.S" || fn === "STDEV.P" || fn === "VAR" || fn === "VAR.S" || fn === "VAR.P"
    ) {
      const needK = ["LARGE", "SMALL", "PERCENTILE", "PERCENTILE.INC", "PERCENTILE.EXC", "QUARTILE", "QUARTILE.INC"].includes(fn);
      const valArgs = needK ? args.slice(0, -1) : args;
      const nums = [];
      for (const a of valArgs) {
        for (const item of flattenValues(evalAst(a, shIdx, curR, curC, env))) {
          const n = tryNum(item);
          if (n !== null) nums.push(n);
        }
      }
      if (nums.length === 0) throw new FormulaError("#NUM!");
      nums.sort((a, b) => a - b);
      if (fn === "MEDIAN") {
        const mid = Math.floor(nums.length / 2);
        return nums.length % 2 === 1 ? nums[mid] : (nums[mid - 1] + nums[mid]) / 2;
      }
      if (fn === "MODE" || fn === "MODE.SNGL") {
        const freq = new Map();
        let best = nums[0];
        let bestCnt = 0;
        for (const n of nums) {
          const c = (freq.get(n) || 0) + 1;
          freq.set(n, c);
          if (c > bestCnt) {
            bestCnt = c;
            best = n;
          }
        }
        if (bestCnt <= 1) throw new FormulaError("#N/A");
        return best;
      }
      if (fn === "LARGE" || fn === "SMALL") {
        const k = Math.trunc(toNum(evArg(args.length - 1)));
        if (k < 1 || k > nums.length) throw new FormulaError("#NUM!");
        return fn === "LARGE" ? nums[nums.length - k] : nums[k - 1];
      }
      if (fn.startsWith("PERCENTILE") || fn.startsWith("QUARTILE")) {
        let p = toNum(evArg(args.length - 1));
        if (fn.startsWith("QUARTILE")) p = p / 4;
        if (p < 0 || p > 1) throw new FormulaError("#NUM!");
        const idx = p * (nums.length - 1);
        const lo = Math.floor(idx);
        const hi = Math.ceil(idx);
        return nums[lo] + (nums[hi] - nums[lo]) * (idx - lo);
      }
      const isPop = fn.endsWith(".P");
      if (!isPop && nums.length < 2) throw new FormulaError("#DIV/0!");
      const mean = nums.reduce((a, b) => a + b, 0) / nums.length;
      const sumSq = nums.reduce((a, b) => a + Math.pow(b - mean, 2), 0);
      const variance = sumSq / (isPop ? nums.length : nums.length - 1);
      return fn.startsWith("VAR") ? variance : Math.sqrt(variance);
    }
    if (fn === "RANK" || fn === "RANK.EQ" || fn === "RANK.AVG") {
      const target = toNum(evArg(0));
      const nums = flattenValues(evArg(1)).map((x) => tryNum(x)).filter((x) => x !== null);
      const asc = hasArg(2) ? toNum(evArg(2)) !== 0 : false;
      nums.sort((a, b) => (asc ? a - b : b - a));
      const matches = [];
      nums.forEach((n, i) => {
        if (Math.abs(n - target) < 1e-9) matches.push(i + 1);
      });
      if (matches.length === 0) throw new FormulaError("#N/A");
      return fn === "RANK.AVG" ? matches.reduce((a, b) => a + b, 0) / matches.length : matches[0];
    }

    // --- Lookup & Reference ---
    if (fn === "INDEX") {
      const mat = as2D(evArg(0));
      const rArg = hasArg(1) ? Math.trunc(toNum(evArg(1))) : 0;
      const cArg = hasArg(2) ? Math.trunc(toNum(evArg(2))) : 0;
      if (rArg === 0 && cArg > 0) {
        const ci = cArg - 1;
        if (ci >= mat[0].length) throw new FormulaError("#REF!");
        return mat.map((row) => [row[ci]]);
      }
      if (cArg === 0 && rArg > 0 && args.length >= 3) {
        const ri = rArg - 1;
        if (ri >= mat.length) throw new FormulaError("#REF!");
        return [[...mat[ri]]];
      }
      if (mat.length === 1 && mat[0].length > 1 && args.length === 2) {
        const idx = rArg - 1;
        if (idx < 0 || idx >= mat[0].length) throw new FormulaError("#REF!");
        const v = mat[0][idx];
        if (isErr(v)) throw v;
        return v;
      }
      const rIdx = Math.max(0, (rArg || 1) - 1);
      const cIdx = Math.max(0, (cArg || 1) - 1);
      if (rIdx >= mat.length || !mat[rIdx] || cIdx >= mat[rIdx].length) throw new FormulaError("#REF!");
      const v = mat[rIdx][cIdx];
      if (isErr(v)) throw v;
      return v;
    }
    if (fn === "MATCH" || fn === "XMATCH") {
      const target = evArg(0);
      const arr = flattenValues(evArg(1));
      const defaultMode = fn === "XMATCH" ? 0 : 1;
      const matchMode = hasArg(2) ? Math.trunc(toNum(evArg(2))) : defaultMode;
      const searchMode = hasArg(3) ? Math.trunc(toNum(evArg(3))) : 1;
      const step = searchMode < 0 ? -1 : 1;
      const start = step > 0 ? 0 : arr.length - 1;
      if (matchMode === 0 || matchMode === 2) {
        for (let i = start; i >= 0 && i < arr.length; i += step) {
          if (matchModeCompare(arr[i], target, matchMode, fn === "MATCH")) return i + 1;
        }
        throw new FormulaError("#N/A");
      }
      let bestIdx = -1;
      for (let i = 0; i < arr.length; i += 1) {
        const v = arr[i];
        if (isErr(v) || v === "" || v === null || v === undefined) continue;
        const cmp = compareScalars(v, target);
        if (matchMode > 0) {
          if (cmp <= 0 && (bestIdx < 0 || compareScalars(v, arr[bestIdx]) >= 0)) bestIdx = i;
        } else if (cmp >= 0 && (bestIdx < 0 || compareScalars(v, arr[bestIdx]) <= 0)) {
          bestIdx = i;
        }
      }
      if (bestIdx < 0) throw new FormulaError("#N/A");
      return bestIdx + 1;
    }
    if (fn === "XLOOKUP") {
      const target = evArg(0);
      const lookMat = as2D(evArg(1));
      const retMat = as2D(evArg(2));
      const matchMode = hasArg(4) ? Math.trunc(toNum(evArg(4))) : 0;
      const searchMode = hasArg(5) ? Math.trunc(toNum(evArg(5))) : 1;
      const isHoriz = lookMat.length === 1 && lookMat[0].length > 1;
      const lookArr = isHoriz ? lookMat[0] : lookMat.map((r) => r[0]);
      const step = searchMode < 0 ? -1 : 1;
      const start = step > 0 ? 0 : lookArr.length - 1;
      let hitIdx = -1;
      if (matchMode === 0 || matchMode === 2) {
        for (let i = start; i >= 0 && i < lookArr.length; i += step) {
          if (matchModeCompare(lookArr[i], target, matchMode, false)) {
            hitIdx = i;
            break;
          }
        }
      } else {
        for (let i = 0; i < lookArr.length; i += 1) {
          const v = lookArr[i];
          if (isErr(v) || v === "") continue;
          const cmp = compareScalars(v, target);
          if (matchMode === -1 && cmp <= 0 && (hitIdx < 0 || compareScalars(v, lookArr[hitIdx]) >= 0)) hitIdx = i;
          if (matchMode === 1 && cmp >= 0 && (hitIdx < 0 || compareScalars(v, lookArr[hitIdx]) <= 0)) hitIdx = i;
        }
      }
      if (hitIdx < 0) {
        if (hasArg(3)) return evArg(3);
        throw new FormulaError("#N/A");
      }
      if (isHoriz) {
        if (retMat.length === 1) return hitIdx < retMat[0].length ? retMat[0][hitIdx] : "";
        return retMat.map((row) => [hitIdx < row.length ? row[hitIdx] : ""]);
      }
      if (hitIdx >= retMat.length) return "";
      return retMat[hitIdx].length === 1 ? retMat[hitIdx][0] : [retMat[hitIdx]];
    }
    if (fn === "LOOKUP") {
      const target = evArg(0);
      const lookMat = as2D(evArg(1));
      const lookVec = flattenValues(lookMat);
      const resVec = hasArg(2) ? flattenValues(evArg(2)) : lookVec;
      let best = -1;
      for (let i = 0; i < lookVec.length; i += 1) {
        const v = lookVec[i];
        if (isErr(v) || v === "") continue;
        if (compareScalars(v, target) <= 0) best = i;
      }
      if (best < 0 || best >= resVec.length) throw new FormulaError("#N/A");
      return resVec[best];
    }
    if (fn === "VLOOKUP" || fn === "HLOOKUP") {
      const target = evArg(0);
      const mat = as2D(evArg(1));
      const idxNum = Math.trunc(toNum(evArg(2))) - 1;
      const approx = hasArg(3) ? toBool(evArg(3)) : true;
      if (idxNum < 0) throw new FormulaError("#VALUE!");
      if (fn === "VLOOKUP") {
        let matchedRow = -1;
        for (let r = 0; r < mat.length; r += 1) {
          const keyVal = mat[r][0];
          if (isErr(keyVal) || keyVal === "") continue;
          if (!approx) {
            if (matchesCriteria(keyVal, target)) {
              matchedRow = r;
              break;
            }
          } else if (compareScalars(keyVal, target) <= 0) {
            matchedRow = r;
          }
        }
        if (matchedRow < 0 || idxNum >= mat[matchedRow].length) throw new FormulaError("#N/A");
        const out = mat[matchedRow][idxNum];
        if (isErr(out)) throw out;
        return out;
      }
      let matchedCol = -1;
      const firstRow = mat[0] || [];
      for (let c = 0; c < firstRow.length; c += 1) {
        const keyVal = firstRow[c];
        if (isErr(keyVal) || keyVal === "") continue;
        if (!approx) {
          if (matchesCriteria(keyVal, target)) {
            matchedCol = c;
            break;
          }
        } else if (compareScalars(keyVal, target) <= 0) {
          matchedCol = c;
        }
      }
      if (matchedCol < 0 || idxNum >= mat.length) throw new FormulaError("#N/A");
      const out = mat[idxNum][matchedCol];
      if (isErr(out)) throw out;
      return out;
    }

    // --- Conditional Aggregations ---
    if (fn === "SUMIF" || fn === "COUNTIF" || fn === "AVERAGEIF") {
      const critArr = flattenValues(evArg(0));
      const crit = evArg(1);
      const valArr = fn !== "COUNTIF" && hasArg(2) ? flattenValues(evArg(2)) : critArr;
      let acc = 0;
      let cnt = 0;
      for (let i = 0; i < critArr.length; i += 1) {
        if (!isErr(critArr[i]) && matchesCriteria(critArr[i], crit)) {
          if (fn === "COUNTIF") {
            cnt += 1;
          } else {
            const n = tryNum(valArr[i]);
            if (n !== null) {
              acc += n;
              cnt += 1;
            }
          }
        }
      }
      if (fn === "COUNTIF") return cnt;
      if (fn === "AVERAGEIF") {
        if (cnt === 0) throw new FormulaError("#DIV/0!");
        return acc / cnt;
      }
      return acc;
    }
    if (fn === "SUMIFS" || fn === "COUNTIFS" || fn === "AVERAGEIFS" || fn === "MINIFS" || fn === "MAXIFS") {
      const hasValRange = fn !== "COUNTIFS";
      const valArr = hasValRange ? flattenValues(evArg(0)) : null;
      const pairStart = hasValRange ? 1 : 0;
      const pairs = [];
      for (let p = pairStart; p + 1 < args.length; p += 2) {
        pairs.push({
          arr: flattenValues(evArg(p)),
          crit: evArg(p + 1),
        });
      }
      if (pairs.length === 0) return 0;
      const len = hasValRange ? valArr.length : pairs[0].arr.length;
      const matched = [];
      let cnt = 0;
      for (let i = 0; i < len; i += 1) {
        let ok = true;
        for (const pr of pairs) {
          if (i >= pr.arr.length || isErr(pr.arr[i]) || !matchesCriteria(pr.arr[i], pr.crit)) {
            ok = false;
            break;
          }
        }
        if (ok) {
          cnt += 1;
          if (hasValRange) {
            const n = tryNum(valArr[i]);
            if (n !== null) matched.push(n);
          }
        }
      }
      if (fn === "COUNTIFS") return cnt;
      if (fn === "SUMIFS") return matched.reduce((a, b) => a + b, 0);
      if (fn === "AVERAGEIFS") {
        if (matched.length === 0) throw new FormulaError("#DIV/0!");
        return matched.reduce((a, b) => a + b, 0) / matched.length;
      }
      if (matched.length === 0) return 0;
      return fn === "MINIFS" ? Math.min(...matched) : Math.max(...matched);
    }

    // --- Text Functions ---
    if (fn === "LEFT" || fn === "RIGHT") {
      const s = String(evArg(0) ?? "");
      const n = hasArg(1) ? Math.max(0, Math.trunc(toNum(evArg(1)))) : 1;
      return fn === "LEFT" ? s.slice(0, n) : s.slice(Math.max(0, s.length - n));
    }
    if (fn === "MID") {
      const s = String(evArg(0) ?? "");
      const st = Math.max(1, Math.trunc(toNum(evArg(1)))) - 1;
      const ln = Math.max(0, Math.trunc(toNum(evArg(2))));
      return s.slice(st, st + ln);
    }
    if (fn === "LEN") return String(evArg(0) ?? "").length;
    if (fn === "TRIM") return String(evArg(0) ?? "").trim().replace(/\s+/g, " ");
    if (fn === "CLEAN") {
      let out = "";
      for (const ch of String(evArg(0) ?? "")) {
        if (ch.charCodeAt(0) >= 32) out += ch;
      }
      return out;
    }
    if (fn === "UPPER") return String(evArg(0) ?? "").toUpperCase();
    if (fn === "LOWER") return String(evArg(0) ?? "").toLowerCase();
    if (fn === "PROPER") {
      return String(evArg(0) ?? "").replace(/\b\w/g, (ch) => ch.toUpperCase());
    }
    if (fn === "EXACT") return String(evArg(0) ?? "") === String(evArg(1) ?? "");
    if (fn === "REPT") return String(evArg(0) ?? "").repeat(Math.max(0, Math.min(2000, Math.trunc(toNum(evArg(1))))));
    if (fn === "CHAR") return String.fromCharCode(Math.trunc(toNum(evArg(0))));
    if (fn === "CODE") return String(evArg(0) ?? "").charCodeAt(0) || 0;
    if (fn === "VALUE" || fn === "NUMBERVALUE") return toNum(evArg(0));
    if (fn === "CONCAT" || fn === "CONCATENATE") {
      return args.flatMap((_, i) => flattenValues(evArg(i))).map((v) => String(v ?? "")).join("");
    }
    if (fn === "TEXTJOIN") {
      const delim = String(evArg(0) ?? "");
      const ignoreEmpty = toBool(evArg(1));
      const parts = [];
      for (let i = 2; i < args.length; i += 1) {
        for (const item of flattenValues(evArg(i))) {
          const s = String(item ?? "");
          if (ignoreEmpty && s === "") continue;
          parts.push(s);
        }
      }
      return parts.join(delim);
    }
    if (fn === "TEXTSPLIT") {
      const s = String(evArg(0) ?? "");
      const colD = hasArg(1) ? String(evArg(1)) : "";
      const rowD = hasArg(2) ? String(evArg(2)) : "";
      const ignoreEmpty = hasArg(3) ? toBool(evArg(3)) : false;
      const rowChunks = rowD ? s.split(rowD) : [s];
      let out = rowChunks.map((rc) => (colD ? rc.split(colD) : [rc]));
      if (ignoreEmpty) {
        out = out.map((r) => r.filter((c) => c !== "")).filter((r) => r.length > 0);
      }
      return out.length > 0 ? out : [[""]];
    }
    if (fn === "TEXTBEFORE" || fn === "TEXTAFTER") {
      const s = String(evArg(0) ?? "");
      const delim = String(evArg(1) ?? "");
      const inst = hasArg(2) ? Math.trunc(toNum(evArg(2))) : 1;
      const parts = s.split(delim);
      if (parts.length <= 1) throw new FormulaError("#N/A");
      const idx = inst >= 0 ? inst : parts.length + inst;
      if (idx < 1 || idx >= parts.length) throw new FormulaError("#N/A");
      return fn === "TEXTBEFORE" ? parts.slice(0, idx).join(delim) : parts.slice(idx).join(delim);
    }
    if (fn === "ARRAYTOTEXT") {
      return as2D(evArg(0)).map((r) => r.map((c) => String(c ?? "")).join(", ")).join("; ");
    }
    if (fn === "SUBSTITUTE") {
      const text = String(evArg(0) ?? "");
      const oldT = String(evArg(1) ?? "");
      const newT = String(evArg(2) ?? "");
      if (!oldT) return text;
      if (!hasArg(3)) return text.split(oldT).join(newT);
      const nth = Math.trunc(toNum(evArg(3)));
      let count = 0;
      let idx = 0;
      while (idx <= text.length) {
        const hit = text.indexOf(oldT, idx);
        if (hit < 0) break;
        count += 1;
        if (count === nth) {
          return text.slice(0, hit) + newT + text.slice(hit + oldT.length);
        }
        idx = hit + oldT.length;
      }
      return text;
    }
    if (fn === "REPLACE") {
      const text = String(evArg(0) ?? "");
      const st = Math.max(1, Math.trunc(toNum(evArg(1)))) - 1;
      const n = Math.max(0, Math.trunc(toNum(evArg(2))));
      const rep = String(evArg(3) ?? "");
      return text.slice(0, st) + rep + text.slice(st + n);
    }
    if (fn === "TEXT") {
      const v = evArg(0);
      const fmt = String(evArg(1) ?? "");
      const n = tryNum(v);
      if (n !== null) {
        if (fmt.includes("%")) return formatExcelNumberJs(n, fmt.includes("0.0") ? "pct1" : "pct");
        return formatExcelNumberJs(n, fmt.includes(".00") ? "dec2" : fmt.includes(".0") ? "dec1" : "int");
      }
      return String(v ?? "");
    }
    if (fn === "SEARCH" || fn === "FIND") {
      const needle = String(evArg(0) ?? "");
      const hay = String(evArg(1) ?? "");
      const startPos = hasArg(2) ? Math.max(1, Math.trunc(toNum(evArg(2)))) - 1 : 0;
      const idx =
        fn === "SEARCH"
          ? hay.toLowerCase().indexOf(needle.toLowerCase(), startPos)
          : hay.indexOf(needle, startPos);
      if (idx < 0) throw new FormulaError("#VALUE!");
      return idx + 1;
    }

    // --- Date & Time ---
    if (fn === "TODAY") {
      const now = new Date();
      return dateToExcelSerial(new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate())));
    }
    if (fn === "NOW") {
      return Date.now() / (86400 * 1000) + 25569;
    }
    if (fn === "TIME") {
      const h = toNum(evArg(0));
      const m = toNum(evArg(1));
      const s = toNum(evArg(2));
      return ((h * 3600 + m * 60 + s) % 86400) / 86400;
    }
    if (fn === "HOUR" || fn === "MINUTE" || fn === "SECOND") {
      const frac = toNum(evArg(0)) % 1;
      const totalSec = Math.round(frac * 86400);
      if (fn === "HOUR") return Math.floor(totalSec / 3600) % 24;
      if (fn === "MINUTE") return Math.floor((totalSec % 3600) / 60);
      return totalSec % 60;
    }
    if (fn === "DATE") {
      const y = Math.trunc(toNum(evArg(0)));
      const m = Math.trunc(toNum(evArg(1)));
      const d = Math.trunc(toNum(evArg(2)));
      return dateToExcelSerial(new Date(Date.UTC(y, m - 1, d)));
    }
    if (fn === "DATEVALUE") {
      const dt = parseDateValue(evArg(0));
      if (!dt) throw new FormulaError("#VALUE!");
      return dateToExcelSerial(dt);
    }
    if (fn === "YEAR" || fn === "MONTH" || fn === "DAY") {
      const dt = parseDateValue(evArg(0));
      if (!dt) throw new FormulaError("#VALUE!");
      if (fn === "YEAR") return dt.getUTCFullYear();
      if (fn === "MONTH") return dt.getUTCMonth() + 1;
      return dt.getUTCDate();
    }
    if (fn === "EDATE") {
      const dt = parseDateValue(evArg(0));
      const months = Math.trunc(toNum(evArg(1)));
      if (!dt) throw new FormulaError("#VALUE!");
      const target = new Date(Date.UTC(dt.getUTCFullYear(), dt.getUTCMonth() + months, dt.getUTCDate()));
      return dateToExcelSerial(target);
    }
    if (fn === "EOMONTH") {
      const dt = parseDateValue(evArg(0));
      const months = Math.trunc(toNum(evArg(1)));
      if (!dt) throw new FormulaError("#VALUE!");
      return dateToExcelSerial(new Date(Date.UTC(dt.getUTCFullYear(), dt.getUTCMonth() + months + 1, 0)));
    }
    if (fn === "DAYS") {
      const dEnd = parseDateValue(evArg(0));
      const dStart = parseDateValue(evArg(1));
      if (!dEnd || !dStart) throw new FormulaError("#VALUE!");
      return Math.floor((dEnd.getTime() - dStart.getTime()) / (86400 * 1000));
    }
    if (fn === "WEEKDAY") {
      const dt = parseDateValue(evArg(0));
      if (!dt) throw new FormulaError("#VALUE!");
      const rt = hasArg(1) ? Math.trunc(toNum(evArg(1))) : 1;
      const sun0 = dt.getUTCDay();
      if (rt === 2) return sun0 === 0 ? 7 : sun0;
      if (rt === 3) return sun0 === 0 ? 6 : sun0 - 1;
      return sun0 + 1;
    }
    if (fn === "WEEKNUM" || fn === "ISOWEEKNUM") {
      const dt = parseDateValue(evArg(0));
      if (!dt) throw new FormulaError("#VALUE!");
      const jan1 = new Date(Date.UTC(dt.getUTCFullYear(), 0, 1));
      const days = Math.floor((dt.getTime() - jan1.getTime()) / (86400 * 1000));
      return Math.ceil((days + jan1.getUTCDay() + 1) / 7);
    }
    if (fn === "NETWORKDAYS" || fn === "WORKDAY") {
      const d1 = parseDateValue(evArg(0));
      if (!d1) throw new FormulaError("#VALUE!");
      const holSet = new Set();
      if (hasArg(2)) {
        for (const h of flattenValues(evArg(2))) {
          const hdt = parseDateValue(h);
          if (hdt) holSet.add(dateToExcelSerial(hdt));
        }
      }
      if (fn === "NETWORKDAYS") {
        const d2 = parseDateValue(evArg(1));
        if (!d2) throw new FormulaError("#VALUE!");
        const s1 = dateToExcelSerial(d1);
        const s2 = dateToExcelSerial(d2);
        const dir = s2 >= s1 ? 1 : -1;
        let cnt = 0;
        for (let s = s1; dir > 0 ? s <= s2 : s >= s2; s += dir) {
          const dow = new Date((s - 25569) * 86400 * 1000).getUTCDay();
          if (dow !== 0 && dow !== 6 && !holSet.has(s)) cnt += dir;
        }
        return cnt;
      }
      let rem = Math.trunc(toNum(evArg(1)));
      let cur = dateToExcelSerial(d1);
      const step = rem >= 0 ? 1 : -1;
      rem = Math.abs(rem);
      while (rem > 0) {
        cur += step;
        const dow = new Date((cur - 25569) * 86400 * 1000).getUTCDay();
        if (dow !== 0 && dow !== 6 && !holSet.has(cur)) rem -= 1;
      }
      return cur;
    }
    if (fn === "DATEDIF") {
      const d1 = parseDateValue(evArg(0));
      const d2 = parseDateValue(evArg(1));
      const unit = String(evArg(2, "D")).trim().toUpperCase();
      if (!d1 || !d2) throw new FormulaError("#VALUE!");
      if (unit === "Y") {
        let yrs = d2.getUTCFullYear() - d1.getUTCFullYear();
        if (
          d2.getUTCMonth() < d1.getUTCMonth() ||
          (d2.getUTCMonth() === d1.getUTCMonth() && d2.getUTCDate() < d1.getUTCDate())
        ) {
          yrs -= 1;
        }
        return Math.max(0, yrs);
      }
      if (unit === "M") {
        let mos = (d2.getUTCFullYear() - d1.getUTCFullYear()) * 12 + (d2.getUTCMonth() - d1.getUTCMonth());
        if (d2.getUTCDate() < d1.getUTCDate()) mos -= 1;
        return Math.max(0, mos);
      }
      return Math.max(0, Math.floor((d2.getTime() - d1.getTime()) / (86400 * 1000)));
    }

    // --- Financial / IR ---
    if (fn === "NPV") {
      const rate = toNum(evArg(0));
      const flows = args.slice(1).flatMap((_, i) => flattenValues(evArg(i + 1))).map((v) => tryNum(v)).filter((n) => n !== null);
      return flows.reduce((acc, cf, idx) => acc + cf / Math.pow(1 + rate, idx + 1), 0);
    }
    if (fn === "IRR") {
      const flows = flattenValues(evArg(0)).map((v) => tryNum(v)).filter((n) => n !== null);
      let r = hasArg(1) ? toNum(evArg(1)) : 0.1;
      for (let it = 0; it < 60; it += 1) {
        let npv = 0;
        let dNpv = 0;
        for (let t = 0; t < flows.length; t += 1) {
          const denom = Math.pow(1 + r, t);
          npv += flows[t] / denom;
          if (t > 0) dNpv -= (t * flows[t]) / Math.pow(1 + r, t + 1);
        }
        if (Math.abs(npv) < 1e-7) return r;
        if (Math.abs(dNpv) < 1e-12) break;
        r -= npv / dNpv;
      }
      return r;
    }
    if (fn === "PMT" || fn === "PV" || fn === "FV") {
      const rate = toNum(evArg(0));
      const nper = toNum(evArg(1));
      const v2 = toNum(evArg(2));
      const v3 = hasArg(3) ? toNum(evArg(3)) : 0;
      const type = hasArg(4) ? toNum(evArg(4)) : 0;
      if (fn === "PMT") {
        if (Math.abs(rate) < 1e-12) return -(v2 + v3) / nper;
        const pvif = Math.pow(1 + rate, nper);
        return (-(v2 * pvif + v3) * rate) / ((1 + rate * type) * (pvif - 1));
      }
      if (fn === "PV") {
        if (Math.abs(rate) < 1e-12) return -(v2 * nper + v3);
        const pvif = Math.pow(1 + rate, nper);
        return -(v2 * (1 + rate * type) * ((pvif - 1) / rate) + v3) / pvif;
      }
      if (Math.abs(rate) < 1e-12) return -(v3 + v2 * nper);
      const pvif = Math.pow(1 + rate, nper);
      return -(v3 * pvif + v2 * (1 + rate * type) * ((pvif - 1) / rate));
    }
    if (fn === "NPER") {
      const rate = toNum(evArg(0));
      const pmt = toNum(evArg(1));
      const pv = toNum(evArg(2));
      const fv = hasArg(3) ? toNum(evArg(3)) : 0;
      const type = hasArg(4) ? toNum(evArg(4)) : 0;
      if (Math.abs(rate) < 1e-12) return -(pv + fv) / pmt;
      const z = pmt * (1 + rate * type);
      return Math.log((z - fv * rate) / (z + pv * rate)) / Math.log(1 + rate);
    }
    if (fn === "RATE") {
      const nper = toNum(evArg(0));
      const pmt = toNum(evArg(1));
      const pv = toNum(evArg(2));
      const fv = hasArg(3) ? toNum(evArg(3)) : 0;
      const type = hasArg(4) ? toNum(evArg(4)) : 0;
      let r = hasArg(5) ? toNum(evArg(5)) : 0.1;
      for (let it = 0; it < 60; it += 1) {
        if (Math.abs(r) < 1e-10) r = 1e-6;
        const pvif = Math.pow(1 + r, nper);
        const f = pv * pvif + pmt * (1 + r * type) * ((pvif - 1) / r) + fv;
        const df = nper * pv * Math.pow(1 + r, nper - 1) + pmt * (1 + r * type) * ((nper * Math.pow(1 + r, nper - 1) * r - (pvif - 1)) / (r * r));
        if (Math.abs(f) < 1e-7) return r;
        if (Math.abs(df) < 1e-12) break;
        r -= f / df;
      }
      return r;
    }
    if (fn === "RRI") {
      const nper = toNum(evArg(0));
      const pv = toNum(evArg(1));
      const fv = toNum(evArg(2));
      if (nper <= 0 || pv === 0) throw new FormulaError("#NUM!");
      return Math.pow(fv / pv, 1 / nper) - 1;
    }

    throw new FormulaError("#NAME?");
  }

  function writeScalarToCell(sh, r, c, val) {
    const ckey = `${r},${c}`;
    if (isErr(val)) {
      delete sh.raw_nums[ckey];
      sh.rows[r][c] = val.code;
      return;
    }
    if (typeof val === "number" && Number.isFinite(val)) {
      sh.raw_nums[ckey] = Number(val.toFixed(8));
      const fmt = sh.num_fmts[ckey] || (Math.abs(val) >= 1000 ? "int" : "");
      sh.rows[r][c] = formatExcelNumberJs(val, fmt);
    } else if (typeof val === "boolean") {
      delete sh.raw_nums[ckey];
      sh.rows[r][c] = val ? "TRUE" : "FALSE";
    } else {
      delete sh.raw_nums[ckey];
      sh.rows[r][c] = String(val ?? "");
    }
  }

  let updatedCount = 0;
  let anySpilled = false;
  const scalarFormulaCells = [];

  sheets.forEach((sh, shIdx) => {
    if (!sh.formulas || typeof sh.formulas !== "object") return;
    const keys = Object.keys(sh.formulas).sort((a, b) => {
      const [ar, ac] = a.split(",").map(Number);
      const [br, bc] = b.split(",").map(Number);
      return ar !== br ? ar - br : ac - bc;
    });

    for (const ckey of keys) {
      const parts = ckey.split(",");
      const r = Number(parts[0]);
      const c = Number(parts[1]);
      if (!Number.isInteger(r) || !Number.isInteger(c) || !sh.rows[r]) continue;
      try {
        const res = evaluateFormulaRaw(shIdx, r, c);
        if (Array.isArray(res)) {
          const mat = as2D(res);
          const H = mat.length;
          const W = mat[0] ? mat[0].length : 1;
          if (H === 1 && W === 1) {
            writeScalarToCell(sh, r, c, mat[0][0]);
            evalMemo.set(`${shIdx}:${ckey}`, mat[0][0]);
            scalarFormulaCells.push({ sh, shIdx, r, c, ckey });
            updatedCount += 1;
          } else {
            let blocked = r + H > 2000 || c + W > 100;
            if (!blocked) {
              for (let dr = 0; dr < H && !blocked; dr += 1) {
                for (let dc = 0; dc < W; dc += 1) {
                  if (dr === 0 && dc === 0) continue;
                  const tr = r + dr;
                  const tc = c + dc;
                  const tKey = `${tr},${tc}`;
                  if (sh.formulas[tKey] || sh.spill_cells[tKey]) {
                    blocked = true;
                    break;
                  }
                  const curVal = sh.rows[tr] && sh.rows[tr][tc] !== undefined ? String(sh.rows[tr][tc]).trim() : "";
                  if (curVal !== "") {
                    blocked = true;
                    break;
                  }
                }
              }
            }
            if (blocked) {
              const spillErr = new FormulaError("#SPILL!");
              writeScalarToCell(sh, r, c, spillErr);
              evalMemo.set(`${shIdx}:${ckey}`, spillErr);
              rawResultMemo.set(`${shIdx}:${ckey}`, spillErr);
            } else {
              const curCols = sh.rows[0] ? sh.rows[0].length : 1;
              const needCols = Math.max(curCols, c + W);
              while (sh.rows.length < r + H) {
                sh.rows.push(new Array(needCols).fill(""));
              }
              if (needCols > curCols) {
                for (const rowArr of sh.rows) {
                  while (rowArr.length < needCols) rowArr.push("");
                }
              }
              sh.spill_ranges[ckey] = [H, W];
              for (let dr = 0; dr < H; dr += 1) {
                for (let dc = 0; dc < W; dc += 1) {
                  const tr = r + dr;
                  const tc = c + dc;
                  const tKey = `${tr},${tc}`;
                  const cellVal = mat[dr][dc];
                  writeScalarToCell(sh, tr, tc, cellVal);
                  evalMemo.set(`${shIdx}:${tKey}`, cellVal);
                  if (dr > 0 || dc > 0) {
                    sh.spill_cells[tKey] = ckey;
                  }
                }
              }
              anySpilled = true;
              updatedCount += 1;
            }
          }
        } else {
          writeScalarToCell(sh, r, c, res);
          evalMemo.set(`${shIdx}:${ckey}`, res);
          scalarFormulaCells.push({ sh, shIdx, r, c, ckey });
          updatedCount += 1;
        }
      } catch (err) {
        if (err instanceof FormulaError) {
          if (!tryFallbackCached(sh, shIdx, r, c, ckey, String(sh.formulas[ckey] || ""), err)) {
            writeScalarToCell(sh, r, c, err);
          }
        }
      }
    }
  });

  // Second pass so scalar formulas (e.g., =SUM(G2:G20) or =SUM(G2#)) pick up newly spilled child cells
  if (anySpilled) {
    for (const item of scalarFormulaCells) {
      const mKey = `${item.shIdx}:${item.ckey}`;
      evalMemo.delete(mKey);
      rawResultMemo.delete(mKey);
      try {
        const res2 = evaluateFormulaRaw(item.shIdx, item.r, item.c);
        if (!Array.isArray(res2)) {
          writeScalarToCell(item.sh, item.r, item.c, res2);
          evalMemo.set(mKey, res2);
        }
      } catch (err) {
        if (err instanceof FormulaError) {
          if (!tryFallbackCached(item.sh, item.shIdx, item.r, item.c, item.ckey, String(item.sh.formulas[item.ckey] || ""), err)) {
            writeScalarToCell(item.sh, item.r, item.c, err);
          }
        }
      }
    }
  }

  return updatedCount;
}

export const EXCEL_FUNCTION_CATALOG = [
  // 동적배열 (Dynamic Array)
  { name: "FILTER", category: "동적배열", args: ["범위", "조건배열", "[없을때값]"], syntax: "FILTER(범위, 조건배열, [없을때값])", desc: "조건을 만족하는 행·열만 동적 배열로 추출해 펼칩니다.", example: '=FILTER(A2:D20, C2:C20="완료", "없음")', rank: 10 },
  { name: "UNIQUE", category: "동적배열", args: ["범위", "[열기준]", "[단독값만]"], syntax: "UNIQUE(범위, [열기준], [단독값만])", desc: "범위에서 중복을 제거한 고유 목록을 반환합니다.", example: "=UNIQUE(A2:A50)", rank: 15 },
  { name: "SORT", category: "동적배열", args: ["범위", "[정렬열]", "[정렬순서]", "[열기준]"], syntax: "SORT(범위, [정렬열], [1:오름/-1:내림])", desc: "표나 범위의 내용을 지정한 열 기준으로 정렬합니다.", example: "=SORT(A2:C20, 3, -1)", rank: 18 },
  { name: "SORTBY", category: "동적배열", args: ["범위", "기준범위1", "[정렬순서1]"], syntax: "SORTBY(범위, 기준범위1, [정렬순서1])", desc: "다른 범위나 배열의 값을 기준으로 정렬합니다.", example: "=SORTBY(A2:C20, C2:C20, -1)", rank: 25 },
  { name: "SEQUENCE", category: "동적배열", args: ["행수", "[열수]", "[시작값]", "[증가값]"], syntax: "SEQUENCE(행수, [열수], [시작값], [증가값])", desc: "연속된 숫자 배열을 자동으로 생성해 펼칩니다.", example: "=SEQUENCE(12, 1, 1, 1)", rank: 28 },
  { name: "TAKE", category: "동적배열", args: ["범위", "행수", "[열수]"], syntax: "TAKE(범위, 행수, [열수])", desc: "배열의 처음 또는 끝에서 지정한 행·열만큼 추출합니다.", example: "=TAKE(A2:D20, 5)", rank: 34 },
  { name: "DROP", category: "동적배열", args: ["범위", "행수", "[열수]"], syntax: "DROP(범위, 행수, [열수])", desc: "배열의 처음 또는 끝에서 지정한 행·열을 제외합니다.", example: "=DROP(A1:D20, 1)", rank: 35 },
  { name: "CHOOSECOLS", category: "동적배열", args: ["범위", "열번호1", "[열번호2]"], syntax: "CHOOSECOLS(범위, 열번호1, ...)", desc: "표에서 원하는 열 번호만 골라 새 배열로 만듭니다.", example: "=CHOOSECOLS(A2:E20, 1, 3, 5)", rank: 36 },
  { name: "CHOOSEROWS", category: "동적배열", args: ["범위", "행번호1", "[행번호2]"], syntax: "CHOOSEROWS(범위, 행번호1, ...)", desc: "표에서 원하는 행 번호만 골라 새 배열로 만듭니다.", example: "=CHOOSEROWS(A2:D20, 1, -1)", rank: 37 },
  { name: "VSTACK", category: "동적배열", args: ["배열1", "배열2", "..."], syntax: "VSTACK(배열1, 배열2, ...)", desc: "여러 범위나 시트의 표를 세로(위→아래)로 합칩니다.", example: "=VSTACK(A2:C10, E2:G10)", rank: 38 },
  { name: "HSTACK", category: "동적배열", args: ["배열1", "배열2", "..."], syntax: "HSTACK(배열1, 배열2, ...)", desc: "여러 범위를 가로(좌→우)로 나란히 붙입니다.", example: "=HSTACK(A2:A20, C2:D20)", rank: 39 },
  { name: "TRANSPOSE", category: "동적배열", args: ["범위"], syntax: "TRANSPOSE(범위)", desc: "행과 열의 방향을 가로↔세로로 뒤바꿉니다.", example: "=TRANSPOSE(A1:D5)", rank: 40 },
  { name: "TOCOL", category: "동적배열", args: ["범위", "[무시옵션]", "[열우선]"], syntax: "TOCOL(범위, [0:전체/1:빈셀제외])", desc: "2차원 표를 하나의 세로 열로 펼칩니다.", example: "=TOCOL(A2:D10, 1)", rank: 44 },
  { name: "TOROW", category: "동적배열", args: ["범위", "[무시옵션]", "[열우선]"], syntax: "TOROW(범위, [0:전체/1:빈셀제외])", desc: "2차원 표를 하나의 가로 행으로 펼칩니다.", example: "=TOROW(A2:D10, 1)", rank: 45 },
  { name: "EXPAND", category: "동적배열", args: ["배열", "행수", "[열수]", "[채움값]"], syntax: "EXPAND(배열, 행수, [열수], [채움값])", desc: "배열을 지정한 크기로 확장하고 빈 칸을 채웁니다.", example: '=EXPAND(A2:B5, 10, 3, "-")', rank: 55 },

  // 집계·수학 (Math & Aggregation)
  { name: "SUM", category: "집계·수학", args: ["범위1", "[범위2]"], syntax: "SUM(범위1, [범위2])", desc: "선택한 범위의 숫자 합계를 구합니다.", example: "=SUM(B2:B20)", rank: 1 },
  { name: "SUMIF", category: "집계·수학", args: ["조건범위", "조건", "[합계범위]"], syntax: "SUMIF(조건범위, 조건, [합계범위])", desc: "단일 조건을 만족하는 셀의 합계를 구합니다.", example: '=SUMIF(B2:B20, "완료", C2:C20)', rank: 4 },
  { name: "SUMIFS", category: "집계·수학", args: ["합계범위", "조건범위1", "조건1", "..."], syntax: "SUMIFS(합계범위, 조건범위1, 조건1, ...)", desc: "여러 조건을 모두 만족하는 셀의 합계를 구합니다.", example: '=SUMIFS(D2:D20, A2:A20, "리팅", B2:B20, "서울")', rank: 3 },
  { name: "SUMPRODUCT", category: "집계·수학", args: ["배열1", "[배열2]"], syntax: "SUMPRODUCT(배열1, [배열2])", desc: "대응하는 값을 곱한 뒤 모두 더합니다.", example: "=SUMPRODUCT(B2:B10, C2:C10)", rank: 19 },
  { name: "SUBTOTAL", category: "집계·수학", args: ["함수번호", "참조1", "..."], syntax: "SUBTOTAL(9:합계/1:평균, 범위)", desc: "지정한 집계 함수 번호로 부분합을 계산합니다.", example: "=SUBTOTAL(9, D2:D50)", rank: 22 },
  { name: "AGGREGATE", category: "집계·수학", args: ["함수번호", "옵션", "참조1"], syntax: "AGGREGATE(함수번호, 옵션, 범위)", desc: "오류·숨김 행을 제어하며 집계를 수행합니다.", example: "=AGGREGATE(9, 6, D2:D50)", rank: 56 },
  { name: "ROUND", category: "집계·수학", args: ["숫자", "자릿수"], syntax: "ROUND(숫자, 자릿수)", desc: "지정한 소수점 자릿수로 반올림합니다.", example: "=ROUND(A2, 1)", rank: 16 },
  { name: "ROUNDUP", category: "집계·수학", args: ["숫자", "자릿수"], syntax: "ROUNDUP(숫자, 자릿수)", desc: "지정한 자릿수로 올림합니다.", example: "=ROUNDUP(A2, 0)", rank: 26 },
  { name: "ROUNDDOWN", category: "집계·수학", args: ["숫자", "자릿수"], syntax: "ROUNDDOWN(숫자, 자릿수)", desc: "지정한 자릿수로 내림합니다.", example: "=ROUNDDOWN(A2, 0)", rank: 27 },
  { name: "INT", category: "집계·수학", args: ["숫자"], syntax: "INT(숫자)", desc: "가장 가까운 작은 정수로 내림합니다.", example: "=INT(A2)", rank: 46 },
  { name: "ABS", category: "집계·수학", args: ["숫자"], syntax: "ABS(숫자)", desc: "절댓값을 반환합니다.", example: "=ABS(B2-C2)", rank: 30 },
  { name: "MOD", category: "집계·수학", args: ["숫자", "나누는수"], syntax: "MOD(숫자, 나누는수)", desc: "나눗셈의 나머지를 반환합니다.", example: "=MOD(ROW(), 2)", rank: 47 },
  { name: "QUOTIENT", category: "집계·수학", args: ["분자", "분모"], syntax: "QUOTIENT(분자, 분모)", desc: "나눗셈의 정수 몫만 반환합니다.", example: "=QUOTIENT(10, 3)", rank: 57 },
  { name: "POWER", category: "집계·수학", args: ["밑", "지수"], syntax: "POWER(밑, 지수)", desc: "거듭제곱 값을 계산합니다.", example: "=POWER(1+0.08, 5)", rank: 52 },
  { name: "SQRT", category: "집계·수학", args: ["숫자"], syntax: "SQRT(숫자)", desc: "양의 제곱근을 계산합니다.", example: "=SQRT(A2)", rank: 58 },
  { name: "PRODUCT", category: "집계·수학", args: ["범위1", "..."], syntax: "PRODUCT(범위1, ...)", desc: "인수들을 모두 곱합니다.", example: "=PRODUCT(B2:B5)", rank: 59 },
  { name: "MROUND", category: "집계·수학", args: ["숫자", "배수"], syntax: "MROUND(숫자, 배수)", desc: "지정한 배수로 반올림합니다.", example: "=MROUND(1234, 100)", rank: 60 },
  { name: "CEILING", category: "집계·수학", args: ["숫자", "기준값"], syntax: "CEILING(숫자, 기준값)", desc: "기준값의 배수로 올림합니다.", example: "=CEILING(1234, 100)", rank: 61 },
  { name: "FLOOR", category: "집계·수학", args: ["숫자", "기준값"], syntax: "FLOOR(숫자, 기준값)", desc: "기준값의 배수로 내림합니다.", example: "=FLOOR(1234, 100)", rank: 62 },
  { name: "RAND", category: "집계·수학", args: [], syntax: "RAND()", desc: "0과 1 사이의 난수를 생성합니다.", example: "=RAND()", rank: 63 },
  { name: "RANDBETWEEN", category: "집계·수학", args: ["최솟값", "최댓값"], syntax: "RANDBETWEEN(최솟값, 최댓값)", desc: "지정 범위 내 정수 난수를 생성합니다.", example: "=RANDBETWEEN(1, 100)", rank: 64 },

  // 조회·참조 (Lookup & Reference)
  { name: "XLOOKUP", category: "조회·참조", args: ["찾을값", "찾을범위", "반환범위", "[미발견시]", "[일치모드]"], syntax: "XLOOKUP(찾을값, 찾을범위, 반환범위, [미발견시])", desc: "방향 제한 없이 찾고 다중 열 반환도 지원합니다.", example: '=XLOOKUP(A2, 시트2!A:A, 시트2!B:D, "-")', rank: 7 },
  { name: "VLOOKUP", category: "조회·참조", args: ["찾을값", "표범위", "열번호", "[FALSE:정확]"], syntax: "VLOOKUP(찾을값, 표범위, 열번호, [FALSE])", desc: "표의 첫 열에서 값을 찾아 지정한 열의 값을 반환합니다.", example: "=VLOOKUP(A2, B2:E20, 3, FALSE)", rank: 6 },
  { name: "HLOOKUP", category: "조회·참조", args: ["찾을값", "표범위", "행번호", "[FALSE:정확]"], syntax: "HLOOKUP(찾을값, 표범위, 행번호, [FALSE])", desc: "표의 첫 행에서 값을 찾아 지정한 행의 값을 반환합니다.", example: "=HLOOKUP(B1, B1:G10, 4, FALSE)", rank: 31 },
  { name: "INDEX", category: "조회·참조", args: ["범위", "행번호", "[열번호]"], syntax: "INDEX(범위, 행번호, [열번호])", desc: "표 범위에서 지정한 행·열 위치의 값(또는 행/열)을 가져옵니다.", example: "=INDEX(B2:D20, MATCH(F2, A2:A20, 0), 2)", rank: 8 },
  { name: "MATCH", category: "조회·참조", args: ["찾을값", "범위", "[일치옵션]"], syntax: "MATCH(찾을값, 범위, [0:정확일치])", desc: "범위 내에서 찾을값의 상대 위치 번호를 반환합니다.", example: "=MATCH(F2, A2:A20, 0)", rank: 9 },
  { name: "XMATCH", category: "조회·참조", args: ["찾을값", "범위", "[일치모드]", "[검색모드]"], syntax: "XMATCH(찾을값, 범위, [일치모드])", desc: "정확/근사/역순 검색으로 항목의 위치를 반환합니다.", example: "=XMATCH(F2, A2:A20, 0, -1)", rank: 41 },
  { name: "LOOKUP", category: "조회·참조", args: ["찾을값", "찾을벡터", "[결과벡터]"], syntax: "LOOKUP(찾을값, 찾을벡터, [결과벡터])", desc: "벡터에서 지정값 이하의 최대 항목 위치를 찾아 반환합니다.", example: "=LOOKUP(A2, B2:B10, C2:C10)", rank: 42 },
  { name: "OFFSET", category: "조회·참조", args: ["기준셀", "행이동", "열이동", "[높이]", "[너비]"], syntax: "OFFSET(기준셀, 행이동, 열이동, [높이], [너비])", desc: "기준셀에서 지정한 행·열만큼 떨어진 범위를 참조합니다.", example: "=SUM(OFFSET(B2, 0, 0, 5, 1))", rank: 23 },
  { name: "INDIRECT", category: "조회·참조", args: ["참조문자열"], syntax: "INDIRECT(참조문자열)", desc: "텍스트로 된 셀·시트 주소를 실제 참조로 변환합니다.", example: '=INDIRECT("Sheet2!B" & A2)', rank: 32 },
  { name: "ROW", category: "조회·참조", args: ["[참조]"], syntax: "ROW([참조])", desc: "셀 또는 현재 셀의 행 번호를 반환합니다.", example: "=ROW()", rank: 48 },
  { name: "COLUMN", category: "조회·참조", args: ["[참조]"], syntax: "COLUMN([참조])", desc: "셀 또는 현재 셀의 열 번호를 반환합니다.", example: "=COLUMN()", rank: 49 },
  { name: "ROWS", category: "조회·참조", args: ["범위"], syntax: "ROWS(범위)", desc: "범위 또는 배열의 행 개수를 반환합니다.", example: "=ROWS(A2:A50)", rank: 50 },
  { name: "COLUMNS", category: "조회·참조", args: ["범위"], syntax: "COLUMNS(범위)", desc: "범위 또는 배열의 열 개수를 반환합니다.", example: "=COLUMNS(A1:Z1)", rank: 51 },
  { name: "CHOOSE", category: "조회·참조", args: ["번호", "값1", "값2", "..."], syntax: "CHOOSE(번호, 값1, 값2, ...)", desc: "번호에 해당하는 값(또는 배열 열 재조합)을 선택합니다.", example: "=CHOOSE(A2, B2:B10, C2:C10)", rank: 43 },
  { name: "FORMULATEXT", category: "조회·참조", args: ["참조"], syntax: "FORMULATEXT(참조)", desc: "지정 셀에 입력된 수식 문자열을 그대로 표시합니다.", example: "=FORMULATEXT(B2)", rank: 65 },

  // 논리·LET (Logical & LET)
  { name: "IF", category: "논리·LET", args: ["조건", "참일때값", "[거짓일때값]"], syntax: "IF(조건, 참일때값, 거짓일때값)", desc: "조건의 참/거짓에 따라 다른 값을 반환합니다.", example: '=IF(B2>=1000, "달성", "미달")', rank: 2 },
  { name: "IFS", category: "논리·LET", args: ["조건1", "값1", "조건2", "값2", "..."], syntax: "IFS(조건1, 값1, 조건2, 값2, ...)", desc: "여러 조건 중 처음 참인 값을 반환합니다.", example: '=IFS(B2>=90, "A", B2>=80, "B", TRUE, "C")', rank: 11 },
  { name: "IFERROR", category: "논리·LET", args: ["수식", "오류시값"], syntax: "IFERROR(수식, 오류시값)", desc: "수식 오류가 나면 지정한 대체 값을 반환합니다.", example: "=IFERROR(B2/C2, 0)", rank: 5 },
  { name: "IFNA", category: "논리·LET", args: ["수식", "N/A시값"], syntax: "IFNA(수식, N/A시값)", desc: "#N/A 오류일 때만 지정한 대체 값을 반환합니다.", example: '=IFNA(XLOOKUP(A2, B:B, C:C), "미등록")', rank: 29 },
  { name: "LET", category: "논리·LET", args: ["변수명1", "값1", "계산식"], syntax: "LET(변수명1, 값1, ..., 계산식)", desc: "중간 계산 결과를 변수에 저장해 가독성과 속도를 높입니다.", example: "=LET(x, SUM(B2:B10), IF(x>0, x*1.1, 0))", rank: 20 },
  { name: "SWITCH", category: "논리·LET", args: ["식", "값1", "결과1", "[기본값]"], syntax: "SWITCH(식, 값1, 결과1, ..., [기본값])", desc: "값이 일치하는 분기의 결과를 반환합니다.", example: '=SWITCH(A2, 1, "서울", 2, "부산", "기타")', rank: 53 },
  { name: "AND", category: "논리·LET", args: ["논리1", "[논리2]"], syntax: "AND(논리1, 논리2, ...)", desc: "모든 조건이 참이면 TRUE를 반환합니다.", example: '=AND(B2>0, C2="완료")', rank: 21 },
  { name: "OR", category: "논리·LET", args: ["논리1", "[논리2]"], syntax: "OR(논리1, 논리2, ...)", desc: "조건 중 하나라도 참이면 TRUE를 반환합니다.", example: '=OR(A2="서울", A2="강남")', rank: 24 },
  { name: "NOT", category: "논리·LET", args: ["논리값"], syntax: "NOT(논리값)", desc: "논리값을 반전합니다(TRUE ↔ FALSE).", example: "=NOT(ISBLANK(A2))", rank: 54 },
  { name: "XOR", category: "논리·LET", args: ["논리1", "논리2"], syntax: "XOR(논리1, 논리2, ...)", desc: "참인 조건이 홀수 개일 때 TRUE를 반환합니다.", example: "=XOR(A2>0, B2>0)", rank: 66 },
  { name: "ISNUMBER", category: "논리·LET", args: ["값"], syntax: "ISNUMBER(값)", desc: "값이 숫자인지 여부를 확인합니다.", example: "=ISNUMBER(B2)", rank: 67 },
  { name: "ISBLANK", category: "논리·LET", args: ["셀"], syntax: "ISBLANK(셀)", desc: "셀이 비어 있는지 확인합니다.", example: "=ISBLANK(A2)", rank: 68 },
  { name: "ISERROR", category: "논리·LET", args: ["값"], syntax: "ISERROR(값)", desc: "모든 수식 오류 여부를 확인합니다.", example: "=ISERROR(B2/C2)", rank: 69 },
  { name: "ISNA", category: "논리·LET", args: ["값"], syntax: "ISNA(값)", desc: "#N/A 오류인지 확인합니다.", example: "=ISNA(VLOOKUP(A2, B:C, 2, FALSE))", rank: 70 },

  // 통계·순위 (Statistical & Rank)
  { name: "AVERAGE", category: "통계·순위", args: ["범위1", "[범위2]"], syntax: "AVERAGE(범위1, ...)", desc: "숫자 데이터의 산술 평균을 계산합니다.", example: "=AVERAGE(B2:B20)", rank: 12 },
  { name: "AVERAGEIF", category: "통계·순위", args: ["조건범위", "조건", "[평균범위]"], syntax: "AVERAGEIF(조건범위, 조건, [평균범위])", desc: "조건을 만족하는 셀의 평균을 계산합니다.", example: '=AVERAGEIF(B2:B20, "서울", D2:D20)', rank: 33 },
  { name: "AVERAGEIFS", category: "통계·순위", args: ["평균범위", "조건범위1", "조건1"], syntax: "AVERAGEIFS(평균범위, 조건범위1, 조건1, ...)", desc: "여러 조건을 모두 만족하는 셀의 평균을 구합니다.", example: '=AVERAGEIFS(D2:D20, A2:A20, "리팅", B2:B20, "서울")', rank: 46 },
  { name: "COUNT", category: "통계·순위", args: ["범위1", "..."], syntax: "COUNT(범위1, ...)", desc: "숫자가 들어 있는 셀 개수를 셉니다.", example: "=COUNT(B2:B20)", rank: 13 },
  { name: "COUNTA", category: "통계·순위", args: ["범위1", "..."], syntax: "COUNTA(범위1, ...)", desc: "비어 있지 않은 모든 셀 개수를 셉니다.", example: "=COUNTA(A2:A20)", rank: 14 },
  { name: "COUNTIF", category: "통계·순위", args: ["범위", "조건"], syntax: "COUNTIF(범위, 조건)", desc: "조건에 맞는 셀 개수를 셉니다.", example: '=COUNTIF(C2:C20, "완료")', rank: 17 },
  { name: "COUNTIFS", category: "통계·순위", args: ["범위1", "조건1", "..."], syntax: "COUNTIFS(범위1, 조건1, ...)", desc: "여러 조건을 만족하는 셀 개수를 셉니다.", example: '=COUNTIFS(A2:A20, "리팅", C2:C20, "완료")', rank: 20 },
  { name: "COUNTBLANK", category: "통계·순위", args: ["범위"], syntax: "COUNTBLANK(범위)", desc: "빈 셀의 개수를 셉니다.", example: "=COUNTBLANK(B2:B20)", rank: 71 },
  { name: "MIN", category: "통계·순위", args: ["범위1", "..."], syntax: "MIN(범위1, ...)", desc: "가장 작은 값을 찾습니다.", example: "=MIN(B2:B20)", rank: 15 },
  { name: "MAX", category: "통계·순위", args: ["범위1", "..."], syntax: "MAX(범위1, ...)", desc: "가장 큰 값을 찾습니다.", example: "=MAX(B2:B20)", rank: 16 },
  { name: "MINIFS", category: "통계·순위", args: ["최소범위", "조건범위1", "조건1"], syntax: "MINIFS(최소범위, 조건범위1, 조건1, ...)", desc: "조건을 만족하는 셀 중 최솟값을 찾습니다.", example: '=MINIFS(D2:D20, A2:A20, "서울")', rank: 72 },
  { name: "MAXIFS", category: "통계·순위", args: ["최대범위", "조건범위1", "조건1"], syntax: "MAXIFS(최대범위, 조건범위1, 조건1, ...)", desc: "조건을 만족하는 셀 중 최댓값을 찾습니다.", example: '=MAXIFS(D2:D20, A2:A20, "서울")', rank: 73 },
  { name: "MEDIAN", category: "통계·순위", args: ["범위1", "..."], syntax: "MEDIAN(범위1, ...)", desc: "중앙값을 계산합니다.", example: "=MEDIAN(D2:D20)", rank: 74 },
  { name: "LARGE", category: "통계·순위", args: ["범위", "k번째"], syntax: "LARGE(범위, k)", desc: "범위에서 k번째로 큰 값을 반환합니다.", example: "=LARGE(D2:D20, 3)", rank: 75 },
  { name: "SMALL", category: "통계·순위", args: ["범위", "k번째"], syntax: "SMALL(범위, k)", desc: "범위에서 k번째로 작은 값을 반환합니다.", example: "=SMALL(D2:D20, 2)", rank: 76 },
  { name: "RANK.EQ", category: "통계·순위", args: ["값", "범위", "[0:내림/1:오름]"], syntax: "RANK.EQ(값, 범위, [순서])", desc: "목록 내 숫자의 순위를 구합니다.", example: "=RANK.EQ(D2, D$2:D$20, 0)", rank: 77 },
  { name: "PERCENTILE", category: "통계·순위", args: ["범위", "백분위(0~1)"], syntax: "PERCENTILE(범위, k)", desc: "지정한 백분위수 값을 구합니다.", example: "=PERCENTILE(D2:D20, 0.9)", rank: 78 },
  { name: "STDEV.S", category: "통계·순위", args: ["범위1", "..."], syntax: "STDEV.S(범위1, ...)", desc: "표본 표준편차를 계산합니다.", example: "=STDEV.S(D2:D20)", rank: 79 },

  // 텍스트 (Text)
  { name: "TEXTJOIN", category: "텍스트", args: ["구분자", "빈셀무시", "텍스트1", "..."], syntax: "TEXTJOIN(구분자, TRUE/FALSE, 범위...)", desc: "구분자를 넣어 여러 셀 텍스트를 하나로 결합합니다.", example: '=TEXTJOIN(", ", TRUE, A2:A10)', rank: 25 },
  { name: "TEXTSPLIT", category: "텍스트", args: ["텍스트", "열구분자", "[행구분자]"], syntax: "TEXTSPLIT(텍스트, 열구분자, [행구분자])", desc: "구분자를 기준으로 텍스트를 여러 셀로 분리해 펼칩니다.", example: '=TEXTSPLIT(A2, ",")', rank: 29 },
  { name: "TEXTBEFORE", category: "텍스트", args: ["텍스트", "구분자", "[순번]"], syntax: "TEXTBEFORE(텍스트, 구분자, [순번])", desc: "지정 구분자 앞부분 텍스트만 추출합니다.", example: '=TEXTBEFORE(A2, "_")', rank: 80 },
  { name: "TEXTAFTER", category: "텍스트", args: ["텍스트", "구분자", "[순번]"], syntax: "TEXTAFTER(텍스트, 구분자, [순번])", desc: "지정 구분자 뒷부분 텍스트만 추출합니다.", example: '=TEXTAFTER(A2, "_")', rank: 81 },
  { name: "TEXT", category: "텍스트", args: ["값", "서식"], syntax: "TEXT(값, 서식)", desc: "숫자를 지정한 표시 형식 문자열로 변환합니다.", example: '=TEXT(B2, "0.0%")', rank: 28 },
  { name: "CONCAT", category: "텍스트", args: ["텍스트1", "텍스트2", "..."], syntax: "CONCAT(텍스트1, ...)", desc: "여러 범위나 문자열을 순서대로 연결합니다.", example: "=CONCAT(A2:C2)", rank: 82 },
  { name: "CONCATENATE", category: "텍스트", args: ["텍스트1", "텍스트2", "..."], syntax: "CONCATENATE(텍스트1, 텍스트2, ...)", desc: "여러 텍스트 항목을 하나로 합칩니다.", example: '=CONCATENATE(A2, "-", B2)', rank: 83 },
  { name: "LEFT", category: "텍스트", args: ["텍스트", "[글자수]"], syntax: "LEFT(텍스트, [글자수])", desc: "텍스트 왼쪽에서 지정한 글자 수만큼 추출합니다.", example: "=LEFT(A2, 4)", rank: 33 },
  { name: "RIGHT", category: "텍스트", args: ["텍스트", "[글자수]"], syntax: "RIGHT(텍스트, [글자수])", desc: "텍스트 오른쪽에서 지정한 글자 수만큼 추출합니다.", example: "=RIGHT(A2, 2)", rank: 45 },
  { name: "MID", category: "텍스트", args: ["텍스트", "시작위치", "글자수"], syntax: "MID(텍스트, 시작위치, 글자수)", desc: "텍스트 중간에서 지정 위치·길이만큼 추출합니다.", example: "=MID(A2, 5, 2)", rank: 46 },
  { name: "SUBSTITUTE", category: "텍스트", args: ["텍스트", "기존문자", "새문자", "[순번]"], syntax: "SUBSTITUTE(텍스트, 기존문자, 새문자)", desc: "특정 문자열을 새 문자열로 치환합니다.", example: '=SUBSTITUTE(A2, " ", "")', rank: 84 },
  { name: "SEARCH", category: "텍스트", args: ["찾을문자", "대상텍스트", "[시작위치]"], syntax: "SEARCH(찾을문자, 대상텍스트, [시작])", desc: "대소문자 구분 없이 문자의 위치를 찾습니다.", example: '=SEARCH("강남", A2)', rank: 85 },
  { name: "FIND", category: "텍스트", args: ["찾을문자", "대상텍스트", "[시작위치]"], syntax: "FIND(찾을문자, 대상텍스트, [시작])", desc: "대소문자를 구분하여 문자의 위치를 찾습니다.", example: '=FIND("-", A2)', rank: 86 },
  { name: "TRIM", category: "텍스트", args: ["텍스트"], syntax: "TRIM(텍스트)", desc: "앞뒤 공백과 중복 공백을 정리합니다.", example: "=TRIM(A2)", rank: 87 },
  { name: "LEN", category: "텍스트", args: ["텍스트"], syntax: "LEN(텍스트)", desc: "문자열의 글자 수를 반환합니다.", example: "=LEN(A2)", rank: 88 },
  { name: "EXACT", category: "텍스트", args: ["텍스트1", "텍스트2"], syntax: "EXACT(텍스트1, 텍스트2)", desc: "두 텍스트가 대소문자까지 완전히 같은지 비교합니다.", example: "=EXACT(A2, B2)", rank: 89 },
  { name: "VALUE", category: "텍스트", args: ["텍스트"], syntax: "VALUE(텍스트)", desc: "숫자 형식의 텍스트를 숫자로 변환합니다.", example: "=VALUE(A2)", rank: 90 },

  // 날짜·시간 (Date & Time)
  { name: "TODAY", category: "날짜·시간", args: [], syntax: "TODAY()", desc: "오늘 날짜의 엑셀 시리얼 값을 반환합니다.", example: "=TODAY()", rank: 31 },
  { name: "DATE", category: "날짜·시간", args: ["연", "월", "일"], syntax: "DATE(연, 월, 일)", desc: "연·월·일 숫자로 날짜 값을 만듭니다.", example: "=DATE(2026, 12, 31)", rank: 36 },
  { name: "YEAR", category: "날짜·시간", args: ["날짜"], syntax: "YEAR(날짜)", desc: "날짜에서 연도(4자리)를 추출합니다.", example: "=YEAR(A2)", rank: 37 },
  { name: "MONTH", category: "날짜·시간", args: ["날짜"], syntax: "MONTH(날짜)", desc: "날짜에서 월(1~12)을 추출합니다.", example: "=MONTH(A2)", rank: 38 },
  { name: "DAY", category: "날짜·시간", args: ["날짜"], syntax: "DAY(날짜)", desc: "날짜에서 일(1~31)을 추출합니다.", example: "=DAY(A2)", rank: 39 },
  { name: "EDATE", category: "날짜·시간", args: ["시작일", "개월수"], syntax: "EDATE(시작일, 개월수)", desc: "기준일로부터 N개월 전후의 같은 날짜를 구합니다.", example: "=EDATE(A2, 3)", rank: 40 },
  { name: "EOMONTH", category: "날짜·시간", args: ["시작일", "개월수"], syntax: "EOMONTH(시작일, 개월수)", desc: "기준일로부터 N개월 뒤 월의 마지막 날짜를 구합니다.", example: "=EOMONTH(A2, 0)", rank: 41 },
  { name: "DATEDIF", category: "날짜·시간", args: ["시작일", "종료일", '단위("D"|"M"|"Y")'], syntax: 'DATEDIF(시작일, 종료일, "D"|"M"|"Y")', desc: "두 날짜 사이의 일·월·년 차이를 계산합니다.", example: '=DATEDIF(A2, B2, "M")', rank: 42 },
  { name: "NETWORKDAYS", category: "날짜·시간", args: ["시작일", "종료일", "[휴일범위]"], syntax: "NETWORKDAYS(시작일, 종료일, [휴일])", desc: "주말(토·일)과 휴일을 제외한 영업일 수를 계산합니다.", example: "=NETWORKDAYS(A2, B2)", rank: 91 },
  { name: "WORKDAY", category: "날짜·시간", args: ["시작일", "영업일수", "[휴일범위]"], syntax: "WORKDAY(시작일, 일수, [휴일])", desc: "영업일 기준 N일 후 날짜를 계산합니다.", example: "=WORKDAY(A2, 10)", rank: 92 },
  { name: "TIME", category: "날짜·시간", args: ["시", "분", "초"], syntax: "TIME(시, 분, 초)", desc: "시·분·초 숫자로 시간 소수 값을 만듭니다.", example: "=TIME(9, 30, 0)", rank: 93 },

  // 재무·IR (Financial)
  { name: "NPV", category: "재무·IR", args: ["할인율", "현금흐름1", "..."], syntax: "NPV(할인율, 현금흐름1, ...)", desc: "할인율과 미래 현금흐름으로 순현재가치를 계산합니다.", example: "=NPV(0.1, B2:F2)", rank: 94 },
  { name: "IRR", category: "재무·IR", args: ["현금흐름범위", "[추정값]"], syntax: "IRR(현금흐름범위, [추정값])", desc: "일련의 현금흐름에 대한 내부수익률(IRR)을 계산합니다.", example: "=IRR(B2:G2)", rank: 95 },
  { name: "PMT", category: "재무·IR", args: ["이율", "기간수", "현재가치", "[미래가치]"], syntax: "PMT(기간이율, 총기간, 대출원금)", desc: "정기 상환액(원리금 균등)을 계산합니다.", example: "=PMT(0.05/12, 36, 100000000)", rank: 96 },
  { name: "PV", category: "재무·IR", args: ["이율", "기간수", "정기지급액", "[미래가치]"], syntax: "PV(기간이율, 총기간, 정기금액)", desc: "투자의 현재가치를 계산합니다.", example: "=PV(0.05, 5, -1000)", rank: 97 },
  { name: "FV", category: "재무·IR", args: ["이율", "기간수", "정기지급액", "[현재가치]"], syntax: "FV(기간이율, 총기간, 정기금액, [현재가치])", desc: "투자의 미래가치를 계산합니다.", example: "=FV(0.05, 5, -1000, 0)", rank: 98 },
  { name: "RATE", category: "재무·IR", args: ["기간수", "정기지급액", "현재가치", "[미래가치]"], syntax: "RATE(총기간, 정기금액, 현재가치)", desc: "연금/대출의 기간당 이자율을 계산합니다.", example: "=RATE(36, -300000, 10000000)", rank: 99 },
  { name: "RRI", category: "재무·IR", args: ["기간수", "현재가치", "미래가치"], syntax: "RRI(기간수, 현재가치, 미래가치)", desc: "복리 성장률(CAGR)을 계산합니다.", example: "=RRI(3, B2, E2)", rank: 100 },
];

const CATALOG_BY_NAME = new Map(EXCEL_FUNCTION_CATALOG.map((item) => [item.name, item]));

export function inspectFormulaIntellisense(rawText, caretPos) {
  const src = String(rawText ?? "");
  if (!src.trimStart().startsWith("=")) return null;
  const caret = typeof caretPos === "number" ? Math.max(0, Math.min(src.length, caretPos)) : src.length;
  const before = src.slice(0, caret);

  // Skip inside string/sheet quotes when scanning for enclosing function call & token
  let inDQuote = false;
  let inSQuote = false;
  const callStack = [];
  let braceDepth = 0;

  for (let i = 1; i < before.length; i += 1) {
    const ch = before[i];
    if (ch === '"' && !inSQuote) {
      if (inDQuote && before[i + 1] === '"') i += 1;
      else inDQuote = !inDQuote;
      continue;
    }
    if (ch === "'" && !inDQuote) {
      if (inSQuote && before[i + 1] === "'") i += 1;
      else inSQuote = !inSQuote;
      continue;
    }
    if (inDQuote || inSQuote) continue;
    if (ch === "{") {
      braceDepth += 1;
    } else if (ch === "}" && braceDepth > 0) {
      braceDepth -= 1;
    } else if (ch === "(") {
      const mFn = /([A-Za-z_][A-Za-z0-9._]*)$/.exec(before.slice(0, i));
      const fnName = mFn ? normalizeFunctionName(mFn[1]) : "";
      callStack.push({ name: fnName, argIndex: 0 });
    } else if (ch === ")" && callStack.length > 0) {
      callStack.pop();
    } else if (ch === "," && braceDepth === 0 && callStack.length > 0) {
      callStack[callStack.length - 1].argIndex += 1;
    }
  }

  let enclosingCall = null;
  for (let k = callStack.length - 1; k >= 0; k -= 1) {
    const entry = callStack[k];
    if (entry.name && CATALOG_BY_NAME.has(entry.name)) {
      enclosingCall = {
        name: entry.name,
        argIndex: entry.argIndex,
        item: CATALOG_BY_NAME.get(entry.name),
      };
      break;
    }
  }

  let suggestions = [];
  let prefix = "";
  let replaceStart = caret;
  const replaceEnd = caret;

  if (!inDQuote && !inSQuote) {
    const tokM = /(?:^|[=,(+\-*/^&<>:\s@;])([A-Za-z_][A-Za-z0-9._]*)$/.exec(before);
    if (tokM) {
      const rawTok = tokM[1];
      const normTok = normalizeFunctionName(rawTok);
      const hasDigit = /\d/.test(normTok);
      if (normTok && (!hasDigit || normTok.startsWith("LOG"))) {
        prefix = normTok;
        replaceStart = caret - rawTok.length;
        const prefixHits = EXCEL_FUNCTION_CATALOG.filter((f) => f.name.startsWith(prefix)).sort(
          (a, b) => a.rank - b.rank || a.name.length - b.name.length
        );
        if (prefixHits.length < 8 && prefix.length >= 2) {
          const seen = new Set(prefixHits.map((f) => f.name));
          const subHits = EXCEL_FUNCTION_CATALOG.filter(
            (f) => !seen.has(f.name) && (f.name.includes(prefix) || f.desc.toUpperCase().includes(prefix))
          ).sort((a, b) => a.rank - b.rank);
          suggestions = [...prefixHits, ...subHits].slice(0, 8);
        } else {
          suggestions = prefixHits.slice(0, 8);
        }
      }
    }
  }

  return {
    suggestions,
    prefix,
    replaceStart,
    replaceEnd,
    enclosingCall,
  };
}
