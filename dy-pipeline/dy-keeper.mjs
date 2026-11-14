#!/usr/bin/env node
// dy-keeper — 抖音接收链路的独立看护进程。
//
// 为什么要它存在：
//   钩子（dy-hook.mjs）是 dy-boot.mjs 用 spawn 起的子进程，而 dy-boot 又是 DSH 会话里
//   跑的。DSH 一重启（restart_dsh），整个进程树被杀走 —— Edge、钩子、登录台、守门人
//   全没，而收件箱是空的，所以没有任何东西会叫醒我。2026-11-14 晚上连踩三次，
//   owner 分享的视频就这么漏了。
//
// 办法：
//   把「看护」这件事搬到 Windows 计划任务里跑。计划任务的父进程是 Task Scheduler，
//   不是 DSH —— DSH 死多少次都跟它没关系。它每分钟跑一次，发现哪一环不在就补齐。
//
// 它自己不做重活：探测走 status.mjs，修复走 dy-boot.mjs（两者都幂等）。
// 所以这里只负责「判定 + 决定要不要叫 dy-boot」，逻辑越薄越不容易坏。
//
// 用法：
//   node tools/dy-keeper.mjs            跑一次（计划任务用这个）
//   node tools/dy-keeper.mjs --check    只报状态，不修
//   node tools/dy-keeper.mjs --json     机读
//   node tools/dy-keeper.mjs --install  注册/更新计划任务（每分钟一次）
//   node tools/dy-keeper.mjs --uninstall
//   node tools/dy-keeper.mjs --log [N]  看最近 N 条日志

