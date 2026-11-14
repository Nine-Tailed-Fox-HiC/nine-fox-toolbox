#!/usr/bin/env node
/**
 * asr-bench —— 转写质量的两件事：后处理替换 + 判分。
 *
 * 为什么要有这个文件：
 * 2026-11-14 做了一条视频的四组转写对比（small/medium × 默认词表/定制词表），
 * 数字是 20% / 42% / 65% / 84%。但那次的判分是临时写在命令行里的，
 * 有三处正则误伤，数字不可复跑：
 *
 *   1. 判 Obsidian 时用了 Obsidi —— 短词被长词包含，永远命中，白送分；
 *   2. 判 Markdown 时把「Markdown格式」当成了一个词，正文是「Markdown 格式」就判不中；
 *   3. 判 Node 时用了 Nod —— 同理，Node.js / Node 都说命中，也把 Notes 判中了。
 *
 * 所以判分要落到一个文件里，用整词边界，长词优先，并且带自检。
 *
 * 用法：
 *   node tools/asr-bench.mjs --self-test
 *   node tools/asr-bench.mjs --apply <转写.txt> --out <处理后.txt>
 *   node tools/asr-bench.mjs --score <转写.txt> --expect <期望词.json>
 *   node tools/asr-bench.mjs --diff <A.txt> <B.txt> --expect <期望词.json>
 */

