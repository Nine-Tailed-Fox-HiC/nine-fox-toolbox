# -*- coding: utf-8 -*-
"""layer.lock / layer.clip 回归。用 JSX 直接建层，避免 layer.new 的参数歧义。"""
import json, sys, time, urllib.request

sys.stdout.reconfigure(encoding="utf-8")
B = "http://127.0.0.1:8771/rpc"
_id = 0
FAIL = []


def rpc(m, p=None, to=180):
    global _id
    _id += 1
    body = json.dumps({"jsonrpc": "2.0", "id": _id, "method": m, "params": p or {}},
                      ensure_ascii=False).encode()
    q = urllib.request.Request(B, data=body, headers={"Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(q, timeout=to) as r:
            d = json.loads(r.read().decode())
    except Exception as e:
        return {"ok": False, "ms": int((time.time() - t0) * 1000), "err": "%s: %s" % (type(e).__name__, e)}
    ms = int((time.time() - t0) * 1000)
    if "error" in d:
        return {"ok": False, "ms": ms, "code": d["error"].get("code"), "err": d["error"].get("message")}
    r0 = d.get("result") or {}
    r0["ms"] = ms
    return r0


def chk(tag, cond, detail):
    if cond:
        print("PASS %-26s %s" % (tag, detail))
    else:
        print("FAIL %-26s %s" % (tag, detail))
        FAIL.append(tag)


def fresh(nm):
    rpc("doc.close", {"all": True, "save": False})
    time.sleep(0.5)
    r = rpc("doc.new", {"width": 400, "height": 300, "resolution": 72, "name": nm})
    chk("建文档 " + nm, r.get("ok") and "NEWDOC_OK" in (r.get("out") or ""), r.get("out") or r.get("err"))
    # 建两个普通像素层 中 / 顶（带填充，确保不是空白层）
    jsx = (
        "(function(){var d=app.activeDocument;"
        "function mk(nm,col){var n=d.artLayers.add();n.name=nm;"
        "var c=new SolidColor();c.rgb.hexValue=col;"
        "d.activeLayer=n;d.selection.selectAll();d.selection.fill(c,ColorBlendMode.NORMAL,100);d.selection.deselect();return n;}"
        "mk('中','FF0000');mk('顶','00FF00');"
        "var o=[];for(var i=0;i<d.layers.length;i++){o.push(d.layers[i].name);}"
        "return String(d.layers.length)+'|'+o.join(',');})()"
    )
    r = rpc("jsx.eval", {"source": jsx, "timeout": 60})
    chk("建两层", r.get("ok") and "中" in (r.get("out") or ""), r.get("out") or r.get("err"))


print("=" * 74)
pu = (rpc("ping").get("channels") or {}).get("usable")
print("ping usable =", pu)
fresh("lkt")

print("-" * 74)
# 1 加全锁
r = rpc("layer.lock", {"name": "中", "on": True})
chk("lock all=true", r.get("ok") and r.get("state", {}).get("all") is True,
    "state=%s %sms" % (json.dumps(r.get("state") or r.get("err"), ensure_ascii=False), r.get("ms")))

# 2 先全解，再单独锁 position
rpc("layer.lock", {"name": "中", "on": False})
time.sleep(0.3)
r = rpc("layer.lock", {"name": "中", "position": True})
st = r.get("state") or {}
chk("lock 只 position", r.get("ok") and st.get("pos") is True and st.get("px") is False,
    "state=%s %sms" % (json.dumps(st, ensure_ascii=False), r.get("ms")))

# 3 先全解，再单独锁 transparent
rpc("layer.lock", {"name": "中", "on": False})
time.sleep(0.3)
r = rpc("layer.lock", {"name": "中", "transparent": True})
st = r.get("state") or {}
chk("lock 只 transparent", r.get("ok") and st.get("tr") is True,
    "state=%s %sms" % (json.dumps(st, ensure_ascii=False), r.get("ms")))

# 4 先锁全，再三键设 false（all 是连带位，必须一起关）
rpc("layer.lock", {"name": "中", "on": True})
time.sleep(0.3)
r = rpc("layer.lock", {"name": "中", "all": False, "position": False,
                       "transparent": False, "pixels": False})
st = r.get("state") or {}
chk("lock 四键全 false", r.get("ok") and st.get("all") is False and st.get("pos") is False,
    "state=%s %sms" % (json.dumps(st, ensure_ascii=False), r.get("ms")))

# 5 先加全锁，再一次 on=false 全解
rpc("layer.lock", {"name": "中", "on": True})
time.sleep(0.3)
r = rpc("layer.lock", {"name": "中", "on": False})
st = r.get("state") or {}
chk("unlock 全部", r.get("ok") and isinstance(st, dict) and not any(st.values()),
    "state=%s %sms" % (json.dumps(st, ensure_ascii=False), r.get("ms")))

# 6 背景层必须被拦
r = rpc("jsx.eval", {"source": "var d=app.activeDocument;String(d.layers[d.layers.length-1].isBackgroundLayer);",
                     "timeout": 30})
if "true" in (r.get("out") or ""):
    r = rpc("layer.lock", {"name": "背景", "on": True})
    chk("lock 背景层被拦", r.get("ok") is False and "背景层" in (r.get("err") or ""),
        "%s %sms" % ((r.get("err") or "")[:90], r.get("ms")))
else:
    chk("lock 背景层被拦", True, "本文档没有背景层，跳过")

# 7 层名不存在
r = rpc("layer.lock", {"name": "根本没有", "on": True})
chk("lock 坏层名", r.get("ok") is False and r.get("code") == -32602,
    "code=%s %s" % (r.get("code"), (r.get("err") or "")[:70]))

print("-" * 74)
# 8 clip read
r = rpc("layer.clip", {"name": "顶", "op": "read"})
chk("clip read", r.get("ok") is True, "grouped=%s %sms" % (r.get("grouped"), r.get("ms")))

# 9 clip on
r = rpc("layer.clip", {"name": "顶", "op": "on"})
chk("clip on", r.get("ok") is True and "true" in (r.get("transition") or ""),
    "%s d_hist=%s %sms" % (r.get("transition"), r.get("d_hist"), r.get("ms")))

# 10 read 回 true
r = rpc("layer.clip", {"name": "顶", "op": "read"})
chk("clip read after on", r.get("grouped") is True, "grouped=%s %sms" % (r.get("grouped"), r.get("ms")))

# 11 clip off
r = rpc("layer.clip", {"name": "顶", "op": "off"})
chk("clip off", r.get("ok") is True and "false" in (r.get("transition") or ""),
    "%s d_hist=%s %sms" % (r.get("transition"), r.get("d_hist"), r.get("ms")))

# 12 read 回 false
r = rpc("layer.clip", {"name": "顶", "op": "read"})
chk("clip read after off", r.get("grouped") is False, "grouped=%s %sms" % (r.get("grouped"), r.get("ms")))

# 13 坏 op
r = rpc("layer.clip", {"name": "顶", "op": "xxx"})
chk("clip 坏 op", r.get("ok") is False and r.get("code") == -32602,
    "code=%s %s" % (r.get("code"), (r.get("err") or "")[:70]))

# 14 坏层名
r = rpc("layer.clip", {"name": "根本没有", "op": "on"})
chk("clip 坏层名", r.get("ok") is False and r.get("code") == -32602,
    "code=%s %s" % (r.get("code"), (r.get("err") or "")[:70]))

print("-" * 74)
print("CLEAN")
rpc("doc.close", {"all": True, "save": False})
print("dialog.count =", rpc("dialog.list").get("count"))
print("ping usable =", (rpc("ping").get("channels") or {}).get("usable"))
print("=" * 74)
print("%d 通过 / %d 失败" % (14 - len(FAIL), len(FAIL)))
if FAIL:
    print("失败项:", ", ".join(FAIL))
sys.exit(1 if FAIL else 0)
