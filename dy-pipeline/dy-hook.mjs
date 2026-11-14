#!/usr/bin/env node
/**
 * dy-hook.mjs —— 常驻钩子。挂在已登录的 headless Edge 上，盯着私信列表，一有动静就记一笔。
 *
 * 它只干一件轻活：每 8 秒读一次 conversationStore 里的会话顺序/未读数。
 * 发现变化 → 写 runtime/dy-poke.json（带时间），并叫一次 dy-watch 去取作品 id。
 * 它自己**不导航页面**，也不读作品正文——那些都由 dy-watch.mjs 干。
 *
 * 为什么这么分：
 *   - 检测要快（秒级），所以放在常驻进程里，成本几乎为零；
 *   - 读取要重（导航 + 抓接口 ~20 秒），只在真的有变化时才跑；
 *   - 唤醒对话由定时任务负责，它只需要读一个文件，0.1 秒。
 *
 * 用法：
 *   node tools/dy-hook.mjs                 # 前台跑（调试用，Ctrl+C 停）
 *   node tools/dy-hook.mjs --detach        # 后台常驻，本进程立刻返回
 *   node tools/dy-hook.mjs --stop          # 停掉后台那个
 *   node tools/dy-hook.mjs --status        # 看心跳和上次触发时间
 *
 * 参数：--interval <ms> 默认 3000（投递走 HTTP，采样间隔就是端到端延迟的主要来源）；--port <9223>；--name <昵称片段> 默认读环境变量 DY_OWNER
 */

import { spawn } from 'node:child_process';
import { readFile, writeFile, mkdir, unlink, appendFile } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { probePid, findNodeByScript } from './probe-pid.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
const RUNTIME = path.join(ROOT, 'runtime');
const POKE = path.join(RUNTIME, 'dy-poke.json');
const HEART = path.join(RUNTIME, 'dy-hook-heartbeat.json');
const PIDFILE = path.join(RUNTIME, 'dy-hook.pid');
const LOG = path.join(RUNTIME, 'dy-hook.log');

function parseArgs(argv) {
  const out = { interval: 3000, port: 9223, name: process.env.DY_OWNER || '', detach: false, stop: false, status: false, latency: false };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--interval') out.interval = Number(argv[++i]) || 3000;
    else if (a === '--port') out.port = Number(argv[++i]) || 9223;
    else if (a === '--name') out.name = String(argv[++i] ?? process.env.DY_OWNER ?? '');
    else if (a === '--detach') out.detach = true;
    else if (a === '--stop') out.stop = true;
    else if (a === '--status') out.status = true;
    else if (a === '--latency') out.latency = true;
  }
  return out;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function logLine(msg) {
  const line = `${new Date().toISOString()} ${msg}\n`;
  try {
    await mkdir(RUNTIME, { recursive: true });
    const { appendFile } = await import('node:fs/promises');
    await appendFile(LOG, line, 'utf8');
  } catch { /* 日志失败不影响主循环 */ }
  if (process.stdout.isTTY) process.stdout.write(line);
}

function connect(wsUrl) {
  const socket = new WebSocket(wsUrl);
  let nextId = 1;
  const pending = new Map();
  const ready = new Promise((resolve, reject) => {
    socket.addEventListener('open', () => resolve());
    socket.addEventListener('error', (e) => reject(new Error(`ws: ${e?.message ?? 'error'}`)));
  });
  socket.addEventListener('message', (event) => {
    let m = null;
    try { m = JSON.parse(event.data); } catch { return; }
    if (typeof m.id !== 'number') return;
    const w = pending.get(m.id);
    if (w === undefined) return;
    pending.delete(m.id);
    clearTimeout(w.timer);
    if (m.error) w.reject(new Error(`${m.error.message}`));
    else w.resolve(m.result);
  });
  return {
    ready,
    send(method, params = {}, timeoutMs = 8000) {
      const id = nextId++;
      return new Promise((resolve, reject) => {
        const timer = setTimeout(() => { if (pending.delete(id)) reject(new Error(`${method} timeout`)); }, timeoutMs);
        pending.set(id, { resolve, reject, timer });
        try { socket.send(JSON.stringify({ id, method, params })); } catch (e) { clearTimeout(timer); pending.delete(id); reject(e); }
      });
    },
    close() { try { socket.close(); } catch { /* 已关 */ } },
  };
}

