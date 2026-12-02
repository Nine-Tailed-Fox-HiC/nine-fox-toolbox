#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Photoshop MCP 服务器（stdio）—— 21 个工具，转发到 127.0.0.1:8771 控制面。

设计原则：
  1. 能走代理的 RPC 就不自己拼 JSX（代理里有 shim、有回退通道、有错误归一）。
  2. 工具名与文档严格一致，不再出现「文档写 ps_layer_list、实际叫 ps_doc_get」这种漂移。
  3. 所有写操作只保证「调用成功」，是否真生效要客户端自己 doc_get 回读。

通道优先级由控制面决定：CEP 面板 → Generator 8772 → COM。
"""
import json
import sys
import urllib.error
import urllib.request

AGENT = "http://127.0.0.1:8771/rpc"
PROTOCOL = "2024-11-05"
SERVER = {"name": "photoshop", "version": "3.15.0"}


def rpc(method, params=None, timeout=120):
    body = json.dumps({"method": method, "params": params or {}}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(AGENT, data=body, headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    if "error" in d:
        e = d["error"]
        raise RuntimeError(e.get("message") if isinstance(e, dict) else str(e))
    return d.get("result")


def text(s):
    return [{"type": "text", "text": s if isinstance(s, str) else json.dumps(s, ensure_ascii=False, indent=2)}]


def _obj(props, required=None):
    return {"type": "object", "properties": props, "required": required or [], "additionalProperties": False}


def _str(desc=""):
    return {"type": "string", "description": desc}


def _num(desc=""):
    return {"type": "number", "description": desc}


def _int_(desc=""):
    return {"type": "integer", "description": desc}


def _bool_(desc=""):
    return {"type": "boolean", "description": desc}


def _doc_sel(a):
    """从工具入参里取出文档定位（豆包 N1）。

    index 优先（也认 i），其次 name。都没有就空 dict，即读活动文档。
    """
    p = {}
    if a.get("index") is not None:
        p["index"] = a["index"]
    elif a.get("i") is not None:
        p["index"] = a["i"]
    if a.get("name"):
        p["name"] = a["name"]
    return p


# ---------- 工具定义（21 个） ----------
TOOLS = [
    {
        "name": "ps_status",
        "description": "检查 Photoshop 是否在线、Agent 版本、可用通道、已打开文档数。任何操作前先调这个。",
        "inputSchema": _obj({}),
    },
    {
        "name": "ps_app_info",
        "description": "读取 Photoshop 应用信息：名称、版本、语言、已打开文档数。默认直连 PS 取实时值。",
        "inputSchema": _obj({"live": {"type": "boolean", "description": "false 时只读 exe 文件版本（快，但语言/文档数为空）"}}),
    },
    {
        "name": "ps_doc_list",
        "description": "列出所有打开的文档：名称、尺寸（像素）、分辨率、色彩模式、路径、是否已保存。",
        "inputSchema": _obj({}),
    },
    {
        "name": "ps_doc_get",
        "description": "读取文档的完整结构：尺寸/分辨率/位深/模式/图层数组（含名称/类型/可见/不透明度/混合模式/剪贴 grouped/调整类型 adj/是否图层组/边界）/选区边界/历史步数。默认读活动文档；传 index 或 name 可读非活动文档（内部会临时切换活动文档，读完还原，返回里 switched/target/activeBefore/targetNote 供核对）。",
        "inputSchema": _obj({
            "index": {"type": "integer", "description": "文档序号，对应 ps_doc_list 的 i（从 0 开始）。不传或传 -1 表示读活动文档"},
            "name": {"type": "string", "description": "文档名（含扩展名，与 ps_doc_list 的 name 完全一致）。index 优先"},
        }),
    },
    {
        "name": "ps_layer_list",
        "description": "只列图层（比 ps_doc_get 轻）：索引、名称、类型、可见、不透明度、混合模式、边界。同样支持 index / name 定位非活动文档。",
        "inputSchema": _obj({
            "index": {"type": "integer", "description": "文档序号（ps_doc_list 的 i）"},
            "name": {"type": "string", "description": "文档名"},
        }),
    },
    {
        "name": "ps_jsx_eval",
        "description": "在 Photoshop 主进程里执行任意 ExtendScript，返回脚本最后一行的值。全功能入口，覆盖 Photoshop 全部脚本 API 与 ActionManager。",
        "inputSchema": _obj({
            "source": {"type": "string", "description": "ExtendScript 源码。示例：app.activeDocument.activeLayer.name = 'hi'; 'done';"},
            "timeout": {"type": "integer", "description": "超时秒数，默认 180"},
        }, ["source"]),
    },
    {
        "name": "ps_ai_ctl",
        "description": "遥控 AI 桥 :8770。status 查状态（模型齐不齐、在不在跑）；start 拉起来并等就绪；stop 停掉；restart 重启。只碰 8770 这个后端服务，不动 PS，也不动 DSH。",
        "inputSchema": _obj({
            "action": _str("status（默认）/ start / stop / restart"),
            "wait": {"type": "number", "description": "起停最多等多少秒，默认 40"},
        }, []),
    },
    {
        "name": "ps_ai",
        "description": "调用本地 AI 能力（无需联网/账号）。remove_bg 去背 → 透明 PNG 路径；upscale 4 倍超分；inpaint 用蒙版擦除；composite_alpha 把 RGBA 贴纯色底（做白底/蓝底证件照）。",
        "inputSchema": _obj({
            "op": {"type": "string", "enum": ["remove_bg", "upscale", "inpaint", "composite_alpha"]},
            "path": {"type": "string", "description": "输入图片绝对路径"},
            "mask_path": {"type": "string", "description": "inpaint 用的蒙版路径（白=要擦的区域）"},
            "color": {"type": "string", "description": "composite_alpha 的底色，6 位 hex，默认 FFFFFF"},
            "out_path": {"type": "string", "description": "可选，指定输出路径"},
        }, ["op", "path"]),
    },
    {
        "name": "ps_open",
        "description": "打开图片/PSD 文件成为当前文档。返回 OPENED:名称|宽x高|色彩模式。",
        "inputSchema": _obj({"path": {"type": "string", "description": "文件绝对路径"}}, ["path"]),
    },
    {
        "name": "ps_doc_save",
        "description": "保存当前文档（不拍平，保留图层/蒙版/调整层）。格式按扩展名或显式给 format。",
        "inputSchema": _obj({
            "path": {"type": "string", "description": "保存路径，扩展名决定格式（.png/.jpg/.psd）"},
            "format": {"type": "string", "enum": ["png", "jpg", "psd"], "description": "显式指定格式，默认看扩展名"},
            "quality": {"type": "integer", "description": "jpg 质量 0-12，默认 10"},
        }, ["path"]),
    },
    {
        "name": "ps_doc_close",
        "description": "关闭当前文档（不保存）。all=true 关闭所有打开的文档。",
        "inputSchema": _obj({"all": {"type": "boolean", "description": "true = 关闭全部"}}),
    },
    {
        "name": "ps_export_png",
        "description": "拍平导出当前文档（合成一张图）。format 可选 png/jpg/psd，quality 用于 jpg。",
        "inputSchema": _obj({
            "path": {"type": "string", "description": "输出文件绝对路径"},
            "format": {"type": "string", "enum": ["png", "jpg", "psd"], "description": "默认按扩展名"},
            "quality": {"type": "integer", "description": "jpg 质量 0-12，默认 10"},
        }, ["path"]),
    },
    {
        "name": "ps_doc_thumb",
        "description": "取当前文档缩略图（base64 PNG）。看得见画面，不用开 PS 窗口。",
        "inputSchema": _obj({"max": {"type": "integer", "description": "长边像素，默认 800"}}),
    },
    {
        "name": "ps_layer_thumb",
        "description": "取单个图层缩略图（base64 PNG）。",
        "inputSchema": _obj({
            "index": {"type": "integer", "description": "图层索引，从 0 开始"},
            "name": {"type": "string", "description": "或按图层名找"},
            "max": {"type": "integer", "description": "长边像素，默认 512"},
        }),
    },
    {
        "name": "ps_selection_get",
        "description": "读取当前选区：是否有选区、边界、蒙版 base64。",
        "inputSchema": _obj({"max": {"type": "integer", "description": "蒙版长边像素，默认 1024"}}),
    },
    {
        "name": "ps_image_put",
        "description": "把图片贴进当前文档当新图层。大图务必用 path（本地文件零拷贝，比 base64 快几十倍）。成功返回 YGPUT:<层名>;BOUNDS=...",
        "inputSchema": _obj({
            "path": {"type": "string", "description": "本地图片绝对路径（推荐）"},
            "png_b64": {"type": "string", "description": "或以 base64 传 PNG"},
            "name": {"type": "string", "description": "新图层名，默认 AI"},
            "x": {"type": "integer", "description": "可选，贴入位置 x"},
            "y": {"type": "integer", "description": "可选，贴入位置 y"},
        }),
    },
    {
        "name": "ps_layer_set",
        "description": "改图层属性：改名/可见/不透明度/混合模式/剪贴到下一层。",
        "inputSchema": _obj({
            "index": {"type": "integer", "description": "目标图层索引，默认活动层"},
            "name": {"type": "string", "description": "按名找（与 index 二选一）"},
            "new_name": {"type": "string", "description": "要改成的名字"},
            "visible": {"type": "boolean"},
            "opacity": {"type": "integer", "description": "0-100"},
            "blend": {"type": "string", "description": "NORMAL/MULTIPLY/SCREEN/OVERLAY/SOFTLIGHT/...（25 种白名单）"},
            "grouped": {"type": "boolean", "description": "剪贴到下一层"},
        }),
    },
    {
        "name": "ps_layer_new",
        "description": "新建图层。kind=normal 普通层，text 文字层，curves/levels/brightness/colorbalance 直接对目标像素层做破坏性调整（本构建建不出可回溯的调整层）。huesat 不支持。",
        "inputSchema": _obj({
            "kind": {"type": "string", "enum": ["normal", "text", "curves", "levels", "brightness", "colorbalance"]},
            "name": {"type": "string", "description": "图层名"},
            "index": {"type": "integer", "description": "调整类作用的目标图层索引，默认活动层"},
            "text": {"type": "string", "description": "text 层的文字内容（中文直接写）"},
            "size": {"type": "number", "description": "text 字号 px，默认 72"},
            "x": {"type": "number", "description": "text 位置 x，默认 60"},
            "y": {"type": "number", "description": "text 位置 y，默认 200"},
            "color": {"type": "string", "description": "text 颜色 6 位 hex，默认 1E5ADC"},
            "curve_points": {"type": "array", "description": "curves 的点数组，如 [[0,0],[128,120],[255,235]]", "items": {"type": "array", "items": {"type": "integer"}}},
            "in_black": {"type": "integer", "description": "levels 输入黑场，默认 0"},
            "in_white": {"type": "integer", "description": "levels 输入白场，默认 255"},
            "gamma": {"type": "number", "description": "levels gamma，默认 1.0"},
            "out_black": {"type": "integer", "description": "levels 输出黑场，默认 0"},
            "out_white": {"type": "integer", "description": "levels 输出白场，默认 255"},
            "brightness": {"type": "integer", "description": "brightness 亮度 -100..100"},
            "contrast": {"type": "integer", "description": "brightness 对比度 -100..100"},
            "color_balance": {"type": "object", "description": "colorbalance：{shadows:[r,g,b], midtones:[...], highlights:[...]}"},
        }, ["kind"]),
    },
    {
        "name": "ps_history",
        "description": "历史回退：undo 撤销一步，redo 重做，back 回到最开始。",
        "inputSchema": _obj({"action": {"type": "string", "enum": ["undo", "redo", "back"]}}, ["action"]),
    },
    {
        "name": "ps_export_b64",
        "description": "把当前文档拍平后以 base64 返回（不落盘）。适合让多模态模型直接看图。",
        "inputSchema": _obj({
            "max": {"type": "integer", "description": "长边限制像素，0 = 原尺寸"},
            "format": {"type": "string", "enum": ["png", "jpg"], "description": "默认 png"},
            "quality": {"type": "integer", "description": "jpg 质量 0-12，默认 10"},
        }),
    },
    {
        "name": "ps_app_launch",
        "description": "启动 Photoshop（最小化，不抢前台）。已运行时会直接返回。",
        "inputSchema": _obj({"wait": {"type": "boolean", "description": "true = 等到窗口出现"}}),
    },
    {
        "name": "ps_app_quit",
        "description": "优雅退出 Photoshop（发 WM_CLOSE，最多等 25 秒）。会保留工作区设置，下次启动面板可能自动回来。",
        "inputSchema": _obj({}),
    },
    {
        "name": "ps_layer_adjust",
        "description": "改已有调整层的参数。只支持 brightness/vibrance/exposure/posterize/blackwhite；curves/levels 本构建不能写参数。",
        "inputSchema": _obj({
            "kind": {"type": "string", "enum": ["brightness", "vibrance", "exposure", "posterize", "blackwhite"]},
            "name": {"type": "string", "description": "目标调整层名；不填用当前活动层"},
            "index": {"type": "integer"},
            "brightness": {"type": "integer"}, "contrast": {"type": "integer"},
            "vibrance": {"type": "integer"}, "exposure": {"type": "number"},
            "posterize": {"type": "integer"},
            "reds": {"type": "integer"}, "yellows": {"type": "integer"}, "greens": {"type": "integer"},
            "cyans": {"type": "integer"}, "blues": {"type": "integer"}, "magentas": {"type": "integer"},
        }, ["kind"]),
    },
    {
        "name": "ps_selection_set",
        "description": "矩形选区：replace 新建 / add 加 / subtract 减 / intersect 交 / all 全选 / none 取消 / inverse 反选。",
        "inputSchema": _obj({
            "mode": {"type": "string", "enum": ["replace", "add", "subtract", "intersect", "all", "none", "inverse"]},
            "bounds": {"type": "array", "items": {"type": "number"}, "description": "[left, top, right, bottom] 像素"},
        }, ["mode"]),
    },
    {
        "name": "ps_color_sample",
        "description": "取某像素的颜色，返回 rgb / hsb / hex。",
        "inputSchema": _obj({"x": {"type": "integer"}, "y": {"type": "integer"}}, ["x", "y"]),
    },
    {
        "name": "ps_text_format",
        "description": "文字层排版：字距 tracking、行距 leading、字号 size、横纵缩放、仿粗仿斜。justification 本构建不支持。",
        "inputSchema": _obj({
            "name": {"type": "string"}, "index": {"type": "integer"},
            "tracking": {"type": "integer"}, "leading": {"type": "number"}, "size": {"type": "number"},
            "horizontal_scale": {"type": "number"}, "vertical_scale": {"type": "number"},
            "faux": {"type": "string", "enum": ["bold", "italic"]},
        }),
    },
    {
        "name": "ps_layer_group",
        "description": "图层组：new 建组 / tree 看组树 / move 把层移进组 / ungroup 取消编组。",
        "inputSchema": _obj({
            "op": {"type": "string", "enum": ["new", "tree", "move", "ungroup"]},
            "name": {"type": "string"}, "group": {"type": "string"},
        }, ["op"]),
    },
    {
        "name": "ps_layer_mask",
        "description": "图层蒙版：本构建全封，add/delete/invert/apply 四个动作都走被禁的 ActionManager，一调就弹框。替代：selection.set 建选区 + layer.fill 铺色做硬蒙版；软过渡用 ps_ai op=remove_bg 拿透明通道，或 image.put 贴带 alpha 的 PNG。",
        "inputSchema": _obj({
            "op": {"type": "string", "enum": ["add", "delete", "invert", "apply"]},
            "name": {"type": "string"}, "index": {"type": "integer"},
            "from_selection": {"type": "boolean"},
        }, ["op"]),
    },
    {
        "name": "ps_layer_smart",
        "description": "智能对象：place 置入文件 / convert 转智能对象 / rasterize 栅格化。",
        "inputSchema": _obj({
            "op": {"type": "string", "enum": ["place", "convert", "rasterize"]},
            "file": {"type": "string"},
        }, ["op"]),
    },
    {
        "name": "ps_window_state",
        "description": "PS 窗口状态：pid、各窗口 hwnd/class/title/rect、是否最小化/最大化/前台。不执行 JSX。",
        "inputSchema": _obj({}),
    },

    {
        "name": "ps_doc_new",
        "description": "新建文档：宽/高/分辨率/模式/背景色。",
        "inputSchema": _obj({"width": {"type": "integer"}, "height": {"type": "integer"},
                             "resolution": {"type": "number"}, "name": {"type": "string"},
                             "mode": {"type": "string", "enum": ["rgb", "cmyk", "gray", "bitmap", "lab"]},
                             "fill": {"type": "string", "enum": ["white", "black", "transparent", "background"]}},
                            ["width", "height"]),
    },
    {
        "name": "ps_doc_resize",
        "description": "改图像尺寸或画布尺寸。what=image 改像素，what=canvas 改画布。",
        "inputSchema": _obj({"what": {"type": "string", "enum": ["image", "canvas"]},
                             "width": {"type": "integer"}, "height": {"type": "integer"},
                             "resolution": {"type": "number"}, "anchor": {"type": "string"}}, ["what"]),
    },
    {
        "name": "ps_doc_crop",
        "description": "裁剪画布。三种用法：给 left/top/right/bottom 是矩形裁；再加 angle 是旋转裁；"
                       "from='selection' 是按当前选区裁。可选 width/height 指定裁完的目标像素尺寸。"
                       "注意 doc.trim 在本构建会把 ExtendScript 引擎锁死（只能重启 PS），本工具不封装 trim。",
        "inputSchema": _obj({"left": {"type": "integer"}, "top": {"type": "integer"},
                             "right": {"type": "integer"}, "bottom": {"type": "integer"},
                             "angle": {"type": "number", "description": "旋转角度（度），默认 0"},
                             "from": {"type": "string", "description": "填 selection 表示按当前选区裁"},
                             "width": {"type": "integer", "description": "裁完的目标宽（像素）"},
                             "height": {"type": "integer", "description": "裁完的目标高（像素）"}},
                            []),
    },
    {
        "name": "ps_layer_op",
        "description": "图层操作：duplicate 复制 / delete 删除 / merge 合并(down visible stamp flatten) / arrange 排列(up down top bottom) / align 对齐(left hcenter right top vcenter bottom) / move 移动(by/to/center) / link 链接 / fill 填充。move 支持 dx+dy 相对、x+y 绝对、center 居中；背景层会自动解锁。",
        "inputSchema": _obj({"op": {"type": "string", "enum": ["duplicate", "delete", "merge", "arrange", "align", "move", "link", "fill"]},
                             "how": {"type": "string"}, "index": {"type": "integer"},
                             "name": {"type": "string"}, "new_name": {"type": "string"},
                             "dx": {"type": "number"}, "dy": {"type": "number"},
                             "x": {"type": "number"}, "y": {"type": "number"},
                             "center": {"type": "boolean"},
                             "axis": {"type": "string"}}, ["op"]),
    },
    {
        "name": "ps_window_metrics",
        "description": "PS 主窗口的 DPI、客户区相对屏幕偏移、客户区尺寸。文档像素换算屏幕坐标用这个。",
        "inputSchema": _obj({}),
    },
    {
        "name": "ps_window_capture",
        "description": "PrintWindow 抓 PS 真实界面（菜单/工具栏/画布/面板），区别于只出拍平画布的 ps_doc_thumb。这是真实界面截图的唯一来源。",
        "inputSchema": _obj({"out": {"type": "string"}, "b64": {"type": "boolean"},
                             "dialog": {"type": "boolean", "description": "true 时抓当前对话框"}}),
    },
    {
        "name": "ps_window_activate",
        "description": "前台模式：把 PS 置前/还原/最小化。必须显式传 explicit=true，后台模式禁止调用。",
        "inputSchema": _obj({"action": {"type": "string", "enum": ["foreground", "restore", "minimize"]},
                             "explicit": {"type": "boolean"}}, ["explicit"]),
    },
    {
        "name": "ps_dialog_list",
        "description": "枚举 PS 当前弹出的对话框：标题/类名/种类/矩形/子控件。卡住时先看这个。"
                       "种类现在同时认 PSDialogBox（有子控件）与 PSFloatC（「渐隐」「图像大小」这类浮动框），"
                       "两类都会把 ExtendScript 堵死。返回带 kinds 数组。"
                       "默认只报可见的框 —— PS 常驻几个隐藏 PSFloatC（「进程」之类），它们不堵引擎，"
                       "算进来会让 count 虚高；要全量就传 include_hidden=true。",
        "inputSchema": _obj({"include_hidden": {"type": "boolean",
                                                "description": "true 时连隐藏的框一起报，默认 false"}}),
    },
    {
        "name": "ps_dialog_answer",
        "description": "应答对话框：action=close 发 WM_CLOSE（最稳）/ key 发虚拟键 / click 发鼠标消息。"
                       "默认关第一个；多框时用 hwnd 或 kind（PSDialogBox / PSFloatC）点名关。",
        "inputSchema": _obj({"action": {"type": "string", "enum": ["close", "key", "click"]},
                             "hwnd": {"type": "integer"},
                             "kind": {"type": "string", "enum": ["PSDialogBox", "PSFloatC"]},
                             "vk": {"type": "integer"}, "x": {"type": "integer"}, "y": {"type": "integer"},
                             "wait": {"type": "number"}}, ["action"]),
    },
    {
        "name": "ps_input",
        "description": "前台模式键鼠原语（需先 ps_window_activate explicit=true）：move/click/drag/scroll/type/hotkey。坐标为屏幕像素。",
        "inputSchema": _obj({"op": {"type": "string", "enum": ["move", "click", "drag", "scroll", "type", "hotkey"]},
                             "x": {"type": "integer"}, "y": {"type": "integer"},
                             "fromX": {"type": "integer"}, "fromY": {"type": "integer"},
                             "toX": {"type": "integer"}, "toY": {"type": "integer"},
                             "button": {"type": "string"}, "double": {"type": "boolean"},
                             "amount": {"type": "integer"}, "direction": {"type": "string"},
                             "text": {"type": "string"}, "keys": {"type": "string"},
                             "steps": {"type": "integer"}}, ["op"]),
    },
    {
        "name": "ps_view_zoom",
        "description": "视图缩放。DOM 侧 app.activeView 是 undefined 读不到，"
                       "但 ActionManager 的 zoom 属性（UNITDOUBLE / percentUnit）读得到真实比例；"
                       "写不进去（五条 setd 写法全报「命令设置当前不可用」），"
                       "改比例走 .kys 快捷键：in=Ctrl+= / out=Ctrl+- / fit=Ctrl+0 / "
                       "actual=Alt+Ctrl+0（100%）。每次改完都回读 zoom 给 zoom_before / zoom_after。"
                       "PS 必须在前台，快捷键是真按键。",
        "inputSchema": _obj({
            "action": {"type": "string", "enum": ["read", "in", "out", "fit", "actual"]},
            "step": {"type": "integer",
                     "description": "in/out 重复几次，1-20，默认 1"},
            "wait": {"type": "number"},
            "front": {"type": "boolean"},
        }),
    },

    {
        "name": "ps_transform",
        "description": "图层数值变换：缩放（百分比）/ 旋转（度）/ 位移（像素），锚点可选。"
                       "本构建没有 DOM transform()/skew()/flip()（typeof 都是 undefined），"
                       "这里用 resize + rotate + translate 组合实现，缩放必须是正数百分比。"
                       "空白层与锁定层会被前置守卫拦掉（返回 blocked=true 而不是卡死 PS）。",
        "inputSchema": _obj({
            "index": {"type": "integer", "description": "图层序号（0 起），与 name 二选一"},
            "name": _str("图层名（支持组内递归查找）"),
            "scale": _num("等比缩放百分比，100=原尺寸"),
            "scale_x": _num("横向百分比"), "scale_y": _num("纵向百分比"),
            "lock_ratio": {"type": "boolean", "description": "给了 scale_x 时让 scale_y 跟随"},
            "rotate": _num("旋转角度（正=顺时针）"),
            "anchor": _str("锚点：topleft/top/topright/left/center/right/bottomleft/bottom/bottomright，默认 center"),
            "dx": _num("横向位移像素"), "dy": _num("纵向位移像素"),
        }, []),
    },
    {
        "name": "ps_color_set",
        "description": "设置前景色/背景色。rgb=[r,g,b] 或 hex='FF0000'。",
        "inputSchema": _obj({
            "rgb": {"type": "array", "items": {"type": "integer"}, "description": "[r,g,b] 0-255"},
            "hex": _str("十六进制，如 FF0000"),
            "target": _str("foreground 或 background，默认 foreground"),
        }, []),
    },
    {
        "name": "ps_layer_lock",
        "description": "锁定/解锁图层。走 DOM 属性赋值（allLocked/positionLocked/transparentPixelsLocked/pixelsLocked），"
                       "实测可用。注意：背景层加锁会弹『命令 设置 当前不可用』并卡死 PS，已内置前置拦截并给出替代路线。"
                       "allLocked=true 会连带把另外三个也置 true（PS 行为）。",
        "inputSchema": _obj({
            "index": _int_("图层序号，0 是最上层"),
            "name": _str("图层名（优先于 index）"),
            "on": {"type": "boolean", "description": "true 加全锁 / false 全解锁；只给 on 时等于同时设 all"},
            "all": {"type": "boolean", "description": "全部锁定（连带另外三个）"},
            "position": {"type": "boolean", "description": "锁定位置"},
            "transparent": {"type": "boolean", "description": "锁定透明像素"},
            "pixels": {"type": "boolean", "description": "锁定像素（会连带透明像素）"},
        }, []),
    },
    {
        "name": "ps_layer_clip",
        "description": "剪贴蒙版：op=on 创建 / op=off 释放 / op=read 只读。实测 d_hist 会 +1，是真动作。",
        "inputSchema": _obj({
            "index": _int_("图层序号，0 是最上层"),
            "name": _str("图层名（优先于 index）"),
            "op": _str("on / off / read，默认 on"),
        }, []),
    },
    {
        "name": "ps_channel_list",
        "description": "列出文档通道（组件通道 + Alpha 通道）。",
        "inputSchema": _obj({}, []),
    },
    {
        "name": "ps_channel_op",
        "description": "Alpha 通道操作 —— 本构建没有图层蒙版，这是蒙版的替代路线。"
                       "op=add 新建 / store 把选区存进通道 / load 把通道读成选区 / "
                       "fill 往通道里画 / remove 删通道 / info 当前通道信息。"
                       "组件通道（红/绿/蓝）不能删也不能画。",
        "inputSchema": _obj({
            "op": _str("add / store / load / fill / remove / info"),
            "name": _str("通道名（优先于 index）"),
            "index": _int_("通道序号，-1 = 最后一个"),
            "rgb": {"type": "array", "description": "fill 用，[r,g,b] 0~255",
                    "items": {"type": "number"}},
            "hex": _str("fill 用，#RRGGBB，优先于 rgb"),
            "cover": _str("fill 用，all = 整条通道 / selection = 只画选区里"),
        }, ["op"]),
    },
    {
        "name": "ps_path_list",
        "description": "列出文档路径。",
        "inputSchema": _obj({}, []),
    },
    {
        "name": "ps_path_read",
        "description": "读路径的完整点集（锚点 + 两个手柄 + kind + 是否闭合）。"
                       "坐标是裸数字像素，不是 UnitValue。",
        "inputSchema": _obj({
            "index": _int_("路径序号，-1 = 最后一条（默认）"),
            "name": _str("路径名（优先于 index）"),
        }, []),
    },
    {
        "name": "ps_path_build",
        "description": "建路径 —— 本构建唯一能真改路径坐标的入口。"
                       "pathPoint 的 anchor/handle 写进去静默无效，只能整条重建。",
        "inputSchema": _obj({
            "subPaths": {"type": "array", "description":
                         "[{closed, operation, points:[[x,y,leftx,lefty,rightx,righty,\"corner|smooth\"],...]}]"},
            "points": {"type": "array", "description": "简写：[[x,y],...]，自动当一条子路径"},
            "name": _str("新路径名"),
            "replace": _str("建完把这条旧路径删掉"),
            "closed": _bool_("简写 points 时是否闭合，默认 true"),
        }, []),
    },
    {
        "name": "ps_path_move",
        "description": "平移整条路径。pathItem 没有 translate，走「转选区 → translateBoundary → 再 makeWorkPath」。",
        "inputSchema": _obj({
            "dx": _num("水平位移（像素）"),
            "dy": _num("垂直位移（像素）"),
            "index": _int_("路径序号，-1 = 最后一条（默认）"),
            "name": _str("路径名（优先于 index）"),
            "keep": _bool_("true 保留原路径（默认 false，移完删掉旧的）"),
        }, []),
    },
    {
        "name": "ps_text_style",
        "description": "改文字层样式（本构建能改的都在这里）。不传 index/name 时，活动层不是文字层就自动切到文档里第一个文字层（返回 auto_swap=true）。"
                       "能改：font(填 postScriptName) / size / tracking / leading / hscale / vscale / baseline / justify / antialias / direction /"
                       " kerning / faux_bold / faux_italic / faux_underline / hyphenate / kind / capitalize。"
                       "做不到：字符范围局部样式（textRange 一族全 undefined）、convertToShape（undefined）、TextCase 枚举（不存在）。"
                       "设了不存在的字体时 PS 会静默回退，返回的 warnings 与 no_effect 会带 font:fallback=实际用的字体名。",
        "inputSchema": _obj({
            "index": _int_("层序号"),
            "name": _str("层名（优先于 index）"),
            "font": _str("字体 postScriptName，如 DengXian-Light；显示名「等线」不能用"),
            "size": _num("字号 pt"),
            "tracking": _num("字距，1/1000 em，100=正常"),
            "leading": _num("行距 pt（自动关掉 useAutoLeading）"),
            "hscale": _num("水平缩放百分比，100=正常"),
            "vscale": _num("垂直缩放百分比，100=正常"),
            "baseline": _num("基线偏移 pt"),
            "justify": _str("LEFT/CENTER/RIGHT/LEFTJUSTIFIED/CENTERJUSTIFIED/RIGHTJUSTIFIED"),
            "antialias": _str("NONE/CRISP/STRONG/SMOOTH（SHARP* 四个都不存在）"),
            "direction": _str("HORIZONTAL/VERTICAL"),
            "kerning": _str("METRICS/OPTICAL/MANUAL"),
            "faux_bold": _bool_("伪粗体"),
            "faux_italic": _bool_("伪斜体"),
            "faux_underline": _str("下划线，传 'underline' 或空串取消"),
            "hyphenate": _bool_("连字"),
            "kind": _str("POINTTEXT/PARAGRAPHTEXT"),
            "capitalize": _str("UPPER/LOWER（本构建没有 TextCase，靠改 contents）"),
        }, []),
    },
    {
        "name": "ps_font_list",
        "description": "列出系统字体（本机 608 个）。textItem.font 要填的是 postScriptName，不是 name（显示名）。",
        "inputSchema": _obj({
            "filter": _str("子串过滤，名字/PostScript 名/家族/字重都匹配"),
            "limit": _int_("返回条数，默认 200，上限 1000"),
        }, []),
    },
    {
        "name": "ps_layer_menu",
        "description": (
            "图层菜单命令：rasterize（栅格化，type=entire/shape/linked）/ flatten（拼合图像）"
            "/ mergeVisible（合并可见层）/ clip（剪贴蒙版 on=true|false）/ revealAll（显示全部）。"
            "合并类命令在层数不足时会跳过并返回 skipped=true，不会卡住 PS。"
        ),
        "inputSchema": _obj({
            "op": _str("rasterize / flatten / mergeVisible / clip / revealAll"),
            "index": _int_("图层序号，0 是最上层"),
            "name": _str("图层名（中文可以，内部递归查）"),
            "type": _str("rasterize 的方式：entire / shape / linked"),
            "on": _bool_("clip 用，true 建剪贴蒙版，false 释放"),
        }, ["op"]),
    },
    {
        "name": "ps_color_read",
        "description": "读前景色与背景色，回 hex 与 rgb 分量。配套 color.set 写入。",
        "inputSchema": _obj({}, []),
    },
    {
        "name": "ps_history_list",
        "description": "列当前文档的历史记录：每条名字、共几条、现在停在第几条。配合 history 方法做 undo/redo/jump。",
        "inputSchema": _obj({}, []),
    },
    {
        "name": "ps_panel_ui",
        "description": "切面板显隐（本构建没有面板 API，走快捷键 + 截图像素比对回读）。name 可选 brush(F5) / color(F6) / layers(F7) / info(F8) / actions(F9)；action 默认 toggle，也可 show/hide。返回 changed 表示画面真的变了，diff.pct 是差异占比（实测 layers 5.27%、color 7.6~11.5%），reliable=false 说明 PS 被别的窗口盖住、抓图不可信。注意 show/hide 语义不精确：F 键是 toggle，当前已经是目标态时发一次会切走。别的面板（通道/路径/历史/属性/字符/段落）没有默认快捷键，要切得先在 编辑 > 键盘快捷键 里配。",
        "inputSchema": _obj({
            "name": _str("面板名：brush(F5) / color(F6) / layers(F7) / info(F8) / actions(F9)"),
            "action": _str("默认 toggle，也可 show / hide"),
            "wait": _num("发键后等多久再抓图（秒），默认 1.8"),
        }, ["name"]),
    },
    {
        "name": "ps_layer_distribute",
        "description": "等距分布图层（需要至少 3 个图层）。axis=x 或 y。",
        "inputSchema": _obj({
            "axis": _str("x 或 y，默认 y"),
        }, []),
    },
    {
        "name": "ps_style_export",
        "description": "把某个图层的图层样式导出成 .asl 文件（本构建唯二能用的样式命令之一，另一项是 ps_style_clear）。"
                       "实测 PS 28.0.0.20：saveStyleFile + null=图层引用 + T=路径 -> 真写出文件，331~335 字节，"
                       "头是 00 02 38 42 53 4c（8BSL 二进制流）。图层本来没有样式也能导出（得到空样式），不报错。"
                       "注意：applyStyleFile（把 .asl 应用回图层）在本构建是空壳，所以导出的文件只能给人手工用，程序贴不回去。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "index": {"type": "integer", "description": "图层序号（0 是顶层）。不给就用活动层"},
                "name": {"type": "string", "description": "图层名。给了就按名字找，优先于 index"},
                "path": {"type": "string", "description": "必填，.asl 落盘路径，例如 S:/PS-Scratch/xxx.asl"},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ps_style_clear",
        "description": "清除某个图层的图层样式（唯二能用的样式命令之一）。实测 dHist=1，历史栈记「清除样式」。"
                       "图层本来没有样式时也会记一步（PS 的行为，不是 bug）。只能清不能加 —— "
                       "加样式（setd + Lefx）在本构建报非法参数。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "index": {"type": "integer", "description": "图层序号（0 是顶层）。不给就用活动层"},
                "name": {"type": "string", "description": "图层名。给了就按名字找，优先于 index"},
            },
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "ps_layer_style",
        "description": "图层样式读写。本构建没有 layerEffects 对象，调用会返回替代路线说明。",
        "inputSchema": _obj({
            "op": _str("read 或 write"),
        }, []),
    },
    {
        "name": "ps_view_rulers",
        "description": "切换标尺显示（toggle）。状态读不到，调用即翻转。",
        "inputSchema": _obj({}, []),
    },
    {
        "name": "ps_view_fit",
        "description": "视图适配窗口（fitOnScreen）。",
        "inputSchema": _obj({}, []),
    },
    {
        "name": "ps_view_units",
        "description": "读/写标尺单位。op=get 或 set；unit=px/cm/mm/in/pt/pc/pica。",
        "inputSchema": _obj({
            "op": _str("get 或 set，默认 get"),
            "unit": _str("px/cm/mm/in/pt/pc/pica"),
        }, []),
    },
    {
        "name": "ps_view_guides",
        "description": (
            "参考线：list 列出、add 新增、clear 全清。add 要 position（像素）和方向。"
            "方向参数正名是 direction，orientation 是同一个参数的别名，两个都认；"
            "只认 h/v/horizontal/vertical（也接受 横/竖、x/y），乱值会报错不会悄悄按横线加。"
        ),
        "inputSchema": _obj({
            "action": _str("list/add/clear，默认 list"),
            "direction": _str("h/v/horizontal/vertical（也接受 横/竖、x/y）；竖线按 x 定位，横线按 y 定位"),
            "orientation": _str("direction 的别名，同一个参数，别和 direction 同时传不同值"),
            "position": _num("位置，单位见 unit，默认 px"),
            "unit": _str("px/cm/mm/in/pt"),
        }, []),
    },
    {
        "name": "ps_edit_fade",
        "description": "渐隐上一步（本构建被封，返回替代路线）。",
        "inputSchema": _obj({}, []),
    },

    {
        "name": "ps_selection_border",
        "description": (
            "选区边界（ActionManager Brdr）。本构建实测：命令可用，width 控制宽度（像素），"
            "结果总是把选区往外扩 width；location 三种写法 inside/outside/center "
            "结果完全一样，参数只为兼容保留。没有选区时报 -25920，不会卡死。"
        ),
        "inputSchema": _obj({
            "width": _num("边界宽度，像素，必须 > 0"),
            "location": _str("inside / outside / center，可选，本构建不影响结果"),
        }, []),
    },
    {
        "name": "ps_selection_refine",
        "description": "选区进阶：feather 羽化 / expand 扩展 / contract 收缩 / smooth 平滑 / "
                       "grow 扩展色彩范围 / similar 相似 / translate 平移边界。"
                       "没有选区时返回 no_selection:true 而不是卡死。border / colorRange / subject 本构建没有。",
        "inputSchema": _obj({
            "op": _str("feather / expand / contract / smooth / grow / similar / translate"),
            "radius": _num("半径（像素），translate 时忽略"),
            "dx": _num("translate 的水平位移"),
            "dy": _num("translate 的垂直位移"),
            "contiguous": _bool_("grow / similar 是否连续，默认 true"),
        }, []),
    },
    {
        "name": "ps_selection_store",
        "description": "把当前选区存成 Alpha 通道（本构建可用的选区持久化方式）。"
                       "不给 name 会自动建 yg-sel-<时间戳>，返回值里的 channel 就是取回用的名字，"
                       "取回用 ps_channel_op {op:'load', name:<channel>}。",
        "inputSchema": _obj({
            "name": _str("通道名，省略则自动生成"),
        }, []),
    },
    {
        "name": "ps_selection_to_path",
        "description": "选区转路径（工作路径）。实测 1.5~1.9 秒。",
        "inputSchema": _obj({"tolerance": _num("容差（像素），默认 2")}, []),
    },
    {
        "name": "ps_path_to_selection",
        "description": "路径转选区。index=-1 表示最后一条路径。",
        "inputSchema": _obj({
            "index": _int_("路径序号，默认 -1（最后一条）"),
            "tolerance": _num("容差（像素），默认 2"),
            "anti_alias": _bool_("是否反锯齿，默认 true"),
        }, []),
    },
    {
        "name": "ps_selection_paint",
        "description": "用当前选区填充或描边。fill 走 s.fill(color, ColorBlendMode.NORMAL, opacity)；"
                       "stroke 走 s.stroke(color, width, StrokeLocation)。",
        "inputSchema": _obj({
            "mode": _str("fill 或 stroke"),
            "color": _str("6 位十六进制，如 FF6600"),
            "opacity": _num("填充不透明度 0~100，默认 100"),
            "width": _num("描边宽度（像素）"),
            "location": _str("描边位置 inside / center / outside"),
        }, []),
    },
    {
        "name": "ps_layer_trnf",
        "description": "ActionManager 的 Trnf 变换：一次调用完成缩放/旋转/平移。比 ps_transform 快 2~3 倍，"
                       "支持绝对像素与非等比，锚点固定为中心（PS 的 FTcs 六种参考点实测都无效）。"
                       "斜切与透视在本构建做不到（TrnG 四点矩阵实测六种写法全无效）。",
        "inputSchema": _obj({
            "index": _int_("图层序号，0 是最上层"),
            "name": _str("图层名（优先于 index）"),
            "scale": _num("等比缩放百分比，100=原尺寸；50=一半，200=两倍"),
            "scale_x": _num("只缩 X（给了 scale 就忽略它）"),
            "scale_y": _num("只缩 Y"),
            "width": _num("目标绝对宽度（px），会自动换算成百分比；只给一轴时等比"),
            "height": _num("目标绝对高度（px）"),
            "rotate": _num("旋转角度，正数顺时针"),
            "dx": _num("水平平移 px"),
            "dy": _num("垂直平移 px"),
        }, []),
    },
    {
        "name": "ps_panel_submit",
        "description": "走 UXP 面板执行一批 ActionManager 描述符。am 是描述符数组，payload 原样喂给 "
                       "action.batchPlay。跟 ps_am_run 的区别：这里一次能发多步、跑在面板进程里。"
                       "面板没开时会如实报，不会静默失败。",
        "inputSchema": _obj({
            "am": {"type": "array", "items": {"type": "object"},
                   "description": "描述符数组，如 [{\"_obj\":\"get\",\"_target\":[{\"_ref\":\"document\",\"_enum\":\"ordinal\",\"_value\":\"targetEnum\"}]}]"},
            "options": {"type": "object", "description": "传给 batchPlay 的选项，默认 synchronousExecution"},
            "timeout": _int_("超时秒数，默认 60"),
        }, ["am"]),
    },
    {
        "name": "ps_panel_probe",
        "description": "让 UXP 面板报一遍能力清单（逐项 typeof）。用来确认面板真的活着、"
                       "以及 photoshop 模块的哪些 API 在当前版本可用。",
        "inputSchema": _obj({
            "timeout": _int_("超时秒数，默认 45"),
        }, []),
    },
    {
        "name": "ps_ui_menubar",
        "description": "列出 Photoshop 菜单栏 11 个主菜单的精确屏幕坐标（路 C 入口）。"
                       "PS 最小化时读不到真实坐标，先确认窗口是 restore 状态。坐标别缓存，窗口一动就变。",
        "inputSchema": {"type": "object", "properties": {}, "required": [],
                        "additionalProperties": False},
    },
    {
        "name": "ps_ui_items",
        "description": "点开 PS 某个主菜单，列出全部子项后立刻关掉菜单。"
                       "每项给 aid（AutomationId，等于 PS 菜单命令 ID）与 enabled。"
                       "name 字段永远是空串 —— PS 自绘菜单不给文字，只能靠 aid 与序号认。"
                       "要执行命令用 ps_ui_click_aid。",
        "inputSchema": {"type": "object", "properties": {
            "name": {"type": "string", "description": "主菜单名，可写简称：图层 / 文件 / 选择 / 视图"},
        }, "required": ["name"], "additionalProperties": False},
    },
    {
        "name": "ps_ui_click_aid",
        "description": "按菜单命令 ID 点一个菜单项，这是 UI 兜底真正执行命令的动作。"
                       "aid 必须来自 ps_ui_items 的 clickable 列表（enabled=true 的那些）。"
                       "返回里的 after 是点完之后现读的历史栈与选区，用它判断命令有没有真生效。"
                       "代价：会真的移动鼠标并把 PS 拉到前台。",
        "inputSchema": {"type": "object", "properties": {
            "name": {"type": "string", "description": "主菜单名"},
            "aid": {"type": "string", "description": "菜单命令 ID（AutomationId），字符串"},
        }, "required": ["name", "aid"], "additionalProperties": False},
    },
    {
        "name": "ps_ui_click_sub",
        "description": "点开主菜单 -> 悬停在无 aid 的父项上展开子菜单 -> 点其中一项。"
                       "用来点 ui.clickAid 够不到的二级菜单项（比如「图层 > 图层样式 > 投影」）。"
                       "parent 是父项序号（0 起，只数没有 AutomationId 的可展开项）；"
                       "aid 用子项的 AutomationId，或者改用 index 按序号点。"
                       "代价：鼠标会动、PS 必须在前台、改版后坐标要重校。"
                       "点完会自动关掉弹出的模态框，并在 after 里回读历史栈与选区。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "主菜单名，比如 图层"},
                "parent": {"type": "integer", "description": "父项序号，0 起，只数可展开的项"},
                "aid": {"type": "string", "description": "子项 AutomationId（与 index 二选一）"},
                "index": {"type": "integer", "description": "子项序号，0 起（与 aid 二选一）"},
                "timeout": {"type": "integer", "description": "超时秒数，默认 240"},
            },
            "required": ["name", "parent"],
        },
    },
    {
        "name": "ps_atn_parse",
        "description": "读动作文件(.atn)或样式文件(.asl)的字符串层：动作名/命令名/样式名。target 可以是文件或目录。",
        "inputSchema": {"type": "object", "properties": {
            "target": {"type": "string", "description": ".atn / .asl 文件路径，或一个目录"},
            "grep": {"type": "string", "description": "只看名字/标签里含这个词的"},
            "out": {"type": "string", "description": "把完整结果另存成 JSON 的路径"},
        }, "required": ["target"], "additionalProperties": False},
    },
    {
        "name": "ps_ui_known",
        "description": "查菜单命令表：某个 aid 是什么、某菜单有哪些已验证命令。"
                       "表里三档：verified（实测确认，带证据）/ safe_unidentified（能点但语义未定）/ "
                       "dangerous（会让 jsx 阻塞甚至把 PS 打崩，别盲点）。"
                       "要盲测新 aid 之前先查这里，避开 dangerous。",
        "inputSchema": {"type": "object", "properties": {
            "name": {"type": "string", "description": "菜单名，可选；不给就列全部菜单的概况"},
            "aid": {"type": "string", "description": "命令 ID，可选；给了就查这一个（必须同时给 name）"},
        }, "required": [], "additionalProperties": False},
    },

    {
        "name": "ps_shortcut_list",
        "description": "列出 / 搜索 Photoshop 快捷键表（来自 PS 自带的 Default Keyboard "
                       "Shortcuts.kys，104 条命令里有 99 条带命令 ID）。返回每条的 id / "
                       "kind / name / shortcut。id 与 PS 菜单项的 AutomationId 是同一套编号，"
                       "所以这个表既能当「菜单命令索引」，也能当「快捷键索引」。"
                       "参数 grep 可按命令名或 ID 子串过滤，has_key=true 只列有快捷键的。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "grep": {"type": "string", "description": "命令名或 ID 的子串，可选"},
                "has_key": {"type": "boolean", "description": "只列有快捷键的，可选"},
            },
            "required": [],
        },
    },
    {
        "name": "ps_shortcut_send",
        "description": "按命令 ID 或名字查快捷键并发送（keybd_event 真按键，不动光标）。"
                       "发之前会自己把 PS 拉到前台（PS 不在前台就收不到按键）。"
                       "发完回读历史栈，返回 before / after / changed，一眼能看出命令有没有生效。"
                       "注意：色相/饱和度、色阶这类命令会弹对话框，需要自己再调 ps_dialog_answer 关掉；"
                       "自由变换会阻塞 ExtendScript 20~60 秒。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "命令 ID，例如 '1808'（Auto Tone）"},
                "name": {"type": "string", "description": "命令名或名字子串，例如 'Auto Tone'"},
                "wait": {"type": "number", "description": "发完等多久（秒），默认 1.2"},
                "front": {"type": "boolean", "description": "是否拉前台，默认 true"},
            },
            "required": [],
        },
    },
    {
        "name": "ps_am_run",
        "description": "ActionManager 通用桥：直接发一个 executeAction 事件。返回 d_hist / last / changed，"
                       "changed=false 表示命令回了成功但历史没新增 —— 那就是被吃了，会置 ok=false。",
        "inputSchema": _obj({
            "event": _str("事件名，4 字符 charID 或可读名，如 HStr / ClrR / Trnf / setd / autoCutout"),
            "desc": {"type": "object", "description": "描述符 JSON，见 capability.json 的 am_bridge 段"},
            "dialog": {"type": "boolean", "description": "是否弹对话框，默认 false"},
        }, ["event"]),
    },
    {
        "name": "ps_selection_color_range",
        "description": "色彩范围选择（ActionManager 的 ClrR）。不给 rgb 时取当前前景色。",
        "inputSchema": _obj({
            "fuzziness": _num("容差 0~200，默认 40"),
            "rgb": {"type": "array", "items": {"type": "number"}, "description": "[r,g,b]，不给取前景色"},
            "hex": _str("也可以用 #RRGGBB"),
        }, []),
    },
    {
        "name": "ps_selection_subject",
        "description": "选择主体（ActionManager 的 autoCutout）。会跑 5~10 秒属正常；结果是选区，不是抠图。",
        "inputSchema": _obj({
            "sample_all_layers": {"type": "boolean", "description": "基于所有图层取样，默认 false"},
            "timeout": _int_("超时秒数，默认 180"),
        }, []),
    },
    {
        "name": "ps_layer_defringe",
        "description": "图层去边（ActionManager 的 Dfrg）。空层或纯色层会如实报没有可去的边缘。",
        "inputSchema": _obj({
            "index": _int_("图层序号"),
            "name": _str("图层名"),
            "width": _num("去边宽度 px，默认 1，必须 > 0"),
        }, []),
    },
    {
        "name": "ps_layer_hue_sat",
        "description": "色相/饱和度（ActionManager 的 HStr）。",
        "inputSchema": _obj({
            "index": _int_("图层序号"),
            "name": _str("图层名"),
            "hue": _num("色相 -180~180"),
            "saturation": _num("饱和度 -100~100"),
            "lightness": _num("明度 -100~100"),
            "colorize": {"type": "boolean", "description": "着色"},
        }, []),
    },

    {
        "name": "ps_plugin_state",
        "description": "查 AI 插件装没装：edition（full 完整 / pure 纯净）、ai 目录在不在、模型齐不齐、8770 在不在听。凡是要判断「AI 功能能不能用」先调这个。",
        "inputSchema": _obj({}),
    },
    {
        "name": "ps_plugin_install",
        "description": "装 AI 插件（去背 / 4 倍放大 / 补图 / 抠图合成）。source 给本地 zip 的绝对路径或 http(s) 地址都行。装完自动改 config.json（edition=full、port_ai、display_name 带上 PS-AI）、起 8770、重启 psagent。这是把纯净版升级成完整版的唯一入口。",
        "inputSchema": _obj({
            "source": _str("插件包 zip 的绝对路径，或 http(s) 下载地址"),
            "sha256": _str("可选。下载时用来校验的 sha256"),
            "restart": {"type": "boolean", "description": "装完是否重启 psagent，默认 true"},
        }, ["source"]),
    },
    {
        "name": "ps_update_check",
        "description": "查有没有新版。不传 url 就用 config.json 的 update_url（出厂值 http://123.207.179.61/ps-ai/update.json）。返回本地版本、远端版本、有没有新版、更新说明。",
        "inputSchema": _obj({
            "url": _str("可选。覆盖更新源地址（update.json 的完整 URL）"),
        }),
    },
    {
        "name": "ps_update_apply",
        "description": "应用更新。component=core 换包体代码（跳过 config.json）、plugin 换 AI 插件、models 只换 ai\\models 里的 onnx。覆盖前一律先备份旧文件到 _archive\\before-update-<时间戳>\\，出问题能回滚。",
        "inputSchema": _obj({
            "component": {"type": "string", "enum": ["core", "plugin", "models"], "description": "更新哪一部分，默认 core"},
            "url": _str("可选。包的直链；不给就从 update.json 里按 component 取"),
            "sha256": _str("可选。下载校验"),
            "restart": {"type": "boolean", "description": "更新完是否重启 psagent，默认 true"},
        }, []),
    },

]


# ---------- 工具实现 ----------
def _opt(a, key, dst=None):
    """把可选参数搬进 params（None/缺失就不带）。"""
    if a.get(key) is not None:
        return True
    return False


def call_tool(name, a):
    if name == "ps_doc_new":
        return text(rpc("doc.new", a))
    if name == "ps_doc_resize":
        if a.get("what") == "canvas":
            return text(rpc("doc.resizeCanvas", a))
        return text(rpc("doc.resizeImage", a))
    if name == "ps_doc_crop":
        p = {}
        if str(a.get("from") or "").lower() in ("selection", "sel", "选区"):
            p["from"] = "selection"
        else:
            if a.get("left") is None or a.get("top") is None or a.get("right") is None or a.get("bottom") is None:
                return text({"ok": False, "reason": "要么给 left/top/right/bottom，要么给 from='selection'"})
            p["bounds"] = [a["left"], a["top"], a["right"], a["bottom"]]
        for k in ("angle", "width", "height"):
            if a.get(k) is not None:
                p[k] = a[k]
        return text(rpc("doc.crop", p, timeout=120))
    if name == "ps_layer_op":
        op = a.get("op")
        if op == "duplicate":
            return text(rpc("layer.duplicate", a))
        if op == "delete":
            return text(rpc("layer.delete", a))
        if op == "merge":
            return text(rpc("layer.merge", {"how": a.get("how") or "down"}))
        if op == "arrange":
            return text(rpc("layer.arrange", {"how": a.get("how") or "up"}))
        if op == "align":
            return text(rpc("layer.align", {"how": a.get("how") or "left", "index": a.get("index", -1), "name": a.get("name") or ""}))
        if op == "move":
            p = {"index": a.get("index", -1), "name": a.get("name") or ""}
            for k in ("dx", "dy", "x", "y", "center", "mode"):
                if a.get(k) is not None:
                    p[k] = a[k]
            return text(rpc("layer.move", p))
        if op == "link":
            return text(rpc("layer.link", a))
        if op == "fill":
            return text(rpc("layer.fill", a))
        raise ValueError("op 只能是 duplicate/delete/merge/arrange/align/move/link/fill")
    if name == "ps_layer_distribute":
        return text(rpc("layer.distribute", {"axis": a.get("axis") or "y", "indexes": a.get("indexes")}))
    if name == "ps_window_metrics":
        return text(rpc("window.metrics", a))
    if name == "ps_window_capture":
        return text(rpc("window.capture", a))
    if name == "ps_window_activate":
        return text(rpc("window.activate", a))
    if name == "ps_dialog_list":
        return text(rpc("dialog.list", a))
    if name == "ps_dialog_answer":
        return text(rpc("dialog.answer", a))
    if name == "ps_input":
        op = a.pop("op", None)
        m = {"move": "input.move", "click": "input.click", "drag": "input.drag",
             "scroll": "input.scroll", "type": "input.type", "hotkey": "input.hotkey"}
        if op not in m:
            raise ValueError("op 只能是 move/click/drag/scroll/type/hotkey")
        return text(rpc(m[op], a))
    if name == "ps_view_zoom":
        return text(rpc("view.zoom", a))
    if name == "ps_status":
        r = rpc("ping", timeout=15)
        try:
            info = rpc("app.info", {"live": True}, timeout=60)
        except Exception as e:
            info = {"ok": False, "reason": str(e)}
        return {"ok": True, "agent": r, "photoshop": info}

    if name == "ps_app_info":
        p = {} if a.get("live") is None else {"live": a["live"]}
        return rpc("app.info", p, timeout=60)

    if name in ("ps_doc_list",):
        return rpc("doc.list", timeout=60)

    if name == "ps_doc_get":
        # 豆包 N1：原来恒读活动文档，index/name 被静默忽略
        return rpc("doc.get", _doc_sel(a), timeout=60)

    if name == "ps_layer_list":
        return rpc("layer.list", _doc_sel(a), timeout=60)

    if name == "ps_jsx_eval":
        t = int(a.get("timeout", 180))
        return rpc("jsx.eval", {"source": a["source"], "timeout": t}, timeout=t + 30)

    if name == "ps_ai_ctl":
        p = {}
        for k in ("action", "wait"):
            if k in a:
                p[k] = a[k]
        return rpc("ai.ctl", p, timeout=180)
    if name == "ps_ai":
        p = {"op": a["op"], "path": a["path"]}
        for k in ("mask_path", "color", "out_path"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("ai.call", p, timeout=900)

    if name == "ps_plugin_state":
        return rpc("plugin.state", {}, timeout=60)

    if name == "ps_plugin_install":
        p = {"source": a["source"]}
        for k in ("sha256", "restart"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("plugin.install", p, timeout=1800)

    if name == "ps_update_check":
        p = {}
        if a.get("url"):
            p["url"] = a["url"]
        return rpc("update.check", p, timeout=120)

    if name == "ps_update_apply":
        p = {}
        for k in ("component", "url", "sha256", "restart"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("update.apply", p, timeout=3600)

    if name == "ps_open":
        return rpc("doc.open", {"path": a["path"]}, timeout=180)

    if name == "ps_doc_save":
        p = {"path": a["path"]}
        for k in ("format", "quality"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("doc.save", p, timeout=300)

    if name == "ps_doc_close":
        return rpc("doc.close", {"all": bool(a.get("all"))}, timeout=120)

    if name == "ps_export_png":
        p = {"path": a["path"]}
        for k in ("format", "quality"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("doc.export", p, timeout=300)

    if name == "ps_doc_thumb":
        return rpc("doc.thumb", {"max": a.get("max", 800)}, timeout=180)

    if name == "ps_layer_thumb":
        p = {"max": a.get("max", 512)}
        for k in ("index", "name"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("layer.thumb", p, timeout=180)

    if name == "ps_selection_get":
        return rpc("selection.get", {"max": a.get("max", 1024)}, timeout=180)

    if name == "ps_image_put":
        if not a.get("path") and not a.get("png_b64"):
            raise ValueError("ps_image_put 需要 path 或 png_b64 之一；大图请用 path")
        p = {"name": a.get("name", "AI")}
        for k in ("path", "png_b64", "x", "y"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("image.put", p, timeout=600)

    if name == "ps_layer_set":
        p = {}
        for k in ("index", "name", "visible", "opacity", "blend", "grouped"):
            if a.get(k) is not None:
                p[k] = a[k]
        if a.get("new_name") is not None:
            p["name"] = a["new_name"]      # 代理里 name 就是「要改成的名字」
            if a.get("index") is None and a.get("name") is None:
                pass
        if not p:
            raise ValueError("ps_layer_set 至少给一个要改的属性")
        return rpc("layer.set", p, timeout=120)

    if name == "ps_layer_new":
        p = {"kind": a["kind"]}
        for k in ("name", "index", "text", "size", "x", "y", "color", "curve_points",
                  "in_black", "in_white", "gamma", "out_black", "out_white",
                  "brightness", "contrast", "color_balance"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("layer.new", p, timeout=180)

    if name == "ps_history":
        return rpc("history", {"action": a["action"]}, timeout=120)

    if name == "ps_export_b64":
        p = {"b64": True, "max": a.get("max", 0)}
        for k in ("format", "quality"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("doc.export", p, timeout=300)

    if name == "ps_app_launch":
        return rpc("app.launch", {"wait": bool(a.get("wait", True))}, timeout=300)

    if name == "ps_app_quit":
        return rpc("app.quit", {}, timeout=60)

    if name == "ps_layer_adjust":
        p = {"kind": a["kind"]}
        for k in ("name", "index", "brightness", "contrast", "vibrance", "exposure", "posterize",
                  "reds", "yellows", "greens", "cyans", "blues", "magentas"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("layer.adjust", p, timeout=180)

    if name == "ps_selection_set":
        p = {"mode": a["mode"]}
        if a.get("bounds") is not None:
            p["bounds"] = a["bounds"]
        return rpc("selection.set", p, timeout=120)

    if name == "ps_selection_border":
        p = {}
        for k in ("width", "w", "location", "loc"):
            if k in a:
                p[k] = a[k]
        return rpc("selection.border", p, timeout=120)

    if name == "ps_selection_refine":
        p = {"op": a.get("op") or "feather"}
        for k in ("radius", "dx", "dy"):
            if a.get(k) is not None:
                p[k] = a[k]
        if a.get("contiguous") is not None:
            p["contiguous"] = a["contiguous"]
        return text(rpc("selection.refine", p, timeout=120))
    if name == "ps_selection_store":
        p = {}
        if a.get("name") is not None:
            p["name"] = a["name"]
        return rpc("selection.store", p, timeout=120)

    if name == "ps_selection_to_path":
        return text(rpc("selection.toPath", {"tolerance": a.get("tolerance", 2)}, timeout=120))
    if name == "ps_path_to_selection":
        return text(rpc("path.toSelection", a, timeout=120))
    if name == "ps_selection_paint":
        return text(rpc("selection.paint", a, timeout=120))

    if name == "ps_color_sample":
        return rpc("color.sample", {"x": a["x"], "y": a["y"]}, timeout=60)

    if name == "ps_text_format":
        p = {}
        for k in ("name", "index", "tracking", "leading", "size",
                  "horizontal_scale", "vertical_scale", "faux"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("text.format", p, timeout=120)

    if name == "ps_layer_group":
        p = {"op": a["op"]}
        for k in ("name", "group"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("layer.group", p, timeout=180)

    if name == "ps_layer_mask":
        p = {"op": a["op"]}
        for k in ("name", "index", "from_selection"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("layer.mask", p, timeout=180)

    if name == "ps_layer_smart":
        p = {"op": a["op"]}
        if a.get("file") is not None:
            p["file"] = a["file"]
        return rpc("layer.smart", p, timeout=300)

    if name == "ps_window_state":
        return rpc("window.state", {}, timeout=60)

    if name == "ps_transform":
        p = {}
        if a.get("index") is not None:
            p["index"] = int(a["index"])
        if a.get("name"):
            p["name"] = a["name"]
        for k in ("scale", "scale_x", "scale_y", "rotate", "anchor", "dx", "dy"):
            if a.get(k) is not None:
                p[k] = a[k]
        if a.get("lock_ratio") is not None:
            p["lock_ratio"] = bool(a["lock_ratio"])
        return rpc("transform", p, timeout=180)

    if name == "ps_color_set":
        p = {"target": a.get("target") or "foreground"}
        if a.get("rgb") is not None:
            p["rgb"] = a["rgb"]
        if a.get("hex") is not None:
            p["hex"] = a["hex"]
        return rpc("color.set", p, timeout=60)

    if name == "ps_layer_lock":
        p = {}
        for k in ("index", "name", "on", "all", "position", "transparent", "pixels"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("layer.lock", p, timeout=120)

    if name == "ps_layer_clip":
        p = {}
        if a.get("index") is not None:
            p["index"] = a["index"]
        if a.get("name"):
            p["name"] = a["name"]
        if a.get("op"):
            p["op"] = a["op"]
        return rpc("layer.clip", p, timeout=90)

    if name == "ps_layer_trnf":
        p = {}
        for k in ("index", "name", "scale", "scale_x", "scale_y", "width",
                  "height", "rotate", "dx", "dy"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("layer.trnf", p, timeout=180)

    if name == "ps_panel_submit":
        return rpc("panel.submit", {"am": a.get("am") or [],
                                    "options": a.get("options") or {},
                                    "timeout": int(a.get("timeout") or 60)}, timeout=180)
    if name == "ps_panel_probe":
        return rpc("panel.probe", {"timeout": int(a.get("timeout") or 45)}, timeout=120)
    if name == "ps_ui_menubar":
        return rpc("ui.menubar", p, timeout=180)
    if name == "ps_ui_items":
        return rpc("ui.items", p, timeout=180)
    if name == "ps_ui_click_aid":
        return rpc("ui.clickAid", p, timeout=180)
    if name == "ps_shortcut_list":
        return rpc("shortcut.list", p, timeout=90)
    if name == "ps_shortcut_send":
        return rpc("shortcut.send", p, timeout=180)
    if name == "ps_ui_click_sub":
        return rpc("ui.clickSub", p, timeout=300)
    if name == "ps_atn_parse":
        return rpc("atn.parse", p, timeout=240)
    if name == "ps_ui_known":
        return rpc("ui.known", p, timeout=60)
    if name == "ps_am_run":
        p = {"event": a["event"]}
        if a.get("desc") is not None:
            p["desc"] = a["desc"]
        if a.get("dialog") is not None:
            p["dialog"] = a["dialog"]
        return rpc("am.run", p, timeout=180)

    if name == "ps_selection_color_range":
        p = {}
        for k in ("fuzziness", "rgb", "hex"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("selection.colorRange", p, timeout=120)

    if name == "ps_selection_subject":
        p = {}
        if a.get("sample_all_layers") is not None:
            p["sample_all_layers"] = a["sample_all_layers"]
        if a.get("timeout") is not None:
            p["timeout"] = a["timeout"]
        return rpc("selection.subject", p, timeout=240)

    if name == "ps_layer_defringe":
        p = {}
        for k in ("index", "name", "width"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("layer.defringe", p, timeout=120)

    if name == "ps_layer_hue_sat":
        p = {}
        for k in ("index", "name", "hue", "saturation", "lightness", "colorize"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("layer.hueSat", p, timeout=120)


    if name == "ps_channel_list":
        return rpc("channel.list", {}, timeout=60)

    if name == "ps_channel_op":
        p = {}
        for k in ("op", "name", "index", "rgb", "hex", "cover"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("channel.op", p, timeout=120)

    if name == "ps_path_list":
        return rpc("path.list", {}, timeout=60)

    if name == "ps_path_read":
        p = {}
        for k in ("index", "name"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("path.read", p, timeout=90)

    if name == "ps_path_build":
        p = {}
        for k in ("subPaths", "points", "name", "replace", "closed"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("path.build", p, timeout=180)

    if name == "ps_path_move":
        p = {}
        for k in ("dx", "dy", "index", "name", "keep"):
            if a.get(k) is not None:
                p[k] = a[k]
        return rpc("path.move", p, timeout=180)

    if name == "ps_layer_menu":
        p = {"op": a.get("op")}
        for k in ("index", "name", "type", "on"):
            if k in a:
                p[k] = a[k]
        return rpc("layer.menu", p, timeout=120)
    if name == "ps_color_read":
        return rpc("color.read", {}, timeout=30)
    if name == "ps_history_list":
        return rpc("history.list", {}, timeout=30)
    if name == "ps_panel_ui":
        return rpc("panel.ui", p, timeout=180)
    if name == "ps_text_style":
        p = {}
        for k in ("index", "name", "font", "size", "tracking", "leading", "hscale", "vscale",
                  "baseline", "justify", "antialias", "direction", "kerning", "faux_bold",
                  "faux_italic", "faux_underline", "hyphenate", "kind", "capitalize"):
            if a.get(k) is not None:
                p[k] = a[k]
        if a.get("aa") is not None and "antialias" not in p:
            p["antialias"] = a["aa"]
        return rpc("text.style", p, timeout=180)

    if name == "ps_font_list":
        p = {}
        if a.get("filter") is not None:
            p["filter"] = a["filter"]
        if a.get("q") is not None:
            p["filter"] = a["q"]
        if a.get("limit") is not None:
            p["limit"] = a["limit"]
        return rpc("font.list", p, timeout=180)

    if name == "ps_layer_distribute":
        return rpc("layer.distribute", {"axis": a.get("axis") or "y"}, timeout=120)

    if name == "ps_style_export":
        return rpc("layer.styleExport", p, timeout=120)

    if name == "ps_style_clear":
        return rpc("layer.styleClear", p, timeout=120)

    if name == "ps_layer_style":
        return rpc("layer.style", {"op": a.get("op") or "read"}, timeout=60)
    if name == "ps_view_rulers":
        return text(rpc("view.rulers", a))
    if name == "ps_view_fit":
        return text(rpc("view.fit", a))
    if name == "ps_view_units":
        return text(rpc("view.units", a))
    if name == "ps_view_guides":
        return text(rpc("view.guides", a))
    if name == "ps_edit_fade":
        return text(rpc("edit.fade", a))

    raise ValueError(f"未知工具 {name}（共 {len(TOOLS)} 个）")


# ---------- MCP 分发 ----------
def handle(msg):
    mid = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}

    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": PROTOCOL,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER,
        }}

    if method == "notifications/initialized":
        return None

    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}

    if method == "tools/call":
        tname = params.get("name")
        args = params.get("arguments") or {}
        try:
            out = call_tool(tname, args)
            return {"jsonrpc": "2.0", "id": mid,
                    "result": {"content": text(out), "isError": False}}
        except Exception as e:
            return {"jsonrpc": "2.0", "id": mid,
                    "result": {"content": text(f"{type(e).__name__}: {e}"), "isError": True}}

    if mid is None:
        return None
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"未知方法 {method}"}}


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            out = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "JSON 解析失败"}}
        else:
            out = handle(msg)
        if out is not None:
            sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