import { spawn, spawnSync } from 'node:child_process';
import { appendFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..');
const RUNTIME = join(ROOT, 'runtime');
const LOG = join(RUNTIME, 'dy-keeper.log');
const BEAT = join(RUNTIME, 'dy-keeper-heartbeat.json');
const NOTIFIED = join(RUNTIME, 'dy-keeper-notified.json');
const TASK_NAME = 'DSH-Douyin-Keeper';

const args = process.argv.slice(2);
const has = (f) => args.includes(f);

function ensureRuntime() {
  if (!existsSync(RUNTIME)) mkdirSync(RUNTIME, { recursive: true });
}

function log(line) {
  ensureRuntime();
  const stamp = new Date().toISOString();
  try {
    appendFileSync(LOG, `${stamp} ${line}\n`, 'utf8');
  } catch {
    /* 日志写不进去不能影响看护 */
  }
}

function runNode(script, extra = [], timeoutMs = 60000, extraEnv = null) {
  const r = spawnSync(process.execPath, [join(HERE, script), ...extra], {
    cwd: ROOT,
    encoding: 'utf8',
    timeout: timeoutMs,
    windowsHide: true,
    env: extraEnv ? { ...process.env, ...extraEnv } : process.env,
  });
  return {
    code: r.status ?? -1,
    out: String(r.stdout ?? '').trim(),
    err: String(r.stderr ?? '').trim(),
  };
}

// DSH Web GUI 的端口每次重启都会变（见过 62471 / 63248 / 51333 / 49941 / 52689）。
// 计划任务里没有 DSH_WEB_URL，dy-wake 只能靠扫描，而扫描范围没覆盖到就会报
// 「不知道 DSH Web 端口」，唤醒通路整层判为失败。
// 这里直接从 Windows 拿：DeepSeek Harness 进程在 LISTEN 的那个本地端口。
function discoverDshPort() {
  // ① 环境变量里有就直接用
  const fromEnv = String(process.env.DSH_WEB_URL ?? '').match(/127\.0\.0\.1:(\d+)/);
  if (fromEnv) return Number(fromEnv[1]);
  // ② 缓存文件（dy-wake 也会读它）
  const cache = join(RUNTIME, 'dsh-port.txt');
  // ③ 问 Windows：拿宿主进程的 LISTEN 端口，挑一个能过 dy-wake 探测的
  const ps = [
    "$ErrorActionPreference='SilentlyContinue';",
    "$pids = (Get-Process -Name 'DeepSeek Harness').Id;",
    'foreach ($p in $pids) {',
    '  Get-NetTCPConnection -State Listen -OwningProcess $p |',
    "    Where-Object { $_.LocalAddress -eq '127.0.0.1' } |",
    '    Select-Object -ExpandProperty LocalPort',
    '}',
  ].join(' ');
  const r = spawnSync('powershell', ['-NoProfile', '-Command', ps], { encoding: 'utf8', windowsHide: true, timeout: 15000 });
  const ports = String(r.stdout ?? '')
    .split(/\r?\n/)
    .map((s) => Number(s.trim()))
    .filter((n) => Number.isInteger(n) && n >= 1024 && n <= 65535);
  // 按「像 Web GUI」的顺序试：先试缓存里那个，再试拿到的
  const candidates = [];
  try {
    const cached = Number(readFileSync(cache, 'utf8').trim());
    if (Number.isInteger(cached) && cached > 1024) candidates.push(cached);
  } catch {
    /* 没缓存 */
  }
  for (const p of ports) if (!candidates.includes(p)) candidates.push(p);

  for (const port of candidates) {
    // 判据要严：--list --json 成功会返回 [{sessionId,...}] 数组。
    // 只判 startsWith('{') 会漏（输出是 '['），只判 exit 0 又会把别的端口的空数组 [] 当成命中。
    const probe = runNode('dy-wake.mjs', ['--list', '--json', '--port', String(port)], 12000);
    if (probe.code === 0 && probe.out.includes('sessionId')) {
      try {
        writeFileSync(cache, `${port}\n`, 'utf8');
      } catch {
        /* 写不进缓存不影响这次 */
      }
      return port;
    }
  }
  return null;
}

/** 读 status.mjs --json，拿五层结论。它自己就是只读探测，不会改任何状态。 */
function probe(port) {
  const env = port ? { DSH_WEB_URL: `http://127.0.0.1:${port}` } : null;
  const r = runNode('status.mjs', ['--json'], 45000, env);
  if (r.code !== 0 || !r.out) {
    return { ok: false, reason: `status.mjs 调不通（exit ${r.code}）${r.err.slice(0, 200)}`, layers: null };
  }
  let data;
  try {
    data = JSON.parse(r.out);
  } catch (e) {
    return { ok: false, reason: `status.mjs 输出不是 JSON：${String(e.message).slice(0, 120)}`, layers: null };
  }
  // status.mjs 多平台数组式，取抖音那一条
  const list = Array.isArray(data) ? data : data.platforms ?? [data];
  const dy = list.find((p) => p?.id === 'douyin') ?? list[0] ?? null;
  if (!dy) return { ok: false, reason: 'status.mjs 没给出 douyin 的结论', layers: null };
  const broken = (dy.steps ?? []).filter((s) => s && s.ok === false).map((s) => ({ key: s.key, label: s.label, detail: s.detail }));
  return { ok: Boolean(dy.online), reason: dy.online ? '' : broken.map((b) => `${b.label}：${b.detail}`).join(' / '), layers: dy };
}

function writeBeat(payload) {
  ensureRuntime();
  try {
    writeFileSync(BEAT, `${JSON.stringify(payload, null, 2)}\n`, 'utf8');
  } catch {
    /* 同上 */
  }
}

function readBeat() {
  try {
    return JSON.parse(readFileSync(BEAT, 'utf8'));
  } catch {
    return null;
  }
}

function repair(port) {
  // dy-boot 是幂等的：五步里哪步已经在就跳过。它自己也会打日志到 dy-boot.log。
  const env = port ? { DSH_WEB_URL: `http://127.0.0.1:${port}` } : null;
  const r = runNode('dy-boot.mjs', [], 120000, env);
  const lines = (r.out || '').split(/\r?\n/).filter(Boolean);
  return { code: r.code, tail: lines.slice(-8).join(' | '), err: r.err.slice(0, 300) };
}

function install() {
  const script = join(HERE, 'dy-keeper.mjs');
  // 用 node 的绝对路径，避免计划任务里 PATH 不认 node
  const tr = `"${process.execPath}" "${script}"`;
  // /sc minute /mo 1 —— 每分钟一次。任务由 Task Scheduler 当父进程，
  // 所以 DSH 重启、甚至 DSH 完全不启动，它都照跑。
  const r = spawnSync('schtasks', ['/create', '/tn', TASK_NAME, '/tr', tr, '/sc', 'minute', '/mo', '1', '/f'], {
    encoding: 'utf8',
    windowsHide: true,
  });
  const ok = r.status === 0;
  console.log(ok ? `已注册计划任务 ${TASK_NAME}（每分钟一次）` : `注册失败：${r.stdout || r.stderr}`);
  if (ok) {
    // 立刻跑一次，不等下一分钟
    spawnSync('schtasks', ['/run', '/tn', TASK_NAME], { encoding: 'utf8', windowsHide: true });
    console.log('已触发第一次运行');
  }
  return ok;
}

function uninstall() {
  const r = spawnSync('schtasks', ['/delete', '/tn', TASK_NAME, '/f'], { encoding: 'utf8', windowsHide: true });
  const ok = r.status === 0;
  console.log(ok ? `已删除计划任务 ${TASK_NAME}` : `删除失败：${r.stdout || r.stderr}`);
  return ok;
}

function main() {
  ensureRuntime();

  if (has('--install')) {
    install();
    return;
  }
  if (has('--uninstall')) {
    uninstall();
    return;
  }
  if (has('--log')) {
    const n = Number(args[args.indexOf('--log') + 1]) || 20;
    if (!existsSync(LOG)) {
      console.log('（还没有日志）');
      return;
    }
    const lines = readFileSync(LOG, 'utf8').split(/\r?\n/).filter(Boolean);
    console.log(lines.slice(-n).join('\n'));
    return;
  }

  const checkOnly = has('--check');
  // 先把 DSH 端口认出来——计划任务里没有 DSH_WEB_URL，不认出来唤醒通路永远判失败。
  const port = discoverDshPort();
  const before = probe(port);

  if (before.ok) {
    if (has('--json')) {
      console.log(JSON.stringify({ at: new Date().toISOString(), online: true, repaired: false, port, layers: before.layers }, null, 2));
    } else if (checkOnly) {
      console.log(`抖音全链路在线，无需修复（DSH 端口 ${port ?? '未识别'}）`);
    }
    writeBeat({ at: new Date().toISOString(), online: true, repaired: false, reason: '', port, consecutiveFails: 0 });
    return;
  }

  if (checkOnly) {
    console.log(`离线：${before.reason}`);
    if (has('--json')) {
      console.log(JSON.stringify({ at: new Date().toISOString(), online: false, repaired: false, port, reason: before.reason }, null, 2));
    }
    return;
  }

  // 离线 → 修
  log(`离线，开始修复：${before.reason}`);
  const fix = repair(port);
  const after = probe(port);
  const prev = readBeat() ?? {};
  const fails = after.ok ? 0 : Number(prev.consecutiveFails ?? 0) + 1;

  const payload = {
    at: new Date().toISOString(),
    online: after.ok,
    repaired: !before.ok,
    port,
    reasonBefore: before.reason,
    reason: after.reason,
    repairExit: fix.code,
    repairTail: fix.tail,
    consecutiveFails: fails,
  };
  writeBeat(payload);
  log(after.ok ? `修复成功（第 ${fails + 1} 次尝试）：${fix.tail}` : `修复后仍离线：${after.reason}｜${fix.tail}`);

  if (has('--json')) {
    console.log(JSON.stringify(payload, null, 2));
  } else if (after.ok) {
    console.log(`已修复：${before.reason}`);
    console.log(`  ${fix.tail}`);
  } else {
    console.log(`修复后仍离线：${after.reason}`);
    console.log(`  ${fix.tail}`);
  }

  // 连续失败 3 分钟以上，写一条显眼记录，并且主动叫人。
  //
  // 只写日志等于不叫：日志在 runtime/dy-keeper.log 里，没人会去翻它。
  // 2026-11-14 晚上那次，看护连挂 3 轮、日志写了三行，我这边一点动静都没有。
  // 叫人的通路复用 dy-wake（同一个 HMAC 签名 cookie，往钉住的会话塞一条消息）。
  //
  // 但必须去重：看护每分钟跑一次，不去重的话一晚上能塞几百条，比不叫还糟。
  // 同一条原因 6 小时内只叫一次；原因变了（比如从"端口不通"变成"登录态过期"）立刻再叫一次。
  if (!after.ok && fails >= 3) {
    log(`！！连续 ${fails} 次修复失败，需要人工看一眼：${after.reason}`);
    const said = notifyOwner(port, fails, after.reason);
    log(said.skipped ? `（同一条原因 6 小时内已经叫过，这次不重复）` : `已叫醒主人：${said.note}`);
  }
}

/**
 * 通过 dy-wake 往会话塞一条求助消息。
 * @param {number|null} port DSH Web GUI 端口
 * @param {number} fails 连续失败次数
 * @param {string} reason 这次离线的具体原因
 * @returns {{skipped: boolean, note: string}}
 */
function notifyOwner(port, fails, reason) {
  if (!Number.isFinite(port) || port <= 0) return { skipped: true, note: '不知道端口，叫不了人' };
  const SIX_HOURS = 6 * 60 * 60 * 1000;
  const now = Date.now();
  let last = null;
  try {
    last = JSON.parse(readFileSync(NOTIFIED, 'utf8'));
  } catch {
    /* 没叫过，或者文件坏了，都当没叫过 */
  }
  if (last && last.reason === reason && now - Number(last.at) < SIX_HOURS) {
    return { skipped: true, note: reason };
  }
  const text =
    `【抖音看护】连续 ${fails} 次修复都失败，最后的原因是「${reason}」。` +
    `看护已经停手了，得你或者我看一眼：node tools/status.mjs 看卡在哪一层。`;
  const r = runNode('dy-wake.mjs', ['--say', text, '--port', String(port)], 20000);
  try {
    ensureRuntime();
    writeFileSync(NOTIFIED, JSON.stringify({ reason, at: now, fails, sentAt: new Date(now).toISOString() }, null, 2), 'utf8');
  } catch {
    /* 写不进就不写，下次还会再叫一次，宁可多叫 */
  }
  return { skipped: false, note: r.code === 0 ? '已投递' : `投递失败（exit ${r.code}）：${r.err || r.out}` };
}

main();