/** 读会话列表前 N 条的指纹：id + sortOrder + 未读数。只读，不发任何请求。 */
const SNAPSHOT_SCRIPT = `(() => {
  try {
    const s = window.conversationStore;
    if (!s) return { ok: false, reason: 'no-store', href: location.href };
    const ids = s.sortedConversationIdList || [];
    const map = s.conversationMap;
    const data = map && (map.data_ || map);
    const out = [];
    for (const id of ids.slice(0, 6)) {
      let v = null;
      try { v = data && typeof data.get === 'function' ? data.get(id) : null; } catch (e) { v = null; }
      v = v && v.value_ !== undefined ? v.value_ : v;
      out.push({
        id,
        sort: Number(v && (v.sortOrder ?? v.sort_order) || 0),
        unread: Number(v && (v.unreadCount ?? v.unread_count) || 0),
      });
    }
    return { ok: true, href: location.href, items: out };
  } catch (e) {
    return { ok: false, reason: String(e && e.message || e), href: location.href };
  }
})()`;

async function targets(port) {
  const res = await fetch(`http://127.0.0.1:${port}/json/list`);
  return res.json();
}

/**
 * 只挑抖音的标签页。
 *
 * 9223 是「人机共用窗」，快手/小红书/B站各占一个标签。`/json/list` 的顺序
 * 不固定，拿第一个 page 会连到小红书甚至验证码中间页，读 conversationStore
 * 直接 no-store。所以按 host 匹配，找不到就明确报错，不要瞎连。
 */
function pickDouyinPage(list) {
  const pages = (Array.isArray(list) ? list : []).filter((t) => t.type === 'page');
  const douyin = pages.filter((t) => /:\/\/[^/]*douyin\.com(\/|$)/i.test(t.url || ''));

  // 优先 /chat：钩子读的是 window.conversationStore，那个对象只在私信页活着。
  // 视频页、搜索页的 host 也是 douyin.com，但那里没有 conversationStore，连上去
  // 只会一直 no-store。而子代理做验证时会在同一个共用窗里开工作标签，按「第一个
  // douyin 页」挑就会被它抢走目标 —— 2026-11-14 踩过，表现是心跳 samples 停在个位数、
  // lastError=no-store、日志里 Runtime.evaluate timeout。
  const chat = douyin.find((t) => /douyin\.com\/chat(\/|$|\?)/i.test(t.url || ''));
  if (chat) return chat;
  if (douyin.length > 0) return douyin[0];

  const seen = pages.map((t) => (t.url || '').slice(0, 60)).join(' | ');
  throw new Error(`共用窗里没有抖音标签（现有：${seen || '无'}）`);
}

const INBOX = path.join(RUNTIME, 'dy-inbox.json');

async function readInbox() {
  try {
    const j = JSON.parse(await readFile(INBOX, 'utf8'));
    return { pending: Array.isArray(j.pending) ? j.pending : [], acked: Array.isArray(j.acked) ? j.acked : [] };
  } catch {
    return { pending: [], acked: [] };
  }
}

/** 把 dy-watch 报上来的新增作品塞进收件箱，等定时任务来搬。 */
async function pushInbox(items) {
  const box = await readInbox();
  const known = new Set([...box.pending, ...box.acked].map((x) => String(x.awemeId)));
  const add = items.filter((x) => !known.has(String(x.awemeId)));
  if (add.length === 0) return 0;
  const pending = [...box.pending, ...add.map((x) => ({ ...x, at: new Date().toISOString() }))];
  await mkdir(RUNTIME, { recursive: true });
  await writeFile(INBOX, JSON.stringify({ pending, acked: box.acked.slice(-200) }, null, 2), 'utf8');
  return add.length;
}

/**
 * 直接往 DSH 会话里投一条消息，把空闲窗口叫起来。
 *
 * 以前靠「守门人后台任务退出 → 触发新轮」，延迟 20 秒以上，而且 DSH 一重启
 * 守门人就没了，得手动补挂。现在走 GUI 的 Typert RPC，一次 POST，几百毫秒。
 * 见 tools/dy-wake.mjs。
 */
/**
 * 延迟账本：每一次从「察觉变化」到「消息投进会话」都记一行。
 * 目标第 2 条要求可测量，不许凭感觉。字段含义：
 *   sawAt    钩子发现会话 sortOrder 变了
 *   wokeAt   投递那次 HTTP 结束
 *   ms       wokeAt - sawAt，含 dy-watch 取数的时间
 *   ids      这一次带上了哪些作品
 */
const LATENCY = path.join(RUNTIME, 'dy-latency.jsonl');

