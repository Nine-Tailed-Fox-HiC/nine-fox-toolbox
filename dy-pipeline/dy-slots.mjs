#!/usr/bin/env node
// dy-slots —— 9 个派活槽位的占位表。
//
// 为什么要有它：要求是「发一条扔第一个，第一个在跑就扔第二个」，最多同时处理 9 条。
// DSH 的 subagent 是一次性的，跑完就没了，没法真的常驻 9 个。所以这里管的是
// 「同时最多 9 条在跑」这件事：派活前领一个空槽，跑完还回去。
//
// 用法：
//   node tools/dy-slots.mjs --next              领一个空槽，打印编号（1-9）；满了退出码 3
//   node tools/dy-slots.mjs --next --id <aweme> 领槽并直接绑定视频 id
//   node tools/dy-slots.mjs --done --id <aweme> 按视频 id 还槽（不知道槽号时用这个）
//   node tools/dy-slots.mjs --done --slot 3     按槽号还槽
//   node tools/dy-slots.mjs --list              看当前占用
//   node tools/dy-slots.mjs --list --json       机读
//
// 状态文件：runtime/dy-slots.json

import { readFileSync, writeFileSync, existsSync, mkdirSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const WS = join(HERE, '..');
const STATE = join(WS, 'runtime', 'dy-slots.json');
const SLOT_COUNT = 9;

function load() {
  if (!existsSync(STATE)) return { version: 1, slots: [] };
  try {
    const d = JSON.parse(readFileSync(STATE, 'utf8'));
    if (!Array.isArray(d.slots)) return { version: 1, slots: [] };
    return d;
  } catch {
    return { version: 1, slots: [] };
  }
}

function save(d) {
  mkdirSync(dirname(STATE), { recursive: true });
  writeFileSync(STATE, JSON.stringify(d, null, 2), 'utf8');
}

function nowIso() {
  return new Date().toISOString();
}

function parseArgs(argv) {
  const out = { next: false, done: false, list: false, json: false, slot: 0, id: '', stage: 'A' };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--next') out.next = true;
    else if (a === '--done') out.done = true;
    else if (a === '--list') out.list = true;
    else if (a === '--json') out.json = true;
    else if (a === '--slot') out.slot = Number(argv[++i]) || 0;
    else if (a === '--id') out.id = String(argv[++i] || '').trim();
    else if (a === '--stage') out.stage = String(argv[++i] || 'A').trim();
  }
  return out;
}

const args = parseArgs(process.argv.slice(2));
const state = load();

// 槽位号固定 1..9，空的用 null 占位
function normalize(slots) {
  const map = new Map();
  for (const s of slots) {
    if (s && Number.isInteger(s.slot) && s.slot >= 1 && s.slot <= SLOT_COUNT) map.set(s.slot, s);
  }
  return map;
}

if (args.list) {
  const map = normalize(state.slots);
  const rows = [];
  for (let i = 1; i <= SLOT_COUNT; i++) {
    const s = map.get(i);
    rows.push(s ? { slot: i, busy: true, ...s } : { slot: i, busy: false });
  }
  const busy = rows.filter((r) => r.busy).length;
  if (args.json) {
    console.log(JSON.stringify({ total: SLOT_COUNT, busy, free: SLOT_COUNT - busy, slots: rows }, null, 2));
  } else {
    console.log(`槽位 ${busy}/${SLOT_COUNT} 占用`);
    for (const r of rows) {
      if (r.busy) console.log(`  [${r.slot}] ${r.id || '(未绑定)'}  ${r.stage || 'A'}段  起于 ${r.startedAt}`);
      else console.log(`  [${r.slot}] 空闲`);
    }
  }
  process.exit(0);
}

if (args.next) {
  const map = normalize(state.slots);
  // 从 1 往 9 找第一个空的，天然就是轮转：前九条依次占 1..9
  let picked = 0;
  for (let i = 1; i <= SLOT_COUNT; i++) {
    if (!map.has(i)) {
      picked = i;
      break;
    }
  }
  if (!picked) {
    console.error(`SLOTS_FULL ${SLOT_COUNT} 个槽位都在跑，这条要排队`);
    process.exit(3);
  }
  const entry = { slot: picked, id: args.id, stage: args.stage, startedAt: nowIso() };
  map.set(picked, entry);
  state.slots = [...map.values()].sort((a, b) => a.slot - b.slot);
  save(state);
  if (args.json) console.log(JSON.stringify(entry));
  else console.log(picked);
  process.exit(0);
}

if (args.done) {
  const map = normalize(state.slots);
  let removed = null;
  if (args.slot) {
    removed = map.get(args.slot) || null;
    map.delete(args.slot);
  } else if (args.id) {
    for (const [k, v] of map) {
      if (v.id === args.id) {
        removed = v;
        map.delete(k);
        break;
      }
    }
  } else {
    console.error('--done 需要 --slot 或 --id');
    process.exit(1);
  }
  if (!removed) {
    console.error('没找到对应的占位记录');
    process.exit(4);
  }
  state.slots = [...map.values()].sort((a, b) => a.slot - b.slot);
  save(state);
  if (args.json) console.log(JSON.stringify(removed));
  else console.log(`已释放槽位 ${removed.slot}（${removed.id || '未绑定'}）`);
  process.exit(0);
}

console.log(`dy-slots：${SLOT_COUNT} 个槽位管事。用 --list / --next / --done 之一。`);
process.exit(0);
