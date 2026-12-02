import json, sys, time, urllib.request

sys.stdout.reconfigure(encoding="utf-8")
BASE = "http://127.0.0.1:8771/rpc"
PASS = 0
FAIL = 0
R = []


def rpc(method, params=None, timeout=60):
    body = json.dumps({"method": method, "params": params or {}}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE, data=body, headers={"Content-Type": "application/json; charset=utf-8"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
            d["_ms"] = int((time.time() - t0) * 1000)
            return d
    except Exception as e:
        return {"_transport": "%s: %s" % (type(e).__name__, e), "_ms": int((time.time() - t0) * 1000)}


def jsx(src, timeout=40):
    d = rpc("jsx.eval", {"jsx": src, "timeout": timeout}, timeout + 25)
    if "_transport" in d:
        return "TRANSPORT " + d["_transport"]
    if "error" in d:
        return "ERR " + str((d["error"].get("message") or ""))[:200]
    return ((d.get("result") or {}).get("out") or "").strip()


def check(name, cond, detail):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [OK]   %-30s %s" % (name, detail))
    else:
        FAIL += 1
        print("  [FAIL] %-30s %s" % (name, detail))
    R.append((name, bool(cond), detail))


def reset_sel():
    # 2026-11-25 修：原来直接用 app.activeDocument，如果别的进程（另一个回归、
    # 或手工探针）把活动文档切走了，这里就会作用在错的文档上，报 no-selection
    # 或者把选区建到别人文档里。改成按名字认 yg-sr，认不到才退回 activeDocument。
    return jsx("""
var d=null;
for (var i=0;i<app.documents.length;i++){ if(app.documents[i].name==='yg-sr'){ d=app.documents[i]; } }
if (!d) { d=app.activeDocument; }
app.activeDocument = d;
try { d.selection.deselect(); } catch(e0) {}
d.selection.select([[150,120],[450,120],[450,300],[150,300]]);
'SEL_SET|' + d.name;
""", 60)


print("=== 建文档 ===")
# 2026-11-25 修：本构建的 app.documents.add 偶发抛 IOError「发生了常规 Photoshop 错误」
# 却把文档建出来了；裸 jsx 建文档时 d 是 undefined，后面全挂。
# 改成先走 doc.new（方法内部有「回读文档数」兜底），失败再裸 jsx 兜一次。
_setup_ok = False
for _try in range(3):
    _r = (rpc("doc.new", {"width": 600, "height": 400, "name": "yg-sr"}, 180).get("result") or {})
    if _r.get("ok"):
        _setup_ok = True
        print("  doc.new   %s" % (_r.get("out") or _r.get("note") or "")[:90])
        break
    time.sleep(1.5)
if not _setup_ok:
    print("  doc.new 三次都没成，改裸 jsx 兜一次")
    print("  " + jsx("""
try { var d = app.documents.add(UnitValue(600,'px'), UnitValue(400,'px'), 72, 'yg-sr', NewDocumentMode.RGB, DocumentFill.WHITE); }
catch (e) { var d = app.activeDocument; }
if (d) { 'SETUP|' + d.name + '|' + d.width.as('px') + 'x' + d.height.as('px'); } else { 'SETUP_FAIL|no-doc'; }
""", 60))

print(jsx("""
var d=null;
for (var i=0;i<app.documents.length;i++){ if(app.documents[i].name==='yg-sr'){ d=app.documents[i]; } }
if (!d) { 'PREP_FAIL|no-doc'; } else {
app.activeDocument = d;
var c = new SolidColor(); c.rgb.red = 40; c.rgb.green = 120; c.rgb.blue = 200;
var l = null;
try { l = d.artLayers.add(); l.name='L1'; } catch (e3) { if (d.artLayers.length) { l = d.artLayers[0]; } }
if (!l) { 'PREP_FAIL|no-layer'; } else {
try { d.selection.select([[100,80],[500,80],[500,320],[100,320]]); d.selection.fill(c); d.selection.deselect(); } catch (e4) {}
try { d.activeLayer = l; } catch (e5) {}
'PREP_OK|' + d.name + '|' + d.width.as('px') + 'x' + d.height.as('px') + '|layers=' + d.artLayers.length;
} }
""", 60))

print("\n=== 1) feather ===")
reset_sel()
r = rpc("selection.refine", {"op": "feather", "radius": 8})
res = r.get("result") or {}
check("feather 8", res.get("ok") and res.get("op") == "feather", "%s  %d ms" % ((res.get("out") or res.get("reason") or "")[:75], r["_ms"]))

print("\n=== 2) expand ===")
reset_sel()
r = rpc("selection.refine", {"op": "expand", "radius": 12})
res = r.get("result") or {}
check("expand 12", res.get("ok"), "%s  %d ms" % ((res.get("out") or res.get("reason") or "")[:75], r["_ms"]))

print("\n=== 3) contract ===")
reset_sel()
r = rpc("selection.refine", {"op": "contract", "radius": 12})
res = r.get("result") or {}
check("contract 12", res.get("ok"), "%s  %d ms" % ((res.get("out") or res.get("reason") or "")[:75], r["_ms"]))

print("\n=== 4) smooth ===")
reset_sel()
r = rpc("selection.refine", {"op": "smooth", "radius": 6})
res = r.get("result") or {}
check("smooth 6", res.get("ok"), "%s  %d ms" % ((res.get("out") or res.get("reason") or "")[:75], r["_ms"]))

print("\n=== 5) grow（扩展色彩范围）===")
jsx("var d=app.activeDocument; try{d.selection.deselect();}catch(e){} "
    "d.selection.select([[101,81],[102,81],[102,82],[101,82]]); 'SEL1PX';", 40)
r = rpc("selection.refine", {"op": "grow", "radius": 20, "contiguous": True})
res = r.get("result") or {}
check("grow 20 连续", res.get("ok"), "%s  %d ms" % ((res.get("out") or res.get("reason") or "")[:75], r["_ms"]))

print("\n=== 6) similar（相似）===")
jsx("var d=app.activeDocument; try{d.selection.deselect();}catch(e){} "
    "d.selection.select([[101,81],[102,81],[102,82],[101,82]]); 'SEL1PX';", 40)
r = rpc("selection.refine", {"op": "similar", "radius": 20})
res = r.get("result") or {}
check("similar 20", res.get("ok"), "%s  %d ms" % ((res.get("out") or res.get("reason") or "")[:75], r["_ms"]))

print("\n=== 7) translate（平移边界）===")
reset_sel()
r = rpc("selection.refine", {"op": "translate", "dx": 10, "dy": 5})
res = r.get("result") or {}
check("translate 10,5", res.get("ok"), "%s  %d ms" % ((res.get("out") or res.get("reason") or "")[:75], r["_ms"]))

print("\n=== 8) 无选区时必须快速报错，不能卡死 ===")
jsx("var d=app.activeDocument; try{d.selection.deselect();}catch(e){} 'DESEL';", 40)
t0 = time.time()
r = rpc("selection.refine", {"op": "feather", "radius": 5}, timeout=60)
dt = int((time.time() - t0) * 1000)
res = r.get("result") or {}
check("无选区 <10s 报 SEL_EMPTY", res.get("no_selection") and dt < 10000,
      "no_selection=%s %d ms" % (res.get("no_selection"), dt))
p = rpc("ping", {}, 20)
ch = (p.get("result") or {}).get("channels") or {}
check("无选区后 PS 还活着", ch.get("usable") in ("generator", "panel", "com"), "usable=%s" % ch.get("usable"))

print("\n=== 9) op 不认识 → -32602 ===")
r = rpc("selection.refine", {"op": "border", "radius": 4})
err = r.get("error") or {}
check("border 被拒 -32602", err.get("code") == -32602, "code=%s msg=%s" % (err.get("code"), (err.get("message") or "")[:55]))

print("\n=== 10) 选区转路径 ===")
reset_sel()
r = rpc("selection.toPath", {"tolerance": 1})
res = r.get("result") or {}
check("selection.toPath", res.get("ok"), "%s  %d ms" % ((res.get("out") or res.get("reason") or "")[:75], r["_ms"]))

print("\n=== 11) 路径转选区 ===")
r = rpc("path.toSelection", {"index": -1, "tolerance": 1})
res = r.get("result") or {}
check("path.toSelection", res.get("ok"), "%s  %d ms" % ((res.get("out") or res.get("reason") or "")[:75], r["_ms"]))

print("\n=== 12) 选区填充 ===")
reset_sel()
r = rpc("selection.paint", {"mode": "fill", "color": "FF6600"})
res = r.get("result") or {}
check("paint fill", res.get("ok") and res.get("color") == "#FF6600", "%s  %d ms" % ((res.get("out") or res.get("reason") or "")[:75], r["_ms"]))

print("\n=== 13) 选区描边 ===")
reset_sel()
r = rpc("selection.paint", {"mode": "stroke", "color": "000000", "width": 3, "location": "inside"})
res = r.get("result") or {}
check("paint stroke", res.get("ok") and res.get("location") == "inside", "%s  %d ms" % ((res.get("out") or res.get("reason") or "")[:75], r["_ms"]))

print("\n=== 14) 坏颜色 → -32602 ===")
r = rpc("selection.paint", {"mode": "fill", "color": "ZZZZZZ"})
err = r.get("error") or {}
check("坏颜色被拒", err.get("code") == -32602, "code=%s" % err.get("code"))

print("\n=== 15) 没有路径时 path.toSelection ===")
jsx("var d=app.activeDocument; for (var i=d.pathItems.length-1;i>=0;i--){ try{ d.pathItems[i].remove(); }catch(e){} } 'PATHS_CLEAR';", 60)
r = rpc("path.toSelection", {"index": 0})
res = r.get("result") or {}
check("没有路径时如实报错", res.get("ok") is False, "reason=%s" % ((res.get("reason") or "")[:60]))

print("\n=== 收尾 ===")
out = jsx("""
var n=0;
for (var i=app.documents.length-1;i>=0;i--){ if(app.documents[i].name==='yg-sr'){ try{app.documents[i].selection.deselect();}catch(e){} app.documents[i].close(SaveOptions.DONOTSAVECHANGES); n++; } }
'CLOSED|'+n;
""", 60)
print(out)
dlg = rpc("dialog.list", {}, 30)
cnt = (dlg.get("result") or {}).get("count")
check("没留对话框", cnt == 0, "count=%s" % cnt)
check("文档已关", out.startswith("CLOSED|1"), out)

print("\n================================")
print("通过 %d / 失败 %d" % (PASS, FAIL))
if FAIL == 0:
    print("全部通过 exit=0")
    sys.exit(0)
for n, c, d in R:
    if not c:
        print("  FAILED:", n, "|", d)
sys.exit(1)