async function recordLatency(entry) {
  try {
    await mkdir(RUNTIME, { recursive: true });
    await appendFile(LATENCY, JSON.stringify(entry) + '\n', 'utf8');
  } catch (e) {
    logLine(`延迟账本写入失败: ${e.message}`);
  }
}

function wake(session, reason, meta = {}) {
  const port = process.env.DSH_WEB_PORT || '';
  const argv = [path.join(HERE, 'dy-wake.mjs'), '--say', reason];
  if (port) argv.push('--port', port);
  const child = spawn(process.execPath, argv, {
    cwd: ROOT,
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe'],
    detached: false,
  });
  let out = '';
  child.stdout.setEncoding('utf8');
  child.stdout.on('data', (d) => { out += d; });
  child.stderr.setEncoding('utf8');
  child.stderr.on('data', (d) => { out += d; });
  child.on('close', async (code) => {
    const line = String(out).trim().split('\n').slice(-1)[0] || '';
    logLine(`wake exit=${code} ${line.slice(0, 200)}`);
    const wokeAt = Date.now();
    await recordLatency({
      sawAt: meta.sawAt ? new Date(meta.sawAt).toISOString() : null,
      wokeAt: new Date(wokeAt).toISOString(),
      ms: meta.sawAt ? wokeAt - meta.sawAt : null,
      ok: code === 0,
      ids: meta.ids ?? [],
      note: line.slice(0, 120),
    });
    // 2026-11-14 加：exit=2 表示「目标会话正被 subagent 占用」这类临时失败。
    // 原来失败就算了，人不会醒，消息只躺在收件箱里。现在退避重试两次。
    if (code !== 0) {
      const n = Number(meta.retry ?? 0);
      if (n < 2) {
        const delay = 15000 * (n + 1);
        logLine(`wake 失败，${Math.round(delay / 1000)} 秒后重试（第 ${n + 1}/2 次）`);
        setTimeout(() => wake(session, reason, { ...meta, retry: n + 1 }), delay);
      } else {
        logLine(`wake 连续失败，放弃。消息仍在收件箱，可用 dy-inbox --peek 手工取。`);
      }
    }
  });
  child.on('error', (e) => logLine(`wake 启动失败: ${e.message}`));
}

/** 叫一次 dy-watch（后台、静默），同一时间只允许一个。拿到新增就投进收件箱。
 *  2026-11-14 改：原来 watcher 忙时直接 return，把这几秒内来的新消息整个吞掉。
 *  改成记一个 pending 标记，本轮跑完立刻补跑一次，最多补一轮（避免抖动无限套娃）。 */
let watcherBusy = false;
let watcherPending = null;
function pokeWatch(args, reason) {
  if (watcherBusy) {
    watcherPending = { args, reason };
    logLine(`poke 排队（watcher 忙，本轮结束后补跑）: ${reason}`);
    return;
  }
  watcherBusy = true;
  const sawAt = Date.now();
  const child = spawn(process.execPath, [path.join(HERE, 'dy-watch.mjs'), '--name', args.name, '--json'], {
    cwd: ROOT,
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe'],
    detached: false,
  });
  let out = '';
  child.stdout.setEncoding('utf8');
  child.stdout.on('data', (d) => { out += d; });
  child.stderr.setEncoding('utf8');
  child.stderr.on('data', (d) => { logLine(`dy-watch stderr: ${String(d).trim().slice(0, 300)}`); });
  child.on('close', async (code) => {
    watcherBusy = false;
    const queued = watcherPending;
    watcherPending = null;
    if (queued !== null) {
      logLine(`补跑排队的 poke: ${queued.reason}`);
      setTimeout(() => pokeWatch(queued.args, queued.reason), 250);
    }
    try {
      const j = JSON.parse(out);
      if (j && j.status === 'new' && Array.isArray(j.fresh) && j.fresh.length > 0) {
        const n = await pushInbox(j.fresh);
        logLine(`收件箱 +${n} 条（共 ${j.fresh.length} 条新增）`);
        // 这里不再 wake —— 变化那一刻已经叫醒过了（见下面的 wake('hook:woke')）。
        // 重复投递会让同一个动作叫两次人，反而更乱。
        await recordLatency({ sawAt: new Date(sawAt).toISOString(), wokeAt: null, ms: null, ok: true, ids: j.fresh.map((x) => String(x.awemeId)), note: `watch:new(+${n})` });
      } else if (j && j.status === 'unreadable') {
        // 抖音 web 端把某些分享卡片渲染成「暂不支持该消息类型展示 / 请到抖音手机端查看」，
        // 页面上一个 aweme_id 都不留。这时不能装没事，但也不该由钩子下判断——
        // 它只记一笔，叫醒和判断都在人那边做。
        logLine(`dy-watch: unreadable +${j.unreadable}（web 端不支持的分享卡片）`);
        await recordLatency({ sawAt: new Date(sawAt).toISOString(), wokeAt: null, ms: null, ok: true, ids: [], note: 'watch:unreadable' });
      } else {
        logLine(`dy-watch: ${j && j.status ? j.status : 'unknown'} (exit ${code})`);
        await recordLatency({ sawAt: new Date(sawAt).toISOString(), wokeAt: null, ms: null, ok: true, ids: [], note: `watch:${j && j.status ? j.status : 'unknown'}` });
      }
    } catch (e) {
      logLine(`dy-watch 输出解析失败 (exit ${code}): ${String(out).slice(0, 200)}`);
    }
  });
  child.on('error', (e) => {
    watcherBusy = false;
    const queued = watcherPending;
    watcherPending = null;
    if (queued !== null) setTimeout(() => pokeWatch(queued.args, queued.reason), 250);
    logLine(`dy-watch 启动失败: ${e.message}`);
  });
  logLine(`poke → dy-watch (${reason})`);
}

