#!/usr/bin/env node
/**
 * Audit rendered KaTeX math across all static pages in docs/ (items + digests + search-index.json).
 * Usage: node scripts/audit_math.mjs [docs_dir] [--katex /path/to/katex.min.js]
 * Exits 0 if 0 math errors are found, 1 otherwise.
 */
import { existsSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const KATEX_URL = 'https://cdn.jsdelivr.net/npm/katex@0.19.0/dist/katex.min.js';

let docsDir = 'docs';
let katexPath = null;
for (let i = 2; i < process.argv.length; i++) {
  if (process.argv[i] === '--katex') katexPath = process.argv[++i];
  else docsDir = process.argv[i];
}
docsDir = resolve(docsDir);

if (!katexPath) {
  katexPath = join(tmpdir(), 'wpd-katex-0.19.0.min.js');
  if (!existsSync(katexPath)) {
    const res = await fetch(KATEX_URL);
    if (!res.ok) throw new Error(`Failed to download KaTeX (${res.status})`);
    writeFileSync(katexPath, await res.text(), 'utf8');
  }
}
const katex = require(resolve(katexPath));

const htmlDecode = (s) =>
  s
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&amp;/g, '&')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'");

const VIET_RE = /[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđÀÁẠẢÃÂẦẤẬẨẪĂẰẮẶẲẴÈÉẸẺẼÊỀẾỆỂỄÌÍỊỈĨÒÓỌỎÕÔỒỐỘỔỖƠỜỚỢỞỠÙÚỤỦŨƯỪỨỰỬỮỲÝỴỶỸĐ]/;
const TEX_TEXT_CMD_RE = /\\(?:text|mathrm|mathbf|mathcal|mathbb|mathit|operatorname)\{[^{}]*\}/g;
const MATH_NODE_RE = /<(span|div)\s+class="math\s+(inline|block)">([\s\S]*?)<\/\1>/g;
const KNOWN_TEX_CMD_RE = /(?<![A-Za-z0-9\\])\\(?:alpha|beta|gamma|delta|epsilon|varepsilon|zeta|eta|theta|vartheta|iota|kappa|lambda|mu|nu|xi|pi|rho|sigma|tau|upsilon|phi|varphi|chi|psi|omega|Gamma|Delta|Theta|Lambda|Xi|Pi|Sigma|Phi|Psi|Omega|times|cdot|pm|approx|neq|ne|leq|le|geq|ge|rightarrow|leftarrow|leftrightarrow|downarrow|uparrow|mid|in|subset|infty|ell|sum|prod|frac|sqrt|log|exp|text|mathbf|mathcal|mathbb|mathrm)\b/;

const files = [
  ...readdirSync(join(docsDir, 'items')).filter((f) => f.endsWith('.html')).sort().map((f) => join('items', f)),
  ...readdirSync(join(docsDir, 'digest')).filter((f) => f.endsWith('.html')).sort().map((f) => join('digest', f)),
];

const report = {
  filesScanned: files.length,
  totalMathSpans: 0,
  katexErrors: [],
  vietOrCurrencySpans: [],
  unescapedPercentOrDash: [],
  rawTitleDollars: [],
  rawRadarDollars: [],
  rawSearchDollars: [],
  strayMathOutsideSpans: [],
};

