#!/usr/bin/env node
// 把叫醒目标钉死在某一个会话上。
//
// 为什么需要这个：DSH 里同时开着好几个窗口（这个抖音接收窗口、PS 那个项目窗口、
// 还有一堆历史会话），它们的 cwd 全都是 default-workspace，title 全是「(无标题)」，
// 光看 session/list 分不出谁是谁。dy-wake 原来按「主会话 + running」挑，谁的 running
// 标记靠前就投给谁 —— 结果 19:24 那条私信投到了 PS 窗口里。
//
// 所以改成显式钉：这个窗口第一次跑 `dy-pin --here`，把自己的 DSH_SESSION_ID 写进
// runtime/dy-target.json，之后 dy-wake 只投这一个。人换了窗口就再跑一次 --here。
//
//   node tools/dy-pin.mjs --here    把这个窗口钉成叫醒目标（读 DSH_SESSION_ID）
//   node tools/dy-pin.mjs --set <sessionId>
//   node tools/dy-pin.mjs --show    现在钉的是谁、还在不在
//   node tools/dy-pin.mjs --clear   清掉，退回自动挑

import { readFileSync, writeFileSync, existsSync, mkdirSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..');
const TARGET_FILE = join(ROOT, 'runtime', 'dy-target.json');

function readTarget() {
  if (!existsSync(TARGET_FILE)) return null;
  try {
    return JSON.parse(readFileSync(TARGET_FILE, 'utf8'));
  } catch {
    return null;
  }
}

function writeTarget(obj) {
  mkdirSync(dirname(TARGET_FILE), { recursive: true });
  writeFileSync(TARGET_FILE, JSON.stringify(obj, null, 2), 'utf8');
}

async function listSessions() {
  // 借 dy-wake 的认证与端口探测，别在这里重写一遍 cookie 签名
  const { spawnSync } = await import('node:child_process');
  const r = spawnSync(process.execPath, [join(HERE, 'dy-wake.mjs'), '--list', '--json'], {
    cwd: ROOT,
    encoding: 'utf8',
    maxBuffer: 64 * 1024 * 1024,
    windowsHide: true,
  });
  if (r.status !== 0) return { ok: false, err: (r.stderr || r.stdout || '').trim().split('\n').pop() };
  try {
    return { ok: true, items: JSON.parse(r.stdout) };
  } catch (e) {
    return { ok: false, err: 'dy-wake --list 输出不是 JSON：' + e.message };
  }
}

const argv = process.argv.slice(2);
const has = (f) => argv.includes(f);
const val = (f) => {
  const i = argv.indexOf(f);
  return i >= 0 ? argv[i + 1] : undefined;
};

if (has('--clear')) {
  if (existsSync(TARGET_FILE)) {
    writeFileSync(TARGET_FILE, JSON.stringify({ sessionId: null, clearedAt: new Date().toISOString() }, null, 2), 'utf8');
  }
  console.log('已清除钉住目标，dy-wake 退回自动挑会话（会挑主会话里第一个 running 的）。');
  process.exit(0);
}

if (has('--here') || has('--set')) {
  const id = val('--set') || process.env.DSH_SESSION_ID;
  if (!id) {
    console.error('拿不到会话 id：当前进程没有 DSH_SESSION_ID（这个命令要在窗口的终端里跑，或显式给 --set <sessionId>）');
    process.exit(1);
  }
  if (!/^session-/.test(id)) {
    console.error(`拒绝钉住：${id} 不是主会话（主会话形如 session-xxxx，子代理是裸 uuid）。钉到子代理上消息会被 agent-busy 挡掉。`);
    process.exit(1);
  }
  const list = await listSessions();
  if (!list.ok) {
    console.error('拿不到会话列表，没法确认这个 id 存在：' + list.err);
    process.exit(1);
  }
  const hit = list.items.find((s) => s.sessionId === id);
  if (!hit) {
    console.error(`会话列表里没有 ${id}，拒绝钉住（钉一个不存在的 id，之后每次叫醒都会失败）。`);
    process.exit(1);
  }
  writeTarget({
    sessionId: id,
    pinnedAt: new Date().toISOString(),
    by: has('--set') ? 'manual' : 'env:DSH_SESSION_ID',
  });
  console.log(`已钉住 → ${id}`);
  console.log(`  文件：${TARGET_FILE}`);
  console.log(`  验证：该会话当前 ${hit.running ? '正在跑' : '空闲'}，${hit.blank ? '空白' : '有内容'}`);
  process.exit(0);
}

// 默认 --show
const t = readTarget();
if (!t || !t.sessionId) {
  console.log('没有钉住目标，dy-wake 会自己挑（主会话里第一个 running 的 —— 这就是投错窗口的原因）。');
  console.log('要钉：在目标窗口里跑  node tools/dy-pin.mjs --here');
  process.exit(0);
}
const list = await listSessions();
if (!list.ok) {
  console.log(`钉住目标：${t.sessionId}（钉于 ${t.pinnedAt}）`);
  console.log('但拿不到会话列表，没法确认它还在：' + list.err);
  process.exit(1);
}
const hit = list.items.find((s) => s.sessionId === t.sessionId);
if (!hit) {
  console.log(`钉住目标：${t.sessionId}（钉于 ${t.pinnedAt}）`);
  console.log('⚠ 会话列表里已经没有它了（窗口关了或会话被删）。dy-wake 会退回自动挑，你需要重新 --here。');
  process.exit(1);
}
console.log(`钉住目标：${t.sessionId}`);
console.log(`  钉于：${t.pinnedAt}（${t.by}）`);
console.log(`  状态：${hit.running ? '正在跑' : '空闲'}，${hit.blank ? '空白' : '有内容'}`);
console.log(`  文件：${TARGET_FILE}`);
