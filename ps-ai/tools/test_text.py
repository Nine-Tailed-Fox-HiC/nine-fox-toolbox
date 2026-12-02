# -*- coding: utf-8 -*-
"""text.style / font.list 回归测试（16 项）。用法：python test_text.py [--port 8771]"""
import json, sys, time, urllib.request

PORT = 8771
for i, a in enumerate(sys.argv):
    if a == "--port" and i + 1 < len(sys.argv):
        PORT = int(sys.argv[i + 1])
RPC = "http://127.0.0.1:%d/rpc" % PORT

ok_n = 0
fail_n = 0


def call(method, params=None, timeout=90):
    body = json.dumps({"method": method, "params": params or {}}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(RPC, data=body, headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=timeout + 30) as r:
        d = json.loads(r.read().decode("utf-8"))
    if d.get("error"):
        return {"ok": False, "_rpc": d["error"]}
    return d.get("result") or {}


def jsx(code, timeout=60):
    return (call("jsx.eval", {"jsx": code, "timeout": timeout}, timeout).get("out") or "").strip()


def check(tag, cond, detail=""):
    global ok_n, fail_n
    if cond:
        ok_n += 1
        print("  OK   %-26s %s" % (tag, detail))
    else:
        fail_n += 1
        print("  FAIL %-26s %s" % (tag, detail))


t0 = time.time()

# 0 准备：建临时文档 + 一个文字层
# 注意 1：app.documents.add 与 artLayers.add 在这一版 PS 上偶发抛 IOError
#        「发生了常规 Photoshop 错误」，但文档/层其实建出来了。所以不信返回值，
#        每步做完回读实际状态。
# 注意 2：上一轮留下的 'yg-text' 文档里未必有 'yg-text-layer'，所以不管文档在不在
#        都要确保这个层存在，并且显式把它设成 activeLayer。
jsx("""
var d = null;
for (var i = 0; i < app.documents.length; i++) {
  if (app.documents[i].name === 'yg-text') { d = app.documents[i]; break; }
}
if (!d) {
  try { d = app.documents.add(UnitValue(900,'px'), UnitValue(600,'px'), 72, 'yg-text',
                              NewDocumentMode.RGB); }
  catch (e1) {
    // 抛了错也去拿一次，多半已经建出来了
    for (var k = 0; k < app.documents.length; k++) {
      if (app.documents[k].name === 'yg-text') { d = app.documents[k]; break; }
    }
    if (!d && app.documents.length) { d = app.documents[app.documents.length - 1]; }
  }
}
if (!d) { 'READY_FAIL|no-doc'; } else {
  app.activeDocument = d;
  var t = null;
  for (var j = 0; j < d.layers.length; j++) {
    if (d.layers[j].name === 'yg-text-layer') { t = d.layers[j]; break; }
  }
  if (!t) {
    try { t = d.artLayers.add(); } catch (e2) { }
    if (!t) {
      for (var m = 0; m < d.artLayers.length; m++) {
        if (String(d.artLayers[m].kind) !== 'LayerKind.TEXT') { t = d.artLayers[m]; break; }
      }
    }
    if (t) {
      try { t.kind = LayerKind.TEXT; } catch (e3) { }
      try { t.textItem.contents = 'YG Text Test'; } catch (e4) { }
      try { t.textItem.size = UnitValue(48,'pt'); } catch (e5) { }
      try { t.textItem.position = [UnitValue(80,'px'), UnitValue(300,'px')]; } catch (e6) { }
      try { t.name = 'yg-text-layer'; } catch (e7) { }
    }
  }
  if (t) { try { d.activeLayer = t; } catch (e8) { } }
  'READY|' + d.name + '|layers=' + d.layers.length + '|has=' + (t ? t.name : 'NONE')
        + '|kind=' + (t ? String(t.kind) : '-');
}
""")

# 1 font.list 全量
r = call("font.list", {"limit": 5})
check("font.list 基本", r.get("ok") and r.get("total", 0) > 100,
      "total=%s count=%s" % (r.get("total"), r.get("count")))

# 2 font.list 返回字段完整
fs = (r.get("fonts") or [])
check("font.list 字段", bool(fs) and all(k in fs[0] for k in ("postScriptName", "name", "family", "style")),
      str(list(fs[0].keys()) if fs else "-"))

# 3 font.list 过滤
r = call("font.list", {"filter": "DengXian", "limit": 20})
check("font.list 过滤", r.get("ok") and r.get("count", 0) >= 1,
      "count=%s -> %s" % (r.get("count"), [x["postScriptName"] for x in (r.get("fonts") or [])[:3]]))

# 4 font.list 过滤无结果
r = call("font.list", {"filter": "zzz-no-such-font-zzz"})
check("font.list 空结果", r.get("ok") and r.get("count") == 0, "count=%s" % r.get("count"))

# 5 font.list limit 夹取
r = call("font.list", {"limit": 0})
check("font.list limit=0 夹到 1", r.get("ok") and r.get("count") == 1, "count=%s" % r.get("count"))

# 6 text.style 设字体并回读
r = call("text.style", {"name": "yg-text-layer", "font": "DengXian-Light"})
check("字体设置", r.get("ok") and (r.get("readback") or {}).get("font") == "DengXian-Light",
      "font=%s" % (r.get("readback") or {}).get("font"))

# 7 text.style 不存在的字体 → warnings 报 fallback
r = call("text.style", {"name": "yg-text-layer", "font": "NoSuchFont-XYZ"})
w = r.get("warnings") or []
check("字体回退报警", r.get("ok") and any("font:fallback=" in x for x in w), "warnings=%s" % w)

# 8 字号
r = call("text.style", {"name": "yg-text-layer", "size": 36})
check("字号", r.get("ok") and "36" in str((r.get("readback") or {}).get("size")),
      "size=%s" % (r.get("readback") or {}).get("size"))

# 9 字距
r = call("text.style", {"name": "yg-text-layer", "tracking": 200})
check("字距", r.get("ok") and str((r.get("readback") or {}).get("tracking")).startswith("200"),
      "tracking=%s" % (r.get("readback") or {}).get("tracking"))

# 10 行距（先关自动行距）
r = call("text.style", {"name": "yg-text-layer", "leading": 50})
check("行距", r.get("ok") and "50" in str((r.get("readback") or {}).get("leading")),
      "leading=%s warn=%s" % ((r.get("readback") or {}).get("leading"), r.get("warnings")))

# 11 对齐 RIGHT
r = call("text.style", {"name": "yg-text-layer", "justify": "RIGHT"})
check("对齐 RIGHT", r.get("ok") and "RIGHT" in str((r.get("readback") or {}).get("justify")),
      "justify=%s" % (r.get("readback") or {}).get("justify"))

# 12 对齐非法值 → warn 不静默
r = call("text.style", {"name": "yg-text-layer", "justify": "NOPE"})
check("对齐非法值报错", r.get("ok") and not r.get("applied") and any("justify" in x for x in (r.get("warnings") or [])),
      "applied=%s warnings=%s" % (r.get("applied"), r.get("warnings")))

# 13 反锯齿
r = call("text.style", {"name": "yg-text-layer", "antialias": "SMOOTH"})
check("反锯齿 SMOOTH", r.get("ok") and "SMOOTH" in str((r.get("readback") or {}).get("antialias")),
      "antialias=%s" % (r.get("readback") or {}).get("antialias"))

# 14 反锯齿不存在的值 SHARP* → warn
r = call("text.style", {"name": "yg-text-layer", "antialias": "SHARPSQUARE"})
check("反锯齿 SHARP 不存在", r.get("ok") and not r.get("applied"),
      "applied=%s warnings=%s" % (r.get("applied"), r.get("warnings")))

# 15 方向 VERTICAL 再还原
r1 = call("text.style", {"name": "yg-text-layer", "direction": "VERTICAL"})
v1 = str((r1.get("readback") or {}).get("direction"))
r2 = call("text.style", {"name": "yg-text-layer", "direction": "HORIZONTAL"})
v2 = str((r2.get("readback") or {}).get("direction"))
check("方向切换", "VERTICAL" in v1 and "HORIZONTAL" in v2, "%s -> %s" % (v1, v2))

# 16 粗体+斜体+下划线
r = call("text.style", {"name": "yg-text-layer", "faux_bold": True, "faux_italic": True, "faux_underline": "underline"})
rb = r.get("readback") or {}
check("粗斜体下划线", r.get("ok") and rb.get("fauxBold") == "true" and rb.get("fauxItalic") == "true"
      and rb.get("fauxUnderline") == "underline",
      "bold=%s italic=%s ul=%s" % (rb.get("fauxBold"), rb.get("fauxItalic"), rb.get("fauxUnderline")))

# 17 缩放
r = call("text.style", {"name": "yg-text-layer", "hscale": 80, "vscale": 90})
rb = r.get("readback") or {}
check("横竖缩放", r.get("ok") and rb.get("hscale") == "80" and rb.get("vscale") == "90",
      "h=%s v=%s" % (rb.get("hscale"), rb.get("vscale")))

# 18 基线偏移
r = call("text.style", {"name": "yg-text-layer", "baseline": 8})
check("基线偏移", r.get("ok") and "8" in str((r.get("readback") or {}).get("baseline")),
      "baseline=%s" % (r.get("readback") or {}).get("baseline"))

# 19 点文字 ↔ 段落文字
r1 = call("text.style", {"name": "yg-text-layer", "kind": "PARAGRAPHTEXT"})
k1 = str((r1.get("readback") or {}).get("kind"))
r2 = call("text.style", {"name": "yg-text-layer", "kind": "POINTTEXT"})
k2 = str((r2.get("readback") or {}).get("kind"))
check("文字类型互转", "PARAGRAPHTEXT" in k1 and "POINTTEXT" in k2, "%s -> %s" % (k1, k2))

# 20 大小写（改 contents）
r1 = call("text.style", {"name": "yg-text-layer", "caps": "UPPER"})
o1 = jsx("String(app.activeDocument.layers.getByName('yg-text-layer').textItem.contents);")
r2 = call("text.style", {"name": "yg-text-layer", "capitalize": "LOWER"})
o2 = jsx("String(app.activeDocument.layers.getByName('yg-text-layer').textItem.contents);")
check("大小写 UPPER/LOWER", r1.get("ok") and o1 == o1.upper() and o2 == o2.lower(),
      "%r -> %r" % (o1[:24], o2[:24]))

# 21 层名不存在
r = call("text.style", {"name": "根本没有这一层", "size": 30})
check("层名不存在", (not r.get("ok")) and "no-layer-named" in str(r.get("reason")), str(r.get("reason"))[:90])

# 22 index 越界
r = call("text.style", {"index": 999, "size": 30})
check("index 越界", (not r.get("ok")) and "index-out-of-range" in str(r.get("reason")), str(r.get("reason"))[:90])

# 23 活动层不是文字层 → auto_swap
jsx("""
var d = app.activeDocument;
var p = d.artLayers.add(); p.name = 'yg-pixel-layer'; d.activeLayer = p;
'SWAPPED';
""")
r = call("text.style", {"size": 40})
check("自动切到文字层", r.get("ok") and r.get("auto_swap") is True,
      "layer=%s auto_swap=%s" % (r.get("layer"), r.get("auto_swap")))

# 24 空参数不报错
r = call("text.style", {})
check("空参数", r.get("ok") and r.get("applied") == [], "applied=%s" % r.get("applied"))

# 25 收尾：清临时文档 + 对话框
jsx("""
var n = 0;
try {
  for (var i = app.documents.length - 1; i >= 0; i--) {
    if (app.documents[i].name === 'yg-text') { app.documents[i].close(SaveOptions.DONOTSAVECHANGES); n++; }
  }
} catch (e) { }
'CLOSED|' + n;
""")
dlg = call("dialog.list", {}, 30)
check("收尾无弹框", (dlg.get("count") == 0), "dialogs=%s" % dlg.get("count"))

print("\n%d 通过 / %d 失败  用时 %.1f s" % (ok_n, fail_n, time.time() - t0))
sys.exit(0 if fail_n == 0 else 1)
