#!/usr/bin/env node
/**
 * status.mjs —— 平台连接状态总览。
 *
 * 一条命令看清：每个平台现在在不在线、为什么不在线、该按什么顺序修。
 * 设计成多平台：往 CHECKS 里加一项就是一个新平台。
 *
 * 用法：
 *   node tools/status.mjs            人看
 *   node tools/status.mjs --json     机读
 *   node tools/status.mjs --brief    只回一行（给定时任务用）
 */

import { readFile } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { spawn } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
const RUNTIME = path.join(ROOT, 'runtime');

const args = process.argv.slice(2);
const asJson = args.includes('--json');
const brief = args.includes('--brief');

async function readJson(p) {
  try {
    return JSON.parse(await readFile(p, 'utf8'));
  } catch {
    return null;
  }
}

/** 进程活着吗（跨平台：node 的 kill(pid,0)）。 */
function pidAlive(pid) {
  if (!Number.isFinite(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

async function readPidFile(name) {
  try {
    const n = Number((await readFile(path.join(RUNTIME, name), 'utf8')).trim());
    return Number.isFinite(n) && n > 0 ? n : null;
  } catch {
    return null;
  }
}

/** 秒数转成人话。 */
function ago(iso) {
  if (!iso) return '从未';
  const ms = Date.now() - new Date(iso).getTime();
  if (!Number.isFinite(ms)) return '未知';
  if (ms < 0) return '刚刚';
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s} 秒前`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m} 分钟前`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h} 小时前`;
  return `${Math.round(h / 24)} 天前`;
}

/* ────────────────────────── 抖音 ────────────────────────── */

const DOUYIN_PORT = Number(process.env.DY_PORT ?? 9223);

/**
 * 唤醒通路：dy-wake 能不能拿到会话列表。
 *
 * 这是「钩子察觉了之后能不能把我叫醒」的唯一依赖。守门人（dy-wait）已经退役——
 * 它延迟 20 秒以上，而且 DSH 一重启就没了。现在走 HTTP 直投，这条通路断了
 * 就等于整个自动化白跑。
 */
async function probeWake() {
  return new Promise((resolve) => {
    const t0 = Date.now();
    const child = spawn(process.execPath, [path.join(HERE, 'dy-wake.mjs'), '--list', '--json'], {
      cwd: ROOT,
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    let out = '';
    let err = '';
    child.stdout.setEncoding('utf8');
    child.stdout.on('data', (d) => { out += d; });
    child.stderr.setEncoding('utf8');
    child.stderr.on('data', (d) => { err += d; });
    const killer = setTimeout(() => { try { child.kill(); } catch {} }, 20000);
    child.on('close', (code) => {
      clearTimeout(killer);
      const ms = Date.now() - t0;
      if (code !== 0) {
        resolve({ ok: false, detail: `调不通 DSH（exit ${code}）：${(err || out).trim().split('\n').slice(-1)[0]?.slice(0, 90) ?? ''}` });
        return;
      }
      let n = 0;
      try { n = (JSON.parse(out) || []).length; } catch {}
      resolve({ ok: n > 0, detail: n > 0 ? `${n} 个会话 · ${ms} ms` : '连上了但没有会话' });
    });
    child.on('error', (e) => {
      clearTimeout(killer);
      resolve({ ok: false, detail: `启动失败：${e.message}` });
    });
  });
}

async function douyinCheck() {
  const steps = [];      // 每一环的检查结果，按顺序排，第一个 false 就是断点
  const fix = [];        // 修复建议，按顺序排

  /* 1. 浏览器进程 / CDP 端口 */
  let version = null;
  try {
    const r = await fetch(`http://127.0.0.1:${DOUYIN_PORT}/json/version`, {
      signal: AbortSignal.timeout(2500),
    });
    version = await r.json();
  } catch {
    version = null;
  }

  if (version === null) {
    // 端口不通。区分「程序不在磁盘」和「程序在但没起」
    const exeCandidates = [
      'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
      'C:/Program Files/Microsoft/Edge/Application/msedge.exe',
    ];
    const exeFound = exeCandidates.find((p) => existsSync(p)) ?? null;
    steps.push({
      key: 'browser',
      label: '浏览器',
      ok: false,
      detail: exeFound === null
        ? 'CDP 端口不通，且 Edge 程序文件不在磁盘上'
        : 'CDP 端口不通（浏览器没起）',
    });
    fix.push(exeFound === null
      ? '重装 Edge：winget install --id Microsoft.Edge --force --silent'
      : '启动：node tools/edge-douyin.mjs');
    return { id: 'douyin', name: '抖音', online: false, steps, fix };
  }

  steps.push({
    key: 'browser',
    label: '浏览器',
    ok: true,
    detail: `${version.Browser} · 端口 ${DOUYIN_PORT}`,
  });

  /* 2. 有没有可用标签页 */
  let pages = [];
  try {
    const r = await fetch(`http://127.0.0.1:${DOUYIN_PORT}/json/list`, {
      signal: AbortSignal.timeout(2500),
    });
    pages = (await r.json()).filter((t) => t.type === 'page');
  } catch {
    pages = [];
  }
  if (pages.length === 0) {
    steps.push({ key: 'tab', label: '标签页', ok: false, detail: '一个页面都没有（关光标签页会让主进程退出）' });
    fix.push('重开一个页面：node tools/edge-douyin.mjs');
    return { id: 'douyin', name: '抖音', online: false, steps, fix };
  }
  const chatPage = pages.find((p) => p.url.includes('douyin.com'));
  steps.push({
    key: 'tab',
    label: '标签页',
    ok: chatPage !== undefined,
    detail: chatPage === undefined
      ? `${pages.length} 个页面，都不是抖音`
      : chatPage.url.slice(0, 60),
  });
  if (chatPage === undefined) {
    fix.push('把页面导航到抖音：node tools/dy-chat.mjs --name <owner>');
  }

  /* 3. 登录态 —— 走 Storage.getCookies。
     注意：sessionid 是 HttpOnly，页面里的 document.cookie 读不到，
     必须从 CDP 的 cookie 存储里取，否则会把已登录误判成未登录。 */
  let loggedIn = false;
  let loginDetail = '未能检查';
  try {
    const cookies = await probeCookies(version.webSocketDebuggerUrl);
    const douyin = cookies.filter((c) => String(c.domain ?? '').includes('douyin'));
    const names = douyin.map((c) => c.name);
    const hit = ['sessionid', 'sessionid_ss', 'sid_tt', 'uid_tt'].filter((n) => names.includes(n));
    loggedIn = hit.length > 0;
    const session = douyin.find((c) => c.name === 'sessionid');
    if (loggedIn) {
      const exp = session?.expires ? new Date(session.expires * 1000) : null;
      loginDetail = `命中 ${hit.join('/')}${exp ? ` · 到期 ${exp.toISOString().slice(0, 10)}` : ''}`;
    } else {
      loginDetail = '没有 sessionid（需要扫码登录）';
    }
  } catch (error) {
    loginDetail = `读 cookie 失败：${error.message}`;
  }
  steps.push({ key: 'login', label: '登录态', ok: loggedIn, detail: loginDetail });
  if (!loggedIn && chatPage !== undefined) {
    fix.push('扫码登录：node tools/edge-douyin.mjs --stop && node tools/edge-douyin.mjs --show');
  }

  /* 4. 钩子 */
  const hookPid = await readPidFile('dy-hook.pid');
  const hookAlive = pidAlive(hookPid);
  const hb = await readJson(path.join(RUNTIME, 'dy-hook-heartbeat.json'));
  const hbAge = hb ? Date.now() - new Date(hb.at).getTime() : Infinity;
  const hbFresh = hbAge < 60000;
  const failRate = hb && hb.samples > 0 ? hb.errors / hb.samples : 0;

  let hookDetail;
  if (!hookAlive) hookDetail = '进程不在';
  else if (!hbFresh) hookDetail = `心跳停了（最后 ${ago(hb?.at)}）`;
  else hookDetail = `采样 ${hb.samples} 次 / 失败 ${hb.errors} 次`;
  steps.push({
    key: 'hook',
    label: '钩子',
    ok: hookAlive && hbFresh && failRate < 0.2,
    detail: hookDetail,
  });
  if (!hookAlive) fix.push('挂钩子：node tools/dy-hook.mjs --detach');
  else if (failRate >= 0.2) fix.push('失败率过高，钩子重启：node tools/dy-hook.mjs --stop && node tools/dy-hook.mjs --detach');

  /* 5. 唤醒通路 —— 能不能把消息塞进 DSH 会话 */
  const wake = await probeWake();
  steps.push({
    key: 'wake',
    label: '唤醒通路',
    ok: wake.ok,
    detail: wake.detail,
  });
  if (!wake.ok) fix.push('唤醒通路断了：node tools/dy-wake.mjs --list（看是端口找不到还是会话列表报错）');

  /* 6. 收件箱 */
  const inbox = await readJson(path.join(RUNTIME, 'dy-inbox.json'));
  const pending = Array.isArray(inbox?.pending) ? inbox.pending.length : 0;
  steps.push({
    key: 'inbox',
    label: '收件箱',
    ok: true,
    detail: pending === 0 ? '空' : `${pending} 条待汇报`,
  });

  const online = steps.every((s) => s.ok);
  return { id: 'douyin', name: '抖音', online, steps, fix };
}

