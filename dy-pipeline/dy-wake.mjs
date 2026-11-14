#!/usr/bin/env node
// 直接往 DSH 会话里注入一条用户消息，把空闲的窗口叫起来。
//
// 原理：DSH Web GUI 在 127.0.0.1:<port> 上暴露 Typert Remote 一元调用。
// 认证走 HMAC 签名的 cookie，secret 在 %DSH_HOME%\.credentials.yaml 里明文。
// 唯一缺的是 launchToken（进程内存里现生成、不落盘），但 cookie 这条路能绕过它。
//
// 用法：
//   node tools/dy-wake.mjs --list            列出可见会话
//   node tools/dy-wake.mjs --say "去读收件箱"  往当前会话塞一条消息
//   node tools/dy-wake.mjs --say "..." --mode steer
//   node tools/dy-wake.mjs --say "..." --session <id>
//
// 退出码：0 投递成功 / 2 有消息正在跑（排队了）/ 1 失败

import { homedir } from 'node:os';
import { readFileSync, writeFileSync, existsSync } from 'node:fs';
import { createHash, createHmac, randomUUID } from 'node:crypto';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const DSH_HOME = process.env.DSH_HOME || join(homedir(), '.dsh');
const HERE = dirname(fileURLToPath(import.meta.url));
const PORT_CACHE = join(HERE, '..', 'runtime', 'dsh-port.txt');
const TARGET_FILE = join(HERE, '..', 'runtime', 'dy-target.json');

// 读钉住的会话 id。没有文件、文件坏了、被 --clear 清过，都返回 null 表示「没钉」。
function readPinnedSession() {
  try {
    const t = JSON.parse(readFileSync(TARGET_FILE, 'utf8'));
    const id = String(t?.sessionId || '');
    return /^session-/.test(id) ? id : null;
  } catch {
    return null;
  }
}
const PORT = Number(process.env.DSH_WEB_PORT || 0);

const args = (() => {
  const a = process.argv.slice(2);
  const o = { list: false, say: '', mode: 'queue', session: '', port: 0, json: false };
  for (let i = 0; i < a.length; i++) {
    if (a[i] === '--list') o.list = true;
    else if (a[i] === '--say') o.say = a[++i] ?? '';
    else if (a[i] === '--mode') o.mode = a[++i] ?? 'queue';
    else if (a[i] === '--session') o.session = a[++i] ?? '';
    else if (a[i] === '--port') o.port = Number(a[++i] ?? 0);
    else if (a[i] === '--json') o.json = true;
  }
  return o;
})();

function fail(msg) {
  console.error('[dy-wake] ' + msg);
  process.exit(1);
}

// ---- 找端口 ----------------------------------------------------------------

/**
 * DSH 的 Web 端口每次重启都可能变（见过 61047、62471），而且没有任何文件落盘。
 * 所以顺序是：命令行 > 环境变量 > 从 GUI 页面特征扫。
 */
