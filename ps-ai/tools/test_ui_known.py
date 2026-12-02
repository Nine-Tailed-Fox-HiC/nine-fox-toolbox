# -*- coding: utf-8 -*-
"""ui.known 菜单命令表回归：验查得到、分类对、缺项如实报。"""
import json
import urllib.request

AG = "http://127.0.0.1:8771/rpc"
n_pass = n_fail = 0


def rpc(m, p=None, t=60):
    b = json.dumps({"jsonrpc": "2.0", "id": 1, "method": m, "params": p or {}}).encode()
    q = urllib.request.Request(AG, data=b, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(q, timeout=t) as r:
            d = json.loads(r.read().decode())
    except Exception as e:
        return {"ok": False, "_exc": str(e)[:80]}
    if "error" in d:
        return {"ok": False, "_code": d["error"].get("code"),
                "_msg": d["error"].get("message")}
    return d.get("result") or {"ok": False}


def check(title, cond, extra=""):
    global n_pass, n_fail
    if cond:
        n_pass += 1
        print("PASS  %-30s %s" % (title, str(extra)[:90]))
    else:
        n_fail += 1
        print("FAIL  %-30s %s" % (title, str(extra)[:90]))


print("== ui.known 菜单命令表 ==")

# 1) 概况
r = rpc("ui.known", {})
check("概况可读", r.get("ok") is True, r.get("via"))
check("有已验证菜单", len(r.get("menus_verified") or []) >= 3,
      r.get("menus_verified"))
check("有危险菜单", len(r.get("menus_dangerous") or []) >= 2,
      r.get("menus_dangerous"))
check("带识别手段", len(r.get("how_identified") or []) >= 3,
      (r.get("how_identified") or [""])[0][:50])
check("带硬规矩", len(r.get("hard_rules") or []) >= 3,
      (r.get("hard_rules") or [""])[0][:50])
check("safe 不含 _ 键", not any(k.startswith("_") for k in (r.get("menus_safe") or [])),
      r.get("menus_safe"))

# 2) 查一个已验证的
r2 = rpc("ui.known", {"name": "选择", "aid": "1017"})
check("选择 1017 = verified", r2.get("status") == "verified", r2.get("name"))
check("1017 名字是「全部」", r2.get("name") == "全部", r2.get("name"))
check("1017 带证据", bool(r2.get("evidence")), (r2.get("evidence") or "")[:60])

# 3) 查一个危险的
r3 = rpc("ui.known", {"name": "图层", "aid": "1135"})
check("图层 1135 = dangerous", r3.get("status") == "dangerous", r3.get("status"))
check("1135 说明为什么", bool(r3.get("why")), (r3.get("why") or "")[:60])

# 4) 查一个 safe 未定名的
r4 = rpc("ui.known", {"name": "窗口", "aid": "1098"})
check("窗口 1098 = safe_unidentified", r4.get("status") == "safe_unidentified",
      r4.get("status"))

# 5) 负例
r5 = rpc("ui.known", {"name": "不存在", "aid": "1"})
check("坏菜单名报 unknown", r5.get("status") == "unknown" and r5.get("ok") is False,
      r5.get("status"))

r6 = rpc("ui.known", {"aid": "1017"})
check("只给 aid 不给 name 被拒", r6.get("ok") is False, r6.get("_code"))

# 6) 按菜单列
r7 = rpc("ui.known", {"name": "图像"})
check("按菜单查得到", r7.get("ok") is True and isinstance(r7.get("verified"), dict),
      list((r7.get("verified") or {}).keys()))

# 7) 链路没被拖累
r8 = rpc("ping", {})
check("ping 仍可用", (r8.get("channels") or {}).get("usable") in
      ("generator", "panel", "com"), (r8.get("channels") or {}).get("usable"))

r9 = rpc("jsx.eval", {"source": "String(app.version)"})
check("jsx 仍可执行", (r9.get("out") or "").startswith("28."), r9.get("out"))

r10 = rpc("dialog.list", {})
check("零残留弹框", r10.get("count") == 0, r10.get("count"))

print("\n" + "=" * 44)
print("PASS %d / FAIL %d" % (n_pass, n_fail))
raise SystemExit(0 if n_fail == 0 else 1)
