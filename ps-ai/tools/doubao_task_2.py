#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""豆包完整任务演练（走 MCP stdio，全程不需要 PS、不需要面板）

任务：把一张人像照做成 1 寸证件照
  1) MCP initialize / tools/list                     —— 握手
  2) ps_ai remove_bg  <照片>                          —— 调本地 AI 去背（RMBG-1.4）
  3) Pillow：白底合成 + 按 1 寸(295x413 @300dpi) 裁剪   —— 本地处理
  4) ps_ai upscale（可选，把小图放大到够印）           —— 调 Swin2SR
  5) 产出：证件照_1寸.png + 报告

用法：
  python doubao_task_2.py            # 自动挑 C:\\Users\\<user>\\Pictures 里最新的人像
  python doubao_task_2.py <图片路径>
"""
import base64
import glob
import io
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MCPDIR = os.path.join(ROOT, "mcp")
PY = sys.executable
OUT = os.path.join(ROOT, "ai", "out")
os.makedirs(OUT, exist_ok=True)

from PIL import Image


def say(s=""):
    print(s, flush=True)


def mcp_session(calls):
    """把 initialize + 若干 tools/call 一次喂给 stdio server，返回解析后的响应列表。"""
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2024-11-05"}}]
    for i, (name, args) in enumerate(calls, start=2):
        msgs.append({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                     "params": {"name": name, "arguments": args}})
    payload = "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in msgs)
    cp = subprocess.run([PY, "-X", "utf8", "ps_mcp_server.py"], cwd=MCPDIR,
                        input=payload.encode("utf-8"), capture_output=True, timeout=600)
    out = []
    for line in (cp.stdout or b"").decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out, cp


def pick_photo(argv):
    if len(argv) > 1:
        return argv[1]
    pics = os.path.join(os.path.expanduser("~"), "Pictures")
    cands = []
    for ext in ("*.jpg", "*.jpeg", "*.png"):
        cands += glob.glob(os.path.join(pics, ext))
    good = []
    for c in cands:
        try:
            if os.path.getsize(c) > 15 * 1024 * 1024:
                continue
            im = Image.open(c)
            w, h = im.size
            im.close()
        except Exception:
            continue
        if w <= 0 or h <= 0:
            continue
        if 0.55 <= (w / h) <= 1.6 and (h / w) < 2.2 and w >= 400:
            good.append(c)
    return max(good, key=os.path.getmtime) if good else ""


def main(argv):
    t_all = time.time()
    src = pick_photo(argv)
    if not src or not os.path.isfile(src):
        say("[!] 找不到输入图片")
        return 2
    say("==== 豆包完整任务演练：1 寸证件照 ====")
    say("输入: %s  (%.0f KB)" % (src, os.path.getsize(src) / 1024))

    # ---- 1) MCP 握手 + 去背 ----
    t0 = time.time()
    res, cp = mcp_session([("ps_ai", {"op": "remove_bg", "path": src, "return_b64": True})])
    if not res:
        say("[!] MCP 无响应\n%s" % (cp.stderr or b"").decode("utf-8", "replace")[:600])
        return 3
    init = res[0].get("result", {})
    say("握手: serverInfo=%s" % json.dumps(init.get("serverInfo", {}), ensure_ascii=False))

    cut = None
    for r in res:
        if r.get("id") != 2:
            continue
        content = (r.get("result") or {}).get("content") or []
        text = content[0].get("text") if content else ""
        try:
            payload = json.loads(text)
        except (TypeError, ValueError):
            say("[!] 去背返回无法解析: %s" % str(text)[:200])
            return 4
        res_obj = payload.get("result") or {}
        fpath = res_obj.get("file") or ""
        b64 = res_obj.get("png_b64") or ""
        if fpath and os.path.isfile(fpath):
            cut = Image.open(fpath).convert("RGBA")
        elif b64:
            cut = Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGBA")
        else:
            say("[!] 去背既没 file 也没 png_b64: %s" % json.dumps(payload, ensure_ascii=False)[:300])
            return 4
        say("去背: %.1f 秒  %dx%d" % (time.time() - t0, cut.width, cut.height))

    # ---- 2) 白底合成 ----
    t0 = time.time()
    bg = Image.new("RGBA", cut.size, (255, 255, 255, 255))
    comp = Image.alpha_composite(bg, cut).convert("RGB")
    say("白底合成: %.1f 秒" % (time.time() - t0))

    # ---- 3) 人脸对齐后裁 1 寸（横躺/倒立自拍会先自动转正）----
    t0 = time.time()
    target = (295, 413)  # 25x35mm @300dpi
    try:
        import face_align

        crop, finfo = face_align.crop_id_photo(comp, target=target)
        say("人脸对齐: 旋转 %d° / 置信 %.2f / 正立分 %.2f / 人脸 %s"
            % (finfo["rot"], finfo["score"], finfo.get("upright", 0),
               "检出" if finfo["faces"] else "未检出（退回居中裁）"))
    except Exception as exc:  # 没装 opencv / 没模型时不阻断主流程
        say("人脸对齐不可用（%s），退回居中裁剪" % str(exc)[:60])
        ratio = target[0] / target[1]
        w, h = comp.size
        bbox = cut.split()[-1].getbbox() or (0, 0, w, h)
        cx = (bbox[0] + bbox[2]) // 2
        top = max(0, bbox[1] - int(h * 0.08))
        ch = int(w / ratio)
        if top + ch > h:
            ch = h - top
            cw = int(ch * ratio)
        else:
            cw = w
        left = max(0, min(w - cw, cx - cw // 2))
        crop = comp.crop((left, top, left + cw, top + ch)).resize(target, Image.LANCZOS)
    out1 = os.path.join(OUT, "证件照_1寸.png")
    crop.save(out1, dpi=(300, 300))
    say("输出 %dx%d: %.1f 秒 -> %s" % (target[0], target[1], time.time() - t0, out1))

    # ---- 4) 可选超分（把 1 寸小图放大 4 倍，便于印大尺寸）----
    t_up = None
    try:
        t0 = time.time()
        res2, _ = mcp_session([("ps_ai", {"op": "upscale", "path": out1, "return_b64": True})])
        for r in res2:
            if r.get("id") != 2:
                continue
            content = (r.get("result") or {}).get("content") or []
            payload = json.loads(content[0].get("text")) if content else {}
            b64 = (payload.get("result") or {}).get("png_b64") or ""
            if b64:
                big = Image.open(io.BytesIO(base64.b64decode(b64)))
                out2 = os.path.join(OUT, "证件照_1寸_x4.png")
                big.save(out2)
                t_up = time.time() - t0
                say("超分: %.1f 秒  %dx%d -> %s" % (t_up, target[0], target[1], out2))
    except Exception as e:
        say("[..] 超分跳过: %s" % e)

    # ---- 5) 报告 ----
    rep = os.path.join(ROOT, "logs", "doubao-task2.md")
    os.makedirs(os.path.dirname(rep), exist_ok=True)
    with open(rep, "w", encoding="utf-8") as f:
        f.write("# 豆包完整任务演练：1 寸证件照\n\n")
        f.write("- 时间：%s\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
        f.write("- 输入：`%s`（%.0f KB）\n" % (src, os.path.getsize(src) / 1024))
        f.write("- 通道：MCP stdio（`mcp/ps_mcp_server.py`），不依赖 PS 面板与 COM\n")
        f.write("- 步骤：initialize → `ps_ai remove_bg` → Pillow 白底合成 → 1 寸裁剪 → `ps_ai upscale`\n")
        f.write("- 产出：`%s`（%dx%d @300dpi）\n" % (out1, target[0], target[1]))
        if t_up:
            f.write("- 放大版：`%s`\n" % out2)
        f.write("- 总耗时：%.1f 秒\n" % (time.time() - t_all))
        f.write("\n## 结论\n\n豆包可以用 MCP 独立完成一个完整业务任务（无需人工、无需 PS 前台）。\n")
    say("报告: %s" % rep)
    say("总耗时: %.1f 秒" % (time.time() - t_all))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