import { existsSync, readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
const DEFAULT_GLOSSARY = path.join(ROOT, 'research', 'douyin', 'data', 'term-glossary.json');

/**
 * 把一个词编译成「整词边界」正则。
 *
 * 关键点：ASCII 词用前后不是字母数字下划线来卡边界，中日韩字符没有词边界，
 * 只能按字面匹配。混排的词（如 "Wall 的文档"）走字面匹配分支。
 *
 * @param {string} term
 * @returns {RegExp}
 */
export function termRegex(term) {
  const escaped = term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const asciiOnly = /^[\x20-\x7E]+$/.test(term);
  if (!asciiOnly) return new RegExp(escaped, 'gu');
  // ASCII：前后不许粘着别的字母数字。用 lookaround 而不是 \b，
  // 因为 \b 在 "Node.js" 里会在 N 前面也成立、在 ".js" 前后乱跳。
  return new RegExp(`(?<![A-Za-z0-9_])${escaped}(?![A-Za-z0-9_])`, 'gu');
}

/**
 * 判断一段文本里有没有这个词（整词，不误伤包含关系）。
 * @param {string} text
 * @param {string} term
 * @returns {number} 出现次数
 */
export function countTerm(text, term) {
  if (!text || !term) return 0;
  const re = termRegex(term);
  let n = 0;
  while (re.exec(text) !== null) n += 1; // eslint-disable-line no-unused-vars
  return n;
}

/**
 * 置信度排序。certain/high 默认参与替换；medium 会因为「原文真有这个词」误伤
 * （比如「全线通车」、「推进项目」、「cloud 是云」），默认不启用，要 --all 才放行。
 */
const CONFIDENCE_RANK = { certain: 3, high: 2, medium: 1, low: 0 };

/**
 * 应用词表：把听错的写法替换成正确写法。
 *
 * 顺序很要紧——长词先替。不然「知识户」被「知识」先吃掉半截，或者
 * 「Cloud Code」被更短的规则拆开。en 与 zh 各自按 from 长度降序。
 *
 * @param {string} text
 * @param {object} glossary term-glossary.json 的内容
 * @param {{minConfidence?: 'certain'|'high'|'medium'|'low'}} [opts]
 * @returns {{text: string, applied: Array<{from: string, to: string, count: number}>}}
 */
export function applyGlossary(text, glossary, opts = {}) {
  let out = text;
  const applied = [];
  const floor = CONFIDENCE_RANK[opts.minConfidence ?? 'high'] ?? 2;
  const rules = [...(glossary?.en ?? []), ...(glossary?.zh ?? [])]
    .filter((r) => {
      const rank = CONFIDENCE_RANK[r.confidence ?? 'high'];
      return (rank ?? 2) >= floor;
    })
    .filter((r) => String(r.from) !== String(r.to)) // 自己等于自己的规则是空转，跳过
    .sort((a, b) => String(b.from).length - String(a.from).length);
  for (const rule of rules) {
    const from = String(rule.from);
    if (!from) continue;
    const re = termRegex(from);
    // Person 这种大小写敏感：整词边界已经保证了，但还要防「小写 person 被误改」。
    // whisper 输出里产品名是大写的，所以只认大写开头。
    const guarded = /^[A-Z]/.test(from) ? new RegExp(re.source, 'gu') : re;
    const before = out;
    out = out.replace(guarded, rule.to);
    if (out !== before) {
      const count = countTerm(before, from);
      applied.push({ from, to: String(rule.to), count });
    }
  }
  return { text: out, applied };
}

/**
 * 判分：给定期望出现的词表，算命中率。
 *
 * 三个口径分开报，因为它们错的原因不一样：
 *   hit    期望词出现了几次（用整词边界，短词不许白捡长词的分）
 *   miss   期望词一次都没出现
 *   noise  不该出现却出现了（比如后处理没生效时残留的「Gate」）
 *
 * @param {string} text
 * @param {{must?: string[], forbidden?: string[]}} expect
 * @returns {{rate: number, total: number, hit: number, miss: string[], noise: string[], detail: Array<{term: string, count: number}>}}
 */
export function scoreTranscript(text, expect) {
  const must = expect?.must ?? [];
  const forbidden = expect?.forbidden ?? [];
  const detail = [];
  const miss = [];
  let hit = 0;
  for (const term of must) {
    const n = countTerm(text, term);
    detail.push({ term, count: n });
    if (n > 0) hit += 1;
    else miss.push(term);
  }
  const noise = forbidden.filter((t) => countTerm(text, t) > 0);
  const total = must.length;
  const rate = total === 0 ? 0 : Math.round((hit / total) * 1000) / 10;
  return { rate, total, hit, miss, noise, detail };
}

/**
 * 两张转写对比：谁在哪几个词上赢。
 * @param {string} a
 * @param {string} b
 * @param {{must?: string[], forbidden?: string[]}} expect
 */
export function diffTranscript(a, b, expect) {
  const sa = scoreTranscript(a, expect);
  const sb = scoreTranscript(b, expect);
  const rows = [];
  for (const term of expect?.must ?? []) {
    const ca = countTerm(a, term);
    const cb = countTerm(b, term);
    if (ca || cb) rows.push({ term, a: ca, b: cb, win: ca > cb ? 'A' : cb > ca ? 'B' : '=' });
  }
  return { a: sa, b: sb, rows };
}

// ─────────────────────────── 自检 ───────────────────────────

/**
 * 自检：把当初那三处误伤钉死成回归用例。
 * @returns {{pass: number, fail: number, cases: Array<{name: string, ok: boolean, note: string}>}}
 */
export function selfTest() {
  const cases = [];
  const ok = (name, cond, note = '') => cases.push({ name, ok: Boolean(cond), note });

  // 误伤一：短词被长词包含
  ok('Obsidi 不该命中只有 Obsidian 的文本', countTerm('我装了 Obsidian', 'Obsidi') === 0, `count=${countTerm('我装了 Obsidian', 'Obsidi')}`);
  ok('Obsidian 能命中自己', countTerm('我装了 Obsidian', 'Obsidian') === 1);

  // 误伤二：把「Markdown格式」当词
  ok('「Markdown 格式」能被 Markdown 判中', countTerm('这是 Markdown 格式', 'Markdown') === 1);
  ok('带空格的组合词不该被当成一个词', countTerm('这是 Markdown 格式', 'Markdown格式') === 0);

  // 误伤三：Nod 白捡 Node 的分，还把 Notes 判中
  ok('Nod 不该命中 Node.js', countTerm('装 Node.js 和 NPM', 'Nod') === 0);
  ok('Node 能命中 Node.js（整词边界的右侧是 . 不算字母）', countTerm('装 Node.js 和 NPM', 'Node') === 1);
  ok('Node 不该命中 Notes', countTerm('看 Notes 里的笔记', 'Node') === 0);

  // 词表替换：长的先替
  const g = {
    en: [
      { from: 'Cloud Code', to: 'Claude Code' },
      { from: 'Gate', to: 'Git' },
    ],
    zh: [{ from: '知识户', to: '知识库' }],
  };
  const r1 = applyGlossary('用 Cloud Code 和 Gate，还有知识户', g);
  ok('Cloud Code 整体替换成 Claude Code', r1.text.includes('Claude Code'), r1.text);
  ok('Gate 替换成 Git', r1.text.includes('Git'), r1.text);
  ok('知识户 替换成 知识库', r1.text.includes('知识库'), r1.text);
  ok('替换记录带次数', r1.applied.every((x) => x.count >= 1), JSON.stringify(r1.applied));

  // 大小写：小写 person 不许被改成 Python
  const g2 = { en: [{ from: 'Person', to: 'Python' }], zh: [] };
  ok('小写 person 不改', applyGlossary('a person walked', g2).text === 'a person walked');
  ok('大写 Person 改', applyGlossary('装 Person 环境', g2).text.includes('Python'));

  // 判分口径
  const s = scoreTranscript('Obsidian 和 Python 和 Node.js，没有 Gate', {
    must: ['Obsidian', 'Python', 'Node.js', 'Git'],
    forbidden: ['Gate'],
  });
  ok('判分：3 命中 1 未命中', s.hit === 3 && s.miss.length === 1 && s.miss[0] === 'Git', JSON.stringify(s.miss));
  ok('判分：噪点 Gate 被抓到', s.noise.length === 1 && s.noise[0] === 'Gate');
  ok('判分：比率 75%', s.rate === 75, `rate=${s.rate}`);

  const pass = cases.filter((c) => c.ok).length;
  return { pass, fail: cases.length - pass, cases };
}

// ─────────────────────────── CLI ───────────────────────────

function parseArgs(argv) {
  const out = { mode: '', files: [], out: '', expect: '', glossary: DEFAULT_GLOSSARY, json: false, all: false };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--self-test') out.mode = 'self';
    else if (a === '--apply') { out.mode = 'apply'; out.files.push(argv[++i]); }
    else if (a === '--score') { out.mode = 'score'; out.files.push(argv[++i]); }
    else if (a === '--diff') { out.mode = 'diff'; out.files.push(argv[++i], argv[++i]); }
    else if (a === '--out') out.out = argv[++i];
    else if (a === '--expect') out.expect = argv[++i];
    else if (a === '--glossary') out.glossary = argv[++i];
    else if (a === '--json') out.json = true;
    else if (a === '--all') out.all = true;
  }
  return out;
}

