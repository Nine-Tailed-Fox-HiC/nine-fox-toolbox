# -*- coding: utf-8 -*-
"""layer.trnf（ActionManager 自由变换）回归。"""
import json, urllib.request, time, sys

BASE = "http://127.0.0.1:8771/rpc"

SETUP = r'''
function __mk(name) {
  while (app.documents.length) { app.activeDocument.close(SaveOptions.DONOTSAVECHANGES); }
  var d = null;
  try {
    d = app.documents.add(UnitValue(400,'px'), UnitValue(300,'px'), 72, name,
                          NewDocumentMode.RGB, DocumentFill.WHITE);
  } catch (e1) {
    // 这一版 PS 的 documents.add 偶发抛 IOError 但文档确实建出来了，回读一次
    if (app.documents.length) { d = app.documents[app.documents.length - 1]; }
  }
  if (!d) { return 'SETUP_FAIL|no-doc'; }
  app.activeDocument = d;
  var l = null;
  try { l = d.artLayers.add(); } catch (e2) {
    if (d.artLayers.length) { l = d.artLayers[0]; }
  }
  if (!l) { return 'SETUP_FAIL|no-layer'; }
  d.activeLayer = l;
  try {
    var c = new SolidColor(); c.rgb.hexValue = "FF0000";
    d.selection.select([[100,100],[300,100],[300,200],[100,200]]);
    d.selection.fill(c);
    d.selection.deselect();
  } catch (e3) { return 'SETUP_FAIL|fill:' + e3.message; }
  return 'SETUP_OK|' + d.name + '|layers=' + d.layers.length;
}
'''


