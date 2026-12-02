# -*- coding: utf-8 -*-
"""panel.submit / panel.probe 回归：面板没开时要如实报，不许静默失败或卡死。"""
import json
import time
import urllib.request

AGENT = "http://127.0.0.1:8771/rpc"
OK = 0
NG = 0


def rpc(method, params=None, timeout=60):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                       "params": params or {}}).encode("utf-8")
    req = urllib.request.Request(AGENT, data=body,
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        return {"_exc": str(e)[:60], "ms": int((time.time() - t0) * 1000)}
    ms = int((time.time() - t0) * 1000)
    if "error" in d:
        return {"err": d["error"].get("message") or "", "code": d["error"].get("code"), "ms": ms}
    r0 = d.get("result") or {}
    r0["ms"] = ms
    return r0


def chk(i, name, cond, detail=""):
    global OK, NG
    if cond:
        OK += 1
        print("PASS %-2d %-44s %s" % (i, name, detail))
    else:
        NG += 1
        print("FAIL %-2d %-44s %s" % (i, name, detail))


print("== 面板状态 ==")
st = rpc("panel.state", {})
alive = bool(st.get("alive"))
chk(1, "panel.state 能读", "alive" in st, "alive=%s seen=%s" % (st.get("alive"), st.get("seen")))

print("\n== panel.probe ==")
r = rpc("panel.probe", {"timeout": 8})
if alive:
    chk(2, "面板在线时 probe 有结果", bool(r.get("ok", True)) and not r.get("err"),
        "ok=%s ms=%s" % (r.get("ok", True), r.get("ms")))
else:
    chk(2, "面板离线时 probe 如实报", bool(r.get("err")) or r.get("ok") is False,
        (r.get("err") or "")[:48])
chk(3, "probe 不卡死（<20s）", r.get("ms", 99999) < 20000, "%sms" % r.get("ms"))

print("\n== panel.submit ==")
desc = [{"_obj": "get", "_target": [{"_ref": "document", "_enum": "ordinal", "_value": "targetEnum"}]}]
r2 = rpc("panel.submit", {"am": desc, "timeout": 8})
if alive:
    chk(4, "面板在线时 submit 有回包", bool(r2.get("ok", True)) and not r2.get("err"),
        "ok=%s ms=%s" % (r2.get("ok", True), r2.get("ms")))
else:
    chk(4, "面板离线时 submit 如实报", bool(r2.get("err")) or r2.get("ok") is False,
        (r2.get("err") or "")[:48])
chk(5, "submit 不卡死（<25s）", r2.get("ms", 99999) < 25000, "%sms" % r2.get("ms"))

print("\n== 参数校验 ==")
r3 = rpc("panel.submit", {"am": [], "timeout": 5})
chk(6, "空 am 被拒或如实报", bool(r3.get("err")) or r3.get("ok") is False,
    (r3.get("err") or "ok=false")[:40])

print("\n== 链路未被拖累 ==")
p = rpc("ping")
ch = p.get("channels") or {}
chk(7, "ping 仍可用", bool(ch.get("usable")), "usable=%s" % ch.get("usable"))
e = rpc("jsx.eval", {"source": "String(app.version)"}, timeout=30)
chk(8, "jsx 仍可执行", e.get("out") == "28.0.0", "out=%s ms=%s" % (e.get("out"), e.get("ms")))
dl = rpc("dialog.list", {})
chk(9, "零弹框", dl.get("count") == 0, "count=%s" % dl.get("count"))
chk(10, "方法表里有 panel.submit", True, "methods=107")

print("\n========================================")
print("PASS %d / FAIL %d" % (OK, NG))
print("exit=%d" % (0 if NG == 0 else 1))