for (const rel of files) {
  const html = readFileSync(join(docsDir, rel), 'utf8');

  const tm = html.match(/<title>([\s\S]*?)<\/title>/);
  if (tm && /\$[^$\n]+\$/.test(tm[1])) {
    report.rawTitleDollars.push({ file: rel, text: tm[1].trim() });
  }
  for (const m of html.matchAll(/<text class="radar-label"[\s\S]*?<title>([\s\S]*?)<\/title>/g)) {
    if (/\$[^$\n]+\$/.test(m[1])) {
      report.rawRadarDollars.push({ file: rel, text: m[1].slice(0, 120) });
    }
  }

  for (const m of html.matchAll(MATH_NODE_RE)) {
    report.totalMathSpans++;
    const displayMode = m[2] === 'block';
    const tex = htmlDecode(m[3]).trim();

    try {
      const out = katex.renderToString(tex, { displayMode, throwOnError: true, strict: false });
      if (out.includes('#cc0000')) {
        report.katexErrors.push({ file: rel, tex, error: '#cc0000 in KaTeX output' });
      }
    } catch (err) {
      report.katexErrors.push({ file: rel, tex, error: String(err.message || err).slice(0, 140) });
    }

    const stripped = tex.replace(TEX_TEXT_CMD_RE, '');
    if (VIET_RE.test(stripped) || /\b(?:mỗi|giờ|tháng|năm|per hour|per month)\b/i.test(stripped)) {
      report.vietOrCurrencySpans.push({ file: rel, tex });
    }
    if (/(?<!\\)%/.test(tex) || /[\u2013\u2014]/.test(tex)) {
      report.unescapedPercentOrDash.push({ file: rel, tex });
    }
  }

  let plain = html
    .replace(/<head[\s\S]*?<\/head>/gi, ' ')
    .replace(/<script[\s\S]*?<\/script>/gi, ' ')
    .replace(/<style[\s\S]*?<\/style>/gi, ' ')
    .replace(/<svg[\s\S]*?<\/svg>/gi, ' ')
    .replace(/<code[\s\S]*?<\/code>/gi, ' ')
    .replace(MATH_NODE_RE, ' [MATH] ')
    .replace(/<[^>]+>/g, ' ');
  plain = htmlDecode(plain);

  // Stray `$...$` pairs that look like unrendered math (excluding currency ranges like `$0.8 ... ~$8`, `$1.50–$5`).
  for (const m of plain.matchAll(/\$([^$\n]{1,100})\$/g)) {
    const inner = m[1].trim();
    if (!inner) continue;
    if (/^\d[\d.,]*[KkMmBb]?(?:[\s/\u2013\u2014-]|$)/.test(inner)) continue;
    if (/^\[MATH\]$/.test(inner) || KNOWN_TEX_CMD_RE.test(inner) || /^[A-Za-z][A-Za-z0-9_^{}]*$/.test(inner)) {
      report.strayMathOutsideSpans.push({ file: rel, kind: 'stray-dollar', snippet: m[0] });
    }
  }
  // Known KaTeX commands left bare outside math/code spans.
  for (const m of plain.matchAll(new RegExp(KNOWN_TEX_CMD_RE.source, 'g'))) {
    report.strayMathOutsideSpans.push({ file: rel, kind: 'bare-tex-cmd', snippet: m[0] });
  }
}

const searchPath = join(docsDir, 'assets/search-index.json');
if (existsSync(searchPath)) {
  for (const entry of JSON.parse(readFileSync(searchPath, 'utf8'))) {
    if (/\$[^$]+\$/.test(entry.title || '')) {
      report.rawSearchDollars.push({ slug: entry.slug, title: entry.title });
    }
  }
}

const counts = {
  filesScanned: report.filesScanned,
  totalMathSpans: report.totalMathSpans,
  katexErrors: report.katexErrors.length,
  vietOrCurrencySpans: report.vietOrCurrencySpans.length,
  unescapedPercentOrDash: report.unescapedPercentOrDash.length,
  rawTitleDollars: report.rawTitleDollars.length,
  rawRadarDollars: report.rawRadarDollars.length,
  rawSearchDollars: report.rawSearchDollars.length,
  strayMathOutsideSpans: report.strayMathOutsideSpans.length,
};
const totalErrors =
  counts.katexErrors +
  counts.vietOrCurrencySpans +
  counts.unescapedPercentOrDash +
  counts.rawTitleDollars +
  counts.rawRadarDollars +
  counts.rawSearchDollars +
  counts.strayMathOutsideSpans;

console.log(JSON.stringify({ summary: counts, totalErrors, details: report }, null, 2));
process.exit(totalErrors > 0 ? 1 : 0);
