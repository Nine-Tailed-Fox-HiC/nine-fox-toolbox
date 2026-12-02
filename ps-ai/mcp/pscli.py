#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pscli —— 命令行接管手：任何"只能执行命令"的 Agent（豆包 CUA、Shell 型 Agent）用它接入 PS

用法：
  python pscli.py status
  python pscli.py info
  python pscli.py docs
  python pscli.py doc
  python pscli.py jsx "app.activeDocument.activeLayer.name='hi'; 'ok';"
  python pscli.py jsx --file A:\\path\\script.jsx
  python pscli.py ai remove_bg A:\\in.jpg
  python pscli.py ai upscale  A:\\in.jpg
  python pscli.py ai inpaint  A:\\in.jpg --mask A:\\mask.png
  python pscli.py open  A:\\a.psd
  python pscli.py save  A:\\out.png
  python pscli.py export A:\\flat.png
  python pscli.py guides
  python pscli.py guides add v 100
  python pscli.py guides clear

约定：成功 exit 0 并打印 JSON；失败 exit 1 并打印原因（便于 Agent 判断）。
"""
import json
import os
import sys
import urllib.error
import urllib.request
from urllib.parse import urlencode

AGENT = os.environ.get("PSAGENT_URL", "http://127.0.0.1:8771")
AI = os.environ.get("PSAI_URL", "http://127.0.0.1:8770")


def _doc_sel(rest):
    """从 CLI 参数里取文档定位（豆包 N1）。

    支持 `doc 3` / `doc --index 3` / `doc --name robot_forest.psd`。
    都没有就返回空 dict → 读活动文档。
    """
    p = {}
    if not rest:
        return p
    if "--index" in rest:
        try:
            p["index"] = int(rest[rest.index("--index") + 1])
        except (IndexError, ValueError):
            pass
    elif "--name" in rest:
        try:
            p["name"] = rest[rest.index("--name") + 1]
        except IndexError:
            pass
    else:
        # 裸数字当序号，其余当文档名
        try:
            p["index"] = int(rest[0])
        except ValueError:
            p["name"] = rest[0]
    return p


def _path_sel(rest):
    """从 CLI 尾巴里取路径定位：裸数字当序号，其余当名字。"""
    p = {}
    for a in rest:
        if a.lstrip("-").isdigit():
            p["index"] = int(a)
        else:
            p["name"] = a
    return p


def rpc(method, params=None, timeout=300):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}).encode()
    req = urllib.request.Request(AGENT + "/", data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode())
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise SystemExit(json.dumps({"ok": False, "reason": f"psagent 调用失败/超时 {AGENT}: {e}",
                                     "hint": "先看 /health；如果面板没开且 COM 不通，需要的方法会报错而不是挂住"}, ensure_ascii=False))
    if "error" in data:
        raise SystemExit(json.dumps({"ok": False, "reason": data["error"]}, ensure_ascii=False))
    return data.get("result")


def jsx(src):
    return rpc("jsx.eval", {"source": src})


def q(p):
    return p.replace("\\", "/").replace("'", "\\'")


def _save_opts(path):
    """按目标扩展名返回对应的 SaveOptions 表达式（豆包体检报告 P2-16）。"""
    ext = str(path).lower().rsplit(".", 1)[-1] if "." in str(path) else "png"
    if ext in ("jpg", "jpeg"):
        return "new JPEGSaveOptions()"
    if ext in ("psd", "psb"):
        # 豆包体检报告 P2-12：PSD 必须显式 layers=true，否则存出来是拍平的
        return "(function(){var o=new PhotoshopSaveOptions();o.layers=true;o.alphaChannels=true;return o;})()"
    if ext in ("jpg", "jpeg"):
        return "(function(){var o=new JPEGSaveOptions();o.quality=10;o.embedColorProfile=true;return o;})()"
    return "new PNGSaveOptions()"


def main(argv):
    if not argv:
        print(__doc__)
        return 0
    cmd, rest = argv[0], argv[1:]

    if cmd == "rpc":
        # 万能入口：直接调 74 个方法里的任意一个，不用为每个方法加一条命令
        # 用法: pscli.py rpc view.units {"op":"set","unit":"cm"}
        if not rest:
            print("用法: rpc <method> [json]  或  rpc <method> key=value ...", file=sys.stderr)
            return 1
        # PowerShell 会把 JSON 的双引号吃掉（'{"a":1}' 到 python 手里变成 {a:1}），
        # 所以 JSON 解析失败时退回 key=value 形式，两条路都能用。
        raw = rest[1] if len(rest) > 1 else "{}"
        try:
            params = json.loads(raw)
        except Exception:
            params = {}
            for kv in rest[1:]:
                k, _, v = kv.partition("=")
                if not k:
                    continue
                lv = v.lower()
                if lv in ("1", "true", "yes", "on"):
                    params[k] = True
                elif lv in ("0", "false", "no", "off"):
                    params[k] = False
                else:
                    try:
                        params[k] = int(v)
                    except ValueError:
                        try:
                            params[k] = float(v)
                        except ValueError:
                            params[k] = v
        print(json.dumps(rpc(rest[0], params, timeout=180), ensure_ascii=False, indent=2))

    elif cmd == "status":
        out = {"agent": rpc("ping", timeout=15)}
        try:
            out["photoshop"] = rpc("app.info", timeout=20)
        except SystemExit:
            out["photoshop"] = {"ok": False, "reason": "PS 未运行"}
        print(json.dumps(out, ensure_ascii=False, indent=2))

    elif cmd == "info":
        print(json.dumps(rpc("app.info", timeout=60), ensure_ascii=False, indent=2))

    elif cmd == "docs":
        print(json.dumps(rpc("doc.list", timeout=60), ensure_ascii=False, indent=2))

    elif cmd == "doc":
        print(json.dumps(rpc("doc.get", _doc_sel(rest), timeout=60), ensure_ascii=False, indent=2))

    elif cmd == "jsx":
        if rest and rest[0] == "--file":
            src = open(rest[1], encoding="utf-8-sig").read()
        else:
            src = " ".join(rest)
        if not src.strip():
            print("缺少脚本内容", file=sys.stderr)
            return 1
        print(json.dumps(jsx(src), ensure_ascii=False, indent=2))

    elif cmd == "layers":
        print(json.dumps(rpc("layer.list", _doc_sel(rest), timeout=60), ensure_ascii=False, indent=2))

    elif cmd == "thumb":
        n = int(rest[0]) if rest else 800
        print(json.dumps(rpc("doc.thumb", {"max": n}, timeout=180), ensure_ascii=False, indent=2))

    elif cmd == "close":
        print(json.dumps(rpc("doc.close", {"all": ("--all" in rest)}, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "layerset":
        if not rest:
            print("用法: layerset <index> [name=新名] [visible=1] [opacity=80] [blend=MULTIPLY] [grouped=1]", file=sys.stderr)
            return 1
        p = {"index": int(rest[0])}
        for kv in rest[1:]:
            k, _, v = kv.partition("=")
            if k == "name":
                p["name"] = v
            elif k == "visible":
                p["visible"] = v.lower() in ("1", "true", "yes", "on")
            elif k == "opacity":
                p["opacity"] = int(v)
            elif k == "blend":
                p["blend"] = v.upper()
            elif k == "grouped":
                p["grouped"] = v.lower() in ("1", "true", "yes", "on")
        print(json.dumps(rpc("layer.set", p, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "layernew":
        if not rest:
            print("用法: layernew <normal|text|curves|levels|brightness|colorbalance> [key=value ...]", file=sys.stderr)
            return 1
        p = {"kind": rest[0]}
        for kv in rest[1:]:
            k, _, v = kv.partition("=")
            if k in ("size", "x", "y", "gamma"):
                p[k] = float(v)
            elif k in ("index", "in_black", "in_white", "out_black", "out_white", "brightness", "contrast"):
                p[k] = int(v)
            else:
                p[k] = v
        print(json.dumps(rpc("layer.new", p, timeout=180), ensure_ascii=False, indent=2))

    elif cmd == "menu":
        if len(rest) < 1:
            print("用法: menu <rasterize|flatten|mergeVisible|clip|revealAll> [name=层名] [index=N] [type=entire|shape|linked] [on=1|0]")
            return 1
        p = {"op": rest[0]}
        for kv in rest[1:]:
            if "=" in kv:
                k, v = kv.split("=", 1)
                if k == "index":
                    p[k] = int(v)
                elif k == "on":
                    p[k] = v.lower() in ("1", "true", "yes", "on")
                else:
                    p[k] = v
        return rpc("layer.menu", p, timeout=180)
    elif cmd == "colorread":
        return rpc("color.read", {}, timeout=30)
    elif cmd == "histlist":
        return rpc("history.list", {}, timeout=30)
    elif cmd == "panelui":
        # panelui <面板名> [toggle|show|hide]
        #   brush(F5) / color(F6) / layers(F7) / info(F8) / actions(F9)
        if not rest:
            return rpc("panel.ui", {}, timeout=180)
        pp = {"name": rest[0]}
        if len(rest) > 1:
            pp["action"] = rest[1]
        return rpc("panel.ui", pp, timeout=180)
    elif cmd == "history":
        print(json.dumps(rpc("history", {"action": rest[0] if rest else "undo"}, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "sel":
        if not rest:
            print("用法: sel get | sel set <replace|add|subtract|intersect|all|none|inverse> [l,t,r,b]", file=sys.stderr)
            return 1
        if rest[0] == "get":
            print(json.dumps(rpc("selection.get", {"max": 400}, timeout=120), ensure_ascii=False, indent=2))
        else:
            # 兼容两种写法：sel set replace 40 40 260 160  /  sel replace 40 40 260 160
            args = rest[1:] if rest[0] == "set" else rest
            if not args:
                print("用法: sel set <replace|add|subtract|intersect|all|none|inverse> [l,t,r,b]", file=sys.stderr)
                return 1
            p = {"mode": args[0]}
            if len(args) >= 5:
                try:
                    p["bounds"] = [int(float(args[1])), int(float(args[2])),
                                   int(float(args[3])), int(float(args[4]))]
                except ValueError:
                    print("坐标必须是四个数字：l t r b，收到 %s" % args[1:5], file=sys.stderr)
                    return 1
            print(json.dumps(rpc("selection.set", p, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "color":
        if len(rest) < 2:
            print("用法: color <x> <y>", file=sys.stderr)
            return 1
        print(json.dumps(rpc("color.sample", {"x": int(rest[0]), "y": int(rest[1])}, timeout=60), ensure_ascii=False, indent=2))

    elif cmd == "textfmt":
        if not rest:
            print("用法: textfmt [index=N] [size=48] [tracking=100] [leading=60] [hscale=120] [vscale=120] [fauxbold=1] [fauxitalic=1]", file=sys.stderr)
            return 1
        p = {}
        for kv in rest:
            k, _, v = kv.partition("=")
            if k in ("size", "tracking", "leading", "hscale", "vscale"):
                p[k] = float(v)
            elif k in ("index",):
                p[k] = int(v)
            elif k.startswith("faux"):
                p[k] = v.lower() in ("1", "true", "yes", "on")
        print(json.dumps(rpc("text.format", p, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "group":
        if not rest:
            print("用法: group new <组名> | group move <index> <组index> | group tree | group ungroup <index>", file=sys.stderr)
            return 1
        p = {"action": rest[0]}
        if rest[0] == "new" and len(rest) > 1:
            p["name"] = rest[1]
        elif rest[0] in ("move", "ungroup") and len(rest) > 2:
            p["index"] = int(rest[1]); p["group"] = int(rest[2])
        print(json.dumps(rpc("layer.group", p, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "mask":
        if not rest:
            print("用法: mask <invert|add|delete|apply> [index=N]", file=sys.stderr)
            return 1
        p = {"action": rest[0]}
        for kv in rest[1:]:
            k, _, v = kv.partition("=")
            if k == "index":
                p[k] = int(v)
        print(json.dumps(rpc("layer.mask", p, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "smart":
        if len(rest) < 2:
            print("用法: smart <place|convert|rasterize> <路径或index>", file=sys.stderr)
            return 1
        p = {"action": rest[0]}
        if rest[0] == "place":
            p["path"] = rest[1]
        else:
            p["index"] = int(rest[1])
        print(json.dumps(rpc("layer.smart", p, timeout=180), ensure_ascii=False, indent=2))

    elif cmd == "adjust":
        if not rest:
            print("用法: adjust curves|levels|brightness|vibrance|exposure|posterize|blackwhite [k=v ...]", file=sys.stderr)
            return 1
        p = {"kind": rest[0]}
        for kv in rest[1:]:
            k, _, v = kv.partition("=")
            if k in ("gamma", "vibrance", "exposure"):
                p[k] = float(v)
            elif k in ("brightness", "contrast", "in_black", "in_white", "out_black", "out_white", "posterize", "levels"):
                p[k] = int(v)
        print(json.dumps(rpc("layer.adjust", p, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "win":
        if not rest:
            print("用法: win metrics | win capture [out路径] | win state | win dialog | win answer [close|key|click] [vk]", file=sys.stderr)
            return 1
        sub = rest[0]
        if sub == "metrics":
            print(json.dumps(rpc("window.metrics", timeout=60), ensure_ascii=False, indent=2))
        elif sub == "capture":
            out = rest[1] if len(rest) > 1 else "A:/工作区/photoshop/logs/cli-capture.png"
            print(json.dumps(rpc("window.capture", {"out": out, "b64": False}, timeout=120), ensure_ascii=False, indent=2))
        elif sub == "state":
            print(json.dumps(rpc("window.state", timeout=60), ensure_ascii=False, indent=2))
        elif sub == "dialog":
            print(json.dumps(rpc("dialog.list", timeout=60), ensure_ascii=False, indent=2))
        elif sub == "answer":
            p = {"action": rest[1] if len(rest) > 1 else "close"}
            # 第三个参数可以是 vk 数字，也可以是 PSDialogBox / PSFloatC 这种框种类
            if len(rest) > 2:
                a3 = str(rest[2]).strip()
                if a3.lower() in ("psdialogbox", "psfloatc"):
                    p["kind"] = "PSFloatC" if a3.lower() == "psfloatc" else "PSDialogBox"
                else:
                    try:
                        p["vk"] = int(a3)
                    except Exception:
                        p["kind"] = a3
            print(json.dumps(rpc("dialog.answer", p, timeout=60), ensure_ascii=False, indent=2))
        else:
            print("未知 win 子命令", file=sys.stderr)
            return 1

    elif cmd == "new":
        if len(rest) < 2:
            print("用法: new <宽> <高> [name=名] [res=72] [fill=white|black|transparent] [mode=rgb]", file=sys.stderr)
            return 1
        p = {"width": int(rest[0]), "height": int(rest[1])}
        for kv in rest[2:]:
            k, _, v = kv.partition("=")
            if k == "res":
                p["resolution"] = float(v)
            else:
                p[k] = v
        print(json.dumps(rpc("doc.new", p, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "resize":
        if not rest:
            print("用法: resize image|canvas <宽> [高] [res=72] [anchor=center]", file=sys.stderr)
            return 1
        what = rest[0]
        p = {}
        if len(rest) > 1:
            p["width"] = int(rest[1])
        if len(rest) > 2 and rest[2].isdigit():
            p["height"] = int(rest[2])
        for kv in rest:
            k, _, v = kv.partition("=")
            if k == "res":
                p["resolution"] = float(v)
            elif k == "anchor":
                p["anchor"] = v
        print(json.dumps(rpc("doc.resizeCanvas" if what == "canvas" else "doc.resizeImage", p, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "crop":
        # 用法: crop <left> <top> <right> <bottom> [angle=N] [width=N height=N]
        #       crop --from selection
        p = {}
        if rest and rest[0] in ("--from", "-f"):
            p["from"] = rest[1] if len(rest) > 1 else "selection"
            rest = rest[2:]
        nums = []
        for tok in rest:
            if "=" in tok:
                k, v = tok.split("=", 1)
                k = k.strip().lower()
                if k in ("angle", "width", "height"):
                    try:
                        p[k] = float(v)
                    except ValueError:
                        print("%s 需要数字" % k, file=sys.stderr)
                        return 1
            else:
                try:
                    nums.append(float(tok))
                except ValueError:
                    print("多余参数: %s" % tok, file=sys.stderr)
                    return 1
        if len(nums) >= 4:
            p["bounds"] = nums[:4]
        elif "from" not in p:
            print("用法: crop <left> <top> <right> <bottom> [angle=N] [width=N height=N]", file=sys.stderr)
            print("      crop --from selection", file=sys.stderr)
            return 1
        print(json.dumps(rpc("doc.crop", p, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "selrefine":
        # 用法: selrefine feather radius=8 | expand radius=12 | translate dx=10 dy=5
        if not rest:
            print("用法: selrefine feather|expand|contract|smooth|grow|similar|translate "
                  "[radius=N] [dx=N] [dy=N] [contiguous=1]", file=sys.stderr)
            return 1
        p = {"op": rest[0]}
        for tok in rest[1:]:
            if "=" not in tok:
                continue
            k, v = tok.split("=", 1)
            k = k.strip().lower()
            if k in ("radius", "dx", "dy"):
                p[k] = float(v)
            elif k == "contiguous":
                p[k] = v.lower() not in ("0", "false", "no")
        print(json.dumps(rpc("selection.refine", p, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "selpath":
        tol = 2.0
        for tok in rest:
            if tok.startswith("tol="):
                tol = float(tok.split("=", 1)[1])
        print(json.dumps(rpc("selection.toPath", {"tolerance": tol}, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "pathtosel":
        p = {"index": -1}
        for tok in rest:
            if "=" in tok:
                k, v = tok.split("=", 1)
                k = k.strip().lower()
                if k in ("index", "i"):
                    p["index"] = int(v)
                elif k in ("tolerance", "tol"):
                    p["tolerance"] = float(v)
        print(json.dumps(rpc("path.toSelection", p, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "selpaint":
        # 用法: selpaint fill FF6600 [opacity=80] | selpaint stroke 000000 width=3 location=inside
        if len(rest) < 2:
            print("用法: selpaint fill|stroke <HEX> [opacity=N] [width=N] [location=inside|center|outside]",
                  file=sys.stderr)
            return 1
        p = {"mode": rest[0], "color": rest[1]}
        for tok in rest[2:]:
            if "=" not in tok:
                continue
            k, v = tok.split("=", 1)
            k = k.strip().lower()
            if k in ("opacity", "width"):
                p[k] = float(v)
            elif k == "location":
                p[k] = v
        print(json.dumps(rpc("selection.paint", p, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "layerop":
        if not rest:
            print("用法: layerop duplicate|delete|merge|arrange|align|move|link|fill|dist", file=sys.stderr)
            print("      move 支持 dx=N dy=N / x=N y=N / center=1", file=sys.stderr)
            print("      dist [axis=x|y]", file=sys.stderr)
            return 1
        op = rest[0]
        if op == "dist":
            p = {}
            for kv in rest[1:]:
                k, _, v = kv.partition("=")
                p[k] = v
            print(json.dumps(rpc("layer.distribute", p, timeout=180), ensure_ascii=False, indent=2))
            return 0
        m = {"duplicate": "layer.duplicate", "delete": "layer.delete", "merge": "layer.merge",
             "arrange": "layer.arrange", "align": "layer.align", "move": "layer.move",
             "link": "layer.link", "fill": "layer.fill"}
        if op not in m:
            print("未知 op", file=sys.stderr)
            return 1
        p = {}
        for kv in rest[1:]:
            k, _, v = kv.partition("=")
            if k in ("index", "opacity", "fill"):
                p[k] = int(v)
            elif k in ("dx", "dy", "x", "y"):
                p[k] = float(v)
            elif k == "center":
                p[k] = v.lower() in ("1", "true", "yes")
            else:
                p[k] = v
        print(json.dumps(rpc(m[op], p, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "aictl":
        act = rest[0] if rest else "status"
        p = {"action": act}
        for tok in rest[1:]:
            if tok.startswith("wait="):
                p["wait"] = float(tok.split("=", 1)[1])
        if act not in ("status", "start", "stop", "restart"):
            print("用法: aictl [status|start|stop|restart] [wait=40]")
            sys.exit(1)
        _r = rpc("ai.ctl", p, timeout=180)
        print(json.dumps(_r, ensure_ascii=False, indent=2))
        if not _r.get("ok"):
            sys.exit(1)
    elif cmd == "ai":
        if len(rest) < 2:
            print("用法: ai <remove_bg|upscale|inpaint|composite_alpha> <图片> [--mask 蒙版] [--color FFFFFF]", file=sys.stderr)
            return 1
        op, path = rest[0], rest[1]
        form = {"path": path, "as_json": True}
        if "--mask" in rest:
            form["mask_path"] = rest[rest.index("--mask") + 1]
        if "--color" in rest:
            form["color"] = rest[rest.index("--color") + 1]
        body = json.dumps(form, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(f"{AI}/{op}", data=body,
                                     headers={"Content-Type": "application/json; charset=utf-8"})
        with urllib.request.urlopen(req, timeout=900) as r:
            print(json.dumps(json.loads(r.read().decode()), ensure_ascii=False, indent=2))

    elif cmd == "open":
        print(json.dumps(jsx(f"app.open(new File('{q(rest[0])}')); 'OPENED:' + app.activeDocument.name;"), ensure_ascii=False, indent=2))

    elif cmd == "save":
        # 按扩展名分派 SaveOptions（豆包体检报告 P2-16：原来硬编码 PNG，存 .jpg/.psd 必失败）
        opts = _save_opts(rest[0])
        src = (f"var d = app.activeDocument; d.saveAs(new File('{q(rest[0])}'), {opts}, true, "
               f"Extension.LOWERCASE); 'SAVED:' + d.name + ' -> ' + '{q(rest[0])}';")
        print(json.dumps(jsx(src), ensure_ascii=False, indent=2))

    elif cmd == "export":
        opts = _save_opts(rest[0])
        src = (f"var s = app.activeDocument, t = s.duplicate(); t.flatten(); "
               f"var f = new File('{q(rest[0])}'); t.saveAs(f, {opts}, true, Extension.LOWERCASE); "
               f"t.close(SaveOptions.DONOTSAVECHANGES); app.activeDocument = s; 'EXPORTED:' + f.fsName;")
        print(json.dumps(jsx(src), ensure_ascii=False, indent=2))

    elif cmd == "transform":
        # 用法: transform scale=50 | transform scale_x=200 lock_ratio=1
        #       transform rotate=30 anchor=topleft | transform dx=40 dy=20
        #       transform name=图层A scale=80 rotate=-10
        p = {}
        for tok in rest:
            if "=" not in tok:
                continue
            k, v = tok.split("=", 1)
            k = k.strip().lower()
            if k in ("index", "i"):
                try:
                    p["index"] = int(float(v))
                except ValueError:
                    print("index 需要整数", file=sys.stderr)
                    return 1
            elif k in ("name", "layer"):
                p["name"] = v
            elif k == "anchor":
                p["anchor"] = v
            elif k in ("scale", "scale_x", "scale_y", "rotate", "dx", "dy"):
                try:
                    p[k] = float(v)
                except ValueError:
                    print("%s 需要数字" % k, file=sys.stderr)
                    return 1
            elif k in ("lock_ratio", "lock"):
                p["lock_ratio"] = v.strip().lower() in ("1", "true", "yes", "on")
        if not p:
            print("用法: transform scale=50 | scale_x=200 lock_ratio=1 | rotate=30 anchor=topleft "
                  "| dx=40 dy=20 | name=图层A scale=80", file=sys.stderr)
            return 1
        print(json.dumps(rpc("transform", p, timeout=180), ensure_ascii=False, indent=2))

    elif cmd == "clip":
        # 用法: clip on|off|read [name=图层A] [index=0]
        if not rest:
            print("用法: clip on|off|read [name=图层A] [index=0]", file=sys.stderr)
            return 1
        p = {"op": rest[0].lower()}
        for tok in rest[1:]:
            if "=" not in tok:
                continue
            k, v = tok.split("=", 1)
            k = k.strip().lower()
            if k in ("index", "i"):
                try:
                    p["index"] = int(float(v))
                except ValueError:
                    print("index 需要整数", file=sys.stderr)
                    return 1
            elif k in ("name", "layer"):
                p["name"] = v
        if p["op"] not in ("on", "off", "read"):
            print("op 只能是 on / off / read", file=sys.stderr)
            return 1
        print(json.dumps(rpc("layer.clip", p, timeout=90), ensure_ascii=False, indent=2))

    elif cmd == "trnf":
        # 用法: trnf scale=50 | trnf width=300 | trnf rotate=30 | trnf dx=40 dy=20
        #       trnf name=图层A scale_x=200 scale_y=50
        p = {}
        for tok in rest:
            if "=" not in tok:
                continue
            k, v = tok.split("=", 1)
            k = k.strip().lower()
            if k in ("index", "i"):
                try:
                    p["index"] = int(float(v))
                except ValueError:
                    print("index 需要整数", file=sys.stderr)
                    return 1
            elif k in ("name", "layer"):
                p["name"] = v
            elif k in ("scale", "scale_x", "scale_y", "width", "height",
                       "rotate", "dx", "dy"):
                try:
                    p[k] = float(v)
                except ValueError:
                    print("%s 需要数字" % k, file=sys.stderr)
                    return 1
        if not p:
            print("用法: trnf scale=50 | width=300 | rotate=30 | dx=40 dy=20 "
                  "| name=图层A scale_x=200 scale_y=50", file=sys.stderr)
            return 1
        print(json.dumps(rpc("layer.trnf", p, timeout=180), ensure_ascii=False, indent=2))

    elif cmd == "panelsubmit":
        # panelsubmit '<json 数组>'  或  panelsubmit @file.json
        src = rest[0] if rest else ""
        if not src:
            raise ValueError('用法: panelsubmit \'[{"_obj":"get",...}]\'  或 panelsubmit @desc.json')
        if src.startswith("@"):
            import io as _io
            raw = _io.open(src[1:], encoding="utf-8").read()
        else:
            raw = src
        am = json.loads(raw)
        if isinstance(am, dict):
            am = [am]
        return rpc("panel.submit", {"am": am, "timeout": 120}, timeout=240)
    elif cmd == "panelprobe":
        return rpc("panel.probe", {"timeout": 45}, timeout=120)
    elif cmd == "styleexport":
        path = rest[0] if rest else ""
        if not path:
            raise SystemExit("用法: styleexport <asl路径> [图层名|序号]")
        p = {"path": path}
        if len(rest) > 1:
            _put_sel(p, rest[1])
        print(text(rpc("layer.styleExport", p, timeout=120)))

    elif cmd == "styleclear":
        p = {}
        if rest:
            _put_sel(p, rest[0])
        print(text(rpc("layer.styleClear", p, timeout=120)))

    elif cmd == "uimenubar":
        r = rpc("ui.menubar", {}, timeout=180)
        out(r)
        return 0
    elif cmd == "uiitems":
        if not rest:
            raise ValueError("uiitems <主菜单名>   例: uiitems 图层")
        r = rpc("ui.items", {"name": rest[0]}, timeout=180)
        if r.get("ok"):
            print("菜单 %s  子项 %s  可点 %s 个"
                  % (r.get("menu"), r.get("count"), len(r.get("clickable") or [])))
            for i, it in enumerate(r.get("items") or []):
                if it.get("type") != "MenuItemControl":
                    print("  [%2d] ---- 分隔 ----" % i)
                    continue
                print("  [%2d] aid=%-10s %s"
                      % (i, it.get("aid") or "(无)", "可点" if it.get("enabled") else "灰"))
        else:
            out(r)
        return 0
    elif cmd == "sclist":
        g = rest[0] if rest else ""
        r = rpc("shortcut.list", {"grep": g} if g else {})
        rows = (r or {}).get("commands") or []
        print("快捷键表 %s 条，匹配 %s 条（来源 %s）"
              % (r.get("total"), r.get("matched"), r.get("source")))
        for c in rows[:60]:
            print("  id=%-6s %-32s %s"
                  % (c.get("id") or "-", (c.get("name") or "")[:32],
                     c.get("shortcut") or "（无快捷键）"))
        if len(rows) > 60:
            print("  …… 还有 %d 条，用 grep 缩一下" % (len(rows) - 60))
    elif cmd == "scsend":
        # scsend 1808 / scsend "Auto Tone"
        if not rest:
            raise ValueError('用法: scsend <命令ID|命令名>，例如 scsend 1808 或 scsend "Auto Tone"')
        key = rest[0]
        p = {"id": key} if key.isdigit() else {"name": " ".join(rest)}
        r = rpc("shortcut.send", p, timeout=180)
        print("发了 %s（id=%s，快捷键 %s）"
              % (r.get("name"), r.get("id"), r.get("shortcut")))
        print("  之前: hist=%s last=%s" % (r.get("before", {}).get("hist"),
                                          r.get("before", {}).get("last")))
        print("  之后: hist=%s last=%s  变了=%s  用时 %s ms"
              % (r.get("after", {}).get("hist"), r.get("after", {}).get("last"),
                 r.get("changed"), r.get("ms")))
        if r.get("dialog_count"):
            print("  !! 弹了 %d 个框：%s —— 用 dialog close 关掉"
                  % (r.get("dialog_count"), r.get("dialog_title")))
    elif cmd == "uiclicksub":
        if len(rest) < 3:
            print("用法: uiclicksub <主菜单> <父项序号> <子项 aid|序号>")
            return 2
        print(json.dumps(rpc("ui.clickSub",
                             {"name": rest[0], "parent": int(rest[1]),
                              "aid": rest[2], "index": rest[2]},
                             timeout=300), ensure_ascii=False, indent=2))
    elif cmd == "uiclick":
        if len(rest) < 2:
            raise ValueError("uiclick <主菜单名> <aid>   例: uiclick 选择 1017（选择 > 全部）")
        r = rpc("ui.clickAid", {"name": rest[0], "aid": rest[1]}, timeout=180)
        if r.get("ok"):
            a = r.get("after") or {}
            print("点了 %s aid=%s  菜单关=%s  用时 %sms"
                  % (r.get("menu"), r.get("aid"), r.get("menu_closed"), r.get("ms")))
            print("  之后: hist=%s last=%s sel=%s"
                  % (a.get("hist"), a.get("last"), a.get("sel")))
        else:
            out(r)
        return 0
    elif cmd == "uiknown":
        if not rest:
            r = rpc("ui.known", {}, timeout=60)
            if r.get("ok"):
                print("已验证的菜单 : %s" % ", ".join(r.get("menus_verified") or []))
                print("危险别盲点   : %s" % ", ".join(r.get("menus_dangerous") or []))
                print("能点但未定名 : %s" % ", ".join(r.get("menus_safe") or []))
            else:
                print(json.dumps(r, ensure_ascii=False, indent=2))
            return 0
        if len(rest) >= 2:
            r = rpc("ui.known", {"name": rest[0], "aid": rest[1]}, timeout=60)
        else:
            r = rpc("ui.known", {"name": rest[0]}, timeout=60)
        if r.get("ok") and r.get("name") and r.get("status"):
            print("%s aid=%s -> %s" % (r.get("menu"), r.get("aid"), r.get("name") or r.get("status")))
            for k in ("evidence", "warning", "note", "why"):
                if r.get(k):
                    print("  %s: %s" % (k, r.get(k)))
        else:
            print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0
    elif cmd == "atnparse":
        if not rest:
            print("用法: atnparse <文件或目录> [grep词]")
            return 2
        p = {"target": rest[0]}
        if len(rest) > 1:
            p["grep"] = rest[1]
        r = agent("atn.parse", p, 240)
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0 if r.get("ok") else 1

    elif cmd == "amrun":
        # 用法: amrun HStr [desc-json] [dialog=1]
        if not rest:
            print('用法: amrun HStr | amrun Trnf \'{"FTcs":{"enum":["QCSt","Qcsa"]}}\'', file=sys.stderr)
            return 1
        p = {"event": rest[0]}
        for tok in rest[1:]:
            if tok.lower().startswith("dialog="):
                p["dialog"] = tok.split("=", 1)[1].lower() in ("1", "true", "yes", "on")
            elif tok.startswith("{"):
                try:
                    p["desc"] = json.loads(tok)
                except Exception as e:
                    print("desc 不是合法 JSON：%s" % e, file=sys.stderr)
                    return 1
        print(json.dumps(rpc("am.run", p, timeout=180), ensure_ascii=False, indent=2))

    elif cmd == "colorrange":
        # 用法: colorrange [fuzziness=40] [rgb=255,0,0 | hex=FF0000]
        p = {}
        for tok in rest:
            if "=" not in tok:
                continue
            k, v = tok.split("=", 1)
            k = k.strip().lower()
            if k == "fuzziness":
                try:
                    p["fuzziness"] = float(v)
                except ValueError:
                    print("fuzziness 需要数字", file=sys.stderr)
                    return 1
            elif k == "rgb":
                try:
                    p["rgb"] = [int(x) for x in v.split(",")]
                except ValueError:
                    print("rgb 要写成 r,g,b", file=sys.stderr)
                    return 1
            elif k == "hex":
                p["hex"] = v
        print(json.dumps(rpc("selection.colorRange", p, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "subject":
        # 用法: subject [all=1]
        p = {}
        if rest and rest[0].lower() in ("all", "1", "true"):
            p["sample_all_layers"] = True
        print(json.dumps(rpc("selection.subject", p, timeout=240), ensure_ascii=False, indent=2))

    elif cmd == "defringe":
        # 用法: defringe [width=1.0] [name=图层A] [index=0]
        p = {}
        for tok in rest:
            if "=" not in tok:
                try:
                    p["width"] = float(tok)
                    continue
                except ValueError:
                    continue
            k, v = tok.split("=", 1)
            k = k.strip().lower()
            if k == "width":
                try:
                    p["width"] = float(v)
                except ValueError:
                    print("width 需要数字", file=sys.stderr)
                    return 1
            elif k in ("index", "i"):
                try:
                    p["index"] = int(float(v))
                except ValueError:
                    print("index 需要整数", file=sys.stderr)
                    return 1
            elif k in ("name", "layer"):
                p["name"] = v
        print(json.dumps(rpc("layer.defringe", p, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "huesat":
        # 用法: huesat hue=-30 [saturation=10] [lightness=0] [colorize=1] [name=图层A]
        p = {}
        for tok in rest:
            if "=" not in tok:
                continue
            k, v = tok.split("=", 1)
            k = k.strip().lower()
            if k in ("hue", "h", "saturation", "s", "lightness", "l"):
                key = {"h": "hue", "s": "saturation", "l": "lightness"}.get(k, k)
                try:
                    p[key] = float(v)
                except ValueError:
                    print("%s 需要数字" % key, file=sys.stderr)
                    return 1
            elif k in ("colorize", "color"):
                p["colorize"] = v.strip().lower() in ("1", "true", "yes", "on")
            elif k in ("index", "i"):
                try:
                    p["index"] = int(float(v))
                except ValueError:
                    print("index 需要整数", file=sys.stderr)
                    return 1
            elif k in ("name", "layer"):
                p["name"] = v
        if not p:
            print("用法: huesat hue=-30 [saturation=10] [lightness=0] [colorize=1] [name=图层A]",
                  file=sys.stderr)
            return 1
        print(json.dumps(rpc("layer.hueSat", p, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "selborder":
        if len(rest) < 1:
            print("用法: selborder <宽度px> [location]")
            print("  例: selborder 8")
            print("      selborder 20 center")
            return 1
        try:
            p = {"width": float(rest[0])}
        except ValueError:
            print("宽度必须是数字，收到: %s" % rest[0])
            return 1
        if len(rest) > 1:
            p["location"] = rest[1]
        print(json.dumps(rpc("selection.border", p, timeout=120), ensure_ascii=False, indent=2))
        return 0

    elif cmd == "colorset":
        if not rest:
            print("用法: colorset R,G,B [fg|bg] 或 color --hex FF0000", file=sys.stderr)
            return 1
        p = {"target": "background" if rest[-1] in ("bg", "background") else "foreground"}
        if rest[0].startswith("--hex"):
            p["hex"] = rest[1] if len(rest) > 1 else rest[0].split("=", 1)[-1]
        else:
            p["rgb"] = [int(x) for x in rest[0].split(",")]
        print(json.dumps(rpc("color.set", p, timeout=60), ensure_ascii=False, indent=2))

    elif cmd == "lock":
        p = {}
        for tok in rest:
            if "=" in tok:
                k, v = tok.split("=", 1)
                p[k] = v.lower() in ("1", "true", "on", "yes")
            elif tok in ("all", "position", "transparent", "pixels"):
                p[tok] = True
        if not p:
            p = {"all": True}
        print(json.dumps(rpc("layer.lock", p, timeout=90), ensure_ascii=False, indent=2))

    elif cmd == "channel":
        print(json.dumps(rpc("channel.list", timeout=60), ensure_ascii=False, indent=2))

    elif cmd == "chop":
        # chop                       → info
        # chop add A1                → 新建通道 A1
        # chop store A1              → 把当前选区存进 A1
        # chop load A1               → 把 A1 读成选区
        # chop fill A1 255,0,0 all   → 整条通道填红
        # chop fill A1 #00FF00 sel   → 只填选区里
        # chop remove A1             → 删通道
        if not rest:
            print(json.dumps(rpc("channel.op", {"op": "info"}, timeout=60),
                             ensure_ascii=False, indent=2))
            return 0
        op = rest[0].lower().replace("_", "").replace("-", "")
        p = {"op": op}
        if len(rest) > 1:
            p["name"] = rest[1]
        if op == "fill" and len(rest) > 2:
            col = rest[2]
            if col.startswith("#"):
                p["hex"] = col
            else:
                try:
                    p["rgb"] = [float(v) for v in col.split(",")][:3]
                except ValueError:
                    print("颜色要写成 255,0,0 或 #RRGGBB，收到：%s" % col)
                    return 1
            if len(rest) > 3:
                cov = rest[3].lower()
                p["cover"] = "all" if cov in ("all", "a", "全") else "selection"
        r = rpc("channel.op", p, timeout=120)
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0 if r.get("ok") else 1

    elif cmd == "selstore":
        # selstore              → 自动建 yg-sel-<时间戳>
        # selstore 我的选区       → 存进指定名字的通道
        p = {}
        if rest:
            p["name"] = rest[0]
        r = rpc("selection.store", p, timeout=120)
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0 if r.get("ok") else 1

    elif cmd == "path":
        print(json.dumps(rpc("path.list", timeout=60), ensure_ascii=False, indent=2))

    elif cmd == "pathread":
        # pathread             → 最后一条
        # pathread 0           → 第 0 条
        # pathread --name 工作路径
        print(json.dumps(rpc("path.read", _path_sel(rest), timeout=90), ensure_ascii=False, indent=2))

    elif cmd == "pathbuild":
        # pathbuild 名字 10,10;110,10;110,110          → 闭合三角形
        # pathbuild 名字 10,10;110,10;110,110 open     → 不闭合
        # pathbuild 名字 ... replace=旧路径名
        if len(rest) < 2:
            print("用法: pathbuild <名字> <x,y;x,y;...> [open] [replace=旧名]")
            return 1
        nm = rest[0]
        pts = []
        for seg in rest[1].split(";"):
            seg = seg.strip()
            if not seg:
                continue
            xy = [float(v) for v in seg.split(",")]
            pts.append(xy[:2])
        if not pts:
            print("没解析出点")
            return 1
        p = {"name": nm, "points": pts, "closed": True}
        for extra in rest[2:]:
            if extra == "open":
                p["closed"] = False
            elif extra.startswith("replace="):
                p["replace"] = extra.split("=", 1)[1]
        print(json.dumps(rpc("path.build", p, timeout=180), ensure_ascii=False, indent=2))

    elif cmd == "pathmove":
        # pathmove 30 20                → 最后一条平移
        # pathmove 30 20 --name 工作路径
        # pathmove 30 20 --keep         → 保留原路径
        if len(rest) < 2:
            print("用法: pathmove <dx> <dy> [--name 名字] [--keep]")
            return 1
        p = {"dx": float(rest[0]), "dy": float(rest[1])}
        i = 2
        while i < len(rest):
            if rest[i] == "--name" and i + 1 < len(rest):
                p["name"] = rest[i + 1]
                i += 2
                continue
            if rest[i] == "--keep":
                p["keep"] = True
            i += 1
        print(json.dumps(rpc("path.move", p, timeout=180), ensure_ascii=False, indent=2))

    elif cmd == "textstyle":
        # textstyle size=48 justify=CENTER font=DengXian-Light
        # textstyle name=主标题 size=60
        # textstyle index=0 leading=60 hscale=80
        # textstyle caps=UPPER
        p = {}
        for kv in rest:
            if "=" not in kv:
                continue
            k, v = kv.split("=", 1)
            k = k.strip()
            if k in ("index",):
                p[k] = int(v)
            elif k in ("size", "tracking", "leading", "hscale", "vscale", "baseline"):
                p[k] = float(v)
            elif k in ("faux_bold", "faux_italic", "hyphenate"):
                p[k] = str(v).lower() in ("1", "true", "yes", "on")
            else:
                p[k] = v
        if not p:
            print("用法: textstyle [name=X|index=N] [font=PS名] [size=48] [tracking=100] [leading=60]")
            print("                 [hscale=100] [vscale=100] [baseline=0] [justify=LEFT|CENTER|RIGHT]")
            print("                 [antialias=NONE|CRISP|STRONG|SMOOTH] [direction=HORIZONTAL|VERTICAL]")
            print("                 [kerning=METRICS|OPTICAL|MANUAL] [faux_bold=1] [faux_italic=1]")
            print("                 [faux_underline=underline] [kind=POINTTEXT|PARAGRAPHTEXT] [caps=UPPER|LOWER]")
            print("例: textstyle name=主标题 font=DengXian-Light size=48 justify=CENTER")
            return 1
        print(json.dumps(rpc("text.style", p, timeout=180), ensure_ascii=False, indent=2))

    elif cmd == "fonts":
        # fonts             → 前 200 个
        # fonts 等线         → 子串过滤
        # fonts DengXian 10 → 过滤 + 条数
        p = {}
        if rest:
            p["filter"] = rest[0]
        if len(rest) > 1:
            try:
                p["limit"] = int(rest[1])
            except ValueError:
                pass
        print(json.dumps(rpc("font.list", p, timeout=180), ensure_ascii=False, indent=2))

    elif cmd == "style":
        op = rest[0] if rest else "read"
        print(json.dumps(rpc("layer.style", {"op": op}, timeout=60), ensure_ascii=False, indent=2))

    elif cmd == "dist":
        axis = rest[0] if rest else "y"
        print(json.dumps(rpc("layer.distribute", {"axis": axis}, timeout=120), ensure_ascii=False, indent=2))

    elif cmd == "viewzoom":
        # viewzoom             → read（读当前比例）
        # viewzoom fit         → Ctrl+0 适应屏幕
        # viewzoom actual      → Alt+Ctrl+0 回到 100%
        # viewzoom in 3        → Ctrl+= 连按三次
        # viewzoom out 2       → Ctrl+- 连按两次
        act = rest[0] if rest else "read"
        p = {"action": act}
        if act in ("in", "out") and len(rest) > 1:
            p["step"] = int(rest[1])
        print(json.dumps(rpc("view.zoom", p, timeout=240), ensure_ascii=False, indent=2))

    elif cmd == "viewfit":
        print(json.dumps(rpc("view.fit", {}, timeout=180), ensure_ascii=False, indent=2))

    elif cmd == "viewrulers":
        # viewrulers           → toggle
        # viewrulers on|off
        p = {"op": rest[0] if rest else "toggle"}
        print(json.dumps(rpc("view.rulers", p, timeout=240), ensure_ascii=False, indent=2))

    elif cmd == "guides":
        # guides               → list
        # guides add v 100     → 竖线在 x=100
        # guides add h 200     → 横线在 y=200
        # guides clear
        act = rest[0] if rest else "list"
        p = {"action": act}
        if act == "add":
            if len(rest) < 3:
                print("用法: guides add <h|v> <位置px>", file=sys.stderr)
                return 1
            p["direction"] = rest[1]
            p["position"] = rest[2]
        print(json.dumps(rpc("view.guides", p, timeout=60), ensure_ascii=False, indent=2))

    else:
        print(f"未知命令 {cmd}\n" + __doc__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
