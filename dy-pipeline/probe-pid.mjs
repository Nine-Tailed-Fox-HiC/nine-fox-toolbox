// 进程探活 —— Windows 上 process.kill(pid, 0) 不可靠，这里补一层。
//
// 为什么不能只靠 kill(pid, 0)：
//   - 它只能区分「有权限发信号」和「抛错」。Windows 上 detached 出来的孤儿进程、
//     跨会话进程、权限不足时 OpenProcess 返回 ERROR_ACCESS_DENIED，Node 映射成 EPERM。
//     原来的写法 catch 一律判死，把活着但发不了信号的进程当成死了。
//   - 后果不是「少报一个状态」这么轻：dy-boot 会因此认为钩子没跑、再 spawn 一个，
//     于是同时有两条钩子在采样、两个进程抢同一个 pid 文件。
//
// 判据（从严到宽）：
//   1. kill(pid, 0) 没抛错                         → 活
//   2. 抛 EPERM / EACCES                           → 活（进程在，只是发不了信号）
//   3. 抛 ESRCH                                    → 查 tasklist 复核，tasklist 说没有才判死
//   4. pid 不是正整数 / 0 / 1（系统进程）            → 死
//   5. 上面都没结论（tasklist 不可用等）            → 判活并标 unknown
//      —— 宁可少开一个实例，也不要多开一个。多开的代价是双份采样、双份叫醒。

import { execFile } from 'node:child_process';

const IS_WIN = process.platform === 'win32';

function run(cmd, argv, timeoutMs = 6000) {
  return new Promise((resolve) => {
    execFile(cmd, argv, { windowsHide: true, timeout: timeoutMs, encoding: 'utf8' }, (err, stdout) => {
      resolve({ code: err ? (typeof err.code === 'number' ? err.code : 1) : 0, out: String(stdout || '') });
    });
  });
}

/** tasklist 查一个 pid 是否存在。返回 true / false / null（查不了）。 */
async function tasklistHas(pid) {
  if (!IS_WIN) return null;
  const { out } = await run('tasklist.exe', ['/FI', `PID eq ${pid}`, '/NH', '/FO', 'CSV']);
  // 没有匹配时输出是 "信息: 没有运行的任务匹配指定标准。" 或者英文版 "INFO: No tasks are running..."
  if (/INFO:|信息:/.test(out)) return false;
  // 有匹配时是一行 CSV，第一个字段是带引号的映像名
  return /^"[^"]+","?\d+/m.test(out) || out.includes(`"${pid}"`);
}

/**
 * 探活。
 * @param {number|string} rawPid
 * @returns {Promise<{alive: boolean, reason: string, checked: string[]}>}
 */
export async function probePid(rawPid) {
  const pid = Number(rawPid);
  const checked = [];

  if (!Number.isInteger(pid) || pid <= 1) {
    return { alive: false, reason: `pid 无效（${rawPid}）`, checked };
  }

  // 第一层：kill 0
  try {
    process.kill(pid, 0);
    checked.push('kill0:ok');
    return { alive: true, reason: 'kill(pid,0) 通过', checked };
  } catch (e) {
    const code = e && e.code;
    checked.push(`kill0:${code || 'unknown'}`);
    if (code === 'EPERM' || code === 'EACCES') {
      // 进程活着，只是我们发不了信号
      return { alive: true, reason: `${code}（进程在，但无信号权限）`, checked };
    }
    if (code !== 'ESRCH') {
      // 其他错误（EINVAL 之类）不构成死亡证据
      const tl = await tasklistHas(pid);
      checked.push(`tasklist:${tl === null ? 'n/a' : tl}`);
      if (tl === true) return { alive: true, reason: `kill0 抛 ${code}，tasklist 说有`, checked };
      if (tl === false) return { alive: false, reason: `kill0 抛 ${code}，tasklist 说没有`, checked };
      return { alive: true, reason: `kill0 抛 ${code}，无法复核，按活处理`, checked };
    }
  }

  // 第二层：kill 说 ESRCH，Windows 上用 tasklist 复核
  const tl = await tasklistHas(pid);
  checked.push(`tasklist:${tl === null ? 'n/a' : tl}`);
  if (tl === true) return { alive: true, reason: 'kill0 抛 ESRCH，但 tasklist 说有（不可靠的 ESRCH）', checked };
  if (tl === false) return { alive: false, reason: 'kill0 抛 ESRCH，tasklist 也说没有', checked };
  return { alive: true, reason: 'kill0 抛 ESRCH，无法用 tasklist 复核，按活处理', checked };
}

/**
 * 枚举命令行里含某个脚本名的 node 进程。
 * 用途：dy-boot 拉起钩子之前先看有没有已经在跑的，别凭一个可能错的 pid 文件判断。
 *
 * Windows 上 tasklist 拿不到命令行，只能走 CIM（PowerShell）。慢（约 0.5–1.5 秒），
 * 但只在 boot 时调一次，可以接受。
 *
 * @param {string} needle 脚本文件名片段，例如 'dy-hook.mjs'
 * @returns {Promise<number[]>} 命中的 pid，失败返回空数组
 */
export async function findNodeByScript(needle) {
  if (!IS_WIN) {
    const { out } = await run('ps', ['-eo', 'pid=,args=']);
    return out
      .split('\n')
      .filter((line) => line.includes('node') && line.includes(needle))
      .map((line) => Number(line.trim().split(/\s+/)[0]))
      .filter((n) => Number.isInteger(n) && n > 1);
  }

  // 单引号包 needle 防注入；needle 本身只该是脚本名，不含引号
  const safe = String(needle).replace(/[^A-Za-z0-9._-]/g, '');
  // 必须拼成一条语句：PowerShell -Command 收到多段拼接时，若少了分隔符会把
  // "$ErrorActionPreference=..." 和后面的 Get-CimInstance 粘成一个无效表达式，
  // 结果静默返回空数组 —— 表现就是「明明有进程却找不到」。
  const script =
    '$ErrorActionPreference="SilentlyContinue"; ' +
    'Get-CimInstance Win32_Process -Filter "Name=\'node.exe\'" ' +
    `| Where-Object { $_.CommandLine -like '*${safe}*' } ` +
    '| Select-Object -ExpandProperty ProcessId';

  const { out } = await run(
    'powershell.exe',
    ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', script],
    15000,
  );
  return out
    .split('\n')
    .map((line) => Number(line.trim()))
    .filter((n) => Number.isInteger(n) && n > 1);
}
