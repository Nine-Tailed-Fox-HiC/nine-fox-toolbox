# -*- coding: utf-8 -*-
"""端到端演示：打开照片 → AI 去背 → 贴回 PS 新图层 → 导出。
全程只走 HTTP 8771（豆包将来就走这条路），不碰 COM。"""
import base64
import json
import os
import sys
import time
import urllib.request

AGENT = "http://127.0.0.1:8771/"
PHOTO = r"C:\Users\黄金斌\Pictures\微信图片_20260810124652_117707_1.jpg"
OUT = r"A:\工作区\photoshop\WORKSPACE\demo-e2e.png"

_id = 0


def rpc(method, params=None, timeout=300):
    global _id
    _id += 1
    body = json.dumps({"jsonrpc": "2.0", "id": _id, "method": method,
                       "params": params or {}}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(AGENT, data=body,
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def show(tag, res):
    if "error" in res:
        print(f"[{tag}] ERROR {res['error']}")
        return None
    return res["result"]


t0 = time.time()

r = show("open", rpc("jsx.eval", {"source":
    "var f=new File('%s'); app.open(f); "
    "'OPENED:'+app.activeDocument.name+' '+app.activeDocument.width.as('px')+'x'+app.activeDocument.height.as('px');"
    % PHOTO.replace("\\", "/")}))
print("[open]", r.get("out", "").replace("\n", " "))

r = show("ai", rpc("ai.call", {"op": "remove_bg", "path": PHOTO.replace("\\", "/")}))
print("[ai]", {k: r.get(k) for k in ("ok", "ms")}, r.get("result", {}).get("file"))
bg = r["result"]["file"]

with open(bg, "rb") as f:
    b64 = base64.b64encode(f.read()).decode("ascii")
print("[b64]", len(b64), "chars")

r = show("put", rpc("image.put", {"png_b64": b64, "name": "AI 去背", "x": 0, "y": 0}))
print("[put]", r)

r = show("export", rpc("doc.export", {"path": OUT.replace("\\", "/")}))
print("[export]", r)

print("[total] %.1f s" % (time.time() - t0))
