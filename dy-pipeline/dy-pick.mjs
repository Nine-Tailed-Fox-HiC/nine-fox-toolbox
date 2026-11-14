#!/usr/bin/env node
// dy-pick —— 主线叫醒后只跑这一条命令，拿回「该派谁」的全部信息。
//
// 为什么要它：当初提的要求是「主窗口必须永远放空，随时能接新消息」。
// 原来主线一轮要跑 dy-inbox --peek、dy-chat、dy-slots --next、detail 拿标题，
// 四次 node 启动 + 一次网络请求，十几秒，这期间他再发一条就排队。
// 现在压成一条命令：读队列 → 跳过做完的 → 领槽 → 拼好任务书，一次吐出来。
// 主线拿到输出直接 subagent，不再自己查任何东西。
//
// 用法：
//   node tools/dy-pick.mjs --json     # 机读，给主线用
//   node tools/dy-pick.mjs            # 人读
//   node tools/dy-pick.mjs --reconcile # 只修槽位（notes 文件已存在就释放）
//
// 退出码：0 = 有活；2 = 队列空或全做完；3 = 槽位满

import { readFileSync, writeFileSync, existsSync, mkdirSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..');
const INBOX = join(ROOT, 'runtime', 'dy-inbox.json');
const SLOTS = join(ROOT, 'runtime', 'dy-slots.json');
const DISPATCH = join(HERE, 'dy-dispatch.md');
const NOTES_DIR = join(ROOT, 'research', 'douyin', 'notes');
const SLOT_COUNT = 9;

const args = { json: false, reconcile: false };
for (const a of process.argv.slice(2)) {
  if (a === '--json') args.json = true;
  else if (a === '--reconcile') args.reconcile = true;
}

function loadJson(p, fallback) {
  try { return JSON.parse(readFileSync(p, 'utf8')); } catch { return fallback; }
}

function loadSlots() {
  const s = loadJson(SLOTS, { version: 1, slots: [] });
  if (!Array.isArray(s.slots)) s.slots = [];
  return s;
}

function saveSlots(s) {
  mkdirSync(dirname(SLOTS), { recursive: true });
  writeFileSync(SLOTS, JSON.stringify(s, null, 2), 'utf8');
}

// 一条视频做完了没有，唯一权威判据是 notes 文件在不在。
// 槽位表是内存态，进程重启、被别人清、代理跑完没还槽，都会飘。
function isDone(awemeId) {
  return existsSync(join(NOTES_DIR, `${awemeId}.md`));
}

function reconcile(slots) {
  const freed = [];
  for (const s of [...slots.slots]) {
    if (isDone(s.id)) {
      slots.slots = slots.slots.filter((x) => x !== s);
      freed.push({ slot: s.slot, id: s.id, stage: s.stage });
    }
  }
  if (freed.length > 0) saveSlots(slots);
  return freed;
}

function pickSlot(slots) {
  const used = new Set(slots.slots.map((s) => s.slot));
  for (let n = 1; n <= SLOT_COUNT; n += 1) if (!used.has(n)) return n;
  return null;
}

// 从 dy-dispatch.md 里抠出 A 段任务书模板（第一个 ``` 围栏，且含 <AWEME_ID>）
function extractTemplate() {
  const md = readFileSync(DISPATCH, 'utf8');
  const blocks = md.match(/```[\s\S]*?```/g) ?? [];
  for (const b of blocks) {
    if (b.includes('<AWEME_ID>') && b.includes('<SLOT>')) {
      return b.replace(/^```[a-z]*\n?/i, '').replace(/\n?```$/, '');
    }
  }
  return null;
}

function main() {
  const slots = loadSlots();
  const freed = reconcile(slots);

  if (args.reconcile) {
    const msg = freed.length === 0 ? '槽位本来就准，无需修' : `释放了 ${freed.length} 个已完成的槽：${freed.map((f) => `${f.slot}(${f.id})`).join(', ')}`;
    if (args.json) console.log(JSON.stringify({ ok: true, freed, message: msg }, null, 2));
    else console.log(msg);
    return 0;
  }

  const inbox = loadJson(INBOX, { pending: [] });
  const pending = Array.isArray(inbox.pending) ? inbox.pending : [];
  // 已经派过在跑的，先排掉
  const running = new Set(slots.slots.map((s) => s.id));
  const todo = pending.filter((p) => p.awemeId && !isDone(p.awemeId) && !running.has(p.awemeId));

  if (todo.length === 0) {
    if (args.json) {
      console.log(JSON.stringify({
        ok: false, code: 'EMPTY',
        message: pending.length === 0 ? '队列空' : `${pending.length} 条全在做或已做完`,
        pending: pending.length, running: slots.slots.length, freed: freed.length,
      }, null, 2));
    } else {
      console.log(pending.length === 0 ? 'EMPTY 队列空' : `EMPTY ${pending.length} 条全在做或已做完`);
    }
    return 2;
  }

  const slot = pickSlot(slots);
  if (slot === null) {
    if (args.json) {
      console.log(JSON.stringify({ ok: false, code: 'SLOTS_FULL', message: `${SLOT_COUNT} 个槽全占满，留着排队`, running: slots.slots.length }, null, 2));
    } else {
      console.error(`SLOTS_FULL ${SLOT_COUNT} 个槽全占满，留着排队`);
    }
    return 3;
  }

  const task = todo[0];
  const template = extractTemplate();
  if (!template) {
    console.error('提取任务书模板失败：tools/dy-dispatch.md 里找不到同时含 <AWEME_ID> 和 <SLOT> 的代码块');
    return 1;
  }

  // 登记槽位
  slots.slots.push({ slot, id: task.awemeId, stage: 'A', startedAt: new Date().toISOString() });
  saveSlots(slots);

  const prompt = template.split('<AWEME_ID>').join(task.awemeId).split('<SLOT>').join(String(slot));

  const out = {
    ok: true,
    awemeId: task.awemeId,
    slot,
    author: task.author ?? '',
    title: (task.desc ?? '').slice(0, 60),
    stats: task.statistics ?? null,
    at: task.at ?? null,
    queueLeft: todo.length - 1,
    slotsUsed: slots.slots.length,
    freed: freed.length,
    prompt,
  };

  if (args.json) {
    console.log(JSON.stringify(out, null, 2));
  } else {
    console.log(`派活：${task.awemeId}  槽位 ${slot}  （队列还剩 ${todo.length - 1}）`);
    console.log(`作者：${task.author || '?'}   起：${task.at || '?'}`);
    console.log(prompt);
  }
  return 0;
}

process.exit(main());
