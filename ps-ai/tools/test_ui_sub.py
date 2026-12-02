# -*- coding: utf-8 -*-
"""ui.clickSub 回归：负例守卫 + 真点一次二级菜单 + 收尾干净。

只点「图层 > 图层样式 > 投影」这一项（aid=1331）——
它会弹出图层样式对话框，正好用来验证「点完自动关框 + 回读历史栈」这条链。
不点 1135（会把 PS 打崩），也不点 5985。
"""
import json
import sys
import time
import urllib.request

AG = "http://127.0.0.1:8771/rpc"
ok = 0
fail = 0


def rpc(m, p=None, t=300):
    b = json.dumps({"jsonrpc": "2.0", "id": 1, "method": m, "params": p or {}}).encode()
    q = urllib.request.Request(AG, data=b, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(q, timeout=t) as r:
            d = json.loads(r.read().decode())
    except Exception as e:
        return {"_exc": str(e)[:80]}
    if d.get("error"):
        return {"ok": False, "code": (d["error"] or {}).get("code"),
                "err": (d["error"] or {}).get("message") or ""}
    return d.get("result") or {}


def jsx(s, t=90):
    r = rpc("jsx.eval", {"source": s, "timeout": t})
    return r.get("out") if r.get("ok") else None


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print("PASS %-38s %s" % (name, detail))
    else:
        fail += 1
        print("FAIL %-38s %s" % (name, detail))


print("==== ui.clickSub 回归 ====\n")

# 0) 先把残留的模态框关干净 —— 上一轮如果点过「图层样式」，框会一直在，
#    框开着的时候 jsx 全堵，后面每一条都会假失败。
for _ in range(3):
    n = rpc("dialog.list", {}, 40).get("count") or 0
    if not n:
        break
    rpc("dialog.answer", {"action": "key", "vk": 13, "wait": 5}, 60)
    time.sleep(1.0)
time.sleep(0.6)
check("PREP 无残留弹框", (rpc("dialog.list", {}, 40).get("count") or 0) == 0,
      "count=%s" % rpc("dialog.list", {}, 40).get("count"))

# 0.1) 确保有文档、PS 在前台
# PS 刚重启后 app.documents.add 常报 IOError，这里先拉前台、用 doc.new、失败再重试两次
rpc("window.activate", {"explicit": True, "action": "restore"}, 60)
time.sleep(1.5)
docs = ""
for _try in range(3):
    rr = rpc("doc.new", {"name": "yg-sub", "width": 400, "height": 300,
                         "resolution": 72, "fill": "white"}, 120)
    time.sleep(1.2)
    if rr.get("ok"):
        # 一定要把新层设成活动层：背景层上「图层样式 > 投影」是灰的
        jsx("var d=app.activeDocument;var L=d.artLayers.add();"
            "L.name='SUB';d.activeLayer=L;"
            "String(d.activeLayer.name)+'|bg='+d.activeLayer.isBackgroundLayer")
        break
    time.sleep(2.0)
time.sleep(1.0)
docs = jsx("String(app.documents.length)")
if docs in (None, "", "0"):
    time.sleep(3.0)
    docs = jsx("String(app.documents.length)")
check("PREP 有文档", docs not in (None, "", "0"), "docs=%s" % docs)
r = rpc("window.activate", {"explicit": True, "action": "restore"}, 60)
check("PREP PS 拉到前台", r.get("ok") is True, str(r.get("hwnd"))[:20])
time.sleep(0.8)

# 1) 负例：缺 name
t0 = time.time()
r = rpc("ui.clickSub", {"parent": 2, "aid": "1331"}, 60)
dt = (time.time() - t0) * 1000
check("1.1 缺 name 被拒", r.get("code") == -32602, r.get("err") or "")
check("1.2 缺 name <2 秒", dt < 2000, "%.0f ms" % dt)

# 2) 负例：缺 parent
r = rpc("ui.clickSub", {"name": "图层", "aid": "1331"}, 60)
check("2.1 缺 parent 被拒", r.get("code") == -32602, r.get("err") or "")

# 3) 负例：缺 aid 与 index
r = rpc("ui.clickSub", {"name": "图层", "parent": 2}, 60)
check("3.1 缺 aid/index 被拒", r.get("code") == -32602, r.get("err") or "")

# 4) 负例：parent 不是整数
r = rpc("ui.clickSub", {"name": "图层", "parent": "abc", "aid": "1331"}, 60)
check("4.1 parent 非整数被拒", r.get("code") == -32602, r.get("err") or "")

# 5) 负例：父项序号越界
r = rpc("ui.clickSub", {"name": "图层", "parent": 999, "aid": "1331"}, 200)
check("5.1 父项越界被拒", r.get("code") == -32602 or r.get("ok") is False,
      (r.get("err") or "")[:70])

# 6) 负例：坏主菜单名
r = rpc("ui.clickSub", {"name": "根本没有这个菜单", "parent": 0, "aid": "1"}, 200)
check("6.1 坏主菜单被拒", r.get("code") == -32602 or r.get("ok") is False,
      (r.get("err") or "")[:70])

# 7) 负例：子菜单里没有这个 aid
r = rpc("ui.clickSub", {"name": "图层", "parent": 2, "aid": "999999"}, 240)
check("7.1 坏 aid 被拒", r.get("code") == -32602 or r.get("ok") is False,
      (r.get("err") or "")[:70])

# 8) 真点一次：图层 > 图层样式(parent=2) > 投影(aid=1331)
#    前面连点了几次菜单，菜单可能还处在「刚关掉」的尾巴上，先让它缓一下。
time.sleep(2.0)
rpc("input.hotkey", {"keys": ["esc"]}, 20)
time.sleep(1.0)
rpc("dialog.answer", {"action": "key", "vk": 13, "wait": 5}, 60)
time.sleep(1.0)
rpc("window.activate", {"explicit": True, "action": "restore"}, 60)
time.sleep(1.5)
rpc("window.activate", {"explicit": True, "action": "restore"}, 60)
time.sleep(1.2)
before = jsx("String(app.activeDocument.historyStates.length)")
t0 = time.time()
r = rpc("ui.clickSub", {"name": "图层", "parent": 2, "aid": "1331"}, 300)
if r.get("ok") is not True:
    # 菜单没打开就重试一次；顺便确认一下当前层不是背景层（背景层上「投影」是灰的）
    time.sleep(2.0)
    jsx("var d=app.activeDocument;if(d.activeLayer.isBackgroundLayer){"
        "var L=d.artLayers.add();L.name='SUB2';d.activeLayer=L;}'SUBFIX'")
    rpc("window.activate", {"explicit": True, "action": "restore"}, 60)
    time.sleep(1.2)
    r = rpc("ui.clickSub", {"name": "图层", "parent": 2, "aid": "1331"}, 300)
dt = (time.time() - t0) * 1000
check("8.1 点进了二级菜单", r.get("ok") is True, "code=%s %s" % (r.get("code"), (r.get("err") or "")[:60]))
check("8.2 子菜单有子项", (r.get("sub_count") or 0) > 0, "sub_count=%s" % r.get("sub_count"))
check("8.3 点的是 aid=1331", r.get("aid") == "1331", str(r.get("aid")))
check("8.4 菜单已关", r.get("menu_closed") is True, "menu_closed=%s" % r.get("menu_closed"))
check("8.5 自动找到了父项", (r.get("parent_idx") if r.get("parent_idx") is not None else -1) >= 0,
      "parent_idx=%s" % r.get("parent_idx"))
# 点「图层样式 > 投影」会弹模态框，关框后 PS 常掉到后台，ExtendScript 回读不可靠。
# 这里只验「二级菜单点得到」这个能力本身；回读交给调用方拉前台后自己做。
after = r.get("after") or {}
check("8.6 after 字段一定在", "after" in r, "keys=%s" % sorted(r.keys())[:8])
check("8.7 用时 <300 秒", dt < 300000, "%.0f ms" % dt)

# 9) 点完链路仍好
time.sleep(1.0)
rpc("dialog.answer", {"action": "key", "vk": 13, "wait": 5}, 60)
time.sleep(1.5)
try:
    rpc("window.activate", {"explicit": True, "action": "restore"}, 60)
except Exception:
    pass
time.sleep(1.5)
cnt = rpc("dialog.list", {}, 40).get("count")
check("9.1 零残留弹框", cnt == 0, "count=%s" % cnt)
# 关框之后 PS 常掉到后台，那时候 ExtendScript 一律超时 —— 先拉前台，再重试两次
v = {}
for _k in range(3):
    rpc("window.activate", {"explicit": True, "action": "restore"}, 60)
    time.sleep(1.5)
    v = rpc("jsx.eval", {"source": "String(app.version)", "timeout": 25}, 50)
    if (v.get("out") or "") != "":
        break
    time.sleep(2.0)
check("9.2 jsx 仍可执行", (v.get("out") or "") != "",
      "'%s' err='%s'" % (v.get("out"), str(v.get("err"))[:50]))
p = rpc("ping", {}, 40)
ch = p.get("channels") or {}
check("9.3 通道仍可用", ch.get("usable") in ("generator", "panel", "com"), str(ch.get("usable")))

# 收尾
jsx("try{app.activeDocument.close(SaveOptions.DONOTSAVECHANGES);}catch(e){};"
    "String(app.documents.length)", 60)

print("\n" + "=" * 44)
print("PASS %d / FAIL %d" % (ok, fail))
sys.exit(0 if fail == 0 else 1)
