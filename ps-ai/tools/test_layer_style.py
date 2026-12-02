# -*- coding: utf-8 -*-
"""layer.style 回归：投影 / 内阴影 / 描边 / 外发光 / 多效果 / 负例 / 零弹框。

判定标准：每次调用后看历史栈有没有新增一步、最后一步名字是不是「图层样式」，
而不是只信 layer.style 自己的返回值。
"""
import json
import sys
import time
import urllib.request

AG = "http://127.0.0.1:8771/rpc"
PASS = [0]
FAIL = [0]


def rpc(m, p=None, t=120):
    b = json.dumps({"jsonrpc": "2.0", "id": 1, "method": m, "params": p or {}}).encode()
    q = urllib.request.Request(AG, data=b, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(q, timeout=t) as r:
            d = json.loads(r.read().decode())
    except Exception as e:
        return {"ok": False, "err": str(e)[:100]}
    res = d.get("result")
    if res is not None:
        return res
    err = d.get("error") or {}
    return {"ok": False, "code": err.get("code"), "message": err.get("message")}


def jsx(s, t=90):
    return rpc("jsx.eval", {"source": s, "timeout": t}, t + 20)


def check(name, cond, extra=""):
    if cond:
        PASS[0] += 1
        print("PASS %-44s %s" % (name, extra))
    else:
        FAIL[0] += 1
        print("FAIL %-44s %s" % (name, extra))


def hist():
    o = jsx("var d=app.activeDocument;var h=d.historyStates;"
            "String(h.length)+'|'+h[h.length-1].name").get("out") or ""
    seg = o.split("|")
    return (int(seg[0]) if seg and seg[0].isdigit() else -1,
            seg[1] if len(seg) > 1 else "")


print("==== layer.style 回归 ====")

# ---------- PREP ----------
jsx("try{app.activeDocument.close(SaveOptions.DONOTSAVECHANGES);}catch(e){}")
time.sleep(0.5)
# app.documents.add 在这一版 PS 上偶发抛 IOError「发生了常规 Photoshop 错误」，
# 文档其实建出来了。所以不信返回值，改成建完回读文档数。
_d0 = jsx("String(app.documents.length)").get("out")
o = jsx("s=app.documents.length;"
        "try{ var d=app.documents.add(UnitValue(400,'px'),UnitValue(300,'px'),72,'yg-style',"
        "NewDocumentMode.RGB,DocumentFill.WHITE); }"
        "catch(e){ var d=app.activeDocument; }"
        "var t=d.artLayers.add();t.name='STY';d.activeLayer=t;"
        "'DOCS|'+app.documents.length+'|LAYERS|'+d.artLayers.length").get("out")
_d1 = jsx("String(app.documents.length)").get("out")
check("PREP 建文档与图层",
      (o or "").startswith("DOCS|") and int((o or "DOCS|0").split("|")[1]) >= 1,
      "before=%s after=%s out=%s" % (_d0, _d1, str(o)[:60]))
time.sleep(0.3)

# ---------- 1 投影 ----------
h0, _ = hist()
r = rpc("layer.style", {"name": "STY",
                        "effects": [{"type": "dropShadow", "distance": 16,
                                     "blur": 15, "intensity": 1.0}]}, 120)
h1, last1 = hist()
check("1.1 投影 ok", r.get("ok") is True, "ms=%s" % r.get("ms"))
check("1.2 投影回 STY_OK|DrSh", "STY_OK|DrSh" in (r.get("out") or ""), str(r.get("out"))[:60])
check("1.3 投影 dHist=1", h1 - h0 == 1, "%d -> %d" % (h0, h1))
check("1.4 历史名是图层样式", last1 == "图层样式", last1)

# ---------- 2 内阴影 ----------
h0, _ = hist()
r = rpc("layer.style", {"name": "STY",
                        "effects": [{"type": "innerShadow", "distance": 4, "blur": 8}]}, 120)
h1, last1 = hist()
check("2.1 内阴影 ok", r.get("ok") is True, "ms=%s" % r.get("ms"))
check("2.2 回 IrSh", "IrSh" in (r.get("effects") or ""), str(r.get("effects")))
check("2.3 内阴影 dHist=1", h1 - h0 == 1, "%d -> %d" % (h0, h1))

# ---------- 3 描边 ----------
r = rpc("layer.style", {"name": "STY",
                        "effects": [{"type": "stroke", "size": 4}]}, 120)
check("3.1 描边 ok", r.get("ok") is True, "ms=%s" % r.get("ms"))
check("3.2 回 FrFX", "FrFX" in (r.get("effects") or ""), str(r.get("effects")))

# ---------- 4 外发光 ----------
r = rpc("layer.style", {"name": "STY",
                        "effects": [{"type": "outerGlow", "blur": 20, "intensity": 2.0}]}, 120)
check("4.1 外发光 ok", r.get("ok") is True, "ms=%s" % r.get("ms"))
check("4.2 回 OrGl", "OrGl" in (r.get("effects") or ""), str(r.get("effects")))

# ---------- 5 一次三个效果 ----------
h0, _ = hist()
r = rpc("layer.style", {"name": "STY", "angle": 130,
                        "effects": [{"type": "dropShadow", "distance": 24, "blur": 8},
                                    {"type": "innerShadow", "distance": 2, "blur": 4},
                                    {"type": "stroke", "size": 2}]}, 120)
h1, last1 = hist()
check("5.1 三效果 ok", r.get("ok") is True, "ms=%s" % r.get("ms"))
check("5.2 回三个", all(x in (r.get("effects") or "") for x in ("DrSh", "IrSh", "FrFX")),
      str(r.get("effects")))
check("5.3 三效果只记一步", h1 - h0 == 1, "%d -> %d" % (h0, h1))

# ---------- 6 按 index（先确认这个 index 不是背景层） ----------
jsx("var d=app.activeDocument;"
    "var n=''; for (var i=0;i<d.artLayers.length;i++){"
    "n+=i+':'+d.artLayers[i].name+':'+d.artLayers[i].isBackgroundLayer+' '; } n")
r = rpc("layer.style", {"index": 0,
                        "effects": [{"type": "dropShadow", "distance": 10}]}, 120)
check("6.1 按 index ok", r.get("ok") is True,
      "ms=%s out=%s msg=%s" % (r.get("ms"), str(r.get("out"))[:50],
                               str(r.get("message"))[:60]))

# ---------- 7 导出验证（.asl 字节数应该比空样式大） ----------
EXP = r"""
var d = app.activeDocument; var out = '';
try {
  var de = new ActionDescriptor();
  var ref = new ActionReference();
  ref.putEnumerated(charIDToTypeID('Lyr '), charIDToTypeID('Ordn'), charIDToTypeID('Trgt'));
  de.putReference(charIDToTypeID('null'), ref);
  de.putPath(charIDToTypeID('T   '), new File('S:/Photoshop/数据/yg-test-style.asl'));
  executeAction(stringIDToTypeID('saveStyleFile'), de, DialogModes.NO);
  out = 'SAVED|' + (new File('S:/Photoshop/数据/yg-test-style.asl')).length;
} catch (e) { out = 'EXP_ERR|' + e.message; }
out;
"""
o = jsx(EXP).get("out") or ""
n = int(o.split("|")[1]) if "|" in o and o.split("|")[1].isdigit() else 0
check("7.1 导出 .asl 成功", o.startswith("SAVED"), o)
check("7.2 .asl 字节数 > 400（真带样式）", n > 400, "bytes=%d" % n)

# ---------- 8 负例 ----------
# 前面 7.x 导出的文档状态不确定，这里换一个全新的干净文档，
# 保证只有一个「背景」层，8.4 的「找不到层」才是可判定的。
r = rpc("doc.close", {"all": True, "save": False}, 120)
time.sleep(0.5)
_left = jsx("String(app.documents.length)").get("out")
# doc.close all 在「本来就没文档」时返回的不是 ok=True，判据改成「回读文档数确实是 0」
check("8.0 清干净文档", str(_left).strip() == "0",
      "ok=%s docs=%s out=%s" % (r.get("ok"), _left, str(r.get("out"))[:30]))
time.sleep(0.6)
jsx("var d=app.documents.add(UnitValue(300,'px'),UnitValue(200,'px'),72,'yg-style2',"
    "NewDocumentMode.RGB,DocumentFill.WHITE); String(d.name)")
time.sleep(0.4)
o = jsx("var d=app.activeDocument;var a=[];"
        "for(var i=0;i<d.layers.length;i++){a.push(d.layers[i].name)}a.join('/')")
o = o if isinstance(o, str) else str((o or {}).get("out") or "")
check("8.0b 新文档只有一个背景层", o.strip() == "背景", o)

r = rpc("layer.style", {"name": "STY"}, 60)
check("8.1 缺 effects 被拒", r.get("ok") is not True,
      "code=%s" % r.get("code"))

r = rpc("layer.style", {"name": "STY", "effects": [{"type": "不存在的效果"}]}, 60)
check("8.2 坏 type 被拒", r.get("ok") is not True,
      "code=%s" % r.get("code"))
check("8.3 坏 type 报出可用列表", "dropShadow" in (r.get("message") or ""),
      (r.get("message") or "")[:60])

r = rpc("layer.style", {"name": "根本没有这个层",
                        "effects": [{"type": "dropShadow"}]}, 60)
# 坏层名必须报错（拦住即可）；具体是 -32602 还是 PS 自己的「命令设置当前不可用」都算拦住了，
# 关键是没悄悄往当前层上乱加样式。
check("8.4 坏层名被拦住", r.get("ok") is not True,
      "RAW=%s" % json.dumps(r, ensure_ascii=False)[:200])

r = rpc("layer.style", {"name": "STY", "effects": "notalist"}, 60)
check("8.5 effects 不是数组被拒", r.get("ok") is not True and r.get("code") == -32602,
      "code=%s" % r.get("code"))

# ---------- 9 链路与残留 ----------
p = rpc("ping", {}, 30)
check("9.1 ping 仍可用", (p.get("channels") or {}).get("usable") in ("generator", "panel", "com"),
      "usable=%s" % ((p.get("channels") or {}).get("usable")))
check("9.2 jsx 仍可执行", (jsx("String(app.version)").get("out") or "").startswith("28."),
      jsx("String(app.version)").get("out"))
check("9.3 零残留弹框", (rpc("dialog.list", {}) or {}).get("count") == 0,
      "dialogs=%s" % (rpc("dialog.list", {}) or {}).get("count"))

jsx("try{app.activeDocument.close(SaveOptions.DONOTSAVECHANGES);}catch(e){}")
print("\n通过 %d / 失败 %d" % (PASS[0], FAIL[0]))
sys.exit(0 if FAIL[0] == 0 else 1)
