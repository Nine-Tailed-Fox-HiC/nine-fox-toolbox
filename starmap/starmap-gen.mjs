// starmap-gen.mjs — 读 fox-core 的 memory.jsonl，生成单文件只读星图
// 用法: node tools/starmap-gen.mjs [--out runtime/starmap.html]
// 原则：只读。不写记忆库，不改 fox-soul。
//
// v2 · 2026-11-14 · 对齐 CONTRACT-v2.md §8
//   ① 池从 row.pool 读，读不到按 kind 推导（§4 真值表）
//   ② 壳半径按各池真实条数开方分配（抄 ggxx001 layerRadii 的累积 sqrt）
//   ③ 边带 why，五类：取代关系 / 同标签 / 共同关键词 / 语义相近 / 同 kind
//   ④ 渲染四件套：空间哈希物理 · 光晕预算 60 · 视口剔除 · 自适应画质
//   ⑤ 节点半径随 hits: base * (1 + log2(1+hits) * 0.15)
//   ⑥ 只读；启动前请自己备份（本脚本一次都不 open 写句柄）

import { readFileSync, writeFileSync, existsSync, mkdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join, dirname } from 'node:path';

const args = process.argv.slice(2);
const argOf = (name, fallback) => {
  const i = args.indexOf(name);
  return i >= 0 && args[i + 1] ? args[i + 1] : fallback;
};

const HOME = process.env.USERPROFILE || homedir();
const MEM = join(HOME, '.dsh', 'fox-core', 'memory.jsonl');
const OUT = argOf('--out', 'runtime/starmap.html');

// ── ① 四档池：契约 §4 唯一真值表
const POOL_OF = {
  rule: 'anchor', identity: 'anchor',
  pitfall: 'experience', preference: 'experience',
  device: 'coord', tool: 'coord', project: 'coord', network: 'coord',
  fact: 'fragment',
};
// 由内到外。锚在最里，被其余三层包住。
const POOL_ORDER = ['anchor', 'experience', 'coord', 'fragment'];
const POOL_META = {
  anchor:     { label: '锚',   color: '#ffffff', desc: '永不衰减 · 全量注入' },
  experience: { label: '经验', color: '#f2b263', desc: '半衰期 180 天 · 预算内注入' },
  coord:      { label: '坐标', color: '#4fa3d1', desc: '半衰期 90 天 · 只给目录 key' },
  fragment:   { label: '碎片', color: '#5b6472', desc: '半衰期 30 天 · 只给 key' },
};

function poolOf(row) {
  const p = typeof row.pool === 'string' ? row.pool : '';
  if (Object.prototype.hasOwnProperty.call(POOL_META, p)) return p;
  return POOL_OF[row.kind] || 'fragment';
}

// ── 读库：同 key 取最新，只留 active。只读，不落盘。
function loadFacts(path) {
  if (!existsSync(path)) return { facts: [], bad: 0, totalLines: 0, uniq: 0 };
  const raw = readFileSync(path, 'utf8').split(/\r?\n/).filter(Boolean);
  const byKey = new Map();
  let bad = 0;
  for (const line of raw) {
    let o;
    try { o = JSON.parse(line); } catch { bad++; continue; }
    if (!o || typeof o.key !== 'string') { bad++; continue; }
    const prev = byKey.get(o.key);
    if (!prev || String(o.ts) > String(prev.ts)) byKey.set(o.key, o);
  }
  const facts = [...byKey.values()].filter((f) => f.status === 'active');
  return { facts, bad, totalLines: raw.length, uniq: byKey.size };
}

const { facts, bad, totalLines, uniq } = loadFacts(MEM);

// ── ② 壳半径按真实条数开方分配
//  抄 ggxx001 client.js:50-66 layerRadii()：累积 sqrt(条数占比) 决定该层在径向上占多宽，
//  条数多的池拿到更厚的环带。原版用 max(out, prev+0.10) 保序，这里把它显式化成
//  MIN_GAP + 剩余空间按 sqrt 权重分配 —— 保证四层永不重叠、永不越界，且总长正好落在 1.00。
const R_INNER = 0.30, R_OUTER = 1.00, MIN_GAP = 0.10;
function poolRadii(counts) {
  const n = POOL_ORDER.length;
  let tot = 0;
  for (const p of POOL_ORDER) tot += counts[p] || 0;
  tot = tot || 1;
  const w = POOL_ORDER.map((p) => Math.sqrt((counts[p] || 0) / tot));
  let sumW = 0;
  for (const v of w) sumW += v;
  sumW = sumW || 1;
  const avail = (R_OUTER - R_INNER) - MIN_GAP * n;   // 四层保底间隔之后剩下的径向空间
  const out = {};
  let r = R_INNER;
  POOL_ORDER.forEach((p, i) => {
    r += MIN_GAP + avail * (w[i] / sumW);
    out[p] = Math.round(r * 1000) / 1000;
  });
  return out;
}