async function writePoke(reason, snapshot) {
  await mkdir(RUNTIME, { recursive: true });
  await writeFile(POKE, JSON.stringify({ at: new Date().toISOString(), reason, snapshot }, null, 2), 'utf8');
}

async function main() {
  const args = parseArgs(process.argv.slice(2));

  if (args.latency) {
    const rows = [];
    if (existsSync(LATENCY)) {
      const text = await readFile(LATENCY, 'utf8');
      for (const line of text.split('\n')) {
        if (!line.trim()) continue;
        try { rows.push(JSON.parse(line)); } catch {}
      }
    }
    const withMs = rows.filter((r) => typeof r.ms === 'number');
    if (rows.length === 0) { console.log('还没有延迟记录——等一次真实分享。'); return 0; }
    console.log(`共 ${rows.length} 次触发，其中 ${withMs.length} 次真的投递了`);
    if (withMs.length > 0) {
      const ms = withMs.map((r) => r.ms).sort((a, b) => a - b);
      const p = (q) => ms[Math.min(ms.length - 1, Math.floor(ms.length * q))];
      console.log(`  察觉→投递  最快 ${ms[0]} ms  中位 ${p(0.5)} ms  p90 ${p(0.9)} ms  最慢 ${ms[ms.length - 1]} ms`);
      const total = ms.map((m) => m + args.interval);
      console.log(`  端到端（+采样 ${args.interval}）中位 ${p(0.5) + args.interval} ms`);
    }
    console.log('\n最近 5 条：');
    for (const r of rows.slice(-5).reverse()) {
      const t = r.sawAt ? r.sawAt.slice(11, 19) : '--:--:--';
      console.log(`  ${t}  ${r.ok ? '✓' : '✗'}  ${r.ms ?? '未投递'}  ${(r.ids || []).join(',') || r.note || ''}`);
    }
    return 0;
  }

  if (args.status) {
    const hb = existsSync(HEART) ? JSON.parse(await readFile(HEART, 'utf8')) : null;
    const pk = existsSync(POKE) ? JSON.parse(await readFile(POKE, 'utf8')) : null;
    const pid = existsSync(PIDFILE) ? (await readFile(PIDFILE, 'utf8')).trim() : '';
    // 探活不能只靠 kill(pid,0)：Windows 上 detached 孤儿、跨会话、权限不足都会抛 EPERM，
    // 原来的 catch 一律判死，把活着的钩子报成「未运行」。probePid 会区分错误类型并用
    // tasklist 复核，判据与理由都写在 tools/probe-pid.mjs 顶部。
    let probe = { alive: false, reason: '无 pid 文件', checked: [] };
    if (pid !== '') probe = await probePid(pid);

    // pid 文件说死了，再用命令行复核一次：进程可能活者但 pid 文件过期/被别人覆盖。
    let orphans = [];
    if (!probe.alive) {
      orphans = await findNodeByScript('dy-hook.mjs');
      orphans = orphans.filter((p) => String(p) !== String(pid) && p !== process.pid);
    }

    if (probe.alive) {
      console.log(`进程: 运行中 (pid ${pid})  [${probe.reason}]`);
    } else if (orphans.length > 0) {
      console.log(`进程: 运行中 (pid ${orphans.join(', ')})  [pid 文件不准：${pid || '无'} → ${probe.reason}]`);
      console.log(`  建议: 跑 node tools/dy-hook.mjs --detach 让 pid 文件重新对齐（不会开第二个实例）`);
    } else {
      console.log(`进程: 未运行  [${probe.reason}]${pid ? '' : '（无 pid 文件）'}`);
    }
    if (hb) console.log(`心跳: ${hb.at}  (${hb.samples} 次采样 / ${hb.errors} 次失败)`);
    if (pk) console.log(`上次触发: ${pk.at}  ${pk.reason}`);
    if (!hb && !pk) console.log('还没有任何心跳记录——钩子可能没启动过。');
    return 0;
  }

  if (args.stop) {
    if (!existsSync(PIDFILE)) { console.log('没有 pid 文件，可能没在跑。'); return 0; }
    const pid = Number((await readFile(PIDFILE, 'utf8')).trim());
    try {
      process.kill(pid);
      console.log(`已发送停止信号给 pid ${pid}`);
      await unlink(PIDFILE).catch(() => {});
    } catch (e) {
      console.log(`停止失败：${e.message}`);
    }
    return 0;
  }

  if (args.detach) {
    // 先探活：已经在跑就直接返回，不 spawn 第二个。
    // 原来这里不探活、直接 spawn 并覆盖 pid 文件，重复跑 --detach 会开出第二条钩子，
    // 两条抢同一个 pid 文件、双份采样、双份叫醒。
    await mkdir(RUNTIME, { recursive: true });

    const oldPid = existsSync(PIDFILE) ? (await readFile(PIDFILE, 'utf8')).trim() : '';
    if (oldPid !== '') {
      const probe = await probePid(oldPid);
      if (probe.alive && String(oldPid) !== String(process.pid)) {
        console.log(`钩子已在跑，pid ${oldPid}，不重复启动。  [${probe.reason}]`);
        console.log(`查看状态: node tools/dy-hook.mjs --status`);
        return 0;
      }
      if (!probe.alive) {
        console.log(`pid 文件里的 ${oldPid} 已经不在了（${probe.reason}），继续启动。`);
      }
    }

    // pid 文件可能过期或丢失，再用命令行复核：有活着的 dy-hook.mjs 就复用它，别开第二个。
    const existing = (await findNodeByScript('dy-hook.mjs')).filter((p) => p !== process.pid);
    if (existing.length > 0) {
      const first = existing[0];
      await writeFile(PIDFILE, String(first), 'utf8');
      console.log(`发现已经在跑的钩子 pid ${existing.join(', ')}，复用并重新对齐 pid 文件，不重复启动。`);
      return 0;
    }

    const child = spawn(process.execPath, [fileURLToPath(import.meta.url), '--interval', String(args.interval), '--port', String(args.port), '--name', args.name], {
      cwd: ROOT,
      windowsHide: true,
      detached: true,
      stdio: 'ignore',
    });
    child.unref();
    await writeFile(PIDFILE, String(child.pid), 'utf8');
    console.log(`钩子已在后台启动，pid ${child.pid}，每 ${args.interval}ms 采样一次。`);
    console.log(`查看状态: node tools/dy-hook.mjs --status`);
    return 0;
  }

  // 前台常驻
  await mkdir(RUNTIME, { recursive: true });
  await writeFile(PIDFILE, String(process.pid), 'utf8');
  logLine(`hook 启动 pid=${process.pid} interval=${args.interval}ms name=${args.name}`);

  let samples = 0;
  let errors = 0;
  let consecutiveFails = 0;   // 连续失败次数，用来判断「是不是页面跑偏了」
  let lastError = '';         // 最近一次失败的具体原因，写进心跳给 status 读
  let lastRecover = 0;        // 上次自愈导航的时间，防止疯狂刷新
  let lastFingerprint = '';
  let lastBeat = 0;
  let client = null;

  const CHAT_URL = 'https://www.douyin.com/chat';

  const beat = async () => {
    const now = Date.now();
    if (now - lastBeat < 15000) return;
    lastBeat = now;
    await writeFile(HEART, JSON.stringify({
      at: new Date().toISOString(),
      samples,
      errors,
      consecutiveFails,
      lastError,
      pid: process.pid,
      interval: args.interval,
    }, null, 2), 'utf8');
  };

  /** 页面跑到别处去了（读完视频、跳搜索页、或吃验证码）。
   *  钩子只读不写，所以这里唯一做的事是把页面拉回私信页。
   *  节流：最多每 60 秒拉一次，避免和别的脚本抢同一个标签页。 */
  const tryRecover = async () => {
    const now = Date.now();
    if (now - lastRecover < 60000) return;
    lastRecover = now;
    try {
      if (client === null) {
        const list = await targets(args.port);
        const page = pickDouyinPage(list);
        if (page === undefined || page === null) return;
        client = connect(page.webSocketDebuggerUrl);
        await client.ready;
      }
      logLine(`连续失败 ${consecutiveFails} 次（${lastError}），把页面拉回 ${CHAT_URL}`);
      await client.send('Page.navigate', { url: CHAT_URL }, 12000);
      await sleep(6000);
      consecutiveFails = 0;
    } catch (e) {
      logLine(`自愈失败: ${e && e.message ? e.message : e}`);
      if (client !== null) { client.close(); client = null; }
    }
  };

  while (true) {
    try {
      if (client === null) {
        const list = await targets(args.port);
        const page = pickDouyinPage(list);
        if (page === undefined || page === null) throw new Error('没有可用标签页');
        client = connect(page.webSocketDebuggerUrl);
        await client.ready;
        logLine(`已连上 CDP: ${(page.url ?? '').slice(0, 80)}`);
      }

      const r = await client.send('Runtime.evaluate', { expression: SNAPSHOT_SCRIPT, returnByValue: true }, 8000);
      const snap = r?.result?.value ?? null;
      samples += 1;

      if (snap === null || snap.ok !== true) {
        errors += 1;
        consecutiveFails += 1;
        lastError = snap === null ? 'evaluate 无返回（页面在导航或已关闭）' : String(snap.reason ?? '页面里没有 conversationStore');
        // 页面在导航/加载时拿不到 store，属正常，重连一次再接续
        if (snap === null) { client.close(); client = null; }
        // 连续 5 次（约 40 秒）都读不到，就不是「正在加载」了，是页面跑偏
        if (consecutiveFails >= 5) await tryRecover();
      } else {
        consecutiveFails = 0;
        lastError = '';
        const fp = JSON.stringify(snap.items);
        if (lastFingerprint !== '' && fp !== lastFingerprint) {
          const target = snap.items.find((it) => it.id.includes('100459344016')) ?? snap.items[0];
          const old = JSON.parse(lastFingerprint).find((it) => it.id === target.id);
          // 只有 sort 变了才是「来新消息」。
          // unread 单独变（比如我读了之后 1 → 0）不算——那是已读回执，
          // 曾经把 unread 也算进 changed，结果点开门消息就被叫醒一次，纯误报。
          const changed = old === undefined || old.sort !== target.sort;
          if (changed) {
            logLine(`发现变化: ${target.id} sort ${old ? old.sort : '?'} → ${target.sort} unread ${old ? old.unread : '?'} → ${target.unread}`);
            await writePoke(`change:${target.id}`, snap);
            // 叫醒优先：会话排序一变就立刻把人叫起来，不等 dy-watch 那 10 秒。
            // 钩子的职责只有「察觉 + 叫醒」，判断来的是什么、读不读得到，是我醒之后的事。
            // dy-watch 在后台跑，只负责把能取到的 id 写进收件箱，取不到就算了。
            recordLatency({ sawAt: new Date().toISOString(), wokeAt: null, ms: null, ok: true, ids: [], note: 'hook:woke' });
            wake(args.name, `【新消息】会话排序变了（${old ? old.sort : '?'} → ${target.sort}）。\n\n先读收件箱队列，把还没处理的都领走：node tools/dy-inbox.mjs --peek --json\n能读到就处理；读不到就直说读不到，不要拿相似内容凑数。`, {
              sawAt: Date.now(),
              ids: [],
            });
            pokeWatch(args, `change:${target.id}`);
          }
        }
        lastFingerprint = fp;
      }
    } catch (e) {
      errors += 1;
      consecutiveFails += 1;
      lastError = e && e.message ? e.message : String(e);
      logLine(`采样失败: ${lastError}`);
      if (client !== null) { client.close(); client = null; }
      if (consecutiveFails >= 5) await tryRecover();
      await sleep(2000);
    }

    await beat();
    await sleep(args.interval);
  }
}

main().then((c) => process.exit(c)).catch(async (e) => {
  await logLine(`hook 崩溃: ${e && e.message ? e.message : e}`);
  process.exit(1);
});