async function probePort(port, timeoutMs = 250) {
  const ac = new AbortController();
  const timer = setTimeout(() => ac.abort(), timeoutMs);
  try {
    const r = await fetch(`http://127.0.0.1:${port}/`, { signal: ac.signal });
    const t = await r.text();
    // 未带 cookie 时是 401 加一句固定文案，带 cookie 才是 200 HTML。两种都算命中。
    if (r.status === 401 && t.includes('dsh web authentication required')) return true;
    if (r.ok && t.includes('<base href="./">')) return true;
    return false;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

async function findPort() {
  const explicit = args.port || PORT;
  if (explicit) return explicit;

  const url = process.env.DSH_WEB_URL || '';
  const m = url.match(/:(\d+)/);
  if (m && (await probePort(Number(m[1])))) return Number(m[1]);

  // 上次成功的端口先试一次。DSH 每次重启端口都会变（见过 62471、63248），
  // 全扫一遍 400+ 端口要 600ms 以上，唤醒链路里这几百毫秒很值钱。
  try {
    const cached = Number(readFileSync(PORT_CACHE, 'utf8').trim());
    if (cached > 0 && (await probePort(cached))) return cached;
  } catch {
    /* 没有缓存或读坏了，走扫描 */
  }

  // 扫：从高位往低位，先探历史见过的区间
  const ranges = [[62400, 62600], [61000, 61200], [60000, 64000]];
  for (const [lo, hi] of ranges) {
    const ports = [];
    for (let p = hi; p >= lo; p--) ports.push(p);
    for (let i = 0; i < ports.length; i += 60) {
      const batch = ports.slice(i, i + 60);
      const hits = await Promise.all(batch.map(async (p) => ((await probePort(p)) ? p : 0)));
      const hit = hits.find((p) => p > 0);
      if (hit) {
        try {
          writeFileSync(PORT_CACHE, String(hit), 'utf8');
        } catch {
          /* 缓存写不进去不影响功能 */
        }
        return hit;
      }
    }
  }
  return 0;
}

// ---- 造 cookie -------------------------------------------------------------

function credentialsPath() {
  return join(DSH_HOME, '.credentials.yaml');
}

function loadSecret() {
  const p = credentialsPath();
  if (!existsSync(p)) fail('找不到凭证文件：' + p);
  const text = readFileSync(p, 'utf8');
  const m = text.match(/secret:\s*([A-Za-z0-9_-]{40,60})/);
  if (!m) fail('凭证文件里没有 secret 字段');
  const s = m[1].replaceAll('-', '+').replaceAll('_', '/');
  const pad = '='.repeat((4 - (s.length % 4)) % 4);
  const buf = Buffer.from(s + pad, 'base64');
  if (buf.length !== 32) fail('secret 长度不是 32 字节，实际 ' + buf.length);
  return buf;
}

const b64url = (b) =>
  Buffer.from(b).toString('base64').replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '');

function makeCookie(secret, authority, ttlMs = 3600_000) {
  // cookieName 用「去掉端口」的 authority 算哈希，payload 里放带端口的
  const hostForKey = authority.replace(/:[0-9]+$/u, '');
  const name = 'dsh-auth-' + b64url(createHash('sha256').update(hostForKey).digest());
  const now = Date.now();
  const payload = { version: 1, authority, issuedAt: now, expiresAt: now + ttlMs };
  const body = b64url(Buffer.from(JSON.stringify(payload), 'utf8'));
  const sig = b64url(createHmac('sha256', secret).update(body).digest());
  return { name, value: `v1.${body}.${sig}` };
}

// ---- 调 RPC ----------------------------------------------------------------

async function rpc(port, method, payload) {
  const authority = `127.0.0.1:${port}`;
  const secret = loadSecret();
  const { name, value } = makeCookie(secret, authority);
  const req = { type: 'client-request', rpcId: randomUUID(), method, payload: { args: payload } };
  const res = await fetch(`http://${authority}/api/${method}`, {
    method: 'POST',
    headers: {
      cookie: `${name}=${value}`,
      'content-type': 'application/json',
      origin: `http://${authority}`,
    },
    body: JSON.stringify(req),
  });
  const text = await res.text();
  let parsed;
  try {
    parsed = JSON.parse(text);
  } catch {
    fail(`${method} 返回的不是 JSON（HTTP ${res.status}）：${text.slice(0, 200)}`);
  }
  if (parsed?.result?.ok === false) {
    const err = parsed.result.error;
    const e = new Error(`${err?.code}: ${err?.message}`);
    e.code = err?.code;
    e.details = err?.details;
    throw e;
  }
  return parsed?.result?.value;
}

// ---- 主流程 ----------------------------------------------------------------

async function main() {
  const port = await findPort();
  if (!port) fail('不知道 DSH Web 端口。用 --port 指定，或设 DSH_WEB_URL=http://127.0.0.1:<端口>。端口每次重启都会变（见过 62471、63248），别写死。');

  if (args.list || !args.say) {
    const value = await rpc(port, 'session/list', { _request: {} });
    const items = value?.items ?? [];
    if (args.json) {
      console.log(JSON.stringify(items.map((s) => ({
        sessionId: s.sessionId, running: s.running, blank: s.blank, cwd: s.cwd, updatedAt: s.updatedAt,
      })), null, 1));
      return;
    }
    for (const s of items) {
      const flag = s.running ? '▶' : ' ';
      console.log(`${flag} ${s.sessionId}  ${new Date(s.updatedAt).toLocaleString('zh-CN')}  ${s.cwd ?? ''}`);
    }
    if (!args.list) console.log('\n（只列了会话。要投消息：--say "内容"）');
    return;
  }

  // 找目标会话
  // 2026-11-14 修：原来 `items.find(s => s.running) ?? items[0]`，我在跑 subagent 的时候
  // running 的是子代理的会话，poke 投给了子代理 → 报
  //   agent-busy: session "a06904d0-..." is owned by subagent routing（exit 2，消息丢了）
  // 主会话的 sessionId 形如 session-4fba036e-...；子代理是裸 uuid。所以先按前缀挑主子，
  // 挑不到才退回原来的逻辑。
  let sessionId = args.session;
  if (!sessionId) {
    const value = await rpc(port, 'session/list', { _request: {} });
    const items = value?.items ?? [];
    const isMain = (s) => /^session-/.test(String(s.sessionId || ''));

    // 优先投给钉住的会话。DSH 里所有窗口的 cwd 都是 default-workspace、title 都是
    // 「(无标题)」，靠列表本身分不出「抖音接收窗口」和「PS 项目窗口」—— 19:24 那条
    // 私信就是这么投到 PS 窗口去的。所以改成显式钉：见 tools/dy-pin.mjs。
    const pinned = readPinnedSession();
    if (pinned) {
      if (items.some((s) => s.sessionId === pinned)) {
        sessionId = pinned;
      } else {
        // 钉住的窗口关了或会话被删。退回自动挑，但一定要留痕，否则又会悄悄投错人。
        console.error(
          `[dy-wake] 警告：钉住的会话 ${pinned} 已不在列表里（窗口关了或会话被删），退回自动挑。` +
            `请在正确的窗口里重跑 node tools/dy-pin.mjs --here`,
        );
      }
    }

    if (!sessionId) {
      const picked = items.find((s) => isMain(s) && s.running)
        ?? items.find((s) => isMain(s) && !s.blank)
        ?? items.find(isMain)
        ?? items.find((s) => s.running)
        ?? items[0];
      if (!picked) fail('没有任何会话');
      sessionId = picked.sessionId;
    }
  }

  const request = {
    requestId: randomUUID(),
    sessionId,
    mode: args.mode === 'steer' ? 'steer' : 'queue',
    content: [{ type: 'text', text: args.say }],
    clientTimeZone: 'Asia/Shanghai',
  };

  try {
    const value = await rpc(port, 'session/prompt', { request });
    console.log(`[dy-wake] 已投递 → ${sessionId}（${request.mode}）`);
    if (args.json) console.log(JSON.stringify(value, null, 1));
  } catch (e) {
    if (String(e.code || '').includes('busy') || /running/i.test(e.message)) {
      console.error('[dy-wake] 会话正在跑，消息已排队：' + e.message);
      process.exit(2);
    }
    fail(e.message + (e.details ? '\n' + JSON.stringify(e.details) : ''));
  }
}

main().catch((e) => fail(e?.stack || String(e)));
