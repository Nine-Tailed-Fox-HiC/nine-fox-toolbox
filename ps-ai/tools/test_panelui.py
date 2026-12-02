# -*- coding: utf-8 -*-
"""panel.ui 回归：面板显隐走快捷键 + 截图像素比对回读。

以前这条是封条（app.panels / panelList / getPanel / showPanel / windowState 全 undefined），
2026-11-19 打通：F 键切面板 + BitBlt 抓客户区 + 像素差判定。
两个坑记在代码里，免得以后重犯：
  PrintWindow 抓 PS 拿到的是静态内容（差 0.03%），必须 BitBlt。
  psagent 不是 per-monitor DPI aware 时 GetClientRect 给逻辑像素（1108x720），
  必须临时切 PER_MONITOR_AWARE_V2 才拿到物理像素（2216x1440）。
"""
import json
import sys
import time
import urllib.request

RPC = "http://127.0.0.1:8771/rpc"
OK = 0
FAIL = 0
FAILED = []


def rpc(method, params=None, timeout=180):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                       "params": params or {}}).encode("utf-8")
    req = urllib.request.Request(RPC, data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            j = json.loads(r.read().decode("utf-8"))
            if "result" in j:
                return j["result"]
            e = j.get("error") or {}
            return {"_err": e, "_code": e.get("code")}
    except Exception as e:
        return {"_err": str(e)}


def check(name, cond, detail=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("PASS %-44s %s" % (name, detail))
    else:
        FAIL += 1
        FAILED.append(name)
        print("FAIL %-44s %s" % (name, detail))


def jsx(src, timeout=90):
    return rpc("jsx.eval", {"source": src}, timeout).get("out")


def dialogs():
    return rpc("dialog.list", {}).get("count")


print("==== panel.ui 回归 ====")

# 0) 前置
if (dialogs() or 0) > 0:
    rpc("dialog.answer", {"action": "close", "wait": 8}, 120)
    time.sleep(1.0)
check("PREP 无残留弹框", (dialogs() or 0) == 0, "count=%s" % dialogs())

docs = jsx("app.documents.length")
if docs in ("0", "", None):
    for _ in range(3):
        rpc("doc.new", {"width": 600, "height": 400, "name": "yg-panel"}, 180)
        if jsx("app.documents.length") not in ("0", "", None):
            break
        time.sleep(1.5)
docs2 = jsx("app.documents.length")
check("PREP 有文档", docs2 not in ("0", "", None), "docs=%s" % docs2)

act = rpc("window.activate", {"explicit": True, "action": "restore"}, 60)
check("PREP PS 拉到前台", act.get("ok") is True,
      "foreground=%s hwnd=%s" % (act.get("foreground"), act.get("hwnd")))
time.sleep(1.0)

# 1) 参数校验
r = rpc("panel.ui", {})
check("1.1 缺 name 被拒", r.get("_code") == -32602, str(r.get("_err"))[:60])
msg = str(r.get("_err"))
check("1.2 文案列了可选面板",
      "actions" in msg and "layers" in msg and "F5" not in msg, msg[:70])
r = rpc("panel.ui", {"name": "channels"})
check("1.3 坏 name 被拒", r.get("_code") == -32602, str(r.get("_err"))[:60])
r = rpc("panel.ui", {"name": "layers", "action": "xyz"})
check("1.4 坏 action 被拒", r.get("_code") == -32602, str(r.get("_err"))[:60])

# 2) layers 切两次
t0 = time.time()
r1 = rpc("panel.ui", {"name": "layers", "action": "toggle", "wait": 2.0})
ms1 = int((time.time() - t0) * 1000)
check("2.1 layers toggle 返回 ok", r1.get("ok") is True, "")
check("2.2 抓到图（reliable）", r1.get("reliable") is True,
      "frozen=%s" % r1.get("frozen"))
p1 = float((r1.get("diff") or {}).get("pct") or 0.0)
check("2.3 layers 切了（pct > 阈值）", p1 > 0.003, "pct=%.5f" % p1)
check("2.4 changed 与 pct 一致", r1.get("changed") == (p1 > 0.003),
      "changed=%s" % r1.get("changed"))
check("2.5 用时 < 25 秒", ms1 < 25000, "%d ms" % ms1)
check("2.6 用了 F7", "F7" in str(r1.get("shortcut")), str(r1.get("shortcut")))

time.sleep(1.2)
r2 = rpc("panel.ui", {"name": "layers", "action": "toggle", "wait": 2.0})
p2 = float((r2.get("diff") or {}).get("pct") or 0.0)
check("2.7 第二下也切了", p2 > 0.003, "pct=%.5f" % p2)
# 两下的幅度不必相等：第一次切的时候画面上可能还有别的变化（比如面板重新排版、
# 画布重绘），实测出现过 15.6% 与 5.3% 两种。判据是「两次都真的切了」，不是「幅度一致」。
check("2.8 两下都远大于阈值", min(p1, p2) > 0.003 and max(p1, p2) < 0.5,
      "%.5f / %.5f" % (p1, p2))

# 3) color 面板（证明不是只有 F7 能走）
time.sleep(1.0)
r3 = rpc("panel.ui", {"name": "color", "action": "toggle", "wait": 2.0})
p3 = float((r3.get("diff") or {}).get("pct") or 0.0)
check("3.1 color toggle 生效", r3.get("ok") is True and p3 > 0.003, "pct=%.5f" % p3)
check("3.2 用了 F6", "F6" in str(r3.get("shortcut")), str(r3.get("shortcut")))
time.sleep(1.0)
r4 = rpc("panel.ui", {"name": "color", "action": "toggle", "wait": 2.0})
check("3.3 color 复原", r4.get("ok") is True,
      "pct=%.5f" % float((r4.get("diff") or {}).get("pct") or 0))

# 4) show / hide 的人话提示
time.sleep(0.8)
r5 = rpc("panel.ui", {"name": "info", "action": "show", "wait": 2.0})
check("4.1 show 有 note", bool(r5.get("note")), str(r5.get("note"))[:60])
check("4.2 show 有 hint", bool(r5.get("hint")), "")
r6 = rpc("panel.ui", {"name": "info", "action": "hide", "wait": 2.0})
check("4.3 hide 也有 note", bool(r6.get("note")), "")
time.sleep(0.8)
r7 = rpc("panel.ui", {"name": "info", "action": "toggle", "wait": 2.0})
check("4.4 info 能 toggle", r7.get("ok") is True, "changed=%s" % r7.get("changed"))

# 5) 收尾
check("5.1 零残留弹框", (dialogs() or 0) == 0, "count=%s" % dialogs())
check("5.2 jsx 仍可用", jsx("String(app.version)") == "28.0.0", "")
ping = rpc("ping", {})
usable = (ping.get("channels") or {}).get("usable")
check("5.3 通道仍可用", usable == "generator", str(usable))

print("\n" + "=" * 44)
print("通过 %d / 失败 %d" % (OK, FAIL))
if FAILED:
    print("失败项：" + " / ".join(FAILED))
sys.exit(0 if FAIL == 0 else 1)
