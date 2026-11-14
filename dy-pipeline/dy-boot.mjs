#!/usr/bin/env node
/**
 * dy-boot.mjs —— 把整条链路从零拉起来。给 Windows 计划任务在登录时调。
 *
 * 为什么要有这个：今天丢了三次消息，每次都是 DSH 重启后 Edge、钩子、守门人
 * 全被带走，而没有任何东西会自己回来。这个脚本就是那个「自己回来」。
 *
 * 它做的事，按依赖顺序：
 *   1. Edge 9223 —— 没起就起（不弹窗，headless）
 *   2. 抖音标签 —— 共用窗里没有就开一个（只开不清，不导航走别人的标签）
 *   3. 钩子      —— 没在跑就 --detach
 *   4. 登录台    —— 没在跑就 --detach（可选，挂了不影响主链路）
 *   5. 备份守门人 —— dy-wait 作为第二条唤醒通路，有内容才退
 *
 * 幂等：反复运行不会开出第二个 Edge / 第二个钩子。
 * 每一步的结果写 runtime/dy-boot.log，并且全程不弹窗。
 *
 * 用法：
 *   node tools/dy-boot.mjs           正常拉一遍
 *   node tools/dy-boot.mjs --check   只看现状，不动手
 *   node tools/dy-boot.mjs --json    机读
 */

