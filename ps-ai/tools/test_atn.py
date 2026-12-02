# -*- coding: utf-8 -*-
"""atn.parse 回归：读 .atn / .asl 的字符串层。

跑法：
    python test_atn.py
需要 8771 在线。
"""
import json
import os
import sys
import time
import urllib.request

AG = "http://127.0.0.1:8771/rpc"
BASE = r"S:\Photoshop\包体\Adobe Photoshop 2027"

ok = 0
fail = 0


def rpc(m, p=None, t=240):
    b = json.dumps({"jsonrpc": "2.0", "id": 1, "method": m, "params": p or {}}).encode()
    q = urllib.request.Request(AG, data=b, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(q, timeout=t) as r:
            d = json.loads(r.read().decode())
    except Exception as e:
        return {"_exc": str(e)[:100]}
    if "error" in d:
        return {"_code": d["error"].get("code"), "_msg": d["error"].get("message")}
    return d.get("result") or {}


def check(name, cond, extra="", ms=None):
    global ok, fail
    if cond:
        ok += 1
        print("PASS  %-42s %s%s" % (name, extra, "" if ms is None else " (%d ms)" % ms))
    else:
        fail += 1
        print("FAIL  %-42s %s" % (name, extra))


print("==== atn.parse 回归 ====")

# 1) 单文件
f1 = os.path.join(BASE, "Presets", "Actions", "Commands.atn")
t0 = time.time()
r = rpc("atn.parse", {"target": f1})
ms = int((time.time() - t0) * 1000)
check("单文件 atn.parse 返回 ok", r.get("ok") is True, str(r)[:110], ms)
check("file_count = 1", r.get("file_count") == 1, "file_count=%r" % r.get("file_count"))
files = r.get("files") or []
check("files 有一项", len(files) == 1, "len=%d" % len(files))
if files:
    f = files[0]
    check("kind = atn", f.get("kind") == "atn", "kind=%r" % f.get("kind"))
    check("bytes > 0", (f.get("bytes") or 0) > 0, "bytes=%r" % f.get("bytes"))
    check("title 含 $$$", "$$$" in (f.get("title") or ""), "title=%r" % (f.get("title") or "")[:60])
    check("名字数 ≥ 10", (f.get("name_count") or 0) >= 10, "name_count=%r" % f.get("name_count"))
    check("标签数 ≥ 10", (f.get("label_count") or 0) >= 10, "label_count=%r" % f.get("label_count"))
check("total_names > 0", (r.get("total_names") or 0) > 0, "total=%r" % r.get("total_names"))

# 2) 目录模式
d1 = os.path.join(BASE, "Required")
t0 = time.time()
r2 = rpc("atn.parse", {"target": d1})
ms = int((time.time() - t0) * 1000)
check("目录模式 ok", r2.get("ok") is True, str(r2)[:110], ms)
check("目录里有 ≥ 2 个文件", (r2.get("file_count") or 0) >= 2, "file_count=%r" % r2.get("file_count"))
kinds = [x.get("kind") for x in (r2.get("files") or [])]
check("目录里既有 atn 也有 asl", "atn" in kinds and "asl" in kinds, "kinds=%r" % kinds)
check("目录 total_names > 100", (r2.get("total_names") or 0) > 100, "total=%r" % r2.get("total_names"))

# 3) grep
t0 = time.time()
r3 = rpc("atn.parse", {"target": d1, "grep": "shadow"})
ms = int((time.time() - t0) * 1000)
check("grep 返回 ok", r3.get("ok") is True, str(r3)[:110], ms)
gn = r3.get("grep_names") or []
gl = r3.get("grep_labels") or []
check("grep shadow 命中名字", len(gn) >= 1, "names=%r" % gn[:6])
check("grep shadow 命中标签", len(gl) >= 1, "labels=%r" % gl[:4])
check("命中项都含 shadow", all("shadow" in x.lower() for x in gn + gl),
      "bad=%r" % [x for x in gn + gl if "shadow" not in x.lower()][:3])

# 4) grep 无命中
r4 = rpc("atn.parse", {"target": d1, "grep": "zzz_not_exist_zzz"})
check("grep 无命中不报错", r4.get("ok") is True and not (r4.get("grep_names") or []),
      "names=%r" % (r4.get("grep_names") or []))

# 5) 大 .asl
big = os.path.join(BASE, "Required", "Legacy Styles and More.asl")
t0 = time.time()
r5 = rpc("atn.parse", {"target": big})
ms = int((time.time() - t0) * 1000)
check("12 MB 的 .asl 能读", r5.get("ok") is True and (r5.get("total_names") or 0) > 100,
      "total_names=%r" % r5.get("total_names"), ms)
b5 = (r5.get("files") or [{}])[0]
check("大 .asl 的 kind = asl", b5.get("kind") == "asl", "kind=%r" % b5.get("kind"))

# 6) 负例
r6 = rpc("atn.parse", {"target": r"S:\no\such\file.atn"})
check("坏路径被拒（-32602）", r6.get("_code") == -32602, str(r6)[:120])
r7 = rpc("atn.parse", {})
check("缺 target 被拒（-32602）", r7.get("_code") == -32602, str(r7)[:120])
r8 = rpc("atn.parse", {"target": os.path.join(BASE, "photoshop.js")})
check("非 atn/asl 文件也被处理（不崩）", r8.get("ok") is True or r8.get("_code") in (-32602, -32603),
      str(r8)[:110])

# 7) 收尾
p = rpc("ping", {}, 60)
ch = (p.get("channels") or {})
check("ping 仍可用", bool(ch.get("usable")), "usable=%r" % ch.get("usable"))
dl = rpc("dialog.list", {}, 30)
check("零残留弹框", (dl.get("count") or 0) == 0, "count=%r" % dl.get("count"))

print("\n通过 %d / 失败 %d" % (ok, fail))
sys.exit(0 if fail == 0 else 1)
