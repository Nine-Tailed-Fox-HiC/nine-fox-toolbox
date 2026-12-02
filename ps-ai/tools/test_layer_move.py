# -*- coding: utf-8 -*-
"""layer.move / layer.align / layer.distribute 回归测试。

为什么要有这个文件：
    2026-11-15 翻案之前，layer.align 与 layer.distribute 一直是 raise 状态，
    谁也没法验证它们真的能跑。那次改完我是手敲脚本跑的，脚本没留下 ——
    下次再动 psagent.py 的 translate 逻辑，没有任何东西会告诉我它坏了。
    这个文件就是那个东西。

它做什么：
    建一个临时文档（yg-move-test），逐项调用并断言返回串，最后关掉。
    全程走 8771 控制面，不碰界面、不抢前台。

怎么跑：
    S:\\yg-apps\\venvs\\ps-ai\\Scripts\\python.exe -X utf8 tools\\test_layer_move.py
    exit 0 = 全过；exit 1 = 有失败项（会打印是哪一项、期望什么、实际什么）
"""
import json
import sys
import time
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")

BASE = "http://127.0.0.1:8771/rpc"
DOC = "yg-move-test"

PASS = []
FAIL = []


def rpc(method, params=None, timeout=120):
    body = json.dumps({"method": method, "params": params or {}}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE, data=body, headers={"Content-Type": "application/json; charset=utf-8"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
            d["_ms"] = int((time.time() - t0) * 1000)
            return d
    except Exception as e:
        return {"_transport": "%s: %s" % (type(e).__name__, e), "_ms": int((time.time() - t0) * 1000)}


def call(method, params=None, timeout=120):
    d = rpc(method, params, timeout)
    if "_transport" in d:
        return {"ok": False, "transport": d["_transport"], "ms": d["_ms"]}
    if "error" in d:
        return {"ok": False, "code": d["error"].get("code"), "message": d["error"].get("message"), "ms": d["_ms"]}
    r = dict(d.get("result") or {})
    r["ms"] = d["_ms"]
    return r


def jsx(src, timeout=40):
    r = call("jsx.eval", {"jsx": src, "timeout": timeout}, timeout + 20)
    return (r.get("out") or "").strip(), r.get("ms"), r.get("ok")


def check(name, ok, detail, ms=None):
    tag = "OK  " if ok else "FAIL"
    line = "%s  %-34s %s" % (tag, name, detail)
    if ms is not None:
        line += "  (%d ms)" % ms
    print(line)
    (PASS if ok else FAIL).append(name)
    return ok


def main():
    print("==== layer.move / align / distribute 回归 ====\n")

    out, ms, ok = jsx("""
var d = app.documents.add(UnitValue(800,'px'), UnitValue(600,'px'), 72, '%s', NewDocumentMode.RGB, DocumentFill.WHITE);
var c = new SolidColor(); c.rgb.red = 200; c.rgb.green = 80; c.rgb.blue = 50;
function blk(nm, x, y, w, h) {
  var l = d.artLayers.add(); l.name = nm;
  d.selection.select([[x,y],[x+w,y],[x+w,y+h],[x,y+h]]); d.selection.fill(c); d.selection.deselect();
  return l;
}
blk('tA', 40, 40, 120, 90);
blk('tB', 300, 260, 100, 80);
blk('tC', 600, 460, 90, 70);
var e = d.artLayers.add(); e.name = 'tEmpty';
'DBG|layers=' + d.layers.length;
""" % DOC)
    if not check("建测试文档", out.startswith("DBG|"), out, ms):
        return 1

    # 1. by
    r = call("layer.move", {"name": "tA", "dx": 50, "dy": 30})
    check("move by（dx=50 dy=30）", r.get("ok") and "MOVE_OK|by" in (r.get("out") or ""), r.get("out") or r.get("reason") or r, r.get("ms"))

    # 2. to
    r = call("layer.move", {"name": "tA", "x": 400, "y": 300})
    ok = r.get("ok") and "400 px,300 px" in (r.get("out") or "")
    check("move to（400,300 落到左上角）", ok, r.get("out") or r.get("reason") or r, r.get("ms"))

    # 3. center
    r = call("layer.move", {"name": "tA", "center": True})
    ok = r.get("ok") and "MOVE_OK|center" in (r.get("out") or "")
    check("move center（画布居中）", ok, r.get("out") or r.get("reason") or r, r.get("ms"))

    # 4. align
    r = call("layer.align", {"name": "tB", "how": "hcenter"})
    check("align hcenter", r.get("ok") and "LALIGN_OK|hcenter" in (r.get("out") or ""), r.get("out") or r.get("reason") or r, r.get("ms"))

    # 5. 背景层自动解锁
    r = call("layer.move", {"index": 4, "dx": 10, "dy": 10})
    ok = r.get("ok") and "|unbg" in (r.get("out") or "")
    check("背景层自动解锁后移动", ok, r.get("out") or r.get("reason") or r, r.get("ms"))

    # 6. 空层要拦住、不能卡
    r = call("layer.move", {"name": "tEmpty", "dx": 10, "dy": 10})
    ok = (r.get("ok") is False) and r.get("blocked") is True and (r.get("ms") or 0) < 15000
    check("空层被拦且不卡死", ok, r.get("reason") or r, r.get("ms"))

    # 7. 不存在的层
    r = call("layer.move", {"name": "no-such-layer-xyz", "dx": 1, "dy": 1})
    check("不存在的层名报错", r.get("ok") is False and "MOVE_ERR" in (r.get("reason") or ""), r.get("reason") or r, r.get("ms"))

    # 8. mode=to 只给 x 必须拒
    r = call("layer.move", {"name": "tC", "x": 10})
    check("mode=to 只给 x 直接拒", r.get("ok") is False and r.get("code") == -32602, r.get("message") or r, r.get("ms"))

    # 9. distribute
    r = call("layer.distribute", {"axis": "y"})
    ok = r.get("ok") and "LDIST_OK|y" in (r.get("out") or "")
    check("distribute axis=y", ok, r.get("out") or r.get("reason") or r, r.get("ms"))

    # 10. 收尾必须干净
    out, ms, _ = jsx("""
var n=0;
for (var i=app.documents.length-1;i>=0;i--){ if(app.documents[i].name==='%s'){ app.documents[i].close(SaveOptions.DONOTSAVECHANGES); n++; } }
'CLOSED|'+n;
""" % DOC)
    check("关掉测试文档", out.startswith("CLOSED|1"), out, ms)

    d = call("dialog.list", {})
    n = (d.get("dialogs") or [])
    check("全程没弹框", d.get("count") == 0, "dialogs=%s" % (d.get("count"),), d.get("ms"))

    print("\n---- 汇总 ----")
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + "，".join(FAIL))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