import { spawn, spawnSync } from 'node:child_process';
import { existsSync, mkdirSync } from 'node:fs';
import { mkdir, appendFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { probePid, findNodeByScript } from './probe-pid.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
const RUNTIME = path.join(ROOT, 'runtime');
const LOG = path.join(RUNTIME, 'dy-boot.log');
const PORT = Number(process.env.DY_PORT ?? 9223);

/**
 * 钩子由计划任务起，不由 node spawn 起。
 *
 * 2026-11-14 决定性实测：`detached: true` **挡不住** `taskkill /F /T`。
 * 探针：爷爷进程用 detached 起一个孙子，然后 taskkill /F /T 杀爷爷 —— 孙子跟着死了。
 * 原因是 Windows 的 /T 按 ParentProcessId 递归杀，跟进程组、跟 detached 都没关系。
 * 只要钩子的祖先是 DSH 那棵树，DSH 一重启它就必死；这个晚上因此漏了三次消息。
 *
 * 唯一稳的父进程是 Task Scheduler（svchost.exe），它不在 DSH 树里。
 * 实测 schtasks /run 起出来的钩子父进程是 svchost.exe（pid 3504），杀 DSH 树杀不到它。
 */
const TASK_HOOK = 'DSH-Douyin-Hook';

const args = process.argv.slice(2);
const checkOnly = args.includes('--check');
const asJson = args.includes('--json');

const steps = [];

async function log(line) {
  try {
    mkdirSync(RUNTIME, { recursive: true });
    await appendFile(LOG, `${new Date().toISOString()} ${line}\n`, 'utf8');
  } catch {}
}

function record(key, ok, detail, acted = false) {
  steps.push({ key, ok, detail, acted });
  if (!asJson) console.log(`${acted ? '→' : ok ? '✓' : '✗'} ${key.padEnd(10)} ${detail}`);
}

/* ─────────────────────── 通用 ─────────────────────── */

async function cdpUp() {
  try {
    const r = await fetch(`http://127.0.0.1:${PORT}/json/version`, { signal: AbortSignal.timeout(2000) });
    return r.ok;
  } catch {
    return false;
  }
}

async function pageList() {
  try {
    const r = await fetch(`http://127.0.0.1:${PORT}/json/list`, { signal: AbortSignal.timeout(2000) });
    return await r.json();
  } catch {
    return [];
  }
}

function runNode(script, extra = [], { timeoutMs = 90000 } = {}) {
  return new Promise((resolve) => {
    const child = spawn(process.execPath, [path.join(HERE, script), ...extra], {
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
    const killer = setTimeout(() => { try { child.kill(); } catch {} }, timeoutMs);
    child.on('close', (code) => { clearTimeout(killer); resolve({ code, out: out.trim() }); });
    child.on('error', (e) => { clearTimeout(killer); resolve({ code: -1, out: e.message }); });
  });
}

// 探活统一走 probe-pid.mjs：Windows 上 kill(pid,0) 抛 EPERM 不代表进程死了，
// 原来 catch 一律返回 0，会让 dy-boot 以为钩子没跑、再 spawn 一个。
async function pidAliveFile(name) {
  const p = path.join(RUNTIME, name);
  if (!existsSync(p)) return 0;
  try {
    const { readFileSync } = await import('node:fs');
    const pid = Number(readFileSync(p, 'utf8').trim());
    if (!pid) return 0;
    const probe = await probePid(pid);
    return probe.alive ? pid : 0;
  } catch {
    return 0;
  }
}

/* ─────────────────────── 五步 ─────────────────────── */

async function stepEdge() {
  if (await cdpUp()) {
    const v = await fetch(`http://127.0.0.1:${PORT}/json/version`).then((r) => r.json()).catch(() => null);
    record('Edge', true, `已在跑 ${v?.Browser ?? ''}`);
    return true;
  }
  if (checkOnly) {
    record('Edge', false, 'CDP 端口不通');
    return false;
  }
  const r = await runNode('edge-douyin.mjs', [], { timeoutMs: 60000 });
  const ok = await cdpUp();
  record('Edge', ok, ok ? `已拉起 ${(r.out.split('\n').pop() ?? '').slice(0, 80)}` : `拉起失败：${r.out.slice(-200)}`, ok);
  return ok;
}

async function stepDouyinTab() {
  const pages = (await pageList()).filter((t) => t.type === 'page');
  const has = pages.some((t) => /:\/\/[^/]*douyin\.com(\/|$)/i.test(t.url || ''));
  if (has) {
    record('抖音标签', true, '共用窗里已有');
    return true;
  }
  if (checkOnly) {
    record('抖音标签', false, `没有（现有 ${pages.length} 个标签）`);
    return false;
  }
  // 只新开，不动别人的标签
  try {
    const r = await fetch(`http://127.0.0.1:${PORT}/json/new?https://www.douyin.com/chat`, { method: 'PUT' });
    const ok = r.ok;
    record('抖音标签', ok, ok ? '已新开 /chat' : `新开失败 HTTP ${r.status}`, ok);
    return ok;
  } catch (e) {
    record('抖音标签', false, `新开异常：${e.message}`);
    return false;
  }
}

async function stepHook() {
  // 两条判据都要过：pid 文件说的那个进程活着，或者命令行里真有一条 dy-hook.mjs。
  // 只看 pid 文件不够 —— 文件过期、被别的窗口覆盖、或上次 detach 没写成功，都会导致误判。
  // 只看命令行也不够 —— CIM 查询慢且可能失败，pid 文件是最快的肯定答案。
  const pid = await pidAliveFile('dy-hook.pid');
  if (pid) {
    record('钩子', true, `在跑 pid ${pid}`);
    return true;
  }

  const running = (await findNodeByScript('dy-hook.mjs')).filter((p) => p !== process.pid);
  if (running.length > 0) {
    // 进程活着但 pid 文件不准：顺手把 pid 文件对齐，下次就快了
    try {
      const { writeFileSync } = await import('node:fs');
      writeFileSync(path.join(RUNTIME, 'dy-hook.pid'), String(running[0]), 'utf8');
    } catch {
      /* 对齐失败不影响结论 */
    }
    record('钩子', true, `在跑 pid ${running.join(', ')}（pid 文件已对齐）`);
    return true;
  }

  if (checkOnly) {
    record('钩子', false, '不在跑');
    return false;
  }
  // 不再 runNode('dy-hook.mjs', ['--detach']) —— 那样起出来的钩子祖先是 DSH，重启必死。
  // 改成让 Task Scheduler 起，父进程是 svchost.exe（理由见 TASK_HOOK 上面的注释）。
  const started = ensureHookTask();
  await new Promise((r) => setTimeout(r, 2500));
  const pid2 = await pidAliveFile('dy-hook.pid');
  record(
    '钩子',
    Boolean(pid2),
    pid2 ? `已拉起 pid ${pid2}（schtasks，父进程不在 DSH 树里）` : `拉起失败：${started.note}`,
    Boolean(pid2),
  );
  return Boolean(pid2);
}

/**
 * 确保 DSH-Douyin-Hook 计划任务存在，然后运行它。
 * 任务不存在就建一个（一次性，之后常年 Ready）；存在就直接 run。
 * @returns {{ok: boolean, note: string}}
 */
function ensureHookTask() {
  const dec = (buf) => (buf ? new TextDecoder('gbk').decode(buf).trim() : '');
  const query = spawnSync('schtasks', ['/query', '/tn', TASK_HOOK], { windowsHide: true, encoding: null });
  if (query.status !== 0) {
    const nodeExe = process.execPath;
    const hookJs = path.join(HERE, 'dy-hook.mjs');
    const tr = `"${nodeExe}" "${hookJs}" --interval 3000 --port ${PORT}`;
    const made = spawnSync(
      'schtasks',
      ['/create', '/tn', TASK_HOOK, '/tr', tr, '/sc', 'once', '/st', '00:00', '/f'],
      { windowsHide: true, encoding: null },
    );
    if (made.status !== 0) return { ok: false, note: `建任务失败：${dec(made.stderr) || dec(made.stdout)}` };
  }
  const run = spawnSync('schtasks', ['/run', '/tn', TASK_HOOK], { windowsHide: true, encoding: null });
  if (run.status !== 0) return { ok: false, note: `run 失败：${dec(run.stderr) || dec(run.stdout)}` };
  return { ok: true, note: 'schtasks /run 已执行' };
}

async function stepLoginHub() {
  const pid = await pidAliveFile('login-hub.pid');
  if (pid) {
    record('登录台', true, `在跑 pid ${pid}`);
    return true;
  }
  if (checkOnly) {
    record('登录台', false, '不在跑');
    return false;
  }
  const r = await runNode('login-hub.mjs', ['--detach'], { timeoutMs: 20000 });
  const pid2 = await pidAliveFile('login-hub.pid');
  record('登录台', Boolean(pid2), pid2 ? `已拉起 pid ${pid2}` : `拉起失败：${r.out.slice(-160)}`, Boolean(pid2));
  return Boolean(pid2);
}

async function stepBackupWait() {
  const pid = await pidAliveFile('dy-wait.guard');
  if (pid) {
    record('备份守门人', true, `在岗 pid ${pid}`);
    return true;
  }
  if (checkOnly) {
    record('备份守门人', false, '不在岗');
    return false;
  }
  // 有积压时 dy-wait 会立刻 READY 退出，这是设计，所以先看积压
  let pending = 0;
  try {
    const { readFileSync } = await import('node:fs');
    const j = JSON.parse(readFileSync(path.join(RUNTIME, 'dy-inbox.json'), 'utf8'));
    pending = Array.isArray(j.pending) ? j.pending.length : 0;
  } catch {}
  if (pending > 0) {
    record('备份守门人', false, `跳过挂载：收件箱还有 ${pending} 条没处理，现在挂会立刻退出`);
    return false;
  }
  const child = spawn(process.execPath, [path.join(HERE, 'dy-wait.mjs')], {
    cwd: ROOT,
    windowsHide: true,
    stdio: 'ignore',
    detached: true,
  });
  child.unref();
  await new Promise((r) => setTimeout(r, 1200));
  const pid2 = await pidAliveFile('dy-wait.guard');
  record('备份守门人', Boolean(pid2), pid2 ? `已挂 pid ${pid2}` : '挂载后没写 guard', Boolean(pid2));
  return Boolean(pid2);
}

/* ─────────────────────── 主流程 ─────────────────────── */

async function main() {
  await mkdir(RUNTIME, { recursive: true });
  if (!asJson) console.log(`dy-boot ${checkOnly ? '(check)' : ''}`);
  await log(`---- boot start ${checkOnly ? '(check)' : ''}`);

  const edgeOk = await stepEdge();
  const tabOk = edgeOk ? await stepDouyinTab() : (record('抖音标签', false, '跳过：Edge 没起'), false);
  const hookOk = tabOk ? await stepHook() : (record('钩子', false, '跳过：没有抖音标签'), false);
  await stepLoginHub();
  await stepBackupWait();

  const critical = edgeOk && tabOk && hookOk;
  await log(`boot done critical=${critical} steps=${JSON.stringify(steps.map((s) => [s.key, s.ok]))}`);

  if (asJson) {
    console.log(JSON.stringify({ ok: critical, steps }, null, 1));
    return;
  }
  if (!checkOnly) {
    console.log('');
    console.log(critical ? '主链路就绪。' : '主链路没起来，看上面哪一步 ✗。');
  }
  process.exitCode = critical ? 0 : 1;
}

main().catch(async (e) => {
  await log('boot crashed: ' + (e?.stack || String(e)));
  console.error('[dy-boot] ' + (e?.stack || e));
  process.exit(1);
});
