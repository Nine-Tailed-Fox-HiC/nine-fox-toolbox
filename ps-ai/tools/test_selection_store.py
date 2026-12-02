# -*- coding: utf-8 -*-
"""selection.store 的回归。

2026-11-24 改的：把「建通道 + 存选区」合并成一段 JSX，修掉两个漏洞
  a) 不给 name 时原来分两次 RPC，中间选区上下文丢了 -> 留空壳通道
  b) 给不存在的新名字时原来直接 no-channel
这段测试就是为了下次谁改坏它时有人喊一声。

不需要看屏幕，只走 RPC。前置：8771 在线 + Photoshop 已打开。
"""
import json
import os
import sys
import urllib.error
import urllib.request

HOST = "http://127.0.0.1:8771/rpc"
ok_n = 0
fail_n = 0
fail_msgs = []


def rpc(method, params=None, timeout=120):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                      ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(HOST, data=body,
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
    except urllib.error.URLError as e:
        return {"_err": {"code": -1, "message": "连不上 8771：%s" % e}}
    if "error" in d:
        return {"_err": d["error"]}
    return d.get("result") or {}


def check(name, cond, detail=""):
    global ok_n, fail_n
    if cond:
        ok_n += 1
        print("PASS %s   %s" % (name, str(detail)[:150]))
    else:
        fail_n += 1
        fail_msgs.append(name)
        print("FAIL %s   %s" % (name, str(detail)[:150]))


def jst(src, t=90):
    r = rpc("jsx.eval", {"source": src}, t)
    return (r.get("out") or "").strip(), (r.get("err") or "").strip()


def channels():
    """返回当前文档的通道名列表。"""
    o, e = jst("var d=app.activeDocument; var a=[]; "
               "for (var i=0;i<d.channels.length;i++) a.push(d.channels[i].name); "
               "a.join('\\u0001')")
    if e or not o:
        return []
    return [x for x in o.split("\u0001") if x]


def chan_diff(before):
    return [c for c in channels() if c not in before]


print("=== PREP 清场 + 建文档 ===")
rpc("dialog.answer", {"action": "close"}, 30) if False else None
cl = rpc("doc.close", {"all": True, "save": False}, 120)
print("  close_all ok=%s" % cl.get("ok"))
d = rpc("doc.new", {"width": 800, "height": 600, "name": "yg-sel-test"}, 120)
check("PREP 建文档", d.get("ok") is True, str(d.get("out"))[:80])
docs = jst("String(app.documents.length)")
print("  docs=%s" % docs[0])

base = channels()
print("  起始通道 %d 个：%s" % (len(base), base))

print("\n=== 0) 纯参数校验 ===")
r = rpc("selection.store", {"name": "x" * 61})
e = r.get("_err") or {}
check("0.1 名字超 60 字符被拒", e.get("code") == -32602, e.get("message"))

print("\n=== 1) 给新名字，自动建通道 ===")
rpc("selection.set", {"bounds": [40, 30, 240, 190]})
b1 = channels()
r = rpc("selection.store", {"name": "yg-t-new"})
check("1.1 ok", r.get("ok") is True, str(r.get("out"))[:100])
check("1.2 channel 名对得上", r.get("channel") == "yg-t-new", r.get("channel"))
check("1.3 reused=False（是新建的）", r.get("reused") is False, r.get("reused"))
check("1.4 返回里带画布尺寸", bool(r.get("canvas")), r.get("canvas"))
a1 = channels()
check("1.5 通道真的多了一个", len(a1) == len(b1) + 1, "%d -> %d" % (len(b1), len(a1)))
check("1.6 新通道在列表里", "yg-t-new" in a1, a1)

print("\n=== 2) 同一通道再存一次，应 reused ===")
rpc("selection.set", {"bounds": [80, 60, 300, 260]})
b2 = channels()
r = rpc("selection.store", {"name": "yg-t-new"})
check("2.1 ok", r.get("ok") is True, str(r.get("out"))[:100])
check("2.2 reused=True", r.get("reused") is True, r.get("reused"))
a2 = channels()
check("2.3 通道数量没变（没重复建）", len(a2) == len(b2), "%d -> %d" % (len(b2), len(a2)))

print("\n=== 3) 不给 name，自动起名且不是空壳 ===")
rpc("selection.set", {"bounds": [60, 50, 200, 170]})
b3 = channels()
r = rpc("selection.store", {})
check("3.1 ok", r.get("ok") is True, str(r.get("out"))[:100])
auto = r.get("channel") or ""
check("3.2 自动名以 yg-sel- 开头", auto.startswith("yg-sel-"), auto)
a3 = channels()
check("3.3 通道真的多了一个", len(a3) == len(b3) + 1, "%d -> %d" % (len(b3), len(a3)))
check("3.4 自动名在列表里", auto in a3, auto)
# 空壳判据：载入这个通道后能选出非空选区。
# 不能用 Channel.bounds —— 本构建里 Alpha 通道的 bounds 读出来是 undefined，
# 2026-11-24 第一版就是这么写的，25/26，3.5 假失败。真正的判据是「load 回来有没有选区」。
rpc("selection.set", {"mode": "none"})
ld3 = rpc("channel.op", {"op": "load", "name": auto}, 90)
o, _ = jst("var d=app.activeDocument;"
           "try { var b=d.selection.bounds;"
           "  b[0].as('px')+','+b[1].as('px')+','+b[2].as('px')+','+b[3].as('px'); }"
           "catch(e) { 'NOSEL'; }")
check("3.5 通道能载回非空选区（不是空壳）",
      bool(o) and o != "NOSEL" and o.count(",") == 3, "%s  load=%s" % (o, str(ld3.get("out"))[:50]))
rpc("selection.set", {"mode": "none"})

print("\n=== 4) 没有选区时必须人话拒绝 ===")
rpc("selection.set", {"mode": "none"})
r = rpc("selection.store", {"name": "yg-t-new"})
e = r.get("_err") or {}
check("4.1 报 -32602", e.get("code") == -32602, e.get("code"))
msg = str(e.get("message") or "")
check("4.2 文案说清要先做选区", "没有选区" in msg and "selection.set" in msg, msg[:100])

print("\n=== 5) 存进去的能取回来（边界一致）===")
rpc("selection.set", {"bounds": [100, 90, 340, 260]})
r = rpc("selection.store", {"name": "yg-t-roundtrip"})
check("5.1 存 ok", r.get("ok") is True, r.get("channel"))
o, _ = jst("var d=app.activeDocument; var b=d.selection.bounds;"
           "b[0].as('px')+','+b[1].as('px')+','+b[2].as('px')+','+b[3].as('px')")
print("  存前边界 %s" % o)
rpc("selection.set", {"mode": "none"})
ld = rpc("channel.op", {"op": "load", "name": "yg-t-roundtrip"}, 90)
check("5.2 load 成功", ld.get("ok") is not False, str(ld.get("out"))[:80])
o2, _ = jst("var d=app.activeDocument; var b=d.selection.bounds;"
            "b[0].as('px')+','+b[1].as('px')+','+b[2].as('px')+','+b[3].as('px')")
print("  取回边界 %s" % o2)
check("5.3 边界一致", o == o2, "%s vs %s" % (o, o2))

print("\n=== 6) 名字里有单引号不把 JSX 弄坏 ===")
rpc("selection.set", {"bounds": [20, 20, 120, 120]})
r = rpc("selection.store", {"name": "yg'quote"})
check("6.1 不炸（要么成功要么人话拒绝）",
      r.get("ok") is True or (r.get("_err") or {}).get("code") == -32602,
      str(r.get("channel") or (r.get("_err") or {}).get("message"))[:80])

print("\n=== 7) 收尾 ===")
rpc("selection.set", {"mode": "none"})
dl = rpc("dialog.list", {})
check("7.1 零残留弹框", (dl.get("count") or 0) == 0, "count=%s" % dl.get("count"))
o, e = jst("String(app.version)")
check("7.2 jsx 仍可执行", bool(o) and not e, "%s err=%s" % (o, e[:60]))
p = rpc("ping", {})
ch = p.get("channels") or {}
check("7.3 通道仍可用", ch.get("usable") == "generator", ch.get("usable"))
cl = rpc("doc.close", {"all": True, "save": False}, 120)
check("7.4 文档关掉", cl.get("ok") is not False, str(cl.get("out"))[:60])

print("\n" + "=" * 60)
print("通过 %d / 失败 %d" % (ok_n, fail_n))
if fail_msgs:
    print("失败项：")
    for m in fail_msgs:
        print("  - %s" % m)
print("=" * 60)
sys.exit(0 if fail_n == 0 else 1)
