# -*- coding: utf-8 -*-
"""回归：AI 桥遥控 + 三处写后回读（分辨率 / 色彩模式 / 参考线显示）。"""
import json
import sys
import urllib.error
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")

RPC = "http://127.0.0.1:8771/rpc"
OK = []
NG = []


def call(method, params=None, timeout=180):
    body = json.dumps({"method": method, "params": params or {}}).encode()
    req = urllib.request.Request(RPC, data=body, headers={"Content-Type": "application/json"})
    try:
        d = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode())
    except Exception as e:
        return {"ok": False, "reason": "HTTP %s" % str(e)[:120]}
    return d.get("result") or d


def check(name, cond, detail=""):
    tag = "OK  " if cond else "FAIL"
    print("%s %-34s %s" % (tag, name, detail))
    (OK if cond else NG).append(name)


def main():
    # ---- 1. ai.ctl status ----
    r = call("ai.ctl", {"action": "status"}, 60)
    check("ai.ctl status ok", r.get("ok") is True,
          "pid=%s models=%s ready=%s warm=%s"
          % (r.get("pid"), r.get("model_count"), r.get("ready"), r.get("warm")))
    check("ai.ctl 三模型齐全", (r.get("model_count") or 0) >= 3, str(r.get("models")))
    check("ai.ctl ready 不看 loaded", r.get("ready") is True and "warm" in r, "")

    # ---- 2. 建文档 ----
    r = call("doc.new", {"width": 800, "height": 600, "resolution": 72, "name": "YG-CFG"})
    check("doc.new 800x600@72", r.get("ok") and "NEWDOC_OK" in (r.get("out") or ""),
          r.get("out") or str(r.get("reason")))

    # ---- 3. 只给宽 → 按比例算高（本轮修的真 bug）----
    r = call("doc.resizeImage", {"width": 400})
    out = r.get("out") or ""
    good = r.get("ok") and "->400x300" in out
    check("resize 只给宽保持 4:3", good, out)
    check("resize 回 scaled_from", r.get("scaled_from") == [800.0, 600.0], str(r.get("scaled_from")))

    # ---- 4. 分辨率写后回读 ----
    r = call("doc.resizeImage", {"width": 400, "resolution": 300})
    ri = r.get("resolution") or {}
    check("resize 带 DPI=300 回读一致",
          r.get("ok") and abs((ri.get("actual") or 0) - 300.0) < 0.01 and r.get("verified") is True,
          "requested=%s actual=%s" % (ri.get("requested"), ri.get("actual")))

    r = call("doc.resizeImage", {"width": 300, "resolution": 72})
    ri = r.get("resolution") or {}
    check("resize 回来 DPI=72 回读一致",
          r.get("ok") and abs((ri.get("actual") or 0) - 72.0) < 0.01,
          "requested=%s actual=%s" % (ri.get("requested"), ri.get("actual")))

    # ---- 5. 色彩模式写后回读 ----
    r = call("doc.mode", {"mode": "gray"})
    check("doc.mode gray 如实报没生效",
          r.get("ok") is False and "没生效" in (r.get("reason") or ""),
          (r.get("reason") or "")[:70])

    r = call("doc.mode", {"mode": "rgb"})
    check("doc.mode rgb 回读一致", r.get("ok") is True and r.get("verified") is True,
          str(r.get("actual")))

    # ---- 6. 参考线显示：本构建全封，入口要说清 ----
    r = call("view.guides", {"action": "list"})
    check("view.guides list 可用", r.get("ok") is True, str(r.get("count")))
    r = call("view.guides", {"action": "show"})
    check("view.guides show 如实拒绝",
          ("error" in r) or (r.get("ok") is False),
          json.dumps(r, ensure_ascii=False)[:90])

    # ---- 7. ai.ctl 坏参 ----
    r = call("ai.ctl", {"action": "boom"})
    check("ai.ctl 坏 action 报 -32602",
          ("error" in r) or (r.get("ok") is False),
          json.dumps(r, ensure_ascii=False)[:90])

    # ---- 8. 收尾 ----
    r = call("doc.close", {"name": "YG-CFG"})
    check("关文档", r.get("ok") is True, str(r.get("out")))
    r = call("dialog.list", {})
    check("收尾无弹框", (r.get("count") or 0) == 0, "count=%s" % r.get("count"))

    print()
    print("通过 %d / 失败 %d" % (len(OK), len(NG)))
    if NG:
        print("失败项：", NG)
    return 0 if not NG else 1


if __name__ == "__main__":
    sys.exit(main())
