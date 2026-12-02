#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""前台模式 13 项实测（会拿走鼠标/前台 1-2 秒，只在人在场时跑）。

用法：
    <装了 fastapi/uvicorn 的 python> -X utf8 tools\\fg_test.py   # 包内 venv\\Scripts\\python.exe 或系统 Python 都行，只要装过 requirements.txt

跑完会把 PS 最小化交还前台。日志写 A:\\工作区\\photoshop\\logs\\foreground-test.log。
"""
import json
import sys
import time
import urllib.request

AGENT = "http://127.0.0.1:8771/rpc"
LOG = r"A:\工作区\photoshop\logs\foreground-test.log"


def rpc(m, p=None, t=45):
    body = json.dumps({"method": m, "params": p or {}}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(AGENT, data=body,
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=t) as f:
            d = json.loads(f.read().decode("utf-8"))
        ms = int((time.time() - t0) * 1000)
        if "error" in d:
            e = d["error"]
            return False, (e.get("message") if isinstance(e, dict) else str(e)), ms
        return True, d.get("result"), ms
    except Exception as ex:
        return False, "%s: %s" % (type(ex).__name__, ex), int((time.time() - t0) * 1000)


def show(n, name, ok, res, ms):
    brief = json.dumps(res, ensure_ascii=False)[:160] if (ok and isinstance(res, dict)) else str(res)[:160]
    line = "%-2s %-16s %-4s %6d ms  %s" % (n, name, "OK" if ok else "FAIL", ms, brief)
    print(line)
    return line


lines = []
print("==== 只读（不抢前台）====")
for n, m, p in [
    ("1", "window.metrics", {}),
    ("2", "window.capture", {"out": "A:/工作区/photoshop/logs/fg-capture.png", "b64": False}),
    ("3", "dialog.list", {}),
]:
    ok, res, ms = rpc(m, p)
    lines.append(show(n, m, ok, res, ms))

print("==== 受控激活（拿走前台约 2 秒）====")
ok, res, ms = rpc("window.activate", {"explicit": True, "action": "restore"})
lines.append(show("4", "activate", ok, res, ms))
time.sleep(1.5)
ok, geo, ms = rpc("window.metrics", {})
lines.append(show("5", "metrics again", ok, geo, ms))

print("==== 键鼠原语（点在标题栏，不触发任何命令）====")
cx, cy = 400, 100
if isinstance(geo, dict):
    co = geo.get("client_origin") or [0, 0]
    cs = geo.get("client_size") or [800, 600]
    cx = int(co[0] + cs[0] * 0.5)
    cy = int(co[1] - 20)
print("目标点:", cx, cy)
for n, m, p in [
    ("6", "input.move", {"x": cx, "y": cy}),
    ("7", "input.click", {"x": cx, "y": cy, "button": "left"}),
    ("8", "input.drag", {"fromX": cx - 120, "fromY": cy, "toX": cx + 120, "toY": cy, "steps": 12}),
    ("9", "input.scroll", {"x": cx, "y": cy, "amount": 2, "direction": "down"}),
    ("10", "input.type", {"text": "yg fg test"}),
    ("11", "input.hotkey", {"keys": "esc"}),
]:
    ok, res, ms = rpc(m, p)
    lines.append(show(n, m, ok, res, ms))
    time.sleep(0.4)

print("==== 回收（最小化，交还前台）====")
ok, res, ms = rpc("window.activate", {"explicit": True, "action": "minimize"})
lines.append(show("12", "minimize", ok, res, ms))
ok, res, ms = rpc("ping", {})
lines.append(show("13", "ping", ok, res, ms))

try:
    with open(LOG, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
except Exception as ex:
    print("写日志失败:", ex)

okc = sum(1 for l in lines if " OK " in l)
print("\n通过 %d/%d" % (okc, len(lines)))
sys.exit(0 if okc == len(lines) else 1)
