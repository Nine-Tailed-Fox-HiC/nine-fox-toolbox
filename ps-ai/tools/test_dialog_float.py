# -*- coding: utf-8 -*-
"""dialog.float —— 浮动框（PSFloatC）枚举与关闭的回归。

背景（2026-11-18）：dialog.list 以前只认 PSDialogBox 类，所以「渐隐」「图像大小」
这类 PSFloatC 浮动框永远枚举不到。它们一弹出来 ExtendScript 就整个堵死
（jsx 超时、ping 的 generator 探活超时），只能靠人肉 UIA 找「取消」按钮点掉。
现在 _dialog_kind() 同时认 PSDialogBox 与 PSFloatC，dialog.answer 支持
按 hwnd / kind 点名关。

这一套**不调用 Fade**：Fade 会把 PS 的引擎搞死，救不回来（已记录在
capability 的 float_dialog_trap 段）。这里改用「图像大小」这条同样会弹
PSFloatC 但能安全取消的命令，或者干脆只用 dialog.list 的结构断言。
"""
import json
import os
import sys
import time
import urllib.request

AG = "http://127.0.0.1:8771/rpc"
OK = 0
FAIL = 0


def rpc(m, p=None, t=90):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": m, "params": p or {}}).encode()
    q = urllib.request.Request(AG, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(q, timeout=t) as r:
            d = json.loads(r.read().decode())
    except Exception as e:
        return {"_e": str(e)[:80]}
    if "result" in d:
        return d["result"]
    err = d.get("error") or {}
    return {"_code": err.get("code"), "_msg": (err.get("message") or "")[:160]}


def jsx(s, t=30):
    return (rpc("jsx.eval", {"source": s, "timeout": t}, t + 25) or {}).get("out")


def check(name, cond, extra=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("PASS %s %s" % (name, extra))
    else:
        FAIL += 1
        print("FAIL %s %s" % (name, extra))


def dlg():
    d = rpc("dialog.list", {}, 40)
    if "count" not in (d or {}):
        # 8771 刚重启时第一发常失败，重试一次
        time.sleep(1.0)
        d = rpc("dialog.list", {}, 40)
    return d.get("count"), d.get("kinds") or [], d.get("dialogs") or [], d


print("=== 0. _dialog_kind 纯函数（不依赖 PS 有框，任何时候都该过）===")
# 端到端那几段只有在真的弹出 PSFloatC 时才验证得到识别逻辑；
# 把三种类的判定单独拧出来，改坏 startswith 大小写在无框机器上也能发现。
_kind_src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agent", "psagent.py")
if os.path.exists(_kind_src):
    import importlib.util
    _spec = importlib.util.spec_from_file_location("_psagent_probe", _kind_src)
    _mod = importlib.util.module_from_spec(_spec)
    try:
        _spec.loader.exec_module(_mod)
        _dk = getattr(_mod, "_dialog_kind", None)
    except Exception as e:
        _dk = None
        print("   !! import psagent 失败：%r" % (e,))
    if callable(_dk):
        check("0.1 PSDialogBox 认得出", _dk("PSDialogBox") == "PSDialogBox")
        check("0.2 PSFloatC 认得出", _dk("PSFloatC") == "PSFloatC")
        check("0.3 小写也认（大小写不敏感）", _dk("psfloatc") == "PSFloatC")
        check("0.4 带尾缀的类名也认", _dk("PSFloatC.Something") == "PSFloatC")
        check("0.5 #32770 不算对话框", _dk("#32770") == "")
        check("0.6 Photoshop 主窗不算", _dk("Photoshop") == "")
        check("0.7 空串不算", _dk("") == "")
        check("0.8 None 不算", _dk(None) == "")
    else:
        check("0.x 找得到 _dialog_kind", False, "psagent.py 里没有这个函数")
else:
    check("0.x 找得到 psagent.py", False, _kind_src)

print("=== PREP ===")
# 先把可能残留的框全部关掉（含 PSFloatC）
for _ in range(4):
    d = rpc("dialog.list", {}, 40)
    if not d.get("count"):
        break
    rpc("dialog.answer", {"action": "close", "wait": 4}, 80)
    time.sleep(1.0)
c0, k0, _, _ = dlg()
check("PREP 无残留弹框", c0 == 0, "count=%s" % c0)

# 建文档：PS 刚重启时 documents.add / doc.new 常报 IOError，重试三次再兜底 bare add
docs = jsx("String(app.documents.length)")
for i in range(3):
    if docs not in (None, "", "0"):
        break
    r = rpc("doc.new", {"width": 500, "height": 350, "name": "yg-float-test"}, 160)
    print("   doc.new #%d -> ok=%s out=%s" % (i + 1, (r or {}).get("ok"), (r or {}).get("out")))
    time.sleep(2.0)
    docs = jsx("String(app.documents.length)")
if docs in (None, "", "0"):
    jsx("app.documents.add()")
    time.sleep(1.5)
    docs = jsx("String(app.documents.length)")
check("PREP 有文档", docs not in (None, "", "0"), "docs=%s" % docs)
jsx("var d=app.activeDocument;var L=d.artLayers.add();L.name='FT';d.activeLayer=L;"
    "var c=new SolidColor();c.rgb.red=180;c.rgb.green=180;c.rgb.blue=90;"
    "d.selection.selectAll();d.selection.fill(c);d.selection.deselect();'ok'")

print("\n=== 1. dialog.list 的新字段 ===")
_, _, _, raw = dlg()
check("1.1 返回带 kinds 字段", "kinds" in (raw or {}), "keys=%s" % sorted((raw or {}).keys()))
check("1.2 note 提到 PSDialogBox", "PSDialogBox" in (raw.get("note") or ""))
check("1.3 note 提到 PSFloatC", "PSFloatC" in (raw.get("note") or ""))

print("\n=== 2. 弹一个 PSFloatC（图像大小）===")
# 用 ui.clickAid 而不是 shortcut.send：快捷键要求 PS 在前台且能收到全局键，
# 而 clickAid 自己会 force_front + 点菜单，稳定得多（实测 5.3 秒弹出，kids=23）。
r = rpc("ui.clickAid", {"name": "图像", "aid": "1030", "timeout": 200}, 260)
check("2.1 clickAid 返回", isinstance(r, dict) and r.get("ok") is True,
      "menu=%s aid=%s ms=%s" % ((r or {}).get("menu"), (r or {}).get("aid"), (r or {}).get("ms")))
time.sleep(2.0)
cnt, kinds, items, _ = dlg()
if cnt:
    check("2.2 看到了浮动框", "PSFloatC" in kinds, "count=%s kinds=%s" % (cnt, kinds))
    w = items[0]
    check("2.3 带 kind 字段", w.get("kind") == "PSFloatC", "kind=%s class=%s" % (w.get("kind"), w.get("class")))
    check("2.4 标题是「图像大小」或「渐隐」", w.get("title") in ("图像大小", "渐隐"), "title=%r" % w.get("title"))
    kids = w.get("children") or []
    texts = [k.get("text") for k in kids if k.get("text")]
    check("2.5 能读到子控件文字", len(texts) > 0, "kids=%d texts=%s" % (len(kids), texts[:4]))
    print("\n=== 3. 按 kind 点名关掉 ===")
    a = rpc("dialog.answer", {"action": "close", "kind": "PSFloatC", "wait": 5}, 90)
    check("3.1 关的是 PSFloatC", a.get("class") == "PSFloatC", "class=%s" % a.get("class"))
    check("3.2 closed=True", a.get("closed") is True, "closed=%s after=%s" % (a.get("closed"), a.get("dialogs_after")))
    check("3.3 关完没有框了", a.get("dialogs_after") == 0, "after=%s" % a.get("dialogs_after"))
else:
    check("2.2 看到了浮动框", False, "count=0 —— 命令可能没弹框，也可能是前台没抢到")
    check("2.3 带 kind 字段", False, "")
    check("2.4 标题是「图像大小」或「渐隐」", False, "")
    check("2.5 能读到子控件文字", False, "")
    check("3.1 关的是 PSFloatC", False, "")
    check("3.2 closed=True", False, "")
    check("3.3 关完没有框了", False, "")

print("\n=== 4. 负例 ===")
a = rpc("dialog.answer", {"action": "close", "kind": "NoSuchKind", "wait": 3}, 80)
check("4.1 坏 kind 被拒（没框时是「当前没有对话框」）",
      a.get("_code") == -32602 or a.get("answered") is False,
      "code=%s msg=%s" % (a.get("_code"), (a.get("_msg") or a.get("reason") or "")[:60]))
a = rpc("dialog.answer", {"action": "bogus"}, 80)
check("4.2 坏 action 被拒", a.get("_code") == -32602 or a.get("ok") is not True,
      "code=%s" % a.get("_code"))

print("\n=== 5. jsx 活着 + 零残留 ===")
# 关框之后引擎要缓一两秒才回得来（实测关完立刻读是 None，等 3 秒就 28.0.0），
# 所以这里重试三次再判。
v = None
for i in range(3):
    v = jsx("String(app.version)", 40)
    if v not in (None, ""):
        break
    time.sleep(3.0)
check("5.1 jsx 可执行", v not in (None, ""), "jsx=%r" % v)
c9, k9, _, _ = dlg()
check("5.2 零残留弹框", c9 == 0, "count=%s kinds=%s" % (c9, k9))
ok = (rpc("ping", {}, 40) or {}).get("channels", {}).get("usable")
check("5.3 通道仍可用", ok == "generator", "usable=%s" % ok)

print("\n%d/%d exit=%d" % (OK, OK + FAIL, 1 if FAIL else 0))
sys.exit(1 if FAIL else 0)
