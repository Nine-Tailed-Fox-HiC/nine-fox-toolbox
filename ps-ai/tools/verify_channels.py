#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三通道自检：HTTP(8771) / MCP(stdio) / CLI(pscli.py)

只做两件事：发 HTTP 请求、起 python 子进程。不碰 Photoshop、不重启服务、不做 UI 自动化。
结果打印成表，并写 A:\\工作区\\photoshop\\dist\\PS-YG\\logs\\channels.md

跑法:
  A:\\工作区\\photoshop\\ai\\.venv\\Scripts\\python.exe -X utf8 ^
    A:\\工作区\\photoshop\\dist\\PS-YG\\tools\\verify_channels.py
"""
import json
import os
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.request

AGENT = "http://127.0.0.1:8771/"
AI = "http://127.0.0.1:8770"
ROOT = r"A:\工作区\photoshop\dist\PS-九尾"
MCPDIR = os.path.join(ROOT, "mcp")
MCP_SERVER = "ps_mcp_server.py"
CLI = "pscli.py"
MD = os.path.join(ROOT, "logs", "channels.md")
PY = sys.executable

MCP_TIMEOUT = 20.0   # MCP：读 stdout 到 20 秒为止
CLI_TIMEOUT = 120.0  # CLI：内部 app.info 自带 60s 超时，留足
T_PING, T_STATE, T_PANEL, T_PS, T_AI, T_HEALTH = 5.0, 5.0, 20.0, 20.0, 20.0, 8.0

if hasattr(sys.stdout, "reconfigure"):
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


# ---------- 小工具 ----------
def dw(s):
    """显示宽度：中日韩全角算 2 列。"""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def cut(s, n):
    return s if len(s) <= n else s[: n - 1] + "…"


def clean(s, limit=120):
    s = str(s).replace("\r", " ").replace("\n", " ").replace("|", "¦")
    return cut(" ".join(s.split()), limit)


def val(x):
    if isinstance(x, bool):
        return "true" if x else "false"
    if x is None:
        return "null"
    return str(x)


def brief(v, limit=120):
    """字典扁平化成 k=v，嵌套结构退回 JSON；统一裁到 limit 字。"""
    if isinstance(v, dict) and v and all(not isinstance(x, (dict, list)) for x in v.values()):
        s = " ".join("%s=%s" % (k, val(x)) for k, x in v.items())
    else:
        s = json.dumps(v, ensure_ascii=False)
    return clean(s, limit)


def table(headers, rows):
    """按显示宽度对齐的表格文本行列表。"""
    grid = [headers] + [[c for c in r] for r in rows]
    widths = [max(dw(str(r[i])) for r in grid) for i in range(len(headers))]
    out = []
    for n, r in enumerate(grid):
        cells = [str(c) + " " * max(0, widths[i] - dw(str(c))) for i, c in enumerate(r)]
        out.append("| " + " | ".join(cells) + " |")
        if n == 0:
            out.append("|" + "|".join("-" * (w + 2) for w in widths) + "|")
    return out


NOW = time.strftime("%Y-%m-%d %H:%M:%S")
report = []          # 写进 md 的整段文本
raw_log = []         # 附录：原始响应


def say(line=""):
    print(line)
    report.append(line)


# ---------- 通道 1：HTTP JSON-RPC ----------
def http_rpc(method, params=None, timeout=20.0):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                      ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(AGENT, data=body, headers={
        "Content-Type": "application/json; charset=utf-8", "Accept": "application/json"})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            text = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        ms = (time.perf_counter() - t0) * 1000
        try:
            detail = e.read().decode("utf-8", "replace")
        except Exception:
            detail = ""
        return False, ms, "HTTP %s %s" % (e.code, detail), detail
    except Exception as e:
        ms = (time.perf_counter() - t0) * 1000
        return False, ms, "%s: %s（timeout=%.0fs）" % (type(e).__name__, e, timeout), str(e)
    ms = (time.perf_counter() - t0) * 1000
    try:
        j = json.loads(text)
    except Exception:
        return False, ms, "非 JSON 响应: " + text, text
    if "error" in j:
        return False, ms, clean("JSON-RPC error " + json.dumps(j["error"], ensure_ascii=False), 200), text
    res = j.get("result")
    ok = not (isinstance(res, dict) and res.get("ok") is False)
    return ok, ms, brief(res), text


def http_health(timeout=T_HEALTH):
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(AI + "/health", timeout=timeout) as r:
            text, status = r.read().decode("utf-8", "replace"), r.status
    except Exception as e:
        return False, (time.perf_counter() - t0) * 1000, "%s: %s" % (type(e).__name__, e), ""
    ms = (time.perf_counter() - t0) * 1000
    try:
        j = json.loads(text)
    except Exception:
        return False, ms, "非 JSON: " + text, text
    s = "ok=%s onnxruntime=%s providers=%s models=%s" % (
        val(j.get("ok")), j.get("onnxruntime"), ",".join(j.get("providers_available") or []),
        ",".join((j.get("models") or {}).keys()))
    return bool(j.get("ok")), ms, clean(s), text


say("==== YG 三通道自检  %s ====" % NOW)
say("python: %s" % PY)
say()

say("---- 通道 1 / HTTP JSON-RPC  %s ----" % AGENT)
import glob
import os as _os
# 取一张真实图片，避免 ai.call 因缺 path 报 400
_cands = []
for _d in (r"C:\Users\\黄金斌\Pictures", r"A:\工作区\photoshop\logs"):
    _cands += glob.glob(os.path.join(_d, "*.jpg")) + glob.glob(os.path.join(_d, "*.png"))
_cands = [c for c in _cands if os.path.getsize(c) < 20 * 1024 * 1024]
_SAMPLE = max(_cands, key=os.path.getmtime) if _cands else ""
CH1 = [
    ("ping", {}, T_PING),
    ("panel.state", {}, T_STATE),
    ("app.info", {}, T_PANEL),
    ("ps.exec", {"jsx": "app.version"}, T_PS),
    ("ai.call", {"op": "remove_bg", "path": _SAMPLE}, T_AI),
]
ch1_rows, ch1_ok, panel_alive = [], 0, None
for method, params, to in CH1:
    ok, ms, detail, raw = http_rpc(method, params, to)
    ch1_ok += 1 if ok else 0
    ch1_rows.append([method, "OK" if ok else "FAIL", "%.0f" % ms, detail])
    if method == "panel.state":
        try:
            panel_alive = bool(json.loads(raw)["result"]["alive"])
        except Exception:
            panel_alive = None
    raw_log.append((method, raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)))

hok, hms, hdetail, hraw = http_health()
ch1_rows.append(["GET /health (8770)", "OK" if hok else "FAIL", "%.0f" % hms, hdetail])
raw_log.append(("GET http://127.0.0.1:8770/health", hraw))

# ---- Generator 通道（8772）：PS 进程内的 node 插件，静默执行 JSX，不需要面板、不需要 COM ----
GEN = "http://127.0.0.1:8772"
gen_ok, gen_ms, gen_detail = False, 0.0, ""
try:
    _t0 = time.time()
    with urllib.request.urlopen(GEN + "/health", timeout=6) as _r:
        _gh = json.loads(_r.read().decode("utf-8", "replace"))
    gen_ok = bool(_gh.get("ok")) and bool(_gh.get("ps"))
    gen_ms = (time.time() - _t0) * 1000
    gen_detail = "ps=%s pid=%s calls=%s" % (_gh.get("ps"), _gh.get("pid"), _gh.get("calls"))
    # 再真跑一句 JSX，确认能执行而不只是能握手
    _body = json.dumps({"jsx": "app.version", "timeout": 8000}).encode()
    _req = urllib.request.Request(GEN + "/exec", data=_body,
                                  headers={"Content-Type": "application/json; charset=utf-8"}, method="POST")
    _t1 = time.time()
    with urllib.request.urlopen(_req, timeout=20) as _r2:
        _ex = json.loads(_r2.read().decode("utf-8", "replace"))
    if _ex.get("ok"):
        gen_detail += " / exec=%s (%dms)" % (_ex.get("result"), (time.time() - _t1) * 1000)
    else:
        gen_ok = False
        gen_detail += " / exec 失败: %s" % str(_ex.get("error"))[:80]
except Exception as _ge:
    gen_detail = str(_ge)[:120]
ch1_rows.append(["Generator /health+/exec (8772)", "OK" if gen_ok else "FAIL",
                 "%.0f" % gen_ms, gen_detail])
raw_log.append(("GET http://127.0.0.1:8772/health", gen_detail))

for line in table(["方法", "ok", "耗时ms", "结果 / 错误（前120字）"], ch1_rows):
    say(line)
say()
say("通道1 通过 %d/%d（ps.exec / ai.call 允许失败）；/health 另计：%s / Generator 8772：%s" % (
    ch1_ok, len(CH1), "OK" if hok else "FAIL", "OK" if gen_ok else "FAIL"))
say("诊断：panel.state.alive=%s / Generator 8772=%s → %s" % (
    val(panel_alive), "OK" if gen_ok else "FAIL",
    "两条进程内通道都可用，速度最快。" if panel_alive and gen_ok else
    "Generator 在线，JSX 类调用走它（不需要面板）；只有 ps.exec 强行走面板，因此会失败。" if gen_ok else
    "面板与 Generator 都不在：doc.* / jsx.eval 会退回 COM（机会通道，多半 30 秒超时）。"
    "跑一次 启动.cmd 让 PS 拉起 Generator，或在 PS 里点 窗口 > 扩展(旧版) > YG Agent。" if panel_alive is False else
    "面板在线，面板类调用应正常。"))
say()

# ---------- 通道 2：MCP stdio ----------
say("---- 通道 2 / MCP stdio  %s ----" % os.path.join(MCPDIR, MCP_SERVER))
msgs = [
    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
    {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ps_status", "arguments": {}}},
]
payload = "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in msgs)

ch2_rows, ch2_lines, timed_out, stderr_txt, rc = [], {}, False, "", None
try:
    cp = subprocess.run([PY, "-X", "utf8", MCP_SERVER], cwd=MCPDIR, input=payload,
                        capture_output=True, text=True, encoding="utf-8", errors="replace",
                        timeout=MCP_TIMEOUT)
    out, stderr_txt, rc = cp.stdout, cp.stderr, cp.returncode
except subprocess.TimeoutExpired as e:
    timed_out = True
    out = e.stdout or ""
    err = e.stderr or ""
    out = out.decode("utf-8", "replace") if isinstance(out, bytes) else out
    stderr_txt = err.decode("utf-8", "replace") if isinstance(err, bytes) else err

for line in (out or "").splitlines():
    line = line.strip()
    if not line:
        continue
    try:
        j = json.loads(line)
    except Exception:
        continue
    ch2_lines[j.get("id")] = j

ini = ch2_lines.get(1, {})
si = (ini.get("result") or {}).get("serverInfo")
tools = ((ch2_lines.get(2, {}) or {}).get("result") or {}).get("tools") or []
call = ch2_lines.get(3, {}).get("result") or {}
content = call.get("content") or []
call_text = content[0].get("text", "") if content and isinstance(content[0], dict) else ""

ch2_rows.append(["initialize", "OK" if si else "FAIL",
                 ("serverInfo=" + brief(si)) if si else ("未回 serverInfo" +
                  ("（20s 超时）" if timed_out and 1 not in ch2_lines else ""))])
ch2_rows.append(["tools/list", "OK" if tools else "FAIL",
                 "工具数=%d  %s" % (len(tools), ",".join(t.get("name", "?") for t in tools[:6]))])
ch2_rows.append(["tools/call ps_status",
                 "OK" if call_text and not call.get("isError") else "FAIL",
                 ("isError=%s  %s" % (val(call.get("isError")), clean(call_text, 90))) if call_text else
                 ("20s 内未返回（ps_status 先 ping 再等 app.info，面板未连接时会一直被挂住）"
                  if timed_out else "无响应")])

for line in table(["步骤", "ok", "返回"], ch2_rows):
    say(line)
say("子进程 exit=%s  stdout行数=%d  stderr=%s" %
    ("超时被 kill" if timed_out else val(rc), len(ch2_lines), clean(stderr_txt, 100) or "(空)"))
say()

# ---------- 通道 3：CLI ----------
say("---- 通道 3 / CLI  %s ----" % os.path.join(MCPDIR, CLI))
c3_ok, c3_rc, c3_ms, c3_out, c3_err = False, None, 0.0, "", ""
t0 = time.perf_counter()
try:
    cp = subprocess.run([PY, "-X", "utf8", CLI, "status"], cwd=MCPDIR, capture_output=True,
                        text=True, encoding="utf-8", errors="replace", timeout=CLI_TIMEOUT)
    c3_rc, c3_out, c3_err = cp.returncode, cp.stdout, cp.stderr
    c3_ok = True
except subprocess.TimeoutExpired as e:
    c3_out = e.stdout or ""
    c3_err = "TimeoutExpired after %.0fs" % CLI_TIMEOUT
c3_ms = (time.perf_counter() - t0) * 1000

say("命令: [%s, -X, utf8, %s, status]  cwd=%s" % (PY, CLI, MCPDIR))
say("exit code: %s   耗时: %.0f ms" % (val(c3_rc), c3_ms))
say("stdout 前 200 字: %s" % (clean(c3_out, 200) or "(空)"))
if c3_err.strip():
    say("stderr 前 200 字: %s" % clean(c3_err, 200))
say()

# ---------- 附录 ----------
say("---- 附录 / 原始响应（前 600 字） ----")
for name, raw in raw_log:
    say("[%s]" % name)
    say(clean(raw, 600) or "(空)")
for sid in (1, 2, 3):
    if sid in ch2_lines:
        say("[MCP id=%d]" % sid)
        say(clean(json.dumps(ch2_lines[sid], ensure_ascii=False), 600))
say("[CLI stdout 全文]")
say(clean(c3_out, 600) or "(空)")

# ---------- 写 md ----------
md = ["# 通道自检报告（channels）", "",
      "- 时间：%s" % NOW,
      "- 主机 Python：`%s`" % PY,
      "- 通道1 HTTP `%s`：通过 %d/%d（前 3 项必测）；/health=%s" % (
          AGENT, ch1_ok, len(CH1), "OK" if hok else "FAIL"),
      "- 通道2 MCP `%s`：initialize=%s, 工具 %d 个, ps_status=%s" % (
          MCP_SERVER, "有 serverInfo" if si else "无", len(tools),
          ("有返回 isError=%s" % val(call.get("isError"))) if call_text else
          ("20s 超时" if timed_out else "无")),
      "- 通道3 CLI `%s status`：exit=%s, %.0f ms" % (CLI, val(c3_rc), c3_ms),
      "- CEP 面板：panel.state.alive=%s" % val(panel_alive),
      "", "> 面板类调用（app.info / ps.exec / ps_status 的 photoshop 段）失败属预期："
          "CEP 面板需人工在 PS 里点开一次（窗口 > 扩展(旧版) > YG Agent），脚本不代劳。",
      "", "```text"]
md += report
md += ["```", ""]
os.makedirs(os.path.dirname(MD), exist_ok=True)
with open(MD, "w", encoding="utf-8", newline="\n") as f:
    f.write("\n".join(md))
print()
print("已写: %s  (%d 字节)" % (MD, os.path.getsize(MD)))
sys.exit(0)