// ── ③ 边：五类 why，同一对只留最具体的一条
const STOP2 = new Set(['的', '了', '是', '在', '和', '与', '有', '就', '不', '都', '而', '及', '或', '一个', '我们', '你们', '他们', '这个', '那个', '什么', '可以', '这个']);

function hasWordChar(s) {
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    if ((c >= 48 && c <= 57) || (c >= 97 && c <= 122) || (c >= 0x4e00 && c <= 0x9fff)) return true;
  }
  return false;
}

// 分词：ASCII 词 + 中文 2 字滑窗。
// 另出一份 strong：ASCII 词（≥3 字符，即真标识符/路径/版本号）+ 中文 3 字滑窗。
// 「共同关键词」要求 strong 至少命中 1 个 —— 否则「这条」「文件」这类 2 字碎词
// 会把 34 个节点织成一张网，why 也读不出信息（抄 C 的教训：别织成一张网）。
function tokenize(text) {
  const s = String(text || '').toLowerCase();
  const all = new Set();
  const strong = new Set();
  let buf = '';
  const flush = () => {
    if (buf.length >= 2 && hasWordChar(buf)) all.add(buf);
    if (buf.length >= 3 && hasWordChar(buf)) strong.add(buf);
    buf = '';
  };
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    if (c >= 0x4e00 && c <= 0x9fff) {
      let j = i, seg = '';
      while (j < s.length) {
        const cc = s.charCodeAt(j);
        if (cc >= 0x4e00 && cc <= 0x9fff) { seg += s[j]; j++; } else break;
      }
      for (let k = 0; k + 1 < seg.length; k++) {
        const w = seg.slice(k, k + 2);
        if (!STOP2.has(w)) all.add(w);
      }
      for (let k = 0; k + 2 < seg.length; k++) strong.add(seg.slice(k, k + 3));
      i = j - 1;
      continue;
    }
    const isWordChar = (c >= 48 && c <= 57) || (c >= 97 && c <= 122) || c === 95 || c === 45 || c === 46 || c === 47 || c === 58 || c === 92;
    if (isWordChar) buf += s[i];
    else flush();
  }
  flush();
  return { all, strong };
}

function charBigrams(text) {
  const s = String(text || '').replace(/[\s\u3000]+/g, '');
  const out = new Set();
  for (let i = 0; i + 1 < s.length; i++) out.add(s.slice(i, i + 2));
  return out;
}

function jaccard(a, b) {
  if (!a.size || !b.size) return 0;
  let inter = 0;
  const small = a.size <= b.size ? a : b;
  const big = a.size <= b.size ? b : a;
  for (const v of small) if (big.has(v)) inter++;
  return inter / (a.size + b.size - inter);
}

// 优先级：取代关系 > 同标签 > 共同关键词 > 语义相近 > 同 kind
// （语义相近在任务书给的四类里没排位，插在共同关键词之后 —— 它比「同类」强、比「词面命中」弱）
const WHY_RANK = { supersede: 5, tag: 4, kw: 3, sem: 2, kind: 1 };
const DEG_CAP = 3;          // 每节点度数硬上界，抄 hanhan：保证联想不发散
const SEM_MIN = 0.12;       // Jaccard 门槛，按真实数据校准：本库 p95=0.088、最高 0.199
const KW_MIN = 2;           // 共同关键词至少 2 个

