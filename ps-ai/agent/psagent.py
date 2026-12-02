#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
psagent — Photoshop 外挂宿主 / JSON-RPC 2.0 桥
端口 8771 · 协议 psp/1

职责：
  1) 把外部请求翻译成 ExtendScript（.jsx），交给 ps-run.ps1 在 Photoshop 里执行
  2) 提供文档/图层/选区的结构化读写
  3) 把 AI 请求转发到本地 AI 桥（8770）

设计原则：本进程永不依赖 Photoshop 的 COM 对象常驻，PS 崩了重启即可继续。
"""
import json
import ctypes
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 2026-11-26 加：插件安装与在线更新（纯标准库，见 agent/updater.py）
try:
    import updater as _updater
except Exception as _e_upd:            # 缺这个文件也不该让整个 agent 起不来
    _updater = None
    _UPD_ERR = str(_e_upd)
else:
    _UPD_ERR = None

# ──────────────────────────────────────────────────────────────────────
# 可移植路径解析（2026-11-19 加）
#
# 这个包要能装到任何一台 Windows 上、PS 装在任意盘、用任意 Python 跑。
# 所以这里不写死任何绝对路径，全部按下面顺序解析：
#   1) 环境变量（YG_PS_EXE / YG_PYTHON / YG_HOME）
#   2) 包根下的 config.json
#   3) 自动探测（注册表 / 常见安装目录 / sys.executable）
# 探测结果会在首次解析时写回 config.json，人工可以直接改那个文件。
# ──────────────────────────────────────────────────────────────────────
_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("YG_HOME") or os.path.abspath(
    os.path.join(_HERE, os.pardir))
CONFIG_PATH = os.path.join(ROOT, "config.json")
_CFG_CACHE = [None]


def _load_config():
    """读 config.json（没有就返回空 dict，不抛）。"""
    if _CFG_CACHE[0] is not None:
        return _CFG_CACHE[0]
    d = {}
    try:
        with io.open(CONFIG_PATH, "r", encoding="utf-8") as f:
            d = json.load(f) or {}
    except Exception:
        d = {}
    _CFG_CACHE[0] = d
    return d


def _save_config(key, value):
    """把探测到的值写回 config.json（失败静默，不影响主流程）。"""
    try:
        d = _load_config()
        if d.get(key) == value:
            return
        d[key] = value
        with io.open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        _CFG_CACHE[0] = d
    except Exception:
        pass


def _probe_ps_exe():
    """找 Photoshop.exe：注册表优先，其次常见安装目录。"""
    # a) 注册表 Adobe Photoshop\<version>\ApplicationPath
    try:
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY, 0):
                try:
                    k = winreg.OpenKey(hive, r"SOFTWARE\Adobe\Photoshop",
                                       0, winreg.KEY_READ | view)
                except Exception:
                    continue
                try:
                    n = winreg.QueryInfoKey(k)[0]
                    names = []
                    for i in range(n):
                        try:
                            names.append(winreg.EnumKey(k, i))
                        except Exception:
                            break
                    # 版本号大的优先（"210.0" > "200.0"）
                    names.sort(key=lambda s: [int(x) for x in s.split(".") if x.isdigit()] or [0],
                               reverse=True)
                    for nm in names:
                        try:
                            sk = winreg.OpenKey(k, nm)
                            ap = winreg.QueryValueEx(sk, "ApplicationPath")[0]
                        except Exception:
                            continue
                        exe = os.path.join(ap, "Photoshop.exe")
                        if os.path.isfile(exe):
                            return exe
                finally:
                    try:
                        winreg.CloseKey(k)
                    except Exception:
                        pass
    except Exception:
        pass
    # b) 常见目录
    import glob
    cands = []
    for drive in ("C:", "D:", "E:", "S:", "A:"):
        cands += glob.glob(os.path.join(drive, os.sep, "Program Files", "Adobe",
                                        "Adobe Photoshop *", "Photoshop.exe"))
        cands += glob.glob(os.path.join(drive, os.sep, "Program Files (x86)", "Adobe",
                                        "Adobe Photoshop *", "Photoshop.exe"))
        cands += glob.glob(os.path.join(drive, os.sep, "*", "Adobe Photoshop *",
                                        "Photoshop.exe"))
    cands = [c for c in cands if os.path.isfile(c)]
    if not cands:
        return ""
    cands.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return cands[0]


def resolve_ps_exe():
    """PS 可执行文件路径。环境变量 > config.json > 注册表 > 常见目录。"""
    env = os.environ.get("YG_PS_EXE")
    if env and os.path.isfile(env):
        return env
    cfg = (_load_config().get("ps_exe") or "").strip()
    if cfg and os.path.isfile(cfg):
        return cfg
    found = _probe_ps_exe()
    if found:
        _save_config("ps_exe", found)
    return found


def resolve_python():
    """跑本进程的解释器 —— 不需要探测，sys.executable 就是。"""
    env = os.environ.get("YG_PYTHON")
    if env and os.path.isfile(env):
        return env
    return sys.executable or "python"


def resolve_data_dir():
    """可写的运行数据目录（日志/临时/导出）。默认 <包根>\\数据。"""
    env = os.environ.get("YG_DATA")
    if env:
        d = env
    else:
        d = (_load_config().get("data_dir") or "").strip() or os.path.join(ROOT, "数据")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        d = os.path.join(ROOT, "数据")
        try:
            os.makedirs(d, exist_ok=True)
        except Exception:
            pass
    return d


_PS_RUN_CANDIDATES = [
    os.path.join(ROOT, "ps-run.ps1"),
    os.path.join(_HERE, "ps-run.ps1"),
    os.path.join(_HERE, os.pardir, "tools", "ps-run.ps1"),
]
PS_RUN = next((p for p in _PS_RUN_CANDIDATES if os.path.isfile(p)), _PS_RUN_CANDIDATES[0])
JSX_DIR = os.path.join(ROOT, "ps")
AI_BASE = "http://127.0.0.1:8770"
# 2026-11-26 加：同一份代码要同时支持两个发行版 ——
#   完整版「Ps-AI优化」有 ai/ 目录（server.py + 四个 onnx 模型，约 307 MB）
#   纯净版删掉整个 ai/ 目录（只剩 Photoshop 桥，约 1.5 MB）
# 判定只认 ai/server.py 在不在，不看 config.json，因为用户可能手动把 ai 目录挪进来。
AI_SERVER = os.path.join(ROOT, "ai", "server.py")
AI_INSTALLED = os.path.isfile(AI_SERVER)
_AI_PURE_HINT = (
    "这个包是「纯净版」，没有装 PS-AI 优化模块。"
    "AI 去背 / 放大 / 补图 / 抠图合成是独立插件包（装Ps-AI优化.exe），装进本包就能用。"
    "三种装法任选：① 调 plugin.install 传 zip 路径；② PS 里 文件 → 脚本 → 装PS-AI插件；"
    "③ 命令行 装插件.cmd <zip 路径>。装完 edition 会从 pure 变成 full。"
)
PORT = 8771

# ---------- 单实例（2026-11-14）----------
# 为什么要有：YG-PSAgent 计划任务和手动 restart-agent.cmd 会同时拉起两个 psagent，
# 抢 8771 时后一个要么 Address already in use 直接崩，要么绑不上也不退出、变成占着端口的僵尸。
# 两道闸：① 不带 SO_REUSEADDR 的 bind 探端口（要独占；Windows 上设了反而允许两个进程重复绑）
#        ② 文件锁兜底，挡住「两个进程同时通过①」的竞态。两道都过不去 → 打印一行 → exit(0)。
_STARTED = time.time()                      # 进程启动 unix 秒，/ping 报 uptime 用
# 2026-11-26 修：原来写死一个固定盘符下的缓存目录 —— 换台机器根本没这个目录，
# 单实例锁直接失效，两个 psagent 能同时绑 8771。改成系统临时目录，任何 Windows 都有。
LOCK_FILE = os.path.join(tempfile.gettempdir(), "psagent.lock")
CAPABILITY_FILE = os.path.join(ROOT, "mcp", "capability.json")
AGENT_VERSION = "2.7.0"                       # 唯一真源：/health 引用它，tools/check_capability.py 也读它
_PORT_LOCKED = False                        # 本进程是否抢到了 8771
_LOCK_HANDLE = None                         # 锁文件句柄：必须活到进程结束，别被 GC 回收
try:
    import msvcrt                           # 仅 Windows 有
except ImportError:                         # 非 Windows 上退化成纯端口独占
    msvcrt = None

# Generator 通道：PS 启动时会在进程内拉起 node 插件，监听 8772，可直接跑 ExtendScript。
# 实测（2026-11-14）：/exec 建文档 1,320 ms、中文文字层 3,794 ms、导出 PNG 4,250 ms，全程不抢前台。
GEN_URL = os.environ.get("YG_GEN_URL") or "http://127.0.0.1:8772"
GEN_STATE = {"ok": None, "at": 0.0, "err": "", "info": {}}

# ---------- ExtendScript 片段 ----------
JSX_APP_INFO = """
var d = { name: app.name, version: app.version, build: (app.build || '') + '',
          locale: app.locale, docs: app.documents.length };
var r = 'PSAPP:' + encodeURIComponent(d.name) + ';' + d.version + ';' + d.locale + ';' + d.docs;
r;
"""

JSX_DOC_LIST = """
var out = [];
for (var i = 0; i < app.documents.length; i++) {
  var d = app.documents[i];
  var p = '';
  try { p = d.fullName.fsName; } catch (e8103) { p = ''; }
  out.push({ i: i, name: d.name, w: d.width.as('px'), h: d.height.as('px'),
             res: d.resolution, mode: d.mode.toString(), path: p, saved: p !== '' });
}
'DOCLIST:' + encodeURIComponent(JSON.stringify(out));
"""

JSX_DOC_GET = """
// 豆包 N1：原来恒读 app.activeDocument，doc.get / layer.list 传 index、name 都被忽略。
// 现在按 index / name 先切活动文档再读，读完把原活动文档还原；读不到就退回活动文档并在
// switched=false 里如实反映。__IDX__ 为 -1 表示不按序号，__NAME__ 为空串表示不按名字。
var __IDX__ = __IDX_VAL__;
var __NAME__ = __NAME_VAL__;
var prev = app.activeDocument;
var d = prev;
var switched = false;
var targetNote = '';
try {
  if (__IDX__ >= 0) {
    if (__IDX__ < app.documents.length) { d = app.documents[__IDX__]; }
    else { targetNote = 'index ' + __IDX__ + ' 越界（共 ' + app.documents.length + ' 个），已退回活动文档'; }
  } else if (__NAME__ !== '') {
    var hit = null;
    for (var k = 0; k < app.documents.length; k++) {
      if (app.documents[k].name === __NAME__) { hit = app.documents[k]; break; }
    }
    if (hit !== null) { d = hit; }
    else { targetNote = '没有名为 ' + __NAME__ + ' 的文档，已退回活动文档'; }
  }
  if (d !== prev) { app.activeDocument = d; switched = true; }
} catch (eSw) { targetNote = '切换活动文档失败：' + eSw; }
var layers = [];
// 豆包体检报告 P1-4：本构建 DOM 的 layer.clipped 恒 undefined，ActionManager 的 clipping 键
// 直接报「该功能可能无法在这个版本的 Photoshop 中使用」。实测可用的名字是 layer.grouped（boolean）。
// 三个都试一遍，从便宜到贵，读不到就回 null，绝不抛错。
for (var i = 0; i < d.layers.length; i++) {
  var l = d.layers[i];
  var clipped = null;
  try { if (l.grouped !== undefined) { clipped = !!l.grouped; } } catch (eGrp) { }
  if (clipped === null) { try { if (l.clipped !== undefined) { clipped = !!l.clipped; } } catch (eCl) { } }
  // 豆包 P1-2 补：某些 PSD（含调整层的剪贴）DOM 读不到，用 ActionManager 的 Grup 键兜底。
  // 实测造一个 grouped=true 的层，DOM 与 AM 都回 true；反过来只要任一条为 true 就是剪贴。
  if (clipped !== true) {
    try {
      var refC = new ActionReference();
      refC.putIdentifier(charIDToTypeID('Lyr '), l.id);
      var dscC = executeActionGet(refC);
      if (dscC.hasKey(charIDToTypeID('Grup')) && dscC.getBoolean(charIDToTypeID('Grup'))) { clipped = true; }
    } catch (eAmC) { }
  }
  var adj = null;
  try { adj = String(l.kind); } catch (eAdj) { adj = null; }
  var isGroup = false;
  try { isGroup = (l.typename === 'LayerSet'); } catch (eG2) { }
  layers.push({ i: i, name: l.name, kind: l.typename, adj: adj, clipped: clipped, group: isGroup,
                vis: l.visible, op: l.opacity,
                blend: l.blendMode.toString(), bounds: l.bounds ? [l.bounds[0].as('px'), l.bounds[1].as('px'), l.bounds[2].as('px'), l.bounds[3].as('px')] : null });
}
var sel = false, sb = null;
try { sb = d.selection.bounds; sel = true; } catch (e) { }
var pth = '';
try { pth = d.fullName.fsName; } catch (e8103) { pth = ''; }
var dep = String(d.bitsPerChannel);
try { dep = dep.split('.').pop(); } catch (eDep) { }
var info = { name: d.name, w: d.width.as('px'), h: d.height.as('px'), res: d.resolution,
             mode: d.mode.toString(), depth: dep, layers: layers,
             hasSelection: sel,
             selBounds: sb ? [sb[0].as('px'), sb[1].as('px'), sb[2].as('px'), sb[3].as('px')] : null,
             historyStates: d.historyStates.length, path: pth, saved: pth !== '',
             switched: switched, target: d.name, activeBefore: prev.name,
             targetNote: targetNote,
             docCount: app.documents.length };
// 读完还原原活动文档，不给调用方留副作用（切换本身在 Generator 下也不刷新 UI，见 3.1）
try { if (switched) { app.activeDocument = prev; } } catch (eRs) { }
'DOCGET:' + encodeURIComponent(JSON.stringify(info));
"""


def _ps_exe() -> str:
    """**必须先试 Windows PowerShell 5.1**（.NET Framework）：`[Activator]::CreateInstance`
    访问 Photoshop 的 COM 在 5.1 上稳定（实测 744–839 ms）；在 pwsh 7（CoreCLR）上会挂住，
    而且本机 PATH 里可能混进豆包沙箱的 pwsh，导致行为不可预期。"""
    for cand in (r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
                 r"C:\Program Files\PowerShell\7\pwsh.exe"):
        if os.path.isfile(cand):
            return cand
    import shutil
    for cand in ("powershell", "pwsh"):
        p = shutil.which(cand)
        if p:
            return p
    raise RuntimeError("找不到 PowerShell 解释器")


def _dec(b: bytes) -> str:
    """PowerShell 在中文 Windows 上可能输出 GBK，按序尝试。"""
    for enc in ("utf-8", "gbk"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", "replace")


JS_SHIM = """
// ---- YG JSON shim：Photoshop 的 ExtendScript 是 ES3，没有原生 JSON ----
function __ygStr(v) {
  if (v === null || v === undefined) { return 'null'; }
  var t = typeof v;
  if (t === 'number') { return isFinite(v) ? String(v) : 'null'; }
  if (t === 'boolean') { return v ? 'true' : 'false'; }
  if (t === 'string') {
    var out = '', c, code;
    for (var i = 0; i < v.length; i++) {
      c = v.charAt(i); code = v.charCodeAt(i);
      if (c === '"') { out += '\\\\"'; }
      else if (c === '\\\\') { out += '\\\\\\\\'; }
      else if (code < 32) { out += '\\\\u' + ('0000' + code.toString(16)).slice(-4); }
      else { out += c; }
    }
    return '"' + out + '"';
  }
  if (v instanceof Array) {
    var a = [];
    for (var j = 0; j < v.length; j++) { a.push(__ygStr(v[j])); }
    return '[' + a.join(',') + ']';
  }
  if (t === 'object') {
    var o = [];
    for (var k in v) {
      if (v.hasOwnProperty(k)) { o.push(__ygStr(String(k)) + ':' + __ygStr(v[k])); }
    }
    return '{' + o.join(',') + '}';
  }
  return 'null';
}
if (typeof JSON === 'undefined') { JSON = {}; }
if (!JSON.stringify) { JSON.stringify = function (v) { return __ygStr(v); }; }
"""


PANEL_MARK = "YGPANEL_ERR"
UXP_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uxp.log")


def _wrap_for_panel(source: str) -> str:
    """把 JSX 包进 try/catch——evalScript 出错时只回 'EvalScript error.'，裹一层才能拿到真错误。
    ExtendScript 没有 JSON 对象，所以先注入 JS_SHIM。"""
    return (JS_SHIM + "\ntry {\n" + source + "\n} catch (e) { '" + PANEL_MARK +
            " ' + e.name + ': ' + e.message + ' @line ' + e.line }")


def _panel_alive(window: float = 6.0) -> bool:
    try:
        return (time.time() - PANEL_SEEN[0]) <= window
    except Exception:
        return False


COM_STATE = [None if os.environ.get("YG_COM") == "1" else False]
# 本机定论：绿色版 27.9.1 的 COM（Photoshop.Application）恒 0x80080005，不要再花 25 秒去探。
# 需要重试 COM 时设环境变量 YG_COM=1 再启动 psagent。
# 未设 YG_COM=1 时把时间戳推到远期：等价于"已探过且结果为不可用"，省掉每次 25 秒的探测。
COM_CHECKED_AT = [0.0 if os.environ.get("YG_COM") == "1" else (time.time() + 86400 * 365)]


def _com_probe(force=False):
    """探一次 COM 是否可用（本机绿色版恒 False），结果缓存 120 秒。"""
    now = time.time()
    if not force and COM_STATE[0] is not None and now - COM_CHECKED_AT[0] < 120:
        return COM_STATE[0]
    ok = False
    try:
        probe = ("$ErrorActionPreference='Stop';"
                 "$c=[Guid]'{2682BB05-0A88-430F-8614-EE4E60E6D916}';"
                 "$t=[Type]::GetTypeFromCLSID($c);"
                 "$o=[Activator]::CreateInstance($t);"
                 "$o.GetType().InvokeMember('DoJavaScript','InvokeMethod',$null,$o,@('app.version'))")
        p = subprocess.run([_ps_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", probe],
                           capture_output=True, timeout=25)
        ok = p.returncode == 0
    except Exception:
        ok = False
    COM_STATE[0] = ok
    COM_CHECKED_AT[0] = now
    return ok


def _gen_probe(force=False):
    """Generator 8772 探活。

    2026-11-25 修：原来缓存 20 秒。PS 忙的时候（`selection.toPath` 建路径、
    大图导出这类）`/health` 4 秒会超时，于是标成 ok=False 缓存 20 秒 ——
    这 20 秒里所有 run_jsx 都跳过 Generator 去走 COM，而 COM 在这台机器上
    拿不到，返回空串、再等 40 秒超时。表现就是回归跑到一半随机失败一次，
    每次多花 30 秒。失败的探活不该被缓存；成功的结果才值得记住。
    """
    now = time.time()
    if not force and GEN_STATE["ok"] is True and (now - GEN_STATE["at"]) < 20:
        return True
    if not force and GEN_STATE["ok"] is False and (now - GEN_STATE["at"]) < 2:
        return False
    try:
        with urllib.request.urlopen(GEN_URL + "/health", timeout=8) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        ok = bool(d.get("ok")) and bool(d.get("ps"))
        GEN_STATE.update({"ok": ok, "at": now, "err": "" if ok else "插件在但 PS 未就绪",
                          "info": {"pid": d.get("pid"), "calls": d.get("calls"),
                                   "uptime_s": d.get("uptimeSec"), "ps": d.get("ps"),
                                   "version": d.get("version")}})
        return ok
    except Exception as e:
        # 掉线原因要能说清：连不上 / 超时 / 返回不是 JSON，三种都是不同问题。
        msg = str(e)[:160]
        if "timed out" in msg.lower():
            msg = "探活超时（PS 主线程可能被模态框堵住）：" + msg
        elif "refused" in msg.lower() or "10061" in msg:
            msg = "端口未监听：Generator 插件没加载（PS 没启动，或插件被禁）：" + msg
        GEN_STATE.update({"ok": False, "at": now, "err": msg, "info": {}})
        return False


def _gen_call(source: str, timeout: int = 180) -> dict:
    """经 Generator 8772 在 PS 进程内执行 ExtendScript。注意它的 timeout 单位是**毫秒**。"""
    payload = json.dumps({"jsx": JS_SHIM + "\n" + source,
                          "timeout": int(max(5, min(int(timeout), 300)) * 1000)},
                         ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(GEN_URL + "/exec", data=payload,
                                 headers={"Content-Type": "application/json; charset=utf-8"},
                                 method="POST")
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=int(timeout) + 15) as r:
        d = json.loads(r.read().decode("utf-8", "replace"))
    ms = int((time.time() - t0) * 1000)
    if not d.get("ok"):
        return {"rc": 1, "out": "", "err": str(d.get("error") or "generator 执行失败"),
                "ms": ms, "via": "generator"}
    return {"rc": 0, "out": str(d.get("result") or ""), "err": "", "ms": ms, "via": "generator"}


LAST_COM = {"ok": None, "at": 0.0, "err": ""}


def run_jsx(source: str, timeout: int = 180) -> dict:
    # ---- 首选：CEP 面板进程内 evalScript（不走 COM，秒级） ----
    if _panel_alive():
        t0 = time.time()
        try:
            rep = _panel_enqueue(_wrap_for_panel(source), timeout)
            if isinstance(rep, dict):
                raw = rep.get("result")
                perr = rep.get("error") or ""
            else:
                raw, perr = rep, ""
            raw = "" if raw is None else str(raw)
            if perr:
                return {"rc": 1, "out": "", "err": str(perr), "ms": int((time.time() - t0) * 1000), "via": "panel"}
            if raw.startswith(PANEL_MARK):
                return {"rc": 1, "out": "", "err": raw[len(PANEL_MARK):].strip(),
                        "ms": int((time.time() - t0) * 1000), "via": "panel"}
            return {"rc": 0, "out": raw, "err": "", "ms": int((time.time() - t0) * 1000), "via": "panel"}
        except Exception as e:  # 面板超时就继续往下试
            _ = e
    # ---- 次选：Generator 8772（PS 进程内的 node 插件，不需要面板、不需要 COM、不抢前台） ----
    # 2026-11-25 修：探活失败不等于通道不能用 —— PS 忙的时候 `/health` 会超时，
    # 但 `/exec` 仍可能成功。所以探活失败时再直接试一次 exec，成功就继续用，
    # 别因为一次探活超时就把整轮调用推到 COM（COM 在这台机器上 40 秒才回来）。
    _gen_ok = _gen_probe()
    if not _gen_ok:
        try:
            _r0 = _gen_call(source, timeout)
            if _r0.get("rc") == 0:
                GEN_STATE.update({"ok": True, "at": time.time(), "err": ""})
                return _r0
        except Exception as _e0:
            GEN_STATE.update({"ok": False, "at": time.time(), "err": str(_e0)[:160]})
    if _gen_ok:
        try:
            return _gen_call(source, timeout)
        except Exception as e:
            GEN_STATE.update({"ok": False, "at": time.time(), "err": str(e)[:160]})
    # 面板不在、Generator 也不在：最后走 COM（ps-run.ps1 用 CLSID 直连，实测 744–839 ms）。
    # 2026-11-12 定论修正：清掉 %TEMP%\Photoshop Temp* 残留后 COM 稳定可用（183–261 ms）；
    # 残留存在时才会 80080005 卡 30 秒。所以不再预先禁用 COM —— 交给 ps-run.ps1 真试一次。
    if not os.path.isfile(PS_RUN):
        raise RuntimeError(f"找不到 {PS_RUN}")
    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
    tmp = os.path.join(tempfile.gettempdir(), f"psagent_{uuid.uuid4().hex[:8]}.jsx")
    with open(tmp, "w", encoding="utf-8-sig") as f:
        f.write(JS_SHIM + "\n" + source)
    t0 = time.time()
    # COM 自身在不通时 30 秒才返回，这里最多等 40 秒就掐断，别让调用方无限挂
    hard = min(int(timeout), 40)
    try:
        p = subprocess.run(
            [_ps_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", PS_RUN, "-Jsx", tmp],
            capture_output=True, timeout=hard,
        )
    except subprocess.TimeoutExpired:
        LAST_COM.update({"ok": False, "at": time.time(), "err": "COM 30 秒无响应（0x80080005 类）"})
        return {"rc": 1, "out": "", "err": f"COM 通道 {hard} 秒无响应：这台机器上 COM 是机会通道，多数时候拿不到；"
                                           f"要稳定执行请在 PS 里点一次 窗口(W) → 扩展 (旧版) → YG Agent",
                "ms": int((time.time() - t0) * 1000), "via": "com-timeout"}
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    LAST_COM.update({"ok": p.returncode == 0 and bool(p.stdout), "at": time.time(),
                     "err": "" if p.returncode == 0 else _dec(p.stderr or b"")[:200]})
    return {"rc": p.returncode, "out": _dec(p.stdout or b"").strip(), "err": _dec(p.stderr or b"").strip(),
            "ms": int((time.time() - t0) * 1000), "via": "com"}


# ---------- 供"没有本地文件权限"的 Agent 用：图片一律 base64 ----------
JSX_FLAT_TO = """
var s = app.activeDocument, t = s.duplicate();
t.name = '__YG_FLAT__';
t.flatten();
var f = new File('__P__'); f.encoding = 'BINARY';
__SAVE__
t.close(SaveOptions.DONOTSAVECHANGES);
app.activeDocument = s;
'YGOUT:' + f.fsName;
"""

# 按 format 分派保存语句（豆包体检报告 P1-2：原来硬编码 PNGSaveOptions，jpg/psd 必然落盘失败）
SAVE_STMTS = {
    "png": "var o = new PNGSaveOptions(); o.compression = 6; t.saveAs(f, o, true, Extension.LOWERCASE);",
    "jpg": "var o = new JPEGSaveOptions(); o.quality = __Q__; o.embedColorProfile = true; "
           "t.saveAs(f, o, true, Extension.LOWERCASE);",
    "psd": "var o = new PhotoshopSaveOptions(); o.layers = false; o.alphaChannels = true; "
           "t.saveAs(f, o, true, Extension.LOWERCASE);",
}

JSX_LAYER_TO = """
var s = app.activeDocument;
var idx = __IDX__;
var t = s.duplicate();
t.name = '__YG_LAYER__';
for (var i = t.layers.length - 1; i >= 0; i--) {
  if (i === idx) { t.layers[i].visible = true; }
  else { t.layers[i].remove(); }
}
t.flatten();
var f = new File('__P__'); f.encoding = 'BINARY';
t.saveAs(f, new PNGSaveOptions(), true, Extension.LOWERCASE);
t.close(SaveOptions.DONOTSAVECHANGES);
app.activeDocument = s;
'YGOUT:' + f.fsName;
"""

JSX_SEL_MASK = """
var d = app.activeDocument;
var has = true;
try { d.selection.bounds; } catch (e) { has = false; }
var info = { has: has, b: null, p: '' };
if (has) {
  var b = d.selection.bounds;
  info.b = [b[0].as('px'), b[1].as('px'), b[2].as('px'), b[3].as('px')];
  var chName = '__YG_SEL__';
  try { d.channels.getByName(chName).remove(); } catch (e) { }
  var ch = d.channels.add(); ch.name = chName;
  d.selection.store(ch);
  var md = d.duplicate(); md.name = '__YG_MASK__'; md.flatten();
  var mch = md.channels.getByName(chName);
  var bk = new SolidColor(); bk.rgb.hexValue = '000000';
  var wt = new SolidColor(); wt.rgb.hexValue = 'FFFFFF';
  md.selection.deselect();
  md.selection.selectAll(); md.selection.fill(bk);
  md.selection.load(mch, SelectionType.REPLACE); md.selection.fill(wt);
  md.selection.deselect(); md.flatten();
  var f = new File('__P__'); f.encoding = 'BINARY';
  md.saveAs(f, new PNGSaveOptions(), true, Extension.LOWERCASE);
  md.close(SaveOptions.DONOTSAVECHANGES);
  ch.remove();
  app.activeDocument = d;
  info.p = f.fsName;
}
'YGSEL:' + encodeURIComponent(JSON.stringify(info));
"""

JSX_IMAGE_PUT = """
var target = app.activeDocument;
var src = app.open(new File('__P__'));
var l = src.activeLayer.duplicate(target, ElementPlacement.PLACEATBEGINNING);
src.close(SaveOptions.DONOTSAVECHANGES);
app.activeDocument = target;
l.name = '__NAME__';
__TR__
'YGPUT:' + l.name + ';BOUNDS=' + l.bounds.join(',');
"""


def _tmp_png(tag="yg"):
    d = os.path.join(ROOT, "agent", "tmp")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, f"{tag}_{uuid.uuid4().hex[:8]}.png")


def _b64_of(path, max_side=0, fmt="PNG"):
    """读文件 → （可选缩小）→ base64。缩放用 Pillow，没有就原样。"""
    import base64
    raw = open(path, "rb").read()
    if max_side and max_side > 0:
        try:
            import io
            from PIL import Image
            im = Image.open(io.BytesIO(raw))
            w, h = im.size
            if max(w, h) > max_side:
                k = max_side / float(max(w, h))
                im = im.resize((max(1, int(w * k)), max(1, int(h * k))), Image.LANCZOS)
                buf = io.BytesIO()
                im.convert("RGBA" if im.mode in ("RGBA", "LA", "P") else "RGB").save(buf, fmt, optimize=True)
                raw = buf.getvalue()
        except Exception:
            pass
    return base64.b64encode(raw).decode(), len(raw)


def unwrap(raw: str, marker: str):
    """从 PS 输出里取 MARKER:... 并解 JSON（URL 编码）。"""
    from urllib.parse import unquote
    idx = raw.rfind(marker + ":")
    if idx < 0:
        return None
    tail = raw[idx + len(marker) + 1:].splitlines()[0].strip()
    try:
        return json.loads(unquote(tail))
    except Exception:
        return unquote(tail)


# ---------- 方法表 ----------
def m_ping(_):
    """一眼看清现在有哪条执行通道可用（豆包任何操作前都该先调这个）。"""
    panel = _panel_alive()
    gen = _gen_probe()
    com_ok, com_age = LAST_COM["ok"], (time.time() - LAST_COM["at"]) if LAST_COM["at"] else None
    if panel:
        usable, why = "panel", "CEP 面板在线（进程内 evalScript，最快）"
    elif gen:
        usable, why = "generator", "Generator 8772 在线（PS 进程内 node 插件，静默、不需要面板）"
    elif com_ok:
        usable, why = "com", "面板与 Generator 都不在，但上次 COM 调用成功（机会通道，可能随时失效）"
    else:
        usable, why = None, ("没有可用的 PS 执行通道：Generator 8772 未在线、CEP 面板未打开、COM 也不通。"
                             "跑一次 启动.cmd，或在 PS 里点 窗口(W) → 扩展 (旧版) → YG Agent")
    _cfg = _load_config()
    return {"ok": True, "agent": "psagent/1.0", "port": PORT, "ai": AI_BASE,
            "edition": "full" if AI_INSTALLED else "pure", "ts": int(time.time()),
            "display_name": _cfg.get("display_name"),
            "version": _cfg.get("version"), "version_tag": _cfg.get("version_tag"),
            "update_url": _cfg.get("update_url") or (
                _updater.UPDATE_URL_DEFAULT if _updater else None),
            "plugin_installed_at": _cfg.get("plugin_installed_at"),
            "updater_ok": _updater is not None,
            "channels": {"panel": panel, "generator": gen,
                         "generator_err": GEN_STATE["err"],
                         "generator_info": GEN_STATE.get("info") or {},
                         "com_last_ok": com_ok,
                         "com_age_s": None if com_age is None else round(com_age, 1),
                         "usable": usable, "why": why,
                         # 这条必须说清：只有 panel 走 PS 进程内的 CEP evalScript，
                         # Generator 与 COM 都只改后台数据对象，不刷新主窗口的标签/画布/面板。
                         "ui_link": "panel" if panel else None,
                         "ui_link_note": (
                             "CEP 面板在线：脚本与主窗口同进程，改文档会联动 UI。"
                             if panel else
                             "当前只有 Generator%s：能改文档数据，但 PS 主窗口的文档标签、画布、"
                             "图层面板不会跟着刷新。要真实界面截图或看 UI 变化，需人工在 PS 里点开一次"
                             " 窗口(W) → 扩展 (旧版) → YG Agent。"
                             % ("（Generator 8772）" if gen else " 与 COM 都不通"))},
            "can_exec_jsx": bool(usable),
            "single_instance": {
                "port_locked": _PORT_LOCKED,
                "lock_file": LOCK_FILE,
                "pid": os.getpid(),
                "started_at": round(_STARTED, 3),
                "uptime_s": round(time.time() - _STARTED, 1),
            }}


PS_EXE = resolve_ps_exe()


_PSINFO_CACHE = [None, 0.0]  # [ dict, exe_mtime ]


def _ps_file_info():
    """面板离线时的兜底：不执行任何 PS 脚本，只读 exe 版本 + 进程是否在跑。

    版本号按 exe 的 mtime 缓存，避免每次调用都 spawn 一个 PowerShell（实测首次 26 秒、之后 807 毫秒）。
    """
    info = {"name": "Adobe Photoshop", "version": None, "locale": None, "openDocs": None,
            "source": "file", "running": False, "exe": PS_EXE}
    try:
        if os.path.isfile(PS_EXE):
            mtime = os.path.getmtime(PS_EXE)
            if _PSINFO_CACHE[1] == mtime and _PSINFO_CACHE[0]:
                info["version"] = _PSINFO_CACHE[0]
            else:
                p = subprocess.run([_ps_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                                    f"(Get-Item -LiteralPath '{PS_EXE}').VersionInfo.ProductVersion"],
                                   capture_output=True, timeout=20)
                info["version"] = _dec(p.stdout or b"").strip() or None
                _PSINFO_CACHE[0] = info["version"]
                _PSINFO_CACHE[1] = mtime
    except Exception:
        pass
    try:
        p = subprocess.run([_ps_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                            "(Get-Process Photoshop -ErrorAction SilentlyContinue | Measure-Object).Count"],
                           capture_output=True, timeout=15)
        info["running"] = _dec(p.stdout or b"").strip() not in ("", "0")
    except Exception:
        pass
    return info


def m_app_info(params):
    """默认走 live（PS 内部实时信息：语言/打开文档数）。豆包体检报告 P2-11：
    原来默认只读 exe 文件版本，locale/openDocs 恒为 null，和文档描述不符。
    想只读文件版本（不碰任何通道）就显式传 {"live": false}。"""
    p = params if isinstance(params, dict) else {}
    live = p.get("live")
    if live is None:
        live = True
    if not live:
        info = _ps_file_info()
        info.update({"ok": bool(info.get("version")), "source": "file",
                     "hint": '这是文件源信息；要 PS 内部实时信息（语言/打开文档数）去掉 "live": false'})
        return info
    try:
        r = run_jsx(JSX_APP_INFO, 60)
    except Exception as e:
        # 没有可用执行通道：给出"能确定的部分"，别让调用方一无所得
        info = _ps_file_info()
        info.update({"ok": bool(info.get("version")), "degraded": True,
                     "reason": f"面板未连接，版本取自 exe 文件；{e}"})
        return info
    txt = unwrap(r["out"], "PSAPP")
    if not txt:
        return {"ok": False, "reason": "Photoshop 未运行或 COM 未注册", "raw": r["out"][-400:], "err": r["err"][-400:]}
    parts = str(txt).split(";") if isinstance(txt, str) else []
    return {"ok": True, "name": parts[0] if parts else None, "version": parts[1] if len(parts) > 1 else None,
            "locale": parts[2] if len(parts) > 2 else None, "openDocs": parts[3] if len(parts) > 3 else None,
            "source": "ps"}


def m_doc_list(_):
    r = run_jsx(JSX_DOC_LIST, 60)
    return {"ok": True, "docs": unwrap(r["out"], "DOCLIST") or [], "ms": r["ms"]}


def m_doc_get(params):
    """读文档与图层表。

    豆包 N1：原来忽略 index / name，恒返回活动文档 —— 多文档时读错对象还报 ok。
    现在按 index（也认 i）或 name 定位：先切 app.activeDocument、读完还原，
    返回里带 switched / target / activeBefore / targetNote 供回读核对；
    越界或找不到名字时如实给 targetNote，不假装成功了。
    """
    params = params or {}
    idx = params.get("index", params.get("i", -1))
    try:
        idx = int(idx)
    except (TypeError, ValueError):
        idx = -1
    name = str(params.get("name") or "")
    jsx = (JSX_DOC_GET
           .replace("__IDX_VAL__", str(idx))
           .replace("__NAME_VAL__", json.dumps(name, ensure_ascii=False)))
    r = run_jsx(jsx, 60)
    d = unwrap(r["out"], "DOCGET")
    if d is None:
        return {"ok": False, "reason": "没有打开的文档", "err": r["err"][-300:]}
    return {"ok": True, "doc": d, "ms": r["ms"]}


def m_jsx_eval(params):
    # 2026-11-18：以前只认 source / jsx。外部脚本（MCP、临时探测）习惯传 code，
    # 那样 src 会空，抛「缺少 source」，调用方拿到 result=None 看着像 jsx 通道挂了。
    # 三个名字都收。
    src = params.get("source") or params.get("jsx") or params.get("code") or ""
    if not src.strip():
        raise ValueError("缺少 source（也接受 jsx / code）")
    r = run_jsx(src, int(params.get("timeout", 180)))
    return {"ok": r["rc"] == 0, "out": r["out"], "err": r["err"], "ms": r["ms"]}


def m_layer_list(params):
    return m_doc_get(params)


def m_ai_call(params):
    """转发到本地 AI 桥（FastAPI 的 Form 参数，所以用表单编码而不是 JSON）。
    豆包体检报告 P1-10：桥没起时不要抛原始 WinError 10061，先探活给出人话。
    豆包体检报告 P1-5：inpaint 的蒙版字段统一成 mask_path（server.py 侧就是这个名字）。"""
    import urllib.request
    from urllib.parse import urlencode
    op = params.get("op")
    if op not in ("remove_bg", "upscale", "inpaint", "composite_alpha"):
        raise ValueError("op 必须是 remove_bg / upscale / inpaint / composite_alpha")
    if not AI_INSTALLED:
        return {"ok": False, "reason": "纯净版没有 AI 模块", "hint": _AI_PURE_HINT,
                "op": op, "edition": "pure"}
    # 先探活，桥不在就给人话（否则调用方拿到 URLError 原始错误）
    try:
        with urllib.request.urlopen(AI_BASE + "/health", timeout=4) as h:
            health = json.loads(h.read().decode("utf-8", "replace"))
    except Exception as e:
        return {"ok": False,
                "reason": "AI 桥 :8770 没在运行（%s）" % str(e)[:120],
                "hint": ("先起桥：Start-Process -FilePath '%s' "
                         "-ArgumentList @('-m','uvicorn','server:app','--host','127.0.0.1','--port','8770') "
                         "-WorkingDirectory '%s' -WindowStyle Hidden；"
                         "或者跑 %s"
                         % (resolve_python(), os.path.join(ROOT, "ai"),
                            os.path.join(ROOT, "启动.cmd"))),
                "op": op}
    body = {k: v for k, v in params.items() if k != "op"}
    # inpaint：文档写 mask，server 要 mask_path —— 两个名字都收，统一转成 mask_path
    if op == "inpaint":
        if not body.get("mask_path") and body.get("mask"):
            body["mask_path"] = body.pop("mask")
        if not body.get("mask_path"):
            return {"ok": False, "reason": "inpaint 需要 mask_path（蒙版 PNG 路径）",
                    "hint": "先 selection.get 拿到选区，或自己提供一张黑白蒙版 PNG"}
    body["as_json"] = True
    # 2026-11-18 修：以前发 JSON，但 server.py 的端点是 FastAPI 的 Form(...)，
    # 收不到 JSON body —— remove_bg 会回 HTTP 400 {"detail":"缺少 file"}。
    # server.py 里并没有 JSON 兼容层（搜不到 JsonToForm / middleware），
    # 所以这里改成 application/x-www-form-urlencoded，路径参数走 path 字段。
    def _flat(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        if v is None:
            return ""
        return str(v)

    data = urlencode({k: _flat(v) for k, v in body.items()}).encode("utf-8")
    req = urllib.request.Request(f"{AI_BASE}/{op}", data=data,
                                 headers={"Content-Type":
                                          "application/x-www-form-urlencoded; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=900) as resp:
            res = json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:400]
        except Exception:
            pass
        return {"ok": False, "reason": "AI 桥返回 HTTP %s" % e.code, "detail": detail, "op": op,
                "sent_keys": sorted(body.keys())}
    if params.get("return_b64") and res.get("file") and os.path.isfile(res["file"]):
        b64, n = _b64_of(res["file"], int(params.get("max", 0)))
        res["png_b64"] = b64
        res["bytes"] = n
    return {"ok": True, "result": res, "bridge": {k: health.get(k) for k in ("onnxruntime", "providers")}}


# ===== AI 桥遥控（8771 管 8770）：status / start / stop / restart =====
_AI_TASK = "YG-AIBridge"
_NO_WIN = 0x08000000 if os.name == "nt" else 0


def _ai_health(timeout=4):
    """探 8770 的 /health，返回 dict（不通就 ok:False，不抛）。"""
    try:
        with urllib.request.urlopen(AI_BASE + "/health", timeout=timeout) as h:
            d = json.loads(h.read().decode("utf-8"))
        d.setdefault("ok", True)
        return d
    except Exception as e:
        return {"ok": False, "err": str(e)[:200]}


def _ai_pid():
    """从 netstat 找 8770 的监听 pid；找不到回 None。"""
    try:
        r = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                           timeout=25, creationflags=_NO_WIN)
        out = (r.stdout or b"").decode("utf-8", "ignore")
    except Exception:
        return None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].endswith(":8770") and parts[3] == "LISTENING":
            try:
                return int(parts[4])
            except ValueError:
                continue
    return None


def _ai_wait_up(deadline_s, want_models=3):
    """等到 8770 起来且模型加载完；回 (ok, health, waited_ms)。"""
    t0 = time.time()
    last = {}
    while True:
        h = _ai_health(2)
        last = h
        if h.get("ok"):
            n = len(h.get("models") or {})
            if n >= want_models:
                return True, h, int((time.time() - t0) * 1000)
        if time.time() - t0 >= deadline_s:
            return False, last, int((time.time() - t0) * 1000)
        time.sleep(1.0)


def _ai_wait_down(deadline_s):
    t0 = time.time()
    while time.time() - t0 < deadline_s:
        if _ai_pid() is None and not _ai_health(1).get("ok"):
            return True, int((time.time() - t0) * 1000)
        time.sleep(0.5)
    return False, int((time.time() - t0) * 1000)


def m_ai_ctl(params):
    """遥控 AI 桥 :8770。

    action: status（默认）/ start / stop / restart
    wait:   起停最多等多少秒，默认 40

    只碰 8770 这个后端服务，不动 PS，也不动 DSH。
    """
    if not AI_INSTALLED:
        return {"ok": False, "reason": "纯净版没有 AI 桥可以遥控",
                "hint": _AI_PURE_HINT, "edition": "pure"}
    act = str(params.get("action") or params.get("op") or "status").lower()
    act = act.replace("_", "").replace("-", "")
    want = float(params.get("wait") or 40)
    steps = []

    if act == "status":
        h = _ai_health(5)
        pid = _ai_pid()
        if not h.get("ok"):
            return {"ok": False, "action": "status", "running": False, "pid": pid,
                    "reason": "AI 桥 :8770 没在跑", "err": h.get("err"),
                    "hint": "调 ai.ctl {action:'start'} 拉起来；它也有计划任务 YG-AIBridge 兜底"}
        models = h.get("models") or {}
        loaded = h.get("loaded") or {}
        return {"ok": True, "action": "status", "running": True, "pid": pid,
                "onnxruntime": h.get("onnxruntime"),
                "providers": h.get("providers"),
                "models": sorted(models.keys()), "model_count": len(models),
                "loaded": sorted(loaded.keys()),
                "ready": len(models) >= 3,
                "warm": bool(loaded),
                "warm_note": "loaded 只是已经跑过一次的模型；本桥是懒加载，loaded 空不影响调用，第一次会慢几秒",
                "out_dir": h.get("out_dir"), "errors_log": h.get("errors_log")}

    if act in ("stop", "restart"):
        pid = _ai_pid()
        if pid is None:
            steps.append("本来就没在跑")
        else:
            try:
                r = subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                                   capture_output=True, timeout=30, creationflags=_NO_WIN)
                steps.append("taskkill %d rc=%d" % (pid, r.returncode))
            except Exception as e:
                steps.append("taskkill %d 异常: %s" % (pid, str(e)[:80]))
            gone, ms = _ai_wait_down(20)
            steps.append("端口释放=%s（%d ms）" % (gone, ms))
            if not gone:
                return {"ok": False, "action": act, "pid": pid, "steps": steps,
                        "reason": "杀了但 8770 还在监听（可能起了新实例或被别的进程占了）"}
        if act == "stop":
            return {"ok": True, "action": "stop", "steps": steps}

    if act in ("start", "restart"):
        try:
            r = subprocess.run(["schtasks", "/run", "/tn", _AI_TASK],
                               capture_output=True, timeout=40, creationflags=_NO_WIN)
            msg = (r.stdout or r.stderr or b"").decode("gbk", "ignore").strip()
            steps.append("schtasks /run %s rc=%d %s" % (_AI_TASK, r.returncode, msg[:80]))
        except Exception as e:
            steps.append("schtasks 异常: %s" % str(e)[:80])
        ok, h, ms = _ai_wait_up(want, 3)
        steps.append("等待 %d ms" % ms)
        if not ok:
            return {"ok": False, "action": act, "steps": steps,
                    "reason": "等了 %.0f 秒 8770 还没就绪（模型可能还在加载，稍后再调 status）" % want,
                    "health": h}
        return {"ok": True, "action": act, "ms": ms, "steps": steps,
                "pid": _ai_pid(), "onnxruntime": h.get("onnxruntime"),
                "models": sorted((h.get("models") or {}).keys()),
                "loaded": sorted((h.get("loaded") or {}).keys()),
                "bootstrap": bool((h.get("loaded") or {}))}

    raise ValueError("action 只能是 status / start / stop / restart，收到：%s" % act)


def m_doc_thumb(params):
    """整图缩略图（拼合可见图层）→ base64 PNG"""
    max_side = int(params.get("max", 800))
    p = _tmp_png("thumb")
    r = run_jsx(JSX_FLAT_TO.replace("__P__", p.replace("\\", "/")).replace("__SAVE__", SAVE_STMTS["png"]), 120)
    if not os.path.isfile(p):
        return {"ok": False, "reason": "导出失败", "out": r["out"][-300:], "err": r["err"][-300:]}
    b64, n = _b64_of(p, max_side)
    try:
        os.remove(p)
    except OSError:
        pass
    return {"ok": True, "max_side": max_side, "bytes": n, "png_b64": b64}


def _layer_index(params):
    if "index" in params and params["index"] is not None:
        return int(params["index"])
    name = params.get("name")
    if not name:
        return 0
    d = m_doc_get({}).get("doc") or {}
    for L in d.get("layers", []):
        if L.get("name") == name:
            return int(L["i"])
    raise ValueError(f"找不到图层 {name}")


def m_layer_thumb(params):
    """单个图层缩略图 → base64 PNG"""
    idx = _layer_index(params)
    max_side = int(params.get("max", 512))
    p = _tmp_png("layer")
    r = run_jsx(JSX_LAYER_TO.replace("__IDX__", str(idx)).replace("__P__", p.replace("\\", "/")), 120)
    if not os.path.isfile(p):
        return {"ok": False, "reason": "导出失败", "index": idx, "err": r["err"][-300:]}
    b64, n = _b64_of(p, max_side)
    try:
        os.remove(p)
    except OSError:
        pass
    return {"ok": True, "index": idx, "bytes": n, "png_b64": b64}


def m_selection_get(params):
    """选区：边界 + 黑白蒙版（白=选中）base64"""
    p = _tmp_png("mask")
    raw = run_jsx(JSX_SEL_MASK.replace("__P__", p.replace("\\", "/")), 120)["out"]
    info = unwrap(raw, "YGSEL")
    if not isinstance(info, dict):
        return {"ok": False, "reason": "解析失败", "raw": raw[-300:]}
    out = {"ok": True, "hasSelection": bool(info.get("has")), "bounds": info.get("b"),
           "bounds_readable": bool(info.get("has")),
           "note": "本构建选区边界的读取通道被封：即使刚 selection.set 过，这里也常回 false/null，"
                   "doc.get 的 selBounds 同样为空。要确认选区是否真建上，看 selection.set 的返回串，"
                   "或 doc.get 的 mask 缩略图核对；不要以本字段的 false 判断选区没建上。"}
    if info.get("has") and os.path.isfile(p):
        b64, n = _b64_of(p, int(params.get("max", 1024)))
        out["maskBytes"] = n
        out["mask_b64"] = b64
        try:
            os.remove(p)
        except OSError:
            pass
    return out


def m_image_put(params):
    """把图片作为新图层放进当前文档。两种入参（豆包体检报告 P1-3 口径统一）：
       path      —— 本地文件路径（同机 Agent 首选，零拷贝）
       png_b64/b64 —— base64（远端 Agent 用）
    """
    import base64
    path = params.get("path") or params.get("file")
    b64 = params.get("png_b64") or params.get("b64")
    if path:
        p = str(path).replace("\\", "/")
        if not os.path.isfile(p):
            raise ValueError("找不到文件: %s" % p)
        tmp_made = False
    elif b64:
        p = _tmp_png("put")
        with open(p, "wb") as f:
            f.write(base64.b64decode(b64))
        tmp_made = True
    else:
        raise ValueError("缺少 path（本地文件）或 png_b64（base64 图片），二选一")
    name = (params.get("name") or "AI").replace("'", "")
    tr = ""
    if params.get("x") is not None and params.get("y") is not None:
        tr = (f"var b = l.bounds; "
              f"l.translate(UnitValue({float(params['x'])} - b[0].as('px'),'px'), "
              f"UnitValue({float(params['y'])} - b[1].as('px'),'px'));")
    r = run_jsx(JSX_IMAGE_PUT.replace("__P__", p.replace("\\", "/")).replace("__NAME__", name).replace("__TR__", tr), 180)
    if tmp_made:
        try:
            os.remove(p)
        except OSError:
            pass
    out_text = r.get("out") or ""
    # 只有真的回了 YGPUT 标记才算成功（防止"面板假活/回垃圾"造成假阳性）
    ok = (r["rc"] == 0) and ("YGPUT" in out_text)
    return {"ok": ok, "out": out_text[-300:], "err": (r.get("err") or "")[-300:], "ms": r["ms"]}


def m_doc_export(params):
    """导出拼合图；format 支持 png / jpg / psd；b64=true 时直接回 base64（不给本地路径）"""
    fmt = str(params.get("format") or "png").lower().strip()
    if fmt in ("jpeg", "jpe"):
        fmt = "jpg"
    if fmt not in SAVE_STMTS:
        raise ValueError("format 只能是 png / jpg / psd，收到 %r" % (params.get("format"),))
    p = params.get("path") or _tmp_png("export").replace(".png", "." + fmt)
    p = p.replace("\\", "/")
    if os.path.dirname(p):
        os.makedirs(os.path.dirname(p), exist_ok=True)
    # 先删掉旧文件：否则"上次留下的同名文件"会被当成本次成果（假阳性）
    try:
        if os.path.isfile(p):
            os.remove(p)
    except OSError:
        pass
    q = max(0, min(12, int(params.get("quality") or 10)))
    save_stmt = SAVE_STMTS[fmt].replace("__Q__", str(q))
    jsx = JSX_FLAT_TO.replace("__P__", p).replace("__SAVE__", save_stmt)
    r = run_jsx(jsx, 180)
    if r["rc"] != 0:
        return {"ok": False, "reason": "JSX 执行失败", "err": (r.get("err") or "")[-300:]}
    if not os.path.isfile(p):
        return {"ok": False, "reason": "导出未落盘",
                "out": (r.get("out") or "")[-200:], "err": (r.get("err") or "")[-300:]}
    out = {"ok": True, "path": p, "format": fmt, "bytes": os.path.getsize(p)}
    if params.get("b64"):
        b64, n = _b64_of(p, int(params.get("max", 0)), "JPEG" if fmt == "jpg" else "PNG")
        out["%s_b64" % ("jpg" if fmt == "jpg" else "png")] = b64
        out["bytes"] = n
        if not params.get("path"):
            try:
                os.remove(p)
            except OSError:
                pass
            out.pop("path", None)
    return out


# ---------------- 需求缺口补充（豆包体检报告第二节 A–E）----------------
# 这些都是 JSX 包装，走 Generator / 面板 / COM 任一通道，不需要新依赖。

JSX_DOC_OPEN = """
var f = new File('__P__');
if (!f.exists) { throw new Error('文件不存在: ' + '__P__'); }
var d = app.open(f);
app.activeDocument = d;
'OPENED:' + d.name + '|' + d.width.as('px') + 'x' + d.height.as('px') + '|' + d.mode;
"""

JSX_DOC_SAVE = """
var d = app.activeDocument;
var f = new File('__P__');
__OPTS__
d.saveAs(f, o, __ASCOPY__, Extension.LOWERCASE);
'SAVED:' + f.fsName + '|' + d.layers.length + ' layers';
"""

JSX_DOC_CLOSE = """
var n = 0;
if (__ALL__) {
  while (app.documents.length > 0) { app.documents[0].close(SaveOptions.DONOTSAVECHANGES); n++; }
} else {
  app.activeDocument.close(SaveOptions.DONOTSAVECHANGES); n = 1;
}
'CLOSED:' + n + '|LEFT:' + app.documents.length;
"""

JSX_LAYER_SET = """
var d = app.activeDocument;
var idx = __IDX__;
var l = d.layers[idx];
if (!l) { throw new Error('没有第 ' + idx + ' 个图层'); }
var changed = [];
__BODY__
'LSET:' + l.name + '|' + changed.join(',');
"""

JSX_LAYER_NEW = """
var d = app.activeDocument;
var kind = '__KIND__';
var wantName = '__NAME__';
// 真·可回溯调整层。2026-11-14 重测：之前失败是 ActionManager 写法缺了
// putObject(Usng, AdjL, {Type:...}) 这一层；补上之后 11 种类型能建出来。
var ADJ = {
  curves: 'curves', levels: 'levels', brightness: 'brightnessContrast',
  blackwhite: 'blackAndWhite', photofilter: 'photoFilter',
  channelmixer: 'channelMixer', vibrance: 'vibrance', exposure: 'exposure',
  invert: 'invert', posterize: 'posterize', selectivecolor: 'selectiveColor'
};
if (ADJ[kind]) {
  var desc = new ActionDescriptor();
  var ref = new ActionReference();
  ref.putClass(charIDToTypeID('AdjL'));
  desc.putReference(charIDToTypeID('null'), ref);
  var using = new ActionDescriptor();
  var typeDesc = new ActionDescriptor();
  typeDesc.putInteger(charIDToTypeID('Vrsn'), 1);
  using.putObject(charIDToTypeID('Type'), stringIDToTypeID(ADJ[kind]), typeDesc);
  desc.putObject(charIDToTypeID('Usng'), charIDToTypeID('AdjL'), using);
  executeAction(charIDToTypeID('Mk  '), desc, DialogModes.NO);
  var made = d.activeLayer;
  if (wantName) { made.name = wantName; }
  'NEW:adjustment|' + kind + '|' + made.name + '|' + d.layers.length;
} else {
  var l = d.artLayers.add();
  l.name = wantName || ('图层 ' + d.layers.length);
  var applied = 'normal';
  if (kind === 'text') {
    l.kind = LayerKind.TEXT;
    l.textItem.contents = '__TEXT__';
    try { l.textItem.size = UnitValue(__SIZE__, 'px'); } catch (eS) { }
    try { l.textItem.position = [UnitValue(__X__, 'px'), UnitValue(__Y__, 'px')]; } catch (eP) { }
    try { if ('__COLOR__') { var c = new SolidColor(); c.rgb.hexValue = '__COLOR__'; l.textItem.color = c; } } catch (eC) { }
    applied = 'text';
  }
  'NEW:' + l.name + '|' + applied + '|' + d.layers.length;
}
"""

JSX_HISTORY = """
var d = app.activeDocument;
var act = '__ACT__';
if (act === 'undo') { d.activeHistoryState = d.historyStates[d.historyStates.length - 2]; }
else if (act === 'redo') { d.activeHistoryState = d.historyStates[d.historyStates.length - 1]; }
else if (act === 'back') { d.activeHistoryState = d.historyStates[0]; }
' HIST:' + act + '|' + d.historyStates.length;
"""

_BLEND = ["NORMAL", "DISSOLVE", "DARKEN", "MULTIPLY", "COLORBURN", "LINEARBURN", "LIGHTEN",
          "SCREEN", "COLORDODGE", "LINEARDODGE", "OVERLAY", "SOFTLIGHT", "HARDLIGHT",
          "VIVIDLIGHT", "LINEARLIGHT", "PINLIGHT", "HARDMIX", "DIFFERENCE", "EXCLUSION",
          "SUBTRACT", "DIVIDE", "HUE", "SATURATION", "COLOR", "LUMINOSITY"]


def m_doc_open(params):
    p = str(params.get("path") or "").replace("\\", "/")
    if not p:
        raise ValueError("缺少 path")
    if not os.path.isfile(p):
        raise ValueError("文件不存在: %s" % p)
    r = run_jsx(JSX_DOC_OPEN.replace("__P__", p), 180)
    out = (r.get("out") or "")
    return {"ok": r["rc"] == 0 and "OPENED:" in out, "out": out[-300:], "err": (r.get("err") or "")[-300:],
            "ms": r["ms"], "via": r.get("via")}


def m_doc_save(params):
    """保存当前文档（**不拍平**，保留图层/蒙版/调整层）。format 默认按扩展名推断。"""
    p = str(params.get("path") or "").replace("\\", "/")
    if not p:
        raise ValueError("缺少 path")
    ext = (params.get("format") or p.rsplit(".", 1)[-1] if "." in p else "psd").lower()
    if ext in ("jpeg", "jpe"):
        ext = "jpg"
    q = max(0, min(12, int(params.get("quality") or 10)))
    opts = {
        "png": "var o = new PNGSaveOptions(); o.compression = 6;",
        "jpg": "var o = new JPEGSaveOptions(); o.quality = %d; o.embedColorProfile = true;" % q,
        "psd": "var o = new PhotoshopSaveOptions(); o.layers = true; o.alphaChannels = true;",
    }.get(ext)
    if not opts:
        raise ValueError("format 只能是 png / jpg / psd，收到 %r" % ext)
    os.makedirs(os.path.dirname(p), exist_ok=True) if os.path.dirname(p) else None
    jsx = (JSX_DOC_SAVE.replace("__P__", p).replace("__OPTS__", opts)
           .replace("__ASCOPY__", "true" if params.get("asCopy") else "false"))
    r = run_jsx(jsx, 240)
    out = (r.get("out") or "")
    ok = r["rc"] == 0 and "SAVED:" in out and os.path.isfile(p)
    return {"ok": ok, "path": p, "format": ext,
            "bytes": os.path.getsize(p) if os.path.isfile(p) else 0,
            "out": out[-200:], "err": (r.get("err") or "")[-300:], "ms": r["ms"], "via": r.get("via")}


def m_doc_close(params):
    all_ = "true" if params.get("all") else "false"
    r = run_jsx(JSX_DOC_CLOSE.replace("__ALL__", all_), 120)
    out = (r.get("out") or "")
    return {"ok": r["rc"] == 0, "out": out[-200:], "err": (r.get("err") or "")[-300:], "ms": r["ms"],
            "via": r.get("via")}


def m_layer_set(params):
    """改图层：name / visible / opacity / blend / grouped（剪贴）。至少给一个。"""
    idx = int(params.get("index") if params.get("index") is not None
              else (_layer_index(params) if params.get("name") else 0))
    body = []
    if params.get("newName") is not None:
        body.append("l.name = %s; changed.push('name');" % json.dumps(str(params["newName"])))
    if params.get("visible") is not None:
        body.append("l.visible = %s; changed.push('visible');" % ("true" if params["visible"] else "false"))
    if params.get("opacity") is not None:
        op = max(0.0, min(100.0, float(params["opacity"])))
        body.append("l.opacity = %s; changed.push('opacity');" % op)
    if params.get("blend"):
        bm = str(params["blend"]).upper()
        if bm not in _BLEND:
            raise ValueError("blend 必须是 %s 之一" % "/".join(_BLEND[:6]) + " 等")
        body.append("l.blendMode = BlendMode.%s; changed.push('blend');" % bm)
    if params.get("grouped") is not None:
        body.append("l.grouped = %s; changed.push('grouped');" % ("true" if params["grouped"] else "false"))
    if not body:
        raise ValueError("至少给一个：newName / visible / opacity / blend / grouped")
    jsx = JSX_LAYER_SET.replace("__IDX__", str(idx)).replace("__BODY__", "\n".join(body))
    r = run_jsx(jsx, 120)
    out = (r.get("out") or "")
    # index 越界时 JSX 里会被 catch 成空输出，函数会静默返回 None —— 必须显式报错
    # 注意：JSX_LAYER_SET 回写的前缀是 'LSET:'（L805），不是 'LSET_OK'
    if "LSET:" not in out:
        raise RuntimeError("改图层失败（index=%d 可能越界）：%s" % (idx, out or r.get("err") or "无输出"))
    return {"ok": r["rc"] == 0 and "LSET:" in out, "index": idx, "out": out[-200:],
            "err": (r.get("err") or "")[-300:], "ms": r["ms"], "via": r.get("via")}


JSX_LAYER_ADJUST = """
var d = app.activeDocument;
var tgt = (__IDX__ >= 0) ? d.layers[__IDX__] : d.activeLayer;
if ('__LNAME__') {
  for (var li = 0; li < d.layers.length; li++) {
    if (d.layers[li].name === '__LNAME__') { tgt = d.layers[li]; break; }
  }
}
d.activeLayer = tgt;
var kind = '__KIND__';
var psd = new ActionDescriptor();

if (kind === 'curves') {
  var pts = __PTS__;
  var arr = new ActionList();
  for (var pi = 0; pi < pts.length; pi++) {
    var pd = new ActionDescriptor();
    pd.putDouble(charIDToTypeID('Hrzn'), pts[pi][0]);
    pd.putDouble(charIDToTypeID('Vrtc'), pts[pi][1]);
    arr.putObject(charIDToTypeID('Pnt '), pd);
  }
  var chanD = new ActionDescriptor();
  chanD.putInteger(charIDToTypeID('Chnl'), -1);
  chanD.putList(charIDToTypeID('Crv '), arr);
  var adjs = new ActionList();
  adjs.putObject(charIDToTypeID('Crvs'), chanD);
  psd.putList(charIDToTypeID('Adjs'), adjs);
} else if (kind === 'levels') {
  var lv = new ActionDescriptor();
  var inArr = new ActionList();
  inArr.putInteger(__IN_BLACK__); inArr.putInteger(__IN_WHITE__);
  lv.putList(charIDToTypeID('Inpt'), inArr);
  lv.putDouble(charIDToTypeID('Gmm '), __GAMMA__);
  var outArr = new ActionList();
  outArr.putInteger(__OUT_BLACK__); outArr.putInteger(__OUT_WHITE__);
  lv.putList(charIDToTypeID('Otpt'), outArr);
  var ch2 = new ActionDescriptor();
  ch2.putInteger(charIDToTypeID('Chnl'), -1);
  ch2.putObject(charIDToTypeID('Lvls'), lv);
  var adjs2 = new ActionList();
  adjs2.putObject(charIDToTypeID('Lvls'), ch2);
  psd.putList(charIDToTypeID('Adjs'), adjs2);
} else if (kind === 'brightness') {
  psd.putInteger(charIDToTypeID('Brgh'), __BRIGHT__);
  psd.putInteger(charIDToTypeID('Cntr'), __CONTRAST__);
} else if (kind === 'vibrance') {
  psd.putInteger(charIDToTypeID('Vbrn'), __VIB__);
  psd.putInteger(charIDToTypeID('Strt'), 0);
} else if (kind === 'exposure') {
  psd.putDouble(charIDToTypeID('Expr'), __EXPO__);
  psd.putDouble(charIDToTypeID('Ofst'), 0);
  psd.putDouble(charIDToTypeID('Gmm '), 1);
} else if (kind === 'posterize') {
  psd.putInteger(charIDToTypeID('Pstr'), __POSTER__);
} else if (kind === 'blackwhite') {
  psd.putInteger(charIDToTypeID('Rd  '), __BW_REDS__);
  psd.putInteger(charIDToTypeID('Yllw'), __BW_YELLOWS__);
  psd.putInteger(charIDToTypeID('Grn '), __BW_GREENS__);
  psd.putInteger(charIDToTypeID('Cyn '), __BW_CYANS__);
  psd.putInteger(charIDToTypeID('Bl  '), __BW_BLUES__);
  psd.putInteger(charIDToTypeID('Mgnt'), __BW_MAGENTAS__);
}

var T = { curves: 'curves', levels: 'levels', brightness: 'brightnessContrast',
          vibrance: 'vibrance', exposure: 'exposure', posterize: 'posterize',
          blackwhite: 'blackAndWhite' };
var dd = new ActionDescriptor();
var rr = new ActionReference();
rr.putEnumerated(stringIDToTypeID('adjustmentLayer'), charIDToTypeID('Ordn'), charIDToTypeID('Trgt'));
dd.putReference(charIDToTypeID('null'), rr);
dd.putObject(charIDToTypeID('T   '), stringIDToTypeID(T[kind]), psd);
executeAction(charIDToTypeID('setd'), dd, DialogModes.NO);
'ADJ_OK|' + kind + '|' + tgt.name;
"""

def m_layer_new(params):
    """新建图层。

    kind = normal / text / curves / levels / brightness / blackwhite / photofilter /
           channelmixer / vibrance / exposure / invert / posterize / selectivecolor

    除 normal 与 text 外，其余 kind 都会建出**真正的可回溯调整层**（2026-11-14 重测通过：
    之前失败是 ActionManager 少了 putObject(Usng, AdjL, {Type:...}) 那一层）。
    返回 `NEW:adjustment|<kind>|<层名>|<层数>`，图层名可用 `name` 覆盖。

    本构建建不出：colorbalance（参数结构不同）、gradientmap、threshold、
    hueSatAdjustmentV2（色相/饱和度）、solidColor/gradient/pattern（那是填充层不是调整层）。
    色相/饱和度只能对像素层做破坏性 adjustHueSaturation（本构建没有该函数），
    或改用 vibrance / selectivecolor。
    """
    kind = str(params.get("kind") or "normal").lower()
    ADJ_KINDS = ("curves", "levels", "brightness", "blackwhite", "photofilter",
                 "channelmixer", "vibrance", "exposure", "invert", "posterize",
                 "selectivecolor")
    if kind in ("huesat", "huesaturation", "huesatadjustment"):
        raise ValueError(
            "本构建建不出色相/饱和度调整层（hueSatAdjustmentV2 报'命令建立:当前不可用'）。"
            "替代：vibrance（自然饱和度）、selectivecolor（可选颜色）、"
            "phasefilter（照片滤镜）都可以建可回溯调整层。")
    if kind not in ("normal", "text") + ADJ_KINDS:
        raise ValueError("kind 只能是 normal / text / " + " / ".join(ADJ_KINDS))
    pts = params.get("curve_points")
    if not isinstance(pts, (list, tuple)) or len(pts) < 2:
        pts = [[0, 0], [255, 235]]
    pts_js = "[" + ",".join("[%s,%s]" % (float(p[0]), float(p[1])) for p in pts) + "]"
    idx = params.get("index")
    cb = params.get("color_balance") if isinstance(params.get("color_balance"), dict) else {}
    sh = cb.get("shadows") if isinstance(cb.get("shadows"), list) else [10, 0, 0]
    mid = cb.get("midtones") if isinstance(cb.get("midtones"), list) else [0, 0, 0]
    hi = cb.get("highlights") if isinstance(cb.get("highlights"), list) else [0, 0, 10]
    # 2026-11-25 修：size 默认 0 会让 PS 卡死（实测 textItem.size = UnitValue(0,'px')
    # 之后 ExtendScript 引擎整个堵死，jsx.eval 也再不应答，只能重启 PS）。
    # 合法区间实测：0.5 / 1 / 12 / 72 都正常，-1 也不卡（但那不是有意义的字号）。
    # 所以这里把 0 与「非正数」都夹到 24，并在返回值里说明被夹过。
    _size_req = params.get("size")
    try:
        _size = float(_size_req) if _size_req is not None else 24.0
    except (TypeError, ValueError):
        _size = 24.0
    _size_clamped = False
    if not (_size > 0):
        _size = 24.0
        _size_clamped = (_size_req is not None)
    jsx = (JSX_LAYER_NEW
           .replace("__KIND__", kind)
           .replace("__NAME__", str(params.get("name") or ("文字" if kind == "text" else kind)).replace("'", ""))
           .replace("__TEXT__", str(params.get("text") or "示例文字").replace("'", ""))
           .replace("__FONT__", str(params.get("font") or "").replace("'", ""))
           .replace("__SIZE__", str(_size))
           .replace("__X__", str(float(params.get("x") if params.get("x") is not None else -1)))
           .replace("__Y__", str(float(params.get("y") if params.get("y") is not None else -1)))
           .replace("__COLOR__", str(params.get("color") or "").lstrip("#").upper())
           .replace("__IDX__", str(int(idx) if idx is not None else -1))
           .replace("__CURVE_PTS__", pts_js)
           .replace("__CB_SR__", str(float(sh[0]))).replace("__CB_SG__", str(float(sh[1]))).replace("__CB_SB__", str(float(sh[2])))
           .replace("__CB_MR__", str(float(mid[0]))).replace("__CB_MG__", str(float(mid[1]))).replace("__CB_MB__", str(float(mid[2])))
           .replace("__CB_HR__", str(float(hi[0]))).replace("__CB_HG__", str(float(hi[1]))).replace("__CB_HB__", str(float(hi[2])))
           .replace("__IN_BLACK__", str(float(params.get("in_black") or 0)))
           .replace("__IN_WHITE__", str(float(params.get("in_white") if params.get("in_white") is not None else 240)))
           .replace("__GAMMA__", str(float(params.get("gamma") or 1.0)))
           .replace("__OUT_BLACK__", str(float(params.get("out_black") or 0)))
           .replace("__OUT_WHITE__", str(float(params.get("out_white") if params.get("out_white") is not None else 255)))
           .replace("__BRIGHT__", str(float(params.get("brightness") if params.get("brightness") is not None else 8)))
           .replace("__CONTRAST__", str(float(params.get("contrast") if params.get("contrast") is not None else 12))))
    r = run_jsx(jsx, 180)
    out = (r.get("out") or "")
    ok = r["rc"] == 0 and "NEW:" in out
    res = {"ok": ok, "out": out[-240:], "err": (r.get("err") or "")[-300:],
           "ms": r["ms"], "via": r.get("via")}
    if ok and out.strip().startswith("NEW:adjustment"):
        res["applied"] = "adjustment:" + kind
        res["note"] = "已建出可回溯的调整层，参数可用 layer.adjust 调，或直接在 PS 图层面板双击改"
    if _size_clamped:
        res["size_clamped"] = {"requested": _size_req, "used": _size,
                               "why": "字号必须大于 0。0 会让 PS 卡死（ExtendScript 引擎堵死，"
                                      "只能重启 PS），已自动改成 24。"}
    return res


def m_layer_adjust(params):
    """改已有调整层的参数（可回溯调整层的第二步）。

    只支持本构建真实建得出来的类型：
      curves        {points: [[x,y],...]}
      levels        {in_black,in_white,gamma,out_black,out_white}
      brightness    {brightness, contrast}
      vibrance      {-100..100}
      exposure      {-20..20}
      posterize     {levels: 2..255}
      blackwhite    {reds,yellows,greens,cyans,blues,magentas} 各自 -200..300
    其余类型（photofilter / channelmixer / invert / selectivecolor）建层时用默认参数，
    要改请用 jsx.eval 直接走 ActionManager。

    目标层：`index` 或 `name`，默认当前活动层。必须真的是调整层，否则报错。
    """
    kind = str(params.get("kind") or "").lower()
    if kind in ("curves", "levels"):
        raise ValueError(
            "本构建不能给曲线/色阶调整层写参数：setd 报[命令\"设置\"当前不可用]，"
            "建层时带参数报[不能完成命令，因为程序错误]。三条可用路线："
            "(1) layer.new 建空白曲线/色阶层，在 PS 界面里拖点；"
            "(2) 直接对像素图层做破坏性调整（adjustCurves / adjustLevels），已验证可用；"
            "(3) 亮度对比度、自然饱和度、曝光、色调分离、黑白这五种参数可以写。")
    if kind not in ("brightness", "vibrance", "exposure", "posterize", "blackwhite"):
        raise ValueError("layer.adjust 支持 brightness / vibrance / exposure / posterize / blackwhite"
                         "（curves/levels 见报错里的三条替代路线）")
    jsx = JSX_LAYER_ADJUST
    jsx = jsx.replace("__KIND__", kind)
    idx = params.get("index")
    jsx = jsx.replace("__IDX__", str(int(idx) if idx is not None else -1))
    jsx = jsx.replace("__LNAME__", str(params.get("name") or "").replace("'", ""))
    pts = params.get("points") or params.get("curve_points")
    if not isinstance(pts, (list, tuple)) or len(pts) < 2:
        pts = [[0, 0], [255, 235]]
    jsx = jsx.replace("__PTS__", "[" + ",".join("[%s,%s]" % (float(p[0]), float(p[1])) for p in pts) + "]")
    jsx = jsx.replace("__IN_BLACK__", str(int(params.get("in_black") if params.get("in_black") is not None else 0)))
    jsx = jsx.replace("__IN_WHITE__", str(int(params.get("in_white") if params.get("in_white") is not None else 255)))
    jsx = jsx.replace("__GAMMA__", str(float(params.get("gamma") if params.get("gamma") is not None else 1.0)))
    jsx = jsx.replace("__OUT_BLACK__", str(int(params.get("out_black") if params.get("out_black") is not None else 0)))
    jsx = jsx.replace("__OUT_WHITE__", str(int(params.get("out_white") if params.get("out_white") is not None else 255)))
    jsx = jsx.replace("__BRIGHT__", str(int(params.get("brightness") if params.get("brightness") is not None else 0)))
    jsx = jsx.replace("__CONTRAST__", str(int(params.get("contrast") if params.get("contrast") is not None else 0)))
    jsx = jsx.replace("__VIB__", str(int(params.get("vibrance") if params.get("vibrance") is not None else 0)))
    jsx = jsx.replace("__EXPO__", str(float(params.get("exposure") if params.get("exposure") is not None else 0)))
    jsx = jsx.replace("__POSTER__", str(int(params.get("levels") if params.get("levels") is not None else 4)))
    for k, dflt in (("reds", 40), ("yellows", 60), ("greens", 40), ("cyans", 60),
                    ("blues", 20), ("magentas", 80)):
        jsx = jsx.replace("__BW_" + k.upper() + "__", str(int(params.get(k) if params.get(k) is not None else dflt)))
    r = run_jsx(jsx, 180)
    out = (r.get("out") or "")
    return {"ok": r["rc"] == 0 and "ADJ_OK" in out, "out": out[-240:],
            "err": (r.get("err") or "")[-300:], "ms": r["ms"], "via": r.get("via")}


JSX_SELECTION_SET = """
var d = app.activeDocument;
var b = __BOUNDS__;
var x1 = UnitValue(b[0][0],'px').as('px'), y1 = UnitValue(b[0][1],'px').as('px');
var x2 = UnitValue(b[1][0],'px').as('px'), y2 = UnitValue(b[1][1],'px').as('px');
// 本构建只认「四点成环」，两点对角形式会静默失败（回 OK 但没建出选区）。
var r = [[x1,y1],[x2,y1],[x2,y2],[x1,y2]];
var mode = '__MODE__';
var res = '';
try {
  if (mode === 'replace') { d.selection.select(r); }
  else if (mode === 'add') { d.selection.select(r, SelectionType.EXTEND); }
  else if (mode === 'subtract') { d.selection.select(r, SelectionType.DIMINISH); }
  else if (mode === 'intersect') { d.selection.select(r, SelectionType.INTERSECT); }
  else if (mode === 'all') { d.selection.selectAll(); }
  else if (mode === 'none') { d.selection.deselect(); }
  else if (mode === 'inverse') { d.selection.invert(); }
  if (mode === 'none') {
    res = 'SELSET_OK|none|0';
  } else {
    var bb = '';
    try { bb = String(d.selection.bounds); } catch (eb) { bb = ''; }
    if (bb === '') { res = 'SELSET_DEAD|' + mode + '|选了但读不到范围，选区没真建上'; }
    else { res = 'SELSET_OK|' + mode + '|' + bb; }
  }
} catch (e) { res = 'SELSET_ERR|' + e.name + ': ' + e.message; }
res;
"""

JSX_SELECTION_CHANNEL = """
try {
__BODY__
  'SELSTORE_OK';
} catch (e) { 'SELSTORE_ERR|' + e.name + ': ' + e.message + ' @' + e.line; }
"""

JSX_COLOR_SAMPLE = """
var d = app.activeDocument;
var n = d.colorSamplers.add([UnitValue(__X__,'px'), UnitValue(__Y__,'px')]);
var c = n.color;
var s = 'SAMPLE|' + Math.round(c.rgb.red) + ',' + Math.round(c.rgb.green) + ',' + Math.round(c.rgb.blue)
      + '|' + Math.round(c.hsb.hue) + ',' + Math.round(c.hsb.saturation) + ',' + Math.round(c.hsb.brightness);
n.remove();
s;
"""

JSX_TEXT_STYLE = """
var d = app.activeDocument;
var res = '';
try {
  var t = null;
  var autoSwap = false;
  var want = '__LNAME__';
  var idx = __IDX__;
  if (want !== '') {
    for (var i = 0; i < d.layers.length; i++) { if (d.layers[i].name === want) { t = d.layers[i]; break; } }
    if (!t) { res = 'TSTYLE_ERR|no-layer-named:' + want; }
  } else if (idx >= 0) {
    if (idx < d.layers.length) { t = d.layers[idx]; } else { res = 'TSTYLE_ERR|index-out-of-range:' + idx + '/' + d.layers.length; }
  } else {
    t = d.activeLayer;
    if (String(t.kind) !== 'LayerKind.TEXT') {
      for (var j = 0; j < d.layers.length; j++) {
        if (String(d.layers[j].kind) === 'LayerKind.TEXT') { t = d.layers[j]; autoSwap = true; break; }
      }
    }
  }
  if (res === '' && String(t.kind) !== 'LayerKind.TEXT') { res = 'TSTYLE_ERR|not-a-text-layer:' + t.name + '|doc-has-no-text-layer'; }
  if (res === '') {
    var ti = t.textItem;
    var ap = [];
    var wa = [];
    var v;
    if ('__FONT__' !== '') {
      try {
        ti.font = '__FONT__';
        var gotF = String(ti.font);
        if (gotF !== '__FONT__') { wa.push('font:fallback=' + gotF); ap.push('font'); }
        else { ap.push('font'); }
      } catch (eF) { wa.push('font:ERR'); }
    }
    if (__SIZE__ !== null) { try { ti.size = UnitValue(__SIZE__, 'pt'); ap.push('size'); } catch (eS) { wa.push('size:ERR'); } }
    if (__TRACK__ !== null) { try { ti.tracking = __TRACK__; ap.push('tracking'); } catch (eT) { wa.push('tracking:ERR'); } }
    if (__LEAD__ !== null) {
      try {
        ti.useAutoLeading = false;
        ti.leading = UnitValue(__LEAD__, 'pt');
        var gotL = null;
        try { gotL = Number(String(ti.leading).replace(' pt', '')); } catch (gl) { gotL = null; }
        if (gotL === null || Math.abs(gotL - __LEAD__) > 0.01) { wa.push('leading:no-effect=' + String(ti.leading)); }
        ap.push('leading');
      } catch (eL) { wa.push('leading:ERR'); }
    }
    if (__HSCALE__ !== null) { try { ti.horizontalScale = __HSCALE__; ap.push('hscale'); } catch (eH) { wa.push('hscale:ERR'); } }
    if (__VSCALE__ !== null) { try { ti.verticalScale = __VSCALE__; ap.push('vscale'); } catch (eV) { wa.push('vscale:ERR'); } }
    if (__BASELINE__ !== null) { try { ti.baselineShift = UnitValue(__BASELINE__, 'pt'); ap.push('baseline'); } catch (eB) { wa.push('baseline:ERR'); } }
    if ('__JUSTIFY__' !== '') { try { ti.justification = Justification['__JUSTIFY__']; ap.push('justify'); } catch (eJ) { wa.push('justify:ERR'); } }
    if ('__AA__' !== '') { try { ti.antiAliasMethod = AntiAlias['__AA__']; ap.push('antialias'); } catch (eA) { wa.push('antialias:ERR'); } }
    if ('__DIRECTION__' !== '') { try { ti.direction = Direction['__DIRECTION__']; ap.push('direction'); } catch (eD) { wa.push('direction:ERR'); } }
    if ('__KERNING__' !== '') { try { ti.autoKerning = AutoKernType['__KERNING__']; ap.push('kerning'); } catch (eK) { wa.push('kerning:ERR'); } }
    if (__FAUX_BOLD__ !== null) { try { ti.fauxBold = __FAUX_BOLD__; ap.push('fauxBold'); } catch (eFB) { wa.push('fauxBold:ERR'); } }
    if (__FAUX_ITALIC__ !== null) { try { ti.fauxItalic = __FAUX_ITALIC__; ap.push('fauxItalic'); } catch (eFI) { wa.push('fauxItalic:ERR'); } }
    if ('__FAUX_UNDERLINE__' !== '') { try { ti.fauxUnderline = '__FAUX_UNDERLINE__'; ap.push('fauxUnderline'); } catch (eFU) { wa.push('fauxUnderline:ERR'); } }
    if (__HYPHENATE__ !== null) { try { ti.hyphenate = __HYPHENATE__; ap.push('hyphenate'); } catch (eHy) { wa.push('hyphenate:ERR'); } }
    if ('__KIND__' !== '') { try { ti.kind = TextType['__KIND__']; ap.push('kind'); } catch (eKd) { wa.push('kind:ERR'); } }
    if ('__CAPS__' !== '') {
      try {
        var c0 = String(ti.contents);
        if ('__CAPS__' === 'UPPER') { ti.contents = c0.toUpperCase(); ap.push('capitalize'); }
        else if ('__CAPS__' === 'LOWER') { ti.contents = c0.toLowerCase(); ap.push('capitalize'); }
        else { wa.push('capitalize:unknown-mode'); }
      } catch (eCp) { wa.push('capitalize:ERR'); }
    }
    var rb = [];
    try { rb.push('font=' + String(ti.font)); } catch (r1) { rb.push('font=?'); }
    try { rb.push('size=' + String(ti.size)); } catch (r2) { rb.push('size=?'); }
    try { rb.push('tracking=' + String(ti.tracking)); } catch (r3) { rb.push('tracking=?'); }
    try { rb.push('leading=' + String(ti.leading)); } catch (r4) { rb.push('leading=?'); }
    try { rb.push('hscale=' + String(ti.horizontalScale)); } catch (r5) { rb.push('hscale=?'); }
    try { rb.push('vscale=' + String(ti.verticalScale)); } catch (r6) { rb.push('vscale=?'); }
    try { rb.push('baseline=' + String(ti.baselineShift)); } catch (r7) { rb.push('baseline=?'); }
    try { rb.push('justify=' + String(ti.justification)); } catch (r8) { rb.push('justify=?'); }
    try { rb.push('antialias=' + String(ti.antiAliasMethod)); } catch (r9) { rb.push('antialias=?'); }
    try { rb.push('direction=' + String(ti.direction)); } catch (r10) { rb.push('direction=?'); }
    try { rb.push('kerning=' + String(ti.autoKerning)); } catch (r11) { rb.push('kerning=?'); }
    try { rb.push('fauxBold=' + String(ti.fauxBold)); } catch (r12) { rb.push('fauxBold=?'); }
    try { rb.push('fauxItalic=' + String(ti.fauxItalic)); } catch (r13) { rb.push('fauxItalic=?'); }
    try { rb.push('fauxUnderline=' + String(ti.fauxUnderline)); } catch (r14) { rb.push('fauxUnderline=?'); }
    try { rb.push('kind=' + String(ti.kind)); } catch (r15) { rb.push('kind=?'); }
    res = 'TSTYLE_OK|' + ap.join(',') + '|name=' + t.name + (autoSwap ? '|auto-swap' : '') + '|warn=' + wa.join(';') + '|readback=' + rb.join(';');
  }
} catch (e) { res = 'TSTYLE_ERR|' + (e.name || 'Error') + ': ' + e.message; }
res;
"""

JSX_AM_BRIDGE = r"""// ===== JSX_AM_BRIDGE：通用 ActionManager 桥 =====
// 用途：ExtendScript 的 DOM 层没暴露的能力（layerEffects / 色相饱和度 / 色彩范围 /
// 选择主体 / 去边 / 变换 …）通过 executeAction 直接下命令。
// 判据：executeAction 返回成功不等于真的做了，必须用历史状态条数 + 结果读回验证。
var __amOut = '';
function __cid(s) {
  s = String(s);
  if (s.length === 4) { return charIDToTypeID(s); }
  return stringIDToTypeID(s);
}
function __amRef(j) {
  var r = new ActionReference();
  if (j.prop) { r.putProperty(__cid(j.prop), __cid(j.name)); }
  else if (j.enum) { r.putEnumerated(__cid(j.cls), __cid(j.type), __cid(j.val)); }
  else if (j.id !== undefined) { r.putIdentifier(__cid(j.cls), j.id); }
  else if (j.nm) { r.putName(__cid(j.cls), j.nm); }
  else if (j.index !== undefined) { r.putIndex(__cid(j.cls), j.index); }
  else if (j.offset !== undefined) { r.putOffset(__cid(j.cls), j.offset); }
  else if (j.cls) { r.putClass(__cid(j.cls)); }
  return r;
}
function __amDesc(j) {
  var d = new ActionDescriptor();
  if (!j || !j.desc) { return d; }
  var k = j.desc;
  for (var key in k) {
    if (!k.hasOwnProperty(key)) { continue; }
    var v = k[key];
    var kk = __cid(key);
    var t = v.t;
    if (t === 'bool') { d.putBoolean(kk, !!v.v); }
    else if (t === 'int') { d.putInteger(kk, v.v); }
    else if (t === 'dbl') { d.putDouble(kk, v.v); }
    else if (t === 'str') { d.putString(kk, String(v.v)); }
    else if (t === 'td') { d.putUnitDouble(kk, __cid(v.unit), v.v); }
    else if (t === 'ti') { d.putUnitInteger(kk, __cid(v.unit), v.v); }
    else if (t === 'ref') { d.putReference(kk, __amRef(v.v)); }
    else if (t === 'enum') { d.putEnumerated(kk, __cid(v.cls), __cid(v.val)); }
    else if (t === 'cls') { d.putClass(kk, __cid(v.v)); }
    else if (t === 'obj') { d.putObject(kk, __cid(v.cls), __amDesc(v.v)); }
    else if (t === 'list') {
      var lst = new ActionList();
      for (var i = 0; i < v.v.length; i++) {
        var it = v.v[i];
        if (it.t === 'obj') { lst.putObject(__cid(it.cls), __amDesc(it.v)); }
        else if (it.t === 'ref') { lst.putReference(__amRef(it.v)); }
        else if (it.t === 'enum') { lst.putEnumerated(__cid(it.cls), __cid(it.val)); }
        else if (it.t === 'int') { lst.putInteger(it.v); }
        else if (it.t === 'dbl') { lst.putDouble(it.v); }
        else if (it.t === 'str') { lst.putString(String(it.v)); }
        else if (it.t === 'bool') { lst.putBoolean(!!it.v); }
        else if (it.t === 'td') { lst.putUnitDouble(__cid(it.unit), it.v); }
      }
      d.putList(kk, lst);
    }
  }
  return d;
}
function __amRun(spec) {
  var n0 = app.activeDocument.historyStates.length;
  var act = __amDesc(spec);
  var dm = spec.dialog ? DialogModes.ALL : DialogModes.NO;
  executeAction(__cid(spec.event), act, dm);
  var n1 = app.activeDocument.historyStates.length;
  var hs = app.activeDocument.historyStates;
  var sel = 'NONE';
  try { sel = String(app.activeDocument.selection.bounds); } catch (e0) {}
  return 'AM_OK|' + spec.event + '|dHist=' + (n1 - n0) + '|last=' + hs[hs.length - 1].name + '|sel=' + sel;
}
"""

JSX_FONT_LIST = """
var res = '';
try {
  var flt = String('__FILTER__');
  var lim = __LIMIT__;
  var all = app.fonts;
  var hit = [];
  for (var i = 0; i < all.length; i++) {
    var f = all[i];
    var nm = ''; var ps = ''; var fam = ''; var sty = '';
    try { nm = String(f.name); } catch (f1) { }
    try { ps = String(f.postScriptName); } catch (f2) { }
    try { fam = String(f.family); } catch (f3) { }
    try { sty = String(f.style); } catch (f4) { }
    if (flt !== '') {
      var low = (nm + ' ' + ps + ' ' + fam + ' ' + sty).toLowerCase();
      if (low.indexOf(flt.toLowerCase()) < 0) { continue; }
    }
    hit.push(ps + '|' + nm + '|' + fam + '|' + sty);
    if (hit.length >= lim) { break; }
  }
  res = 'FONT_OK|total=' + all.length + '|hit=' + hit.length + '|' + hit.join(' ;; ');
} catch (e) { res = 'FONT_ERR|' + (e.name || 'Error') + ': ' + e.message; }
res;
"""

JSX_TEXT_FORMAT = """
var d = app.activeDocument;
var t = (__IDX__ >= 0) ? d.layers[__IDX__] : d.activeLayer;
var want = '__LNAME__';
if (want) { for (var i=0;i<d.layers.length;i++){ if (d.layers[i].name===want){ t=d.layers[i]; break; } } }
if (String(t.kind) !== 'LayerKind.TEXT') { 'TFMT_ERR|not a text layer: ' + t.name; }
else {
  var ti = t.textItem;
  var ap = [];
  if ('__JUST__') { try { ti.justification = TextJustification['__JUST__']; ap.push('justification'); } catch (e1) { ap.push('justification:ERR'); } }
  if (__TRACK__ !== null) { try { ti.tracking = __TRACK__; ap.push('tracking'); } catch (e2) { ap.push('tracking:ERR'); } }
  if (__LEAD__ !== null) { try { ti.useAutoLeading = false; ti.leading = UnitValue(__LEAD__,'pt'); ap.push('leading'); } catch (e3) { ap.push('leading:ERR'); } }
  if (__HSIZE__ !== null) { try { ti.horizontalScale = __HSIZE__; ap.push('hscale'); } catch (e4) { ap.push('hscale:ERR'); } }
  if (__VSIZE__ !== null) { try { ti.verticalScale = __VSIZE__; ap.push('vscale'); } catch (e5) { ap.push('vscale:ERR'); } }
  if ('__FAUX__' === 'bold') { try { ti.fauxBold = true; ap.push('bold'); } catch (e6) { ap.push('bold:ERR'); } }
  if ('__FAUX__' === 'italic') { try { ti.fauxItalic = true; ap.push('italic'); } catch (e7) { ap.push('italic:ERR'); } }
  if (__SIZE__ !== null) { try { ti.size = UnitValue(__SIZE__,'pt'); ap.push('size'); } catch (e8) { ap.push('size:ERR'); } }
  'TFMT_OK|' + ap.join(',') + '||name=' + t.name;
}
"""

JSX_LAYER_GROUP = """
var d = app.activeDocument;
var op = '__OP__';
function findSet(nm) {
  for (var i = 0; i < d.layerSets.length; i++) { if (d.layerSets[i].name === nm) { return d.layerSets[i]; } }
  return null;
}
function walk(set, depth) {
  var out = [];
  for (var i = 0; i < set.layers.length; i++) {
    var l = set.layers[i];
    var pad = '';
    for (var k = 0; k < depth; k++) { pad += '  '; }
    out.push(pad + l.name + (l.typename === 'LayerSet' ? '/' : ''));
    if (l.typename === 'LayerSet') { out = out.concat(walk(l, depth + 1)); }
  }
  return out;
}
try {
  if (op === 'new') {
    var g = d.layerSets.add();
    if ('__NAME__') { g.name = '__NAME__'; }
    'GROUP_OK|new|' + g.name + '|' + d.layers.length;
  } else if (op === 'tree') {
    'TREE|' + walk(d, 0).join(' || ');
  } else if (op === 'move') {
    var tgt = findSet('__GROUP__');
    if (!tgt) { 'GROUP_ERR|no such group: __GROUP__'; }
    else {
      var src = null;
      for (var j = 0; j < d.layers.length; j++) { if (d.layers[j].name === '__NAME__') { src = d.layers[j]; break; } }
      if (!src) { 'GROUP_ERR|no such layer: __NAME__'; }
      else { src.move(tgt, ElementPlacement.INSIDE); 'GROUP_OK|move|' + src.name + '->' + tgt.name; }
    }
  } else if (op === 'ungroup') {
    var g2 = findSet('__NAME__');
    if (!g2) { 'GROUP_ERR|no such group: __NAME__'; }
    else { g2.ungroup(); 'GROUP_OK|ungroup|__NAME__'; }
  }
} catch (e) { 'GROUP_ERR|' + e.name + ': ' + e.message; }
"""

JSX_LAYER_SMART = """
var op = '__OP__';
var d = app.activeDocument;
try {
  if (op === 'place') {
    var fp = '__FILE__';
    var f = new File(fp);
    if (!f.exists) { 'SMART_ERR|file not found: ' + fp; }
    else {
      var doc2 = app.open(f);
      var nm = doc2.activeLayer.name;
      var dup = doc2.activeLayer.duplicate(d, ElementPlacement.PLACEATBEGINNING);
      doc2.close(SaveOptions.DONOTSAVECHANGES);
      app.activeDocument = d;
      d.activeLayer = dup;
      'SMART_OK|placed|' + dup.name + '|' + d.layers.length;
    }
  } else if (op === 'convert') {
    var r1 = new ActionReference();
    r1.putEnumerated(charIDToTypeID('Lyr '), charIDToTypeID('Ordn'), charIDToTypeID('Trgt'));
    var dsc = new ActionDescriptor();
    dsc.putReference(charIDToTypeID('null'), r1);
    executeAction(stringIDToTypeID('newPlacedLayer'), dsc, DialogModes.NO);
    'SMART_OK|converted|' + d.activeLayer.name;
  } else if (op === 'rasterize') {
    var r2 = new ActionReference();
    r2.putEnumerated(charIDToTypeID('Lyr '), charIDToTypeID('Ordn'), charIDToTypeID('Trgt'));
    var d2 = new ActionDescriptor();
    d2.putReference(charIDToTypeID('null'), r2);
    executeAction(stringIDToTypeID('rasterizeLayer'), d2, DialogModes.NO);
    'SMART_OK|rasterized|' + d.activeLayer.name;
  }
} catch (e) { 'SMART_ERR|' + e.name + ': ' + e.message; }
"""


def m_selection_set(params):
    # 也接受 op 作为别名：MCP/CLI 那边习惯叫 op，之前传 op 会被静默当成 replace
    mode = str(params.get("mode") or params.get("op") or "replace").lower()
    if mode not in ("replace", "add", "subtract", "intersect", "all", "none", "inverse"):
        raise ValueError("mode 只能是 replace / add / subtract / intersect / all / none / inverse")
    b = params.get("bounds") or [0, 0, 100, 100]
    if not (isinstance(b, (list, tuple)) and len(b) == 4):
        raise ValueError("bounds 需要 4 个数 [left, top, right, bottom]")
    payload = "[[%s,%s],[%s,%s]]" % (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
    jsx = JSX_SELECTION_SET.replace("__BOUNDS__", payload).replace("__MODE__", mode)
    r = run_jsx(jsx, timeout=60)
    out = (r.get("out") or "").strip()
    if "SELSET_DEAD" in out:
        seg = out.split("|")
        return {"ok": False, "mode": mode, "out": out, "ms": r.get("ms"),
                "reason": "选区没建上：本构建的 selection.select 只认四点闭合数组，两点对角形式会静默失败",
                "hint": "这条已经自动按四点发了；还是失败说明坐标越界或文档不可选。试试 doc.get 看 width/height，"
                        "或 selection.subject / selection.colorRange 这类不靠坐标的选法"}
    if "SELSET_OK" in out:
        seg = out.split("|")
        return {"ok": True, "mode": mode, "bounds": (seg[2] if len(seg) > 2 else ""),
                "out": out, "ms": r.get("ms")}
    return {"ok": False, "reason": out or r.get("err") or "选区操作失败", "ms": r.get("ms")}


def m_channel_op(params):
    """Alpha 通道操作 —— 图层蒙版的替代路线。

    op = add    建一个 Alpha 通道（name 可选，默认由 PS 命名）
    op = store  把当前选区存进通道（先 selection.set 建选区）
    op = load   把通道内容变回选区
    op = fill   往通道里画（cover='all' 涂满文档，否则涂当前选区）
    op = remove 删掉通道（组件通道会被拒）
    op = info   只看通道数

    参数：op（必填）、name / index 定位通道、rgb / hex + cover（fill 用）
    选通道的优先级：name > index > 最后一个通道

    为什么需要这个：本构建把图层蒙版整个删掉了 ——
      layer.layerMask / applyAddMask / applyRevealSelection 全是 undefined；
      Mk  建蒙版报 -1715（Nw 结构）或 -25920（null 结构）；
      layerMaskDensity / Feather 六个属性只读，赋值抛异常；
      app.runMenuItem('addLayerMask*') 报「对象 <未知的>菜单项目 当前不可用」并弹模态框。
    但 Alpha 通道这条路是通的：建通道 / 存选区 / 取选区 / 往通道画 / 删通道，五项实测全过。
    要做「蒙版效果」，用 store 把选区存进 Alpha 当作蒙版数据，用 load 取回来再 clear 或 fill。
    """
    op = str(params.get("op") or params.get("action") or "").strip().lower().replace("-", "").replace("_", "")
    if op not in ("add", "store", "load", "fill", "remove", "info"):
        raise ValueError("op 只能是 add / store / load / fill / remove / info，收到：%r" % (params.get("op") or params.get("action")))
    nm = str(params.get("name") or "").strip()
    try:
        idx = int(params.get("index", -1))
    except Exception:
        idx = -1

    r_val, g_val, b_val = 255, 255, 255
    if op == "fill":
        rgb = params.get("rgb")
        hx = str(params.get("hex") or "").strip().lstrip("#")
        if rgb is not None:
            if not isinstance(rgb, (list, tuple)) or len(rgb) < 3:
                raise ValueError("rgb 要给 [r,g,b] 三个 0-255 的数")
            r_val, g_val, b_val = [int(x) for x in rgb[:3]]
        elif hx:
            if len(hx) != 6:
                raise ValueError("hex 要给 6 位，例如 '#FF8800'")
            r_val = int(hx[0:2], 16)
            g_val = int(hx[2:4], 16)
            b_val = int(hx[4:6], 16)
    cover = str(params.get("cover") or "selection").strip().lower()
    if cover not in ("all", "selection"):
        raise ValueError("cover 只能是 all / selection，收到：%r" % cover)

    src = (JSX_CHANNEL_OP
           .replace("__OP__", op)
           .replace("__NAME__", nm)
           .replace("__IDX__", str(idx))
           .replace("__COVER__", cover)
           .replace("__R__", str(r_val))
           .replace("__G__", str(g_val))
           .replace("__B__", str(b_val)))
    r = run_jsx(src, 90)
    if r["rc"] != 0:
        raise RuntimeError(r["err"] or "channel.op 失败")
    out = (r.get("out") or "").strip()
    if "CHOP_ERR" in out:
        code = out.split("|", 1)[1] if "|" in out else out
        hints = {
            "no-channel": "找不到这个通道：检查 name / index",
            "component-channel": "组件通道（红/绿/蓝）不能删也不能画，只能操作 Alpha 通道",
            "no-selection": "没有选区。先 selection.set 建一个，或 fill 时传 cover='all'",
            "no-document": "没有打开的文档。先 doc.new 建一个，或 doc.open 打开一个",
        }
        raise ValueError("channel.op 失败：%s%s" % (code, ("。" + hints[code]) if code in hints else ""))
    if "CHOP_OK" not in out:
        raise RuntimeError("channel.op 返回没认出来：%s" % (out or "<空>"))
    body = out.split("|", 1)[1] if "|" in out else ""
    return {"ok": True, "op": op, "out": out, "body": body, "ms": r["ms"], "via": r.get("via")}


def m_selection_store(params):
    """把当前选区存进一个 Alpha 通道。是 channel.op {op:'store'} 的等价入口。

    2026-11-18 翻案：原来这个方法第一句就是 raise，理由写「ActionManager 的 Dplc 与 slct
    都被禁」。那条判的是 AM 路线。走 DOM 的 d.selection.store(channel, SelectionType.REPLACE)
    完全可用，实测把 80,60,300,220 的矩形存进去、取回来边界一模一样。

    2026-11-24 修两个漏洞（v2.24 复检 A1.2）：
      a) 不给 name 时原来先 channel.op add 再 store —— 两次 RPC 之间活动通道被切走，
         选区上下文丢了，store 报 no-selection，留下一个空壳通道。
      b) 给一个不存在的新名字时原来直接 store，报 no-channel，入口不会自动 add。
    两边一个病根：建通道和存选区被拆成了两次调用。现在合并成一段 JSX，
    同一个 evalScript 里 add 完立刻 store，中间不让出执行权。

    参数：name（通道名，不给就自动起一个）/ channel（同上，别名）
    """
    nm = str(params.get("name") or params.get("channel") or "").strip()
    if not nm:
        nm = "yg-sel-%d" % int(__import__("time").time())
    if len(nm) > 60:
        raise ValueError("通道名太长（最多 60 字符）：%s" % nm[:40])

    jsx = """
(function () {
  var d = app.activeDocument;
  try {
    var s = d.selection.bounds;
    if (!s || s.length < 4) { return 'SELSTORE_ERR|no-selection|选区是空的'; }
  } catch (e) { return 'SELSTORE_ERR|no-selection|' + e.message; }

  var ch = null;
  for (var i = 0; i < d.channels.length; i++) {
    if (d.channels[i].name === '__NM__') { ch = d.channels[i]; break; }
  }
  var created = false;
  if (!ch) {
    try { ch = d.channels.add(); ch.name = '__NM__'; created = true; }
    catch (e) { return 'SELSTORE_ERR|add-failed|' + e.message; }
  }
  try {
    app.activeDocument = d;
    d.activeChannels = [ch];
    d.selection.store(ch, SelectionType.REPLACE);
    app.activeDocument = d;
  } catch (e) { return 'SELSTORE_ERR|store-failed|' + e.message; }

  var lo = d.channels[0] ? null : null;
  var w = d.width.as('px'), h = d.height.as('px');
  return 'SELSTORE_OK|' + ch.name + '|' + (created ? 'created' : 'reused') +
         '|' + w + 'x' + h + '|ch=' + d.channels.length;
})();
""".replace("__NM__", nm.replace("'", "\\'"))

    r = run_jsx(jsx, timeout=90)
    out = (r.get("out") or "").strip()
    err = (r.get("err") or "").strip()

    if out.startswith("SELSTORE_OK|"):
        seg = out.split("|")
        return {"ok": True, "channel": seg[1], "reused": seg[2] == "reused",
                "canvas": seg[3], "channels": seg[4] if len(seg) > 4 else "",
                "out": out, "ms": r.get("ms"), "via": r.get("via"),
                "note": "选区已存成 Alpha 通道。取回用 channel.op {op:'load', name:%r}" % seg[1]}

    if out.startswith("SELSTORE_ERR|"):
        seg = out.split("|", 3)
        why = seg[1] if len(seg) > 1 else "unknown"
        detail = seg[2] if len(seg) > 2 else ""
        if why == "no-selection":
            raise ValueError("没有选区可以存。先 selection.set 做出选区再调这个（%s）" % detail)
        if why == "add-failed":
            raise RuntimeError("建 Alpha 通道失败：%s" % detail)
        raise RuntimeError("存选区失败：%s" % detail)

    raise RuntimeError("存选区返回不认识的结果：out=%r err=%r" % (out, err))


def m_color_sample(params):
    x, y = params.get("x"), params.get("y")
    if x is None or y is None:
        raise ValueError("需要 x / y（像素坐标）")
    jsx = JSX_COLOR_SAMPLE.replace("__X__", str(int(x))).replace("__Y__", str(int(y)))
    r = run_jsx(jsx, timeout=60)
    out = (r.get("out") or "").strip()
    if "SAMPLE|" in out:
        parts = out.split("|")
        rgb = [int(v) for v in parts[1].split(",")]
        hsb = [int(v) for v in parts[2].split(",")]
        return {"ok": True, "x": int(x), "y": int(y), "rgb": rgb, "hsb": hsb,
                "hex": "#%02X%02X%02X" % (rgb[0], rgb[1], rgb[2]), "ms": r.get("ms")}
    return {"ok": False, "reason": out or r.get("err") or "取色失败", "ms": r.get("ms")}


def _jsx_out(r):
    """run_jsx 返回 dict，取 out。所有方法都走这个，别直接 .strip()。"""
    if isinstance(r, dict):
        return r.get("out") or ""
    return r or ""


def m_layer_trnf(params):
    """ActionManager 版自由变换：缩放 + 旋转 + 平移，一次调用完成。

    这是 2026-11-18 找到的「绕过 DOM 缺失」的路子。本构建没有
    Layer.transform() / skew() / flip()（typeof 全是 undefined），
    但 executeAction(Trnf) 一直是通的，只是要喂对参数键：

      Wdth / Hght  + #Prc  -> 按百分比缩放（50 = 一半，200 = 两倍）
      Wdth / Hght  + #Pxl  -> 按绝对像素缩放（宽度直接设成多少 px）
      Angl         + #Ang  -> 旋转（30 = 30 度）
      Ofst.Hrzn/Vrtc + #Pxl -> 平移

    三项可以同时给，实测全部生效。
    相比之下旧的 layer.transform 要 resize + rotate + translate 三次调用，
    这个只要一次，快 2~3 倍，而且能指定绝对像素尺寸。

    与旧方法的分工：
      layer.transform  —— 走 DOM resize/rotate/translate，支持锚点 anchor
      layer.trnf（本方法）—— 走 ActionManager，支持绝对像素 + 百分比混着说
                           但不支持锚点（永远是中心）

    参数：
      index / name    定位图层（都不给用活动层）
      scale           等比百分比（100 = 不变）
      scale_x/scale_y 单轴百分比，缺的一轴不缩放
      width / height  绝对像素尺寸（给了就切到 #Pxl 单位）
                      只给一个时，另一个按原尺寸算出来，以保持宽高比
      rotate          旋转角度（正 = 顺时针）
      dx / dy         平移像素

    失败形态（都是报错，不卡死，比 resize 安全）：
      空层     -> TRNF_ERR|n=-1
      背景层   -> TRNF_ERR|n=-25920
    """
    idx = int(params.get("index", params.get("i", -1)) or -1)
    lname = str(params.get("name") or params.get("layer") or "")

    def _f(key, default=None):
        v = params.get(key)
        if v is None or v == "":
            return default
        try:
            return float(v)
        except (TypeError, ValueError):
            raise ValueError("%s 必须是数字，收到 %r" % (key, v))

    width = _f("width")
    height = _f("height")
    use_px = width is not None or height is not None

    if use_px:
        # 注意：Wdth/Hght 的 #Pxl 单位在这个构建里并不是「设成多少像素」，
        # 数值照样被当百分比（原 200x100 + width=400 -> 800x100，即 4 倍）。
        # 所以这里先读原尺寸，把「目标像素」换算成百分比，然后一律发 #Prc。
        if width is not None and width <= 0:
            raise ValueError("width 必须 > 0，收到 %r" % width)
        if height is not None and height <= 0:
            raise ValueError("height 必须 > 0，收到 %r" % height)
        r0 = run_jsx("var d=app.activeDocument; var b=d.activeLayer.bounds; "
                     "String(Number(b[2]-b[0]))+'|'+String(Number(b[3]-b[1]));", 30)
        out0 = (r0.get("out") or "").strip()
        try:
            _cw, _ch = out0.split("|")[:2]
            cw, ch = float(_cw), float(_ch)
        except (ValueError, IndexError):
            raise RuntimeError("读当前图层尺寸失败：%r" % out0)
        if cw <= 0 or ch <= 0:
            raise ValueError("当前图层宽或高为 0（空层），算不出百分比，先画点东西")
        if width is not None and height is not None:
            sx = width / cw * 100.0
            sy = height / ch * 100.0
        elif width is not None:
            sx = width / cw * 100.0
            sy = sx                      # 只给一个轴就等比
        else:
            sy = height / ch * 100.0
            sx = sy
        use_px = False                   # 改成百分比发
        _sizes = {"from": [cw, ch]}
    else:
        _sizes = {}
        sc = _f("scale")
        sx = _f("scale_x", _f("scalex"))
        sy = _f("scale_y", _f("scaley"))
        if sc is not None:
            sx = sc if sx is None else sx
            sy = sc if sy is None else sy
        if sx is None and sy is None:
            sx = sy = 0.0  # 0 = 不改尺寸
        elif sx is None:
            sx = 0.0
        elif sy is None:
            sy = 0.0
        if (sx or 0) < 0 or (sy or 0) < 0:
            raise ValueError(
                "scale 不能是负数。实测 Wdth=-50 会被当成 +50（缩小一半），"
                "所以要翻转请按目标尺寸重画，或先翻转画布再贴。"
            )

    rot = _f("rotate", 0.0)
    dx = _f("dx", 0.0)
    dy = _f("dy", 0.0)
    if not any((sx, sy, rot, dx, dy)):
        raise ValueError("什么都没给：至少给 scale / scale_x / width / height / rotate / dx / dy 之一")

    jsx = JSX_LAYER_TRNF
    for key, val in (
        ("__LNAME__", json.dumps(lname, ensure_ascii=False)[1:-1]),
        ("__IDX__", str(idx)),
        ("__USE_PXL__", "true" if use_px else "false"),
        ("__SX__", repr(float(sx or 0))),
        ("__SY__", repr(float(sy or 0))),
        ("__ROT__", repr(float(rot or 0))),
        ("__DX__", repr(float(dx or 0))),
        ("__DY__", repr(float(dy or 0))),
    ):
        jsx = jsx.replace(key, val)

    r = run_jsx(jsx, 120)
    if r["rc"] != 0:
        raise RuntimeError(r["err"] or "trnf 失败")
    out = (r.get("out") or "").strip()
    if "TRNF_ERR" in out:
        body = out.split("|", 1)[1] if "|" in out else out
        if body.startswith("no-layer"):
            raise ValueError("找不到目标图层：index=%s name=%r" % (idx, lname))
        if "-1" in body:
            raise ValueError("这个图层是空的（宽或高为 0），变换没有对象。先画点东西，或换一个层。")
        if "-25920" in body:
            raise ValueError(
                "背景层不能直接变换。先 layer.move {unbg} 或直接 set isBackgroundLayer=false，再调这个。"
            )
        raise RuntimeError("trnf 失败：%s" % body)
    if "TRNF_NOOP" in out:
        return {"ok": True, "noop": True, "bounds": out.split("|")[-1], "out": out, "ms": r["ms"]}
    if "TRNF_DEAD" in out:
        return {"ok": False, "out": out, "ms": r["ms"],
                "reason": "命令回了成功但 bounds 没变、历史也没新增 —— 这次变换被吃了",
                "hint": "检查目标层是不是被锁、是不是在智能对象里，或换 scale 试试"}
    if "TRNF_OK" not in out:
        return {"ok": False, "out": out, "ms": r["ms"], "reason": "没认出来的返回：%s" % out[:200]}

    parts = out.split("|")
    ret = {"ok": True, "applied": parts[1], "bounds": parts[3] if len(parts) > 3 else "",
           "unit": ("px" if use_px else "pct"), "out": out, "ms": r["ms"]}
    for p in parts:
        if p.startswith("dHist="):
            ret["d_hist"] = int(p.split("=", 1)[1])
        elif p.startswith("unit="):
            ret["unit_raw"] = p.split("=", 1)[1]
    if ret.get("d_hist", 0) < 1:
        ret["ok"] = False
        ret["reason"] = "命令返回成功但历史没新增 —— 变换可能没落地"
    return ret


def m_text_style(params):
    """文字样式一次性写 —— 字体 / 字号 / 字距 / 行距 / 缩放 / 基线 / 对齐 / 反锯齿 / 方向 / 自动字偶距 / 粗斜体 / 下划线 / 连字 / 点文字与段落文字互转 / 大小写。

    实测（2026-11-14，PS 27.9.1 精简版）：
      可写可读回：font、size、tracking、horizontalScale、verticalScale、baselineShift、
                  justification、antiAliasMethod、direction、autoKerning、fauxBold、
                  fauxItalic、fauxUnderline、hyphenate、kind（POINTTEXT/PARAGRAPHTEXT）
      受限：leading 在自动行距时报「文本设置为自动行距，并且没有特殊的行距值」，
            所以这里先 useAutoLeading=false 再写。
      不存在：TextCase（大小写枚举没有），只能改 contents 用 toUpperCase/toLowerCase 变通；
              convertToShape（转形状）是 undefined，本构建做不到；
              字符范围（局部字号/局部样式）DOM 和 ActionManager 全封，整层改才行。
    枚举取值：justify = LEFT/CENTER/RIGHT/LEFTJUSTIFIED/CENTERJUSTIFIED/RIGHTJUSTIFIED；
              antialias = NONE/CRISP/STRONG/SMOOTH（SHARP* 四个都不存在）；
              direction = HORIZONTAL/VERTICAL；kerning = METRICS/OPTICAL/MANUAL；
              kind = POINTTEXT/PARAGRAPHTEXT；capitalize = UPPER/LOWER。
    """
    try:
        idx = int(params.get("index", params.get("i", -1)))
    except Exception:
        idx = -1
    lname = str(params.get("name") or "")

    jsx = JSX_TEXT_STYLE
    jsx = jsx.replace("__LNAME__", lname.replace("\\", "\\\\").replace("'", "\\'"))
    jsx = jsx.replace("__IDX__", str(idx))
    jsx = jsx.replace("__FONT__", str(params.get("font") or "").replace("'", "").replace("\\", ""))
    for ph, key in (("__SIZE__", "size"), ("__TRACK__", "tracking"), ("__LEAD__", "leading"),
                    ("__HSCALE__", "hscale"), ("__VSCALE__", "vscale"), ("__BASELINE__", "baseline")):
        v = params.get(key)
        jsx = jsx.replace(ph, "null" if v is None else str(float(v)))
    jsx = jsx.replace("__JUSTIFY__", str(params.get("justify") or "").upper())
    jsx = jsx.replace("__AA__", str(params.get("antialias") or params.get("aa") or "").upper())
    jsx = jsx.replace("__DIRECTION__", str(params.get("direction") or "").upper())
    jsx = jsx.replace("__KERNING__", str(params.get("kerning") or "").upper())
    for ph, key in (("__FAUX_BOLD__", "faux_bold"), ("__FAUX_ITALIC__", "faux_italic"),
                    ("__HYPHENATE__", "hyphenate")):
        v = params.get(key)
        jsx = jsx.replace(ph, "null" if v is None else ("true" if v else "false"))
    jsx = jsx.replace("__FAUX_UNDERLINE__", str(params.get("faux_underline") or ""))
    jsx = jsx.replace("__KIND__", str(params.get("kind") or "").upper())
    jsx = jsx.replace("__CAPS__", str(params.get("capitalize") or params.get("caps") or "").upper())

    r = run_jsx(jsx, timeout=90)
    out = (_jsx_out(r) or "").strip()
    if "TSTYLE_OK|" not in out:
        return {"ok": False, "reason": out or r.get("err") or "文字样式失败", "ms": r.get("ms")}
    body = out.split("TSTYLE_OK|", 1)[1]
    seg = body.split("|")
    applied = [x for x in (seg[0] or "").split(",") if x]
    name = warn = readback = ""
    for s in seg[1:]:
        if s.startswith("name="):
            name = s[5:]
        elif s.startswith("warn="):
            warn = s[5:]
        elif s.startswith("readback="):
            readback = s[9:]
    res = {"ok": True, "layer": name, "applied": applied, "ms": r.get("ms")}
    if "auto-swap" in seg:
        res["auto_swap"] = True
        res["note"] = "活动层不是文字层，已自动切到文档里第一个文字层"
    warnings = [w for w in warn.split(";") if w]
    # 带 :fallback / :no-effect 的是"写了但没真生效"，单独列出来给调用方看
    no_effect = [w for w in warnings if (":fallback" in w or ":no-effect" in w)]
    if warnings:
        res["warnings"] = warnings
        res["partial"] = True
    if no_effect:
        res["no_effect"] = no_effect
    if readback:
        kv = {}
        for pair in readback.split(";"):
            if "=" in pair:
                k, v = pair.split("=", 1)
                kv[k] = v
        res["readback"] = kv
    return res


# ---------------------------------------------------------------------------
# v2.23 ActionManager 桥：把 ExtendScript DOM 没暴露的能力接出来
# 依据：PS 28.0 的 Photoshop.exe 里这些功能的代码都在（字符串扫描证实），
#      只是 JS 绑定没暴露；executeAction 这层是通的。
# 铁律：executeAction 不抛不代表真的做了，一律用历史条数 + 结果读回验证。
# ---------------------------------------------------------------------------

_AM_SEL_ACTIONS = {
    "replace": "Rplc", "add": "Add ", "subtract": "Sbt ", "intersect": "Intr",
}


def _am_action(params):
    a = str(params.get("action") or params.get("op") or "replace").strip().lower()
    cid = _AM_SEL_ACTIONS.get(a)
    if not cid:
        raise ValueError(
            "action 只能是 replace / add / subtract / intersect，收到：%s" % a)
    return cid


def _am_bounds(doc=None):
    """读当前选区边界（没有选区返回 None）。"""
    out = (run_jsx("var s='';try{s=String(app.activeDocument.selection.bounds);}"
                   "catch(e){s='NONE';}s;").get("out") or "").strip()
    return None if out in ("", "NONE") else out


def _am_parse(out):
    """把 AM_OK|event|dHist=N|last=xxx|sel=xxx 解析成 dict，并判定是否真的改了东西。"""
    d = {"ok": True, "out": out}
    for p in (out or "").split("|")[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            d[k] = v
        elif p and "event" not in d:
            d["event"] = p
    try:
        d["d_hist"] = int(d.get("dHist", "0"))
    except Exception:
        d["d_hist"] = 0
    d["last"] = d.get("last") or ""
    d["changed"] = d["d_hist"] > 0 or (d.get("sel") not in (None, "", "NONE"))
    if not d["changed"]:
        d["ok"] = False
        d["reason"] = "命令返回成功但历史没新增、选区也没变 —— 这个命令在本构建被吃了"
        d["hint"] = "换参数再试，或确认当前文档/图层状态满足前置条件"
    return d


def m_am_run(params):
    """通用 ActionManager 桥：直接下 executeAction。

    event  — 事件名（4 字符 charID 或完整 stringID），如 "HStr" / "autoCutout"
    desc   — 描述符，格式见 JSX_AM_BRIDGE 的 __amDesc
    dialog — true 时弹对话框（会卡死，慎用）

    返回 dHist（历史新增条数）+ last（最后一步的名字）+ sel（选区边界）。
    dHist=0 且 sel 没变，说明命令被吃了，视为失败。
    """
    raw_event = params.get("event")
    event = "" if raw_event is None else str(raw_event)
    if not event.strip():
        raise ValueError("am.run 需要 event（4 字符 charID 或完整 stringID）")
    # 4 字符 charID 里有靠尾部空格对齐的（"Mk  " / "Trnf" / "Lefx" 之类），
    # 绝对不能 strip：strip 之后 "Mk  " 变 "Mk"，__cid 就会走 stringIDToTypeID('Mk')
    # 而那个 ID 不存在，报 -25920「命令<未知的>当前不可用」，看着像命令被裁。
    if len(event) != 4 and not event.isascii():
        raise ValueError("am.run 的 event 只能是 4 字符 charID 或纯 ASCII 的 stringID")
    desc = params.get("desc") or {}
    if not isinstance(desc, dict):
        raise ValueError("desc 必须是对象")
    spec = {"event": event, "desc": desc, "dialog": bool(params.get("dialog"))}
    code = (
        "var __spec = " + json.dumps(spec, ensure_ascii=False) + ";\n"
        "try { __amOut = __amRun(__spec); } catch (e) { "
        "__amOut = 'AM_ERR|n=' + e.number + '|' + String(e.message).split('\\n')[0]; }\n"
        "__amOut;"
    )
    r = run_jsx(JSX_AM_BRIDGE + "\n" + code)
    out = (r.get("out") or "").strip()
    if out.startswith("AM_ERR"):
        raise RuntimeError("ActionManager 执行失败：" + out)
    if "AM_OK" not in out:
        raise RuntimeError("ActionManager 返回异常：%s" % (out or "<空>"))
    d = _am_parse(out)
    d["event"] = event
    return d


def m_selection_color_range(params):
    """色彩范围选人（ClrR）。改的是选区，不是图层。"""
    fuzz = params.get("fuzziness")
    fuzz = 40 if fuzz is None else int(round(float(fuzz)))
    if fuzz < 0 or fuzz > 200:
        raise ValueError("fuzziness 取值 0~200，收到：%s" % fuzz)

    rgb = params.get("rgb") or params.get("color")
    if rgb is None:
        out = (run_jsx("var c='';try{c=String(app.foregroundColor.rgb.hexValue);}"
                       "catch(e){c='';}c;").get("out") or "").strip()
        if len(out) != 6:
            raise ValueError("没给 rgb，也读不到前景色")
        rgb = [int(out[0:2], 16), int(out[2:4], 16), int(out[4:6], 16)]
    if isinstance(rgb, str):
        s = rgb.lstrip("#")
        if len(s) != 6:
            raise ValueError("rgb 字符串必须是 6 位 hex，收到：%s" % rgb)
        rgb = [int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)]
    if not isinstance(rgb, (list, tuple)) or len(rgb) != 3:
        raise ValueError("rgb 必须是 [r,g,b] 三个 0~255 的数")
    rgb = [float(x) for x in rgb]

    spec = {
        "event": "ClrR",
        "desc": {
            "null": {"t": "ref", "v": {"prop": "Chnl", "name": "fsel"}},
            "Fzns": {"t": "int", "v": fuzz},
            "Mnm ": {"t": "obj", "cls": "RGBC", "v": {"desc": {
                "Rd  ": {"t": "dbl", "v": rgb[0]},
                "Grn ": {"t": "dbl", "v": rgb[1]},
                "Bl  ": {"t": "dbl", "v": rgb[2]}}}},
            "Mxm ": {"t": "obj", "cls": "RGBC", "v": {"desc": {
                "Rd  ": {"t": "dbl", "v": rgb[0]},
                "Grn ": {"t": "dbl", "v": rgb[1]},
                "Bl  ": {"t": "dbl", "v": rgb[2]}}}},
        },
    }
    code = (
        "var __spec = " + json.dumps(spec, ensure_ascii=False) + ";\n"
        "try { __amOut = __amRun(__spec); } catch (e) { "
        "__amOut = 'AM_ERR|n=' + e.number + '|' + String(e.message).split('\\n')[0]; }\n"
        "__amOut;"
    )
    r = run_jsx(JSX_AM_BRIDGE + "\n" + code)
    out = (r.get("out") or "").strip()
    if "AM_OK" not in out:
        raise RuntimeError("色彩范围失败：%s" % (out or "<空>"))
    b = _am_bounds()
    d = _am_parse(out)
    d["fuzziness"] = fuzz
    d["rgb"] = rgb
    d["bounds"] = b
    if b is None:
        d["ok"] = False
        d["reason"] = "色彩范围执行了但没选出任何东西（容差太小，或画布上没有这个颜色）"
        d["hint"] = "调大 fuzziness，或确认 rgb 与画面里的颜色一致"
    return d


def m_selection_subject(params):
    """选择主体（autoCutout）。实测 5~10 秒，慢但准。"""
    spec = {
        "event": "autoCutout",
        "desc": {
            "null": {"t": "ref", "v": {"prop": "Chnl", "name": "fsel"}},
            "sampleAllLayers": {"t": "bool", "v": bool(params.get("sample_all_layers"))},
        },
    }
    code = (
        "var __spec = " + json.dumps(spec, ensure_ascii=False) + ";\n"
        "try { __amOut = __amRun(__spec); } catch (e) { "
        "__amOut = 'AM_ERR|n=' + e.number + '|' + String(e.message).split('\\n')[0]; }\n"
        "__amOut;"
    )
    r = run_jsx(JSX_AM_BRIDGE + "\n" + code, timeout=180)
    out = (r.get("out") or "").strip()
    if "AM_OK" not in out:
        raise RuntimeError("选择主体失败：%s" % (out or "<空>"))
    b = _am_bounds()
    d = _am_parse(out)
    d["bounds"] = b
    d["note"] = "本命令会跑 5~10 秒，属正常；结果是选区，不是抠图"
    if b is None:
        d["ok"] = False
        d["reason"] = "选择主体执行了但没选出任何东西（画布可能是纯色或没有可识别主体）"
    return d


def m_layer_defringe(params):
    """去边（Dfrg）。作用在当前图层。"""
    w = params.get("width")
    w = 1.0 if w is None else float(w)
    if w <= 0:
        raise ValueError("width 必须 > 0，收到：%s" % w)
    spec = {"event": "Dfrg", "desc": {"Wdth": {"t": "td", "unit": "#Pxl", "v": w}}}
    code = (
        "var __spec = " + json.dumps(spec, ensure_ascii=False) + ";\n"
        "try { __amOut = __amRun(__spec); } catch (e) { "
        "__amOut = 'AM_ERR|n=' + e.number + '|' + String(e.message).split('\\n')[0]; }\n"
        "__amOut;"
    )
    r = run_jsx(JSX_AM_BRIDGE + "\n" + code)
    out = (r.get("out") or "").strip()
    if "AM_OK" not in out:
        raise RuntimeError("去边失败：%s" % (out or "<空>"))
    d = _am_parse(out)
    d["width"] = w
    if d["d_hist"] < 1:
        d["ok"] = False
        d["reason"] = "去边命令回了成功但历史没新增 —— 当前图层可能是空层或纯色层，没有可去的边缘"
    return d


def m_layer_hue_sat(params):
    """色相/饱和度（HStr）。作用于当前图层，不可逆，先备份。"""
    h = params.get("hue")
    s = params.get("saturation")
    l = params.get("lightness")
    if h is None and s is None and l is None and not params.get("colorize"):
        raise ValueError("hue / saturation / lightness / colorize 至少要给一个")
    item = {"Clrz": {"t": "bool", "v": bool(params.get("colorize"))}}
    for key, val, tag in (("hue", h, "H   "), ("saturation", s, "Strt"), ("lightness", l, "Lght")):
        if val is None:
            val = 0
        iv = int(round(float(val)))
        if iv < -180 or iv > 180:
            raise ValueError("%s 取值 -180~180，收到：%s" % (key, val))
        item[tag] = {"t": "int", "v": iv}
    spec = {
        "event": "HStr",
        "desc": {
            "null": {"t": "ref", "v": {"enum": True, "cls": "AdjL", "type": "Ordn", "val": "Trgt"}},
            "Adjs": {"t": "list", "v": [{"t": "obj", "cls": "HStr", "v": {"desc": item}}]},
        },
    }
    code = (
        "var __spec = " + json.dumps(spec, ensure_ascii=False) + ";\n"
        "try { __amOut = __amRun(__spec); } catch (e) { "
        "__amOut = 'AM_ERR|n=' + e.number + '|' + String(e.message).split('\\n')[0]; }\n"
        "__amOut;"
    )
    r = run_jsx(JSX_AM_BRIDGE + "\n" + code)
    out = (r.get("out") or "").strip()
    if "AM_OK" not in out:
        raise RuntimeError("色相/饱和度失败：%s" % (out or "<空>"))
    d = _am_parse(out)
    d["applied"] = {k: v for k, v in (("hue", h), ("saturation", s), ("lightness", l))
                    if v is not None}
    if d["d_hist"] < 1:
        d["ok"] = False
        d["reason"] = "色相/饱和度命令回了成功但历史没新增 —— 本层可能没有像素内容"
    return d


def m_font_list(params):
    """列出系统字体（本机 608 个）。参数 filter 子串过滤（名字/PostScript 名/家族/字重都匹配），limit 默认 200 上限 1000。

    resourceName（textItem.font 要填的值）就是返回里的 postScriptName，
    例如 DengXian-Light、AdobeHeitiStd-Regular。返回的 name 是显示名，不能直接赋给 font。
    """
    flt = str(params.get("filter") or params.get("q") or "")
    _lim = params.get("limit")
    if _lim is None or _lim == "":
        lim = 200
    else:
        try:
            lim = int(_lim)
        except Exception:
            lim = 200
    lim = max(1, min(lim, 1000))
    jsx = JSX_FONT_LIST.replace("__FILTER__", flt.replace("'", "").replace("\\", ""))
    jsx = jsx.replace("__LIMIT__", str(lim))
    r = run_jsx(jsx, timeout=120)
    out = (_jsx_out(r) or "").strip()
    if "FONT_OK|" not in out:
        return {"ok": False, "reason": out or r.get("err") or "字体列表失败", "ms": r.get("ms")}
    body = out.split("FONT_OK|", 1)[1]
    parts = body.split("|", 2)
    total = parts[0].replace("total=", "")
    hitn = parts[1].replace("hit=", "")
    rows = parts[2] if len(parts) > 2 else ""
    fonts = []
    for item in rows.split(" ;; "):
        if not item:
            continue
        f = item.split("|")
        if len(f) >= 4:
            fonts.append({"postScriptName": f[0], "name": f[1], "family": f[2], "style": f[3]})
    return {"ok": True, "total": int(total), "count": int(hitn), "fonts": fonts,
            "filter": flt, "ms": r.get("ms")}


def m_text_format(params):
    def num(k, cast):
        v = params.get(k)
        return "null" if v is None else str(cast(v))
    jsx = (JSX_TEXT_FORMAT
           .replace("__IDX__", str(int(params.get("index", -1))))
           .replace("__LNAME__", str(params.get("name") or ""))
           .replace("__JUST__", str(params.get("justification") or ""))
           .replace("__TRACK__", num("tracking", int))
           .replace("__LEAD__", num("leading", float))
           .replace("__HSIZE__", num("horizontal_scale", float))
           .replace("__VSIZE__", num("vertical_scale", float))
           .replace("__FAUX__", str(params.get("faux") or ""))
           .replace("__SIZE__", num("size", float)))
    r = run_jsx(jsx, timeout=60)
    out = (r.get("out") or "").strip()
    if "TFMT_OK" in out:
        # justification 在本构建被封：JSX 会把它记成 'justification:ERR'，但整体仍回 TFMT_OK。
        # 不能让它藏进 ok:true 里 —— 单独拎出来告诉调用方哪一项没生效。
        warnings = []
        applied = []
        body = out.split("|", 1)[1] if "|" in out else ""
        # JSX 尾部拼了层名（形如 'TFMT_OK|justification:ERR||name=字'）。
        # 老版本是单竖线 '...|字'，两种都要能剥掉，否则层名会被当成参数名混进 applied。
        layer_name = ""
        if "||name=" in body:
            body, layer_name = body.split("||name=", 1)
        elif "|" in body:
            head, tail = body.rsplit("|", 1)
            if ":" not in tail and "," not in tail:
                body, layer_name = head, tail
        for part in [x for x in body.replace(";", ",").split(",") if x.strip()]:
            part = part.strip()
            # 必须用包含判定：'justification:ERR' 结尾就是 :ERR，但老格式里它后面还跟着层名，
            # 用 endswith 会漏判，把失败项塞进 applied 骗调用方。
            if ":ERR" in part:
                warnings.append("%s 未生效（本构建被封，报「该功能可能无法在这个版本中使用」）" % part.split(":ERR")[0])
            else:
                applied.append(part)
        res = {"ok": True, "out": out, "applied": applied, "layer": layer_name, "ms": r.get("ms")}
        if warnings:
            res["warnings"] = warnings
            res["partial"] = True
        return res
    return {"ok": False, "reason": out or r.get("err") or "文字排版失败", "ms": r.get("ms")}


def m_layer_group(params):
    op = str(params.get("op") or params.get("action") or "tree").lower()
    if op not in ("new", "tree", "move", "ungroup"):
        raise ValueError("op 只能是 new / tree / move / ungroup")
    jsx = (JSX_LAYER_GROUP.replace("__OP__", op)
           .replace("__NAME__", str(params.get("name") or ""))
           .replace("__GROUP__", str(params.get("group") or "")))
    r = run_jsx(jsx, timeout=90)
    out = (r.get("out") or "").strip()
    if out.startswith("GROUP_OK") or out.startswith("TREE|"):
        return {"ok": True, "out": out, "ms": r.get("ms")}
    return {"ok": False, "reason": out or r.get("err") or "图层组操作失败", "ms": r.get("ms")}


def m_layer_to_shape(params):
    """文字层转形状。

    本构建不可用（2026-11-18 三种写法实测）：
      - DOM 侧 textItem.convertToShape 是 undefined；
      - ActionManager 的 charIDToTypeID('CnvS') 能执行、不报错，但返回后
        activeLayer.kind 仍是 LayerKind.TEXT、dHist=0（空事件）；
      - stringIDToTypeID('CnvS') 与 stringIDToTypeID('convertToShape') 直接 -25920；
        而且 charIDToTypeID('CnvS') 的数值 1131312723 在字符串表里指向 canvasSize，
        说明这个 4 字符 ID 在这版里根本没绑到「转形状」。

    对照：同一份文档里 rasterize(RasterizeType.ENTIRELAYER) 是能用的
    （kind 变 LayerKind.NORMAL、dHist=1），所以问题不是文字层本身。

    替代：要矢量就用 path.build 直接画路径，或者 layer.rasterize 转成像素层。
    """
    raise ValueError(
        "layer.toShape 在本构建不可用：文字层转形状是【空事件】——"
        "DOM 的 textItem.convertToShape 是 undefined；"
        "ActionManager 的 charIDToTypeID('CnvS') 执行后不报错但 kind 仍是 TEXT、dHist=0；"
        "stringIDToTypeID('CnvS') 与 'convertToShape' 直接报 -25920；"
        "而且 1131312723 这个数在字符串表里指向的是 canvasSize，不是转形状。"
        "替代：①要矢量形状用 path.build 直接画路径 ②要像素层用 layer.rasterize（实测可用）"
    )


def m_text_range(params):
    """文本字符范围（局部改字号 / 局部样式）。

    本构建不可用（2026-11-18 实测）：
      - DOM 侧 textRange / characters / charRange / textItemRange / selection /
        selectedText / textStyleRange / textStyleRanges / paragraphStyleRanges
        九个属性全是 undefined；
      - ActionManager 的 RfnE / textRange 两个 4 字符 ID 与它们的 stringID 版本
        数值对不上（charIDToTypeID('TxtR') = 1417180242，而
        stringIDToTypeID('textRange') = 4611），用哪个都报 -25920；
      - UXP 的 photoshop.js 里也搜不到 textRange / textStyleRange。

    能做的：整层的 text.style 可以改字号、字距、行距、对齐、反锯齿、方向、
    字体（postScriptName）、伪粗斜体、下划线、水平/垂直缩放、基线偏移 ——
    这些是整层属性，不是字符范围。

    替代：要局部不同字号，拆成多个文字层，每层一个字号。
    """
    raise ValueError(
        "text.range 在本构建不可用：字符范围是【真没有】——"
        "DOM 的 textRange / characters / charRange / textItemRange / selection / "
        "selectedText / textStyleRange / textStyleRanges / paragraphStyleRanges 九个属性全 undefined；"
        "ActionManager 的 TxtR 与 textRange 数值对不上（1417180242 vs 4611），用哪个都 -25920；"
        "UXP 的 photoshop.js 里也搜不到。"
        "能做的：整层属性走 text.style（字号/字距/行距/对齐/反锯齿/方向/字体/伪粗斜体/缩放/基线）。"
        "替代：要局部不同字号就把文字拆成多个层，每层设一个字号。"
    )


def m_layer_mask(params):
    """图层蒙版：add / delete / invert / apply —— 本构建四个动作全封。

    实测（2026-11-14）：add 报「命令"建立:"当前不可用」；invert 早期版本曾可用，
    复核时同样被 ActionManager 拒；delete/apply 一律走被禁命令。因此整个方法入口直接
    raise，不再让调用方以为「invert 至少能用」。

    替代路线见下方 raise 里的说明（selection.set + layer.fill 做硬蒙版等）。
    """
    raise ValueError(
        "layer.mask 在本构建全封，但挡住它的东西跟以前写的不一样（2026-11-18 重测）："
        "① DOM 侧 layerMask / mask / hasMask / applyAddMask / applyAddVectorMask / "
        "applyRemoveMask / applyRevealSelection 全是 undefined；"
        "② ActionManager 的 Mk 事件本身没被裁（Mk + putClass(Lyr) 能建普通图层），"
        "但目标换成蒙版一律报 -25920 或 -1715；"
        "③ 参数属性 layerMaskDensity / layerMaskFeather / vectorMaskDensity / "
        "vectorMaskFeather / filterMaskDensity / filterMaskFeather 六个都能读到值，"
        "但赋值全部静默失败（读到 100，写完还是 100，不报错）。"
        "替代：走 Alpha 通道 —— channel.op {op:'add'} 建通道、"
        "channel.op {op:'store'} 把选区存进去、{op:'load'} 取回、"
        "{op:'fill'} 填色、{op:'remove'} 删掉。这条链 2026-11-18 实测全通。"
        "要真正的图层蒙版只能在界面里手动加。"
    )


def m_layer_smart(params):
    op = str(params.get("op") or "place").lower()
    if op not in ("place", "convert", "rasterize"):
        raise ValueError("op 只能是 place / convert / rasterize")
    jsx = (JSX_LAYER_SMART.replace("__OP__", op)
           .replace("__FILE__", str(params.get("file") or "").replace("\\", "/")))
    r = run_jsx(jsx, timeout=180)
    out = (r.get("out") or "").strip()
    if "SMART_OK" in out:
        return {"ok": True, "out": out, "ms": r.get("ms")}
    return {"ok": False, "reason": out or r.get("err") or "智能对象操作失败", "ms": r.get("ms")}


def m_window_state(params):
    """PS 窗口状态：Python 侧 EnumWindows，不执行任何 JSX。"""
    import ctypes
    from ctypes import wintypes
    import subprocess
    u = ctypes.windll.user32
    pid = None
    try:
        rr = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Photoshop.exe", "/FO", "CSV", "/NH"],
                            capture_output=True, text=True, timeout=20)
        for line in (rr.stdout or "").splitlines():
            if line.startswith('"Photoshop.exe'):
                pid = int(line.split('","')[1])
                break
    except Exception as e:
        return {"ok": False, "reason": "tasklist 失败: %s" % e}
    if not pid:
        return {"ok": False, "reason": "Photoshop.exe 没在运行"}
    found = []
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, lparam):
        wpid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if wpid.value != pid or not u.IsWindowVisible(hwnd):
            return True
        cls = ctypes.create_unicode_buffer(256)
        u.GetClassNameW(hwnd, cls, 256)
        ln = u.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(ln + 1)
        u.GetWindowTextW(hwnd, buf, ln + 1)
        rc = wintypes.RECT()
        u.GetWindowRect(hwnd, ctypes.byref(rc))
        found.append({"hwnd": int(hwnd), "class": cls.value, "title": buf.value,
                      "rect": [rc.left, rc.top, rc.right, rc.bottom],
                      "minimized": bool(u.IsIconic(hwnd)),
                      "zoomed": bool(u.IsZoomed(hwnd)),
                      "foreground": u.GetForegroundWindow() == hwnd})
        return True

    u.EnumWindows(EnumProc(cb), 0)
    return {"ok": True, "pid": pid, "count": len(found), "windows": found,
            "foreground": any(w["foreground"] for w in found),
            "all_minimized": all(w["minimized"] for w in found) if found else None}


JSX_DOC_NEW = """
try {
  var d = app.documents.add(UnitValue(__W__,'px'), UnitValue(__H__,'px'), __RES__, '__NAME__',
    __MODE__, __FILL__);
  'NEWDOC_OK|' + d.name + '|' + d.width.as('px') + 'x' + d.height.as('px');
} catch (e) { 'NEWDOC_ERR|' + e.name + '|' + e.message + '|line=' + e.line; }
"""

JSX_DOC_RESIZE = """
var d = app.activeDocument;
var before = d.width.as('px') + 'x' + d.height.as('px');
try {
  d.resizeImage(UnitValue(__W__,'px'), UnitValue(__H__,'px'), __RES__, __RESAMPLE__);
  'RESIZE_OK|' + before + '->' + d.width.as('px') + 'x' + d.height.as('px');
} catch (e) { 'RESIZE_ERR|' + e.name + ': ' + e.message; }
"""

JSX_DOC_RESIZE_CANVAS = """
var d = app.activeDocument;
var before = d.width.as('px') + 'x' + d.height.as('px');
try {
  d.resizeCanvas(UnitValue(__W__,'px'), UnitValue(__H__,'px'), __ANCHOR__);
  'CANVAS_OK|' + before + '->' + d.width.as('px') + 'x' + d.height.as('px');
} catch (e) { 'CANVAS_ERR|' + e.name + ': ' + e.message; }
"""

JSX_SEL_BORDER = r"""
var d = app.activeDocument;
var res = '';
try {
  var n0 = d.historyStates.length;
  var desc1 = new ActionDescriptor();
  var ref1 = new ActionReference();
  ref1.putProperty( charIDToTypeID('Chnl'), charIDToTypeID('fsel') );
  desc1.putReference( charIDToTypeID('null'), ref1 );
  desc1.putUnitDouble( charIDToTypeID('Wdth'), charIDToTypeID('#Pxl'), __W__ );
  __LOC__
  executeAction( charIDToTypeID('Brdr'), desc1, DialogModes.NO );
  var b = '';
  try { b = String(d.selection.bounds); } catch (eB) { b = 'NONE'; }
  res = 'BORD_OK|' + b + '|dH=' + (d.historyStates.length - n0);
} catch (e) {
  res = 'BORD_ERR|' + e.number + ':' + e.name + ':' + String(e.message).split(String.fromCharCode(10))[0];
}
res;
"""

JSX_SEL_REFINE = """
var d = app.activeDocument;
var s = d.selection;
var res = '';
var alive = true;
try { s.bounds; } catch (e0) { alive = false; }
try {
  if (!alive) {
    res = 'SEL_EMPTY|no-selection';
  } else {
    var op = '__OP__';
    if (op === 'feather') { s.feather(__R__); }
    else if (op === 'expand') { s.expand(__R__); }
    else if (op === 'contract') { s.contract(__R__); }
    else if (op === 'smooth') { s.smooth(__R__); }
    else if (op === 'grow') { s.grow(__R__, __CONT__); }
    else if (op === 'similar') { s.similar(__R__, __CONT__); }
    else if (op === 'translate') { s.translateBoundary(__DX__, __DY__); }
    else { res = 'REF_ERR|unknown-op'; }
    if (res === '') { res = 'REF_OK|' + op + '|r=__R__|' + d.selection.bounds.join(','); }
  }
} catch (e) { res = 'REF_ERR|' + e.name + ': ' + e.message; }
res;
"""

JSX_SEL_TO_PATH = """
var d = app.activeDocument;
var res = '';
var alive = true;
try { d.selection.bounds; } catch (e0) { alive = false; }
try {
  if (!alive) { res = 'SEL_EMPTY|no-selection'; }
  else {
    var n0 = d.pathItems.length;
    d.selection.makeWorkPath(__TOL__);
    var p = d.pathItems[d.pathItems.length - 1];
    res = 'STP_OK|' + (p.name || '') + '|paths=' + d.pathItems.length + '|add=' + (d.pathItems.length - n0);
  }
} catch (e) { res = 'STP_ERR|' + e.name + ': ' + e.message; }
res;
"""


JSX_PATH_READ = """
var d = app.activeDocument;
var res = '';
try {
  var p = null;
  var nm = '__NAME__';
  var idx = __IDX__;
  if (nm !== '') {
    for (var i = 0; i < d.pathItems.length; i++) {
      if (d.pathItems[i].name === nm) { p = d.pathItems[i]; break; }
    }
    if (!p) { res = 'PR_ERR|no-path-named:' + nm; }
  } else {
    if (idx < 0) { idx = d.pathItems.length - 1; }
    if (idx >= d.pathItems.length) { res = 'PR_ERR|index-out-of-range:' + idx + '/' + d.pathItems.length; }
    else { p = d.pathItems[idx]; }
  }
  if (p) {
    var subs = [];
    for (var s = 0; s < p.subPathItems.length; s++) {
      var sp = p.subPathItems[s];
      var pts = [];
      for (var k = 0; k < sp.pathPoints.length; k++) {
        var pt = sp.pathPoints[k];
        var a = pt.anchor, L = pt.leftDirection, R = pt.rightDirection;
        pts.push('[' + a[0] + ',' + a[1] + ',' + L[0] + ',' + L[1] + ',' + R[0] + ',' + R[1] + ',"' + String(pt.kind) + '"]');
      }
      var cl = sp.closed ? 'true' : 'false';
      subs.push('{"closed":' + cl + ',"operation":"' + String(sp.operation) + '","points":[' + pts.join(',') + ']}');
    }
    res = 'PR_OK|' + p.name + '|subPaths=' + p.subPathItems.length + '|data={"name":"' + p.name + '","kind":"' + String(p.kind) + '","subPaths":[' + subs.join(',') + ']}';
  }
} catch (e) { res = 'PR_ERR|' + e.name + ': ' + e.message; }
res;
"""

JSX_PATH_BUILD = """
var d = app.activeDocument;
var res = '';
try {
  var spec = __SPEC__;
  var subs = spec.subPaths;
  var infos = [];
  for (var s = 0; s < subs.length; s++) {
    var sd = subs[s];
    var pts = [];
    for (var k = 0; k < sd.points.length; k++) {
      var pd = sd.points[k];
      var ni = new PathPointInfo();
      var ax = pd[0], ay = pd[1];
      ni.anchor = [ax, ay];
      ni.leftDirection = [(pd.length > 2 && pd[2] !== null) ? pd[2] : ax, (pd.length > 3 && pd[3] !== null) ? pd[3] : ay];
      ni.rightDirection = [(pd.length > 4 && pd[4] !== null) ? pd[4] : ax, (pd.length > 5 && pd[5] !== null) ? pd[5] : ay];
      var kk = (pd.length > 6) ? String(pd[6]) : 'corner';
      if (kk === 'smooth' || kk === 'SMOOTHPOINT' || kk === 'PointKind.SMOOTHPOINT') {
        ni.kind = PointKind.SMOOTHPOINT;
      } else {
        ni.kind = PointKind.CORNERPOINT;
      }
      pts.push(ni);
    }
    var si = new SubPathInfo();
    if (sd.closed === undefined) { si.closed = true; } else { si.closed = !!sd.closed; }
    var op = String(sd.operation === undefined ? 'add' : sd.operation);
    if (op === 'subtract') { si.operation = ShapeOperation.SHAPESUBTRACT; }
    else if (op === 'intersect') { si.operation = ShapeOperation.SHAPEINTERSECT; }
    else if (op === 'exclude') { si.operation = ShapeOperation.SHAPEEXCLUDE; }
    else { si.operation = ShapeOperation.SHAPEADD; }
    si.entireSubPath = pts;
    infos.push(si);
  }
  var n0 = d.pathItems.length;
  var target = spec.name ? spec.name : ('路径' + (n0 + 1));
  var created = d.pathItems.add(target, infos);
  if (spec.replace) {
    var oldNm = spec.replace;
    for (var r = d.pathItems.length - 1; r >= 0; r--) {
      if (d.pathItems[r].name === oldNm) { d.pathItems[r].remove(); }
    }
  }
  res = 'PB_OK|' + created.name + '|subPaths=' + created.subPathItems.length + '|paths=' + n0 + '->' + d.pathItems.length;
  if (spec.replace) { res = res + '|replaced=' + spec.replace; }
} catch (e) { res = 'PB_ERR|' + e.name + ': ' + e.message; }
res;
"""

JSX_PATH_MOVE = """
var d = app.activeDocument;
var res = '';
try {
  var p = null;
  var nm = '__NAME__';
  var idx = __IDX__;
  if (nm !== '') {
    for (var i = 0; i < d.pathItems.length; i++) {
      if (d.pathItems[i].name === nm) { p = d.pathItems[i]; break; }
    }
    if (!p) { res = 'PM_ERR|no-path-named:' + nm; }
  } else {
    if (idx < 0) { idx = d.pathItems.length - 1; }
    if (idx >= d.pathItems.length) { res = 'PM_ERR|index-out-of-range:' + idx + '/' + d.pathItems.length; }
    else { p = d.pathItems[idx]; }
  }
  if (p) {
    p.makeSelection(2, true, SelectionType.REPLACE);
    var b0 = String(d.selection.bounds);
    d.selection.translateBoundary(__DX__, __DY__);
    var b1 = String(d.selection.bounds);
    d.selection.makeWorkPath(2);
    d.selection.deselect();
    if (!__KEEP__) { p.remove(); }
    res = 'PM_OK|' + b0 + ' -> ' + b1 + '|dx=__DX__|dy=__DY__';
    if (__KEEP__) { res = res + '|keep=true'; } else { res = res + '|old-removed'; }
  }
} catch (e) { res = 'PM_ERR|' + e.name + ': ' + e.message; }
res;
"""

JSX_PATH_TO_SEL = """
var d = app.activeDocument;
var res = '';
try {
  var n = d.pathItems.length;
  if (n < 1) { res = 'PTS_EMPTY|no-path'; }
  else {
    var idx = __IDX__;
    if (idx < 0) { idx = n - 1; }
    if (idx >= n) { res = 'PTS_ERR|index-out-of-range:' + idx + '/' + n; }
    else {
      var p = d.pathItems[idx];
      d.selection.deselect();
      p.makeSelection(__TOL__, __AA__, SelectionType.REPLACE);
      res = 'PTS_OK|' + (p.name || '') + '|idx=' + idx + '|bounds=' + d.selection.bounds.join(',');
    }
  }
} catch (e) { res = 'PTS_ERR|' + e.name + ': ' + e.message; }
res;
"""

JSX_SEL_PAINT = """
var d = app.activeDocument;
var s = d.selection;
var res = '';
var alive = true;
try { s.bounds; } catch (e0) { alive = false; }
try {
  if (!alive) { res = 'SEL_EMPTY|no-selection'; }
  else {
    var c = new SolidColor();
    c.rgb.hexValue = '__HEX__';
    if ('__MODE__' === 'fill') { s.fill(c, ColorBlendMode.NORMAL, __OPAC__); }
    else { s.stroke(c, __WIDTH__, __LOC__); }
    res = 'PAINT_OK|__MODE__|__HEX__|opacity=__OPAC__';
  }
} catch (e) { res = 'PAINT_ERR|' + e.name + ': ' + e.message; }
res;
"""

JSX_DOC_CROP = """
var d = app.activeDocument;
var before = d.width.as('px') + 'x' + d.height.as('px');
var L = __L__, T = __T__, R = __R__, B = __B__;
var ang = __ANGLE__, tw = __W__, th = __H__;
try {
  if (__USE_SEL__) {
    var sb = null;
    try { sb = d.selection.bounds; } catch (eS) { sb = null; }
    if (!sb || sb.length < 4) { 'CROP_SELERR|当前没有选区（或本构建读不到选区边界），先 selection.set'; }
    else { L = sb[0].as('px'); T = sb[1].as('px'); R = sb[2].as('px'); B = sb[3].as('px'); }
  }
  if (String(L) !== '' && R > L && B > T) {
    var a = [UnitValue(L,'px'), UnitValue(T,'px'), UnitValue(R,'px'), UnitValue(B,'px')];
    if (th > 0) { d.crop(a, ang, UnitValue(tw,'px'), UnitValue(th,'px')); }
    else if (tw > 0) { d.crop(a, ang, UnitValue(tw,'px')); }
    else if (ang !== 0) { d.crop(a, ang); }
    else { d.crop(a); }
    'CROP_OK|' + before + '->' + d.width.as('px') + 'x' + d.height.as('px') + '|angle=' + ang;
  }
} catch (e) { 'CROP_ERR|' + e.name + ': ' + e.message; }
"""

JSX_DOC_ROTATE = """
var d = app.activeDocument;
try {
  d.rotateCanvas(__ANGLE__);
  'ROTATE_OK|' + d.width.as('px') + 'x' + d.height.as('px');
} catch (e) { 'ROTATE_ERR|' + e.name + ': ' + e.message; }
"""

JSX_DOC_FLIP = """
var d = app.activeDocument;
try {
  d.flipCanvas(Direction.__DIR__);
  'FLIP_OK|__DIR__|' + d.width.as('px') + 'x' + d.height.as('px');
} catch (e) { 'FLIP_ERR|' + e.name + ': ' + e.message; }
"""

JSX_DOC_MODE = """
var d = app.activeDocument;
try {
  d.mode = __MODE__;
  'MODE_OK|' + d.mode + '|' + d.bitsPerChannel;
} catch (e) { 'MODE_ERR|' + e.name + ': ' + e.message; }
"""

JSX_DOC_DEPTH = """
var d = app.activeDocument;
try {
  d.bitsPerChannel = __BITS__;
  'DEPTH_OK|' + d.bitsPerChannel + '|' + d.mode;
} catch (e) { 'DEPTH_ERR|' + e.name + ': ' + e.message; }
"""


_MODE_MAP = {
    "rgb": "NewDocumentMode.RGB", "cmyk": "NewDocumentMode.CMYK",
    "gray": "NewDocumentMode.GRAYSCALE", "grayscale": "NewDocumentMode.GRAYSCALE",
    "bitmap": "NewDocumentMode.BITMAP", "lab": "NewDocumentMode.LAB",
}
_FILL_MAP = {
    "white": "DocumentFill.WHITE", "transparent": "DocumentFill.TRANSPARENT",
    "background": "DocumentFill.BACKGROUNDCOLOR", "bg": "DocumentFill.BACKGROUNDCOLOR",
    "color": "DocumentFill.WHITE",
}
_RESAMPLE_MAP = {
    "bicubic": "ResampleMethod.BICUBIC", "bilinear": "ResampleMethod.BILINEAR",
    "nearest": "ResampleMethod.NEARESTNEIGHBOR", "bicubicsharper": "ResampleMethod.BICUBICSHARPER",
    "bicubicsmoother": "ResampleMethod.BICUBICSMOOTHER", "none": "ResampleMethod.NONE",
    "automatic": "ResampleMethod.AUTOMATIC",
}
_ANCHOR_MAP = {
    "topleft": "AnchorPosition.TOPLEFT", "top": "AnchorPosition.TOPCENTER",
    "topright": "AnchorPosition.TOPRIGHT", "left": "AnchorPosition.MIDDLELEFT",
    "center": "AnchorPosition.MIDDLECENTER", "right": "AnchorPosition.MIDDLERIGHT",
    "bottomleft": "AnchorPosition.BOTTOMLEFT", "bottom": "AnchorPosition.BOTTOMCENTER",
    "bottomright": "AnchorPosition.BOTTOMRIGHT",
}


def m_doc_new(params):
    w = params.get("width") or 1024
    h = params.get("height") or 768
    res = params.get("resolution") or 72
    name = str(params.get("name") or "YG-New")
    mode = _MODE_MAP.get(str(params.get("mode") or "rgb").lower(), "NewDocumentMode.RGB")
    fill = _FILL_MAP.get(str(params.get("fill") or "white").lower(), "DocumentFill.WHITE")
    jsx = (JSX_DOC_NEW.replace("__W__", str(float(w))).replace("__H__", str(float(h)))
           .replace("__RES__", str(float(res))).replace("__NAME__", name.replace("'", ""))
           .replace("__MODE__", mode).replace("__FILL__", fill))
    # 2026-11-20：app.documents.add 在本构建上会偶发抛 IOError（「发生了常规 Photoshop 错误」），
    # 但**文档其实建出来了** —— 历史上多次把这种情况误报成失败，让后面所有步骤
    # 都报「没有打开的文档」。所以先记一下文档数，失败时回读对比。
    try:
        n0 = run_jsx("String(app.documents.length)", timeout=30)
        before = int((n0.get("out") or "0").strip() or 0)
    except Exception:
        before = -1
    r = run_jsx(jsx, timeout=120)
    out = (r.get("out") or "").strip()
    if "NEWDOC_OK" in out:
        return {"ok": True, "out": out, "ms": r.get("ms")}
    # 失败分支：回读文档数，比调用前多就说明其实建起来了
    if before >= 0:
        try:
            n1 = run_jsx("String(app.documents.length)", timeout=30)
            after = int((n1.get("out") or "0").strip() or 0)
        except Exception:
            after = before
        if after > before:
            try:
                nm = run_jsx("String(app.activeDocument.name)", timeout=30)
                got = (nm.get("out") or "").strip()
            except Exception:
                got = ""
            return {"ok": True,
                    "out": "NEWDOC_OK|%s|%sx%s" % (got or name, w, h),
                    "ms": r.get("ms"),
                    "note": ("app.documents.add 抛了错（%s），但文档数从 %d 变成 %d，"
                             "文档确实建起来了 —— 按成功算。这是本构建的老毛病。"
                             % (out or r.get("err") or "未知", before, after))}
    return {"ok": False,
            "reason": out or r.get("err") or "建文档失败",
            "docs_before": before,
            "ms": r.get("ms")}


def m_doc_resize(params):
    w, h = params.get("width"), params.get("height")
    if w is None and h is None:
        raise ValueError("至少要给 width 或 height")
    # 只给一个轴时必须自己按比例算另一个：本构建 resizeImage(w, undefined, ...) 会把缺的那个当 1
    # （实测 doc.resizeImage {width:400} 把 800x600 改成 400x1，尺寸全毁）
    scaled_from = None
    if (w is None) != (h is None):
        cur = run_jsx("var d=app.activeDocument; String(d.width.as('px'))+'|'+String(d.height.as('px'));", 30)
        cu = (cur.get("out") or "").strip()
        if "|" not in cu:
            raise ValueError("只给一个轴时需要先读当前尺寸，但读失败：%s" % cu)
        cw, ch = [float(x) for x in cu.split("|")[:2]]
        if cw <= 0 or ch <= 0:
            raise ValueError("当前文档尺寸异常：%gx%g" % (cw, ch))
        if w is None:
            h = float(h)
            w = round(cw * (h / ch), 2)
        else:
            w = float(w)
            h = round(ch * (w / cw), 2)
        scaled_from = [cw, ch]
    res = params.get("resolution")
    rs = _RESAMPLE_MAP.get(str(params.get("resample") or "bicubic").lower(), "ResampleMethod.BICUBIC")
    jsx = (JSX_DOC_RESIZE
           .replace("__W__", "undefined" if w is None else str(float(w)))
           .replace("__H__", "undefined" if h is None else str(float(h)))
           .replace("__RES__", "undefined" if res is None else str(float(res)))
           .replace("__RESAMPLE__", rs))
    r = run_jsx(jsx, timeout=180)
    out = (r.get("out") or "").strip()
    if "RESIZE_OK" in out:
        # 写后回读：本构建 d.resolution 赋值常常静默无效（请求 300 读回 72），不能只看 RESIZE_OK
        res_info = None
        if res is not None:
            actual = None
            try:
                rr = run_jsx("String(app.activeDocument.resolution);", 30)
                actual = (rr.get("out") or "").strip() or None
            except Exception:
                pass
            try:
                got = float(actual) if actual is not None else None
            except ValueError:
                got = None
            want = float(res)
            res_info = {"requested": want, "actual": got, "readback": actual}
            if got is None or abs(got - want) > 0.01:
                return {"ok": False,
                        "reason": "改了但分辨率没生效：请求 %g，回读 %s（本构建 d.resolution 赋值被静默忽略）"
                                  % (want, actual),
                        "requested": want, "actual": got, "readback": actual,
                        "hint": "要改分辨率请在 PS 界面里手动做；尺寸变化本身已经生效，只是 DPI 没变",
                        "out": out, "ms": r.get("ms")}
        ret = {"ok": True, "out": out, "ms": r.get("ms")}
        if scaled_from:
            ret["scaled_from"] = scaled_from
            ret["scaled_to"] = [w, h]
            ret["note"] = "只给了一个轴，另一个按比例算出来（本构建不会自动保持比例）"
        if res_info:
            ret["resolution"] = res_info
            ret["verified"] = True
        return ret
    return {"ok": False, "reason": out or r.get("err") or "改尺寸失败", "ms": r.get("ms")}


def m_doc_resize_canvas(params):
    w, h = params.get("width"), params.get("height")
    if w is None or h is None:
        raise ValueError("需要 width 和 height")
    anchor = _ANCHOR_MAP.get(str(params.get("anchor") or "center").lower(), "AnchorPosition.MIDDLECENTER")
    jsx = (JSX_DOC_RESIZE_CANVAS.replace("__W__", str(float(w))).replace("__H__", str(float(h)))
           .replace("__ANCHOR__", anchor))
    r = run_jsx(jsx, timeout=120)
    out = (r.get("out") or "").strip()
    if "CANVAS_OK" in out:
        return {"ok": True, "out": out, "ms": r.get("ms")}
    return {"ok": False, "reason": out or r.get("err") or "改画布失败", "ms": r.get("ms")}


def m_doc_crop(params):
    """裁剪画布。三种用法：

      {"bounds": [l, t, r, b]}                   普通矩形裁
      {"bounds": [l, t, r, b], "angle": 15}      旋转裁（自动扩画布）
      {"from": "selection"}                      按当前选区裁
    可选 width / height 指定裁完的目标像素尺寸（不给就按内容）。
    实测 2026-11-15：800x600 -> 400x320 (1753 ms)；400x320 -> 180x140 带 angle=15 (1063 ms)。
    注意：d.crop() 无参调用会报「非法参数 - 参数 1 / 缺少必需值」，所以按选区裁必须自己读 bounds 再传。
    """
    b = params.get("bounds")
    use_sel = str(params.get("from") or params.get("source") or "").lower() in ("selection", "sel", "选区")
    if use_sel:
        b = [0, 0, 0, 0]
    elif not (isinstance(b, (list, tuple)) and len(b) == 4):
        raise ValueError("需要 bounds=[left, top, right, bottom]（像素），或 from='selection' 按选区裁")
    try:
        ang = float(params.get("angle") or 0)
        tw = float(params.get("width") or 0)
        th = float(params.get("height") or 0)
    except (TypeError, ValueError):
        raise ValueError("angle / width / height 必须是数字")
    if tw < 0 or th < 0:
        raise ValueError("width / height 不能是负数")
    jsx = (JSX_DOC_CROP
           .replace("__L__", repr(float(b[0]))).replace("__T__", repr(float(b[1])))
           .replace("__R__", repr(float(b[2]))).replace("__B__", repr(float(b[3])))
           .replace("__ANGLE__", repr(ang)).replace("__W__", repr(tw)).replace("__H__", repr(th))
           .replace("__USE_SEL__", "true" if use_sel else "false"))
    r = run_jsx(jsx, timeout=120)
    out = (r.get("out") or "").strip()
    if "CROP_OK" in out:
        return {"ok": True, "out": out, "ms": r.get("ms"), "angle": ang,
                "target": [tw, th] if (tw or th) else None, "from": "selection" if use_sel else "bounds"}
    if "CROP_SELERR" in out:
        return {"ok": False, "reason": out.split("|", 1)[-1], "ms": r.get("ms"),
                "hint": "先 selection.set 建选区，再用 from='selection'；或者直接给 bounds"}
    return {"ok": False, "reason": out or r.get("err") or "裁剪失败", "ms": r.get("ms")}


def m_doc_trim(params):
    """自动裁边 —— 本构建只能人工点框，入口默认拒绝。

    2026-11-18 实测（推翻 11-15 的「引擎死锁」结论）：
      1. displayDialogs = ERROR（默认）时调 d.trim(TrimType.TRANSPARENT, true, true, true, true)
         会弹交互式「裁切」对话框，不是死锁。框里单选三项（透明像素 / 左上角像素颜色 /
         右下角像素颜色）+ 四个方向复选框。
      2. 点「确定」之后真的裁了：300x200 带红矩形（50,40-250,160）-> 200x120，历史栈记「裁切」。
      3. displayDialogs = NO 时不弹框，直接报「命令 裁切 的参数当前是无效的」
         —— TrimType.TRANSPARENT 在本构建是无效参数。
      4. ActionManager 的 trim 事件也走不通：charIDToTypeID('Tr  m') 抛异常（这个 4 字符 ID
         不存在），stringIDToTypeID('trim')=413 存在但三种参数结构分别报
         「参数当前是无效的」/「非法参数」/「不能完成命令，因为程序错误」。
    结论：trim 在本构建没有静默可用的路径，必须有人点框。
    """
    raise ValueError(
        "doc.trim 在本构建没法静默执行：它会弹「裁切」对话框必须人点确定。"
        "我用参数绕不过去—— displayDialogs=NO 时直接报「命令裁切的参数当前是无效的」，"
        "ActionManager 的 trim 事件三种结构也全失败（Tr  m 这个 charID 根本不存在）。"
        "替代路线：①要知道裁到哪，先 doc.get 读各图层 bounds 自己算外接矩形，再 doc.crop([l,t,r,b])；"
        "②固定尺寸直接 doc.crop；③按选区裁用 doc.crop {from:'selection'}；"
        "④确实要自动裁透明边，用 Pillow 在外面算 alpha 边界，把坐标传给 doc.crop；"
        "⑤你自己在屏幕前，调 doc.trimManual，它会弹框，你点确定，我再读结果。"
    )


def m_doc_trim_manual(params):
    """自动裁边（人工点框版）—— 2026-11-18 实测：会让 ExtendScript 永久卡死，封。

    测出来的是什么：
      1. displayDialogs = ALL 时调 d.trim(...) 确实会弹「裁切」对话框，
         人点确定后真的裁了（300x200 -> 200x120，历史栈记「裁切」）。
      2. 但走 psagent 这条链时，d.trim 返回不了：jsx 请求超时，
         之后所有 jsx 调用全部排队卡死（连 String(app.version) 都超时）。
         DialogModes.ALL 之后 CEP 面板日志每 10 秒收到一次新的「收到 #N」——
         shim 在反复重入，说明脚本在 PS 内部循环，不是单纯在等用户。
      3. 发 Escape（VK_ESCAPE）救不回来；window.activate 拉前台也救不回来。
         唯一恢复手段是重启 Photoshop 进程。
    结论：这条路没有静默可用的形态，写进方法里只会把调用方的链路一起拖死。
    """
    raise ValueError(
        "doc.trimManual 会把 ExtendScript 永久卡死，已经封了。"
        "实测：displayDialogs=ALL 下 d.trim 确实弹框、人点确定后也真裁了"
        "（300x200 -> 200x120），但走 psagent 这条链时 d.trim 返回不了 —— "
        "jsx 超时，之后连 String(app.version) 都排队卡死，Escape 和拉前台都救不回来，"
        "只能重启 Photoshop。"
        "替代路线："
        "①先 doc.get 读各图层 bounds，自己算外接矩形，再 doc.crop([l,t,r,b])；"
        "②固定尺寸直接 doc.crop；"
        "③按选区裁用 doc.crop {from:'selection'}；"
        "④要自动裁透明边，用 Pillow 在外面算 alpha 边界，把坐标传给 doc.crop；"
        "⑤真要弹那个框，在 PS 界面里用「图像 > 裁切」手动点，别从脚本进来。"
    )


def m_doc_perspective(params):
    """透视矫正 —— 本构建没有透视变形接口。"""
    raise ValueError(
        "本构建没有透视矫正：Layer.transform() / skew() / flip() 的 typeof 都是 undefined，"
        "doc 上也没有 perspective()。"
        "替代路线：①PS 界面手动做一次（编辑 > 变换 > 透视 / 自由变换），这是唯一的原生路径；"
        "②程序化做法：先 doc.crop 把目标四边形外接矩形裁出来，再用 image.put 贴一张预畸变的图"
        "（Pillow 的 Image.transform(size, Image.QUAD, data) 就是四角映射）；"
        "③批量场景建议在外部预处理好，用 image.put 把成品贴进来，不让 PS 参与几何变换。"
    )


SEL_REFINE_OPS = ("feather", "expand", "contract", "smooth", "grow", "similar", "translate")


def m_selection_refine(params):
    """选区进阶：羽化 / 扩展 / 收缩 / 平滑 / 扩展色彩范围 / 相似 / 平移边界。

    实测 2026-11-15（600x400 文档，矩形选区）：
      feather(8)   860 ms   expand(12)   1007 ms   contract(12)  1411 ms
      smooth(6)    771 ms   grow(20,true) 1042 ms   similar(20,true) 886 ms
      translateBoundary(10,5) 1632 ms
      feather → expand → contract 串起来 COMBO_OK 1995 ms

    本构建**没有**这些：s.border（不是函数）、s.colorRange（不是函数）、
    s.selectRectangle / s.selectEllipse（都不是函数）、s.subject / s.selectSubject（主体选择无）、
    s.refineEdge（无）。

    重要守卫：**没有选区时调任何一个 refine 方法都会弹「命令"羽化"当前不可用。」并把 PS 主线程堵死**，
    连 try/catch 都拦不住（JSX 根本没跑完）。所以第一句必须先 `try { s.bounds } catch` 判空，
    判到没选区就回 SEL_EMPTY，绝不往下调。
    """
    op = str(params.get("op") or params.get("action") or "feather").lower()
    if op in ("expandboundary", "扩展", "扩展选区"):
        op = "expand"
    if op not in SEL_REFINE_OPS:
        raise ValueError("op 只认 %s；border / colorRange / subject 本构建没有对应 DOM 方法"
                         % " / ".join(SEL_REFINE_OPS))
    try:
        r = float(params.get("radius", params.get("r", 5)))
        dx = float(params.get("dx", 0))
        dy = float(params.get("dy", 0))
    except (TypeError, ValueError):
        raise ValueError("radius / dx / dy 必须是数字")
    if op == "translate":
        r = 0.0
    cont = "true" if (params.get("contiguous") is not False and params.get("contiguous") != "false") else "false"
    jsx = (JSX_SEL_REFINE.replace("__OP__", op).replace("__R__", repr(r))
           .replace("__DX__", repr(dx)).replace("__DY__", repr(dy)).replace("__CONT__", cont))
    _rj = run_jsx(jsx, 120)
    out = (_rj.get("out") or "").strip()
    _err = (_rj.get("err") or "").strip()
    _via = _rj.get("via") or ""
    if out.startswith("SEL_EMPTY"):
        return {"ok": False, "no_selection": True, "reason": out.split("|", 1)[-1],
                "hint": "先 selection.set 建选区；selection.get 的 hasSelection 字段不可靠，别拿它判断"}
    if "REF_OK" in out:
        parts = out.split("|")
        return {"ok": True, "out": out, "op": op, "radius": r if op != "translate" else None,
                "contiguous": (cont == "true") if op in ("grow", "similar") else None,
                "bounds": parts[3] if len(parts) > 3 else None}
    if "REF_ERR" in out:
        return {"ok": False, "reason": out.split("|", 1)[-1]}
    # 2026-11-25 修：out 为空时原来只回一句「选区操作失败」，把通道层的 err 丢了，
    # 排查时看不出是选区问题还是通道问题。现在把 err / via / ms 一起带出来。
    return {"ok": False, "reason": out or _err or "选区操作失败",
            "via": _via, "rc": _rj.get("rc"), "err": _err,
            "ms": _rj.get("ms"),
            "hint": ("通道返回空 —— 如果 err 里含「超时」「无响应」，是通道问题不是选区问题；"
                     "如果 err 为空，说明 jsx 跑完了但没走到任何分支")}


def m_selection_border(params):
    """选区边界（ActionManager Brdr）。

    本构建实测结论：
      - 命令本身可用，Wdth 控制宽度（#Pxl 单位，实测 8 就是 8 像素）。
      - 结果总是把选区往外扩 Wdth（原 40,40,260,160 + Wdth=8 -> 32,32,268,168）。
      - Lctn（inside/outside/center）在本构建**不生效**：五种合法 4 字符写法
        （Insd / Cntr / In   / Out  / Ctr ）以及不给 Lctn，结果完全一样。
      - Lctn 的枚举名必须用 4 字符 charID；给 INSIDE / outside 这种长名一律
        报 1220『非法参数』。

    参数：
      width 必填，> 0，单位像素
      location  可选，只用于兼容写法，实际不影响结果
    """
    try:
        w = float(params.get("width") if params.get("width") is not None else params.get("w"))
    except (TypeError, ValueError):
        raise ValueError("width 必须是数字（像素），收到：%r" % (params.get("width"),))
    if w <= 0:
        raise ValueError("width 必须大于 0，收到 %g。本构建不支持负数宽度" % w)

    loc = str(params.get("location") or params.get("loc") or "").strip()
    legs = {"inside": "Insd", "insd": "Insd", "in": "Insd",
            "outside": "Out ", "outsd": "Out ", "out": "Out ",
            "center": "Cntr", "cntr": "Cntr", "ctr": "Ctr "}
    jsx_loc = ""
    if loc:
        cid = legs.get(loc.lower())
        if cid is None:
            raise ValueError("location 只能是 inside / outside / center，收到：%r" % loc)
        jsx_loc = ("desc1.putEnumerated( charIDToTypeID('Lctn'), "
                   "charIDToTypeID('Lctn'), charIDToTypeID('%s') );" % cid)

    src = JSX_SEL_BORDER.replace("__W__", repr(w)).replace("__LOC__", jsx_loc)
    r = run_jsx(src)
    out = (r.get("out") or "").strip()
    ms = r.get("ms")
    if out.startswith("BORD_OK|"):
        seg = out.split("|")
        bounds = seg[1] if len(seg) > 1 else ""
        return {"ok": True, "out": out, "bounds": bounds,
                "width": w, "location_used": loc or "(default)",
                "note": "本构建只会往外扩 Wdth 像素，location 不影响结果",
                "ms": ms, "via": r.get("via")}
    if out.startswith("BORD_ERR|"):
        raise RuntimeError("选区边界失败：%s" % out.split("|", 1)[1])
    raise RuntimeError("selection.border 返回没认出来：%s" % (out or "<空>"))


def m_selection_to_path(params):
    """选区转路径（d.selection.makeWorkPath）。实测 makeWorkPath(1) 1692 ms，pathItems 从 0 变 1。"""
    try:
        tol = float(params.get("tolerance", params.get("tol", 2)))
    except (TypeError, ValueError):
        raise ValueError("tolerance 必须是数字（像素，0.5~10 常见）")
    out = (run_jsx(JSX_SEL_TO_PATH.replace("__TOL__", repr(tol)), 120).get("out") or "").strip()
    if out.startswith("SEL_EMPTY"):
        return {"ok": False, "no_selection": True, "reason": "没有选区，先 selection.set"}
    if "STP_OK" in out:
        p = out.split("|")
        return {"ok": True, "out": out, "path": p[1] if len(p) > 1 else None,
                "tolerance": tol, "path_count": p[2] if len(p) > 2 else None}
    return {"ok": False, "reason": out or "选区转路径失败"}


def m_path_read(params):
    """读路径的完整点集（锚点 + 两个手柄 + kind + 是否闭合）。

    坐标是裸数字（像素），不是 UnitValue —— 本构建 pt.anchor[0].as('px') 会报「不是函数」。
    """
    idx = int(params.get("index", -1))
    name = str(params.get("name") or "")
    jsx = JSX_PATH_READ.replace("__IDX__", str(idx)).replace(
        "__NAME__", json.dumps(name, ensure_ascii=False)[1:-1])
    txt = (run_jsx(jsx, int(float(params.get("timeout") or 30))).get("out") or "").strip()
    if "PR_OK" not in txt:
        raise RuntimeError("读路径失败：%s" % (txt or "无输出"))
    data = None
    for seg in txt.split("|"):
        if seg.startswith("data="):
            try:
                data = json.loads(seg[5:])
            except Exception as exc:
                data = {"_parse_error": str(exc)}
    body = txt.split("PR_OK|", 1)[1]
    return {"ok": True, "name": body.split("|")[0], "out": txt, "data": data}


def m_path_build(params):
    """建路径 —— 本构建唯一能真改路径坐标的入口。

    subPaths: [{"closed": true, "operation": "add|subtract|intersect|exclude",
                "points": [[x, y, leftx, lefty, rightx, righty, "corner|smooth"], ...]}]
    简写 points: [[x, y], ...] 自动当一条闭合子路径。
    replace: 传旧路径名，建完把旧的删掉。
    """
    subs = params.get("subPaths") or params.get("sub_paths")
    if not subs:
        pts = params.get("points")
        if not pts:
            raise ValueError("需要 subPaths:[{closed, points:[...]}]，或 points:[[x,y],...] 简写")
        subs = [{"closed": params.get("closed", True), "points": pts}]
    spec = {"subPaths": subs, "name": str(params.get("name") or ""),
            "replace": str(params.get("replace") or "")}
    jsx = JSX_PATH_BUILD.replace("__SPEC__", json.dumps(spec, ensure_ascii=False))
    txt = (run_jsx(jsx, int(float(params.get("timeout") or 60))).get("out") or "").strip()
    if "PB_OK" not in txt:
        raise RuntimeError("建路径失败：%s" % (txt or "无输出"))
    return {"ok": True, "out": txt, "name": txt.split("PB_OK|", 1)[1].split("|")[0]}


def m_path_move(params):
    """平移整条路径。pathItem 没有 translate，只能走「转选区 → translateBoundary → 再 makeWorkPath」。"""
    dx = float(params.get("dx") or 0)
    dy = float(params.get("dy") or 0)
    if dx == 0 and dy == 0:
        raise ValueError("dx 和 dy 都是 0，没有可动的")
    idx = int(params.get("index", -1))
    name = str(params.get("name") or "")
    keep = bool(params.get("keep", False))
    jsx = (JSX_PATH_MOVE.replace("__IDX__", str(idx))
           .replace("__NAME__", json.dumps(name, ensure_ascii=False)[1:-1])
           .replace("__DX__", str(dx)).replace("__DY__", str(dy))
           .replace("__KEEP__", "true" if keep else "false"))
    txt = (run_jsx(jsx, int(float(params.get("timeout") or 60))).get("out") or "").strip()
    if "PM_OK" not in txt:
        raise RuntimeError("移动路径失败：%s" % (txt or "无输出"))
    return {"ok": True, "out": txt, "dx": dx, "dy": dy, "keep_old": keep}


def m_path_to_selection(params):
    """路径转选区（pathItem.makeSelection）。实测 1563 ms，往返正常。"""
    idx = params.get("index", params.get("i", -1))
    try:
        idx = int(idx)
    except (TypeError, ValueError):
        raise ValueError("index 必须是整数（-1 = 最后一条路径）")
    try:
        tol = float(params.get("tolerance", params.get("tol", 2)))
    except (TypeError, ValueError):
        raise ValueError("tolerance 必须是数字")
    aa = "true" if (params.get("anti_alias") is not False and params.get("anti_alias") != "false") else "false"
    out = (run_jsx(JSX_PATH_TO_SEL.replace("__IDX__", str(idx)).replace("__TOL__", repr(tol))
                   .replace("__AA__", aa), 120).get("out") or "").strip()
    if out.startswith("PTS_EMPTY"):
        return {"ok": False, "reason": out.split("|", 1)[-1],
                "hint": "先 selection.set 建选区，再 selection.toPath，才有路径可选"}
    if "PTS_OK" in out:
        p = out.split("|")
        return {"ok": True, "out": out, "path": p[1] if len(p) > 1 else None,
                "index": idx, "tolerance": tol}
    return {"ok": False, "reason": out or "路径转选区失败"}


def m_selection_paint(params):
    """用当前选区做填充或描边。

    实测 2026-11-15：s.fill(颜色) 1762 ms、s.stroke(颜色, 3, StrokeLocation.INSIDE) 1785 ms。
    """
    mode = str(params.get("mode") or params.get("op") or "fill").lower()
    if mode not in ("fill", "stroke"):
        raise ValueError("mode 只认 fill / stroke")
    hexv = str(params.get("color") or params.get("hex") or "FFFFFF").lstrip("#").upper()
    if len(hexv) != 6 or any(c not in "0123456789ABCDEF" for c in hexv):
        raise ValueError("color 需要 6 位十六进制（如 FF6600）")
    try:
        opacity = float(params.get("opacity", 100))
        width = float(params.get("width", 1))
    except (TypeError, ValueError):
        raise ValueError("opacity / width 必须是数字")
    opacity = max(0.0, min(100.0, opacity))
    loc = str(params.get("location") or "inside").upper()
    if loc not in ("INSIDE", "CENTER", "OUTSIDE"):
        raise ValueError("location 只认 inside / center / outside")
    jsx = (JSX_SEL_PAINT.replace("__HEX__", hexv).replace("__MODE__", mode)
           .replace("__OPAC__", repr(opacity)).replace("__WIDTH__", repr(width))
           .replace("__LOC__", "StrokeLocation." + loc))
    out = (run_jsx(jsx, 120).get("out") or "").strip()
    if out.startswith("SEL_EMPTY"):
        return {"ok": False, "no_selection": True, "reason": "没有选区，先 selection.set"}
    if "PAINT_OK" in out:
        return {"ok": True, "out": out, "mode": mode, "color": "#" + hexv,
                "opacity": opacity if mode == "fill" else None,
                "width": width if mode == "stroke" else None,
                "location": loc.lower() if mode == "stroke" else None}
    return {"ok": False, "reason": out or "选区绘制失败"}


def m_doc_rotate(params):
    ang = params.get("angle")
    if ang is None:
        raise ValueError("需要 angle（度，正数顺时针）")
    jsx = JSX_DOC_ROTATE.replace("__ANGLE__", str(float(ang)))
    r = run_jsx(jsx, timeout=120)
    out = (r.get("out") or "").strip()
    if "ROTATE_OK" in out:
        return {"ok": True, "out": out, "ms": r.get("ms")}
    return {"ok": False, "reason": out or r.get("err") or "旋转画布失败", "ms": r.get("ms")}


def m_doc_flip(params):
    d = str(params.get("direction") or "horizontal").lower()
    if d not in ("horizontal", "vertical", "h", "v"):
        raise ValueError("direction 只能是 horizontal / vertical")
    dd = "HORIZONTAL" if d.startswith("h") else "VERTICAL"
    jsx = JSX_DOC_FLIP.replace("__DIR__", dd)
    r = run_jsx(jsx, timeout=120)
    out = (r.get("out") or "").strip()
    if "FLIP_OK" in out:
        return {"ok": True, "direction": dd.lower(), "out": out, "ms": r.get("ms")}
    return {"ok": False, "reason": out or r.get("err") or "翻转失败", "ms": r.get("ms")}


def m_doc_mode(params):
    m = str(params.get("mode") or "rgb").lower()
    jsx = JSX_DOC_MODE.replace("__MODE__", _MODE_MAP.get(m, "").replace("NewDocumentMode.", "DocumentMode."))
    if jsx.find("DocumentMode.") < 0:
        raise ValueError("mode 只能是 rgb / cmyk / gray / bitmap / lab")
    r = run_jsx(jsx, timeout=180)
    out = (r.get("out") or "").strip()
    if "MODE_OK" in out:
        # 写后回读：本构建改 mode 常静默无效（请求 grayscale 回读仍 RGB），不能只看 MODE_OK
        actual = None
        try:
            rr = run_jsx("String(app.activeDocument.mode);", 30)
            actual = (rr.get("out") or "").strip() or None
        except Exception:
            pass
        want = _MODE_MAP.get(m, "").replace("NewDocumentMode.", "DocumentMode.")
        if actual and want and actual != want:
            return {"ok": False,
                    "reason": "改了但没生效：请求 %s，回读 %s（本构建不支持该模式切换）" % (want, actual),
                    "requested": want, "actual": actual,
                    "hint": "要灰度/CMYK 请在 PS 界面里手动改；rgb 与 lab 的部分组合也可能被拒",
                    "out": out, "ms": r.get("ms")}
        return {"ok": True, "out": out, "verified": bool(actual), "actual": actual, "ms": r.get("ms")}
    return {"ok": False, "reason": out or r.get("err") or "改色彩模式失败", "ms": r.get("ms")}


def m_doc_depth(params):
    bits = params.get("bits") or 8
    if int(bits) not in (8, 16, 32):
        raise ValueError("bits 只能是 8 / 16 / 32")
    _BITS = {"8": "BitsPerChannelType.EIGHT", "16": "BitsPerChannelType.SIXTEEN",
             "32": "BitsPerChannelType.THIRTYTWO"}
    jsx = JSX_DOC_DEPTH.replace("__BITS__", _BITS[str(int(bits))])
    r = run_jsx(jsx, timeout=180)
    out = (r.get("out") or "").strip()
    if "DEPTH_OK" in out:
        return {"ok": True, "out": out, "ms": r.get("ms")}
    return {"ok": False, "reason": out or r.get("err") or "改位深失败", "ms": r.get("ms")}


JSX_LAYER_DUP = """
var d = app.activeDocument;
var l = (__IDX__ >= 0) ? d.layers[__IDX__] : d.activeLayer;
var want = '__LNAME__';
if (want) { for (var i=0;i<d.layers.length;i++){ if (d.layers[i].name===want){ l=d.layers[i]; break; } } }
try {
  var n = l.duplicate();
  if ('__NEWNAME__') { n.name = '__NEWNAME__'; }
  'LDUP_OK|' + n.name + '|' + d.layers.length;
} catch (e) { 'LDUP_ERR|' + e.name + ': ' + e.message; }
"""

JSX_LAYER_DEL = """
var d = app.activeDocument;
try {
  var all = __ALL__;
  if (all) {
    var cnt = 0;
    for (var i = d.layers.length - 1; i >= 0; i--) { d.layers[i].remove(); cnt++; }
    'LDEL_OK|all|' + cnt + '|' + d.layers.length;
  } else {
    var l = (__IDX__ >= 0) ? d.layers[__IDX__] : d.activeLayer;
    var want = '__LNAME__';
    if (want) { for (var j=0;j<d.layers.length;j++){ if (d.layers[j].name===want){ l=d.layers[j]; break; } } }
    var nm = l.name;
    l.remove();
    'LDEL_OK|' + nm + '|' + d.layers.length;
  }
} catch (e) { 'LDEL_ERR|' + e.name + ': ' + e.message; }
"""

JSX_LAYER_MERGE = """
var d = app.activeDocument;
var how = '__HOW__';
try {
  if (how === 'down') {
    var r0 = new ActionReference();
    r0.putEnumerated(charIDToTypeID('Lyr '), charIDToTypeID('Ordn'), charIDToTypeID('Trgt'));
    var d0 = new ActionDescriptor();
    d0.putReference(charIDToTypeID('null'), r0);
    executeAction(charIDToTypeID('MrgL'), d0, DialogModes.NO);
    'LMERGE_OK|down|' + d.layers.length;
  }
  else if (how === 'visible') {
    var r = new ActionReference();
    r.putEnumerated(charIDToTypeID('Lyr '), charIDToTypeID('Ordn'), charIDToTypeID('Trgt'));
    var dsc = new ActionDescriptor();
    dsc.putReference(charIDToTypeID('null'), r);
    executeAction(charIDToTypeID('MrgV'), dsc, DialogModes.NO);
    'LMERGE_OK|visible|' + d.layers.length;
  } else if (how === 'stamp') {
    var r2 = new ActionReference();
    r2.putClass(charIDToTypeID('Lyr '));
    var d2 = new ActionDescriptor();
    d2.putReference(charIDToTypeID('null'), r2);
    var r3 = new ActionReference();
    r3.putEnumerated(charIDToTypeID('Lyr '), charIDToTypeID('Ordn'), charIDToTypeID('Trgt'));
    d2.putReference(charIDToTypeID('At  '), r3);
    executeAction(charIDToTypeID('Mrgd'), d2, DialogModes.NO);
    'LMERGE_OK|stamp|' + d.layers.length;
  } else if (how === 'flatten') {
    d.flatten();
    'LMERGE_OK|flatten|' + d.layers.length;
  }
} catch (e) { 'LMERGE_ERR|' + e.name + ': ' + e.message; }
"""

YG_MOVE_GUARD = """
function ygFindLayer(set, nm) {
  for (var i = 0; i < set.layers.length; i++) {
    var x = set.layers[i];
    if (x.name === nm) { return x; }
    if (x.typename === 'LayerSet') {
      var h = ygFindLayer(x, nm);
      if (h) { return h; }
    }
  }
  return null;
}
function ygUnbg(l) {
  try { if (l.isBackgroundLayer) { l.isBackgroundLayer = false; return true; } } catch (e) { }
  return false;
}
function ygCanMove(l) {
  var why = '';
  try { if (l.allLocked) { why = 'allLocked=true（图层被完全锁定）'; } } catch (e) { }
  if (!why) { try { if (l.positionLocked) { why = 'positionLocked=true（位置被锁定）'; } } catch (e) { } }
  if (!why) {
    try {
      var b = l.bounds;
      if (!b || b.length < 4) { why = '没有 bounds（空白层，没有像素）'; }
      else {
        var w = b[2].as('px') - b[0].as('px');
        var h = b[3].as('px') - b[1].as('px');
        if (w <= 0 || h <= 0) { why = '图层宽或高为 0（空白层）'; }
      }
    } catch (e2) { why = '读 bounds 失败：' + e2.message; }
  }
  return why;
}
"""

# ---------------------------------------------------------------- layer.menu / color.read / history.list / panel.ui

JSX_LAYER_TRNF = YG_MOVE_GUARD + r"""
var res = '';
try {
  var d = app.activeDocument;
  var lname = '__LNAME__';
  var idx = __IDX__;
  var tgt = null;
  if (lname !== '') { tgt = ygFindLayer(d, lname); }
  else if (idx >= 0) { try { tgt = d.layers[idx]; } catch (eIdx) { tgt = null; } }
  else { tgt = d.activeLayer; }
  if (!tgt) {
    res = 'TRNF_ERR|no-layer';
  } else {
    d.activeLayer = tgt;
    var b0 = '';
    try { b0 = String(tgt.bounds.join(',')); } catch (eB0) { b0 = '<empty>'; }
    var n0 = d.historyStates.length;
    var uSz = (__USE_PXL__) ? '#Pxl' : '#Prc';
    var desc = new ActionDescriptor();
    var ref = new ActionReference();
    ref.putEnumerated(charIDToTypeID('Lyr '), charIDToTypeID('Ordn'), charIDToTypeID('Trgt'));
    desc.putReference(charIDToTypeID('null'), ref);
    desc.putEnumerated(charIDToTypeID('FTcs'), charIDToTypeID('QCSt'), charIDToTypeID('Qcsa'));
    var did = '';
    if (__SX__ > 0) { desc.putUnitDouble(charIDToTypeID('Wdth'), stringIDToTypeID(uSz), __SX__); did += 'Wdth=' + __SX__ + ' '; }
    if (__SY__ > 0) { desc.putUnitDouble(charIDToTypeID('Hght'), stringIDToTypeID(uSz), __SY__); did += 'Hght=' + __SY__ + ' '; }
    if (__ROT__ !== 0) { desc.putUnitDouble(charIDToTypeID('Angl'), stringIDToTypeID('#Ang'), __ROT__); did += 'Angl=' + __ROT__ + ' '; }
    if (__DX__ !== 0 || __DY__ !== 0) {
      var o = new ActionDescriptor();
      o.putUnitDouble(charIDToTypeID('Hrzn'), stringIDToTypeID('#Pxl'), __DX__);
      o.putUnitDouble(charIDToTypeID('Vrtc'), stringIDToTypeID('#Pxl'), __DY__);
      desc.putObject(charIDToTypeID('Ofst'), charIDToTypeID('Ofst'), o);
      did += 'Ofst=' + __DX__ + ',' + __DY__ + ' ';
    }
    if (did === '') { res = 'TRNF_NOOP|nothing-to-do|' + b0; }
    else {
      executeAction(charIDToTypeID('Trnf'), desc, DialogModes.NO);
      var n1 = d.historyStates.length;
      var b1 = '';
      try { b1 = String(d.activeLayer.bounds.join(',')); } catch (eB1) { b1 = '<empty>'; }
      res = 'TRNF_OK|' + did.replace(/ +$/, '') + '|dHist=' + (n1 - n0) + '|' + b0 + ' -> ' + b1 + '|unit=' + uSz;
      if (b0 === b1 && (n1 - n0) < 1) { res = 'TRNF_DEAD|' + did + '|' + b0; }
    }
  }
} catch (e) {
  res = 'TRNF_ERR|n=' + e.number + '|' + String(e.message).split(String.fromCharCode(10))[0];
}
res;
"""


JSX_LAYER_MENU = YG_MOVE_GUARD + """
var d = app.activeDocument;
var res = '';
try {
  var op = '__OP__';
  var before = d.layers.length;
  var needLayer = (op === 'rasterize' || op === 'clip');
  var tgt = null;
  if (needLayer) {
    tgt = d.activeLayer;
    if (__IDX__ >= 0) {
      if (__IDX__ < d.layers.length) { tgt = d.layers[__IDX__]; } else { tgt = null; }
    } else if ('__LNAME__' !== '') {
      tgt = ygFindLayer(d, '__LNAME__');
    }
    if (!tgt) {
      res = 'MENU_ERR|no-layer:' + ('__LNAME__' !== '' ? '__LNAME__' : ('index ' + __IDX__));
    }
  }
  if (res === '' && op === 'rasterize') {
    tgt.rasterize(RasterizeType.__RT__);
    res = 'MENU_OK|rasterize|kind=' + String(tgt.kind) + '|layers=' + before + '->' + d.layers.length;
  } else if (res === '' && op === 'flatten') {
    if (before < 2) { res = 'MENU_SKIP|flatten|layers=1|已经只有一层，不需要拼合'; }
    else { d.flatten(); res = 'MENU_OK|flatten|layers=' + before + '->' + d.layers.length; }
  } else if (res === '' && op === 'mergeVisible') {
    if (before < 2) { res = 'MENU_SKIP|mergeVisible|layers=1|只有一层，没有可合并的可见层'; }
    else { d.mergeVisibleLayers(); res = 'MENU_OK|mergeVisible|layers=' + before + '->' + d.layers.length; }
  } else if (res === '' && op === 'clip') {
    tgt.grouped = __ON__;
    res = 'MENU_OK|clip|grouped=' + String(tgt.grouped) + '|layer=' + String(tgt.name);
  } else if (res === '' && op === 'revealAll') {
    d.revealAll();
    res = 'MENU_OK|revealAll|size=' + d.width.as('px') + 'x' + d.height.as('px');
  } else if (res === '') {
    res = 'MENU_ERR|unknown-op:' + op;
  }
} catch (e) { res = 'MENU_ERR|' + e.name + ': ' + e.message; }
res;
"""


JSX_COLOR_READ = """
var res = '';
try {
  var f = app.foregroundColor;
  var b = app.backgroundColor;
  var fh = '?', bh = '?';
  try { fh = String(f.rgb.hexValue); } catch (e1) {}
  try { bh = String(b.rgb.hexValue); } catch (e2) {}
  var fr = -1, fg = -1, fb = -1;
  try { fr = Math.round(f.rgb.red); fg = Math.round(f.rgb.green); fb = Math.round(f.rgb.blue); } catch (e3) {}
  var br = -1, bg = -1, bb = -1;
  try { br = Math.round(b.rgb.red); bg = Math.round(b.rgb.green); bb = Math.round(b.rgb.blue); } catch (e4) {}
  res = 'CREAD_OK|fg=#' + fh + '|bg=#' + bh
      + '|fg_rgb=' + fr + ',' + fg + ',' + fb
      + '|bg_rgb=' + br + ',' + bg + ',' + bb;
} catch (e) { res = 'CREAD_ERR|' + e.name + ': ' + e.message; }
res;
"""


JSX_HISTORY_LIST = """
var d = app.activeDocument;
var res = '';
try {
  var n = d.historyStates.length;
  var arr = [];
  var j = 0;
  for (j = 0; j < n; j++) {
    var nm = '?';
    try { nm = String(d.historyStates[j].name); } catch (e1) {}
    arr.push(j + ':' + nm);
  }
  var act = -1;
  var actName = '';
  try { actName = String(d.activeHistoryState.name); } catch (e2) {}
  for (j = 0; j < n; j++) {
    var cj = '?';
    try { cj = String(d.historyStates[j].name); } catch (e3) {}
    if (cj === actName) { act = j; break; }
  }
  res = 'HL_OK|n=' + n + '|active=' + act + '|active_name=' + actName + '|' + arr.join(' ;; ');
} catch (e) { res = 'HL_ERR|' + e.name + ': ' + e.message; }
res;
"""


_RASTERIZE_TYPES = {
    "entire": "ENTIRELAYER",
    "layer": "ENTIRELAYER",
    "all": "ENTIRELAYER",
    "entirelayer": "ENTIRELAYER",
    "shape": "SHAPE",
    "linked": "LINKEDLAYERS",
    "linkedlayers": "LINKEDLAYERS",
}

_MENU_OPS = ("rasterize", "flatten", "mergeVisible", "clip", "revealAll")


def m_layer_menu(params):
    """图层菜单：rasterize / flatten / mergeVisible / clip / revealAll。"""
    op0 = str(params.get("op") or params.get("action") or "").strip()
    if not op0:
        raise ValueError(
            "layer.menu 需要 op：rasterize / flatten / mergeVisible / clip / revealAll。"
            "菜单里其它命令走 layer.transform / layer.adjust / layer.style / layer.fill。"
        )
    low = op0.lower().replace("_", "").replace("-", "")
    if low in ("flat", "flatten"):
        op, rt = "flatten", "ENTIRELAYER"
    elif low in ("mergevisible", "merge"):
        op, rt = "mergeVisible", "ENTIRELAYER"
    elif low in ("clip", "clipping", "grouped"):
        op, rt = "clip", "ENTIRELAYER"
    elif low in ("revealall", "reveal"):
        op, rt = "revealAll", "ENTIRELAYER"
    elif low == "rasterize":
        op = "rasterize"
        how = str(params.get("type") or params.get("as") or "entire").strip().lower()
        rt = _RASTERIZE_TYPES.get(how)
        if rt is None:
            raise ValueError(
                "rasterize 的 type 只认 entire / shape / linked。本构建 RasterizeType 里 "
                "TEXTTOPROPERTY、TEXTTOWORKPATH、LAYERSTYLE、VECTORMASK、TRIMTRANSPARENCY "
                "五个都不存在（2026-11-15 实测）。"
            )
    else:
        raise ValueError("不认识的 op=%s。可用：%s。" % (op0, " / ".join(_MENU_OPS)))

    idx = int(params.get("index", params.get("i", -1)) or -1)
    lname = str(params.get("name") or "")
    safe = lname.replace("\\", "\\\\").replace("'", "\\'")
    on = params.get("on", True) in (True, 1, "1", "true", "yes")

    jsx = (JSX_LAYER_MENU
           .replace("__OP__", op)
           .replace("__IDX__", str(idx))
           .replace("__LNAME__", safe)
           .replace("__RT__", rt)
           .replace("__ON__", "true" if on else "false"))

    out = (_jsx_out(run_jsx(jsx)) or "").strip()
    if out.startswith("MENU_SKIP|"):
        parts = out.split("|")
        return {
            "ok": True,
            "skipped": True,
            "op": parts[1] if len(parts) > 1 else op,
            "reason": parts[3] if len(parts) > 3 else out,
            "out": out,
        }
    if out.startswith("MENU_ERR|no-layer:"):
        raise ValueError("找不到目标图层：%s（给 name 或 index 都对不上）"
                         % out.split("no-layer:", 1)[1])
    if not out.startswith("MENU_OK|"):
        raise RuntimeError("图层菜单命令失败：%s" % (out or "无输出"))
    parts = out.split("|")
    r = {"ok": True, "op": parts[1], "out": out}
    for p in parts[2:]:
        if "=" in p:
            k, v = p.split("=", 1)
            r[k] = v
    lay = str(r.get("layers") or "")
    if "->" in lay:
        a, _, b = lay.partition("->")
        r["layers_before"] = int(a) if a.isdigit() else None
        r["layers_after"] = int(b) if b.isdigit() else None
    return r


def m_color_read(_params):
    """读前景色与背景色（hex + rgb 分量）。"""
    out = (_jsx_out(run_jsx(JSX_COLOR_READ)) or "").strip()
    if not out.startswith("CREAD_OK|"):
        raise RuntimeError("读颜色失败：%s" % (out or "无输出"))
    r = {"ok": True, "out": out}
    for p in out.split("|")[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            r[k] = v
            if k in ("fg_rgb", "bg_rgb"):
                nums = []
                for x in v.split(","):
                    try:
                        nums.append(int(x))
                    except ValueError:
                        pass
                r[k.replace("_rgb", "_rgb_list")] = nums
    for k in ("fg", "bg"):
        v = str(r.get(k) or "")
        if v.startswith("#"):
            r[k + "_hex"] = v[1:].upper()
    return r


def m_history_list(_params):
    """列当前文档的历史记录（每条名字 + 当前停在第几条）。"""
    out = (_jsx_out(run_jsx(JSX_HISTORY_LIST)) or "").strip()
    if not out.startswith("HL_OK|"):
        raise RuntimeError("读历史记录失败：%s" % (out or "无输出"))
    body = out[len("HL_OK|"):]
    segs = body.split(" ;; ")
    r = {"ok": True, "out": out}
    states = []
    for si, seg in enumerate(segs):
        chunks = seg.split("|") if si == 0 else [seg]
        for c in chunks:
            if c.startswith("active_name="):
                r["active_name"] = c[len("active_name="):]
            elif c.startswith("active="):
                tail = c[len("active="):]
                r["active"] = int(tail) if tail.lstrip("-").isdigit() else None
            elif c.startswith("n="):
                tail = c[2:]
                r["n"] = int(tail) if tail.isdigit() else None
            elif ":" in c and c.split(":", 1)[0].isdigit():
                i, _, nm = c.partition(":")
                states.append({"index": int(i), "name": nm})
    r["states"] = states
    r["count"] = len(states)
    if isinstance(r.get("active"), int) and 0 <= r["active"] < len(states):
        r["current"] = states[r["active"]]
    return r


# ══════════════════════════════════════════════════════════════════════
# 路 C · 原生 UI 兜底（2026-11-18 实测打通）
#
# 背景：PS 28.0 的 ExtendScript DOM 与 ActionManager 都缺了一大块（图层样式、
# 蒙版、转形状、文本范围、面板显隐全靠空壳），`app.runMenuItem` 更是被裁 ——
# 不管喂什么菜单 ID 都弹「菜单项目当前不可用」并把 ExtendScript 卡死。
# 唯一还能走的是真鼠标点原生菜单，就是这里的三个方法。
#
# 实测证据（选择 > 全部，菜单命令 ID 1017）：
#   before  hist=25|last=自由变换|sel=none
#   click-aid 选择 1017  ->  {"menu_closed": true, "submenu_expanded": false, "ok": true}
#   after   hist=26|last=选择画布|sel=0,0,900,600
#   dialogs=0   jsx=28.0.0
#
# 硬约束（血泪换的）：
#   1. 菜单一展开，PS 主线程就在等用户选择，`jsx.eval` 会全部排队阻塞。
#      所以脚本点完必须自己 ESC 关菜单、确认 #32768 消失，才能回来读历史栈。
#   2. 菜单项的 Name 全是空串 —— PS 自绘菜单不给文字。能认的只有
#      AutomationId（就是 PS 的菜单命令 ID）与 enabled。
#   3. AutomationId 为空的项是子菜单或标记项，点下去只会展开子菜单、不执行命令，
#      而且菜单不会关。这类项一律拒绝。
#   4. 每个菜单的颜色/可用状态随当前选中工具与文档状态变化（比如没有选区时
#      一堆灰的），所以每次点之前都要重新读一遍 items，不能缓存。
#   5. uiautomation 会初始化 COM 并反复 SetForegroundWindow，塞进 psagent 的
#      HTTP 线程会把服务搞不稳。所以这里只做 subprocess 转发，真活在外面跑。
# ══════════════════════════════════════════════════════════════════════

UI_SCRIPT = os.path.join(ROOT, "tools", "ps_ui.py")
UI_PY = resolve_python()


MENU_KNOWN_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "..", "tools", "menu_known.json")


def _menu_known():
    """读菜单命令表（带 60 秒缓存，改表后重跑 ui.known 也能看到新值）。"""
    now = _time.time()
    if _MENU_KNOWN_CACHE[0] and now - _MENU_KNOWN_CACHE[1] < 60:
        return _MENU_KNOWN_CACHE[0]
    p = os.path.abspath(MENU_KNOWN_PATH)
    if not os.path.isfile(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return None
    _MENU_KNOWN_CACHE[0] = d
    _MENU_KNOWN_CACHE[1] = now
    return d


_MENU_KNOWN_CACHE = [None, 0.0]


def _ui_run(args, timeout=180):
    """跑 ps_ui.py 一个子命令，拿它最后一行 JSON。"""
    import subprocess as _sp
    if not os.path.isfile(UI_SCRIPT):
        raise RuntimeError(
            "找不到 %s。路 C 依赖它（独立进程跑 uiautomation），缺了就没法点原生菜单。"
            % UI_SCRIPT)
    cmd = [UI_PY, "-X", "utf8", UI_SCRIPT] + [str(a) for a in args]
    try:
        p = _sp.run(cmd, capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=timeout)
    except _sp.TimeoutExpired:
        raise RuntimeError("ps_ui.py %s 超时 %d 秒" % (" ".join(map(str, args)), timeout))
    lines = [ln for ln in (p.stdout or "").strip().splitlines() if ln.strip()]
    if not lines:
        raise RuntimeError("ps_ui.py 没有输出（stderr: %s）" % (p.stderr or "")[:300])
    try:
        d = json.loads(lines[-1])
    except Exception:
        raise RuntimeError("ps_ui.py 输出不是 JSON：%s" % lines[-1][:300])
    if not d.get("ok"):
        msg = d.get("error") or "ps_ui.py 失败（没给原因）"
        # 参数/状态类错误统一抛 ValueError（对外是 -32602，调用方能自查），
        # 只有真正的内部异常才留 RuntimeError（-32603）。
        soft = ("没找到 aid", "菜单没打开", "没有 AutomationId", "目前不可用",
                "序号越界", "必填", "找不到 MenuBarControl", "拿不到 PS 窗口句柄",
                "没出现 #32768", "没有这个主菜单", "主菜单里没有",
                "悬停父项后没有出现第二层菜单", "这一项可能不是子菜单",
                "子菜单里没找到", "父项序号越界")
        if any(s in msg for s in soft):
            raise ValueError(msg)
        raise RuntimeError(msg)
    return d


def m_ui_menubar(params):
    """列出 PS 菜单栏 11 个主菜单的精确坐标（路 C 的入口）。

    返回 items: [{name, rect:[l,t,r,b], center:[x,y]}]。
    坐标是屏幕逻辑坐标，前提是 PS 窗口处于 restore 状态（最小化时 UIA 报垃圾值）。
    """
    t0 = _time.time()
    d = _ui_run(["menubar"])
    d["ms"] = int((_time.time() - t0) * 1000)
    d["via"] = "ui"
    d["note"] = ("主菜单坐标每次启动都可能变（窗口位置/缩放），别缓存，用之前现读。"
                 "PS 最小化时 UIA 报 -31987 这类垃圾坐标，先 window.activate restore。")
    return d


def m_ui_items(params):
    """点开某个主菜单，列出它全部子项，然后立刻关掉菜单。

    参数：name（主菜单名，可只写简称：「图层」「文件」「选择」）。
    返回 items: [{type, aid, name, enabled, rect, center}]。
      type 是 MenuItemControl 或 SeparatorControl
      aid 是 AutomationId，等于 PS 的菜单命令 ID（有 aid 才能点）
      name 永远是空串 —— PS 自绘菜单不给文字
    注意：菜单展开期间 jsx.eval 会阻塞，这个方法自己会关菜单，调用后立刻可用。
    """
    name = str(params.get("name") or params.get("menu") or "").strip()
    if not name:
        raise ValueError("name 必填：主菜单名，例如 图层 / 文件 / 选择 / 视图")
    t0 = _time.time()
    d = _ui_run(["items", name])
    d["ms"] = int((_time.time() - t0) * 1000)
    d["via"] = "ui"
    menus = [i for i in d.get("items", []) if i.get("type") == "MenuItemControl"]
    d["menu_item_count"] = len(menus)
    d["clickable"] = [i["aid"] for i in menus if i.get("aid") and i.get("enabled")]
    d["note"] = ("name 全是空串是正常的（自绘菜单）。aid 非空的项才能点；"
                 "available 里给的是当前可点的 aid 列表。菜单状态随选中工具变，别缓存。")
    return d


def m_ui_click_aid(params):
    """按菜单命令 ID 点一个菜单项，这是路 C 真正执行命令的动作。

    参数：
      name   主菜单名（图层 / 文件 / 选择 / 视图 …）
      aid    菜单命令 ID（AutomationId），必须是 ui.items 里 enabled=true 的
    返回：{ok, menu, aid, clicked:[x,y], menu_closed, submenu_expanded, ms, after}

    已验证能真的改文档：点「选择 > 全部」(aid=1017) 之后
    历史栈 25 -> 26、last=选择画布、选区 0,0,900,600。

    代价（必须知道）：会真的移动鼠标并把 PS 拉到前台；坐标随 PS 窗口位置与
    界面缩放变化，每次改版或换分辨率都要重新用 ui.menubar 校一遍。
    """
    name = str(params.get("name") or params.get("menu") or "").strip()
    aid = str(params.get("aid") or params.get("id") or "").strip()
    if not name:
        raise ValueError("name 必填：主菜单名")
    if not aid:
        raise ValueError(
            "aid 必填：菜单命令 ID。先用 ui.items 读出来（aid 非空且 enabled=true 的那些），"
            "不带 aid 的项是子菜单或分隔标记，点了只会展开子菜单。")
    t0 = _time.time()
    d = _ui_run(["click-aid", name, aid])
    ms = int((_time.time() - t0) * 1000)
    d["ms"] = ms
    d["via"] = "ui"
    # 点完顺手把历史栈与选区读回来，让调用方一眼能判断命令到底有没有生效。
    # 但先看一眼有没有弹框：框一开 ExtendScript 就全堵死，run_jsx 只能干等满超时
    # （实测「图像大小」那一项白等 60 秒还是拿不到 after）。有框就跳过回读。
    after = {}
    boxes = []
    try:
        boxes = [w for w in _enum_ps_windows(_ps_pid() or 0) if w.get("dialog")]
    except Exception:
        boxes = []
    if boxes:
        after = {"skipped": "点完弹了 %d 个框（%s），ExtendScript 被堵，没回读。"
                            "先 dialog.answer {action:'close'} 关掉再读。"
                            % (len(boxes), ", ".join(sorted({b.get("dialog_kind") or b["class"]
                                                            for b in boxes})))}
    else:
        try:
            r = run_jsx("var d=app.activeDocument; var h=d.historyStates;"
                        "var s='none';"
                        "try{var b=d.selection.bounds;"
                        "s=b[0].as('px')+','+b[1].as('px')+','+b[2].as('px')+','+b[3].as('px');"
                        "}catch(e1){s='none';}"
                        "'hist='+h.length+'|last='+h[h.length-1].name+'|sel='+s;", 20)
            if r.get("rc") == 0:
                seg = (r.get("out") or "").split("|")
                after = {"hist": seg[0].replace("hist=", "") if seg else "",
                         "last": seg[1].replace("last=", "") if len(seg) > 1 else "",
                         "sel": seg[2].replace("sel=", "") if len(seg) > 2 else ""}
        except Exception as e:
            after = {"error": str(e)[:200]}
    d["after"] = after
    d["dialogs_after"] = len(boxes)
    d["note"] = ("after 是点完之后现读的历史栈最后一条与选区，用它判断命令是否真执行。"
                 "如果 after.last 没变、选区也没变，说明这一项在当前状态下是空动作。")
    return d

def m_ui_known(params):
    """查菜单命令表：某个 aid 是什么、某个菜单有哪些已验证的命令。

    表在 tools/menu_known.json，三档：
      verified                      实测确认过的（历史栈名 / 弹框文字 / 对话框标题）
      unidentified_but_safe         点下去正常但不写历史栈，多半是显示开关
      dangerous_do_not_blind_click  会让 jsx 阻塞甚至把 PS 打崩，别盲点

    参数：
      name 菜单名（可选，不给就列全部菜单的概况）
      aid  命令 ID（可选，给了就查这一个）
    """
    tbl = _menu_known()
    if tbl is None:
        raise RuntimeError("menu_known.json 读不到：%s" % MENU_KNOWN_PATH)
    name = params.get("name")
    aid = params.get("aid")
    if aid is not None:
        aid = str(aid)
        if not name:
            raise ValueError("查单个 aid 时必须给 name（菜单名）")
        ver = ((tbl.get("verified") or {}).get(name) or {}).get(aid)
        if ver:
            return {"ok": True, "menu": name, "aid": aid, "status": "verified",
                    "name": ver.get("name"), "evidence": ver.get("evidence"),
                    "warning": ver.get("warning"), "via": "table"}
        dng = (tbl.get("dangerous_do_not_blind_click") or {}).get(name) or []
        if aid in dng:
            return {"ok": True, "menu": name, "aid": aid, "status": "dangerous",
                    "why": tbl["dangerous_do_not_blind_click"].get("_why"),
                    "via": "table"}
        saf = (tbl.get("unidentified_but_safe") or {}).get(name) or []
        if aid in saf:
            return {"ok": True, "menu": name, "aid": aid, "status": "safe_unidentified",
                    "note": "点下去正常，但不写历史栈 —— 多半是显示开关，具体是什么没确认",
                    "via": "table"}
        return {"ok": False, "menu": name, "aid": aid, "status": "unknown",
                "note": "表里没有这个 aid。要么没测过，要么菜单名不对。"
                        "要确认就一个个试：点之前之后读历史栈与 dialog.list，"
                        "但先避开 dangerous 列表里的。", "via": "table"}
    if name:
        return {"ok": True, "menu": name,
                "verified": (tbl.get("verified") or {}).get(name) or {},
                "dangerous": (tbl.get("dangerous_do_not_blind_click") or {}).get(name) or [],
                "safe_unidentified": (tbl.get("unidentified_but_safe") or {}).get(name) or [],
                "via": "table"}
    return {"ok": True,
            "menus_verified": sorted((tbl.get("verified") or {}).keys()),
            "menus_dangerous": [k for k in (tbl.get("dangerous_do_not_blind_click") or {})
                                if not k.startswith("_")],
            "menus_safe": sorted(k for k in (tbl.get("unidentified_but_safe") or {})
                           if not k.startswith("_")),
            "how_identified": tbl.get("_how_identified"),
            "hard_rules": tbl.get("_hard_rules"),
            "via": "table"}


# ===== atn.parse：读 .atn / .asl 的字符串层 =====
ATN_DUMP = os.path.join(ROOT, "tools", "atn_dump.py")
PS_PY = resolve_python()


def _atn_run(args, timeout=180):
    """跑 atn_dump.py，返回它最后一行 JSON。"""
    if not os.path.isfile(ATN_DUMP):
        raise RuntimeError("找不到 tools/atn_dump.py：%s" % ATN_DUMP)
    py = PS_PY if os.path.isfile(PS_PY) else sys.executable
    cmd = [py, "-X", "utf8", ATN_DUMP] + list(args)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError("atn_dump.py 超时（%s 秒）" % timeout)
    lines = [ln for ln in (p.stdout or "").strip().splitlines() if ln.strip()]
    if not lines:
        raise RuntimeError("atn_dump.py 没输出。stderr：%s" % (p.stderr or "")[:300])
    try:
        d = json.loads(lines[-1])
    except Exception:
        raise RuntimeError("atn_dump.py 最后一行不是 JSON：%s" % lines[-1][:200])
    if not d.get("ok"):
        msg = d.get("error") or "atn_dump.py 失败"
        soft = ("没找到", "用法", "用法：")
        if any(s in msg for s in soft):
            raise ValueError(msg)
        raise RuntimeError(msg)
    return d


def m_atn_parse(params):
    """读 Photoshop 动作文件（.atn）或样式文件（.asl）的字符串层。

    target — 文件路径，或一个目录（递归找 .atn / .asl）
    grep   — 只看名字/标签里含这个词的，可选
    out    — 把完整结果另存成 JSON 的路径，可选

    .atn/.asl 都是 ActionDescriptor 的序列化流：大端 u32 长度 + UTF-16BE 字符串。
    这里只读字符串层（动作名、命令名、样式名），不解析逐步骤的参数结构。
    """
    target = str(params.get("target") or params.get("path") or "").strip()
    if not target:
        raise ValueError("atn.parse 需要 target（.atn / .asl 文件路径，或一个目录）")
    if not os.path.exists(target):
        raise ValueError("路径不存在：%s" % target)

    args = [target]
    grep = params.get("grep")
    if grep:
        args += ["--grep", str(grep)]
    out = params.get("out") or params.get("json")
    if out:
        args += ["--json", str(out)]

    d = _atn_run(args, timeout=int(params.get("timeout") or 180))
    files = d.get("files") or []
    total_names = d.get("total_names")
    return {
        "ok": True,
        "target": target,
        "file_count": d.get("file_count"),
        "files": [{"name": f.get("name"), "kind": f.get("kind"),
                   "bytes": f.get("bytes"), "title": f.get("title"),
                   "strings": f.get("strings"),
                   "name_count": f.get("name_count"),
                   "label_count": f.get("label_count"),
                   "error": f.get("error")}
                  for f in files],
        "total_names": total_names,
        "total_labels": d.get("total_labels"),
        "grep": d.get("grep"),
        "grep_names": d.get("grep_names"),
        "grep_labels": d.get("grep_labels"),
        "names": d.get("all_names"),
        "out": out,
        "note": "只读字符串层：动作名 / 命令名 / 样式名。逐步骤的参数结构还没解。",
    }


def m_ui_click_sub(params):
    """点开主菜单 -> 悬停在无 aid 的父项上展开子菜单 -> 点其中一项。

    参数：
      name        主菜单（必填，「图层」这种前缀就够）
      parent      父项序号（必填，0 起，只数「没有 AutomationId 的 MenuItemControl」）
      aid         子项 AutomationId（和 index 二选一）
      index       子项序号（0 起）
      timeout     默认 240 秒

    为什么要这个：主菜单里有 aid 的项用 ui.clickAid 就能点，但「图层 > 图层蒙版」
    这类二级菜单里的项拿不到 aid —— 它们藏在子菜单窗口里。这个方法是先点开主菜单、
    把鼠标悬停在父项上让子菜单弹出来，再在子菜单窗口里按 aid 或序号点。

    代价和 ui.clickAid 一样：鼠标会动、PS 必须在前台、改版后坐标要重校。
    """
    nm = str(params.get("name") or "").strip()
    if not nm:
        raise ValueError("ui.clickSub 需要 name（主菜单名，比如 图层）")
    if params.get("parent") is None:
        raise ValueError("ui.clickSub 需要 parent（父项序号，0 起，只数可展开的项）")
    try:
        pi = int(params.get("parent"))
    except (TypeError, ValueError):
        raise ValueError("parent 要是整数，收到 %r" % (params.get("parent"),))
    sub = params.get("aid")
    if sub in (None, ""):
        sub = params.get("index")
    if sub in (None, ""):
        raise ValueError("ui.clickSub 需要 aid 或 index（子菜单里点哪一项）")
    to = int(params.get("timeout") or 240)
    d = _ui_run(["click-sub", nm, str(pi), str(sub)], timeout=to)
    # 点「图层样式 > 投影」这类项会弹模态框，而框是异步出来的 ——
    # 点完立刻查多半查不到，得轮询几轮；框一开 jsx 就全堵死，所以必须先关框再回读。
    dialogs = 0
    for _ in range(6):
        try:
            dialogs = int((m_dialog_list({}) or {}).get("count") or 0)
        except Exception:
            dialogs = 0
        if dialogs:
            break
        time.sleep(0.8)
    if dialogs:
        # 2026-11-19 修：原来只发 action:'key' vk:13（回车到 PS 主窗口），对 PSFloatC
        # 完全无效 —— 模态框的焦点不在主窗口，键根本没进去。实测点「图层样式 > 投影」
        # 弹出的 PSFloatC「图层样式」一直挂着（kids=329），把后面 8 套回归全拖死。
        # 改成先走 action:'close'（PSFloatC 走 WM_COMMAND+IDCANCEL，963 ms 就成），
        # 关不掉再退回发键。
        try:
            a = m_dialog_answer({"action": "close", "wait": 8}) or {}
        except Exception as e:
            a = {"error": str(e)}
        d["answer_1"] = {k: a.get(k) for k in ("action", "class", "title", "closed",
                                               "dialogs_before", "dialogs_after")}
        try:
            still = int((m_dialog_list({}) or {}).get("count") or 0)
        except Exception:
            still = dialogs
        if still:
            try:
                a2 = m_dialog_answer({"action": "key", "vk": 13, "wait": 6}) or {}
            except Exception as e:
                a2 = {"error": str(e)}
            d["answer_2"] = {k: a2.get(k) for k in ("action", "class", "title", "closed",
                                                    "dialogs_before", "dialogs_after")}
        time.sleep(1.0)
        try:
            dialogs_after = int((m_dialog_list({}) or {}).get("count") or 0)
        except Exception:
            dialogs_after = dialogs
        d["dialogs_closed"] = dialogs - dialogs_after
    # 关完框 PS 有时会掉到后台甚至最小化，那时候 ExtendScript 会一直超时 ——
    # 必须先把窗口拉回前台再回读，否则 after 里永远是 None。
    try:
        m_window_activate({"explicit": True, "action": "restore"})
        time.sleep(1.0)
    except Exception:
        pass
    d["after"] = _dialog_state_light()
    d["via"] = "ui"
    return d


def _dialog_state_light():
    """点完顺手回读一次历史栈与选区，让调用方一眼能判断命令有没有真执行。"""
    try:
        r = run_jsx("var d=null;try{d=app.activeDocument;}catch(e){};"
                    "if(!d){'NODOC'}else{"
                    "var h=d.historyStates.length;"
                    "var l=d.historyStates[h-1].name;"
                    "var s='none';try{var b=d.selection.bounds;"
                    "s=b[0].as('px')+','+b[1].as('px')+','+b[2].as('px')+','+b[3].as('px')}"
                    "catch(e){};"
                    "h+'|'+l+'|'+s}", timeout=60)
        o = (r.get("out") or "").strip()
        if not o or o == "NODOC":
            return {"hist": None, "last": None, "sel": None}
        seg = o.split("|")
        return {"hist": int(seg[0]) if seg and seg[0].isdigit() else None,
                "last": seg[1] if len(seg) > 1 else None,
                "sel": seg[2] if len(seg) > 2 else None}
    except Exception as e:
        return {"hist": None, "last": None, "sel": None, "note": str(e)[:80]}


# 面板显隐的入口映射（2026-11-19 定）。
# 这五个是 .kys 里唯一能切面板的 static 命令：
#   F5 Brush / F6 Color / F7 Layers / F8 Info / F9 Actions
# 别的面板（通道、路径、历史、属性、字符、段落…）在这个构建里没有默认快捷键，
# 要切只能在「编辑 > 键盘快捷键」里自己配。
PANEL_KEYS = {
    "brush": ("1025", "Brush", "F5"),
    "color": ("1046", "Color", "F6"),
    "layers": ("1098", "Layers", "F7"),
    "info": ("1055", "Info", "F8"),
    "actions": ("1170", "Actions", "F9"),
}

# 像素差异占比超过这个值就认为界面真的变了。
# 实测 F7 切图层面板：5.291%（168,843 像素 / 2216x1440），复原后与起点 0.000%。
# 阈值取 0.3% 留足余量，同时能把「什么都没发生」和「真切了」分开。
PANEL_DIFF_MIN = 0.003


def _grab_rgb(hwnd):
    """抓窗口**客户区**当前画面，返回 PIL RGB 图；抓不到返回 None。

    两个坑（2026-11-19 各踩一次）：

    1) 不能用 PrintWindow(PW_RENDERFULLCONTENT)。PS 的窗口是 GPU 渲染的，
       PrintWindow 拿回来是静态/空白内容 —— 发 F7 切面板前后差只有 0.0003%
       （1 行像素，标题栏在闪），同一时刻用 BitBlt 抓客户区能拿到 5.291%。

    2) DPI 感知。psagent 进程不是 per-monitor DPI aware 时，
       GetClientRect 返回的是**逻辑像素**（实测 1108x720），而 BitBlt 抓的是
       **物理像素**。按逻辑尺寸去 BitBlt 只抓到左上角一块，两帧自然几乎一样。
       同一个窗口在 DPI 感知的独立进程里 GetClientRect 给出 2216x1440。
       修法：抓图前后临时把当前线程切到 PER_MONITOR_AWARE_V2，抓完恢复。
    """
    try:
        from PIL import Image
    except Exception:
        return None
    u, wintypes = _win32()
    gdi = _CLASSES["gdi"]
    # 临时把本线程设成 per-monitor v2，这样 GetClientRect 给的是物理像素
    prev_ctx = None
    try:
        u.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        u.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        prev_ctx = u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        prev_ctx = None
    try:
        rc = wintypes.RECT()
        u.GetClientRect(hwnd, ctypes.byref(rc))
        ww, wh = rc.right - rc.left, rc.bottom - rc.top
        if ww <= 0 or wh <= 0:
            return None
        hdc = u.GetDC(hwnd)
        mdc = gdi.CreateCompatibleDC(hdc)
        bmp = gdi.CreateCompatibleBitmap(hdc, ww, wh)
        gdi.SelectObject(mdc, bmp)
        gdi.BitBlt(mdc, 0, 0, ww, wh, hdc, 0, 0, 0x00CC0020)  # SRCCOPY
        img = None
        try:
            class _BIH(ctypes.Structure):
                _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                            ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                            ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                            ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                            ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                            ("biClrImportant", wintypes.DWORD)]
            bi = _BIH()
            bi.biSize = ctypes.sizeof(_BIH)
            bi.biWidth = ww
            bi.biHeight = -wh
            bi.biPlanes = 1
            bi.biBitCount = 32
            bi.biCompression = 0
            buf = ctypes.create_string_buffer(ww * wh * 4)
            got = gdi.GetDIBits(mdc, bmp, 0, wh, buf, ctypes.byref(bi), 0)
            if got:
                img = Image.frombuffer("RGBA", (ww, wh), buf, "raw", "BGRA", 0, 1).convert("RGB")
        except Exception:
            img = None
        finally:
            try:
                gdi.DeleteObject(bmp)
                gdi.DeleteDC(mdc)
                u.ReleaseDC(hwnd, hdc)
            except Exception:
                pass
        return img
    finally:
        if prev_ctx:
            try:
                u.SetThreadDpiAwarenessContext(ctypes.c_void_p(prev_ctx))
            except Exception:
                pass


def _img_diff(a, b):
    """两张 RGB 图比差异，返回 {pixels, pct, rect, size}；尺寸不同返回 sizeChanged。"""
    if a is None or b is None:
        return {"error": "没抓到图", "pct": 0.0}
    if a.size != b.size:
        return {"sizeChanged": True, "size": [list(a.size), list(b.size)], "pct": 1.0}
    from PIL import ImageChops
    d = ImageChops.difference(a, b).convert("L")
    # 阈值化的目的是忽略抗锯齿/光标这类单像素噪声
    mask = d.point(lambda v: 255 if v > 12 else 0)
    bbox = mask.getbbox()
    hist = mask.histogram()
    n = hist[255] if len(hist) > 255 else 0
    w, h = a.size
    total = w * h
    return {
        "pixels": n,
        "pct": round(n / total, 5) if total else 0.0,
        "rect": list(bbox) if bbox else None,
        "size": [w, h],
    }


def m_panel_ui(params):
    """面板显隐 —— 走快捷键 + 截图像素比对回读（2026-11-19 打通）。

    本构建没有面板 API（app.panels / panelList / getPanel / showPanel / windowState
    全是 undefined，document 上也没有），所以只能发键盘快捷键。
    但面板显隐既不写历史栈、也不改 DOM，之前一直没法验证到底切没切 ——
    现在用「发键前后各抓一张窗口图、比像素差」来回读：
    F7 切图层面板实测前后差 5.291%，再发一次复原后与起点差 0.000%。

    参数：
      name   brush / color / layers / info / actions
      action toggle（默认）| show | hide
      wait   发键后等多久再抓图，默认 1.8 秒
    """
    import time as _t
    nm = str(params.get("name") or "").strip().lower()
    act = str(params.get("action") or "toggle").strip().lower()
    wait = float(params.get("wait") or 1.8)
    if nm not in PANEL_KEYS:
        raise ValueError(
            "panel.ui 需要 name，可选：%s。"
            "别的面板（通道/路径/历史/属性/字符/段落）在这个构建里没有默认快捷键，"
            "要切得先在 编辑 > 键盘快捷键 里配一个。"
            % " / ".join(sorted(PANEL_KEYS)))
    if act not in ("toggle", "show", "hide"):
        raise ValueError("panel.ui 的 action 只能是 toggle / show / hide，收到：%s" % act)
    cid, cname, key = PANEL_KEYS[nm]
    pid = _ps_pid()
    if not pid:
        return {"ok": False, "reason": "Photoshop.exe 没在运行"}
    w = _main_ps_window(pid)
    if not w:
        return {"ok": False, "reason": "没找到 PS 主窗口"}
    hwnd = w["hwnd"]
    if not w.get("visible", True):
        _reveal_window(hwnd)
        _t.sleep(0.4)

    before = _grab_rgb(hwnd)
    if before is None:
        return {"ok": False, "reason": "抓不到窗口画面（PIL 或 BitBlt 失败）"}

    def _fire():
        # 直接调 m_shortcut_send 会再 activate 一次，这里自己发省一次往返
        r = m_shortcut_send({"id": cid, "wait": wait, "front": True, "timeout": 90})
        return {k: r.get(k) for k in ("ok", "name", "shortcut", "changed", "ms")}

    r1 = _fire()
    _t.sleep(wait)
    mid = _grab_rgb(hwnd)
    d1 = _img_diff(before, mid)
    changed1 = float(d1.get("pct") or 0.0) > PANEL_DIFF_MIN

    # BitBlt 抓的是屏幕该位置的内容 —— 窗口被别的程序盖住时抓到的是遮挡物，
    # 两张图会一模一样（实测 pct=0.0）。所以要再抓一张：如果和第 2 张也一模一样，
    # 基本可以断定抓的是静止的遮挡物，这时候必须告诉调用方结果不可信，
    # 不能把「抓不到」当成「面板没变」。
    _t.sleep(0.25)
    mid2 = _grab_rgb(hwnd)
    d_same = _img_diff(mid, mid2)
    frozen = float(d_same.get("pct") or 0.0) == 0.0 and float(d1.get("pct") or 0.0) == 0.0

    out = {
        "ok": True,
        "panel": nm,
        "shortcut": "%s (%s)" % (key, cname),
        "action": act,
        "send": r1,
        "changed": changed1,
        "diff": d1,
        "threshold": PANEL_DIFF_MIN,
        "via": "shortcut+pixel",
        "frozen": frozen,
    }
    if frozen:
        out["reliable"] = False
        out["note"] = ("抓图不可信：连续两张完全一样且发键前后也完全一样。"
                       "BitBlt 抓的是屏幕内容，PS 被别的窗口盖住时抓到的是遮挡物。"
                       "先 window.activate {explicit:true,action:'restore'} 把 PS 拉到前台再试。")
        out["hint"] = ("先把 PS 拉到前台（window.activate explicit:true action:restore）"
                       "再调一次；如果两次抓图还是完全一样，说明这台机器上 BitBlt 抓不到 PS 的画面，"
                       "换用 action=toggle 只看 changed 字段。")
        return out
    out["reliable"] = True

    if act == "toggle":
        if not changed1:
            out["note"] = "画面没变。可能是这个面板本来就没显示、PS 不在前台、或者快捷键被别的东西吃了。"
            out["hint"] = ("先 window.activate explicit:true action:restore 把 PS 拉到前台；"
                           "还是不变就换别的面板试，确认不是快捷键配置被改过。")
        return out

    # show / hide 需要判断当前是开还是关 —— 没有可读状态，只能靠「发一次看变不变」推。
    # F 键是 toggle：当前是目标态时发一次会切走（画面变），再发一次才回来。
    if act == "show":
        if changed1:
            # 变了一下，说明原来是关的、现在开了，正好
            out["note"] = "原来是关的，已切开。"
            out["hint"] = "想确认它现在真的是开的，再调一次 toggle 看画面会不会变回去。"
        else:
            out["note"] = "画面没变，无法判断原来是开是关（可能已经开着，也可能快捷键没生效）。"
            out["hint"] = ("先 window.activate {explicit:true, action:'restore'} 把 PS 拉到前台；"
                           "还是不变就说明它本来就是开的。")
    else:  # hide
        if changed1:
            out["note"] = "原来是开的，已切开（现在应该是关的）。"
            out["hint"] = "想确认它现在真的是关的，再调一次 toggle 看画面会不会变回来。"
        else:
            out["note"] = "画面没变，无法判断原来是开是关。"
            out["hint"] = ("先 window.activate 把 PS 拉到前台再试；还是不变就说明它本来就是关的。")
    return out


JSX_LAYER_MOVE = YG_MOVE_GUARD + """
var d = app.activeDocument;
var l = null;
var idx = __IDX__;
var want = '__LNAME__';
if (want) { l = ygFindLayer(d, want); }
else if (idx >= 0) { if (idx < d.layers.length) { l = d.layers[idx]; } }
else { l = d.activeLayer; }
if (!l) { 'MOVE_ERR|找不到目标图层（index=' + idx + ' name=' + want + '）'; }
else {
  var unbg = ygUnbg(l);
  var why = ygCanMove(l);
  if (why) { 'MOVE_BLOCKED|' + why; }
  else {
    var b = l.bounds;
    var x0 = b[0].as('px'), y0 = b[1].as('px');
    var w = b[2].as('px') - x0, h = b[3].as('px') - y0;
    var bw = String(l.bounds);
    var dx = 0, dy = 0, mode = '';
    if ('__MODE__' === 'to') {
      dx = __X__ - x0; dy = __Y__ - y0; mode = 'to';
    } else if ('__MODE__' === 'center') {
      dx = (d.width.as('px') - w) / 2 - x0;
      dy = (d.height.as('px') - h) / 2 - y0;
      mode = 'center';
    } else if ('__MODE__' === 'hcenter') {
      dx = (d.width.as('px') - w) / 2 - x0; mode = 'hcenter';
    } else if ('__MODE__' === 'vcenter') {
      dy = (d.height.as('px') - h) / 2 - y0; mode = 'vcenter';
    } else {
      dx = __X__; dy = __Y__; mode = 'by';
    }
    l.translate(UnitValue(dx, 'px'), UnitValue(dy, 'px'));
    var ba = String(l.bounds);
    'MOVE_OK|' + mode + '|' + bw + ' -> ' + ba + '|dx=' + Math.round(dx) + '|dy=' + Math.round(dy) + (unbg ? '|unbg' : '');
  }
}
"""

JSX_LAYER_ARRANGE = """
var d = app.activeDocument;
var l = (__IDX__ >= 0) ? d.layers[__IDX__] : d.activeLayer;
var want = '__LNAME__';
if (want) { for (var i=0;i<d.layers.length;i++){ if (d.layers[i].name===want){ l=d.layers[i]; break; } } }
var how = '__HOW__';
try {
  if (how === 'up') { l.move(d.layers[Math.max(0, l.parent.layers.indexOf(l) - 1)], ElementPlacement.PLACEBEFORE); }
  else if (how === 'down') { l.move(d.layers[Math.min(d.layers.length - 1, l.parent.layers.indexOf(l) + 1)], ElementPlacement.PLACEAFTER); }
  else if (how === 'top') { l.move(d.layers[0], ElementPlacement.PLACEBEFORE); }
  else if (how === 'bottom') { l.move(d.layers[d.layers.length - 1], ElementPlacement.PLACEAFTER); }
  'LARR_OK|' + how + '|' + l.name;
} catch (e) { 'LARR_ERR|' + e.name + ': ' + e.message; }
"""

JSX_LAYER_XFORM = YG_MOVE_GUARD + """
var res = '';
var d = app.activeDocument;
var l = null;
var idx = __IDX__;
var want = '__LNAME__';
if (want) { l = ygFindLayer(d, want); }
else if (idx >= 0) { if (idx < d.layers.length) { l = d.layers[idx]; } }
else { l = d.activeLayer; }
if (!l) {
  res = 'XFORM_ERR|找不到目标图层（index=' + idx + ' name=' + want + '）';
} else {
  var unbg = ygUnbg(l);
  var why = ygCanMove(l);
  if (why) {
    res = 'XFORM_BLOCKED|' + why;
  } else {
    var b0 = String(l.bounds);
    var ap = __ANCHOR__;
    var did = [];
    try {
      if (__SX__ !== 100 || __SY__ !== 100) {
        l.resize(__SX__, __SY__, ap);
        did.push('scale(' + __SX__ + '%,' + __SY__ + '%)');
      }
      if (__ROT__ !== 0) {
        l.rotate(__ROT__, ap);
        did.push('rotate(' + __ROT__ + ')');
      }
      if (__DX__ !== 0 || __DY__ !== 0) {
        l.translate(UnitValue(__DX__, 'px'), UnitValue(__DY__, 'px'));
        did.push('translate(' + __DX__ + ',' + __DY__ + ')');
      }
      if (!did.length) { did.push('noop'); }
      res = 'XFORM_OK|' + did.join('+') + '|' + b0 + ' -> ' + String(l.bounds) + (unbg ? '|unbg' : '');
    } catch (eX) {
      res = 'XFORM_ERR|' + eX.name + ': ' + eX.message + '|bounds=' + b0 + ' -> ' + String(l.bounds);
    }
  }
}
res;
"""

JSX_LAYER_ALIGN = YG_MOVE_GUARD + """
var d = app.activeDocument;
var l = null;
var want = '__LNAME__';
if (want) { l = ygFindLayer(d, want); }
else if (__IDX__ >= 0) { l = d.layers[__IDX__]; }
else { l = d.activeLayer; }
if (!l) { 'LALIGN_ERR|找不到目标图层'; }
else {
  var unbg = ygUnbg(l);
  var why = ygCanMove(l);
  if (why) { 'LALIGN_BLOCKED|' + why; }
  else {
    d.activeLayer = l;
    var b = l.bounds;
    var W = d.width.as('px'), H = d.height.as('px');
    var bw = b[2].as('px') - b[0].as('px');
    var bh = b[3].as('px') - b[1].as('px');
    var how = '__HOW__';
    var dx = 0, dy = 0;
    if (how === 'left') { dx = 0 - b[0].as('px'); }
    else if (how === 'hcenter') { dx = (W - bw) / 2 - b[0].as('px'); }
    else if (how === 'right') { dx = W - bw - b[0].as('px'); }
    else if (how === 'top') { dy = 0 - b[1].as('px'); }
    else if (how === 'vcenter') { dy = (H - bh) / 2 - b[1].as('px'); }
    else if (how === 'bottom') { dy = H - bh - b[1].as('px'); }
    else { 'LALIGN_ERR|how 只能是 left/hcenter/right/top/vcenter/bottom'; }
    l.translate(UnitValue(dx, 'px'), UnitValue(dy, 'px'));
    'LALIGN_OK|' + how + '|dx=' + Math.round(dx) + '|dy=' + Math.round(dy) + '|' + String(l.bounds) + (unbg ? '|unbg' : '');
  }
}
"""

JSX_LAYER_DISTRIBUTE = YG_MOVE_GUARD + """
var d = app.activeDocument;
var axis = '__AXIS__';
var idxs = __IDXS__;
if (!idxs) {
  idxs = [];
  for (var i = 0; i < d.layers.length; i++) { idxs.push(i); }
}
if (idxs.length < 3) { 'LDIST_ERR|需要至少 3 个图层，当前 ' + idxs.length; }
else {
  var items = [];
  var skipped = [];
  for (var j = 0; j < idxs.length; j++) {
    var l = d.layers[idxs[j]];
    if (!l) { continue; }
    ygUnbg(l);
    var why = ygCanMove(l);
    if (why) { skipped.push(l.name + '(' + why + ')'); continue; }
    var b = l.bounds;
    items.push({ l: l, lo: (axis === 'x' ? b[0].as('px') : b[1].as('px')), hi: (axis === 'x' ? b[2].as('px') : b[3].as('px')) });
  }
  if (items.length < 3) { 'LDIST_ERR|可移动的图层不足 3 个（跳过：' + skipped.join('; ') + '）'; }
  else {
    items.sort(function (p, q) { return p.lo - q.lo; });
    var first = items[0], last = items[items.length - 1];
    var total = (axis === 'x' ? last.lo - first.lo : last.lo - first.lo);
    var sumSize = 0;
    for (var k = 0; k < items.length; k++) { sumSize += (items[k].hi - items[k].lo); }
    var gap = (total - sumSize) / (items.length - 1);
    var cur = first.lo;
    var moved = 0;
    for (var m = 0; m < items.length; m++) {
      var it = items[m];
      var want = cur;
      var delta = want - it.lo;
      if (Math.abs(delta) >= 1) {
        it.l.translate(UnitValue(axis === 'x' ? delta : 0, 'px'), UnitValue(axis === 'y' ? delta : 0, 'px'));
        moved++;
      }
      cur = want + (it.hi - it.lo) + gap;
    }
    'LDIST_OK|' + axis + '|count=' + items.length + '|moved=' + moved + '|gap=' + Math.round(gap) + (skipped.length ? '|skipped=' + skipped.join(';') : '');
  }
}
"""


JSX_LAYER_FILL = """
var d = app.activeDocument;
var l = (__IDX__ >= 0) ? d.layers[__IDX__] : d.activeLayer;
var want = '__LNAME__';
if (want) { for (var i=0;i<d.layers.length;i++){ if (d.layers[i].name===want){ l=d.layers[i]; break; } } }
try {
  d.activeLayer = l;
  var r = new ActionReference();
  r.putEnumerated(charIDToTypeID('Lyr '), charIDToTypeID('Ordn'), charIDToTypeID('Trgt'));
  var dsc = new ActionDescriptor();
  dsc.putReference(charIDToTypeID('null'), r);
  var l2 = new ActionDescriptor();
  l2.putUnitDouble(charIDToTypeID('Opct'), charIDToTypeID('#Prc'), __FILL__);
  dsc.putObject(charIDToTypeID('T   '), charIDToTypeID('Lyr '), l2);
  executeAction(charIDToTypeID('setd'), dsc, DialogModes.NO);
  'LFILL_OK|' + l.name + '|' + __FILL__;
} catch (e) { 'LFILL_ERR|' + e.name + ': ' + e.message; }
"""

JSX_LAYER_LINK = """
var d = app.activeDocument;
var l = (__IDX__ >= 0) ? d.layers[__IDX__] : d.activeLayer;
var want = '__LNAME__';
if (want) { for (var i=0;i<d.layers.length;i++){ if (d.layers[i].name===want){ l=d.layers[i]; break; } } }
try {
  d.activeLayer = l;
  var r = new ActionReference();
  r.putEnumerated(charIDToTypeID('Lyr '), charIDToTypeID('Ordn'), charIDToTypeID('Trgt'));
  var dsc = new ActionDescriptor();
  dsc.putReference(charIDToTypeID('null'), r);
  var l2 = new ActionDescriptor();
  l2.putBoolean(stringIDToTypeID('linked'), __ON__);
  dsc.putObject(charIDToTypeID('T   '), charIDToTypeID('Lyr '), l2);
  executeAction(charIDToTypeID('setd'), dsc, DialogModes.NO);
  'LLINK_OK|' + l.name + '|' + __ON__;
} catch (e) { 'LLINK_ERR|' + e.name + ': ' + e.message; }
"""

JSX_VIEW_ZOOM = """
try {
  var d = app.activeDocument;
  if (d) { d.activeView.zoom = __ZOOM__; }
  'ZOOM_OK|' + (d ? d.activeView.zoom : 'no-doc');
} catch (e) { 'ZOOM_ERR|' + e.name + ': ' + e.message; }
"""

JSX_PATTERN_DEFINE = """
var d = app.activeDocument;
try {
  app.activeDocument.selection.selectAll();
  var r = new ActionReference();
  r.putClass(stringIDToTypeID('pattern'));
  var dsc = new ActionDescriptor();
  dsc.putReference(charIDToTypeID('null'), r);
  var nm = '__NAME__';
  if (nm) {
    var d2 = new ActionDescriptor();
    d2.putString(charIDToTypeID('Nm  '), nm);
    dsc.putObject(charIDToTypeID('Usng'), stringIDToTypeID('pattern'), d2);
  }
  executeAction(charIDToTypeID('Mk  '), dsc, DialogModes.NO);
  d.selection.deselect();
  'PATTERN_OK|' + nm;
} catch (e) { 'PATTERN_ERR|' + e.name + ': ' + e.message; }
"""


def m_layer_dup(params):
    jsx = (JSX_LAYER_DUP.replace("__IDX__", str(int(params.get("index", -1))))
           .replace("__LNAME__", str(params.get("name") or ""))
           .replace("__NEWNAME__", str(params.get("new_name") or "")))
    r = run_jsx(jsx, timeout=120)
    out = (r.get("out") or "").strip()
    if "LDUP_OK" in out:
        return {"ok": True, "out": out, "ms": r.get("ms")}
    return {"ok": False, "reason": out or r.get("err") or "复制图层失败", "ms": r.get("ms")}


def m_layer_delete(params):
    jsx = (JSX_LAYER_DEL.replace("__ALL__", "true" if params.get("all") else "false")
           .replace("__IDX__", str(int(params.get("index", -1))))
           .replace("__LNAME__", str(params.get("name") or "")))
    r = run_jsx(jsx, timeout=120)
    out = (r.get("out") or "").strip()
    if "LDEL_OK" in out:
        return {"ok": True, "out": out, "ms": r.get("ms")}
    return {"ok": False, "reason": out or r.get("err") or "删除图层失败", "ms": r.get("ms")}


def _layer_count():
    """读当前文档的图层数，读不到回 None（用于合并前后对比）。"""
    try:
        r = run_jsx("var d=app.activeDocument; String(d.layers.length);", 30)
        t = (r.get("out") or "").strip()
        return int(t) if t.isdigit() else None
    except Exception:
        return None


def m_layer_merge(params):
    how = str(params.get("how") or "down").lower()
    if how not in ("down", "visible", "stamp", "flatten"):
        raise ValueError("how 只能是 down / visible / stamp / flatten")
    # 合并前后各读一次层数：本构建 layer.merge 会回 LMERGE_OK 但实际没合并（静默无效）
    before = _layer_count()
    jsx = JSX_LAYER_MERGE.replace("__HOW__", how)
    r = run_jsx(jsx, timeout=180)
    out = (r.get("out") or "").strip()
    after = _layer_count()
    if "LMERGE_OK" not in out:
        return {"ok": False, "reason": out or r.get("err") or "合并失败",
                "layers_before": before, "layers_after": after, "ms": r.get("ms")}
    # flatten 一定变 1 层；down/visible/stamp 至少要减 1 层
    if how == "flatten":
        changed = (after == 1)
    else:
        changed = (before is not None and after is not None and after < before)
    if not changed:
        return {"ok": False, "reason": "命令回了 LMERGE_OK 但层数没变（%s -> %s），本构建这条合并被静默忽略"
                % (before, after),
                "out": out, "layers_before": before, "layers_after": after,
                "hint": "改用 layer.delete 删掉不要的层，或先把要合并的层合并成一组再试；"
                        "调整层/文字层与像素层混合时本构建常拒绝合并",
                "ms": r.get("ms")}
    return {"ok": True, "out": out, "layers_before": before, "layers_after": after, "ms": r.get("ms")}


def m_layer_arrange(params):
    how = str(params.get("how") or params.get("dir") or "up").lower()
    if how not in ("up", "down", "top", "bottom"):
        raise ValueError("how 只能是 up / down / top / bottom")
    jsx = (JSX_LAYER_ARRANGE.replace("__HOW__", how)
           .replace("__IDX__", str(int(params.get("index", -1))))
           .replace("__LNAME__", str(params.get("name") or "")))
    r = run_jsx(jsx, timeout=120)
    out = (r.get("out") or "").strip()
    if "LARR_OK" in out:
        return {"ok": True, "out": out, "ms": r.get("ms")}
    return {"ok": False, "reason": out or r.get("err") or "排列失败", "ms": r.get("ms")}


def m_layer_align(params):
    """把图层对齐到画布边缘或中线。

    how：left / hcenter / right / top / vcenter / bottom。
    定位：index 或 name（可命中组内层），都不给就动活动层。

    2026-11-15 翻案：translate 本身可用，之前判它是「被封的变换家族」是误判——
    被封的是 transform()。真实卡死条件是 positionLocked / allLocked / 空层，已在 ygCanMove 里拦掉。
    """
    how = str(params.get("how") or "hcenter").lower()
    if how not in ("left", "hcenter", "right", "top", "vcenter", "bottom"):
        raise ValueError("how 只能是 left / hcenter / right / top / vcenter / bottom")
    jsx = (JSX_LAYER_ALIGN.replace("__HOW__", how)
           .replace("__IDX__", str(int(params.get("index", -1))))
           .replace("__LNAME__", str(params.get("name") or "").replace("'", "\\'")))
    r = run_jsx(jsx, timeout=120)
    out = (r.get("out") or "").strip()
    if "LALIGN_OK" in out:
        return {"ok": True, "out": out, "ms": r.get("ms"), "via": r.get("via")}
    if "LALIGN_BLOCKED" in out:
        return {"ok": False, "blocked": True, "reason": out, "ms": r.get("ms")}
    return {"ok": False, "reason": out or r.get("err") or "对齐失败", "ms": r.get("ms")}


def m_layer_move(params):
    """移动图层。

    参数（三种模式，优先级 by < to < center/hcenter/vcenter，实际只认一个）：
      - by：dx、dy 相对位移（默认模式）
      - to：x、y 目标左上角（像素）
      - center：居中到画布；hcenter 只水平居中；vcenter 只垂直居中
    定位：index（顶层序号）或 name（可命中组内层，递归找），都不给就动活动层。

    **为什么之前说 translate 被封是错的（2026-11-15 实测翻案）**：
    被封的是 DOM 的 transform() 和 ActionManager 的 move 事件；DOM 的 translate() 本身能用。
    真正会让 translate 弹框卡死 PS 的只有三种情况，已在本方法入口拦掉：
      ① positionLocked=true（背景层默认就是，所以背景层要先 isBackgroundLayer=false）
      ② allLocked=true
      ③ 空层（bounds 宽高为 0 或读不到）
    小数位移会被 PS 四舍五入到整数像素。
    """
    mode = str(params.get("mode") or "").lower()
    if not mode:
        if params.get("center") is not None:
            mode = "center"
        elif params.get("x") is not None or params.get("y") is not None:
            mode = "to"
        else:
            mode = "by"
    if mode not in ("by", "to", "center", "hcenter", "vcenter"):
        raise ValueError("mode 只能是 by / to / center / hcenter / vcenter")
    idx = int(params.get("index", -1))
    lname = str(params.get("name") or "")
    if mode == "to":
        if params.get("x") is None and params.get("y") is None:
            raise ValueError("mode=to 需要 x / y（目标左上角像素），只给一个时另一个沿用当前位置")
        jsx_x = "0" if params.get("x") is None else str(float(params["x"]))
        jsx_y = "0" if params.get("y") is None else str(float(params["y"]))
        if params.get("x") is None or params.get("y") is None:
            raise ValueError("mode=to 需要同时给 x 和 y（只给一个会把它当 0，不是沿用原值）")
    else:
        jsx_x = str(float(params.get("dx", params.get("x", 0)) or 0))
        jsx_y = str(float(params.get("dy", params.get("y", 0)) or 0))
    jsx = (JSX_LAYER_MOVE
           .replace("__MODE__", mode)
           .replace("__X__", jsx_x)
           .replace("__Y__", jsx_y)
           .replace("__IDX__", str(idx))
           .replace("__LNAME__", lname.replace("'", "\\'")))
    r = run_jsx(jsx, timeout=120)
    out = (r.get("out") or "").strip()
    if "MOVE_OK" in out:
        return {"ok": True, "out": out, "mode": mode, "ms": r.get("ms"), "via": r.get("via")}
    if "MOVE_BLOCKED" in out:
        return {"ok": False, "blocked": True, "reason": out, "ms": r.get("ms"),
                "hint": "这个图层不能移动。背景层会自动解锁；allLocked 需要先 layer.lock 之外的办法或界面里解锁；空白层没有像素，先往上面画点东西。"}
    return {"ok": False, "reason": out or r.get("err") or "移动失败", "ms": r.get("ms")}


def m_layer_fill(params):
    """设填充不透明度（Fill Opacity）。

    实测（2026-11-14，按层类型分化）：
    - 普通像素层（含 image.put 置入的 ArtLayer）：可写，回 `LFILL_OK|<层名>|<值>`，约 0.8s；
    - 空白背景层 / 锁定层 / 部分调整层：被拒，回 `LFILL_ERR|命令『获取』当前不可用`。

    被拒时的替代：`layer.set {opacity:...}` 改的是图层不透明度（100% 恒可写）。
    两者区别：fill 不影响图层样式，opacity 会影响；能写 fill 时优先用 fill。
    """
    v = params.get("fill", params.get("value"))
    if v is None:
        raise ValueError("需要 fill（0-100）")
    v = max(0.0, min(100.0, float(v)))
    jsx = (JSX_LAYER_FILL.replace("__FILL__", str(v))
           .replace("__IDX__", str(int(params.get("index", -1))))
           .replace("__LNAME__", str(params.get("name") or "")))
    r = run_jsx(jsx, timeout=120)
    out = (r.get("out") or "").strip()
    if "LFILL_OK" in out:
        return {"ok": True, "out": out, "fill": v, "ms": r.get("ms")}
    return {"ok": False, "reason": out or r.get("err") or "设填充不透明度失败", "ms": r.get("ms")}


def m_layer_link(params):
    on = "true" if params.get("on", True) else "false"
    jsx = (JSX_LAYER_LINK.replace("__ON__", on)
           .replace("__IDX__", str(int(params.get("index", -1))))
           .replace("__LNAME__", str(params.get("name") or "")))
    r = run_jsx(jsx, timeout=120)
    out = (r.get("out") or "").strip()
    if "LLINK_OK" in out:
        return {"ok": True, "out": out, "ms": r.get("ms")}
    return {"ok": False, "reason": out or r.get("err") or "链接操作失败", "ms": r.get("ms")}


def _view_state():
    """读当前缩放与五个可见性开关。读不到时各字段给 None，不抛异常。

    为什么单独抽一个：view.zoom / view.rulers / view.fit 三处都要「改完回读」，
    而这几个值 DOM 层全拿不到，只能走 ActionManager（2026-11-18 实测）。

    为什么带重试：Ctrl+R 这类显示类开关按下去之后 PS 会重绘窗口，
    紧接着那一次 ExtendScript 经常读不到（实测 rulers 之后回读全是 None）。
    重试两次、每次等 1 秒，能稳住。
    """
    txt = ""
    for attempt in range(3):
        try:
            r = run_jsx(JSX_VIEW_ZOOM_READ, timeout=35)
        except Exception:
            r = {}
        txt = (r.get("out") or "").strip()
        if "ZOOM_OK|" in txt:
            break
        if attempt < 2:
            time.sleep(1.0)
    if "ZOOM_OK|" not in txt:
        return {}
    parts = txt.split("|")
    out = {"zoom": None, "unit": None}
    try:
        out["zoom"] = float(parts[1])
        out["unit"] = parts[2]
    except Exception:
        return out
    for seg in parts[3:]:
        if "=" in seg:
            k, v = seg.split("=", 1)
            out[k] = (None if v == "NA" else (v == "true"))
    return out


def m_view_zoom(params):
    """视图缩放：读当前比例，或用快捷键改。

    2026-11-18 重写。此前是纯封条，理由是「Document.activeView 是 undefined」——
    这话只对 DOM 成立。ActionManager 侧读得到真实比例：
        Prpr=zoom + Dcmn/Ordn/Trgt -> UNITDOUBLE / percentUnit
    写不进去（W1~W5 五条 setd 写法分别报「命令设置当前不可用」与
    「不能完成命令，因为程序错误」），所以改比例只能走 .kys 快捷键。

    参数：
      action = read | in | out | fit | actual
        read   只读（默认）
        in     Zoom In   Ctrl+=  (id 1004)
        out    Zoom Out  Ctrl+-  (id 1005)
        fit    Fit on Screen Ctrl+0 (id 1192)
        actual 100%      Alt+Ctrl+0 (id 1190)
      step   in/out 重复几次，默认 1
    """
    act = str(params.get("action") or params.get("op") or "read").lower()
    want = {"read": 1004, "in": 1004, "zoom in": 1004,
            "out": 1005, "zoom out": 1005,
            "fit": 1192, "fitonscreen": 1192,
            "actual": 1190, "100": 1190}.get(act)
    if act != "read" and want is None:
        raise ValueError("action 只能是 read / in / out / fit / actual，收到：%s" % act)

    before = _view_state()
    if act == "read":
        if not before:
            raise RuntimeError("读不到缩放：ActionManager 的 zoom 属性取值为空（PS 里可能没有打开的文档）")
        return {"ok": True, "action": "read", "zoom": before.get("zoom"),
                "unit": before.get("unit"), "state": before, "via": "am"}

    step = max(1, min(20, int(params.get("step") or 1)))
    sent = []
    for _ in range(step):
        r = m_shortcut_send({"id": want, "wait": params.get("wait", 0.9),
                             "front": params.get("front", True),
                             "timeout": params.get("timeout", 90)})
        sent.append({"id": want, "name": r.get("name"), "ms": r.get("ms")})
    after = _view_state()
    extra = {}
    # keybd_event 发到 PS 有偶发丢键（实测 Ctrl+= 约一半概率第一次不生效）。
    # 比例没变就补发一次，最多一次，不无限重试。
    if before.get("zoom") is not None and after.get("zoom") is not None \
            and before.get("zoom") == after.get("zoom"):
        r2 = m_shortcut_send({"id": want, "wait": params.get("wait", 0.9),
                              "front": params.get("front", True),
                              "timeout": params.get("timeout", 90)})
        after = _view_state()
        extra = {"corrected": True, "second_ms": r2.get("ms")}
    return {"ok": True, "action": act, "sent": sent, "step": step,
            "zoom_before": before.get("zoom"), "zoom_after": after.get("zoom"),
            "unit": after.get("unit"), "changed": before.get("zoom") != after.get("zoom"),
            "extra": extra or None,
            "state": after, "via": "shortcut",
            "note": "zoom 数值走 ActionManager 回读；改比例只能靠快捷键（AM 的 setd 写不进去）"}


def m_pattern_define(params):
    raise ValueError(
        "pattern.define 在本构建被封：DefinePattern 走被禁的 ActionManager 命令，一调弹框。"
        "替代：①用 layer.fill 直接铺色；②要图案就用 image.put 把图案 PNG 贴成一层再设 "
        "blend/mask；③在 PS 界面里「编辑 → 定义图案」手动做一次。"
    )
    jsx = JSX_PATTERN_DEFINE.replace("__NAME__", str(params.get("name") or ""))
    r = run_jsx(jsx, timeout=120)
    out = (r.get("out") or "").strip()
    if "PATTERN_OK" in out:
        return {"ok": True, "out": out, "ms": r.get("ms")}
    return {"ok": False, "reason": out or r.get("err") or "定义图案失败", "ms": r.get("ms")}


# ---------- 前台模式：窗口捕获 / DPI 度量 / 对话框拦截 / 受控键鼠 ----------
_FG = {"mode": False, "since": 0.0, "hwnd": 0}

_CLASSES = {}
_CTX = {}


def _win32():
    import ctypes
    from ctypes import wintypes
    if "u32" in _CLASSES:
        return _CLASSES["u32"], wintypes
    u = ctypes.windll.user32
    g = ctypes.windll.gdi32
    _CLASSES["u32"] = u
    _CLASSES["gdi"] = g
    try:
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.PostMessageW.restype = wintypes.BOOL
        u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.SendMessageW.restype = wintypes.LPARAM
        u.EnumWindows.argtypes = [ctypes.c_void_p, wintypes.LPARAM]
        u.EnumWindows.restype = wintypes.BOOL
    except Exception:
        pass
    return u, wintypes


def _ps_pid():
    """找 Photoshop.exe 的 pid：先试 tasklist，再用 Toolhelp 快照兜底。"""
    import subprocess
    try:
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Photoshop.exe", "/FO", "CSV", "/NH"],
                           capture_output=True, text=True, timeout=20)
        for line in (r.stdout or "").splitlines():
            if line.startswith('"Photoshop.exe'):
                return int(line.split('","')[1])
    except Exception:
        pass
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        TH32CS_SNAPPROCESS = 0x00000002

        class PE32(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                        ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_char * 260)]

        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap and snap != wintypes.HANDLE(-1).value:
            e = PE32()
            e.dwSize = ctypes.sizeof(PE32)
            ok = k32.Process32First(snap, ctypes.byref(e))
            found = None
            while ok:
                if e.szExeFile.decode("mbcs", "ignore").lower() == "photoshop.exe":
                    found = int(e.th32ProcessID)
                    break
                ok = k32.Process32Next(snap, ctypes.byref(e))
            k32.CloseHandle(snap)
            if found:
                return found
    except Exception:
        pass
    return None


def _dialog_kind(cls):
    """把窗口类名归类成对话框种类，空串 = 不是对话框。

    2026-11-18 之前这里只认 PSDialogBox，结果「图像大小」「渐隐」这类
    PSFloatC 窗口永远枚举不到 —— dialog.list 报 count=0，可 jsx 已经全堵死，
    只能靠人肉 UIA 找「取消」按钮去点。实测 PS 28.0 里堵引擎的框有两种类：
      PSDialogBox —— 「无法完成请求，因为程序错误。」这类系统框，有 children
      PSFloatC    —— 「渐隐」「图像大小」这类浮动框，通常 children=0，自绘
    """
    c = (cls or "").lower()
    if c.startswith("psdialogbox"):
        return "PSDialogBox"
    if c.startswith("psfloatc"):
        return "PSFloatC"
    return ""


def _enum_ps_windows(pid, include_hidden=False):
    """枚举 PS 的全部顶层窗口。

    include_hidden=False（默认）只回可见窗口，这是历史行为。
    但 2026-11-19 发现：PS 可能整个主窗口都是隐藏的（vis=False），
    这时过滤掉可见性就一个窗口都拿不到，window.metrics 报 hwnd=None，
    而 keybd_event 发的快捷键也全部打空 —— 表现成「快捷键返回 ok 但界面没反应」。
    所以 _main_ps_window 必须用 include_hidden=True。
    """
    import ctypes
    u, wintypes = _win32()
    out = []
    EnumProc = ctypes_enumproc()
    def cb(hwnd, lparam):
        wpid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if wpid.value != pid:
            return True
        vis = bool(u.IsWindowVisible(hwnd))
        if not vis and not include_hidden:
            return True
        cls = ctypes_buf(256)
        u.GetClassNameW(hwnd, cls, 256)
        ln = u.GetWindowTextLengthW(hwnd)
        ttl = ctypes_buf(ln + 2)
        u.GetWindowTextW(hwnd, ttl, ln + 2)
        rc = wintypes.RECT()
        u.GetWindowRect(hwnd, ctypes.byref(rc))
        out.append({"hwnd": int(hwnd), "class": cls.value, "title": ttl.value,
                    "rect": [rc.left, rc.top, rc.right, rc.bottom],
                    "visible": vis,
                    "minimized": bool(u.IsIconic(hwnd)),
                    "zoomed": bool(u.IsZoomed(hwnd)),
                    "foreground": u.GetForegroundWindow() == hwnd,
                    "dialog": bool(_dialog_kind(cls.value)),
                    "dialog_kind": _dialog_kind(cls.value)})
        return True
    u.EnumWindows(EnumProc(cb), 0)
    return out


def ctypes_enumproc():
    import ctypes
    from ctypes import wintypes
    return ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)


def ctypes_buf(n):
    import ctypes
    return ctypes.create_unicode_buffer(n)


def _reveal_window(hwnd):
    """把 PS 主窗口从「隐藏」状态显示出来。

    2026-11-19 实测：PS 会以整个主窗口 vis=False 的方式存在（进程 1.5 GB 活着、
    Generator 通道正常、jsx 能跑），但 window.metrics 拿不到 hwnd、
    keybd_event 发出去的快捷键全部打空 —— 因为窗口不可见就没有键盘焦点。
    ShowWindow(SW_RESTORE) + SW_SHOW + SetWindowPos(SWP_SHOWWINDOW) 三步之后恢复。
    """
    import ctypes
    u, wintypes = _win32()
    SW_RESTORE, SW_SHOW, SWP_SHOWWINDOW = 9, 5, 0x0040
    try:
        u.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.2)
        u.ShowWindow(hwnd, SW_SHOW)
        time.sleep(0.2)
        r = wintypes.RECT()
        u.GetWindowRect(hwnd, ctypes.byref(r))
        # 2026-11-19 修：窗口坐标可能是 (-32000,-32000) 这种「挪到屏幕外」的哨兵值，
        # 这时候只改大小没用 —— 窗口还在屏幕外，UIA 报出来的菜单坐标全是 -319xx，
        # real_click 点过去什么也点不到。见到屏幕外就把窗口挪回可见区。
        # 2026-11-25 修：不只处理 -32000 那种极端值。实测这台机器的 PS 主窗口
        # client_origin 是 [-130, 87] —— 左边 130 像素在屏幕外，BitBlt 抓不到那一块，
        # UIA 报的菜单坐标也带负数，于是 panel.ui 报 pct=0.00000 / frozen=True、
        # ui.clickAid 点不到。只要 left/top 是负数或窗口大部分越界，就整体挪回可见区。
        left, top = r.left, r.top
        try:
            sw = int(u.GetSystemMetrics(0)) or 1920
            sh = int(u.GetSystemMetrics(1)) or 1080
        except Exception:
            sw, sh = 1920, 1080
        ww = r.right - r.left if r.right > r.left else 0
        hh = r.bottom - r.top if r.bottom > r.top else 0
        need_move = (left <= -10000 or top <= -10000        # 哨兵值，整窗在屏幕外
                     or left < 0 or top < 0                  # 部分越界（左上）
                     or (ww and left + ww > sw)              # 右边出界
                     or (hh and top + hh > sh))              # 下边出界
        if need_move:
            left = max(20, min(left, max(20, sw - 200)))
            top = max(20, min(top, max(20, sh - 200)))
        w = max(900, min(1600, ww if ww > 0 else 0))
        h = max(600, min(1200, hh if hh > 0 else 0))
        if left + w > sw:
            w = max(600, sw - left - 40)
        if top + h > sh:
            h = max(450, sh - top - 60)
        if need_move:
            u.SetWindowPos(hwnd, 0, left, top, w, h, SWP_SHOWWINDOW)
    except Exception:
        pass
    return bool(u.IsWindowVisible(hwnd))


def _main_ps_window(pid):
    """PS 主窗口 = class 恰好是 "Photoshop" 的那个应用窗口。

    2026-11-19 修：原来按「面积最大 + 有标题 + 非对话框」挑，结果被
    PlugPlug 的占位窗口骗了 —— `PlugPlugDummyWindowClass` 的
    `PlugPlugDummyWindow` 是 1848x1164 且 visible=True，而真正的应用窗口
    （class="Photoshop"）可能只有 314x50 还躺在屏幕外 (-32000,-32000)，
    于是 window.metrics 报的是 dummy 窗口的句柄，ps_ui.py 拿它去
    ControlFromHandle 拿不到 MenuBarControl，整条路 C 就废了。
    class 名是最硬的判据，别的都靠不住。

    include_hidden=True：窗口隐藏时也要能找到 —— 隐藏的主窗口正是
    「快捷键全打空」的元凶（见 _reveal_window 的注释）。
    """
    ws = [w for w in _enum_ps_windows(pid, include_hidden=True)
          if not w["dialog"] and (w.get("class") or "") == "Photoshop"]
    if not ws:
        return None

    def area(w):
        r = w["rect"]
        return max(0, r[2] - r[0]) * max(0, r[3] - r[1])
    return max(ws, key=area)


def m_window_metrics(params):
    """PS 主窗口的 DPI、客户区相对屏幕偏移、尺寸。前台模式换算屏幕坐标用。"""
    u, wintypes = _win32()
    pid = _ps_pid()
    if not pid:
        return {"ok": False, "reason": "Photoshop.exe 没在运行"}
    w = _main_ps_window(pid)
    if not w:
        return {"ok": False, "reason": "没找到 PS 主窗口"}
    hwnd = w["hwnd"]
    rc = wintypes.RECT()
    u.GetClientRect(hwnd, ctypes.byref(rc))
    pt = wintypes.POINT(0, 0)
    u.ClientToScreen(hwnd, ctypes.byref(pt))
    dpi = 96
    try:
        dpi = int(u.GetDpiForWindow(hwnd))
    except Exception:
        pass
    return {"ok": True, "hwnd": hwnd, "pid": pid,
            "client_origin": [pt.x, pt.y],
            "client_size": [rc.right - rc.left, rc.bottom - rc.top],
            "window_rect": w["rect"],
            "dpi": dpi, "scale": round(dpi / 96.0, 4),
            "visible": w.get("visible", True),
            "minimized": w["minimized"], "foreground": w["foreground"],
            "note": ("文档像素 → 屏幕像素：screen = client_origin + doc_px * (zoom/100) * scale。"
                     "visible=false 表示 PS 主窗口是隐藏的：坐标仍算得出，但快捷键要用 "
                     "window.activate {explicit:true, action:'restore'} 先把它显出来。")}


def m_window_capture(params):
    """用 PrintWindow 抓 PS 主窗口（真实界面：菜单/工具栏/画布/面板）。

    参数：out（保存路径，可空）、b64（是否回 base64）、dialog（true 时抓对话框）
    """
    import base64
    u, wintypes = _win32()
    gdi = _CLASSES["gdi"]
    pid = _ps_pid()
    if not pid:
        return {"ok": False, "reason": "Photoshop.exe 没在运行"}
    if params.get("dialog"):
        cand = [w for w in _enum_ps_windows(pid) if w["dialog"]]
        if not cand:
            return {"ok": False, "reason": "当前没有对话框"}
        w = cand[0]
    else:
        w = _main_ps_window(pid)
        if not w:
            return {"ok": False, "reason": "没找到 PS 主窗口"}
    hwnd = w["hwnd"]
    rc = wintypes.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(rc))
    ww, wh = rc.right - rc.left, rc.bottom - rc.top
    if ww <= 0 or wh <= 0:
        return {"ok": False, "reason": "窗口尺寸无效（可能已最小化）", "rect": [rc.left, rc.top, rc.right, rc.bottom]}
    from ctypes import wintypes as wt
    hdc_screen = u.GetWindowDC(hwnd)
    hdc_mem = gdi.CreateCompatibleDC(hdc_screen)
    hbmp = gdi.CreateCompatibleBitmap(hdc_screen, ww, wh)
    gdi.SelectObject(hdc_mem, hbmp)
    ok = u.PrintWindow(hwnd, hdc_mem, 2)  # PW_RENDERFULLCONTENT
    data = None
    try:
        from PIL import Image
        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                        ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                        ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                        ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]
        bi = BITMAPINFOHEADER()
        bi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.biWidth = ww
        bi.biHeight = -wh
        bi.biPlanes = 1
        bi.biBitCount = 32
        bi.biCompression = 0
        buf = ctypes.create_string_buffer(ww * wh * 4)
        got = gdi.GetDIBits(hdc_mem, hbmp, 0, wh, buf, ctypes.byref(bi), 0)
        if got:
            img = Image.frombuffer("RGBA", (ww, wh), buf, "raw", "BGRA", 0, 1).convert("RGB")
            import io as _io
            bio = _io.BytesIO()
            img.save(bio, "PNG")
            data = bio.getvalue()
    finally:
        gdi.DeleteObject(hbmp)
        gdi.DeleteDC(hdc_mem)
        u.ReleaseDC(hwnd, hdc_screen)
    if not data:
        return {"ok": False, "reason": "PrintWindow 抓图失败"}
    out = params.get("out")
    result = {"ok": True, "hwnd": hwnd, "size": [ww, wh], "bytes": len(data),
              "is_dialog": bool(w.get("dialog")), "title": w.get("title")}
    if out:
        out = str(out).replace("\\", "/")
        with open(out, "wb") as f:
            f.write(data)
        result["file"] = out
    if params.get("b64", True):
        result["png_b64"] = base64.b64encode(data).decode("ascii")
    return result


def m_window_activate(params):
    """前台模式：把 PS 主窗口置前或最小化。默认拒绝，需 explicit=true。"""
    u, wintypes = _win32()
    if not params.get("explicit"):
        raise ValueError("window.activate 属于前台模式，必须显式传 explicit=true；后台模式禁止置前")
    pid = _ps_pid()
    if not pid:
        return {"ok": False, "reason": "Photoshop.exe 没在运行"}
    w = _main_ps_window(pid)
    if not w:
        return {"ok": False, "reason": "没找到 PS 主窗口"}
    hwnd = w["hwnd"]
    action = str(params.get("action") or "foreground").lower()
    # PS 可能整个主窗口都是隐藏的（vis=False）。窗口不可见就没有键盘焦点，
    # 之后所有 keybd_event 快捷键都会打空 —— 表现成「shortcut.send 返回 ok 但界面没反应」。
    # 所以除了 minimize，其余动作都先把窗口显出来。
    revealed = None
    if action != "minimize":
        # 2026-11-25 修：不只「隐藏」要显出来。实测这台机器 PS 主窗口是可见的，
        # 但 client_origin = [-130, 87] —— 左边 130 像素在屏幕外。这时
        #   · BitBlt 抓画面抓不到那一块，panel.ui 报 pct=0.00000 / frozen=True
        #   · UIA 报的菜单项坐标带负号，ui.clickAid 点过去什么也点不到
        # 所以只要窗口越界也走一次 _reveal_window 把它挪回可见区。
        need = (not w.get("visible", True))
        if not need:
            try:
                import ctypes as _ct
                _r = wintypes.RECT()
                u.GetWindowRect(hwnd, _ct.byref(_r))
                _sw = int(u.GetSystemMetrics(0)) or 1920
                _sh = int(u.GetSystemMetrics(1)) or 1080
                _ww = _r.right - _r.left
                _hh = _r.bottom - _r.top
                need = (_r.left <= -10000 or _r.top <= -10000
                        or _r.left < 0 or _r.top < 0
                        or (_ww > 0 and _r.left + _ww > _sw)
                        or (_hh > 0 and _r.top + _hh > _sh))
                w = dict(w)
                w["offscreen"] = need
            except Exception:
                need = need
        if need:
            revealed = _reveal_window(hwnd)
            time.sleep(0.4)
    if action == "minimize":
        u.ShowWindow(hwnd, 7)  # SW_SHOWMINNOACTIVE
        _FG["mode"] = False
        return {"ok": True, "action": "minimize", "hwnd": hwnd, "foreground": False}
    if action == "restore":
        u.ShowWindow(hwnd, 9)  # SW_RESTORE
    import ctypes
    u.keybd_event(0x12, 0, 0, 0)
    u.keybd_event(0x12, 0, 2, 0)
    ok = u.SetForegroundWindow(hwnd)
    _FG["mode"] = True
    _FG["since"] = __import__("time").time()
    _FG["hwnd"] = hwnd
    out = {"ok": bool(ok), "action": action, "hwnd": hwnd,
           "foreground": u.GetForegroundWindow() == hwnd,
           "mode": "foreground", "since": _FG["since"]}
    if revealed is not None:
        out["revealed"] = revealed
        out["note"] = ("主窗口原来是隐藏的（vis=False），已用 ShowWindow(SW_RESTORE)+SW_SHOW+"
                       "SetWindowPos 显示出来。不显示的话 keybd_event 发的快捷键全部打空。")
    return out


def m_dialog_list(params):
    """枚举 PS 当前对话框：标题、类名、矩形、子控件（按钮/文本）。"""
    u, wintypes = _win32()
    pid = _ps_pid()
    if not pid:
        return {"ok": False, "reason": "Photoshop.exe 没在运行"}
    want_hidden = bool(params.get("include_hidden"))
    dlg = [w for w in _enum_ps_windows(pid, include_hidden=True) if w["dialog"]]
    if not want_hidden:
        # PS 里常驻着好几个隐藏的 PSFloatC（「进程」之类），它们不堵引擎。
        # 默认只报可见的，否则 count 会虚高，调用方会以为要关框。
        dlg = [w for w in dlg if w.get("visible")]
    detail = []
    for w in dlg:
        hwnd = w["hwnd"]
        kids = []

        def cb(child, lparam):
            cls = ctypes_buf(128)
            u.GetClassNameW(child, cls, 128)
            ln = u.GetWindowTextLengthW(child)
            ttl = ctypes_buf(ln + 2)
            u.GetWindowTextW(child, ttl, ln + 2)
            rc = wintypes.RECT()
            u.GetWindowRect(child, ctypes.byref(rc))
            kids.append({"hwnd": int(child), "class": cls.value, "text": ttl.value,
                         "rect": [rc.left, rc.top, rc.right, rc.bottom],
                         "enabled": bool(u.IsWindowEnabled(child))})
            return True
        u.EnumChildWindows(hwnd, ctypes_enumproc()(cb), 0)
        detail.append({"hwnd": hwnd, "title": w["title"], "class": w["class"],
                       "kind": w.get("dialog_kind") or "",
                       "rect": w["rect"], "children": kids, "child_count": len(kids)})
    kinds = sorted({d["kind"] for d in detail if d["kind"]})
    return {"ok": True, "count": len(detail), "dialogs": detail, "kinds": kinds,
            "note": "两类框都会堵死 ExtendScript：PSDialogBox（有 children，可直接读按钮文字）与 "
                    "PSFloatC（「渐隐」「图像大小」这类浮动框，children 通常为 0，自绘）。"
                    "关它用 dialog.answer {action:'close'}；要指定某一个就传 hwnd 或 kind。"}


def m_dialog_answer(params):
    """应答对话框：close（WM_CLOSE，等同取消/确定，最稳）/ key（发虚拟键）/ click（发鼠标消息）。

    默认取第一个；多框时用 hwnd 或 kind（PSDialogBox / PSFloatC）指定要关哪一个 ——
    2026-11-18 实测「渐隐」这类 PSFloatC 框会把 ExtendScript 整个堵死，
    而 dialog.list 以前根本看不到它，所以必须能点名关。
    """
    u, wintypes = _win32()
    import time
    action = str(params.get("action") or "close").lower()
    if action not in ("close", "key", "click"):
        raise ValueError("action 只能是 close / key / click")
    pid = _ps_pid()
    if not pid:
        return {"ok": False, "reason": "Photoshop.exe 没在运行"}
    dlg = [w for w in _enum_ps_windows(pid) if w["dialog"]]
    if not dlg:
        return {"ok": True, "answered": False, "reason": "当前没有对话框", "count": 0}
    want_hwnd = int(params.get("hwnd") or 0)
    want_kind = str(params.get("kind") or "").strip().lower()
    pick = None
    if want_hwnd:
        for w in dlg:
            if w["hwnd"] == want_hwnd:
                pick = w
                break
        if not pick:
            raise ValueError("当前没有 hwnd=%d 的对话框（有的是：%s）"
                             % (want_hwnd, ", ".join("%d/%s" % (w["hwnd"], w["class"]) for w in dlg)))
    elif want_kind:
        for w in dlg:
            if (w.get("dialog_kind") or "").lower() == want_kind:
                pick = w
                break
        if not pick:
            raise ValueError("当前没有 class≈%s 的对话框（有的是：%s）"
                             % (want_kind, ", ".join(sorted({w["class"] for w in dlg}))))
    else:
        pick = dlg[0]
    hwnd = pick["hwnd"]
    action = str(params.get("action") or "close").lower()
    before = len(dlg)
    cls = (pick.get("class") or "").lower()
    is_float = cls.startswith("psfloatc")
    if action == "close":
        # 2026-11-19 实测：对 PSFloatC 发 WM_CLOSE(0x0010) 会把 ExtendScript
        # 永久堵死 —— 消息泵还活着、CPU 8%、框不见了、等 3 分钟不恢复，只能重启 PS。
        # 换成 WM_COMMAND(0x0111) + IDCANCEL(2)（等同按「取消」），一次就成，
        # jsx 立刻恢复。PSDialogBox 走 WM_COMMAND + IDOK(1)，关不掉才回落 WM_CLOSE。
        if is_float:
            u.PostMessageW(hwnd, 0x0111, 2, 0)
        else:
            u.PostMessageW(hwnd, 0x0111, 1, 0)
            time.sleep(0.5)
            still = [w["hwnd"] for w in _enum_ps_windows(pid) if w["dialog"]]
            if hwnd in still:
                u.PostMessageW(hwnd, 0x0010, 0, 0)
    elif action == "key":
        vk = int(params.get("vk") or 0x0D)
        u.PostMessageW(hwnd, 0x0100, vk, 0)
        u.PostMessageW(hwnd, 0x0101, vk, 0)
    elif action == "click":
        x = int(params.get("x") or 0)
        y = int(params.get("y") or 0)
        lp = (y << 16) | (x & 0xFFFF)
        u.PostMessageW(hwnd, 0x0200, 0, lp)
        u.PostMessageW(hwnd, 0x0201, 1, lp)
        u.PostMessageW(hwnd, 0x0202, 0, lp)
    else:
        raise ValueError("action 只能是 close / key / click")
    deadline = time.time() + float(params.get("wait", 8))
    gone = False
    while time.time() < deadline:
        time.sleep(0.25)
        if hwnd not in [w["hwnd"] for w in _enum_ps_windows(pid) if w["dialog"]]:
            gone = True
            break
    after = [w["hwnd"] for w in _enum_ps_windows(pid) if w["dialog"]]
    return {"ok": True, "action": action, "hwnd": hwnd,
            "class": pick["class"], "title": pick["title"],
            "closed": gone, "dialogs_before": before, "dialogs_after": len(after),
            "remaining": after}


def _fg_guard():
    if not _FG.get("mode"):
        raise ValueError("键鼠原语属于前台模式：先调 window.activate {explicit:true}，用完调 "
                         "window.activate {action:'minimize'} 回后台")


def m_input_move(params):
    _fg_guard()
    u, _w = _win32()
    u.SetCursorPos(int(params.get("x") or 0), int(params.get("y") or 0))
    return {"ok": True, "x": int(params.get("x") or 0), "y": int(params.get("y") or 0)}


def m_input_click(params):
    _fg_guard()
    u, _w = _win32()
    import time
    x, y = int(params.get("x") or 0), int(params.get("y") or 0)
    u.SetCursorPos(x, y)
    time.sleep(0.08)
    btn = str(params.get("button") or "left").lower()
    down, up = (0x0002, 0x0004) if btn == "left" else ((0x0008, 0x0010) if btn == "right" else (0x0020, 0x0040))
    times = 2 if params.get("double") else 1
    for _ in range(times):
        u.mouse_event(down, 0, 0, 0, 0)
        u.mouse_event(up, 0, 0, 0, 0)
        time.sleep(0.06)
    return {"ok": True, "x": x, "y": y, "button": btn, "double": bool(params.get("double"))}


def m_input_drag(params):
    _fg_guard()
    u, _w = _win32()
    import time
    x1, y1 = int(params.get("fromX") or 0), int(params.get("fromY") or 0)
    x2, y2 = int(params.get("toX") or 0), int(params.get("toY") or 0)
    steps = max(4, min(60, int(params.get("steps") or 16)))
    u.SetCursorPos(x1, y1)
    time.sleep(0.08)
    u.mouse_event(0x0002, 0, 0, 0, 0)
    for i in range(1, steps + 1):
        u.SetCursorPos(int(x1 + (x2 - x1) * i / steps), int(y1 + (y2 - y1) * i / steps))
        time.sleep(0.012)
    u.mouse_event(0x0004, 0, 0, 0, 0)
    return {"ok": True, "from": [x1, y1], "to": [x2, y2], "steps": steps}


def m_input_scroll(params):
    _fg_guard()
    u, _w = _win32()
    amount = int(params.get("amount") or 3)
    v = 120 * (-abs(amount) if str(params.get("direction") or "down") == "down" else abs(amount))
    u.mouse_event(0x0800, 0, 0, v & 0xFFFFFFFF, 0)
    return {"ok": True, "amount": amount, "direction": params.get("direction") or "down"}


def m_input_type(params):
    _fg_guard()
    import time
    text = str(params.get("text") or "")
    if not text:
        raise ValueError("需要 text")
    if any(ord(c) > 127 for c in text):
        raise ValueError("input.type 只支持 ASCII；中文请走 text.format 或 jsx.eval 改文字层内容")
    u, _w = _win32()
    VK = {}
    for i, ch in enumerate("abcdefghijklmnopqrstuvwxyz"):
        VK[ch] = 0x41 + i
        VK[ch.upper()] = 0x41 + i
    for i, ch in enumerate("0123456789"):
        VK[ch] = 0x30 + i
    extras = {" ": 0x20, "\n": 0x0D, "\t": 0x09, "-": 0xBD, "=": 0xBB, ",": 0xBC, ".": 0xBE,
              "/": 0xBF, ";": 0xBA, "'": 0xDE, "[": 0xDB, "]": 0xDD, "\\": 0xDC, "`": 0xC0}
    VK.update(extras)
    for ch in text:
        vk = VK.get(ch)
        if vk is None:
            continue
        u.keybd_event(vk, 0, 0, 0)
        u.keybd_event(vk, 0, 2, 0)
        time.sleep(0.012)
    return {"ok": True, "chars": len(text)}


def m_input_hotkey(params):
    _fg_guard()
    import time
    keys = params.get("keys") or params.get("combo") or ""
    if isinstance(keys, (list, tuple)):
        keys = "+".join(str(k) for k in keys)
    parts = [p.strip().lower() for p in str(keys).split("+") if p.strip()]
    if not parts:
        raise ValueError("需要 keys，例如 'ctrl+shift+s'")
    MOD = {"ctrl": 0x11, "control": 0x11, "alt": 0x12, "menu": 0x12, "shift": 0x10,
           "win": 0x5B, "cmd": 0x5B}
    VK = {"enter": 0x0D, "esc": 0x1B, "escape": 0x1B, "tab": 0x09, "space": 0x20,
          "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "up": 0x26, "down": 0x28,
          "left": 0x25, "right": 0x27, "home": 0x24, "end": 0x23, "pageup": 0x21,
          "pagedown": 0x22, "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74,
          "f6": 0x75, "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
          # OEM 符号键：这些键的 VK 不等于 ASCII 码，必须显式给。
          # 曾经漏了这张表，走的是 ord(p.upper())，于是 "=" 被发成 0x3D、
          # ";" 被发成 0x3B —— 都不是合法 VK，PS 一个键都收不到，
          # 表现成「shortcut.send 返回 ok 但界面毫无反应」（Ctrl+= 放大、
          # Ctrl+- 缩小、Ctrl+; 参考线全中招）。2026-11-18 修。
          "=": 0xBB, "+": 0xBB, "-": 0xBD, "_": 0xBD, ";": 0xBA, ":": 0xBA,
          "'": 0xDE, '"': 0xDE, ",": 0xBC, "<": 0xBC, ".": 0xBE, ">": 0xBE,
          "/": 0xBF, "?": 0xBF, "[": 0xDB, "{": 0xDB, "]": 0xDD, "}": 0xDD,
          "\\": 0xDC, "|": 0xDC, "`": 0xC0, "~": 0xC0}
    u, _w = _win32()
    mods = [MOD[p] for p in parts if p in MOD]
    main = None
    for p in parts:
        if p in MOD:
            continue
        if p in VK:
            main = VK[p]
        elif len(p) == 1:
            main = ord(p.upper())
    if main is None:
        raise ValueError("没解析出主键：%s" % keys)
    for m in mods:
        u.keybd_event(m, 0, 0, 0)
    time.sleep(0.03)
    u.keybd_event(main, 0, 0, 0)
    u.keybd_event(main, 0, 2, 0)
    time.sleep(0.03)
    for m in reversed(mods):
        u.keybd_event(m, 0, 2, 0)
    return {"ok": True, "keys": keys, "mods": len(mods), "main_vk": main}


# ---------- v2.16：快捷键通道（.kys 里带 id 的命令都能按名字/ID 发） ----------

SHORTCUTS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "..", "tools", "shortcuts.json")
_SHORTCUTS_CACHE = [None, 0.0]


def _shortcuts():
    """读 shortcuts.json，60 秒缓存。读不到返回 None。"""
    import time as _t
    if _SHORTCUTS_CACHE[0] is not None and (_t.time() - _SHORTCUTS_CACHE[1]) < 60:
        return _SHORTCUTS_CACHE[0]
    try:
        p = os.path.normpath(SHORTCUTS_PATH)
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        _SHORTCUTS_CACHE[0] = d
        _SHORTCUTS_CACHE[1] = _t.time()
        return d
    except Exception:
        return None


def m_shortcut_list(params):
    """列出 / 搜索快捷键表。参数：grep（可选，按命令名或 aid 子串）、has_key（只列有快捷键的）。"""
    d = _shortcuts()
    if not d:
        raise ValueError("shortcuts.json 读不到（应在 tools/shortcuts.json 下）。"
                         "重新跑一次解析脚本生成它。")
    cmds = d.get("commands") or []
    grep = (params.get("grep") or "").strip().lower()
    only_key = bool(params.get("has_key"))
    rows = []
    for c in cmds:
        name = c.get("name") or ""
        aid = str(c.get("id") or "")
        sc = c.get("shortcut") or ""
        if only_key and not sc:
            continue
        if grep and grep not in name.lower() and grep not in aid:
            continue
        rows.append({"id": aid or None, "kind": c.get("kind"), "name": name,
                     "shortcut": sc or None})
    return {"ok": True, "total": len(cmds), "matched": len(rows),
            "with_id": d.get("with_id"), "source": d.get("_source"),
            "grep": grep or None, "has_key": only_key, "commands": rows,
            "note": "id 与 PS 菜单项的 AutomationId 是同一套编号；"
                    "shortcut.send 可以按 id 或名字直接发"}


def m_shortcut_send(params):
    """按命令 id 或名字查快捷键，拉 PS 到前台后发按键，发完回读历史栈。
       参数：id / name（二选一必填）、wait（发完等多久，默认 1.2 秒）、
             front（是否拉前台，默认 True）、timeout。"""
    import time as _t
    d = _shortcuts()
    if not d:
        raise ValueError("shortcuts.json 读不到（应在 tools/shortcuts.json 下）")
    want_id = str(params.get("id") or "").strip()
    want_name = (params.get("name") or "").strip()
    if not want_id and not want_name:
        raise ValueError("shortcut.send 需要 id 或 name，例如 {id:'1808'} 或 {name:'Auto Tone'}")
    hit = None
    for c in (d.get("commands") or []):
        if want_id and str(c.get("id") or "") == want_id:
            hit = c
            break
        if want_name and (c.get("name") or "").lower() == want_name.lower():
            hit = c
            break
    if hit is None and want_name:
        for c in (d.get("commands") or []):
            if want_name.lower() in (c.get("name") or "").lower():
                hit = c
                break
    if hit is None:
        raise ValueError("快捷键表里没找到 id=%r name=%r。用 shortcut.list 先查一下"
                         % (want_id or None, want_name or None))
    sc = hit.get("shortcut") or ""
    if not sc:
        raise ValueError("命令 %r（id=%s）没有默认快捷键。可以在 PS 里 编辑 > 键盘快捷键 给它配一个，"
                         "或者改用 ui.clickSub 走菜单。"
                         % (hit.get("name"), hit.get("id")))

    wait = float(params.get("wait") or 1.2)
    front = params.get("front")
    front = True if front is None else bool(front)
    if front:
        try:
            m_window_activate({"explicit": True, "action": "restore"})
        except Exception:
            pass
        _t.sleep(0.4)

    before = _dialog_state_light()
    t0 = _t.time()
    m_input_hotkey({"keys": sc})
    _t.sleep(wait)

    dialogs = 0
    dtitle = ""
    try:
        dd = m_dialog_list({}) or {}
        dialogs = int(dd.get("count") or 0)
        if dd.get("dialogs"):
            dtitle = (dd["dialogs"][0].get("title") or "")[:60]
    except Exception:
        pass
    after = _dialog_state_light()
    changed = before != after
    return {"ok": True, "id": hit.get("id") or None, "name": hit.get("name"),
            "shortcut": sc, "kind": hit.get("kind"),
            "before": before, "after": after, "changed": changed,
            "dialog_count": dialogs, "dialog_title": dtitle or None,
            "ms": int((_t.time() - t0) * 1000), "via": "shortcut",
            "note": ("快捷键是真按键（keybd_event），PS 必须在前台才收得到；"
                     "不动光标。会弹对话框的命令（色相/饱和度、色阶等）"
                     "要自己再调 dialog.answer 关掉")}

# ---------- v2.5：变换 / 锁定 / 分布 / 样式 / 通道路径 / 设色 ----------
JSX_TRANSFORM = """
var d = app.activeDocument;
var l = (__IDX__ >= 0) ? d.layers[__IDX__] : d.activeLayer;
var a = __ANCHOR__;
try {
  var info = '';
  if ('__OP__' === 'scale') {
    l.resize(__SX__, __SY__, a);
    info = 'scale|' + __SX__ + 'x' + __SY__;
  } else if ('__OP__' === 'rotate') {
    l.rotate(__ANG__, a);
    info = 'rotate|' + __ANG__;
  } else if ('__OP__' === 'skew') {
    l.skew(__SKX__, __SKY__, a);
    info = 'skew|' + __SKX__ + ',' + __SKY__;
  } else if ('__OP__' === 'flip') {
    l.flip(__FLIPH__);
    info = 'flip|' + (__FLIPH__ ? 'h' : 'v');
  } else if ('__OP__' === 'translate') {
    l.translate(__DX__, __DY__);
    info = 'translate|' + __DX__ + ',' + __DY__;
  }
  'XF_OK|' + info + '|' + l.bounds;
} catch (e) { 'XF_ERR|' + e.name + ': ' + e.message; }
"""

JSX_COLOR_SET = """
try {
  var c = new SolidColor();
  var rgb = __RGB__;
  c.rgb.red = rgb[0]; c.rgb.green = rgb[1]; c.rgb.blue = rgb[2];
  if ('__TARGET__' === 'background') { app.backgroundColor = c; }
  else { app.foregroundColor = c; }
  var f = app.foregroundColor.rgb; var b = app.backgroundColor.rgb;
  'COLOR_OK|fg=' + f.red + ',' + f.green + ',' + f.blue + '|bg=' + b.red + ',' + b.green + ',' + b.blue;
} catch (e) { 'COLOR_ERR|' + e.name + ': ' + e.message; }
"""

JSX_LAYER_LOCK = """
var res = '';
try {
  var d = app.activeDocument;
  var lname = '__LNAME__';
  var idx = __IDX__;
  var tgt = null;
  if (lname !== '') {
    for (var gi = 0; gi < d.layers.length; gi++) {
      if (String(d.layers[gi].name) === lname) { tgt = d.layers[gi]; break; }
    }
  } else if (idx >= 0) {
    try { tgt = d.layers[idx]; } catch (eIdx) { tgt = null; }
  } else {
    tgt = d.activeLayer;
  }
  if (!tgt) {
    res = 'LOCK_ERR|no-layer';
  } else if (tgt.isBackgroundLayer) {
    res = 'LOCK_BG|' + tgt.name;
  } else {
    var before = 'all=' + tgt.allLocked + ',pos=' + tgt.positionLocked
               + ',px=' + tgt.pixelsLocked + ',tr=' + tgt.transparentPixelsLocked;
    var done = [];
    if (__ALL__ !== null) { tgt.allLocked = __ALL__; done.push('all'); }
    if (__POS__ !== null) { tgt.positionLocked = __POS__; done.push('pos'); }
    if (__TRANS__ !== null) { tgt.transparentPixelsLocked = __TRANS__; done.push('trans'); }
    if (__PX__ !== null) { tgt.pixelsLocked = __PX__; done.push('px'); }
    var after = 'all=' + tgt.allLocked + ',pos=' + tgt.positionLocked
              + ',px=' + tgt.pixelsLocked + ',tr=' + tgt.transparentPixelsLocked;
    res = 'LOCK_OK|' + tgt.name + '|' + done.join(',') + '|' + before + ' -> ' + after;
    if (before === after && done.length > 0) {
      res = 'LOCK_DEAD|' + tgt.name + '|' + done.join(',') + '|' + before;
    }
  }
} catch (e) {
  res = 'LOCK_ERR|' + e.name + ': ' + String(e.message).split(String.fromCharCode(10))[0];
}
res;
"""


JSX_LAYER_CLIP = """
var res = '';
try {
  var d = app.activeDocument;
  var lname = '__LNAME__';
  var idx = __IDX__;
  var op = '__OP__';
  var tgt = null;
  if (lname !== '') {
    for (var gi = 0; gi < d.layers.length; gi++) {
      if (String(d.layers[gi].name) === lname) { tgt = d.layers[gi]; break; }
    }
  } else if (idx >= 0) {
    try { tgt = d.layers[idx]; } catch (eIdx) { tgt = null; }
  } else {
    tgt = d.activeLayer;
  }
  if (!tgt) {
    res = 'CLIP_ERR|no-layer';
  } else if (op !== 'read' && tgt.isBackgroundLayer) {
    res = 'CLIP_ERR|bg-layer:' + tgt.name;
  } else {
    d.activeLayer = tgt;
    var before = String(tgt.grouped);
    var n0 = d.historyStates.length;
    if (op === 'on') {
      executeAction(stringIDToTypeID('groupEvent'), new ActionDescriptor(), DialogModes.NO);
    } else if (op === 'off') {
      var dr = new ActionDescriptor();
      var rf = new ActionReference();
      rf.putEnumerated(charIDToTypeID('Lyr '), charIDToTypeID('Ordn'), charIDToTypeID('Trgt'));
      dr.putReference(charIDToTypeID('null'), rf);
      executeAction(stringIDToTypeID('ungroup'), dr, DialogModes.NO);
    } else {
      res = 'CLIP_ERR|bad-op:' + op;
    }
    if (res === '') {
      var n1 = d.historyStates.length;
      var after = String(d.activeLayer.grouped);
      res = 'CLIP_OK|' + op + '|' + d.activeLayer.name + '|grouped=' + before + ' -> ' + after
          + '|dHist=' + (n1 - n0);
      if (before === after) {
        res = 'CLIP_DEAD|' + op + '|' + d.activeLayer.name + '|grouped=' + after;
      }
    }
  }
} catch (e) {
  res = 'CLIP_ERR|' + e.name + ': ' + String(e.message).split(String.fromCharCode(10))[0];
}
res;
"""


JSX_VIEW_GUIDES_LIST = """
var d = app.activeDocument;
var out = [];
for (var i = 0; i < d.guides.length; i++) {
  var g = d.guides[i];
  var dir = '?'; try { dir = String(g.direction); } catch (e1) { dir = '?'; }
  var co = '?'; try { co = g.coordinate.as('px'); } catch (e2) { co = '?'; }
  out.push(i + ':' + dir + '@' + co);
}
'GUIDES_OK|' + d.guides.length + '|' + out.join(' ;; ')
"""

JSX_VIEW_GUIDES_ADD = """
var d = app.activeDocument;
try {
  var dv = String('__DIR__').toLowerCase();
  var dir = (dv === 'v' || dv === 'vertical') ? Direction.VERTICAL : Direction.HORIZONTAL;
  d.guides.add(dir, UnitValue(__POS__, __UNIT__));
  'GADD_OK|' + d.guides.length;
} catch (e) { 'GADD_ERR|' + e.name + ': ' + e.message; }
"""

JSX_VIEW_GUIDES_CLEAR = """
var d = app.activeDocument;
try { d.guides.removeAll(); 'GCLEAR_OK|' + d.guides.length; }
catch (e) { 'GCLEAR_ERR|' + e.name + ': ' + e.message; }
"""

JSX_LAYER_STYLE_EXPORT = YG_MOVE_GUARD + """
var res = '';
var d = app.activeDocument;
var to = '__TO__';
var l = null;
if ('__LNAME__') { l = ygFindLayer(d, '__LNAME__'); }
else if (__IDX__ >= 0) { if (__IDX__ < d.layers.length) { l = d.layers[__IDX__]; } }
else { l = d.activeLayer; }
if (!l) {
  res = 'STY_ERR|找不到目标图层';
} else {
  try {
    d.activeLayer = l;
    var f = new File(to);
    if (f.exists) { f.remove(); }
    var desc = new ActionDescriptor();
    var ref = new ActionReference();
    ref.putEnumerated(charIDToTypeID('Lyr '), charIDToTypeID('Ordn'), charIDToTypeID('Trgt'));
    desc.putReference(charIDToTypeID('null'), ref);
    desc.putPath(charIDToTypeID('T   '), f);
    var n0 = d.historyStates.length;
    executeAction(stringIDToTypeID('saveStyleFile'), desc, DialogModes.NO);
    var n1 = d.historyStates.length;
    var g = new File(to);
    res = 'STY_EXP_OK|' + (g.exists ? g.length : -1) + '|dHist=' + (n1 - n0);
  } catch (e) {
    res = 'STY_ERR|' + String(e.message || '').slice(0, 120);
  }
}
res;
"""

JSX_LAYER_STYLE_CLEAR = YG_MOVE_GUARD + """
var res = '';
var d = app.activeDocument;
var l = null;
if ('__LNAME__') { l = ygFindLayer(d, '__LNAME__'); }
else if (__IDX__ >= 0) { if (__IDX__ < d.layers.length) { l = d.layers[__IDX__]; } }
else { l = d.activeLayer; }
if (!l) {
  res = 'STY_ERR|找不到目标图层';
} else {
  try {
    d.activeLayer = l;
    var n0 = d.historyStates.length;
    var desc = new ActionDescriptor();
    var ref = new ActionReference();
    ref.putEnumerated(charIDToTypeID('Lyr '), charIDToTypeID('Ordn'), charIDToTypeID('Trgt'));
    desc.putReference(charIDToTypeID('null'), ref);
    executeAction(stringIDToTypeID('clearStyle'), desc, DialogModes.NO);
    var n1 = d.historyStates.length;
    var last = '';
    try { last = d.historyStates[n1 - 1].name; } catch (e1) { last = '?'; }
    res = 'STY_CLR_OK|dHist=' + (n1 - n0) + '|last=' + last;
  } catch (e) {
    res = 'STY_ERR|' + String(e.message || '').slice(0, 120);
  }
}
res;
"""

JSX_VIEW_ZOOM_READ = """
try {
  var r = new ActionReference();
  r.putProperty(charIDToTypeID('Prpr'), stringIDToTypeID('zoom'));
  r.putEnumerated(charIDToTypeID('Dcmn'), charIDToTypeID('Ordn'), charIDToTypeID('Trgt'));
  var g = executeActionGet(r);
  var z = g.getUnitDoubleValue(g.getKey(0));
  var unit = typeIDToStringID(g.getUnitDoubleType(g.getKey(0)));
  var r2 = new ActionReference();
  r2.putEnumerated(charIDToTypeID('Dcmn'), charIDToTypeID('Ordn'), charIDToTypeID('Trgt'));
  var g2 = executeActionGet(r2);
  function b(nm) {
    try { return String(g2.getBoolean(stringIDToTypeID(nm))); } catch (e) { return 'NA'; }
  }
  'ZOOM_OK|' + z + '|' + unit
    + '|rulers=' + b('rulersVisibility')
    + '|guides=' + b('guidesVisibility')
    + '|smart=' + b('smartGuidesVisibility')
    + '|seledges=' + b('selectionEdgesVisible')
    + '|pattern=' + b('patternPreviewMode');
} catch (e) { 'ZOOM_ERR|' + e.message; }
"""


JSX_VIEW_FIT = """
try { app.runMenuItem(stringIDToTypeID('fitOnScreen')); 'FIT_OK'; }
catch (e) { 'FIT_ERR|' + e.name + ': ' + e.message; }
"""


JSX_VIEW_RULERS = """
try { app.runMenuItem(stringIDToTypeID('toggleRulers')); 'RUL_OK|toggled'; }
catch (e) { 'RUL_ERR|' + e.name + ': ' + e.message; }
"""


JSX_VIEW_UNITS = """
try {
  __SET__
  'UNITS_OK|' + String(app.preferences.rulerUnits);
} catch (e) { 'UNITS_ERR|' + e.name + ': ' + e.message; }
"""


JSX_LAYER_STYLE = YG_MOVE_GUARD + r"""
var res = '';
var d = null;
try { d = app.activeDocument; } catch (e00) { }
if (!d) { res = 'STY_ERR|no-document'; } else {
  var tgt = null;
  var asked = false;          // 调用方有没有明确指定目标
  try {
    __IDX__
  } catch (e01) { }
  try {
    __LNAME__
  } catch (e02) { }
  // 没指定才回退到当前层；指定了但找不到要报错，不能悄悄改当前层
  if (!asked) { try { tgt = d.activeLayer; } catch (e03) { tgt = null; } }
  if (!tgt) { res = 'STY_ERR|no-target'; } else {
    d.activeLayer = tgt;
    var h0 = d.historyStates.length;
    try {
      function __cid(s) { return s.length === 4 ? charIDToTypeID(s) : stringIDToTypeID(s); }
      var want = __WANT__;
      var ang = __ANGLE__;

      var ref = new ActionReference();
      ref.putProperty(charIDToTypeID('Prpr'), charIDToTypeID('Lefx'));
      ref.putEnumerated(charIDToTypeID('Lyr '), charIDToTypeID('Ordn'), charIDToTypeID('Trgt'));

      var fx = new ActionDescriptor();
      fx.putUnitDouble(charIDToTypeID('gagl'), charIDToTypeID('#Ang'), ang);

      var made = [];
      for (var i = 0; i < want.length; i++) {
        var w = want[i];
        var o = new ActionDescriptor();
        if (w.t === 'dropShadow') {
          if (w.distance !== null) { o.putUnitDouble(charIDToTypeID('Dstn'), charIDToTypeID('#Pxl'), w.distance); }
          if (w.blur !== null) { o.putUnitDouble(charIDToTypeID('blur'), charIDToTypeID('#Pxl'), w.blur); }
          if (w.intensity !== null) { o.putUnitDouble(charIDToTypeID('Intn'), charIDToTypeID('#Prc'), w.intensity); }
          fx.putObject(charIDToTypeID('DrSh'), charIDToTypeID('DrSh'), o);
          made.push('DrSh');
        } else if (w.t === 'innerShadow') {
          if (w.distance !== null) { o.putUnitDouble(charIDToTypeID('Dstn'), charIDToTypeID('#Pxl'), w.distance); }
          if (w.blur !== null) { o.putUnitDouble(charIDToTypeID('blur'), charIDToTypeID('#Pxl'), w.blur); }
          if (w.intensity !== null) { o.putUnitDouble(charIDToTypeID('Intn'), charIDToTypeID('#Prc'), w.intensity); }
          fx.putObject(charIDToTypeID('IrSh'), charIDToTypeID('IrSh'), o);
          made.push('IrSh');
        } else if (w.t === 'stroke') {
          if (w.size !== null) { o.putUnitDouble(charIDToTypeID('Sz  '), charIDToTypeID('#Pxl'), w.size); }
          fx.putObject(charIDToTypeID('FrFX'), charIDToTypeID('FrFX'), o);
          made.push('FrFX');
        } else if (w.t === 'outerGlow') {
          if (w.blur !== null) { o.putUnitDouble(charIDToTypeID('blur'), charIDToTypeID('#Pxl'), w.blur); }
          if (w.intensity !== null) { o.putUnitDouble(charIDToTypeID('Intn'), charIDToTypeID('#Prc'), w.intensity); }
          fx.putObject(charIDToTypeID('OrGl'), charIDToTypeID('OrGl'), o);
          made.push('OrGl');
        } else if (w.t === 'colorOverlay') {
          fx.putObject(charIDToTypeID('ClrO'), charIDToTypeID('ClrO'), o);
          made.push('ClrO');
        } else if (w.t === 'gradientOverlay') {
          fx.putObject(charIDToTypeID('GrFl'), charIDToTypeID('GrFl'), o);
          made.push('GrFl');
        }
      }

      var de = new ActionDescriptor();
      de.putReference(charIDToTypeID('null'), ref);
      de.putObject(charIDToTypeID('T   '), charIDToTypeID('Lefx'), fx);
      executeAction(charIDToTypeID('setd'), de, DialogModes.NO);

      var h1 = d.historyStates.length;
      var cnt = -1;
      try {
        var rq = new ActionReference();
        rq.putEnumerated(charIDToTypeID('Lyr '), charIDToTypeID('Ordn'), charIDToTypeID('Trgt'));
        cnt = executeActionGet(rq).getObjectValue(charIDToTypeID('Lefx')).count;
      } catch (e02) { cnt = -1; }
      res = 'STY_OK|' + made.join('+') + '|dHist=' + (h1 - h0) + '|last=' + d.historyStates[h1 - 1].name + '|fxCount=' + cnt;
    } catch (e) {
      res = 'STY_ERR|' + (e.number === undefined ? '?' : e.number) + '|' + e.message;
    }
  }
}
res;
"""
JSX_CHANNEL_OP = """
var d = null;
var op = '__OP__';
var res = '';
try { d = app.activeDocument; } catch (e00) { }
var nm = '__NAME__';
var idx = __IDX__;
function ygFindChannel() {
  if (nm !== '') {
    try { return d.channels.getByName(nm); } catch (e0) { }
    return null;
  }
  var i = (idx < 0) ? (d.channels.length - 1) : idx;
  if (i < 0 || i >= d.channels.length) { return null; }
  return d.channels[i];
}
var comp = null;
function ygSaveActive() {
  comp = [];
  for (var i = 0; i < d.channels.length; i++) {
    try { if (d.channels[i].kind === ChannelType.COMPONENT) { comp.push(d.channels[i]); } } catch (e1) { }
  }
  if (comp.length === 0) { comp = [d.channels[0], d.channels[1], d.channels[2]]; }
}
try {
  if (!d) {
    res = 'CHOP_ERR|no-document';
  } else if (op === 'add') {
    var c = d.channels.add();
    if (nm !== '') { c.name = nm; }
    res = 'CHOP_OK|add|' + c.name + '|ch=' + d.channels.length;
  } else if (op === 'remove') {
    var t0 = ygFindChannel();
    if (!t0) { res = 'CHOP_ERR|no-channel'; }
    else if (t0.kind === ChannelType.COMPONENT) { res = 'CHOP_ERR|component-channel'; }
    else {
      var n0 = d.channels.length, old = t0.name;
      t0.remove();
      res = 'CHOP_OK|remove|' + old + '|ch=' + n0 + '->' + d.channels.length;
    }
  } else if (op === 'store') {
    var t1 = ygFindChannel();
    if (!t1) { res = 'CHOP_ERR|no-channel'; }
    else {
      var had = true;
      try { d.selection.bounds; } catch (e2) { had = false; }
      if (!had) { res = 'CHOP_ERR|no-selection'; }
      else {
        var b = String(d.selection.bounds);
        d.selection.store(t1, SelectionType.REPLACE);
        res = 'CHOP_OK|store|' + t1.name + '|sel=' + b;
      }
    }
  } else if (op === 'load') {
    var t2 = ygFindChannel();
    if (!t2) { res = 'CHOP_ERR|no-channel'; }
    else {
      d.selection.load(t2, SelectionType.REPLACE);
      res = 'CHOP_OK|load|' + t2.name + '|sel=' + String(d.selection.bounds);
    }
  } else if (op === 'fill') {
    var t3 = ygFindChannel();
    if (!t3) { res = 'CHOP_ERR|no-channel'; }
    else if (t3.kind === ChannelType.COMPONENT) { res = 'CHOP_ERR|component-channel'; }
    else {
      ygSaveActive();
      var cov = '__COVER__';
      if (cov === 'all') {
        d.selection.selectAll();
      } else {
        var had2 = true;
        try { d.selection.bounds; } catch (e3) { had2 = false; }
        if (!had2) { res = 'CHOP_ERR|no-selection'; }
      }
      if (res === '') {
        d.activeChannels = [t3];
        var col = new SolidColor();
        col.rgb.red = __R__; col.rgb.green = __G__; col.rgb.blue = __B__;
        d.selection.fill(col);
        d.selection.deselect();
        try { d.activeChannels = comp; } catch (e4) { }
        res = 'CHOP_OK|fill|' + t3.name + '|rgb=__R__,__G__,__B__|cover=' + cov;
      }
    }
  } else if (op === 'info') {
    res = 'CHOP_OK|info|ch=' + d.channels.length;
  } else {
    res = 'CHOP_ERR|unknown-op:' + op;
  }
} catch (e) { res = 'CHOP_ERR|' + e.number + ':' + e.name + ':' + String(e.message).split(String.fromCharCode(10))[0]; }
try { if (comp !== null && d) { d.activeChannels = comp; } } catch (e9) { }
res;
"""

JSX_CHANNEL_LIST = """
var d = null;
try { d = app.activeDocument; } catch (e0) { }
var res = '';
if (!d) {
  res = 'CH_ERR|no-document';
} else {
  var out = [];
  // 组件通道（RGB 的 红/绿/蓝）读 kind/opacity 会报「操作对于类型组件的通道无效」，
  // 所以每个字段都单独 try，读到什么算什么。
  for (var i = 0; i < d.channels.length; i++) {
    var c = d.channels[i];
    var nm = ''; try { nm = c.name; } catch (e1) { nm = '#' + i; }
    var vis = ''; try { vis = c.visible; } catch (e2) { vis = '?'; }
    var kind = ''; try { kind = String(c.kind); } catch (e3) { kind = 'component'; }
    var op = ''; try { op = c.opacity; } catch (e4) { op = '?'; }
    out.push(i + ':' + nm + '|vis=' + vis + '|kind=' + kind + '|op=' + op);
  }
  res = 'CH_OK|' + d.channels.length + '|' + out.join(' ;; ');
}
res;
"""

JSX_PATH_LIST = """
var d = app.activeDocument;
var res = '';
try {
  var out = [];
  for (var i = 0; i < d.pathItems.length; i++) {
    var p = d.pathItems[i];
    var nm = '?', kd = '?', np = -1, cl = '?';
    try { nm = p.name; } catch (e1) { }
    try { kd = String(p.kind); } catch (e2) { }
    try { np = p.subPathItems.length; } catch (e3) { }
    try { cl = (np > 0) ? String(p.subPathItems[0].closed) : '-'; } catch (e4) { }
    var tot = 0;
    try {
      for (var s = 0; s < p.subPathItems.length; s++) { tot += p.subPathItems[s].pathPoints.length; }
    } catch (e5) { tot = -1; }
    out.push(i + ':' + nm + '|kind=' + kd + '|subPaths=' + np + '|points=' + tot + '|closed=' + cl);
  }
  res = 'PATH_OK|' + d.pathItems.length + '|' + out.join(' ;; ');
} catch (e) { res = 'PATH_ERR|' + e.name + ': ' + e.message; }
res;
"""

_ANCHOR_MAP = {
    "topleft": "AnchorPosition.TOPLEFT", "top": "AnchorPosition.TOPCENTER",
    "topcenter": "AnchorPosition.TOPCENTER", "topright": "AnchorPosition.TOPRIGHT",
    "left": "AnchorPosition.MIDDLELEFT", "center": "AnchorPosition.MIDDLECENTER",
    "middle": "AnchorPosition.MIDDLECENTER", "middlecenter": "AnchorPosition.MIDDLECENTER",
    "right": "AnchorPosition.MIDDLERIGHT", "bottomleft": "AnchorPosition.BOTTOMLEFT",
    "bottom": "AnchorPosition.BOTTOMCENTER", "bottomcenter": "AnchorPosition.BOTTOMCENTER",
    "bottomright": "AnchorPosition.BOTTOMRIGHT",
}


def _anchor(name):
    return _ANCHOR_MAP.get(str(name or "center").lower().replace("_", "").replace("-", ""),
                            "AnchorPosition.MIDDLECENTER")


def m_transform(params):
    """图层数值变换：缩放（百分比）/ 旋转（度）/ 位移（像素），锚点可选。

    本构建没有 DOM 的 transform() / skew() / flip()（typeof 全是 undefined），
    但 resize(wPct, hPct, anchor) 与 rotate(deg, anchor) 都是好用的函数，
    配合 translate 能覆盖绝大多数几何变换。实测 2026-11-14：
      resize(150, 100)                  -> 宽 150%、高不变，锚点默认画布中心
      resize(50, 50, MIDDLECENTER)      -> 等比缩一半
      rotate(30) / rotate(90, TOPLEFT)  -> 都能转
      文字层 rotate(15)                 -> 也能转
      resize(-100, 100)                 -> 静默无效（bounds 不变），所以缩放必须 > 0
      空白层 resize                     -> 弹「命令"变换"当前不可用」模态框并卡死 PS
                                          （已有 ygCanMove 前置守卫拦掉）
    参数：
      index / name      定位图层（都不给用活动层）
      scale             等比百分比（100=不变）
      scale_x / scale_y 单独轴百分比，可混用（缺的一轴补 100）
      lock_ratio=true   给了 scale_x 时让 scale_y 跟随
      rotate            角度（正=顺时针）
      anchor            锚点，默认 center（topleft/top/topright/left/center/
                        right/bottomleft/bottom/bottomright）
      dx / dy           位移像素（最后一步做）
    """
    idx = int(params.get("index", params.get("i", -1)) or -1)
    lname = str(params.get("name") or params.get("layer") or "")
    anchor = _anchor(params.get("anchor"))
    try:
        rot = float(params.get("rotate") or 0)
        dx = float(params.get("dx") or 0)
        dy = float(params.get("dy") or 0)
    except (TypeError, ValueError):
        raise ValueError("rotate / dx / dy 必须是数字")

    sc = params.get("scale")
    sx = params.get("scale_x", params.get("scalex"))
    sy = params.get("scale_y", params.get("scaley"))
    lock = bool(params.get("lock_ratio"))
    if sc is not None:
        base = float(sc)
        sx = base if sx is None else float(sx)
        sy = base if sy is None else float(sy)
    elif sx is None and sy is None:
        sx = sy = 100.0
    elif sx is None:
        sx, sy = 100.0, float(sy)
    else:
        sx = float(sx)
        sy = sx if (sy is None and lock) else (100.0 if sy is None else float(sy))
    sx, sy = float(sx), float(sy)
    if sx <= 0 or sy <= 0:
        raise ValueError(
            "scale 必须是正数百分比（100=原尺寸）。本构建 resize(-100,100) 与 0 都静默无效，"
            "所以要先自己算好目标百分比。要翻转请按目标尺寸重画，或先翻转画布再贴。"
        )

    jsx = JSX_LAYER_XFORM
    for key, val in (("__ANCHOR__", anchor), ("__SX__", repr(sx)), ("__SY__", repr(sy)),
                     ("__ROT__", repr(rot)), ("__DX__", repr(dx)), ("__DY__", repr(dy)),
                     ("__IDX__", str(idx)),
                     ("__LNAME__", json.dumps(lname, ensure_ascii=False)[1:-1])):
        jsx = jsx.replace(key, val)

    r = run_jsx(jsx, 120)
    if r["rc"] != 0:
        raise RuntimeError(r["err"] or "transform 失败")
    out = (r.get("out") or "").strip()
    if "XFORM_BLOCKED" in out:
        reason = out.split("|", 1)[1] if "|" in out else out
        return {"ok": False, "blocked": True, "reason": reason, "out": out, "ms": r["ms"],
                "hint": "这个层动不了，不是参数问题：背景层会自动解锁，锁定层与空白层需要先在 PS 里处理"}
    if "XFORM_ERR" in out:
        raise ValueError(out)
    if "XFORM_OK" not in out:
        raise RuntimeError("transform 没有回预期标记：%s" % (out[:300] or "<空>"))

    applied = []
    if sx != 100 or sy != 100:
        applied.append("scale")
    if rot != 0:
        applied.append("rotate")
    if dx != 0 or dy != 0:
        applied.append("translate")
    return {"ok": True, "out": out, "ms": r["ms"], "via": r.get("via"),
            "applied": applied or ["noop"], "anchor": anchor,
            "scale": [sx, sy], "rotate": rot, "translate": [dx, dy],
            "note": "本构建没有 DOM transform()/skew()/flip()，这里是 resize+rotate+translate 的组合；"
                    "缩放百分比必须 > 0，负数与 0 都静默无效"}

def m_color_set(params):
    """设置前景色/背景色。参数：target=foreground|background、rgb=[r,g,b] 或 hex='#RRGGBB'。"""
    rgb = params.get("rgb")
    hexv = params.get("hex")
    # 兼容散列写法 {r,g,b}（文档示例用过这种，直接报 -32602 太生硬）
    if not rgb and not hexv and ("r" in params or "g" in params or "b" in params):
        rgb = [int(params.get("r", 0)), int(params.get("g", 0)), int(params.get("b", 0))]
    if hexv and not rgb:
        h = str(hexv).lstrip("#")
        rgb = [int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)]
    if not rgb:
        raise ValueError("需要 rgb=[r,g,b] 或 hex='#RRGGBB'")
    rgb = [max(0, min(255, int(x))) for x in rgb]
    jsx = (JSX_COLOR_SET.replace("__RGB__", "[%d,%d,%d]" % tuple(rgb))
           .replace("__TARGET__", "background" if str(params.get("target") or "").lower() == "background" else "foreground"))
    r = run_jsx(jsx, 60)
    if r["rc"] != 0:
        raise RuntimeError(r["err"] or "color.set 失败")
    out = (r.get("out") or "").strip()
    if "COLOR_ERR" in out:
        raise ValueError(out)
    return {"ok": True, "out": out, "ms": r["ms"], "via": r.get("via")}


def m_layer_lock(params):
    """锁定 / 解锁图层（四个锁分别控制）。

    2026-11-18 翻案：DOM 属性赋值在这个构建里完全可用，之前判「全封」是因为
    写的是 executeAction(setd + LckA)，那条路的确不通。换成直接给属性赋值后：
      l.allLocked = true               -> all/pos/px/tr 四个一起变 true
      l.positionLocked = true          -> 只 pos
      l.pixelsLocked = true            -> px 且 tr（PS 的连带行为，不是 bug）
      l.transparentPixelsLocked = true -> 只 tr
    每次 1.7~3.0 秒，零弹框。

    参数：
      index / name   定位图层（都不给用活动层）
      on             true=锁 false=解锁。只给 on 时等于同时设 all
      all / position / transparent / pixels
                     分别控制四个锁；给了就按给的值来，不给就不动

    注意 allLocked=true 会连带把另外三个也设成 true，这是 PS 的行为，
    回读串里能看得很清楚（`all=true,pos=true,px=true,tr=true`）。
    """
    idx = int(params.get("index", params.get("i", -1)) or -1)
    lname = str(params.get("name") or params.get("layer") or "")
    keys = ("all", "position", "transparent", "pixels")
    if any(k in params for k in keys):
        vals = {k: (bool(params.get(k)) if k in params else None) for k in keys}
    else:
        on = bool(params.get("on", True))
        vals = {"all": on, "position": None, "transparent": None, "pixels": None}

    def _lit(v):
        return "null" if v is None else ("true" if v else "false")

    jsx = JSX_LAYER_LOCK
    for key, val in (
        ("__LNAME__", json.dumps(lname, ensure_ascii=False)[1:-1]),
        ("__IDX__", str(idx)),
        ("__ALL__", _lit(vals.get("all"))),
        ("__POS__", _lit(vals.get("position"))),
        ("__TRANS__", _lit(vals.get("transparent"))),
        ("__PX__", _lit(vals.get("pixels"))),
    ):
        jsx = jsx.replace(key, val)

    r = run_jsx(jsx, 60)
    if r["rc"] != 0:
        raise RuntimeError(r["err"] or "lock 失败")
    out = (r.get("out") or "").strip()
    if "LOCK_BG" in out:
        nm = out.split("|", 1)[1] if "|" in out else ""
        raise ValueError(
            "图层 %r 是背景层，加锁会弹「命令\"设置\"当前不可用。」并把 PS 卡死，已拦下。"
            "替代：① 先 layer.move {name: %r, mode: \"by\", dx: 0, dy: 0} 把它变成普通层（会自动解锁背景属性）；"
            "② 或 layer.set {name: %r, is_background: false}；③ 或者干脆不锁，用 layer.group 归到单独一组靠命名避免误改。"
            % (nm, nm, nm))
    if "LOCK_ERR" in out:
        body = out.split("|", 1)[1] if "|" in out else out
        if body.startswith("no-layer"):
            raise ValueError("找不到目标图层：index=%s name=%r" % (idx, lname))
        raise RuntimeError("lock 失败：%s" % body)
    if "LOCK_DEAD" in out:
        parts = out.split("|")
        return {"ok": False, "out": out, "ms": r["ms"], "applied": parts[2] if len(parts) > 2 else "",
                "reason": "设了但回读没变，这次锁定被吃了", "state": parts[3] if len(parts) > 3 else ""}
    if "LOCK_OK" not in out:
        raise RuntimeError("lock 命令没被 PS 接受：out=%r rc=%r err=%r via=%r"
                           % (out[:120], r.get("rc"), str(r.get("err"))[:120], r.get("via")))

    parts = out.split("|")
    ret = {"ok": True, "layer": parts[1] if len(parts) > 1 else "",
           "applied": (parts[2] or "").split(",") if len(parts) > 2 else [],
           "transition": parts[3] if len(parts) > 3 else "", "out": out, "ms": r["ms"]}
    state = {}
    for seg in (parts[3] if len(parts) > 3 else "").split(" -> ")[-1].split(","):
        if "=" in seg:
            k, v = seg.split("=", 1)
            state[k.strip()] = (v.strip() == "true")
    ret["state"] = state
    return ret


def m_layer_clip(params):
    """剪贴蒙版：op=on 创建 / op=off 释放 / op=read 只读状态。

    实测（2026-11-18）：
      executeAction(GrpE)  -> dHist=1  last=创建剪贴蒙版  grouped true
      executeAction(ungr)  -> dHist=1  last=释放剪贴蒙版  grouped false
    DOM 的 layer.grouped 本来就能直接赋值，这里做成 op 形式是为了跟 layer.set 统一。

    参数：
      index / name   定位图层（都不给用活动层）
      op             on / off / read，默认 on
    """
    idx = int(params.get("index", params.get("i", -1)) or -1)
    lname = str(params.get("name") or params.get("layer") or "")
    op = str(params.get("op") or params.get("action") or "on").strip().lower()
    if op in ("1", "true", "yes", "create"):
        op = "on"
    if op in ("0", "false", "no", "release"):
        op = "off"
    if op not in ("on", "off", "read"):
        raise ValueError("op 只能是 on / off / read，收到：%s" % op if op != "read" else "")
    if op == "read":
        r = run_jsx(
            "(function(){var d=app.activeDocument; var lname=%s; var idx=%d; var t=null; "
            "if(lname!==''){for(var i=0;i<d.layers.length;i++){if(String(d.layers[i].name)===lname){t=d.layers[i];break;}}}"
            "else if(idx>=0){try{t=d.layers[idx];}catch(e){t=null;}}else{t=d.activeLayer;}"
            "if(!t){return 'CLIP_ERR|no-layer';}"
            "return 'CLIP_READ|'+t.name+'|grouped='+t.grouped+'|index='+t.itemIndex;})()"
            % (json.dumps(lname, ensure_ascii=False), idx), 30)
        out = (r.get("out") or "").strip()
        if "CLIP_ERR" in out:
            raise ValueError("找不到目标图层：index=%s name=%r" % (idx, lname))
        seg = dict(x.split("=", 1) for x in out.split("|")[2:] if "=" in x)
        return {"ok": True, "layer": out.split("|")[1], "grouped": seg.get("grouped") == "true",
                "index": int(seg.get("index", -1)), "out": out, "ms": r["ms"]}

    jsx = JSX_LAYER_CLIP
    for key, val in (
        ("__LNAME__", json.dumps(lname, ensure_ascii=False)[1:-1]),
        ("__IDX__", str(idx)),
        ("__OP__", op),
    ):
        jsx = jsx.replace(key, val)

    r = run_jsx(jsx, 60)
    if r["rc"] != 0:
        raise RuntimeError(r["err"] or "clip 失败")
    out = (r.get("out") or "").strip()
    if "CLIP_ERR" in out:
        body = out.split("|", 1)[1] if "|" in out else out
        if body.startswith("no-layer"):
            raise ValueError("找不到目标图层：index=%s name=%r" % (idx, lname))
        if body.startswith("bg-layer:"):
            raise ValueError("背景层做不了剪贴蒙版：%s。先把它变成普通层（layer.set is_background=false）。"
                             % body[len("bg-layer:"):])
        raise RuntimeError("clip 失败：%s" % body)
    if "CLIP_DEAD" in out:
        return {"ok": False, "out": out, "ms": r["ms"],
                "reason": "命令回了成功但 grouped 没变 —— 这个层做不了剪贴蒙版（下面没有可依附的层？）"}
    if "CLIP_OK" not in out:
        raise RuntimeError("clip 命令没被 PS 接受：out=%r rc=%r err=%r via=%r"
                           % (out[:120], r.get("rc"), str(r.get("err"))[:120], r.get("via")))
    parts = out.split("|")
    return {"ok": True, "op": parts[1], "layer": parts[2],
            "transition": parts[3], "d_hist": int(parts[4].split("=", 1)[1]) if len(parts) > 4 else 0,
            "out": out, "ms": r["ms"]}


def m_layer_style_export(params):
    """把某个图层的图层样式导出成 .asl 文件（真能用的两个样式命令之一）。

    实测（2026-11-18，PS 28.0.0.20）：
      saveStyleFile + null=layerRef + T=path  -> OK，文件真写出来，331~335 字节
      导出的 .asl 头是 00 02 38 42 53 4c（8BSL），里面是 ActionDescriptor 二进制流
      图层没有样式时也能导出（得到一个空样式文件），不会报错

    注意：本构建里 applyStyleFile（应用样式文件）是空壳，十二种参数组合全报
    「命令<未知的>当前不可用」，所以导出的 .asl 目前只能给人用，程序贴不回去。

    参数：index / name（都不给用活动层）、path（必填，.asl 落盘路径）
    """
    lname = str(params.get("name") or params.get("layer") or "")
    idx = int(params.get("index", params.get("i", -1)) or -1)
    path = str(params.get("path") or params.get("to") or "")
    if not path:
        raise ValueError("需要 path（.asl 落盘路径，例如 S:/PS-Scratch/xxx.asl）")
    path = path.replace("\\", "/")
    if not path.lower().endswith(".asl"):
        path += ".asl"
    jsx = (JSX_LAYER_STYLE_EXPORT
           .replace("__TO__", path)
           .replace("__IDX__", str(idx))
           .replace("__LNAME__", json.dumps(lname, ensure_ascii=False)[1:-1]))
    r = run_jsx(jsx, 90)
    if r["rc"] != 0:
        raise RuntimeError(r["err"] or "style.export 失败")
    out = (r.get("out") or "").strip()
    if "STY_ERR" in out:
        raise RuntimeError("style.export 失败：" + out.split("|", 1)[-1])
    if "STY_EXP_OK" not in out:
        raise RuntimeError("style.export 没有回预期标记：%s" % (out[:200] or "<空>"))
    seg = out.split("|")
    return {"ok": True, "path": path, "bytes": int(seg[1] or -1),
            "out": out, "ms": r["ms"], "via": r.get("via"),
            "note": "导出的 .asl 是本构建唯一能拿到的样式序列化结果；"
                    "applyStyleFile 是空壳，程序贴不回去，只能人手工在样式面板里用"}

def m_layer_style_clear(params):
    """清除某个图层的图层样式（真能用的两个样式命令之一）。

    实测（2026-11-18，PS 28.0.0.20）：clearStyle + null=layerRef -> dHist=1，历史栈记「清除样式」。
    图层本来没有样式时也会记一步（PS 的行为），不是 bug。

    参数：index / name（都不给用活动层）
    """
    lname = str(params.get("name") or params.get("layer") or "")
    idx = int(params.get("index", params.get("i", -1)) or -1)
    jsx = (JSX_LAYER_STYLE_CLEAR
           .replace("__IDX__", str(idx))
           .replace("__LNAME__", json.dumps(lname, ensure_ascii=False)[1:-1]))
    r = run_jsx(jsx, 60)
    if r["rc"] != 0:
        raise RuntimeError(r["err"] or "style.clear 失败")
    out = (r.get("out") or "").strip()
    if "STY_ERR" in out:
        raise RuntimeError("style.clear 失败：" + out.split("|", 1)[-1])
    if "STY_CLR_OK" not in out:
        raise RuntimeError("style.clear 没有回预期标记：%s" % (out[:200] or "<空>"))
    seg = out.split("|")
    return {"ok": True, "out": out, "ms": r["ms"], "via": r.get("via"),
            "history_steps": int((seg[1] or "0").replace("dHist=", "") or 0),
            "note": "只能清，不能加。加样式（setd + Lefx）在本构建报非法参数，"
                    "应用样式文件（applyStyleFile）是空壳"}

def m_layer_style(params):
    """给图层加样式（投影 / 内阴影 / 描边 / 外发光 / 颜色叠加 / 渐变叠加）。

    走 ActionManager 的 setd + Lefx。结构是从 Presets\\Actions\\Frames.atn 里
    逐字节解出来的（@0x3633），三个要点缺一不可：

      1. null 引用两层：先 putProperty(Prpr, Lefx)，再 putEnumerated(Lyr, Ordn, Trgt)
      2. T 的类是 Lefx，不是 null / Lyr / Lfx
      3. Lefx 里只放 gagl + 效果对象；不要塞 Scl 或 dropShadowMulti

    参数：
      index / name  目标图层，不给就用当前层
      angle         全局光角度，默认 120
      effects       数组，每项：
                      {"type":"dropShadow",      "distance":px, "blur":px, "intensity":prc}
                      {"type":"innerShadow",     "distance":px, "blur":px, "intensity":prc}
                      {"type":"stroke",          "size":px}
                      {"type":"outerGlow",       "blur":px, "intensity":prc}
                      {"type":"colorOverlay"}
                      {"type":"gradientOverlay"}

    实测（2026-11-18）：dropShadow 16/15/1.0 -> STY_OK|dHist=1|last=图层样式；
    叠加 innerShadow 与 stroke 后导出的 .asl 从 331 B 涨到 1863 B。
    旧写法「T 用 dropShadowMulti + Scl」在 PS 28.0 上一律 1220 非法参数，别再试。
    """
    idx = params.get("index")
    nm = params.get("name")
    if idx is None and not nm:
        raise ValueError("layer.style 需要 index 或 name（不给就用当前层也可，但显式写更好）")

    eff = params.get("effects")
    if eff is None:
        eff = []
    if not isinstance(eff, (list, tuple)):
        raise ValueError("effects 必须是数组，例如 "
                         "[{\"type\":\"dropShadow\",\"distance\":16,\"blur\":15,\"intensity\":1.0}]")
    if not eff:
        raise ValueError("effects 是空的，没有可加的东西")

    ALLOWED = ("dropShadow", "innerShadow", "stroke", "outerGlow",
               "colorOverlay", "gradientOverlay")
    want = []
    for i, e in enumerate(eff):
        if not isinstance(e, dict):
            raise ValueError("effects[%d] 必须是对象" % i)
        t = str(e.get("type") or e.get("kind") or "").strip()
        if t not in ALLOWED:
            raise ValueError("effects[%d] 的 type 不认识：%r（可用：%s）"
                             % (i, t, " / ".join(ALLOWED)))

        def num(k, default=None):
            v = e.get(k)
            if v is None:
                return default
            try:
                return float(v)
            except (TypeError, ValueError):
                raise ValueError("effects[%d].%s 不是数字：%r" % (i, k, v))

        d = {"t": t,
             "distance": num("distance", 5 if t in ("dropShadow", "innerShadow") else None),
             "blur": num("blur", 5 if t in ("dropShadow", "innerShadow", "outerGlow") else None),
             "intensity": num("intensity", 1.0 if t in ("dropShadow", "innerShadow", "outerGlow") else None),
             "size": num("size", 3 if t == "stroke" else None)}
        want.append(d)

    ang = params.get("angle")
    try:
        ang = float(120 if ang is None else ang)
    except (TypeError, ValueError):
        raise ValueError("angle 不是数字：%r" % (params.get("angle"),))

    js = JSX_LAYER_STYLE
    js = js.replace("__WANT__", json.dumps(want))
    js = js.replace("__ANGLE__", repr(ang))
    # 注意：这里生成的代码会被包在 try{} 里，所以判断逻辑必须全部写在语句里，
    # 不能靠 "设完再判" —— 同一行里语句是按顺序执行的，但一旦前面某句抛异常，
    # 后面的 asked 赋值就白写了。所以先设 asked，再在 try 里找层。
    js = js.replace("__IDX__", "" if idx is None else
                    "asked = true; if (tgt === null) { tgt = d.artLayers[%d]; }" % int(idx))
    js = js.replace("__LNAME__", "" if not nm else
                    "asked = true; if (tgt === null) { tgt = d.artLayers.getByName(%s); }"
                    % json.dumps(str(nm)))

    r = run_jsx(js, timeout=float(params.get("timeout") or 90))
    out = (r.get("out") or "").strip()
    if out.startswith("STY_OK"):
        seg = out.split("|")
        return {"ok": True, "out": out, "effects": seg[1] if len(seg) > 1 else "",
                "history_steps": int(seg[2].split("=")[1]) if len(seg) > 2 and "=" in seg[2] else None,
                "ms": r.get("ms"), "via": r.get("via"),
                "note": "透明像素层才会显示投影；背景层要先 layer.move {unbg} 或 layer.set {is_background:false}"}
    if out.startswith("STY_ERR"):
        seg = out.split("|")
        why = seg[2] if len(seg) > 2 else out
        hints = {
            "no-document": "没有打开的文档，先 doc.new 建一个",
            "no-target": "找不到目标图层，检查 index / name",
        }
        raise ValueError("layer.style 失败：%s%s" % (why, ("。" + hints.get(seg[1], "")) if seg[1] in hints else ""))
    raise RuntimeError("layer.style 返回没认出来：%r" % out[:200])

def m_view_rulers(params):
    """显示/隐藏标尺，带回读校验。

    2026-11-18 两次修：
      ① 原来走 app.runMenuItem('toggleRulers')，那在本构建是空壳 —— 一调弹
        「菜单项目当前不可用」并把 ExtendScript 堵死几十秒。
      ② 换快捷键 Ctrl+R（id 1002）之后仍然「看不出变化」，原因是
         标签页可见性压根没被读过；现在从 ActionManager 读 rulersVisibility。
    """
    op = str(params.get("op") or params.get("action") or "toggle").lower()
    if op not in ("on", "off", "toggle", "show", "hide"):
        raise ValueError("op 只能是 on / off / toggle")

    before = _view_state()
    was = before.get("rulers")
    wanted = {"on": True, "show": True, "off": False, "hide": False}.get(op)

    # 已经是目标态就别发键：Ctrl+R 是 toggle，发一次就翻过去，
    # 再补发一次又翻回来，读数跟不上就成了「on 之后是 False」。2026-11-18 修。
    if wanted is not None and was is not None and was == wanted:
        return {"ok": True, "op": op, "rulers_before": was, "rulers_after": was,
                "shortcut": None, "name": None, "ms": 0, "via": None,
                "extra": {"skipped": "已经是目标态，没发键（Ctrl+R 是 toggle）"},
                "note": "标尺状态从 ActionManager 的 rulersVisibility 回读"}

    r = m_shortcut_send({"id": 1002, "wait": params.get("wait", 0.9),
                         "front": params.get("front", True),
                         "timeout": params.get("timeout", 60)})
    after = _view_state()

    now = after.get("rulers")
    ok = True
    extra = {}
    if wanted is not None and now is not None and now != wanted:
        # 状态没到位就再补一次（toggle 型快捷键只切一次，原本就是目标态时不该再切）
        r2 = m_shortcut_send({"id": 1002, "wait": params.get("wait", 0.9),
                              "front": params.get("front", True),
                              "timeout": params.get("timeout", 60)})
        after = _view_state()
        now = after.get("rulers")
        extra = {"corrected": True, "second_ms": r2.get("ms")}
        ok = now == wanted

    return {"ok": ok, "op": op, "rulers_before": was, "rulers_after": now,
            "shortcut": r.get("shortcut"), "name": r.get("name"),
            "ms": r.get("ms"), "via": r.get("via"), "extra": extra or None,
            "note": ("标尺状态从 ActionManager 的 rulersVisibility 回读，"
                     "不再是「发完就算」")}


def m_view_fit(params):
    """适应屏幕，带前后比例对比。

    同 m_view_rulers：原来走 runMenuItem('fitOnScreen') 会被空壳卡死，
    改用 .kys 的 Ctrl+0（id 1192）。实测 zoom 1 -> 3.18。
    """
    before = _view_state()
    r = m_shortcut_send({"id": 1192, "wait": params.get("wait", 0.9),
                         "front": params.get("front", True),
                         "timeout": params.get("timeout", 60)})
    after = _view_state()
    return {"ok": True, "shortcut": r.get("shortcut"), "name": r.get("name"),
            "ms": r.get("ms"), "via": r.get("via"),
            "zoom_before": before.get("zoom"), "zoom_after": after.get("zoom"),
            "changed": before.get("zoom") != after.get("zoom"),
            "note": "走的快捷键通道（Ctrl+0），不动光标；zoom 由 ActionManager 回读"}


def m_view_units(params):
    """读/写标尺单位。units: px/cm/mm/in/pt/pc/pica。"""
    U = {"px": "Units.PIXELS", "cm": "Units.CM", "mm": "Units.MM",
         "in": "Units.INCHES", "pt": "Units.POINTS", "pc": "Units.PICAS",
         "pica": "Units.PICAS"}
    want = (params.get("units") or params.get("unit") or "").lower()
    if want:
        if want not in U:
            raise ValueError("units 只能是 %s" % ", ".join(sorted(U)))
        sets = "app.preferences.rulerUnits = %s;" % U[want]
    else:
        sets = ""
    src = JSX_VIEW_UNITS.replace("__SET__", sets)
    r = run_jsx(src, timeout=params.get("timeout", 30))
    txt = r.get("out") or ""
    if "UNITS_OK" not in txt:
        raise RuntimeError("标尺单位操作失败：%s" % (txt or r.get("err") or "无输出"))
    now = txt.split("|", 1)[1] if "|" in txt else ""
    # 本构建对 rulerUnits 是「静默无效」型：写不进去也不报错，必须回读校验
    if want and now != U[want]:
        raise RuntimeError("标尺单位没生效：想设 %s，读回 %s（本构建会静默忽略，别信返回值）" % (U[want], now))
    return {"ok": True, "units": now, "set": want or None, "via": r.get("via")}


def m_view_guides(params):
    """参考线：action=list/add/clear。add 需要 direction(h/v) 与 position(px)。

    direction 是正名，orientation 是兼容别名（同一个参数，别同时传两个不同的值）。
    只认 h/v/horizontal/vertical（也接受 横/竖、x/y），别的一律报错，不会悄悄按横线加。
    返回里 param_used 说明这次吃的是哪个名字（direction / orientation / default）。
    """
    act = (params.get("action") or "list").lower()
    if act == "list":
        r = run_jsx(JSX_VIEW_GUIDES_LIST, timeout=params.get("timeout", 30))
        txt = r.get("out") or ""
        if "GUIDES_OK" not in txt:
            raise RuntimeError("列参考线失败：%s" % (txt or r.get("err") or "无输出"))
        parts = txt.split("|")
        n = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        items = [x for x in (parts[2].split(" ;; ") if len(parts) > 2 else []) if x]
        return {"ok": True, "count": n, "guides": items, "via": r.get("via")}
    if act == "clear":
        r = run_jsx(JSX_VIEW_GUIDES_CLEAR, timeout=params.get("timeout", 30))
        txt = r.get("out") or ""
        if "GCLEAR_OK" not in txt:
            raise RuntimeError("清参考线失败：%s" % (txt or r.get("err") or "无输出"))
        return {"ok": True, "count": int(txt.split("|")[1]), "via": r.get("via")}
    if act == "add":
        pos = params.get("position")
        if pos is None:
            pos = params.get("pos")
        if pos is None:
            raise ValueError("add 需要 position（像素，也接受 pos）")
        # 方向入参：direction 是正名，orientation 是兼容别名。都不传才默认横线。
        raw_dir = params.get("direction")
        raw_ori = params.get("orientation")
        if raw_dir is not None and raw_ori is not None:
            if str(raw_dir).strip().lower() != str(raw_ori).strip().lower():
                raise ValueError(
                    "direction 与 orientation 同时给了且不一致（direction=%r，orientation=%r）。"
                    "两个名字都认，是同一个参数，只传一个就行。" % (raw_dir, raw_ori))
        src_param = "direction"
        if raw_dir is None:
            if raw_ori is not None:
                raw_dir = raw_ori
                src_param = "orientation"
            else:
                raw_dir = "h"
                src_param = "default"
        d0 = str(raw_dir).strip().lower()
        # Direction 枚举只有 HORIZONTAL / VERTICAL 两个值
        # 竖线（按 x 定位）= VERTICAL，横线（按 y 定位）= HORIZONTAL
        if d0 in ("v", "x", "vertical", "竖", "竖线"):
            d = "VERTICAL"
        elif d0 in ("h", "y", "horizontal", "横", "横线"):
            d = "HORIZONTAL"
        else:
            raise ValueError(
                "direction 只认 h / v / horizontal / vertical（也接受 横 / 竖、x / y），"
                "收到的是 %r。不会悄悄按横线处理。" % (raw_dir,))
        unit = params.get("unit") or "px"
        src = (JSX_VIEW_GUIDES_ADD
               .replace("__DIR__", str(d))
               .replace("__POS__", str(float(pos)))
               .replace("__UNIT__", "%r" % unit))
        r = run_jsx(src, timeout=params.get("timeout", 30))
        txt = r.get("out") or ""
        if "GADD_OK" not in txt:
            raise RuntimeError("加参考线失败：%s" % (txt or r.get("err") or "无输出"))
        return {"ok": True, "count": int(txt.split("|")[1]), "direction": d,
                "orientation": "v" if d == "VERTICAL" else "h",
                "param_used": src_param, "input": str(raw_dir),
                "position": float(pos), "via": r.get("via")}
    raise ValueError("action 只能是 list / add / clear")


def m_edit_fade(params):
    """渐隐。本构建的 Fade 事件被封（带不带 Opct 都报「命令"渐隐"当前不可用」）。"""
    raise ValueError(
        "edit.fade 在本构建不可用：executeAction('Fade') 无论带不带 Opct 都报"
        "「命令\"渐隐\"当前不可用。」，ActionManager 的 setd 也报「命令\"设置\"当前不可用」。"
        "替代：①用 layer.set 改 opacity ②用 layer.adjust 建调整层做可回溯的强度控制"
        "③按 Ctrl+Z 回退（history 方法）"
    )


def m_channel_list(params):
    """列出文档通道：名称/可见/类型/不透明度。"""
    r = run_jsx(JSX_CHANNEL_LIST, 60)
    if r["rc"] != 0:
        raise RuntimeError(r["err"] or "channel.list 失败")
    out = (r.get("out") or "").strip()
    if "CH_ERR" in out:
        raise ValueError(out)
    return {"ok": True, "out": out, "ms": r["ms"], "via": r.get("via")}


def m_path_list(params):
    """列出文档路径：名称/类型/锚点数/是否闭合。"""
    r = run_jsx(JSX_PATH_LIST, 60)
    if r["rc"] != 0:
        raise RuntimeError(r["err"] or "path.list 失败")
    out = (r.get("out") or "").strip()
    if "PATH_ERR" in out:
        raise ValueError(out)
    return {"ok": True, "out": out, "ms": r["ms"], "via": r.get("via")}


def m_layer_distribute(params):
    """按轴均匀分布图层（至少 3 个）。

    参数：axis=x|y（默认 y）、indexes（顶层序号列表，不给就取全部）。
    跳过不能移动的层（锁定 / 空白），并在返回里列出 skipped。
    2026-11-15 翻案：translate 本身可用，之前判它被封是误判。
    """
    axis = str(params.get("axis") or "y").lower()
    if axis not in ("x", "y"):
        raise ValueError("axis 只能是 x 或 y")
    idxs = params.get("indexes")
    if idxs:
        idx_js = "[%s]" % ",".join(str(int(i)) for i in idxs)
    else:
        idx_js = "null"
    jsx = JSX_LAYER_DISTRIBUTE.replace("__AXIS__", axis).replace("__IDXS__", idx_js)
    r = run_jsx(jsx, timeout=180)
    out = (r.get("out") or "").strip()
    if "LDIST_OK" in out:
        return {"ok": True, "out": out, "ms": r.get("ms"), "via": r.get("via")}
    return {"ok": False, "reason": out or r.get("err") or "分布失败", "ms": r.get("ms")}


def m_history(params):
    act = str(params.get("action") or "undo").lower()
    if act not in ("undo", "redo", "back"):
        raise ValueError("action 只能是 undo / redo / back")
    r = run_jsx(JSX_HISTORY.replace("__ACT__", act), 120)
    out = (r.get("out") or "")
    return {"ok": r["rc"] == 0, "out": out[-200:], "err": (r.get("err") or "")[-300:],
            "ms": r["ms"], "via": r.get("via")}


LAUNCHER = ""  # 旧版便携 PS 的启动器已移除，用 resolve_ps_exe()


def m_app_launch(params):
    """启动 Photoshop（绿色版启动器，继承本进程的高完整性，不弹 UAC）。"""
    wait = int(params.get("wait") or 90)
    if _ps_running():
        return {"ok": True, "already": True, "note": "Photoshop 已在运行"}
    if not os.path.isfile(LAUNCHER):
        raise ValueError("启动器不存在: %s" % LAUNCHER)
    subprocess.Popen([LAUNCHER], cwd=os.path.dirname(LAUNCHER), close_fds=True)
    t0 = time.time()
    seen = False
    while time.time() - t0 < wait:
        time.sleep(2)
        if not seen and _ps_running():
            seen = True
        if seen and _com_ready():
            return {"ok": True, "started": True, "sec": round(time.time() - t0, 1)}
    if seen:
        return {"ok": False, "started": True, "note": "Photoshop.exe 已起来但 %ds 内 COM 仍未响应" % wait}
    return {"ok": False, "started": False, "note": "启动器已拉起但 %ds 内未见 Photoshop.exe" % wait}


def _com_ready():
    """CLSID 直连 + InvokeMember('DoJavaScript') 探测，不依赖任何外部脚本与类型库。"""
    probe = ("$c='{2682BB05-0A88-430F-8614-EE4E60E6D916}';"
             "try{$t=[Type]::GetTypeFromCLSID([Guid]$c);$o=[Activator]::CreateInstance($t);"
             "$o.GetType().InvokeMember('DoJavaScript','InvokeMethod',$null,$o,@('1'))|Out-Null;exit 0}"
             "catch{exit 1}")
    try:
        r = subprocess.run([_ps_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", probe],
                           capture_output=True, timeout=45)
        return r.returncode == 0
    except Exception:
        return False


def _ps_running():
    try:
        out = subprocess.run(["tasklist", "/fi", "imagename eq Photoshop.exe", "/nh"],
                             capture_output=True, timeout=20)
        return b"Photoshop.exe" in out.stdout
    except Exception:
        return False


def m_shell_exec(params):
    """在高完整性上下文执行命令（本 agent 以管理员运行，子进程继承）。"""
    cmd = params.get("cmd") or params.get("command")
    if not cmd:
        raise ValueError("缺少 cmd")
    cwd = params.get("cwd") or None
    to = int(params.get("timeout") or 120)
    r = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, timeout=to)
    return {"ok": r.returncode == 0, "code": r.returncode,
            "out": _dec(r.stdout)[-8000:], "err": _dec(r.stderr)[-4000:]}


def _sys_exec(params):
    """在控制面同等权限（通常为管理员）下执行一条命令。"""
    cmd = (params or {}).get("cmd") or ""
    if not cmd:
        return {"ok": False, "reason": "缺少 cmd"}
    cwd = (params or {}).get("cwd") or os.path.expanduser("~")
    timeout = float((params or {}).get("timeout") or 120)
    try:
        r = subprocess.run(["cmd.exe", "/c", cmd], cwd=cwd, capture_output=True, timeout=timeout)
        out = _dec(r.stdout)
        err = _dec(r.stderr)
        return {"ok": True, "rc": r.returncode, "out": out[-8000:], "err": err[-4000:]}
    except subprocess.TimeoutExpired:
        return {"ok": False, "reason": "命令超时"}
    except Exception as e:
        return {"ok": False, "reason": str(e)}


def _app_quit(params):
    """关 PS。豆包体检报告 P1-6：本构建 ExtendScript 里 app.quit 不存在，
    改成向主窗口发 WM_CLOSE(0x0010)——优雅退出，Prefs 会落盘，工作区能保存。"""
    ps = ("Add-Type -Name W -Namespace U -MemberDefinition '"
          "[DllImport(\"user32.dll\")] public static extern bool PostMessage(IntPtr h, int m, IntPtr w, IntPtr l);"
          "';"
          "$p = Get-Process Photoshop -ErrorAction SilentlyContinue | "
          "Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1;"
          "if (-not $p) { 'NO_PS'; exit 0 };"
          "[void][U.W]::PostMessage($p.MainWindowHandle, 0x0010, [IntPtr]::Zero, [IntPtr]::Zero);"
          "'WM_CLOSE_SENT ' + $p.Id")
    t0 = time.time()
    try:
        r = subprocess.run([_ps_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                           capture_output=True, timeout=30)
    except subprocess.TimeoutExpired:
        return {"ok": False, "reason": "发 WM_CLOSE 超时"}
    out = _dec(r.stdout or b"").strip()
    if "NO_PS" in out:
        return {"ok": True, "already": True, "note": "Photoshop 没在运行"}
    # 等它真的退出（最多 25 秒）
    while time.time() - t0 < 25:
        if not _ps_running():
            return {"ok": True, "closed": True, "sec": round(time.time() - t0, 1), "out": out}
        time.sleep(1)
    return {"ok": False, "sent": out, "note": "WM_CLOSE 已发但 25 秒内进程仍在（可能有未保存对话框）",
            "sec": round(time.time() - t0, 1)}


def _reg_fix(params):
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = os.path.join(base, "tools", "register-com.ps1")
    if not os.path.isfile(script):
        return {"ok": False, "reason": "缺少 tools/register-com.ps1"}
    ps = _ps_exe()
    r = subprocess.run([ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script],
                       capture_output=True, timeout=180)
    return {"ok": r.returncode == 0, "out": _dec(r.stdout)[-3000:], "err": _dec(r.stderr)[-2000:]}

# ---------------- CEP 面板通道（进程内执行，不依赖 COM） ----------------
import threading
import time as _time

PANEL_LOCK = threading.Lock()
PANEL_QUEUE = []
PANEL_REPLIES = {}
PANEL_SEQ = [0]
PANEL_SEEN = [0.0]


def _panel_enqueue(jsx, timeout):
    with PANEL_LOCK:
        PANEL_SEQ[0] += 1
        job_id = PANEL_SEQ[0]
        PANEL_QUEUE.append({"id": job_id, "jsx": jsx, "t": _time.time()})
    t0 = _time.time()
    while _time.time() - t0 < timeout:
        with PANEL_LOCK:
            if job_id in PANEL_REPLIES:
                return PANEL_REPLIES.pop(job_id)
        _time.sleep(0.05)
    with PANEL_LOCK:
        PANEL_QUEUE[:] = [j for j in PANEL_QUEUE if j["id"] != job_id]
    if _time.time() - PANEL_SEEN[0] > 6:
        raise ValueError("CEP 面板未连接：请在 Photoshop 里打开 窗口 > 扩展(旧版) > YG Agent")
    raise subprocess.TimeoutExpired("panel", timeout)


def m_ps_exec(params):
    """经 CEP 面板在 Photoshop 进程内执行 ExtendScript（不走 COM）。"""
    jsx = params.get("jsx") or params.get("source") or ""
    if not jsx.strip():
        raise ValueError("缺少 jsx")
    if not _panel_alive():
        raise ValueError("CEP 面板未连接：请在 Photoshop 里打开 窗口 > 扩展(旧版) > YG Agent"
                         "（只需一次，之后 PS 会记住工作区）")
    timeout = float(params.get("timeout") or 60)
    rep = _panel_enqueue(_wrap_for_panel(jsx), timeout)
    if rep.get("error"):
        return {"ok": False, "kind": "panel", "error": rep.get("error"), "raw": rep.get("result")}
    raw = rep.get("result")
    raw = "" if raw is None else str(raw)
    if raw.startswith(PANEL_MARK):
        return {"ok": False, "kind": "panel", "error": raw[len(PANEL_MARK):].strip(), "raw": raw}
    return {"ok": True, "kind": "panel", "result": raw}


def _panel_submit(job, timeout=60.0):
    """把任务塞进 PANEL_QUEUE，等 UXP 面板回复。返回 (result, error)。"""
    with PANEL_LOCK:
        PANEL_SEQ[0] += 1
        jid = PANEL_SEQ[0]
        job = dict(job)
        job["id"] = jid
        PANEL_QUEUE.append(job)
    deadline = _time.time() + timeout
    while _time.time() < deadline:
        with PANEL_LOCK:
            if jid in PANEL_REPLIES:
                rep = PANEL_REPLIES.pop(jid)
                return rep.get("result"), rep.get("error") or ""
        _time.time()
        time.sleep(0.05)
    with PANEL_LOCK:
        PANEL_QUEUE[:] = [j for j in PANEL_QUEUE if j.get("id") != jid]
    return None, "UXP 面板 %.0f 秒没回（确认 窗口 > 扩展(旧版) > YG Agent 面板是打开的）" % timeout


def m_panel_submit(params):
    """panel.submit —— 通过 UXP 面板执行 ActionManager 描述符。

    params:
      am      描述符数组（必须），每项是 UXP 的 batchPlay 描述符，如
              [{"_obj":"get","_target":[{"_ref":"layer","_enum":"ordinal","_value":"targetEnum"}]}]
              想要「加投影」这类，得自己在 _obj 里写 PS 的 AM 命令名
      options batchPlay 的选项，如 {"synchronousExecution":true,"modalBehavior":"execute"}
      timeout 秒，默认 60
    返回:
      {ok, result, ms, via:"uxp", note}
    """
    am = params.get("am")
    if not isinstance(am, list) or not am:
        raise ValueError("am 必须是描述符数组，例如 [{'_obj':'get','_target':[{'_ref':'document'}]}]")
    if not _panel_alive(120.0):
        raise ValueError("UXP 面板没在跑。先在 PS 里点 窗口 > 扩展(旧版) > YG Agent，"
                         "面板起来后本方法的 /panel/hello 会让 panel 通道变活")
    t0 = time.time()
    job = {"kind": "am", "am": am}
    if params.get("options"):
        job["options"] = params["options"]
    to = float(params.get("timeout") or 60)
    result, err = _panel_submit(job, timeout=to)
    ms = int((time.time() - t0) * 1000)
    if err:
        return {"ok": False, "reason": err, "ms": ms, "via": "uxp", "am": am[:1]}
    return {"ok": True, "result": result, "ms": ms, "via": "uxp",
            "note": "这是 UXP batchPlay 的原始返回（JSON 字符串）；空数组表示命令执行了但没回值"}


def m_panel_probe(params):
    """panel.probe —— 让 UXP 面板报一份它自己的能力清单（layer.effects / selection.selectSubject 等）。

    params:
      timeout 秒，默认 60
    """
    if not _panel_alive(120.0):
        raise ValueError("UXP 面板没在跑。先在 PS 里点 窗口 > 扩展(旧版) > YG Agent")
    t0 = time.time()
    result, err = _panel_submit({"kind": "probe"}, timeout=float(params.get("timeout") or 60))
    ms = int((time.time() - t0) * 1000)
    if err:
        return {"ok": False, "reason": err, "ms": ms, "via": "uxp"}
    try:
        data = json.loads(result) if isinstance(result, str) else result
    except Exception:
        data = {"raw": result}
    return {"ok": True, "probe": data, "ms": ms, "via": "uxp"}


def m_panel_state(params):
    with PANEL_LOCK:
        return {"ok": True, "seen": PANEL_SEEN[0], "alive": (_time.time() - PANEL_SEEN[0]) < 6,
                "queued": len(PANEL_QUEUE)}

# ---------- 插件安装与在线更新（2026-11-26 加） ----------
def _upd():
    if _updater is None:
        raise RuntimeError("updater 模块没加载：%s" % _UPD_ERR)
    return _updater


def m_plugin_state(params):
    """看这个包现在是不是带 AI 桥、模型齐不齐、8770 通不通。"""
    u = _upd()
    st = u.plugin_state(ROOT)
    st["edition"] = "full" if AI_INSTALLED else "pure"
    st["ai_installed_at_import"] = AI_INSTALLED
    st["hint"] = (None if AI_INSTALLED else
                  "现在没有 ai 目录，是纯净版。装插件用 plugin.install 传 zip 路径，"
                  "或 PS 里 文件 → 脚本 → 装PS-AI插件。")
    return st


def m_plugin_install(params):
    """把 AI 桥插件装进本包。

    params:
      source  str  必填。本地 zip 路径，或 http(s) 地址
      sha256  str  可选。给了就校
      restart bool 默认 True，装完起 8770
    """
    u = _upd()
    src = params.get("source") or params.get("zip") or params.get("path") or params.get("url")
    if not src:
        return {"ok": False, "need": "source",
                "reason": "要给 source：本地 zip 的绝对路径，或 http(s) 下载地址。",
                "example": {"source": "D:\\下载\\PS-AI优化.zip"}}
    sha = params.get("sha256")
    restart = params.get("restart")
    restart = True if restart is None else bool(restart)
    try:
        r = u.install_plugin(ROOT, src, sha256=sha, restart=restart,
                             port_agent=PORT,
                             port_ai=int(_load_config().get("port_ai") or 8770))
    except Exception as e:
        return {"ok": False, "reason": "%s: %s" % (type(e).__name__, e), "source": src}
    global AI_INSTALLED
    AI_INSTALLED = os.path.isfile(AI_SERVER)
    r["edition"] = "full" if AI_INSTALLED else "pure"
    r["ai_installed_now"] = AI_INSTALLED
    r["next"] = ("ai 目录已就位。8770 起来后可以调 ai.call 了；"
                 "若 8770 没起来，看 logs\\ai-bridge.err.log。")
    return r


def m_update_check(params):
    """查有没有新版。不传 url 就用 config.json 里的 update_url，再没有就用默认地址。"""
    u = _upd()
    try:
        return u.check_update(ROOT, params.get("url"))
    except Exception as e:
        cfg = _load_config()
        return {"ok": False, "reason": "%s: %s" % (type(e).__name__, e),
                "source": params.get("url") or cfg.get("update_url") or u.UPDATE_URL_DEFAULT,
                "hint": "拉不到 update.json。先确认这台机器能不能访问那个地址（公司网/防火墙常挡）。"}


def m_update_apply(params):
    """下载并应用更新。

    params:
      component  "core" | "plugin" | "models"，默认 core
      url        必填（core/models）；plugin 时可省，省了走 install_plugin 的 source
      sha256     建议填，强校验
      restart    默认 True
    """
    u = _upd()
    comp = (params.get("component") or "core").lower()
    if comp not in ("core", "plugin", "models"):
        return {"ok": False, "reason": "component 只能是 core / plugin / models，收到 %r" % comp}
    url = params.get("url") or params.get("source")
    if not url:
        return {"ok": False, "reason": "缺 url：从 update.check 返回的 files.%s.url 里取" % comp}
    try:
        r = u.apply_update(ROOT, component=comp, url=url, sha256=params.get("sha256"),
                           restart=True if params.get("restart") is None else bool(params["restart"]))
    except Exception as e:
        return {"ok": False, "component": comp, "url": url,
                "reason": "%s: %s" % (type(e).__name__, e)}
    global AI_INSTALLED
    AI_INSTALLED = os.path.isfile(AI_SERVER)
    r["edition"] = "full" if AI_INSTALLED else "pure"
    return r


METHODS = {
    "shortcut.list": m_shortcut_list,
    "shortcut.send": m_shortcut_send,
    "ping": m_ping,
    "ps.exec": m_ps_exec,
    "panel.state": m_panel_state,
    "panel.submit": m_panel_submit,
    "panel.probe": m_panel_probe,
    "ui.menubar": m_ui_menubar,
    "ui.items": m_ui_items,
    "ui.clickAid": m_ui_click_aid,
    "ui.known": m_ui_known,
    "ui.clickSub": m_ui_click_sub,
    "atn.parse": m_atn_parse,
    "app.launch": m_app_launch,
    "app.quit": _app_quit,
    "sys.exec": _sys_exec,
    "reg.fix": _reg_fix,
    "shell.exec": m_shell_exec,
    "app.info": m_app_info,
    "doc.list": m_doc_list,
    "doc.get": m_doc_get,
    "layer.list": m_layer_list,
    "jsx.eval": m_jsx_eval,
    "doc.thumb": m_doc_thumb,
    "layer.thumb": m_layer_thumb,
    "selection.get": m_selection_get,
    "image.put": m_image_put,
    "doc.export": m_doc_export,
    "ai.call": m_ai_call,
    "ai.ctl": m_ai_ctl,
    "am.run": m_am_run,
    "selection.colorRange": m_selection_color_range,
    "selection.subject": m_selection_subject,
    "layer.defringe": m_layer_defringe,
    "layer.hueSat": m_layer_hue_sat,
    "layer.trnf": m_layer_trnf,
    "doc.open": m_doc_open,
    "doc.save": m_doc_save,
    "doc.close": m_doc_close,
    "layer.set": m_layer_set,
    "layer.new": m_layer_new,
    "layer.adjust": m_layer_adjust,
    "history": m_history,
    "selection.set": m_selection_set,
    "selection.store": m_selection_store,
    "color.sample": m_color_sample,
    "text.format": m_text_format,
    "text.style": m_text_style,
    "font.list": m_font_list,
    "layer.group": m_layer_group,
    "layer.mask": m_layer_mask,
    "layer.smart": m_layer_smart,
    "layer.menu": m_layer_menu,
    "color.read": m_color_read,
    "history.list": m_history_list,
    "panel.ui": m_panel_ui,
    "window.state": m_window_state,
    "doc.new": m_doc_new,
    "doc.resizeImage": m_doc_resize,
    "doc.resizeCanvas": m_doc_resize_canvas,
    "doc.crop": m_doc_crop,
    "selection.refine": m_selection_refine,
    "selection.border": m_selection_border,
    "selection.toPath": m_selection_to_path,
    "path.toSelection": m_path_to_selection,
    "selection.paint": m_selection_paint,
    "doc.trim": m_doc_trim,
    "doc.trimManual": m_doc_trim_manual,
    "doc.perspective": m_doc_perspective,
    "doc.rotateCanvas": m_doc_rotate,
    "doc.flip": m_doc_flip,
    "doc.mode": m_doc_mode,
    "doc.depth": m_doc_depth,
    "layer.duplicate": m_layer_dup,
    "layer.delete": m_layer_delete,
    "layer.merge": m_layer_merge,
    "layer.arrange": m_layer_arrange,
    "layer.align": m_layer_align,
    "layer.move": m_layer_move,
    "layer.fill": m_layer_fill,
    "layer.link": m_layer_link,
    "view.zoom": m_view_zoom,
    "pattern.define": m_pattern_define,
    "window.metrics": m_window_metrics,
    "window.capture": m_window_capture,
    "window.activate": m_window_activate,
    "dialog.list": m_dialog_list,
    "dialog.answer": m_dialog_answer,
    "input.move": m_input_move,
    "input.click": m_input_click,
    "input.drag": m_input_drag,
    "input.scroll": m_input_scroll,
    "input.type": m_input_type,
    "input.hotkey": m_input_hotkey,
    "transform": m_transform,
    "layer.transform": m_transform,
    "doc.history": m_history,
    "color.set": m_color_set,
    "layer.lock": m_layer_lock,
    "layer.clip": m_layer_clip,
    "layer.style": m_layer_style,
    "layer.styleExport": m_layer_style_export,
    "layer.styleClear": m_layer_style_clear,
    "layer.toShape": m_layer_to_shape,
    "text.range": m_text_range,
    "layer.distribute": m_layer_distribute,
    "channel.list": m_channel_list,
    "channel.op": m_channel_op,
    "view.rulers": m_view_rulers,
    "view.fit": m_view_fit,
    "view.units": m_view_units,
    "view.guides": m_view_guides,
    "edit.fade": m_edit_fade,
    "path.list": m_path_list,
    "path.read": m_path_read,
    "path.build": m_path_build,
    "path.move": m_path_move,
    # 2026-11-26 加：插件安装与在线更新
    "plugin.state": m_plugin_state,
    "plugin.install": m_plugin_install,
    "update.check": m_update_check,
    "update.apply": m_update_apply,
}

ERR = {"parse": -32700, "method": -32601, "params": -32602, "internal": -32603,
       "ps_not_running": -32001, "timeout": -32002, "bad_state": -32003}


# ===== _YG_GUARD_V1：RPC 面两道闸（2026-11-29） =====
# 背景：do_POST 的兜底分支把所有非 /panel/* 请求都当 JSON-RPC 执行，121 个方法零鉴权，
# 其中 shell.exec / sys.exec 以本进程权限（通常管理员）执行任意命令。
# 而浏览器发 Content-Type: text/plain 的 POST 不触发预检 —— 任何网页都能打进来（已实测）。
TOKEN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "psagent.token")


def _load_token():
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as _f:
            _t = _f.read().strip()
        if len(_t) >= 32:
            return _t
    except Exception:
        pass
    import secrets
    _t = secrets.token_hex(32)
    try:
        with open(TOKEN_FILE, "w", encoding="utf-8") as _f:
            _f.write(_t)
        os.chmod(TOKEN_FILE, 0o600)
    except Exception:
        pass
    return _t


TOKEN = _load_token()
GUARD_EXEMPT = ("/health", "/ping", "/panel/")


def _strict_flag():
    """硬鉴权开关。环境变量 YG_PS_STRICT 优先，其次 config.json 的 strict_rpc。"""
    v = os.environ.get("YG_PS_STRICT", "").strip().lower()
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    try:
        return bool(_load_config().get("strict_rpc"))
    except Exception:
        return False


STRICT = _strict_flag()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _guard(self):
        """RPC 面第一道闸：只放行 application/json。

        这一道就足以挡住浏览器页面 —— 带 application/json 的跨域 POST 会先发
        OPTIONS 预检，而本服务不返回任何 Access-Control-* 头，预检必然失败，
        浏览器不会把真正的 POST 发出来（do_OPTIONS 也不存在，预检直接 501）。

        第二道是 X-YG-Token，默认软模式：比对不上只记一行警告、照样放行，
        这样包里所有 tools 与 MCP 都不必改。要强制时设环境变量
        YG_PS_STRICT=1（或 config.json 里 "strict_rpc": true）再重启，
        那时不带正确 token 的请求一律 401。
        """
        ct = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ct != "application/json":
            self._send(415, {"ok": False,
                             "error": "只接受 Content-Type: application/json"})
            return False
        got = self.headers.get("X-YG-Token") or ""
        if got != TOKEN:
            if STRICT:
                self._send(401, {"ok": False,
                                 "error": "缺少或错误的 X-YG-Token（值在 agent/psagent.token）；"
                                          "本机已开 YG_PS_STRICT"})
                return False
            try:
                print("[warn] 无 token 的 RPC 放行（软模式）：%s %s"
                      % (self.command, self.path), flush=True)
            except Exception:
                pass
        return True

    def _send(self, code, obj):
        raw = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.startswith("/health"):
            return self._send(200, {"ok": True, "agent": "psagent/1.0",
                                    "version": AGENT_VERSION,
                                    "methods": list(METHODS),
                                    "method_count": len(METHODS),
                                    "channels_order": ["panel", "generator", "com"],
                                    "capability": CAPABILITY_FILE,
                                    "ts": int(time.time())})
        if self.path.startswith("/panel/pull"):
            job = None
            with PANEL_LOCK:
                PANEL_SEEN[0] = _time.time()
                if PANEL_QUEUE:
                    job = PANEL_QUEUE.pop(0)
            return self._send(200, job or {})
        # GET /ping：和 /rpc 的 ping 同源，方便用 curl/浏览器直接探活
        if self.path.startswith("/ping"):
            try:
                return self._send(200, m_ping({}))
            except Exception as exc:
                return self._send(500, {"ok": False, "error": str(exc)})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path.startswith("/panel/log"):
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8"))
            except Exception:
                return self._send(200, {"ok": False})
            with PANEL_LOCK:
                PANEL_SEEN[0] = _time.time()
            try:
                line = json.dumps(body, ensure_ascii=False)
            except Exception:
                line = str(body)
            try:
                with open(UXP_LOG, "a", encoding="utf-8") as fh:
                    fh.write(time.strftime("%H:%M:%S ") + line + "\n")
            except Exception:
                pass
            return self._send(200, {"ok": True})
        if self.path.startswith("/panel/reply"):
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8"))
            except Exception:
                return self._send(200, {"ok": False})
            with PANEL_LOCK:
                PANEL_SEEN[0] = _time.time()
                if body.get("id") is not None:
                    PANEL_REPLIES[int(body["id"])] = {"result": body.get("result"),
                                                      "error": body.get("error") or ""}
            return self._send(200, {"ok": True})
        if self.path.startswith("/panel/hello"):
            with PANEL_LOCK:
                PANEL_SEEN[0] = _time.time()
            return self._send(200, {"ok": True, "agent": "psagent/1.0"})
        if not self._guard():
            return
        n = int(self.headers.get("Content-Length") or 0)
        try:
            req = json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return self._send(200, {"jsonrpc": "2.0", "id": None, "error": {"code": ERR["parse"], "message": "JSON 解析失败"}})

        rid = req.get("id")
        method = req.get("method")
        params = req.get("params") or {}
        fn = METHODS.get(method)
        if not fn:
            return self._send(200, {"jsonrpc": "2.0", "id": rid, "error": {"code": ERR["method"], "message": f"未知方法 {method}"}})
        try:
            result = fn(params if isinstance(params, dict) else {})
            self._send(200, {"jsonrpc": "2.0", "id": rid, "result": result})
        except subprocess.TimeoutExpired:
            self._send(200, {"jsonrpc": "2.0", "id": rid, "error": {"code": ERR["timeout"], "message": "Photoshop 执行超时"}})
        except ValueError as e:
            self._send(200, {"jsonrpc": "2.0", "id": rid, "error": {"code": ERR["params"], "message": str(e)}})
        except Exception as e:
            self._send(200, {"jsonrpc": "2.0", "id": rid, "error": {"code": ERR["internal"], "message": f"{type(e).__name__}: {e}"}})

    def log_message(self, fmt, *a):
        sys.stderr.write("[psagent] " + (fmt % a) + "\n")


def _single_instance_guard():
    """端口独占 + 文件锁；两道都拿不到就按「已有实例」exit(0)。

    退出码特意用 0：计划任务把非 0 当失败报红，而「已经在跑」本身是正常状态。
    """
    global _PORT_LOCKED, _LOCK_HANDLE
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # 故意不 setsockopt(SO_REUSEADDR)：Windows 上设了它两个进程能同时绑 8771，
    # 连接随机落到其中一个 —— 那就是「旧进程攥着端口、新进程不退出」的根因。
    try:
        probe.bind(("127.0.0.1", PORT))
    except OSError:
        print(f"[yg] 已有实例占用 127.0.0.1:{PORT}，本进程退出", flush=True)
        sys.exit(0)
    finally:
        probe.close()
    _PORT_LOCKED = True

    if msvcrt is None:
        return
    try:
        os.makedirs(os.path.dirname(LOCK_FILE), exist_ok=True)
        _LOCK_HANDLE = open(LOCK_FILE, "a+")
        _LOCK_HANDLE.seek(0)                # 锁第 0 个字节，跟文件长短无关
        msvcrt.locking(_LOCK_HANDLE.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        print(f"[yg] 文件锁 {LOCK_FILE} 已被占用，本进程退出", flush=True)
        sys.exit(0)


if __name__ == "__main__":
    _single_instance_guard()
    # HTTPServer / ThreadingHTTPServer 默认 allow_reuse_address = True，
    # 在 Windows 上等于给 socket 设 SO_REUSEADDR —— 两个进程可以同时绑 8771，
    # 连接随机落到其中一个，第二个进程既不报错也不接连接，就成了"僵尸 psagent"。
    # guard 里那次 probe.bind 只是探活，真正决定行不行的是这里。
    ThreadingHTTPServer.allow_reuse_address = False
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"psagent 监听 http://127.0.0.1:{PORT}  方法: {', '.join(METHODS)}", flush=True)
    print(f"鉴权: Content-Type 必须 application/json（浏览器页面因此打不进来）；"
          f"X-YG-Token {'强制' if STRICT else '软模式，比对不上也放行'}（值见 {TOKEN_FILE}）",
          flush=True)
    srv.serve_forever()

