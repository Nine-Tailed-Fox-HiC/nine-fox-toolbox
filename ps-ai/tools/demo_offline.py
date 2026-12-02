# -*- coding: utf-8 -*-
"""离线能力演示 —— 不依赖 CEP 面板，不碰 Photoshop 进程。

用途：在面板还没打开（或 PS 根本没装）时，证明 AI 这一层已经可用：
  HTTP 8771 的 ai.call  ->  本地 AI 桥 8770  ->  去背 / 超分 / 擦除  ->  输出文件

跑法：
  & 'A:\\工作区\\photoshop\\ai\\.venv\\Scripts\\python.exe' -X utf8 demo_offline.py [图片路径]
"""
import glob
import json
import os
import sys
import time
import urllib.request

AGENT = os.environ.get("PSAGENT_URL", "http://127.0.0.1:8771/")
AI = os.environ.get("PSAI_URL", "http://127.0.0.1:8770/")
OUT = os.environ.get("YG_OUT", r"A:\工作区\photoshop\WORKSPACE")


def rpc(method, params=None, timeout=180):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                      ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(AGENT, data=body,
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
        return d, int((time.time() - t0) * 1000)
    except Exception as e:
        return {"error": {"message": str(e)}}, int((time.time() - t0) * 1000)


def pick_image():
    if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]):
        return sys.argv[1]
    pats = [r"C:\Users\黄金斌\Pictures\*.jpg", r"C:\Users\黄金斌\Pictures\*.jpeg",
            r"A:\工作区\photoshop\WORKSPACE\*.jpg", r"A:\工作区\photoshop\WORKSPACE\*.png"]
    for p in pats:
        hits = sorted(glob.glob(p), key=os.path.getmtime, reverse=True)
        if hits:
            return hits[0]
    return None


def main():
    rows = []
    d, ms = rpc("ping", timeout=10)
    rows.append(("ping", "ok" if "result" in d else "fail", ms, ""))
    d, ms = rpc("panel.state", timeout=10)
    ps = (d.get("result") or {}) if "result" in d else {}
    rows.append(("panel.state", "ok", ms, f"alive={ps.get('alive')}"))

    src = pick_image()
    if not src:
        print("找不到测试图片，直接退出")
        return 1
    rows.append(("源图", os.path.basename(src), 0, f"{os.path.getsize(src)//1024} KB"))

    for op, extra in (("remove_bg", {}), ("upscale", {})):
        d, ms = rpc("ai.call", {"op": op, "path": src, "max": 1024, **extra}, timeout=600)
        res = d.get("result") or {}
        if res.get("ok"):
            out = res.get("file") or ""
            rows.append((f"ai.{op}", "ok", ms, f"{os.path.basename(out)} {res.get('size')}"))
        else:
            rows.append((f"ai.{op}", "fail", ms, json.dumps(d.get("error") or res, ensure_ascii=False)[:120]))

    w = max(len(r[0]) for r in rows)
    print()
    print("  离线能力自检（不需要 PS 面板）")
    print("  " + "-" * 62)
    for name, st, ms, note in rows:
        print(f"  {name:<{w}}  {st:<6} {ms:>7} ms  {note}")
    print("  " + "-" * 62)
    ok = sum(1 for r in rows if r[1] in ("ok",))
    print(f"  通过 {ok}/{len(rows)}；输出目录 {OUT}")
    return 0 if ok >= 3 else 1


if __name__ == "__main__":
    sys.exit(main())