def rpc(method, params=None, timeout=120):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                      ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE, data=body,
                                headers={"Content-Type": "application/json; charset=utf-8"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    return d, int((time.time() - t0) * 1000)


def call(method, params=None, timeout=120):
    d, ms = rpc(method, params, timeout)
    if "error" in d:
        e = d["error"]
        return {"ok": False, "code": e.get("code"),
                "msg": (e.get("message") or "").replace("\n", " "), "ms": ms}
    r = d.get("result") or {}
    r["ms"] = ms
    return r


def jsx(src, timeout=60):
    return call("jsx.eval", {"source": src}, timeout)


def fresh(name):
    return jsx(SETUP + "\n__mk('" + name + "');")


def bounds():
    r = jsx("var b=app.activeDocument.activeLayer.bounds; String(Number(b[2]-b[0]))+'x'+String(Number(b[3]-b[1]));")
    return (r.get("out") or "").strip()


R = []


def ck(name, cond, detail=""):
    R.append((name, bool(cond), detail))
    print(("  OK   " if cond else "  FAIL ") + name + ("   " + detail if detail else ""))


print("=== 1) scale 50% ===")
fresh("tn1")
b0 = bounds()
r = call("layer.trnf", {"scale": 50})
b1 = bounds()
print("  ", json.dumps({k: r.get(k) for k in ("ok", "applied", "d_hist", "bounds", "unit", "reason")}, ensure_ascii=False))
print("   bounds:", b0, "->", b1, r.get("ms"), "ms")
ck("缩到一半", r.get("ok") and r.get("d_hist", 0) >= 1 and b1 == "100x50", b0 + " -> " + b1)

print("\n=== 2) scale 200% ===")
fresh("tn2")
r = call("layer.trnf", {"scale": 200})
b1 = bounds()
print("   bounds ->", b1, r.get("ms"), "ms")
ck("放大两倍", r.get("ok") and b1 == "400x200", b1)

print("\n=== 3) 非等比 300/50 ===")
fresh("tn3")
r = call("layer.trnf", {"scale_x": 300, "scale_y": 50})
b1 = bounds()
print("   bounds ->", b1, r.get("ms"), "ms")
ck("非等比", r.get("ok") and b1 == "600x50", b1)

print("\n=== 4) 绝对像素 400x100 ===")
fresh("tn4")
r = call("layer.trnf", {"width": 400, "height": 100})
b1 = bounds()
print("  ", json.dumps({k: r.get(k) for k in ("ok", "applied", "unit", "bounds")}, ensure_ascii=False))
ck("绝对尺寸", r.get("ok") and b1 == "400x100", b1)

print("\n=== 5) 只给 width=300（按比例算 height）===")
fresh("tn5")
r = call("layer.trnf", {"width": 300})
b1 = bounds()
print("  ", json.dumps({k: r.get(k) for k in ("ok", "applied", "unit")}, ensure_ascii=False), "->", b1)
ck("只给宽，高按 2:1 算成 150", r.get("ok") and b1 == "300x150", b1)

print("\n=== 6) 只给 height=50（按比例算 width）===")
fresh("tn6")
r = call("layer.trnf", {"height": 50})
b1 = bounds()
print("  ", json.dumps({k: r.get(k) for k in ("ok", "applied", "unit")}, ensure_ascii=False), "->", b1)
ck("只给高，宽按 2:1 算成 100", r.get("ok") and b1 == "100x50", b1)

print("\n=== 7) rotate 30° ===")
fresh("tn7")
r = call("layer.trnf", {"rotate": 30})
b1 = bounds()
print("   bounds ->", b1, r.get("ms"), "ms")
ck("旋转生效（bounds 变宽变高）", r.get("ok") and b1 != "200x100", b1)

print("\n=== 8) 平移 dx=50 dy=30 ===")
fresh("tn8")
p0 = jsx("app.activeDocument.activeLayer.bounds[0].as('px')+','+app.activeDocument.activeLayer.bounds[1].as('px');").get("out")
r = call("layer.trnf", {"dx": 50, "dy": 30})
p1 = jsx("app.activeDocument.activeLayer.bounds[0].as('px')+','+app.activeDocument.activeLayer.bounds[1].as('px');").get("out")
print("   左上角:", p0, "->", p1, r.get("ms"), "ms")
ck("平移生效", r.get("ok") and p1 == "150,130", "%s -> %s" % (p0, p1))

print("\n=== 9) 组合 50% + 45° + (20,10) ===")
fresh("tn9")
r = call("layer.trnf", {"scale": 50, "rotate": 45, "dx": 20, "dy": 10})
b1 = bounds()
print("  ", json.dumps({k: r.get(k) for k in ("ok", "applied", "bounds")}, ensure_ascii=False)[:220])
ck("三项同时生效", r.get("ok") and "Wdth" in str(r.get("applied")) and "Angl" in str(r.get("applied")) and "Ofst" in str(r.get("applied")), b1)

print("\n=== 10) 空层 ===")
fresh("tn10")
jsx("app.activeDocument.artLayers.add(); 'BLANK';")
r = call("layer.trnf", {"scale": 50})
print("  ", json.dumps({k: r.get(k) for k in ("ok", "code", "msg")}, ensure_ascii=False)[:200])
ck("空层报人话（不是卡死）", r.get("code") in (-32602, -32603) and "空" in str(r.get("msg")), str(r.get("msg"))[:60])

print("\n=== 11) 背景层 ===")
fresh("tn11")
jsx("app.activeDocument.activeLayer = app.activeDocument.layers[app.activeDocument.layers.length-1]; 'BGSEL';")
r = call("layer.trnf", {"scale": 50})
print("  ", json.dumps({k: r.get(k) for k in ("ok", "code", "msg")}, ensure_ascii=False)[:200])
ck("背景层报人话", r.get("code") in (-32602, -32603), str(r.get("msg"))[:60])

print("\n=== 12) 文字层 ===")
fresh("tn12")
jsx("var t=app.activeDocument.artLayers.add(); t.kind=LayerKind.TEXT; t.textItem.contents='Hi'; t.textItem.size=UnitValue(48,'pt'); t.textItem.position=[UnitValue(80,'px'),UnitValue(150,'px')]; 'TXT';")
r = call("layer.trnf", {"scale": 150})
print("  ", json.dumps({k: r.get(k) for k in ("ok", "applied", "bounds")}, ensure_ascii=False)[:180])
ck("文字层能变换", r.get("ok") and r.get("d_hist", 0) >= 1)

print("\n=== 13) 参数校验 ===")
r = call("layer.trnf", {})
ck("什么都不给 -> -32602", r.get("code") == -32602, str(r.get("msg"))[:50])
r = call("layer.trnf", {"scale": -50})
ck("负数 -> -32602", r.get("code") == -32602, str(r.get("msg"))[:50])
r = call("layer.trnf", {"width": 0})
ck("width=0 -> -32602", r.get("code") == -32602, str(r.get("msg"))[:50])
r = call("layer.trnf", {"scale": 50, "name": "根本没有这一层"})
ck("层名不存在 -> 报错", r.get("ok") is False, str(r.get("msg"))[:60])

print("\n=== 14) 收尾 ===")
r = jsx("while(app.documents.length){app.activeDocument.close(SaveOptions.DONOTSAVECHANGES);} 'CLEAN';")
ck("关文档", r.get("out") == "CLEAN", str(r.get("out")))
h = call("ping")
ck("PS 仍可用", (h.get("channels") or {}).get("usable") == "generator", str((h.get("channels") or {}).get("usable")))

print("\n" + "=" * 50)
ok = sum(1 for _, c, _ in R if c)
bad = len(R) - ok
print("通过 %d / 失败 %d" % (ok, bad))
sys.exit(0 if bad == 0 else 1)
