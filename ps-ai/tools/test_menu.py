# -*- coding: utf-8 -*-
"""四个新方法回归：layer.menu / color.read / history.list / panel.ui"""
import json
import sys
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")

BASE = "http://127.0.0.1:8771"
ok = 0
bad = 0


def rpc(method, params=None, timeout=60):
    body = json.dumps({"jsonrpc": "2.0", "id": None, "method": method,
                       "params": params or {}}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + "/rpc", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    return d.get("result") if isinstance(d.get("result"), dict) else d


def check(tag, want_ok, fn):
    global ok, bad
    import time
    t0 = time.time()
    r = fn()
    ms = int((time.time() - t0) * 1000)
    good = (r.get("ok") is True) if want_ok else (r.get("ok") is False or "error" in r)
    if good:
        ok += 1
        print("PASS %-26s %5d ms  %s" % (tag, ms, str(r)[:170]))
    else:
        bad += 1
        print("FAIL %-26s %5d ms  %s" % (tag, ms, str(r)[:300]))


# ---------- 建文档
r = rpc("doc.new", {"name": "t-menu", "width": 500, "height": 400})
print("建文档:", str(r)[:120])
r = rpc("jsx.eval", {"jsx": """
var d = app.activeDocument;
var a = d.artLayers.add(); a.name = '像素层';
var b = d.artLayers.add(); b.name = '像素层2';
var t = d.artLayers.add(); t.name = '文字层'; t.kind = LayerKind.TEXT;
t.textItem.contents = 'MENU'; t.textItem.size = 40;
'BUILD|layers=' + d.layers.length;
"""})
print("造层:", (r.get("out") or "").strip())

# ---------- layer.menu
check("menu rasterize 文字层", True, lambda: rpc("layer.menu", {"op": "rasterize", "name": "文字层"}))
check("menu rasterize type=shape", True, lambda: rpc("layer.menu", {"op": "rasterize", "name": "像素层", "type": "shape"}))
check("menu rasterize type=坏值", False, lambda: rpc("layer.menu", {"op": "rasterize", "type": "texttoproperty"}))
check("menu clip on", True, lambda: rpc("layer.menu", {"op": "clip", "name": "像素层2", "on": True}))
check("menu clip off", True, lambda: rpc("layer.menu", {"op": "clip", "name": "像素层2", "on": False}))
check("menu revealAll", True, lambda: rpc("layer.menu", {"op": "revealAll"}))
check("menu 不认识的 op", False, lambda: rpc("layer.menu", {"op": "frobnicate"}))
check("menu 不给 op", False, lambda: rpc("layer.menu", {}))
check("menu 层名不存在", False, lambda: rpc("layer.menu", {"op": "clip", "name": "根本没有"}))

# ---------- color.read
check("color.read", True, lambda: rpc("color.read", {}))
r = rpc("color.read", {})
print("   fg=%s bg=%s fg_hex=%s" % (r.get("fg"), r.get("bg"), r.get("fg_hex")))

# color.set 之后读回
rpc("color.set", {"hex": "11AA33", "which": "foreground"})
r2 = rpc("color.read", {})
if r2.get("fg_hex") == "11AA33":
    ok += 1
    print("PASS %-26s  设置后读回一致 11AA33" % "color.read 跨方法校验")
else:
    bad += 1
    print("FAIL %-26s  期望 11AA33，读回 %s" % ("color.read 跨方法校验", r2.get("fg_hex")))
rpc("color.set", {"hex": "000000", "which": "foreground"})

# ---------- history.list
check("history.list", True, lambda: rpc("history.list", {}))
r = rpc("history.list", {})
print("   count=%s active=%s active_name=%s" % (r.get("count"), r.get("active"), r.get("active_name")))
if isinstance(r.get("states"), list) and len(r["states"]) > 3:
    ok += 1
    print("PASS %-26s  states 列表 %d 条，前三条 %s" % ("history.list 结构", len(r["states"]),
          [s["name"] for s in r["states"][:3]]))
else:
    bad += 1
    print("FAIL %-26s  states=%s" % ("history.list 结构", r.get("states")))

# ---------- panel.ui
check("panel.ui 入口拒绝", False, lambda: rpc("panel.ui", {}))

# ---------- 收尾：mergeVisible / flatten 在另一份文档上测（会毁层）
rpc("jsx.eval", {"jsx": """
var n = 0;
for (var i = app.documents.length - 1; i >= 0; i--) {
  if (app.documents[i].name === 't-menu2') { app.documents[i].close(SaveOptions.DONOTSAVECHANGES); }
}
var d = app.documents.add(300, 200, 72, 't-menu2');
d.artLayers.add(); d.artLayers.add(); d.artLayers.add();
'doc2 layers=' + d.layers.length;
"""})
check("menu mergeVisible", True, lambda: rpc("layer.menu", {"op": "mergeVisible"}))
r = rpc("layer.menu", {"op": "mergeVisible"})
print("   合并后 layers_before=%s layers_after=%s" % (r.get("layers_before"), r.get("layers_after")))
rpc("jsx.eval", {"jsx": "var d=app.activeDocument; d.artLayers.add(); d.artLayers.add(); 're='+d.layers.length;"})
check("menu flatten", True, lambda: rpc("layer.menu", {"op": "flatten"}))

# ---------- 清理
r = rpc("jsx.eval", {"jsx": """
var n = 0;
for (var i = app.documents.length - 1; i >= 0; i--) {
  var nm = app.documents[i].name;
  if (nm === 't-menu' || nm === 't-menu2') {
    try { app.documents[i].close(SaveOptions.DONOTSAVECHANGES); n++; } catch (e) {}
  }
}
'CLOSED:' + n + '|LEFT:' + app.documents.length;
"""})
print("清理:", (r.get("out") or "").strip())

p = rpc("ping", {})
dl = rpc("dialog.list", {})
print("ping usable=%s | dialog count=%s" % ((p.get("channels") or {}).get("usable"), dl.get("count")))
if dl.get("count") == 0:
    ok += 1
    print("PASS %-26s" % "收尾无弹框")
else:
    bad += 1
    print("FAIL %-26s 有 %s 个弹框" % ("收尾无弹框", dl.get("count")))

print()
print("=" * 50)
print("通过 %d / 失败 %d" % (ok, bad))
sys.exit(0 if bad == 0 else 1)
