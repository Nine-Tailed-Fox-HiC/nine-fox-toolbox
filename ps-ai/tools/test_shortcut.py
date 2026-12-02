# -*- coding: utf-8 -*-
"""快捷键通道回归：shortcut.list / shortcut.send。
   前提：PS 在前台（shortcut.send 内部会自己拉前台）。"""
import json
import sys
import time
import urllib.request

AG = "http://127.0.0.1:8771/rpc"
ok_n = 0
fail_n = 0


def rpc(m, p=None, t=120):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": m,
                       "params": p or {}}, ensure_ascii=False).encode()
    req = urllib.request.Request(AG, data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=t) as r:
            d = json.loads(r.read().decode())
    except Exception as e:
        return {"code": -1, "err": "请求失败：%s" % str(e)[:60]}
    if d.get("error"):
        e = d["error"]
        return {"code": e.get("code"), "err": e.get("message") or ""}
    return d.get("result") or {}


def jsx(src, t=60):
    return (rpc("jsx.eval", {"source": src, "timeout": t}, t + 30) or {}).get("out")


def check(name, cond, extra=""):
    global ok_n, fail_n
    if cond:
        ok_n += 1
        print("PASS %s%s" % (name, ("  " + str(extra)) if extra else ""))
    else:
        fail_n += 1
        print("FAIL %s  %s" % (name, extra))


print("==== 快捷键通道回归 ====")

# 0) 清场：关全部文档，再建一个干净文档 + 内容层
rpc("dialog.answer", {"action": "key", "vk": 13, "wait": 3}, 60)
rpc("doc.close", {"all": True, "save": False}, 180)
time.sleep(3)
t0 = time.time()
doc = rpc("doc.new", {"name": "yg-sc", "width": 600, "height": 400,
                      "mode": "rgb", "fill": "white"}, 180)
check("PREP 建文档", doc.get("ok") is True, "%d ms" % ((time.time() - t0) * 1000))
jsx("var d=app.activeDocument;var l=d.artLayers.add();l.name='SC';"
    "var c=new SolidColor();c.rgb.red=200;c.rgb.green=80;c.rgb.blue=80;"
    "d.selection.selectAll();d.selection.fill(c);d.selection.deselect();"
    "d.activeLayer=l;'OK'")
check("PREP 有内容层", jsx("String(app.activeDocument.activeLayer.name)") == "SC")

# 1) shortcut.list 概况
L = rpc("shortcut.list", {}, 90)
check("1.1 list ok", L.get("ok") is True)
check("1.2 total >= 100", (L.get("total") or 0) >= 100, "total=%s" % L.get("total"))
check("1.3 with_id == 99", L.get("with_id") == 99, "with_id=%s" % L.get("with_id"))
check("1.4 matched == total", L.get("matched") == L.get("total"))
check("1.5 有 note", bool(L.get("note")))

# 2) grep
G = rpc("shortcut.list", {"grep": "mask"}, 90)
names = [c.get("name") for c in (G.get("commands") or [])]
check("2.1 grep=mask 命中", (G.get("matched") or 0) >= 1, "matched=%s" % G.get("matched"))
check("2.2 含 Refine Mask", any("Refine Mask" in (n or "") for n in names),
      str(names[:4]))
check("2.3 每条带 shortcut", all(c.get("shortcut") for c in (G.get("commands") or [])))
G2 = rpc("shortcut.list", {"grep": "1808"}, 90)
check("2.4 按 aid 也能 grep", (G2.get("matched") or 0) == 1,
      str((G2.get("commands") or [{}])[0].get("name")))
G3 = rpc("shortcut.list", {"has_key": True}, 90)
check("2.5 has_key 过滤后每条都有快捷键",
      all(c.get("shortcut") for c in (G3.get("commands") or [])),
      "matched=%s" % G3.get("matched"))

# 3) send by id（Auto Tone，改历史栈）
h0 = jsx("String(app.activeDocument.historyStates.length)")
t0 = time.time()
S = rpc("shortcut.send", {"id": "1808"}, 180)
dt = (time.time() - t0) * 1000
check("3.1 send id=1808 ok", S.get("ok") is True, (S.get("err") or "")[:60])
check("3.2 name=Auto Tone", S.get("name") == "Auto Tone", str(S.get("name")))
check("3.3 快捷键是 Shift+Ctrl+L", S.get("shortcut") == "Shift+Ctrl+L",
      str(S.get("shortcut")))
check("3.4 changed=True", S.get("changed") is True, str(S.get("after")))
check("3.5 历史栈 +1", S.get("after", {}).get("hist") is not None and
      S.get("before", {}).get("hist") is not None and
      int(S["after"]["hist"]) - int(S["before"]["hist"]) == 1,
      "%s -> %s" % (S.get("before", {}).get("hist"), S.get("after", {}).get("hist")))
check("3.6 历史名是自动色调", S.get("after", {}).get("last") == "自动色调",
      str(S.get("after", {}).get("last")))
check("3.7 < 15 秒", dt < 15000, "%.0f ms" % dt)

# 4) send by name（Group Layers，改图层数）
n0 = int(jsx("String(app.activeDocument.layers.length)") or 0)
S2 = rpc("shortcut.send", {"name": "Group Layers"}, 180)
check("4.1 send name=Group Layers ok", S2.get("ok") is True)
check("4.2 按名字也能匹配到 id=2958", str(S2.get("id")) == "2958", str(S2.get("id")))
check("4.3 changed=True", S2.get("changed") is True, str(S2.get("after")))
check("4.4 历史名是图层编组", S2.get("after", {}).get("last") == "图层编组",
      str(S2.get("after", {}).get("last")))

# 5) 负例
N1 = rpc("shortcut.send", {"id": "999999"}, 60)
check("5.1 坏 id 被拒 -32602", N1.get("code") == -32602, str(N1.get("code")))
check("5.2 坏 id 说清楚了", "没找到" in (N1.get("err") or ""), (N1.get("err") or "")[:70])
N2 = rpc("shortcut.send", {"name": "根本没有这个命令"}, 60)
check("5.3 坏名字被拒 -32602", N2.get("code") == -32602, str(N2.get("code")))
N3 = rpc("shortcut.send", {}, 60)
check("5.4 不给 id/name 被拒 -32602", N3.get("code") == -32602, str(N3.get("code")))
check("5.5 提示里有 id 或 name", "id" in (N3.get("err") or ""), (N3.get("err") or "")[:70])
N4 = rpc("shortcut.send", {"id": "5985"}, 60)
check("5.6 没快捷键的命令报人话",
      N4.get("code") == -32602 and ("快捷键" in (N4.get("err") or "")
                                   or "没找到" in (N4.get("err") or "")),
      (N4.get("err") or "")[:70])

# 6) 收尾
D = rpc("dialog.list", {}, 60)
check("6.1 零残留弹框", (D.get("count") or 0) == 0, "count=%s" % D.get("count"))
v = jsx("String(app.version)")
check("6.2 jsx 仍可用", v == "28.0.0", str(v))
p = rpc("ping", {}, 60)
check("6.3 通道仍可用", (p.get("channels") or {}).get("usable") in
      ("generator", "panel", "com"), str((p.get("channels") or {}).get("usable")))
jsx("var d=app.activeDocument; if(d) d.close(SaveOptions.DONOTSAVECHANGES); 'CLOSED'")

print("\n通过 %d / 失败 %d" % (ok_n, fail_n))
sys.exit(0 if fail_n == 0 else 1)
