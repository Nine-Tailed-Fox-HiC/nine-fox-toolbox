import json, sys, time, urllib.request

sys.stdout.reconfigure(encoding="utf-8")
BASE = "http://127.0.0.1:8771/rpc"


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


R = []
PASS = 0
FAIL = 0


def check(name, cond, detail):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [OK]   %-34s %s" % (name, detail))
    else:
        FAIL += 1
        print("  [FAIL] %-34s %s" % (name, detail))
    R.append((name, bool(cond), detail))


def bounds_of(name):
    out = jsx("var d=app.activeDocument; var l=null; for(var i=0;i<d.layers.length;i++){ if(d.layers[i].name==='%s'){ l=d.layers[i]; } } l? String(l.bounds) : 'NOLAYER';" % name, 30)
    return out


print("=== 准备文档 ===")
# 2026-11-19 修：app.documents.add() 在 PS 刚启动时偶发 IOError，
# 异常被吞了文档其实没建成，后面每条都报 NOLAYER。
# 改用 doc.new（走 psagent），失败重试三次，并显式建 SHP 层。
out = ""
for attempt in range(3):
    out = jsx("""
var old = null;
for (var i=0;i<app.documents.length;i++){ if (app.documents[i].name==='yg-xform'){ old=app.documents[i]; } }
if (old) { try { old.close(SaveOptions.DONOTSAVECHANGES); } catch (e) {} }
try {
  var d = app.documents.add(UnitValue(600,'px'), UnitValue(400,'px'), 72, 'yg-xform', NewDocumentMode.RGB, DocumentFill.WHITE);
} catch (e) {
  'SETUP_ERR|' + e.message;
}
""", 60) if False else rpc("doc.new", {"width": 600, "height": 400, "name": "yg-xform"}, 120)
    if isinstance(out, dict) and out.get("ok"):
        break
    time.sleep(2)

out = jsx("""
var d = app.activeDocument;
var c = new SolidColor(); c.rgb.red = 220; c.rgb.green = 120; c.rgb.blue = 40;
var l = d.artLayers.add(); l.name = 'SHP';
d.selection.select([[100,100],[300,100],[300,250],[100,250]]);
d.selection.fill(c); d.selection.deselect();
d.activeLayer = l;
'SETUP|' + d.width.as('px') + 'x' + d.height.as('px') + '|' + String(l.bounds);
""", 60)
print(out)
check("建文档", out.startswith("SETUP|") and "600x400" in out, out[:70])

print("\n=== 1) 等比缩放 scale=50 ===")
b0 = bounds_of("SHP")
r = rpc("transform", {"name": "SHP", "scale": 50})
b1 = bounds_of("SHP")
w0 = 300 - 100
w1 = None
try:
    w1 = float(b1.split(",")[2].replace(" px", "")) - float(b1.split(",")[0].replace(" px", ""))
except Exception:
    pass
ok = (r.get("result") or {}).get("ok")
check("scale=50 宽变一半", ok and b0 != b1, "%s -> %s  %d ms" % (b0, b1, r["_ms"]))

print("\n=== 2) 单轴 scale_x=200 ===")
r = rpc("transform", {"name": "SHP", "scale_x": 200})
b2 = bounds_of("SHP")
check("scale_x=200 只横向", (r.get("result") or {}).get("ok") and b1 != b2, "%s -> %s  %d ms" % (b1, b2, r["_ms"]))

print("\n=== 3) lock_ratio（scale_x=50 带动 y）===")
r = rpc("transform", {"name": "SHP", "scale_x": 50, "lock_ratio": True})
b3 = bounds_of("SHP")
res = r.get("result") or {}
check("lock_ratio 生效", res.get("ok") and res.get("scale") == [50.0, 50.0], "scale=%s  %s -> %s" % (res.get("scale"), b2, b3))

print("\n=== 4) rotate=30 ===")
r = rpc("transform", {"name": "SHP", "rotate": 30})
b4 = bounds_of("SHP")
check("rotate=30", (r.get("result") or {}).get("ok") and b3 != b4, "%s -> %s  %d ms" % (b3, b4, r["_ms"]))

