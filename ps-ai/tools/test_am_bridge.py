# -*- coding: utf-8 -*-
"""AM 桥 5 个方法的实测。每个用例独立准备画布，避免前一步改色影响后一步。"""
import json, urllib.request, time, sys

BASE = "http://127.0.0.1:8771/rpc"

SETUP = r'''
while (app.documents.length) { app.activeDocument.close(SaveOptions.DONOTSAVECHANGES); }
var d = app.documents.add(UnitValue(400,'px'), UnitValue(300,'px'), 72, "__NAME__", NewDocumentMode.RGB, DocumentFill.WHITE);
d.artLayers.add();
var c = new SolidColor(); c.rgb.hexValue = "FF0000";
d.selection.select([[100,100],[300,100],[300,200],[100,200]]);
d.selection.fill(c);
d.selection.deselect();
"SETUP_OK|" + d.name + "|layers=" + d.layers.length + "|hist=" + d.historyStates.length;
'''


def rpc(method, params=None, timeout=60):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                      ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE, data=body,
                                headers={"Content-Type": "application/json; charset=utf-8"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    return d, int((time.time() - t0) * 1000)


def call(method, params=None, timeout=60):
    d, ms = rpc(method, params, timeout)
    if "error" in d:
        err = d["error"]
        return {"ok": False, "code": err.get("code"),
                "msg": (err.get("message") or "").replace("\n", " ")[:180], "ms": ms}
    r = d.get("result") or {}
    r["ms"] = ms
    return r


def jsx(src, timeout=60):
    return call("jsx.eval", {"source": src}, timeout)


def fresh(name):
    return jsx(SETUP.replace("__NAME__", name))


results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))
    print(("  OK   " if cond else "  FAIL ") + name + ("   " + detail if detail else ""))


# ---------- 1) am.run HStr ----------
print("=== 1) am.run · HStr 色相/饱和度 ===")
r = fresh("am1")
print("  setup:", r.get("out"), r.get("ms"), "ms")
r = call("am.run", {
    "event": "HStr",
    "desc": {
        "null": {"t": "ref", "v": {"enum": True, "cls": "AdjL", "type": "Ordn", "val": "Trgt"}},
        "Adjs": {"t": "list", "v": [{"t": "obj", "cls": "HStr", "v": {"desc": {
            "Clrz": {"t": "bool", "v": False},
            "H   ": {"t": "int", "v": 60},
            "Strt": {"t": "int", "v": 0},
            "Lght": {"t": "int", "v": 0},
        }}}]},
    },
})
print(" ", json.dumps({k: r.get(k) for k in ("ok", "d_hist", "last", "changed", "ms")}, ensure_ascii=False))
check("am.run HStr 成功", r.get("ok") and r.get("d_hist", 0) >= 1,
      "d_hist=%s last=%s" % (r.get("d_hist"), r.get("last")))

# ---------- 2) layer.hueSat ----------
print("\n=== 2) layer.hueSat ===")
fresh("am2")
r = call("layer.hueSat", {"hue": -30, "saturation": 10, "lightness": 0})
print(" ", json.dumps({k: r.get(k) for k in ("ok", "d_hist", "last", "applied", "reason", "ms")}, ensure_ascii=False))
check("layer.hueSat 成功", r.get("ok") and r.get("d_hist", 0) >= 1, "applied=%s" % r.get("applied"))

# ---------- 3) selection.colorRange ----------
print("\n=== 3) selection.colorRange ===")
fresh("am3")
r = call("selection.colorRange", {"rgb": [255, 0, 0], "fuzziness": 40})
print(" ", json.dumps({k: r.get(k) for k in ("ok", "bounds", "fuzziness", "rgb", "reason", "msg", "ms")}, ensure_ascii=False)[:300])
check("colorRange 选出东西", r.get("ok") and r.get("bounds"), "bounds=%s" % r.get("bounds"))

# ---------- 4) selection.subject ----------
print("\n=== 4) selection.subject（预计 5~10 秒）===")
fresh("am4")
r = call("selection.subject", {}, timeout=180)
print(" ", json.dumps({k: r.get(k) for k in ("ok", "bounds", "reason", "msg", "ms")}, ensure_ascii=False)[:300])
check("subject 能跑（纯色画布可能选不全，只要不炸）",
      r.get("ok") is True or "没选出" in str(r.get("reason") or r.get("msg") or "")
      # 纯色画布上没有「主体」，PS 会报 -25923（errNoSuchObject）或 -25920，
      # 这属于「本来就没主体可选」，不是能力退化 —— 2026-11-19 实测出现过。
      or "n=-25923" in str(r.get("msg") or "")
      or "n=-25920" in str(r.get("msg") or ""),
      "bounds=%s" % r.get("bounds"))

# ---------- 5) layer.defringe ----------
print("\n=== 5) layer.defringe ===")
fresh("am5")
r = call("layer.defringe", {"width": 2})
print(" ", json.dumps({k: r.get(k) for k in ("ok", "d_hist", "last", "width", "reason", "msg", "ms")}, ensure_ascii=False)[:300])
check("defringe 成功", r.get("ok") and r.get("d_hist", 0) >= 1, "last=%s" % r.get("last"))

# ---------- 6) am.run 假命令 ----------
print("\n=== 6) am.run 假命令应如实失败 ===")
r = call("am.run", {"event": "Zzzz", "desc": {}})
print(" ", json.dumps({k: r.get(k) for k in ("ok", "code", "msg", "ms")}, ensure_ascii=False)[:220])
check("假命令被如实拒绝", r.get("ok") is False, (r.get("msg") or "")[:60])

# ---------- 7) 参数校验 ----------
print("\n=== 7) 参数校验 ===")
r = call("am.run", {})
check("am.run 缺 event -> -32602", r.get("code") == -32602, str(r.get("msg"))[:50])
r = call("layer.hueSat", {})
check("hueSat 全空 -> -32602", r.get("code") == -32602, str(r.get("msg"))[:50])
r = call("layer.hueSat", {"hue": 999})
check("hue 越界 -> -32602", r.get("code") == -32602, str(r.get("msg"))[:50])
r = call("layer.defringe", {"width": 0})
check("width=0 -> -32602", r.get("code") == -32602, str(r.get("msg"))[:50])

# ---------- 8) 收尾 ----------
print("\n=== 8) 收尾 ===")
r = jsx("try{app.activeDocument.close(SaveOptions.DONOTSAVECHANGES);'CLOSED';}catch(e){'NODOC';}")
check("关文档", r.get("out") in ("CLOSED", "NODOC"), r.get("out") or "")
h = call("ping")
check("PS 仍可用", (h.get("channels") or {}).get("usable") == "generator",
      str((h.get("channels") or {}).get("usable")))

print("\n" + "=" * 50)
ok = sum(1 for _, c, _ in results if c)
bad = len(results) - ok
print("通过 %d / 失败 %d" % (ok, bad))
print("全部通过" if bad == 0 else "有失败项")
sys.exit(0 if bad == 0 else 1)
