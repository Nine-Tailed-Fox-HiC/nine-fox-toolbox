# -*- coding: utf-8 -*-
"""doc.trim / doc.trimManual 封条回归：必须秒拒、必须给替代、必须不拖累链路。"""
import json
import time
import urllib.request

AGENT = "http://127.0.0.1:8771/rpc"
OK = 0
NG = 0


def rpc(method, params=None, timeout=20):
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
        print("PASS %-2d %-46s %s" % (i, name, detail))
    else:
        NG += 1
        print("FAIL %-2d %-46s %s" % (i, name, detail))


print("== doc.trim 封条 ==")
r = rpc("doc.trim", {})
chk(1, "doc.trim 报 -32602", r.get("code") == -32602, "code=%s" % r.get("code"))
chk(2, "doc.trim 用时 < 2000ms", r.get("ms", 9999) < 2000, "%sms" % r.get("ms"))
m = r.get("err") or ""
chk(3, "提到 doc.crop", "doc.crop" in m, m[:40])
chk(4, "提到 Pillow", "Pillow" in m, "")
chk(5, "提到 from:'selection' 或 from selection", "selection" in m, "")

print("\n== doc.trimManual 封条 ==")
r2 = rpc("doc.trimManual", {})
chk(6, "doc.trimManual 报 -32602", r2.get("code") == -32602, "code=%s" % r2.get("code"))
chk(7, "doc.trimManual 用时 < 2000ms", r2.get("ms", 9999) < 2000, "%sms" % r2.get("ms"))
m2 = r2.get("err") or ""
chk(8, "提到卡死", "卡死" in m2, "")
chk(9, "提到重启 Photoshop", "重启 Photoshop" in m2 or "重启 Photoshop" in m2, "")
chk(10, "提到替代路线", "替代" in m2, "")

print("\n== 链路未被拖累 ==")
p = rpc("ping")
ch = p.get("channels") or {}
chk(11, "ping 仍可用", bool(ch.get("usable")), "usable=%s" % ch.get("usable"))
e = rpc("jsx.eval", {"source": "String(app.version)"})
chk(12, "jsx 仍可执行", e.get("out") == "28.0.0", "out=%s ms=%s" % (e.get("out"), e.get("ms")))
chk(13, "jsx 用时 < 3000ms", e.get("ms", 9999) < 3000, "%sms" % e.get("ms"))
dl = rpc("dialog.list")
chk(14, "零弹框", dl.get("count") == 0, "count=%s" % dl.get("count"))

print("\n========================================")
print("PASS %d / FAIL %d" % (OK, NG))
print("exit=%d" % (0 if NG == 0 else 1))
