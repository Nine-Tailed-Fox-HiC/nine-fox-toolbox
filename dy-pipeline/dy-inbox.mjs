#!/usr/bin/env node
/**
 * dy-inbox.mjs —— 收件箱。钩子往里投，定时任务往外搬。
 *
 * 收件箱 = runtime/dy-inbox.json
 *   pending: 还没汇报过的新分享
 *   acked:   已经汇报过的（留最近 200 条做去重）
 *
 * 用法：
 *   node tools/dy-inbox.mjs --peek       有活就打印清单；没活打印 EMPTY
 *   node tools/dy-inbox.mjs --peek --json
 *   node tools/dy-inbox.mjs --ack <id>[,<id>...]  只归档这几条（推荐）
 *   node tools/dy-inbox.mjs --ack        把 pending 全部移进 acked（兼容旧规程，会连没做完的一起清）
 *   node tools/dy-inbox.mjs --count      只打印条数
 *   node tools/dy-inbox.mjs --clear      清空 everything（重置用）
 */

import { readFile, writeFile, mkdir } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
// DY_INBOX 只给测试用：指到临时文件，别碰真实收件箱。
const INBOX = process.env.DY_INBOX || path.join(ROOT, 'runtime', 'dy-inbox.json');

function parseArgs(argv) {
  const out = { peek: false, ack: false, ackIds: [], count: false, clear: false, json: false };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--peek') out.peek = true;
    else if (a === '--ack') {
      out.ack = true;
      // --ack 后面紧跟的不是 -- 开头，就当成 id 列表（支持逗号分隔多个）
      const next = argv[i + 1];
      if (next && !next.startsWith('--')) {
        out.ackIds = next
          .split(',')
          .map((s) => s.trim())
          .filter(Boolean);
        i += 1;
      }
    } else if (a === '--count') out.count = true;
    else if (a === '--clear') out.clear = true;
    else if (a === '--json') out.json = true;
  }
  return out;
}

async function readBox() {
  try {
    const j = JSON.parse(await readFile(INBOX, 'utf8'));
    return { pending: Array.isArray(j.pending) ? j.pending : [], acked: Array.isArray(j.acked) ? j.acked : [] };
  } catch {
    return { pending: [], acked: [] };
  }
}

async function writeBox(box) {
  await mkdir(path.dirname(INBOX), { recursive: true });
  await writeFile(INBOX, JSON.stringify(box, null, 2), 'utf8');
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const box = await readBox();

  if (args.clear) {
    await writeBox({ pending: [], acked: [] });
    console.log('收件箱已清空。');
    return 0;
  }

  if (args.ack) {
    // 带 id：只归档匹配的那几条，其余留在 pending。规程要求每处理完一条 ack 一条，
    // 批量清会把还没汇报的条目一起冲掉（2026-11-14 之前一直是全清，靠人工记着别多点）。
    if (args.ackIds.length > 0) {
      const want = new Set(args.ackIds.map(String));
      const moved = box.pending.filter((w) => want.has(String(w.awemeId)));
      const stay = box.pending.filter((w) => !want.has(String(w.awemeId)));
      const movedIds = new Set(moved.map((w) => String(w.awemeId)));
      const missing = args.ackIds.filter((id) => !movedIds.has(String(id)));
      await writeBox({ pending: stay, acked: [...box.acked, ...moved].slice(-200) });
      console.log(`已归档 ${moved.length} 条，pending 剩余 ${stay.length} 条。`);
      if (missing.length > 0) console.log(`未匹配到（可能已归档或 id 不对）：${missing.join(', ')}`);
      return 0;
    }
    // 不带 id：保持旧口径，全部归档
    const n = box.pending.length;
    await writeBox({ pending: [], acked: [...box.acked, ...box.pending].slice(-200) });
    console.log(`已归档 ${n} 条（全部）。`);
    return 0;
  }

  if (args.count) {
    console.log(String(box.pending.length));
    return 0;
  }

  if (args.peek) {
    if (box.pending.length === 0) {
      console.log('EMPTY');
      return 0;
    }
    if (args.json) {
      console.log(JSON.stringify({ count: box.pending.length, pending: box.pending }, null, 2));
      return 0;
    }
    console.log(`PENDING ${box.pending.length}`);
    for (const w of box.pending) {
      const st = w.statistics ? `赞${w.statistics.digg} 评${w.statistics.comment} 藏${w.statistics.collect}` : '';
      console.log(`- ${w.awemeId}  ${w.author ?? ''}  ${st}  ${w.at ?? ''}`);
      if (w.desc) console.log(`  ${String(w.desc).slice(0, 160)}`);
      if (w.chapterAbstract) console.log(`  章节摘要: ${String(w.chapterAbstract).slice(0, 220)}`);
      if (w.url) console.log(`  ${w.url}`);
    }
    return 0;
  }

  // 没给参数：当 peek 用
  console.log(box.pending.length === 0 ? 'EMPTY' : `PENDING ${box.pending.length}`);
  return 0;
}

main().then((c) => process.exit(c)).catch((e) => {
  console.error('[dy-inbox]', e && e.message ? e.message : e);
  process.exit(1);
});