function readText(p) {
  return readFileSync(path.resolve(p), 'utf8');
}

function loadGlossary(p) {
  if (!existsSync(path.resolve(p))) {
    console.error(`[asr-bench] 词表不存在：${p}`);
    return { en: [], zh: [] };
  }
  return JSON.parse(readText(p));
}

function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.mode === 'self') {
    const r = selfTest();
    for (const c of r.cases) console.log(`${c.ok ? '✓' : '✗'} ${c.name}${c.ok ? '' : `  -> ${c.note}`}`);
    console.log(`\n自检：通过 ${r.pass} / 失败 ${r.fail}`);
    process.exit(r.fail === 0 ? 0 : 1);
  }

  if (args.mode === 'apply') {
    const g = loadGlossary(args.glossary);
    const r = applyGlossary(readText(args.files[0]), g, { minConfidence: args.all ? 'low' : 'high' });
    if (args.out) {
      mkdirSync(path.dirname(path.resolve(args.out)), { recursive: true });
      writeFileSync(path.resolve(args.out), r.text, 'utf8');
      console.log(`已写出 ${args.out}（替换 ${r.applied.length} 条规则）`);
      for (const a of r.applied) console.log(`  ${a.from} → ${a.to}  ×${a.count}`);
    } else {
      process.stdout.write(r.text);
    }
    return;
  }

  if (args.mode === 'score') {
    if (!args.expect) {
      console.error('[asr-bench] --score 需要 --expect <期望词.json>');
      process.exit(2);
    }
    const expect = JSON.parse(readText(args.expect));
    const s = scoreTranscript(readText(args.files[0]), expect);
    if (args.json) {
      console.log(JSON.stringify(s, null, 2));
    } else {
      console.log(`正确率 ${s.rate}%  （${s.hit}/${s.total}）`);
      if (s.miss.length) console.log(`未命中：${s.miss.join(' / ')}`);
      if (s.noise.length) console.log(`噪点：${s.noise.join(' / ')}`);
      for (const d of s.detail) console.log(`  ${d.count > 0 ? '✓' : '✗'} ${d.term}  ×${d.count}`);
    }
    process.exit(0);
  }

  if (args.mode === 'diff') {
    if (!args.expect) {
      console.error('[asr-bench] --diff 需要 --expect <期望词.json>');
      process.exit(2);
    }
    const expect = JSON.parse(readText(args.expect));
    const d = diffTranscript(readText(args.files[0]), readText(args.files[1]), expect);
    console.log(`A ${d.a.rate}%（${d.a.hit}/${d.a.total}）   B ${d.b.rate}%（${d.b.hit}/${d.b.total}）`);
    for (const r of d.rows) console.log(`  ${r.win === 'A' ? '←' : r.win === 'B' ? '→' : ' '} ${r.term}  A×${r.a}  B×${r.b}`);
    process.exit(0);
  }

  console.log(`asr-bench —— 转写后处理与判分

  node tools/asr-bench.mjs --self-test
  node tools/asr-bench.mjs --apply <转写.txt> [--out <处理后.txt>] [--all]
  node tools/asr-bench.mjs --score <转写.txt> --expect <期望词.json> [--json]
  node tools/asr-bench.mjs --diff <A.txt> <B.txt> --expect <期望词.json>

词表：${DEFAULT_GLOSSARY}`);
}

main();