/** 连一次 browser 级 CDP，把所有 cookie 读出来。
 *  为什么不用 document.cookie：sessionid 是 HttpOnly，页面侧看不见。 */
function probeCookies(wsUrl) {
  return new Promise((resolve, reject) => {
    let settled = false;
    const finish = (fn, v) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      try { ws.close(); } catch { /* 已关 */ }
      fn(v);
    };
    const timer = setTimeout(() => finish(reject, new Error('CDP 超时')), 5000);
    let ws;
    try {
      ws = new WebSocket(wsUrl);
    } catch (e) {
      clearTimeout(timer);
      reject(e);
      return;
    }
    ws.addEventListener('open', () => {
      ws.send(JSON.stringify({ id: 1, method: 'Storage.getCookies', params: {} }));
    });
    ws.addEventListener('message', (ev) => {
      try {
        const msg = JSON.parse(typeof ev.data === 'string' ? ev.data : '');
        if (msg.id !== 1) return;
        if (msg.error) finish(reject, new Error(msg.error.message ?? 'CDP error'));
        else finish(resolve, msg?.result?.cookies ?? []);
      } catch (e) {
        finish(reject, e);
      }
    });
    ws.addEventListener('error', () => finish(reject, new Error('WebSocket 连不上')));
  });
}

/* ────────────────────── 平台注册表 ────────────────────── */

