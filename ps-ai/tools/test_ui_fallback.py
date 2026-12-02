# -*- coding: utf-8 -*-
"""路 C · UI 兜底回归。验三件事：
   1. 菜单栏 11 个主菜单读得到、坐标合理
   2. 点开菜单能读到子项、aid 是命令 ID、菜单一定能关掉
   3. 点一条真命令（选择 > 全部 aid=1017），历史栈与选区都要变
"""
import json
import sys
import time
import urllib.request

AG = "http://127.0.0.1:8771/rpc"
PASS = FAIL = 0


def rpc(m, p=None, timeout=180):
    b = json.dumps({"jsonrpc": "2.0", "id": 1, "method": m,
                    "params": p or {}}).encode()
    q = urllib.request.Request(AG, data=b, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(q, timeout=timeout) as r:
            d = json.loads(r.read().decode())
    except Exception as e:
        return {"_exc": str(e)[:120]}
    if "error" in d:
        return {"_err": d["error"].get("message"), "_code": d["error"].get("code")}
    return d.get("result") or {}


def jsx(src, t=60):
    r = rpc("jsx.eval", {"source": src, "timeout": t}, timeout=t + 30)
    return (r.get("out") or "").strip()


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS  %-34s %s" % (name, detail))
    else:
        FAIL += 1
        print("FAIL  %-34s %s" % (name, detail))


STATE = ("var d=app.activeDocument; var h=d.historyStates; var s='none';"
         "try{var b=d.selection.bounds;"
         "s=b[0].as('px')+','+b[1].as('px')+','+b[2].as('px')+','+b[3].as('px');"
         "}catch(e1){s='none';}"
         "'hist='+h.length+'|last='+h[h.length-1].name+'|sel='+s;")


def state():
    return jsx(STATE)


print("==== 路 C · UI 兜底回归 ====\n")

print("---- PREP ----")
# 2026-11-25 修：原来直接调 app.documents.add()，但这版 PS 会抛 IOError
# 「发生了常规 Photoshop 错误」却把文档建出来了，jsx() 只回 out 不回 err，
# 于是看着成功、其实文档数还是 0，后面每一条都撞空。
# 改用 doc.new（它内部有「回读文档数」的兜底），并显式确认建成。
docs = jsx("String(app.documents.length)")
print("  起始 docs=%s" % docs)
if docs in ("0", "", None):
    for _ in range(3):
        r0 = rpc("doc.new", {"width": 800, "height": 600, "name": "yg-uifb"}, 180)
        if (r0.get("ok") is True) or (r0.get("out") or "").startswith("NEWDOC_OK"):
            break
        time.sleep(1.5)
    time.sleep(1.2)
docs2 = jsx("String(app.documents.length)")
check("PREP 有文档", docs2 not in ("0", "", None), "docs=%s" % docs2)
# deselect 在没文档时会抛异常，包一层
jsx("try{ app.activeDocument.selection.deselect(); 'DESEL'; }catch(e){ 'NO_DOC'; }")
time.sleep(0.4)
s0 = state()
check("PREP 清掉选区", "sel=none" in (s0 or ""), s0)

print("\n---- 1) 菜单栏 ----")
# 2026-11-25 修：UIA 只在 PS 有前台焦点时给准坐标；窗口在后台时一律报
# (-31987, -31987) 这种哨兵值，于是「坐标都在屏内」必挂。先拉前台再读。
rpc("window.activate", {"explicit": True, "action": "restore"}, 120)
time.sleep(1.2)
mb = rpc("ui.menubar", {})
check("ui.menubar ok", mb.get("ok") is True, mb.get("error") or mb.get("_exc") or "")
check("主菜单 11 个", mb.get("count") == 11, "count=%s" % mb.get("count"))
names = [i["name"] for i in mb.get("items") or []]
check("含文件/编辑/图层/选择/视图",
      all(any(n.startswith(k) for n in names) for k in ("文件", "编辑", "图层", "选择", "视图")),
      ",".join(names))
_items = mb.get("items") or []
_bad = [i for i in _items
        if not (len(i.get("rect") or []) == 4 and i["rect"][0] >= 0
                and i["rect"][2] > i["rect"][0])]
check("坐标都在屏内且矩形合法", not _bad,
      ("全部 %d 项合法" % len(_items)) if not _bad
      else ("%d 项不合法：%s" % (len(_bad), [(i.get("name"), i.get("rect")) for i in _bad[:3]])))
check("ui.menubar 用时 < 8000ms", (mb.get("ms") or 99999) < 8000, "%s ms" % mb.get("ms"))

print("\n---- 2) 点开菜单读子项 ----")
it = rpc("ui.items", {"name": "选择"})
check("ui.items ok", it.get("ok") is True, it.get("error") or it.get("_exc") or "")
check("读到子项 > 10 个", (it.get("count") or 0) > 10, "count=%s" % it.get("count"))
check("有 MenuItemControl", (it.get("menu_item_count") or 0) > 5,
      "menu_item_count=%s" % it.get("menu_item_count"))
aids = it.get("clickable") or []
check("有可点的 aid", len(aids) > 0, ",".join(aids[:8]))
check("aid=1017 在可点列表里", "1017" in aids, "1017 in %d 个" % len(aids))
check("ui.items 后 jsx 没被菜单卡住", jsx("String(app.version)") != "",
      "jsx 正常")

print("\n---- 3) 点一条真命令（选择 > 全部）----")
jsx("try{ app.activeDocument.selection.deselect(); 'DESEL'; }catch(e){ 'NO_DOC'; }")
time.sleep(0.4)
before = state()
ck = rpc("ui.clickAid", {"name": "选择", "aid": "1017"})
check("ui.clickAid ok", ck.get("ok") is True, ck.get("error") or ck.get("_exc") or "")
check("菜单关掉了", ck.get("menu_closed") is True, "menu_closed=%s" % ck.get("menu_closed"))
check("没展开子菜单", ck.get("submenu_expanded") is False,
      "submenu=%s" % ck.get("submenu_expanded"))
time.sleep(0.6)
after = state()
check("历史栈有变化", before.split("|")[0] != after.split("|")[0],
      "%s -> %s" % (before.split("|")[0], after.split("|")[0]))
check("选区真建起来了", "sel=none" not in after, after)
check("after 字段由方法本身回读", bool(ck.get("after")), json.dumps(ck.get("after"), ensure_ascii=False))
check("after.last 是「选择画布」", (ck.get("after") or {}).get("last") == "选择画布",
      str((ck.get("after") or {}).get("last")))
check("ui.clickAid 用时 < 20000ms", (ck.get("ms") or 99999) < 20000, "%s ms" % ck.get("ms"))

print("\n---- 4) 负例 ----")
bad1 = rpc("ui.items", {"name": ""})
check("ui.items 缺 name 被拒", bad1.get("_code") == -32602,
      str(bad1.get("_err"))[:60])
bad2 = rpc("ui.clickAid", {"name": "选择", "aid": ""})
check("ui.clickAid 缺 aid 被拒", bad2.get("_code") == -32602, str(bad2.get("_err"))[:60])
bad3 = rpc("ui.clickAid", {"name": "选择", "aid": "99999999"})
check("ui.clickAid 假 aid 被拒", bad3.get("_code") == -32602, str(bad3.get("_err"))[:70])
bad4 = rpc("ui.items", {"name": "不存在的菜单"})
check("ui.items 坏菜单名被拒", bad4.get("_code") == -32602, str(bad4.get("_err"))[:60])

print("\n---- 5) 残留 ----")
dl = rpc("dialog.list", {})
check("零残留弹框", (dl.get("count") or 0) == 0, "dialogs=%s" % dl.get("count"))
# 2026-11-25 修：原来 cond 与 detail 各调一次 jsx，第一次空第二次 28.0.0 时就自己判失败。
# 读一次存起来判。
_v = jsx("String(app.version)")
check("jsx 仍可执行", bool(_v), _v or "<空>")
ping = rpc("ping", {})
check("通道仍可用", ((ping.get("channels") or {}).get("usable") in ("generator", "panel", "com")),
      str((ping.get("channels") or {}).get("usable")))

print("\n---- 收尾 ----")
print(jsx("try{ app.activeDocument.selection.deselect(); 'DESEL'; }catch(e){ 'NO_DOC'; }"))
print("\n" + "=" * 44)
print("PASS %d / FAIL %d" % (PASS, FAIL))
sys.exit(0 if FAIL == 0 else 1)
