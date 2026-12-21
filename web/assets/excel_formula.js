/**
 * MOA-Mini Pure-JS Cross-Sheet Excel Formula Parser & Recalculation Engine
 * Strict CSP compliant: deterministic recursive-descent AST evaluator, zero dynamic code execution.
 * Supports: A1 / $A$1, Sheet!A1:B10, '01. Dashboard'!$M$22, +, -, *, /, ^, %, &, comparisons,
 * SUM, AVERAGE, MIN, MAX, COUNT, COUNTA, ROUND, ROUNDUP, ROUNDDOWN, INT, ABS, MOD, POWER, SUMPRODUCT,
 * IF, IFERROR, IFNA, AND, OR, NOT, ISNUMBER, ISBLANK, ISERROR, ISTEXT,
 * INDEX, MATCH, VLOOKUP, HLOOKUP, SUMIF, SUMIFS, COUNTIF, COUNTIFS,
 * LEFT, RIGHT, MID, LEN, TRIM, SEARCH, FIND, TEXT, VALUE, YEAR, MONTH, DAY, DATE, EOMONTH, DATEDIF.
 */

export function colLettersToIndex(letters) {
  let col = 0;
  const up = String(letters || "").toUpperCase();
  for (let i = 0; i < up.length; i += 1) {
    col = col * 26 + (up.charCodeAt(i) - 64);
  }
  return col - 1;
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

function parseDateValue(val) {
  if (typeof val === "number" && val > 20000 && val < 80000) {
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
      const errM = /^#(?:N\/A|DIV\/0!|VALUE!|REF!|NAME\?|NUM!|NULL!)/i.exec(src.slice(i));
      if (errM) {
        tokens.push({ t: "ERR", v: errM[0].toUpperCase() });
        i += errM[0].length;
        continue;
      }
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
    if ("+-*/^&=<>(),:%".includes(ch)) {
      tokens.push({ t: ch === "(" || ch === ")" || ch === "," || ch === ":" ? ch : "OP", v: ch });
      i += 1;
      continue;
    }
    // Identifier, sheet prefix (unquoted including Korean/digits/dots), cell ref, or function name
    let id = "";
    while (
      i < len &&
      !" \t\n\r\"'+-*/^&=<>(),:%!".includes(src[i])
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
      if (fn === "IFS") {
      for (let i = 0; i + 1 < args.length; i += 2) {
        const condVal = evalAst(args[i], shIdx);
        const isTrue = typeof condVal === "boolean" ? condVal : toNum(condVal) !== 0;
        if (isTrue) return evalAst(args[i + 1], shIdx);
      }
      throw new FormulaError("#N/A");
    }
    if (fn === "XLOOKUP") {
      const target = evalAst(args[0], shIdx);
      const lookupArr = flattenValues(evalAst(args[1], shIdx));
      const returnArr = flattenValues(evalAst(args[2], shIdx));
      for (let i = 0; i < lookupArr.length; i += 1) {
        if (!isErr(lookupArr[i]) && matchesCriteria(lookupArr[i], target)) {
          return i < returnArr.length ? returnArr[i] : "";
        }
      }
      if (args[3]) return evalAst(args[3], shIdx);
      throw new FormulaError("#N/A");
    }
    throw new FormulaError("#NAME?");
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
      return { k: "call", fn: name.toUpperCase(), args };
    }

    const m1 = CELL_REF_RE.exec(name);
    if (m1) {
      const c1 = colLettersToIndex(m1[1]);
      const r1 = Number(m1[2]) - 1;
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

    // Whole-column range like A:A or $C:$C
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
          r2: 1199,
          c2: Math.max(c1, c2),
        };
      }
    }

    const up = name.toUpperCase();
    if (up === "TRUE") return { k: "lit", v: true };
    if (up === "FALSE") return { k: "lit", v: false };
    if (fn === "IFS") {
      for (let i = 0; i + 1 < args.length; i += 2) {
        const condVal = evalAst(args[i], shIdx);
        const isTrue = typeof condVal === "boolean" ? condVal : toNum(condVal) !== 0;
        if (isTrue) return evalAst(args[i + 1], shIdx);
      }
      throw new FormulaError("#N/A");
    }
    if (fn === "XLOOKUP") {
      const target = evalAst(args[0], shIdx);
      const lookupArr = flattenValues(evalAst(args[1], shIdx));
      const returnArr = flattenValues(evalAst(args[2], shIdx));
      for (let i = 0; i < lookupArr.length; i += 1) {
        if (!isErr(lookupArr[i]) && matchesCriteria(lookupArr[i], target)) {
          return i < returnArr.length ? returnArr[i] : "";
        }
      }
      if (args[3]) return evalAst(args[3], shIdx);
      throw new FormulaError("#N/A");
    }
    throw new FormulaError("#NAME?");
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
    return Array.isArray(val[0]) ? val : [val];
  }
  return [[val]];
}

