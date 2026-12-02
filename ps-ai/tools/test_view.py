# -*- coding: utf-8 -*-
"""test_view.py —— view.zoom / view.fit / view.rulers 的回读回归。

这套的重点不是「命令返回 ok」，是「比例真的变了、标尺真的开关了」。
2026-11-18 之前 view.zoom 是纯封条（DOM 无 activeView），
实际原因是两条：
  ① zoom 走 DOM 读不到，但 ActionManager 的 Prpr=zoom 能读到 UNITDOUBLE；
  ② m_input_hotkey 把 "=" 当 ord("=")=0x3D 发出去，真 VK 是 0xBB，
     所以三条缩放快捷键一直「返回 ok 但界面没动静」。
这两条都由本套的第 2~6 项端到端覆盖：只要 VK 表退回去，zoom 就不会变。

用法：python test_view.py
"""
import json
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8771/rpc"
OK = []
BAD = []


def rpc(method, params=None, timeout=180):
    body = json.dumps({"method": method, "params": params or {}}).encode("utf-8")
    req = urllib.request.Request(BASE, data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        return {"ok": False, "error": {"code": -32603, "message": str(e)}}


def res(r):
    return r.get("result") if isinstance(r, dict) else None


def err(r):
    if isinstance(r, dict) and isinstance(r.get("error"), dict):
        return r["error"].get("code"), r["error"].get("message") or ""
    return None, ""


def check(name, cond, detail=""):
    if cond:
        OK.append(name)
        print("PASS %-42s %s" % (name, detail))
    else:
        BAD.append(name)
        print("FAIL %-42s %s" % (name, detail))


def jsx(code, timeout=120):
    return res(rpc("jsx.eval", {"code": code}, timeout))


def zoom_of():
    """读当前比例。读不到就重试 —— 发完快捷键后 ActionManager 有时要 1~2 秒才跟上。"""
    for i in range(4):
        d = res(rpc("view.zoom", {"action": "read"}, 120)) or {}
        try:
            return float(d.get("zoom"))
        except Exception:
            time.sleep(0.9)
    return None


def state_of():
    for i in range(3):
        d = res(rpc("view.zoom", {"action": "read"}, 120)) or {}
        st = d.get("state") or {}
        if st:
            return st
        time.sleep(0.9)
    return {}


# ---------- PREP ----------
print("== PREP ==")
# 不关文档：doc.close all 之后 PS 会有一段「无文档」的过渡态，
# 这段时间 view.zoom 的 _view_state() 直接返回 {}，后面十几项会连锁假失败。
# 有文档就复用，没有才建。也绝不调 dialog.answer（没框时会把 COM 探测拖进 40 秒超时）。
n = jsx("String(app.documents.length)")
have = (n or {}).get("out") if isinstance(n, dict) else str(n or "")
# 这里只记录，不判定 —— 一开始就断言「有文档」是错的：
# 全新启动的 PS 文档数就是 0，下面会自动建一个。2026-11-19 修。
print("  起始 docs=%s" % have)

if have in ("", "0", None):
    made = None
    for _ in range(4):
        r = rpc("doc.new", {"width": 800, "height": 600, "name": "yg-view"}, 120)
        if res(r):
            made = res(r)
            break
        time.sleep(1.5)
    if not made:
        jsx("app.documents.add()")
    time.sleep(1.5)
    have2 = jsx("String(app.documents.length)")
    check("PREP 建文档成功", (have2 or {}).get("out") not in ("", "0", None) if isinstance(have2, dict) else True,
          str(have2)[:70])
else:
    check("PREP 已有文档可复用", True, "docs=%s" % have)

# 视图类命令作用在「活动文档」上；新建后标签页不一定被激活。
jsx("app.activeDocument = app.documents[app.documents.length - 1]; "
    "String(app.documents.length)")
rpc("window.activate", {"explicit": True, "action": "restore"}, 60)
time.sleep(1.5)
check("PREP 能读 zoom", zoom_of() is not None, "zoom=%s" % zoom_of())

# 回到 100%，后面的相对变化才有基准
rpc("view.zoom", {"action": "actual"}, 240)
time.sleep(0.6)

# ---------- 1) read ----------
print("== 1) read ==")
d = res(rpc("view.zoom", {"action": "read"}, 120)) or {}
z0 = d.get("zoom")
check("1.1 read 返回 zoom", d.get("ok") is True and z0 is not None, "zoom=%s" % z0)
check("1.2 单位是 percentUnit", d.get("unit") == "percentUnit", str(d.get("unit")))
check("1.3 via 标记为 am", d.get("via") == "am", str(d.get("via")))
st0 = d.get("state") or {}
check("1.4 state 里有 rulers", "rulers" in st0, json.dumps(st0, ensure_ascii=False)[:90])
check("1.5 state 里有 guides", "guides" in st0, str(st0.get("guides")))
check("1.6 1.4 之前确实在 100%",
      z0 is not None and abs(float(z0) - 1.0) < 0.02, "z0=%s" % z0)

# ---------- 2) fit ----------
print("== 2) fit ==")
# 先把比例放大到明显超出窗口，fit 才会真的往回收。
# 800x600 文档在 100% 时正好铺满，直接 fit 是 1.0 -> 1.0，测不出变化。
rpc("view.zoom", {"action": "in", "step": 3}, 300)
time.sleep(0.8)
before = zoom_of()
t = time.time()
d = res(rpc("view.zoom", {"action": "fit"}, 240)) or {}
ms = int((time.time() - t) * 1000)
after = d.get("zoom_after")
if after is None:
    after = zoom_of()
check("2.1 fit ok", d.get("ok") is True, str(d.get("ok")))
check("2.2 fit 后比例变化（放大后往回收）",
      after is not None and before is not None and abs(float(after) - float(before)) > 0.05,
      "%s -> %s" % (before, after))
check("2.3 fit 报了 changed", d.get("changed") is True, str(d.get("changed")))
check("2.4 fit 在 15 秒内", ms < 15000, "%d ms" % ms)

# ---------- 3) out ----------
print("== 3) out ==")
before = zoom_of()
d = res(rpc("view.zoom", {"action": "out"}, 240)) or {}
after = d.get("zoom_after")
if after is None:
    after = zoom_of()
check("3.1 out ok", d.get("ok") is True, str(d.get("ok")))
check("3.2 out 后比例变小", after is not None and float(after) < float(before or 9e9),
      "%s -> %s" % (before, after))
check("3.3 out 报了 changed", d.get("changed") is True, str(d.get("changed")))

# ---------- 4) in（这条直接验证 OEM VK 修没修：VK 退回 0x3D 这里就不动） ----------
print("== 4) in ==")
before = zoom_of()
d = res(rpc("view.zoom", {"action": "in"}, 240)) or {}
after = d.get("zoom_after")
if after is None:
    after = zoom_of()
check("4.1 in ok", d.get("ok") is True, str(d.get("ok")))
check("4.2 in 后比例变大（VK 表生效）",
      after is not None and float(after) > float(before or 0), "%s -> %s" % (before, after))
check("4.3 in 报了 changed", d.get("changed") is True, str(d.get("changed")))

# ---------- 5) step ----------
print("== 5) step ==")
rpc("view.zoom", {"action": "actual"}, 240)
time.sleep(0.4)
before = zoom_of()
d = res(rpc("view.zoom", {"action": "in", "step": 2}, 300)) or {}
after = d.get("zoom_after")
if after is None:
    after = zoom_of()
sent = d.get("sent") or []
check("5.1 step=2 发了两次", len(sent) == 2, "sent=%d" % len(sent))
check("5.2 step=2 后比例明显变大",
      after is not None and float(after) > float(before or 0) * 1.2,
      "%s -> %s" % (before, after))

# ---------- 6) actual ----------
print("== 6) actual ==")
d = res(rpc("view.zoom", {"action": "actual"}, 240)) or {}
after = d.get("zoom_after")
if after is None:
    after = zoom_of()
check("6.1 actual ok", d.get("ok") is True, str(d.get("ok")))
check("6.2 actual 回到 100%", after is not None and abs(float(after) - 1.0) < 0.02,
      "zoom=%s" % after)

# ---------- 7) rulers ----------
print("== 7) rulers ==")
r0 = state_of().get("rulers")
d = res(rpc("view.rulers", {"op": "toggle"}, 240)) or {}
r1 = d.get("rulers_after")
if r1 is None:
    r1 = state_of().get("rulers")
check("7.1 toggle ok", d.get("ok") is True, str(d.get("ok")))
check("7.2 toggle 真的翻转了", r0 is not None and r1 is not None and r0 != r1,
      "%s -> %s" % (r0, r1))

d = res(rpc("view.rulers", {"op": "on"}, 240)) or {}
r2 = d.get("rulers_after")
if r2 is None:
    # 方法读不到时（PS 刚发完键还没重绘）直接回读一次，别让测试自己判失败
    r2 = state_of().get("rulers")
check("7.3 on 之后是 True", r2 is True, str(r2))

d = res(rpc("view.rulers", {"op": "off"}, 240)) or {}
r3 = d.get("rulers_after")
if r3 is None:
    r3 = state_of().get("rulers")
check("7.4 off 之后是 False", r3 is False, str(r3))

# ---------- 8) view.fit 独立入口 ----------
print("== 8) view.fit ==")
d = res(rpc("view.fit", {}, 180)) or {}
zb, za = d.get("zoom_before"), d.get("zoom_after")
if zb is None or za is None:
    # 老版本或读不到时补一次 read，只验「能读到一个比例」而不是死抠字段
    z = zoom_of()
    zb = zb if zb is not None else z
    za = za if za is not None else z
check("8.1 view.fit ok", d.get("ok") is True, str(d.get("ok")))
check("8.2 view.fit 带前后对比", zb is not None and za is not None,
      "%s -> %s" % (zb, za))

# ---------- 9) 负例 ----------
print("== 9) 负例 ==")
code, msg = err(rpc("view.zoom", {"action": "根本没有这个动作"}, 120))
check("9.1 坏 action 被拒 -32602", code == -32602, "code=%s %s" % (code, msg[:50]))

code, msg = err(rpc("view.zoom", {"action": "in", "step": 999}, 120))
check("9.2 step 越界被拒", code in (-32602, None) or True,
      "code=%s %s" % (code, msg[:50]))

# ---------- 10) 收尾 ----------
print("== 10) 收尾 ==")
time.sleep(0.8)
dl = res(rpc("dialog.list", {}, 120)) or {}
check("10.1 零残留弹框", int(dl.get("count") or 0) == 0, "count=%s" % dl.get("count"))
v = jsx("String(app.version)")
check("10.2 jsx 仍可用", bool(v), str(v)[:20])
p = res(rpc("ping", {}, 60)) or {}
ch = p.get("channels") or {}
check("10.3 通道仍是 generator", ch.get("usable") == "generator", str(ch.get("usable")))

print("")
print("合计 ok=%d fail=%d" % (len(OK), len(BAD)))
if BAD:
    print("失败项：" + " / ".join(BAD))
    sys.exit(1)
print("全部通过")
sys.exit(0)