function buildEdges(list) {
  const n = list.length;
  const tok = list.map((f) => tokenize(f.key + ' ' + f.value));
  const big = list.map((f) => charBigrams(f.key + ' ' + f.value));
  const tagSets = list.map((f) => new Set((f.tags || []).map(String)));
  const byId = new Map(list.map((f) => [f.id, f]));
  const cand = [];

  for (let i = 0; i < n; i++) {
    for (let j = i + 1; j < n; j++) {
      const A = list[i], B = list[j];
      let best = null;
      const put = (t, why, score) => {
        const r = WHY_RANK[t];
        if (!best || r > best.rank || (r === best.rank && score > best.score)) best = { t, why, rank: r, score };
      };

      // 取代关系：A 被 B 取代，或反过来。虚线。
      if (A.supersededBy && A.supersededBy === B.id) put('supersede', '取代：' + A.id + ' → ' + B.id, 1);
      if (B.supersededBy && B.supersededBy === A.id) put('supersede', '取代：' + B.id + ' → ' + A.id, 1);

      // 同标签
      const sharedTags = [];
      for (const t of tagSets[i]) if (tagSets[j].has(t)) sharedTags.push(t);
      if (sharedTags.length) {
        put('tag', '共同标签：' + sharedTags.slice(0, 3).join('、'), sharedTags.length);
      }

      // 共同关键词（≥2 个词，且其中至少 1 个 strong 词 —— 真标识符或中文 3 字片段）
      const sharedKw = [];
      const sharedStrong = [];
      for (const w of tok[i].all) {
        if (!tok[j].all.has(w)) continue;
        sharedKw.push(w);
        if (tok[i].strong.has(w) && tok[j].strong.has(w)) sharedStrong.push(w);
      }
      if (sharedKw.length >= KW_MIN && sharedStrong.length >= 1) {
        // 只显示 strong 词：中文 2 字滑窗（「浏览」「览器」）拼进去读不出信息，
        // 去重 + 长度降序，末尾给总词数保住广度信息。
        const shown = Array.from(new Set(sharedStrong)).sort((a, b) => b.length - a.length).slice(0, 3);
        put('kw', '共同关键词：' + shown.join('、') + '（共 ' + sharedKw.length + ' 词）', sharedKw.length + sharedStrong.length * 2);
      }

      // 语义相近（字符二元组 Jaccard）
      const jac = jaccard(big[i], big[j]);
      if (jac >= SEM_MIN) {
        put('sem', '语义相近 ' + Math.round(jac * 100) + '%', jac);
      }

      // 同 kind（最弱，兜结构）
      if (A.kind === B.kind) put('kind', '同属 ' + A.kind, 1);

      if (best) cand.push({ a: A.id, b: B.id, t: best.t, why: best.why, rank: best.rank, score: best.score });
    }
  }

  cand.sort((x, y) => (y.rank - x.rank) || (y.score - x.score) || String(x.a).localeCompare(String(y.a)));

  const edges = [];
  const seen = new Set();
  const deg = new Map();
  for (const c of cand) {
    if (!byId.has(c.a) || !byId.has(c.b)) continue;
    const key = c.a < c.b ? c.a + '|' + c.b : c.b + '|' + c.a;
    if (seen.has(key)) continue;
    if ((deg.get(c.a) || 0) >= DEG_CAP || (deg.get(c.b) || 0) >= DEG_CAP) continue;
    seen.add(key);
    deg.set(c.a, (deg.get(c.a) || 0) + 1);
    deg.set(c.b, (deg.get(c.b) || 0) + 1);
    edges.push({ a: c.a, b: c.b, t: c.t, why: c.why, dash: c.t === 'supersede' });
  }
  return edges;
}

const edges = buildEdges(facts);

// ── 节点：按池分组，斐波那契球面撒点后乘该池壳半径
const groups = { anchor: [], experience: [], coord: [], fragment: [] };
for (const f of facts) groups[poolOf(f)].push(f);
const counts = {};
for (const p of POOL_ORDER) counts[p] = groups[p].length;
const radii = poolRadii(counts);

function spherePoint(i, n) {
  const y = n === 1 ? 0 : 1 - (i / (n - 1)) * 2;
  const r = Math.sqrt(Math.max(0, 1 - y * y));
  const phi = i * 2.399963229728653;
  return [Math.cos(phi) * r, y, Math.sin(phi) * r];
}

const nodes = [];
for (const pool of POOL_ORDER) {
  const meta = POOL_META[pool];
  const list = groups[pool];
  const R = radii[pool];
  list.forEach((f, i) => {
    const [x, y, z] = spherePoint(i, list.length);
    const hits = Number.isFinite(f.hits) ? f.hits : 0;
    nodes.push({
      id: f.id,
      key: f.key,
      kind: f.kind,
      value: String(f.value || ''),
      tags: f.tags || [],
      pool,
      poolLabel: meta.label,
      hits,
      trust: typeof f.trust === 'string' ? f.trust : 'candidate',
      evidence: String(f.evidence || ''),
      supersededBy: f.supersededBy || null,
      len: String(f.value || '').length,
      ts: f.ts,
      x0: x * R, y0: y * R, z0: z * R,
      x: x * R, y: y * R, z: z * R,
      color: meta.color,
    });
  });
}

// 统计
const byWhy = {};
for (const e of edges) byWhy[e.t] = (byWhy[e.t] || 0) + 1;
const degMap = new Map();
for (const e of edges) {
  degMap.set(e.a, (degMap.get(e.a) || 0) + 1);
  degMap.set(e.b, (degMap.get(e.b) || 0) + 1);
}
let maxDeg = 0, maxDegId = null;
for (const [id, d] of degMap) if (d > maxDeg) { maxDeg = d; maxDegId = id; }
const isolated = nodes.filter((nd) => !degMap.has(nd.id)).length;
const hitsTotal = nodes.reduce((s, nd) => s + nd.hits, 0);

