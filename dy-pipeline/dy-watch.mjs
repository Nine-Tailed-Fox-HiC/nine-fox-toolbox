#!/usr/bin/env node
/**
 * dy-watch.mjs —— 增量轮询：私信里有没有「新分享」。
 *
 * 它自己不做抖音操作，只是把 dy-chat.mjs 跑一遍，拿回 aweme_id 列表，
 * 跟本地基线（runtime/chat-seen.json）比对，只报没见过的那些。
 *
 * 用法：
 *   node tools/dy-watch.mjs                      # 查最新会话（默认第 1 个），报新增，并更新基线
 *   node tools/dy-watch.mjs --name <owner>          # 按昵称找会话
 *   node tools/dy-watch.mjs --conv 0:1:xx:yy     # 指定会话 id
 *   node tools/dy-watch.mjs --dry                # 只报新增，不更新基线（调试用）
 *   node tools/dy-watch.mjs --reset              # 清空基线，下次全量重报
 *   node tools/dy-watch.mjs --json               # 机读
 *
 * 退出码：0 正常；1 取数失败（不会动基线，避免网络抖动把历史当成新内容重报一遍）。
 *
 * 输出（非 json）：
 *   NEW 2
 *   - 7704976244818873636  𝑹𝒉𝒚𝒎-𝑨𝑰  赞7112 评215 藏8494
 *     逆向圈又炸了！比REA还离谱的新工具！…
 *   或
 *   NO_NEW  (基线 2 条)
 */

import { spawn } from 'node:child_process';
import { readFile, writeFile, mkdir } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

// 注意：不能用 new URL(import.meta.url).pathname —— 中文目录会被 percent-encode，
// 拼出来的 cwd 不存在，spawn 直接 ENOENT。
const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
const STATE = path.join(ROOT, 'runtime', 'chat-seen.json');

function parseArgs(argv) {
  const out = { name: '', conv: '1', json: false, dry: false, reset: false, state: STATE };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--name') out.name = String(argv[++i] ?? '');
    else if (a === '--conv') out.conv = String(argv[++i] ?? '');
    else if (a === '--json') out.json = true;
    else if (a === '--dry') out.dry = true;
    else if (a === '--reset') out.reset = true;
    else if (a === '--state') out.state = path.resolve(ROOT, String(argv[++i] ?? ''));
  }
  return out;
}

/** 跑 dy-chat.mjs，让它把结果落文件再读回来。
 *  为什么不直接解析 stdout：Windows 下子进程管道的编码会抖，中文标题会变成「涔濆熬」这种乱码。
 *  走文件（显式 utf8 读写）没有这个问题。 */
async function runDyChat(args) {
  const tmp = path.join(ROOT, 'runtime', 'chat-last.json');
  return new Promise((resolve) => {
    const argv = [path.join(HERE, 'dy-chat.mjs'), '--out', tmp, '--wait', '4500'];
    if (args.name !== '') argv.push('--name', args.name);
    else argv.push('--conv', args.conv);
    const child = spawn(process.execPath, argv, {
      cwd: ROOT,
      windowsHide: true,
      stdio: ['ignore', 'ignore', 'pipe'],
    });
    let err = '';
    child.stderr.setEncoding('utf8');
    child.stderr.on('data', (d) => { err += d; });
    child.on('close', async (code) => {
      try {
        const raw = await readFile(tmp, 'utf8');
        resolve({ code, payload: JSON.parse(raw), stderr: err });
      } catch (ex) {
        resolve({ code, payload: null, stderr: `${err}\nread ${tmp}: ${ex.message}` });
      }
    });
    child.on('error', (ex) => resolve({ code: -1, payload: null, stderr: String(ex.message) }));
  });
}

async function readState(file) {
  try {
    const raw = await readFile(file, 'utf8');
    const j = JSON.parse(raw);
    if (Array.isArray(j.ids)) return j;
    return { ids: [], keys: {}, updatedAt: null };
  } catch {
    return { ids: [], keys: {}, updatedAt: null };
  }
}

async function writeState(file, state) {
  await mkdir(path.dirname(file), { recursive: true });
  await writeFile(file, JSON.stringify(state, null, 2), 'utf8');
}

