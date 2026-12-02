# -*- coding: utf-8 -*-
"""selection.border 回归 —— 11 项。"""
import json
import re
import time
import urllib.request

RPC = "http://127.0.0.1:8771/rpc"
_id = [0]
PASS = 0
FAIL = 0


def rpc(m, p=None, t=180):
    _id[0] += 1
    b = json.dumps({"jsonrpc": "2.0", "id": _id[0], "method": m, "params": p or {}},
                   ensure_ascii=False).encode()
    q = urllib.request.Request(RPC, data=b, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(q, timeout=t) as r:
            d = json.loads(r.read().decode())
    except Exception as e:
        return {"ok": False, "err": "HTTP %s" % e}
    if "error" in d:
        return {"ok": False, "code": d["error"].get("code"), "msg": d["error"].get("message")}
    return d.get("result") or {}


def jsx(src, t=120):
    r = rpc("jsx.eval", {"source": src}, t)
    return (r.get("out") or "").strip()


def ok(name, cond, info=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS  %-40s %s" % (name, info))
    else:
        FAIL += 1
        print("FAIL  %-40s %s" % (name, info))


def get_bounds():
    o = jsx("""
var d = app.activeDocument; var b = '';
try { b = String(d.selection.bounds); } catch (e) { b = 'NONE'; }
b;
""", 60)
    return o


def num_bounds(o):
    """'32 px,32 px,268 px,168 px' -> (32.0,32.0,268.0,168.0)"""
    v = [float(x) for x in re.findall(r"(-?\d+(?:\.\d+)?)", o)]
    return tuple(v[:4]) if len(v) >= 4 else None


print("=" * 100)
print("selection.border 回归")
print("=" * 100)

r = rpc("ping")
print("usable:", (r.get("channels") or {}).get("usable"), "| ps:", (r.get("channels") or {}).get("generator_info", {}).get("ps"))

# ---------- PREP ----------
jsx("""
var old = null;
for (var i = 0; i < app.documents.length; i++) {
  if (app.documents[i].name === 'yg-brd') { old = app.documents[i]; }
}
if (old) { old.close(SaveOptions.DONOTSAVECHANGES); }
var d = app.documents.add(UnitValue(300,'px'), UnitValue(200,'px'), 72, 'yg-brd', NewDocumentMode.RGB, DocumentFill.WHITE);
var c = new SolidColor(); c.rgb.red = 200; c.rgb.green = 100; c.rgb.blue = 50;
var l = d.artLayers.add(); l.name = 'BRD';
d.selection.select([[20,20],[280,20],[280,180],[20,180]]);
d.selection.fill(c); d.selection.deselect();
'SETUP';
""", 90)
ok("1 PREP 建文档", jsx("String(app.activeDocument.name)") == "yg-brd")

# ---------- 2 width=8 基本用法 ----------
r = rpc("selection.set", {"bounds": [40, 40, 260, 160]})
ok("2 selection.set 四点", r.get("ok") is True and "40 px" in (r.get("bounds") or ""), r.get("bounds"))
r = rpc("selection.border", {"width": 8})
b1 = num_bounds(get_bounds())
ok("3 border width=8 往外扩 8", r.get("ok") is True and b1 == (32.0, 32.0, 268.0, 168.0), "%s 实际=%s" % (r.get("bounds"), b1))

# ---------- 4 width=20 ----------
rpc("selection.set", {"bounds": [60, 50, 240, 150]})
r = rpc("selection.border", {"width": 20})
b2 = num_bounds(get_bounds())
ok("4 border width=20", r.get("ok") is True and b2 == (40.0, 30.0, 260.0, 170.0), "实际=%s" % (b2,))

# ---------- 5-7 location 三种写法，结果应与不给一样 ----------
locres = {}
for loc in ("inside", "outside", "center"):
    rpc("selection.set", {"bounds": [40, 40, 260, 160]})
    r = rpc("selection.border", {"width": 8, "location": loc})
    locres[loc] = num_bounds(get_bounds())
same = all(v == (32.0, 32.0, 268.0, 168.0) for v in locres.values())
ok("5-7 location 三值结果一致", same, str(locres))

# ---------- 8 别名 w ----------
rpc("selection.set", {"bounds": [40, 40, 260, 160]})
r = rpc("selection.border", {"w": 10})
b3 = num_bounds(get_bounds())
ok("8 别名 w 生效", r.get("ok") is True and b3 == (30.0, 30.0, 270.0, 170.0), "实际=%s" % (b3,))

# ---------- 9 负例：width=0 ----------
r = rpc("selection.border", {"width": 0})
ok("9 width=0 拒绝", r.get("code") == -32602, str(r.get("msg"))[:70])

# ---------- 10 负例：width 缺 ----------
r = rpc("selection.border", {})
ok("10 width 缺 拒绝", r.get("code") == -32602, str(r.get("msg"))[:70])

# ---------- 11 负例：坏 location ----------
r = rpc("selection.border", {"width": 5, "location": "侧边"})
ok("11 坏 location 拒绝", r.get("code") == -32602, str(r.get("msg"))[:70])

# ---------- 12 没选区时 ----------
jsx("try { app.activeDocument.selection.deselect(); 'DS'; } catch (e) { 'DS-ERR'; }", 60)
gone = get_bounds()
r = rpc("selection.border", {"width": 5})
ok("12 没选区时如实报错", gone == "NONE" and (bool(r.get("code")) or r.get("ok") is False),
   "deselect后bounds=%s / border=%s" % (gone, str(r.get("msg") or r.get("out"))[:60]))

# ---------- 13 历史栈确有记录 ----------
rpc("selection.set", {"bounds": [40, 40, 260, 160]})
h0 = rpc("history.list").get("count")
rpc("selection.border", {"width": 6})
h1 = rpc("history.list").get("count")
lst = rpc("history.list", {}).get("states") or []
lastname = lst[-1]["name"] if lst else ""
ok("13 历史栈增长且名字对", h1 > h0 and ("边界" in lastname), "%s -> %s last=%s" % (h0, h1, lastname))

# ---------- 14 收尾 ----------
jsx("""
var old = null;
for (var i = 0; i < app.documents.length; i++) {
  if (app.documents[i].name === 'yg-brd') { old = app.documents[i]; }
}
if (old) { old.close(SaveOptions.DONOTSAVECHANGES); 'CLOSED'; } else { 'NO-DOC'; }
""", 60)
dcount = rpc("dialog.list").get("count")
usable = (rpc("ping").get("channels") or {}).get("usable")
ok("14 收尾零弹框", dcount == 0 and usable == "generator", "dialogs=%s usable=%s" % (dcount, usable))

print("=" * 100)
print("PASS %d / FAIL %d" % (PASS, FAIL))
print("=" * 100)