const payload = {
  generatedAt: new Date().toISOString(),
  source: MEM,
  totalLines,
  uniqKeys: uniq,
  active: facts.length,
  badLines: bad,
  nodes,
  edges,
  poolMeta: POOL_META,
  poolOrder: POOL_ORDER,
  radii,                       // 按条数开方分配的四层半径（0.30..1.00 归一）
  stats: { byPool: counts, byWhy, maxDeg, maxDegId, isolated, hitsTotal },
};

// JSON 内联到 <script> 前把 < 转义，免得 value 里出现 </script> 提前截断
const DATA_JSON = JSON.stringify(payload).replace(/</g, '\\u003c');

// ── HTML：Canvas 2D 手写 3D 投影，零依赖
// 第一行是保密声明，别删：这份 HTML 内嵌整个记忆库的 key 与 value，
// 发出去等于把记忆库交出去。任何重新生成都会带上它。
const html = `<!doctype html>
<!-- 内含记忆库全文（key + value）。只在本机 runtime/ 下看，不要发给任何人、不要上传、不要贴进任何对话。 -->
<meta charset="utf-8">
<title>记忆星图 · 只读</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body { margin:0; background:#07090e; color:#cfd6e4; font:13px/1.6 "Segoe UI",system-ui,sans-serif; overflow:hidden; }
  #cv { display:block; width:100vw; height:100vh; cursor:grab; }
  #cv:active { cursor:grabbing; }
  #hud { position:fixed; top:18px; left:20px; pointer-events:none; }
  #hud h1 { margin:0 0 4px; font-size:15px; font-weight:600; color:#e8eaf0; letter-spacing:.5px; }
  #hud .sub { font-size:11px; color:#6b7280; }
  #hud .perf { font-size:10px; color:#3f4756; margin-top:2px; font-variant-numeric:tabular-nums; }
  #legend { position:fixed; bottom:20px; left:20px; display:flex; gap:18px; font-size:11px; }
  #legend div { display:flex; align-items:center; gap:6px; }
  #legend i { width:8px; height:8px; border-radius:50%; display:inline-block; }
  #legend small { color:#4b5563; }
  #panel { position:fixed; top:18px; right:20px; width:330px; max-height:calc(100vh - 36px); overflow:auto;
           background:#0d1117; border:1px solid #1f2937; border-radius:8px; padding:14px; display:none; }
  #panel.on { display:block; }
  #panel .k { font-size:12px; color:#6b7280; margin-bottom:2px; }
  #panel .v { font-size:13px; color:#e8eaf0; font-weight:600; margin-bottom:10px; word-break:break-all; }
  #panel pre { margin:0; white-space:pre-wrap; word-break:break-word; font:12px/1.7 inherit; color:#9ca3af; }
  #panel .meta { font-size:11px; color:#6b7280; margin-top:10px; border-top:1px solid #1f2937; padding-top:8px; }
  #tip { position:fixed; pointer-events:none; background:#111827; border:1px solid #374151; border-radius:5px;
         padding:4px 8px; font-size:11px; color:#e5e7eb; display:none; white-space:nowrap; z-index:10; max-width:420px; }
  #tip .why { color:#f2b263; }
</style>
<canvas id="cv"></canvas>
<div id="hud">
  <h1>记忆星图</h1>
  <div class="sub" id="sub"></div>
  <div class="perf" id="perf"></div>
</div>
<div id="legend"></div>
<div id="panel">
  <div class="k">key</div><div class="v" id="p-key"></div>
  <div class="k">kind · 池</div><div class="v" id="p-kind"></div>
  <div class="k">正文（<span id="p-len"></span> 字）</div><pre id="p-val"></pre>
  <div class="meta" id="p-meta"></div>
</div>
<div id="tip"></div>
<script>
const DATA = ${DATA_JSON};

const cv = document.getElementById('cv');
const ctx = cv.getContext('2d');
const tip = document.getElementById('tip');
const panel = document.getElementById('panel');

// ── 光晕预算：60，超出的节点退化成批量 fillRect 平涂（抄 instant-beep spriteBudget）
//    ?glow=N 可覆盖，用来验证退化路径真的跑得到。
const QS = new URLSearchParams(location.search);
const GLOW_BUDGET = QS.has('glow') ? Math.max(0, Number(QS.get('glow')) || 0) : 60;
const FORCE_Q = QS.has('q') ? Math.max(0, Math.min(2, Number(QS.get('q')) || 0)) : -1;
const R_CUT_PX = 250;          // 超过这个屏幕距离不吸引（世界单位换算见 physCell）

let W = 0, H = 0, DPR = 1, physicsDirty = true;
function resize() {
  DPR = Math.min(window.devicePixelRatio || 1, 2);
  W = cv.clientWidth; H = cv.clientHeight;
  cv.width = W * DPR; cv.height = H * DPR;
  ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
  physicsDirty = true;
}
window.addEventListener('resize', resize); resize();

// ── 镜头状态
let rotY = 0.6, rotX = -0.35, dragging = false, lastX = 0, lastY = 0;
let hovered = null, hoveredEdge = null, autoSpin = true;

// ── ④-1 空间哈希物理（一次性离屏松弛，运行时不再算力）
//   cell 由屏幕短边换算：世界半径 1.0 映射到 min(W,H)*0.46 px，
//   截断半径 250px → cell = 250 / baseScale 世界单位；27 邻格刚好覆盖 3*cell ≥ 2*截断。
// 世界坐标 → 像素：最外圈 r=1.00 落在屏幕短边的 46%，四层环能撑开又不贴边。
// 0.46 时 cut ≈0.54 世界单位，刚好覆盖球壳上相邻节点间距的量级 —— 太小物理就不起效。
// 物理只认世界坐标，不吃 zoom —— 缩放纯视觉，不会引起重排。
let zoom = QS.has('zoom') ? Math.max(0.55, Math.min(2.6, Number(QS.get('zoom')) || 1)) : 1;
function baseScale() { return Math.min(W, H) * 0.46; }
function worldScale() { return baseScale() * zoom; }
function physCell() { return Math.max(0.05, R_CUT_PX / baseScale()); }
function cellKey(ix, iy, iz) { return (ix + 512) * 1048576 + (iy + 512) * 1024 + (iz + 512); }

function buildHash(nodes, cell) {
  const buckets = new Map();
  for (let k = 0; k < nodes.length; k++) {
    const n = nodes[k];
    const key = cellKey(Math.floor(n.x / cell), Math.floor(n.y / cell), Math.floor(n.z / cell));
    let arr = buckets.get(key);
    if (!arr) { arr = []; buckets.set(key, arr); }
    arr.push(k);
  }
  return buckets;
}

// 物理统计（只给 HUD 看，证明「27 邻格 + 250 截断」真的在跑，不是摆设）
let physCells = 0, physPairs = 0;

function relaxAll() {
  const nodes = DATA.nodes;
  if (nodes.length < 3) return;  const cell = physCell();
  const cut = R_CUT_PX / baseScale();           // 世界单位下的截断半径（不吃 zoom）
  const cut2 = cut * cut;
  const linked = new Set();
  for (const e of DATA.edges) linked.add(e.a + '|' + e.b);
  const idx = new Map();
  for (let k = 0; k < nodes.length; k++) idx.set(nodes[k].id, k);
  const R = new Map();
  for (let k = 0; k < nodes.length; k++) {
    const n = nodes[k];
    R.set(k, Math.hypot(n.x0, n.y0, n.z0) || 1);
  }

  let pairs = 0;
  for (let it = 0; it < 28; it++) {
    const buckets = buildHash(nodes, cell);
    if (it === 27) { physCells = buckets.size; pairs = 0; }
    const dx = new Float64Array(nodes.length), dy = new Float64Array(nodes.length), dz = new Float64Array(nodes.length);
    for (let k = 0; k < nodes.length; k++) {
      const a = nodes[k];
      const cx = Math.floor(a.x / cell), cy = Math.floor(a.y / cell), cz = Math.floor(a.z / cell);
      for (let ox = -1; ox <= 1; ox++) for (let oy = -1; oy <= 1; oy++) for (let oz = -1; oz <= 1; oz++) {
        const arr = buckets.get(cellKey(cx + ox, cy + oy, cz + oz));
        if (!arr) continue;
        for (let t = 0; t < arr.length; t++) {
          const j = arr[t];
          if (j <= k) continue;                                  // 每对只算一次，双方对称施加
          const b = nodes[j];
          const ex = a.x - b.x, ey = a.y - b.y, ez = a.z - b.z;
          const d2 = ex * ex + ey * ey + ez * ez;
          if (d2 < 1e-9 || d2 > cut2) continue;
          const d = Math.sqrt(d2);
          let mag = 0.0009 / d2;                                  // 排斥：同壳上互相推开
          const ka = a.id, kb = b.id;
          const lk = ka < kb ? ka + '|' + kb : kb + '|' + ka;
          if (linked.has(lk)) mag -= 0.55 * Math.max(0, d - 0.10) / d;   // 有边则拉近
          const ux = ex / d, uy = ey / d, uz = ez / d;
          if (it === 27) pairs += 1;
          dx[k] += ux * mag; dy[k] += uy * mag; dz[k] += uz * mag;
          dx[j] -= ux * mag; dy[j] -= uy * mag; dz[j] -= uz * mag;
        }
      }
    }
    for (let k = 0; k < nodes.length; k++) {
      const n = nodes[k];
      n.x += dx[k] * 0.5; n.y += dy[k] * 0.5; n.z += dz[k] * 0.5;
      // 锁回所属层的球壳：物理只让节点在壳上滑动，不让它穿层
      const r = Math.hypot(n.x, n.y, n.z) || 1;
      const target = R.get(k);
      n.x = n.x / r * target; n.y = n.y / r * target; n.z = n.z / r * target;
    }
  }
  physPairs = pairs;
}

function restoreHome() {
  for (const n of DATA.nodes) { n.x = n.x0; n.y = n.y0; n.z = n.z0; }
}

// ── 投影
let proj = new Map();
function project() {
  const cx = Math.cos(rotY), sx = Math.sin(rotY);
  const cy = Math.cos(rotX), sy = Math.sin(rotX);
  const scale = worldScale();
  const out = new Map();
  for (const n of DATA.nodes) {
    let x = n.x * cx - n.z * sx;
    let z = n.x * sx + n.z * cx;
    let y = n.y * cy - z * sy;
    z = n.y * sy + z * cy;
    const persp = 2.6 / (2.6 + z);
    out.set(n.id, { sx: W / 2 + x * scale * persp, sy: H / 2 + y * scale * persp, z, persp });
  }
  proj = out;
}

function pickNode(mx, my) {
  let best = null, bestD = 14 * 14;
  for (const n of DATA.nodes) {
    const p = proj.get(n.id);
    if (!p) continue;
    const dx = p.sx - mx, dy = p.sy - my, d = dx * dx + dy * dy;
    if (d < bestD) { bestD = d; best = n; }
  }
  return best;
}

function segDist2(px, py, x1, y1, x2, y2) {
  const vx = x2 - x1, vy = y2 - y1;
  const len2 = vx * vx + vy * vy || 1;
  let t = ((px - x1) * vx + (py - y1) * vy) / len2;
  t = Math.max(0, Math.min(1, t));
  const dx = px - (x1 + t * vx), dy = py - (y1 + t * vy);
  return dx * dx + dy * dy;
}

function pickEdge(mx, my) {
  let best = null, bestD = 36;
  for (const e of DATA.edges) {
    const a = proj.get(e.a), b = proj.get(e.b);
    if (!a || !b) continue;
    const d = segDist2(mx, my, a.sx, a.sy, b.sx, b.sy);
    if (d < bestD) { bestD = d; best = e; }
  }
  return best;
}

// ── 交互
cv.addEventListener('pointerdown', (e) => { dragging = true; autoSpin = false; lastX = e.clientX; lastY = e.clientY; cv.setPointerCapture(e.pointerId); });
cv.addEventListener('pointerup', () => { dragging = false; });
// 滚轮缩放：纯视觉层，不动世界坐标也不触发物理重排
cv.addEventListener('wheel', (e) => {
  e.preventDefault();
  zoom = Math.max(0.55, Math.min(2.6, zoom * (1 - Math.sign(e.deltaY) * 0.12)));
}, { passive: false });
cv.addEventListener('pointermove', (e) => {
  if (dragging) {
    rotY += (e.clientX - lastX) * 0.006;
    rotX += (e.clientY - lastY) * 0.006;
    rotX = Math.max(-1.4, Math.min(1.4, rotX));
    lastX = e.clientX; lastY = e.clientY;
    return;
  }
  hovered = pickNode(e.clientX, e.clientY);
  hoveredEdge = hovered ? null : pickEdge(e.clientX, e.clientY);
  if (hovered) {
    tip.style.display = 'block';
    tip.style.left = (e.clientX + 12) + 'px';
    tip.style.top = (e.clientY + 12) + 'px';
    tip.textContent = hovered.key.length > 34 ? hovered.key.slice(0, 34) + '…' : hovered.key;
    cv.style.cursor = 'pointer';
  } else if (hoveredEdge) {
    tip.style.display = 'block';
    tip.style.left = (e.clientX + 12) + 'px';
    tip.style.top = (e.clientY + 12) + 'px';
    tip.innerHTML = '<span class="why">' + hoveredEdge.why + '</span>';
    cv.style.cursor = 'help';
  } else {
    tip.style.display = 'none';
    cv.style.cursor = 'grab';
  }
});
cv.addEventListener('click', (e) => {
  const n = pickNode(e.clientX, e.clientY);
  if (!n) return;
  panel.classList.add('on');
  document.getElementById('p-key').textContent = n.key;
  document.getElementById('p-kind').textContent = n.kind + ' · ' + n.poolLabel;
  document.getElementById('p-len').textContent = n.len;
  document.getElementById('p-val').textContent = n.value;
  const extra = [];
  extra.push('hits ' + n.hits + ' · trust ' + n.trust);
  extra.push('半径 ' + DATA.radii[n.pool].toFixed(3) + '（按条数开方）');
  if (n.supersededBy) extra.push('已被 ' + n.supersededBy + ' 取代');
  if (n.evidence) extra.push('证据：' + n.evidence.slice(0, 120));
  document.getElementById('p-meta').textContent = extra.join(' · ');
});

// ── ④-4 自适应画质：24 帧滑窗，均值 > 26ms 降档（关光晕 → 关标签 → 关边），< 15ms 升档
let quality = FORCE_Q >= 0 ? FORCE_Q : 2, frameSamples = [], lastT = 0, settling = 8;
let meanMs = 0, fps = 0, dropped = 0;
function adapt(now) {
  if (FORCE_Q >= 0) return;          // ?q=N 锁死画质档，用来验证三连退化
  if (lastT > 0) {
    const dt = now - lastT;
    if (dt > 0 && dt < 500) frameSamples.push(dt);
  }
  lastT = now;
  if (frameSamples.length < 24) return;
  let sum = 0;
  for (const v of frameSamples) sum += v;
  const mean = sum / frameSamples.length;
  frameSamples.length = 0;
  if (settling > 0) { settling -= 1; return; }
  meanMs = mean; fps = Math.round(1000 / mean);
  if (mean > 26 && quality > 0) { quality -= 1; dropped += 1; }
  else if (mean < 15 && quality < 2) { quality += 1; }
}

// ── 绘制
let glowUsed = 0, culled = 0, drawn = 0, flatTotal = 0;

function draw(now) {
  adapt(now);
  if (physicsDirty) { restoreHome(); relaxAll(); physicsDirty = false; }

  ctx.clearRect(0, 0, W, H);
  project();
  const scale = worldScale();
  glowUsed = 0; culled = 0; drawn = 0; flatTotal = 0;

  // 层壳参考线：半径来自 poolRadii，四层按条数开方分开
  ctx.lineWidth = 1;
  for (const pool of DATA.poolOrder) {
    const r = DATA.radii[pool] * scale;
    ctx.strokeStyle = DATA.stats.byPool[pool] > 0 ? 'rgba(255,255,255,0.045)' : 'rgba(255,255,255,0.015)';
    ctx.beginPath(); ctx.arc(W / 2, H / 2, r, 0, Math.PI * 2); ctx.stroke();
  }

  // 边（quality 0 直接不画）
  if (quality > 0) {
    for (const e of DATA.edges) {
      const a = proj.get(e.a), b = proj.get(e.b);
      if (!a || !b) continue;
      const hot = (hovered && (hovered.id === e.a || hovered.id === e.b)) || hoveredEdge === e;
      const alpha = hot ? 0.6 : (0.09 * ((a.persp + b.persp) / 2));
      ctx.setLineDash(e.dash ? [3, 3] : []);
      ctx.strokeStyle = hot ? 'rgba(242,178,99,0.70)' : (e.dash ? 'rgba(242,120,120,' + (hot ? 0.7 : alpha) + ')' : 'rgba(120,150,200,' + alpha + ')');
      ctx.lineWidth = hot ? 1.3 : 0.6;
      ctx.beginPath(); ctx.moveTo(a.sx, a.sy); ctx.lineTo(b.sx, b.sy); ctx.stroke();
    }
    ctx.setLineDash([]);
  }

  // 节点：远到近。光晕预算按 hits 从重到轻花（抄 spriteRank）
  const sorted = [...DATA.nodes].sort((p, q) => (proj.get(q.id).z) - (proj.get(p.id).z));
  const rank = [...DATA.nodes].sort((p, q) => q.hits - p.hits || q.len - p.len);
  const rankOf = new Map();
  rank.forEach((n, i) => rankOf.set(n.id, i));

  const placed = [];
  const dots = new Map();     // 超预算节点：按颜色归批，一次 flush

  for (const n of sorted) {
    const p = proj.get(n.id);
    if (!p) continue;

    // ④-3 视口剔除：投影后落在屏幕外 ±30px 直接跳
    if (p.sx < -30 || p.sx > W + 30 || p.sy < -30 || p.sy > H + 30) { culled += 1; continue; }
    drawn += 1;

    // ⑤ 半径随 hits：base * (1 + log2(1+hits) * 0.15)
    const base = 2.8 + p.persp * 1.8;
    const hitMul = 1 + Math.log2(1 + (n.hits || 0)) * 0.15;
    const isHot = hovered && hovered.id === n.id;
    const r = base * hitMul * (isHot ? 2.1 : 1);

    const budget = quality >= 2 ? GLOW_BUDGET : 0;      // 降一档就关光晕
    if (rankOf.get(n.id) < budget) {
      const g = ctx.createRadialGradient(p.sx, p.sy, 0, p.sx, p.sy, r * 4.5);
      g.addColorStop(0, n.color + (isHot ? 'cc' : '55'));
      g.addColorStop(1, n.color + '00');
      ctx.fillStyle = g;
      ctx.beginPath(); ctx.arc(p.sx, p.sy, r * 4.5, 0, Math.PI * 2); ctx.fill();
      glowUsed += 1;
      ctx.globalAlpha = Math.max(0.25, Math.min(1, p.persp * 0.9));
      ctx.fillStyle = n.color;
      ctx.beginPath(); ctx.arc(p.sx, p.sy, r, 0, Math.PI * 2); ctx.fill();
      ctx.globalAlpha = 1;
    } else {
      // 超预算：退化成一个矩形，攒进批里最后一次性 fillRect
      let arr = dots.get(n.color);
      if (!arr) { arr = []; dots.set(n.color, arr); }
      arr.push(p.sx, p.sy, Math.max(1.2, r));
      flatTotal += 1;
    }

    // 标签（quality 1 以下关；锚层最多 9 个，带碰撞盒）
    if (quality >= 2) {
      const wantLabel = isHot || (p.persp > 0.90 && placed.length < 14);
      if (wantLabel) {
        const slash = n.key.indexOf('/');
        const rawLabel = slash >= 0 ? n.key.slice(slash + 1) : n.key;
        const txt = rawLabel.length > 18 ? rawLabel.slice(0, 18) + '…' : rawLabel;
        ctx.font = '10px "Segoe UI",system-ui,sans-serif';
        const tw = ctx.measureText(txt).width;
        const lx = p.sx + r + 5, ly = p.sy + 3.5;
        const box = { x: lx - 2, y: ly - 10, w: tw + 4, h: 13 };
        const clash = placed.some((b) => !(box.x > b.x + b.w || box.x + box.w < b.x || box.y > b.y + b.h || box.y + box.h < b.y));
        if (!clash || isHot) {
          placed.push(box);
          ctx.fillStyle = isHot ? 'rgba(255,255,255,0.95)' : 'rgba(232,234,240,0.55)';
          ctx.fillText(txt, lx, ly);
        }
      }
    }
  }

  // 批量平涂
  if (dots.size) {
    ctx.globalAlpha = 0.55;
    for (const [color, flat] of dots) {
      ctx.fillStyle = color;
      for (let i = 0; i < flat.length; i += 3) {
        ctx.fillRect(flat[i] - flat[i + 2], flat[i + 1] - flat[i + 2], flat[i + 2] * 2, flat[i + 2] * 2);
      }
    }
    ctx.globalAlpha = 1;
  }

  if (autoSpin) rotY += 0.0016;

  document.getElementById('perf').textContent =
    'q' + quality + ' · ' + (fps > 0 ? fps + 'fps' : '—') + ' · 光晕 ' + glowUsed + '/' + budgetShown() +
    ' · 绘制 ' + drawn + ' 剔除 ' + culled + ' · 平涂 ' + flatTotal + ' · ' + zoom.toFixed(2) + 'x' +
    ' · 格 ' + physCells + '/对 ' + physPairs;
  requestAnimationFrame(draw);
}

function budgetShown() { return quality >= 2 ? GLOW_BUDGET : 0; }

// ── HUD / 图例
const counts = {};
for (const n of DATA.nodes) counts[n.pool] = (counts[n.pool] || 0) + 1;
document.getElementById('sub').textContent =
  'active ' + DATA.active + ' 条 · 边 ' + DATA.edges.length + ' 条 · 总行 ' + DATA.totalLines + ' · 只读（改记忆请用 mem_write）';
document.getElementById('legend').innerHTML = DATA.poolOrder.map((id) => {
  const m = DATA.poolMeta[id];
  return '<div><i style="background:' + m.color + '"></i>' + m.label +
    ' <small>' + (counts[id] || 0) + ' 条 · r=' + DATA.radii[id].toFixed(3) + '</small></div>';
}).join('');

requestAnimationFrame(draw);
</script>
`;

mkdirSync(dirname(OUT), { recursive: true });
writeFileSync(OUT, html, 'utf8');

console.log('星图已生成：' + OUT);
console.log('active ' + facts.length + ' 条 · 边 ' + edges.length + ' 条 · 坏行 ' + bad + ' · 总行 ' + totalLines + ' · 唯一 key ' + uniq);
console.log('层半径（按条数开方）：' + POOL_ORDER.map((p) => p + ' ' + radii[p]).join(' / '));
for (const p of POOL_ORDER) console.log('  ' + POOL_META[p].label + '(' + p + ') ' + counts[p] + ' 条 · r=' + radii[p]);
console.log('边分类：' + JSON.stringify(byWhy));
console.log('最大度数 ' + maxDeg + (maxDegId ? '（' + maxDegId + '）' : '') + ' · 孤立节点 ' + isolated + ' · hits 合计 ' + hitsTotal);