async function main() {
  const args = parseArgs(process.argv.slice(2));

  if (args.reset) {
    await writeState(args.state, { ids: [], keys: {}, updatedAt: new Date().toISOString() });
    console.log('基线已清空，下次运行会把现有内容全量重报。');
    return 0;
  }

  const res = await runDyChat(args);
  if (res.payload === null) {
    console.error('[dy-watch] 取数失败，基线未改动');
    if (res.stderr.trim() !== '') console.error(res.stderr.trim().slice(-800));
    return 1;
  }

  const ids = Array.isArray(res.payload.awemeIds) ? res.payload.awemeIds.map(String) : [];
  const works = Array.isArray(res.payload.works) ? res.payload.works : [];
  const byId = new Map(works.map((w) => [String(w.awemeId), w]));

  const state = await readState(args.state);
  const known = new Set(state.ids);

  // 基线不存在（首次运行 / 刚 --reset）：把这批当历史，不报。
  const firstRun = state.ids.length === 0;
  const fresh = firstRun ? [] : ids.filter((id) => !known.has(id));

  // 抖音 web 私信对某些分享卡片只渲染「暂不支持该消息类型展示 / 请到抖音手机端查看」，
  // 页面上一个 aweme_id 都不留。这种消息不会进 awemeIds，只能靠占位符数量判断。
  // 数量比上次多，说明又来了一条读不到的分享。
  const unsupportedCount = Number(res.payload.unsupportedCount ?? 0);
  const prevUnsupported = Number(state.unsupportedCount ?? 0);
  const newUnsupported = firstRun ? 0 : Math.max(0, unsupportedCount - prevUnsupported);

  if (!args.dry) {
    const merged = Array.from(new Set([...ids, ...state.ids]));
    await writeState(args.state, {
      ids: merged,
      keys: state.keys ?? {},
      updatedAt: new Date().toISOString(),
      conversationId: res.payload.conversationId ?? null,
      matchedBy: res.payload.matchedBy ?? null,
      unsupportedCount,
    });
  }

  const detail = fresh.map((id) => {
    const w = byId.get(id) ?? {};
    return {
      awemeId: id,
      author: w.author ?? '',
      desc: String(w.desc ?? '').replace(/\s+/g, ' ').trim(),
      chapterAbstract: w.chapterAbstract ?? '',
      statistics: w.statistics ?? null,
      url: w.url ?? `https://www.douyin.com/video/${id}`,
    };
  });

  // 读不到的分享卡片原本只写一行日志，主线根本不知道来过东西。
  // 补一条合成项进收件箱，让「有没有新东西」这件事不漏；内容本身仍要靠手机端补。
  if (newUnsupported > 0) {
    detail.push({
      awemeId: `unsupported-${unsupportedCount}-${Date.now()}`,
      kind: 'unsupported',
      author: '',
      desc: `抖音 web 端不渲染的分享卡片（累计第 ${unsupportedCount} 个）。常见于「分享某条评论」「分享直播间」「分享商品」。web 端整张卡片只有「暂不支持该消息类型展示 / 请到抖音手机端查看」，一个 id 都不留。`,
      chapterAbstract: '',
      statistics: null,
      url: null,
    });
  }

  if (args.json) {
    console.log(JSON.stringify({
      status: firstRun
        ? 'baseline'
        : (detail.length > 0 ? 'new' : 'none'),
      fresh: detail,
      unreadable: newUnsupported,
      unsupportedCount,
      total: ids.length,
      baseline: firstRun ? ids.length : state.ids.length,
      conversationId: res.payload.conversationId ?? null,
      matchedBy: res.payload.matchedBy ?? null,
      firstRun,
    }, null, 2));
    return 0;
  }

  if (firstRun) {
    console.log(`基线已建立：${ids.length} 条历史分享已记住，从现在起只报新增。`);
    return 0;
  }
  if (fresh.length === 0) {
    const t = new Date().toLocaleTimeString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai' });
    console.log(`NO_NEW  (${t}  基线 ${state.ids.length} 条 / 本次会话 ${ids.length} 条)`);
    return 0;
  }

  console.log(`NEW ${fresh.length}`);
  for (const w of detail) {
    const st = w.statistics ? `赞${w.statistics.digg} 评${w.statistics.comment} 藏${w.statistics.collect}` : '';
    console.log(`- ${w.awemeId}  ${w.author}  ${st}`);
    if (w.desc !== '') console.log(`  ${w.desc.slice(0, 140)}`);
    if (w.chapterAbstract !== '') console.log(`  章节摘要: ${w.chapterAbstract.slice(0, 180)}`);
    console.log(`  读正文: node tools/dy-read.mjs ${w.url}`);
  }
  return 0;
}

main().then((c) => process.exit(c)).catch((e) => {
  console.error('[dy-watch]', e && e.message ? e.message : e);
  process.exit(1);
});