export function recalculateWorkbook(sheets) {
  if (!Array.isArray(sheets) || sheets.length === 0) return 0;

  const sheetIdxByName = new Map();
  sheets.forEach((sh, idx) => {
    sheetIdxByName.set(String(sh.name || "").trim().toLowerCase(), idx);
  });

  const astCache = new Map();
  const evalMemo = new Map();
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
        let result = evalAst(ast, shIdx, r, c);
        if (Array.isArray(result)) {
          result = flattenValues(result)[0] ?? "";
        }
        evalMemo.set(memoKey, result);
        visiting.delete(memoKey);
        if (result instanceof FormulaError) throw result;
        return result;
      } catch (err) {
        visiting.delete(memoKey);
        // Fall back to existing cached Excel value when external workbook or unsupported construct is hit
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
    return mat;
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

  function resolveReferenceCoords(node, shIdx, curR, curC) {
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
      const refTxt = evalAst(node.args[0], shIdx, curR, curC);
      return parseIndirectCoordinates(refTxt, shIdx);
    }
    if (node.k === "call" && node.fn === "OFFSET") {
      const a = node.args;
      if (a.length < 3) throw new FormulaError("#VALUE!");
      const base = resolveReferenceCoords(a[0], shIdx, curR, curC);
      const dRow = Math.trunc(toNum(evalAst(a[1], shIdx, curR, curC)));
      const dCol = Math.trunc(toNum(evalAst(a[2], shIdx, curR, curC)));
      const baseH = base.r2 - base.r1 + 1;
      const baseW = base.c2 - base.c1 + 1;
      const hasH = a[3] && !(a[3].k === "lit" && a[3].v === "");
      const hasW = a[4] && !(a[4].k === "lit" && a[4].v === "");
      const h = hasH ? Math.trunc(toNum(evalAst(a[3], shIdx, curR, curC))) : baseH;
      const w = hasW ? Math.trunc(toNum(evalAst(a[4], shIdx, curR, curC))) : baseW;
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

  function evalAst(node, shIdx, curR = 0, curC = 0) {
    if (!node) return 0;
    if (node.k === "lit") return node.v;
    if (node.k === "err") throw new FormulaError(node.code);
    if (node.k === "cell") {
      const targetSh = resolveSheetIndex(node.sheet, shIdx);
      return getCellValue(targetSh, node.r, node.c);
    }
    if (node.k === "range") {
      const targetSh = resolveSheetIndex(node.sheet, shIdx);
      return getRangeMatrix(targetSh, node.r1, node.c1, node.r2, node.c2);
    }
    if (node.k === "un") {
      const v = toNum(evalAst(node.arg, shIdx, curR, curC));
      return node.op === "-" ? -v : v;
    }
    if (node.k === "pct") {
      return toNum(evalAst(node.arg, shIdx, curR, curC)) / 100;
    }
    if (node.k === "bin") {
      const lv = evalAst(node.l, shIdx, curR, curC);
      const rv = evalAst(node.r, shIdx, curR, curC);
      const op = node.op;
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
      const ln = toNum(lv);
      const rn = toNum(rv);
      if (op === "+") return ln + rn;
      if (op === "-") return ln - rn;
      if (op === "*") return ln * rn;
      if (op === "/") {
        if (Math.abs(rn) < 1e-15) throw new FormulaError("#DIV/0!");
        return ln / rn;
      }
      if (op === "^") return Math.pow(ln, rn);
    }
    if (node.k === "call") {
      return evalFunction(node.fn, node.args, shIdx, curR, curC);
    }
    throw new FormulaError("#VALUE!");
  }

  function evalFunction(fn, args, shIdx, curR = 0, curC = 0) {
    if (fn === "OFFSET" || fn === "INDIRECT") {
      const coords = resolveReferenceCoords({ k: "call", fn, args }, shIdx, curR, curC);
      if (coords.r1 === coords.r2 && coords.c1 === coords.c2) {
        return getCellValue(coords.shIdx, coords.r1, coords.c1);
      }
      return getRangeMatrix(coords.shIdx, coords.r1, coords.c1, coords.r2, coords.c2);
    }
    if (fn === "ROW") {
      if (!args[0] || (args[0].k === "lit" && args[0].v === "")) return curR + 1;
      return resolveReferenceCoords(args[0], shIdx, curR, curC).r1 + 1;
    }
    if (fn === "COLUMN") {
      if (!args[0] || (args[0].k === "lit" && args[0].v === "")) return curC + 1;
      return resolveReferenceCoords(args[0], shIdx, curR, curC).c1 + 1;
    }
    if (fn === "ROWS") {
      if (args[0] && (args[0].k === "range" || args[0].k === "cell" || args[0].k === "call")) {
        try {
          const rc = resolveReferenceCoords(args[0], shIdx, curR, curC);
          return rc.r2 - rc.r1 + 1;
        } catch {
          const m = as2D(evalAst(args[0], shIdx, curR, curC));
          return m.length;
        }
      }
      return as2D(evalAst(args[0], shIdx, curR, curC)).length;
    }
    if (fn === "COLUMNS") {
      if (args[0] && (args[0].k === "range" || args[0].k === "cell" || args[0].k === "call")) {
        try {
          const rc = resolveReferenceCoords(args[0], shIdx, curR, curC);
          return rc.c2 - rc.c1 + 1;
        } catch {
          const m = as2D(evalAst(args[0], shIdx, curR, curC));
          return m[0] ? m[0].length : 1;
        }
      }
      const m = as2D(evalAst(args[0], shIdx, curR, curC));
      return m[0] ? m[0].length : 1;
    }
    if (fn === "CHOOSE") {
      const idx = Math.trunc(toNum(evalAst(args[0], shIdx, curR, curC)));
      if (idx < 1 || idx >= args.length) throw new FormulaError("#VALUE!");
      return evalAst(args[idx], shIdx, curR, curC);
    }
    if (fn === "IF") {
      const condRaw = evalAst(args[0], shIdx);
      const cond = typeof condRaw === "boolean" ? condRaw : toNum(condRaw) !== 0;
      if (cond) return args[1] ? evalAst(args[1], shIdx) : true;
      return args[2] ? evalAst(args[2], shIdx) : false;
    }
    if (fn === "IFERROR" || fn === "IFNA") {
      try {
        const v = evalAst(args[0], shIdx);
        if (isErr(v)) throw v;
        return v;
      } catch {
        return args[1] ? evalAst(args[1], shIdx) : "";
      }
    }
    if (fn === "ISERROR") {
      try {
        const v = evalAst(args[0], shIdx);
        return isErr(v);
      } catch {
        return true;
      }
    }
    if (fn === "ISNUMBER") {
      try {
        const v = evalAst(args[0], shIdx);
        return typeof v === "number" && Number.isFinite(v);
      } catch {
        return false;
      }
    }
    if (fn === "ISTEXT") {
      try {
        const v = evalAst(args[0], shIdx);
        return typeof v === "string" && v !== "";
      } catch {
        return false;
      }
    }
    if (fn === "ISBLANK") {
      const v = evalAst(args[0], shIdx);
      return v === "" || v === null || v === undefined;
    }
    if (fn === "AND") {
      for (const a of args) {
        for (const item of flattenValues(evalAst(a, shIdx))) {
          if (item === "" || item === null) continue;
          const b = typeof item === "boolean" ? item : toNum(item) !== 0;
          if (!b) return false;
        }
      }
      return true;
    }
    if (fn === "OR") {
      for (const a of args) {
        for (const item of flattenValues(evalAst(a, shIdx))) {
          if (item === "" || item === null) continue;
          const b = typeof item === "boolean" ? item : toNum(item) !== 0;
          if (b) return true;
        }
      }
      return false;
    }
    if (fn === "NOT") {
      const v = evalAst(args[0], shIdx);
      return !(typeof v === "boolean" ? v : toNum(v) !== 0);
    }
    if (fn === "SUM") {
      let s = 0;
      for (const a of args) {
        const ev = evalAst(a, shIdx);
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
    if (fn === "AVERAGE") {
      let s = 0;
      let c = 0;
      for (const a of args) {
        for (const item of flattenValues(evalAst(a, shIdx))) {
          if (isErr(item)) throw item;
          const n = tryNum(item);
          if (n !== null) {
            s += n;
            c += 1;
          }
        }
      }
      if (c === 0) throw new FormulaError("#DIV/0!");
      return s / c;
    }
    if (fn === "MIN" || fn === "MAX") {
      const nums = [];
      for (const a of args) {
        for (const item of flattenValues(evalAst(a, shIdx))) {
          if (isErr(item)) throw item;
          const n = tryNum(item);
          if (n !== null) nums.push(n);
        }
      }
      if (nums.length === 0) return 0;
      return fn === "MIN" ? Math.min(...nums) : Math.max(...nums);
    }
    if (fn === "COUNT" || fn === "COUNTA") {
      let cnt = 0;
      for (const a of args) {
        for (const item of flattenValues(evalAst(a, shIdx))) {
          if (fn === "COUNT") {
            if (tryNum(item) !== null) cnt += 1;
          } else if (item !== "" && item !== null && item !== undefined) {
            cnt += 1;
          }
        }
      }
      return cnt;
    }
    if (fn === "ROUND" || fn === "ROUNDUP" || fn === "ROUNDDOWN") {
      const num = toNum(evalAst(args[0], shIdx));
      const digits = args[1] ? Math.trunc(toNum(evalAst(args[1], shIdx))) : 0;
      const factor = Math.pow(10, digits);
      if (fn === "ROUND") {
        return Math.sign(num) * (Math.round(Math.abs(num) * factor) / factor);
      }
      if (fn === "ROUNDUP") {
        return Math.sign(num) * (Math.ceil(Math.abs(num) * factor - 1e-12) / factor);
      }
      return Math.sign(num) * (Math.floor(Math.abs(num) * factor + 1e-12) / factor);
    }
    if (fn === "INT") return Math.floor(toNum(evalAst(args[0], shIdx)));
    if (fn === "ABS") return Math.abs(toNum(evalAst(args[0], shIdx)));
    if (fn === "MOD") {
      const a = toNum(evalAst(args[0], shIdx));
      const b = toNum(evalAst(args[1], shIdx));
      if (Math.abs(b) < 1e-15) throw new FormulaError("#DIV/0!");
      return a - b * Math.floor(a / b);
    }
    if (fn === "POWER") {
      return Math.pow(toNum(evalAst(args[0], shIdx)), toNum(evalAst(args[1], shIdx)));
    }
    if (fn === "SUMPRODUCT") {
      const arrays = args.map((a) => flattenValues(evalAst(a, shIdx)));
      if (arrays.length === 0) return 0;
      const len = Math.min(...arrays.map((ar) => ar.length));
      let total = 0;
      for (let i = 0; i < len; i += 1) {
        let prod = 1;
        for (const ar of arrays) {
          prod *= tryNum(ar[i]) ?? 0;
        }
        total += prod;
      }
      return total;
    }
    if (fn === "INDEX") {
      const mat = as2D(evalAst(args[0], shIdx));
      const rArg = args[1] ? Math.trunc(toNum(evalAst(args[1], shIdx))) : 1;
      const cArg = args[2] ? Math.trunc(toNum(evalAst(args[2], shIdx))) : 1;
      // 1D horizontal vector support when mat has 1 row and multiple cols
      if (mat.length === 1 && mat[0].length > 1 && args.length === 2) {
        const idx = rArg - 1;
        if (idx < 0 || idx >= mat[0].length) throw new FormulaError("#REF!");
        const v = mat[0][idx];
        if (isErr(v)) throw v;
        return v;
      }
      const rIdx = Math.max(0, rArg - 1);
      const cIdx = Math.max(0, cArg - 1);
      if (rIdx >= mat.length || !mat[rIdx] || cIdx >= mat[rIdx].length) {
        throw new FormulaError("#REF!");
      }
      const v = mat[rIdx][cIdx];
      if (isErr(v)) throw v;
      return v;
    }
    if (fn === "MATCH") {
      const target = evalAst(args[0], shIdx);
      const arr = flattenValues(evalAst(args[1], shIdx));
      const matchType = args[2] ? Math.trunc(toNum(evalAst(args[2], shIdx))) : 1;
      if (matchType === 0) {
        for (let i = 0; i < arr.length; i += 1) {
          if (!isErr(arr[i]) && matchesCriteria(arr[i], target)) return i + 1;
        }
        throw new FormulaError("#N/A");
      }
      let bestIdx = -1;
      for (let i = 0; i < arr.length; i += 1) {
        const v = arr[i];
        if (isErr(v) || v === "" || v === null || v === undefined) continue;
        const cmp = compareScalars(v, target);
        if (matchType > 0) {
          if (cmp <= 0) bestIdx = i;
          else if (bestIdx >= 0) break;
        } else if (cmp >= 0) {
          bestIdx = i;
        } else if (bestIdx >= 0) {
          break;
        }
      }
      if (bestIdx < 0) throw new FormulaError("#N/A");
      return bestIdx + 1;
    }
    if (fn === "VLOOKUP" || fn === "HLOOKUP") {
      const target = evalAst(args[0], shIdx);
      const mat = as2D(evalAst(args[1], shIdx));
      const idxNum = Math.trunc(toNum(evalAst(args[2], shIdx))) - 1;
      const approx = args[3] ? Boolean(typeof evalAst(args[3], shIdx) === "boolean" ? evalAst(args[3], shIdx) : toNum(evalAst(args[3], shIdx)) !== 0) : true;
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
    if (fn === "SUMIF" || fn === "COUNTIF") {
      const critArr = flattenValues(evalAst(args[0], shIdx));
      const crit = evalAst(args[1], shIdx);
      const sumArr = fn === "SUMIF" && args[2] ? flattenValues(evalAst(args[2], shIdx)) : critArr;
      let acc = 0;
      for (let i = 0; i < critArr.length; i += 1) {
        if (!isErr(critArr[i]) && matchesCriteria(critArr[i], crit)) {
          if (fn === "COUNTIF") {
            acc += 1;
          } else {
            const n = tryNum(sumArr[i]);
            if (n !== null) acc += n;
          }
        }
      }
      return acc;
    }
    if (fn === "SUMIFS" || fn === "COUNTIFS") {
      const isSum = fn === "SUMIFS";
      const sumArr = isSum ? flattenValues(evalAst(args[0], shIdx)) : null;
      const pairStart = isSum ? 1 : 0;
      const pairs = [];
      for (let p = pairStart; p + 1 < args.length; p += 2) {
        pairs.push({
          arr: flattenValues(evalAst(args[p], shIdx)),
          crit: evalAst(args[p + 1], shIdx),
        });
      }
      if (pairs.length === 0) return 0;
      const len = isSum ? sumArr.length : pairs[0].arr.length;
      let acc = 0;
      for (let i = 0; i < len; i += 1) {
        let ok = true;
        for (const pr of pairs) {
          if (i >= pr.arr.length || isErr(pr.arr[i]) || !matchesCriteria(pr.arr[i], pr.crit)) {
            ok = false;
            break;
          }
        }
        if (ok) {
          if (isSum) {
            const n = tryNum(sumArr[i]);
            if (n !== null) acc += n;
          } else {
            acc += 1;
          }
        }
      }
      return acc;
    }
    if (fn === "LEFT" || fn === "RIGHT") {
      const s = String(evalAst(args[0], shIdx) ?? "");
      const n = args[1] ? Math.max(0, Math.trunc(toNum(evalAst(args[1], shIdx)))) : 1;
      return fn === "LEFT" ? s.slice(0, n) : s.slice(Math.max(0, s.length - n));
    }
    if (fn === "MID") {
      const s = String(evalAst(args[0], shIdx) ?? "");
      const st = Math.max(1, Math.trunc(toNum(evalAst(args[1], shIdx)))) - 1;
      const ln = Math.max(0, Math.trunc(toNum(evalAst(args[2], shIdx))));
      return s.slice(st, st + ln);
    }
    if (fn === "LEN") return String(evalAst(args[0], shIdx) ?? "").length;
    if (fn === "TRIM") return String(evalAst(args[0], shIdx) ?? "").trim();
    if (fn === "VALUE") return toNum(evalAst(args[0], shIdx));
    if (fn === "TEXT") {
      const v = evalAst(args[0], shIdx);
      const fmt = String(evalAst(args[1], shIdx) ?? "");
      const n = tryNum(v);
      if (n !== null) {
        if (fmt.includes("%")) return formatExcelNumberJs(n, fmt.includes("0.0") ? "pct1" : "pct");
        return formatExcelNumberJs(n, fmt.includes(".00") ? "dec2" : fmt.includes(".0") ? "dec1" : "int");
      }
      return String(v ?? "");
    }
    if (fn === "SEARCH" || fn === "FIND") {
      const needle = String(evalAst(args[0], shIdx) ?? "");
      const hay = String(evalAst(args[1], shIdx) ?? "");
      const startPos = args[2] ? Math.max(1, Math.trunc(toNum(evalAst(args[2], shIdx)))) - 1 : 0;
      const idx =
        fn === "SEARCH"
          ? hay.toLowerCase().indexOf(needle.toLowerCase(), startPos)
          : hay.indexOf(needle, startPos);
      if (idx < 0) throw new FormulaError("#VALUE!");
      return idx + 1;
    }
    if (fn === "DATE") {
      const y = Math.trunc(toNum(evalAst(args[0], shIdx)));
      const m = Math.trunc(toNum(evalAst(args[1], shIdx)));
      const d = Math.trunc(toNum(evalAst(args[2], shIdx)));
      return dateToExcelSerial(new Date(Date.UTC(y, m - 1, d)));
    }
    if (fn === "YEAR" || fn === "MONTH" || fn === "DAY") {
      const dt = parseDateValue(evalAst(args[0], shIdx));
      if (!dt) throw new FormulaError("#VALUE!");
      if (fn === "YEAR") return dt.getUTCFullYear();
      if (fn === "MONTH") return dt.getUTCMonth() + 1;
      return dt.getUTCDate();
    }
    if (fn === "EOMONTH") {
      const dt = parseDateValue(evalAst(args[0], shIdx));
      const months = Math.trunc(toNum(evalAst(args[1], shIdx)));
      if (!dt) throw new FormulaError("#VALUE!");
      const endDt = new Date(Date.UTC(dt.getUTCFullYear(), dt.getUTCMonth() + months + 1, 0));
      return dateToExcelSerial(endDt);
    }
    if (fn === "DATEDIF") {
      const d1 = parseDateValue(evalAst(args[0], shIdx));
      const d2 = parseDateValue(evalAst(args[1], shIdx));
      const unit = String(evalAst(args[2], shIdx) ?? "D").trim().toUpperCase();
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
    if (fn === "IFS") {
      for (let i = 0; i + 1 < args.length; i += 2) {
        const condVal = evalAst(args[i], shIdx);
        const isTrue = typeof condVal === "boolean" ? condVal : toNum(condVal) !== 0;
        if (isTrue) return evalAst(args[i + 1], shIdx);
      }
      throw new FormulaError("#N/A");
    }
    if (fn === "XLOOKUP") {
      const target = evalAst(args[0], shIdx);
      const lookupArr = flattenValues(evalAst(args[1], shIdx));
      const returnArr = flattenValues(evalAst(args[2], shIdx));
      for (let i = 0; i < lookupArr.length; i += 1) {
        if (!isErr(lookupArr[i]) && matchesCriteria(lookupArr[i], target)) {
          return i < returnArr.length ? returnArr[i] : "";
        }
      }
      if (args[3]) return evalAst(args[3], shIdx);
      throw new FormulaError("#N/A");
    }
    throw new FormulaError("#NAME?");
  }

  // Evaluate and write back updated values across all formula cells in all sheets
  let updatedCount = 0;
  sheets.forEach((sh, shIdx) => {
    if (!sh.formulas || typeof sh.formulas !== "object") return;
    if (!sh.raw_nums || typeof sh.raw_nums !== "object") sh.raw_nums = {};
    if (!sh.num_fmts || typeof sh.num_fmts !== "object") sh.num_fmts = {};

    for (const ckey of Object.keys(sh.formulas)) {
      const parts = ckey.split(",");
      const r = Number(parts[0]);
      const c = Number(parts[1]);
      if (!Number.isInteger(r) || !Number.isInteger(c) || !sh.rows[r]) continue;
      try {
        const val = getCellValue(shIdx, r, c);
        if (typeof val === "number" && Number.isFinite(val)) {
          sh.raw_nums[ckey] = Number(val.toFixed(8));
          const fmt = sh.num_fmts[ckey] || (Math.abs(val) >= 1000 ? "int" : "");
          sh.rows[r][c] = formatExcelNumberJs(val, fmt);
          updatedCount += 1;
        } else if (typeof val === "boolean") {
          delete sh.raw_nums[ckey];
          sh.rows[r][c] = val ? "TRUE" : "FALSE";
          updatedCount += 1;
        } else {
          delete sh.raw_nums[ckey];
          sh.rows[r][c] = String(val ?? "");
          updatedCount += 1;
        }
      } catch (err) {
        if (err instanceof FormulaError) {
          delete sh.raw_nums[ckey];
          sh.rows[r][c] = err.code;
        }
      }
    }
  });

  return updatedCount;
}

export const EXCEL_FUNCTION_CATALOG = [
  { name: "SUM", syntax: "SUM(범위1, [범위2])", desc: "선택한 범위의 숫자 합계를 구합니다." },
  { name: "SUMIF", syntax: "SUMIF(조건범위, 조건, [합계범위])", desc: "단일 조건을 만족하는 셀의 합계를 구합니다." },
  { name: "SUMIFS", syntax: "SUMIFS(합계범위, 조건범위1, 조건1, ...)", desc: "여러 조건을 모두 만족하는 셀의 합계를 구합니다." },
  { name: "AVERAGE", syntax: "AVERAGE(범위1, ...)", desc: "숫자 데이터의 평균을 계산합니다." },
  { name: "COUNT", syntax: "COUNT(범위1, ...)", desc: "숫자가 들어 있는 셀 개수를 셉니다." },
  { name: "COUNTA", syntax: "COUNTA(범위1, ...)", desc: "비어 있지 않은 모든 셀 개수를 셉니다." },
  { name: "COUNTIF", syntax: "COUNTIF(범위, 조건)", desc: "조건에 맞는 셀 개수를 셉니다." },
  { name: "COUNTIFS", syntax: "COUNTIFS(범위1, 조건1, ...)", desc: "여러 조건을 만족하는 셀 개수를 셉니다." },
  { name: "MIN", syntax: "MIN(범위1, ...)", desc: "가장 작은 값을 찾습니다." },
  { name: "MAX", syntax: "MAX(범위1, ...)", desc: "가장 큰 값을 찾습니다." },
  { name: "IF", syntax: "IF(조건, 참일때값, 거짓일때값)", desc: "조건의 참/거짓에 따라 다른 값을 반환합니다." },
  { name: "IFS", syntax: "IFS(조건1, 값1, 조건2, 값2, ...)", desc: "여러 조건 중 처음 참인 값을 반환합니다." },
  { name: "IFERROR", syntax: "IFERROR(수식, 오류시값)", desc: "수식 오류가 나면 지정한 대체 값을 반환합니다." },
  { name: "AND", syntax: "AND(논리1, 논리2, ...)", desc: "모든 조건이 참이면 TRUE를 반환합니다." },
  { name: "OR", syntax: "OR(논리1, 논리2, ...)", desc: "조건 중 하나라도 참이면 TRUE를 반환합니다." },
  { name: "ROUND", syntax: "ROUND(숫자, 자릿수)", desc: "지정한 소수점 자릿수로 반올림합니다." },
  { name: "ROUNDUP", syntax: "ROUNDUP(숫자, 자릿수)", desc: "지정한 자릿수로 올림합니다." },
  { name: "ROUNDDOWN", syntax: "ROUNDDOWN(숫자, 자릿수)", desc: "지정한 자릿수로 내림합니다." },
  { name: "ABS", syntax: "ABS(숫자)", desc: "절댓값을 반환합니다." },
  { name: "SUMPRODUCT", syntax: "SUMPRODUCT(배열1, 배열2)", desc: "대응하는 값을 곱한 뒤 모두 더합니다." },
  { name: "INDEX", syntax: "INDEX(범위, 행번호, [열번호])", desc: "표 범위에서 지정한 행·열 위치의 값을 가져옵니다." },
  { name: "MATCH", syntax: "MATCH(찾을값, 범위, [0:정확일치])", desc: "범위 내에서 찾을값의 상대 위치 번호를 반환합니다." },
  { name: "VLOOKUP", syntax: "VLOOKUP(찾을값, 표범위, 열번호, [FALSE])", desc: "표의 첫 열에서 값을 찾아 지정한 열의 값을 반환합니다." },
  { name: "HLOOKUP", syntax: "HLOOKUP(찾을값, 표범위, 행번호, [FALSE])", desc: "표의 첫 행에서 값을 찾아 지정한 행의 값을 반환합니다." },
  { name: "XLOOKUP", syntax: "XLOOKUP(찾을값, 찾을범위, 반환범위, [미발견시])", desc: "방향 제한 없이 일치 항목을 찾아 반환합니다." },
  { name: "OFFSET", syntax: "OFFSET(기준셀, 행이동, 열이동, [높이], [너비])", desc: "기준셀에서 지정한 행/열만큼 떨어진 범위를 참조합니다." },
  { name: "INDIRECT", syntax: "INDIRECT(참조문자열)", desc: "텍스트로 된 셀·시트 주소를 실제 참조로 변환합니다." },
  { name: "LEFT", syntax: "LEFT(텍스트, [글자수])", desc: "텍스트 왼쪽에서 지정한 글자 수만큼 추출합니다." },
  { name: "TEXT", syntax: "TEXT(값, 서식)", desc: "숫자를 지정한 표시 형식 문자열로 변환합니다." },
  { name: "EOMONTH", syntax: "EOMONTH(시작일, 개월수)", desc: "기준일로부터 N개월 뒤 월의 마지막 날짜를 구합니다." },
];