const PLATFORMS = [douyinCheck];

/* ────────────────────────── 输出 ────────────────────────── */

function render(results) {
  const lines = [];
  for (const r of results) {
    const mark = r.online ? '● 在线' : '○ 离线';
    lines.push(`${r.name}  ${mark}`);
    for (const s of r.steps) {
      lines.push(`  ${s.ok ? '✓' : '✗'} ${s.label}  ${s.detail}`);
    }
    if (!r.online && r.fix.length > 0) {
      lines.push('  修复：');
      r.fix.forEach((f, i) => lines.push(`    ${i + 1}) ${f}`));
    }
    lines.push('');
  }
  return lines.join('\n').trimEnd();
}

async function main() {
  const results = [];
  for (const check of PLATFORMS) {
    try {
      results.push(await check());
    } catch (error) {
      results.push({
        id: 'unknown',
        name: '未知平台',
        online: false,
        steps: [{ key: 'error', label: '检查异常', ok: false, detail: error.message }],
        fix: [],
      });
    }
  }

  if (asJson) {
    console.log(JSON.stringify(results, null, 2));
    return;
  }
  if (brief) {
    const bad = results.filter((r) => !r.online);
    if (bad.length === 0) console.log(`全部在线（${results.length} 个平台）`);
    else console.log(bad.map((r) => `${r.name}离线：${r.steps.find((s) => !s.ok)?.detail ?? ''}`).join('；'));
    return;
  }
  console.log(render(results));
}

main().catch((e) => {
  console.log('STATUS_ERR ' + e.message);
  process.exitCode = 1;
});
