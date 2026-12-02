# -*- coding: utf-8 -*-
"""channel.op 回归：Alpha 通道当图层蒙版的替代路线。

跑法：S:\\yg-apps\\venvs\\ps-ai\\Scripts\\python.exe tools\\test_channel.py
前置：8771 在线、PS 可执行 JSX。
"""
import json
import os
import sys
import time
import urllib.request

BASE = os.environ.get("PSAGENT_URL", "http://127.0.0.1:8771/rpc")
DOC = "yg-ch"
_id = [0]
PASS = [0]
FAIL = [0]


def rpc(method, params=None, timeout=180):
    _id[0] += 1
    body = json.dumps({"jsonrpc": "2.0", "id": _id[0], "method": method,
                       "params": params or {}}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE, data=body, headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    ms = int((time.time() - t0) * 1000)
    if "error" in d:
        e = d["error"]
        return {"ok": False, "code": e.get("code"), "msg": e.get("message"), "ms": ms}
    r0 = d.get("result") or {}
    r0["ms"] = ms
    return r0


def jsx(src, timeout=60):
    r = rpc("jsx.eval", {"source": src}, timeout)
    return (r.get("out") or "").strip()


def check(name, cond, detail=""):
    if cond:
        PASS[0] += 1
        print("  PASS  %-42s %s" % (name, detail))
    else:
        FAIL[0] += 1
        print("  FAIL  %-42s %s" % (name, detail))


def fresh():
    jsx("""
var old = null;
for (var i = 0; i < app.documents.length; i++) {
  if (app.documents[i].name === '%s') { old = app.documents[i]; }
}
if (old) { try { old.selection.deselect(); } catch (e) {} old.close(SaveOptions.DONOTSAVECHANGES); }
var d = app.documents.add(UnitValue(400,'px'), UnitValue(300,'px'), 72, '%s', NewDocumentMode.RGB, DocumentFill.WHITE);
var c = new SolidColor(); c.rgb.red = 30; c.rgb.green = 90; c.rgb.blue = 160;
var l = d.artLayers.add(); l.name = 'L1';
d.selection.select([[0,0],[400,0],[400,300],[0,300]]);
d.selection.fill(c); d.selection.deselect();
'SETUP|' + d.width.as('px') + 'x' + d.height.as('px') + '|ch=' + d.channels.length;
""" % (DOC, DOC), 90)


def n_channels():
    o = jsx("String(app.activeDocument.channels.length);", 30)
    try:
        return int(o)
    except Exception:
        return -1


print("=" * 96)
print("PREP")
print("=" * 96)
print(jsx("String(app.version);"))
fresh()
print("  doc=%s channels=%d" % (DOC, n_channels()))

print("=" * 96)
print("[1] add 建 Alpha")
print("=" * 96)
n0 = n_channels()
r = rpc("channel.op", {"op": "add", "name": "A1"})
check("channel.op add", r.get("ok") and "CHOP_OK|add|A1" in (r.get("out") or ""), r.get("out") or r.get("msg"))
check("通道数 +1", n_channels() == n0 + 1, "%d -> %d" % (n0, n_channels()))

print("=" * 96)
print("[2] selection.set 建选区（四点展开修复验证）")
print("=" * 96)
r = rpc("selection.set", {"bounds": [40, 40, 200, 160]})
check("selection.set ok", r.get("ok") is True, r.get("out") or r.get("reason"))
check("回读 bounds 非空", bool(r.get("bounds")), r.get("bounds"))

print("=" * 96)
print("[3] store 选区进通道")
print("=" * 96)
r = rpc("channel.op", {"op": "store", "name": "A1"})
check("channel.op store", r.get("ok") is True, r.get("out") or r.get("msg"))
stored = "40 px,40 px,200 px,160 px" in (r.get("out") or "")
check("存的是 40,40,200,160", stored, r.get("out"))

print("=" * 96)
print("[4] 清掉选区再 load 回来")
print("=" * 96)
rpc("selection.set", {"mode": "none"})
o = jsx("var d=app.activeDocument;var s='';try{s=String(d.selection.bounds)}catch(e){s='NONE'}s;", 30)
check("清干净了", o == "NONE", o)
r = rpc("channel.op", {"op": "load", "name": "A1"})
check("channel.op load", r.get("ok") is True, r.get("out") or r.get("msg"))
check("load 回来还是 40,40,200,160", "40 px,40 px,200 px,160 px" in (r.get("out") or ""), r.get("out"))

print("=" * 96)
print("[5] fill 往通道里画")
print("=" * 96)
r = rpc("channel.op", {"op": "fill", "name": "A1", "rgb": [255, 0, 0], "cover": "all"})
check("fill cover=all", r.get("ok") is True and "cover=all" in (r.get("out") or ""), r.get("out") or r.get("msg"))
# cover=all 那步结束时把选区 deselect 了，这里要重建一次，否则 cover=selection 会报没选区
rpc("selection.set", {"bounds": [60, 60, 300, 220]})
r = rpc("channel.op", {"op": "fill", "name": "A1", "hex": "#00FF00", "cover": "selection"})
check("fill cover=selection + hex", r.get("ok") is True and "rgb=0,255,0" in (r.get("out") or ""), r.get("out") or r.get("msg"))

print("=" * 96)
print("[6] selection.store 翻案（自动建通道）")
print("=" * 96)
rpc("selection.set", {"bounds": [60, 60, 300, 220]})
n0 = n_channels()
r = rpc("selection.store", {})
check("selection.store ok", r.get("ok") is True, r.get("out") or r.get("msg"))
auto = r.get("channel") or ""
check("自动建了 yg-sel-* 通道", auto.startswith("yg-sel-"), auto)
check("通道数 +1", n_channels() == n0 + 1, "%d -> %d" % (n0, n_channels()))

print("=" * 96)
print("[7] channel.list")
print("=" * 96)
r = rpc("channel.list", {})
check("channel.list ok", r.get("ok") is True, (r.get("out") or "")[:70])

print("=" * 96)
print("[8] info / remove")
print("=" * 96)
r = rpc("channel.op", {"op": "info"})
check("info", r.get("ok") is True and "CHOP_OK|info|ch=" in (r.get("out") or ""), r.get("out"))
n0 = n_channels()
r = rpc("channel.op", {"op": "remove", "name": "A1"})
check("remove A1", r.get("ok") is True, r.get("out") or r.get("msg"))
check("通道数 -1", n_channels() == n0 - 1, "%d -> %d" % (n0, n_channels()))
if auto:
    r = rpc("channel.op", {"op": "remove", "name": auto})
    check("remove 自动通道", r.get("ok") is True, r.get("out") or r.get("msg"))
check("回到 3 个组件通道", n_channels() == 3, str(n_channels()))

print("=" * 96)
print("[9] 负例")
print("=" * 96)
r = rpc("channel.op", {"op": "boom"})
check("坏 op 被拒", r.get("code") == -32602, str(r.get("msg"))[:60])
r = rpc("channel.op", {"op": "remove", "index": 0})
check("删组件通道被拒", r.get("code") == -32602 and "组件通道" in str(r.get("msg")), str(r.get("msg"))[:70])
r = rpc("channel.op", {"op": "store", "name": "根本没有这个通道"})
check("坏通道名被拒", r.get("code") == -32602 and "找不到这个通道" in str(r.get("msg")), str(r.get("msg"))[:70])
rpc("selection.set", {"mode": "none"})
r = rpc("channel.op", {"op": "add", "name": "A2"})
rpc("channel.op", {"op": "store", "name": "A2"})
r = rpc("channel.op", {"op": "store", "name": "A2"})
check("没选区时 store 被拒", r.get("code") == -32602 and "没有选区" in str(r.get("msg")), str(r.get("msg"))[:70])
rpc("channel.op", {"op": "remove", "name": "A2"})

print("=" * 96)
print("[10] 收尾")
print("=" * 96)
clean = jsx("""
var old = null;
for (var i = 0; i < app.documents.length; i++) {
  if (app.documents[i].name === '%s') { old = app.documents[i]; }
}
if (old) { try { old.selection.deselect(); } catch (e) {} old.close(SaveOptions.DONOTSAVECHANGES); }
'CLEAN';
""" % DOC, 90)
check("文档关掉", clean == "CLEAN", clean)
d = rpc("dialog.list", {})
check("没有弹框", d.get("count") == 0, "count=%s" % d.get("count"))
p = rpc("ping", {})
usable = ((p.get("channels") or {}).get("usable")) if isinstance(p.get("channels"), dict) else p.get("usable")
check("PS 还可用", bool(usable), "usable=%s" % usable)

print("=" * 96)
print("PASS %d / FAIL %d" % (PASS[0], FAIL[0]))
print("=" * 96)
sys.exit(0 if FAIL[0] == 0 else 1)