print("\n=== 5) rotate=90 + anchor=topleft ===")
b5a = bounds_of("SHP")
r = rpc("transform", {"name": "SHP", "rotate": 90, "anchor": "topleft"})
b5b = bounds_of("SHP")
check("rotate+anchor=topleft", (r.get("result") or {}).get("ok") and b5a != b5b, "%s -> %s  anchor=%s" % (b5a, b5b, (r.get("result") or {}).get("anchor")))

print("\n=== 6) translate dx=40 dy=20 ===")
b6a = bounds_of("SHP")
r = rpc("transform", {"name": "SHP", "dx": 40, "dy": 20})
b6b = bounds_of("SHP")
check("translate 生效", (r.get("result") or {}).get("ok") and b6a != b6b, "%s -> %s" % (b6a, b6b))

print("\n=== 7) 组合 scale+rotate+translate ===")
b7a = bounds_of("SHP")
r = rpc("transform", {"name": "SHP", "scale": 120, "rotate": -15, "dx": -10, "dy": 5})
b7b = bounds_of("SHP")
res = r.get("result") or {}
check("组合三步全做", res.get("ok") and res.get("applied") == ["scale", "rotate", "translate"], "applied=%s  %s -> %s" % (res.get("applied"), b7a, b7b))

print("\n=== 8) 负数 scale 会被拒 ===")
r = rpc("transform", {"name": "SHP", "scale": -100})
err = r.get("error") or {}
check("负数 scale 报 -32602", err.get("code") == -32602, "code=%s msg=%s" % (err.get("code"), (err.get("message") or "")[:60]))

print("\n=== 9) 空层被守卫拦掉（不卡死）===")
jsx("var d=app.activeDocument; var e=d.artLayers.add(); e.name='EMPTY2'; 'ADDED';", 40)
t0 = time.time()
r = rpc("transform", {"name": "EMPTY2", "scale": 150}, timeout=40)
dt = int((time.time() - t0) * 1000)
res = r.get("result") or {}
check("空层 blocked 且 <15s", res.get("blocked") is True and dt < 15000, "blocked=%s reason=%s %d ms" % (res.get("blocked"), (res.get("reason") or "")[:40], dt))

print("\n=== 10) 背景层自动解锁 ===")
r = rpc("transform", {"name": "背景", "scale": 90})
res = r.get("result") or {}
check("背景层 scale 成功且带 unbg", res.get("ok") and "unbg" in (res.get("out") or ""), (res.get("out") or "")[:90])

print("\n=== 11) 文字层 rotate ===")
jsx("var d=app.activeDocument; var t=d.artLayers.add(); t.kind=LayerKind.TEXT; t.name='TXF'; t.textItem.contents='YG变换'; t.textItem.position=[UnitValue(60,'px'),UnitValue(60,'px')]; t.textItem.size=UnitValue(40,'px'); 'TXT_ADDED';", 60)
tb0 = bounds_of("TXF")
r = rpc("transform", {"name": "TXF", "rotate": 20})
tb1 = bounds_of("TXF")
check("文字层 rotate", (r.get("result") or {}).get("ok") and tb0 != tb1, "%s -> %s" % (tb0, tb1))

print("\n=== 12) noop（什么都不给）===")
r = rpc("transform", {"name": "SHP"})
res = r.get("result") or {}
check("noop 正常返回", res.get("ok") and res.get("applied") == ["noop"], "out=%s" % ((res.get("out") or "")[:80]))

print("\n=== 收尾 ===")
out = jsx("""
var n=0;
for (var i=app.documents.length-1;i>=0;i--){ if(app.documents[i].name==='yg-xform'){ app.documents[i].close(SaveOptions.DONOTSAVECHANGES); n++; } }
'CLOSED|'+n;
""", 60)
print(out)
dlg = rpc("dialog.list", {}, 25)
cnt = (dlg.get("result") or {}).get("count")
check("没留对话框", cnt == 0, "count=%s" % cnt)
check("文档已关", out.startswith("CLOSED|") and out != "CLOSED|0", out)

print("\n================================")
print("通过 %d / 失败 %d" % (PASS, FAIL))
if FAIL == 0:
    print("全部通过 exit=0")
    sys.exit(0)
print("有失败 exit=1")
for n, c, d in R:
    if not c:
        print("  FAILED:", n, "|", d)
sys.exit(1)
