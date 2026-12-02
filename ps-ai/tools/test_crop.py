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
    d = rpc("jsx.eval", {"jsx": src, "timeout": timeout}, timeout + 20)
    if "_transport" in d:
        return "TRANSPORT " + d["_transport"]
    if "error" in d:
        return "ERR " + str((d["error"].get("message") or ""))[:200]
    return ((d.get("result") or {}).get("out") or "").strip()


def check(name, cond, detail):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [OK]   %-32s %s" % (name, detail))
    else:
        FAIL += 1
        print("  [FAIL] %-32s %s" % (name, detail))
    R.append((name, bool(cond), detail))


def mkdoc(w=800, h=600):
    return jsx("""
var old=null;
for (var i=0;i<app.documents.length;i++){ if(app.documents[i].name==='yg-crop2'){ old=app.documents[i]; } }
if (old) { old.close(SaveOptions.DONOTSAVECHANGES); }
var d = app.documents.add(UnitValue(%d,'px'), UnitValue(%d,'px'), 72, 'yg-crop2', NewDocumentMode.RGB, DocumentFill.WHITE);
var c = new SolidColor(); c.rgb.red = 60; c.rgb.green = 140; c.rgb.blue = 200;
var l = d.artLayers.add(); l.name='BLK';
d.selection.select([[200,150],[600,150],[600,450],[200,450]]);
d.selection.fill(c); d.selection.deselect();
d.activeLayer = l;
'DOC|' + d.width.as('px') + 'x' + d.height.as('px');
""" % (w, h), 60)


def size():
    return jsx("var d=app.activeDocument; d.width.as('px')+'x'+d.height.as('px');", 30)


print("=== 1) 普通矩形裁 ===")
print(mkdoc())
r = rpc("doc.crop", {"bounds": [100, 80, 500, 400]})
res = r.get("result") or {}
check("crop bounds", res.get("ok") and "400" in (res.get("out") or ""), "%s  %d ms" % ((res.get("out") or "")[:80], r["_ms"]))

print("\n=== 2) 旋转裁 angle=15 ===")
print(mkdoc())
r = rpc("doc.crop", {"bounds": [50, 50, 400, 320], "angle": 15})
res = r.get("result") or {}
check("crop angle=15", res.get("ok") and "angle=15" in (res.get("out") or ""), "%s  %d ms" % ((res.get("out") or "")[:90], r["_ms"]))

print("\n=== 3) 完整签名 bounds+angle+width+height ===")
print(mkdoc())
r = rpc("doc.crop", {"bounds": [0, 0, 600, 400], "angle": 0, "width": 300, "height": 200})
res = r.get("result") or {}
sz = size()
check("crop 目标尺寸 300x200", res.get("ok") and sz.replace(" px", "") == "300x200", "size=%s  %d ms" % (sz, r["_ms"]))

print("\n=== 4) 按选区裁 ===")
print(mkdoc())
jsx("var d=app.activeDocument; d.selection.select([[150,120],[450,120],[450,360],[150,360]]); 'SEL_SET';", 40)
r = rpc("doc.crop", {"from": "selection"})
res = r.get("result") or {}
check("crop from=selection", res.get("ok") and "from" in res, "%s  %d ms" % ((res.get("out") or "")[:80], r["_ms"]))

print("\n=== 5) 没有选区时按选区裁 ===")
print(mkdoc())
jsx("var d=app.activeDocument; try{d.selection.deselect();}catch(e){} 'DESEL';", 40)
r = rpc("doc.crop", {"from": "selection"})
res = r.get("result") or {}
check("无选区时如实报错", res.get("ok") is False, "reason=%s" % ((res.get("reason") or "")[:70]))

print("\n=== 6) bounds 缺失时报 -32602 ===")
r = rpc("doc.crop", {})
err = r.get("error") or {}
check("缺 bounds 报 -32602", err.get("code") == -32602, "code=%s" % err.get("code"))

print("\n=== 7) doc.trim 入口拦截（不能碰 PS）===")
t0 = time.time()
r = rpc("doc.trim", {}, timeout=30)
dt = int((time.time() - t0) * 1000)
err = r.get("error") or {}
check("trim 入口拒绝且 <5s", err.get("code") == -32602 and dt < 5000,
      "code=%s %d ms msg=%s" % (err.get("code"), dt, (err.get("message") or "")[:50]))

print("\n=== 8) doc.perspective 入口拦截 ===")
t0 = time.time()
r = rpc("doc.perspective", {}, timeout=30)
dt = int((time.time() - t0) * 1000)
err = r.get("error") or {}
check("perspective 入口拒绝且 <5s", err.get("code") == -32602 and dt < 5000,
      "code=%s %d ms" % (err.get("code"), dt))

print("\n=== 9) 拒绝后 PS 还活着 ===")
p = rpc("ping", {}, timeout=15)
ch = (p.get("result") or {}).get("channels") or {}
check("ping 仍 usable", ch.get("usable") in ("generator", "panel", "com"), "usable=%s" % ch.get("usable"))

print("\n=== 收尾 ===")
out = jsx("""
var n=0;
for (var i=app.documents.length-1;i>=0;i--){ if(app.documents[i].name==='yg-crop2'){ app.documents[i].close(SaveOptions.DONOTSAVECHANGES); n++; } }
'CLOSED|'+n;
""", 60)
print(out)
dlg = rpc("dialog.list", {}, 25)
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
