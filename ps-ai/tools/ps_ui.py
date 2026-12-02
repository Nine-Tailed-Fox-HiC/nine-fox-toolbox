# -*- coding: utf-8 -*-
"""PS 原生 UI 兜底工具（路 C）。用 uiautomation 读 PS 菜单的真实坐标，再用真实鼠标点。

为什么要单独一个进程：uiautomation 会初始化 COM 并反复调 SetForegroundWindow，
放进 psagent 的 HTTP 线程里会把服务搞不稳。psagent 只负责 subprocess 调这个脚本。

用法：
  python ps_ui.py menubar                      列出 11 个主菜单（名字 + 中心坐标）
  python ps_ui.py items 图层                   点开「图层」，列出全部子项，然后 ESC 关掉
  python ps_ui.py click 图层 5                 点开「图层」，点第 5 个 MenuItem
  python ps_ui.py click-name 图层 复制图层       点开「图层」，按 AutomationId 或序号点

统一输出一行 JSON：{"ok":true, ...} 或 {"ok":false, "error":"..."}
"""
import ctypes
import json
import os
import sys
import time
from ctypes import wintypes

import uiautomation as auto

AG_DEFAULT = 8771
u32 = ctypes.WinDLL("user32", use_last_error=True)
u32.SetForegroundWindow.argtypes = [wintypes.HWND]
u32.SetForegroundWindow.restype = wintypes.BOOL
u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
u32.BringWindowToTop.argtypes = [wintypes.HWND]
u32.GetForegroundWindow.restype = wintypes.HWND
u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
u32.FindWindowW.restype = wintypes.HWND
u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
u32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
u32.mouse_event.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]

MENUBAR_HINT = "菜单栏"


def out(obj):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(0 if obj.get("ok") else 1)


def ps_hwnd():
    """从 psagent 拿 PS 窗口句柄：优先 window.metrics。"""
    import urllib.request
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "window.metrics",
                       "params": {}}).encode()
    req = urllib.request.Request("http://127.0.0.1:%d/rpc" % AG_DEFAULT, data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.loads(r.read().decode())
        return (d.get("result") or {}).get("hwnd")
    except Exception:
        return None


def force_front(hwnd):
    u32.ShowWindow(hwnd, 9)
    u32.BringWindowToTop(hwnd)
    fg = u32.GetForegroundWindow()
    tid_fg = u32.GetWindowThreadProcessId(fg, None)
    tid_me = ctypes.windll.kernel32.GetCurrentThreadId()
    att = False
    if tid_fg and tid_fg != tid_me:
        att = bool(u32.AttachThreadInput(tid_me, tid_fg, True))
    ok = u32.SetForegroundWindow(hwnd)
    if att:
        u32.AttachThreadInput(tid_me, tid_fg, False)
    return bool(ok)


def get_menubar(hwnd):
    root = auto.ControlFromHandle(hwnd)
    if root is None:
        return None
    for c in root.GetChildren():
        if c.ControlTypeName == "MenuBarControl":
            return c
    return None


def top_items(bar):
    out_ = []
    for c in bar.GetChildren():
        r = c.BoundingRectangle
        out_.append({"name": c.Name,
                     "rect": [r.left, r.top, r.right, r.bottom],
                     "center": [(r.left + r.right) // 2, (r.top + r.bottom) // 2]})
    return out_


def pick_menu(bar, want):
    """按名字前缀或全名找主菜单项。"""
    items = top_items(bar)
    if not items:
        return None, items
    want = (want or "").strip()
    for it in items:
        if it["name"] == want:
            return it, items
    for it in items:
        if want and it["name"].startswith(want):
            return it, items
    # 「图层」对「图层(L)」
    for it in items:
        if want and want in it["name"]:
            return it, items
    return None, items


def open_menu(hwnd, bar, want, settle=1.0):
    it, items = pick_menu(bar, want)
    if it is None:
        return None, items, None
    force_front(hwnd)
    time.sleep(0.4)
    # 2026-11-19 修：开菜单前必须先清掉残留的 #32768。
    # 上一次点击如果落在菜单栏空白处，PS 会把菜单留在展开状态，
    # 之后 open_menu 拿到的还是那个残留窗口，里面一个 MenuItemControl 都没有 ——
    # 表现出来就是「'图层' 里只有 0 个可展开项」，把后面所有项连锁带死。
    for _ in range(3):
        if not u32.FindWindowW("#32768", None):
            break
        auto.SendKeys("{ESC}")
        time.sleep(0.25)
    root = auto.ControlFromHandle(hwnd)
    b2 = None
    for c in root.GetChildren():
        if c.ControlTypeName == "MenuBarControl":
            b2 = c
            break
    if b2 is None:
        return None, items, None
    target = None
    for c in b2.GetChildren():
        if c.Name == it["name"]:
            target = c
            break
    if target is None:
        return None, items, None
    target.Click()
    # 等菜单窗口出现：只要 #32768 存在就算开出来了（不再拿 h0 做差，
    # 因为清理之后 h0 本来就是 0，做差反而会在清理失败时误判）
    h1 = 0
    for _ in range(20):
        time.sleep(0.08)
        h1 = int(u32.FindWindowW("#32768", None) or 0)
        if h1:
            break
    if not h1:
        # 点空了（比如菜单名不存在，或者窗口没拿到焦点）：立刻 ESC 收尾，别留残留
        auto.SendKeys("{ESC}")
        time.sleep(0.2)
        return None, items, None
    time.sleep(settle)
    return u32.FindWindowW("#32768", None), items, it


def menu_items(menu_hwnd):
    ctl = auto.ControlFromHandle(menu_hwnd)
    if ctl is None:
        return []
    out_ = []
    for k in ctl.GetChildren():
        r = k.BoundingRectangle
        # PS 自绘菜单不给 Name，但 UIA 的这几个附加属性有时带提示/快捷键，
        # 拿它们反推「这个 aid 到底对应什么命令」，比纯靠顺序猜可靠。
        extra = {}
        for attr in ("HelpText", "FullDescription", "ItemStatus", "AcceleratorKey",
                     "AccessKey", "LocalizedControlType", "ClassId"):
            try:
                v = getattr(k, attr, None)
                if v:
                    extra[attr] = str(v)[:120]
            except Exception:
                pass
        d = {"type": k.ControlTypeName,
             "aid": k.AutomationId,
             "name": k.Name,
             "enabled": bool(k.IsEnabled),
             "rect": [r.left, r.top, r.right, r.bottom],
             "center": [(r.left + r.right) // 2, (r.top + r.bottom) // 2]}
        if extra:
            d["extra"] = extra
        out_.append(d)
    return out_


def hover_sub(mh, px, py):
    """悬停父项 -> 返回 (子菜单句柄, 子项列表)；拿不到就 (0, [])。
    FindWindowW("#32768") 返回当前最上层的菜单窗口，悬停展开后就是子菜单。"""
    u32.SetCursorPos(int(px), int(py))
    h2 = 0
    for _ in range(26):
        time.sleep(0.1)
        h = int(u32.FindWindowW("#32768", None) or 0)
        if h and h != mh:
            h2 = h
            break
    time.sleep(0.5)
    return h2, (menu_items(h2) if h2 else [])


def click_sub(hwnd, bar, menu_name, parent_idx, sub_want):
    """点开主菜单 -> 悬停在无 aid 的父项上展开子菜单 -> 在子菜单里按 aid 或序号点一项。

    parent_idx 是「无 aid 的 MenuItemControl」里的序号（0 起），不是整张菜单的序号。
    parent_idx 给 -1 表示自动找：从第一个父项开始试，谁的子菜单里有这个 aid 就点谁。
    sub_want 先按 AutomationId 精确匹配，没命中再按序号（0 起）。

    为什么必须悬停而不是点：带子菜单的项点下去只会展开子菜单，不执行命令；
    而悬停（SetCursorPos 不放鼠标）也能展开，且不会把父菜单关掉。
    """
    mh, items, _it = open_menu(hwnd, bar, menu_name)
    if mh is None:
        return {"ok": False, "error": "点开 %r 后没出现 #32768 菜单窗口" % menu_name,
                "menubar": items}

    # items 是菜单栏那 11 项，没有 type；父项要从弹出菜单的子控件里挑
    subs = menu_items(mh)
    parents = [i for i in subs if i["type"] == "MenuItemControl" and not i["aid"]]
    if parent_idx < -1 or parent_idx >= len(parents):
        close_menu()
        return {"ok": False,
                "error": "父项序号越界：%r 里只有 %d 个可展开项（0..%d，-1 = 自动找）"
                         % (menu_name, len(parents), len(parents) - 1),
                "parents": [{"idx": k, "center": pp["center"]}
                            for k, pp in enumerate(parents)]}

    want = (sub_want or "").strip()
    hit = None
    if parent_idx == -1:
        limit = min(len(parents), int(os.environ.get("YG_MAX_PARENTS", "8")))
        for i2 in range(limit):
            p2 = parents[i2]
            h2, k2 = hover_sub(mh, p2["center"][0], p2["center"][1])
            if not h2:
                continue
            for k in k2:
                if want and k.get("aid") == want:
                    hit = (i2, p2, h2, k2)
                    break
            if hit:
                break
        if not hit:
            close_menu()
            return {"ok": False, "menu": menu_name,
                    "error": "自动找父项失败：试了前 %d 个，都没有 %r" % (limit, want),
                    "tried_parents": limit, "total_parents": len(parents),
                    "parents": [{"idx": k, "center": pp["center"]}
                                for k, pp in enumerate(parents)]}
    else:
        p2 = parents[parent_idx]
        h2, k2 = hover_sub(mh, p2["center"][0], p2["center"][1])
        if not h2:
            close_menu()
            return {"ok": False, "menu": menu_name, "parent_idx": parent_idx,
                    "parent_center": p2["center"],
                    "error": "悬停父项后没有出现第二层菜单（这一项可能不是子菜单，或者当前不可用）"}
        hit = (parent_idx, p2, h2, k2)

    parent_idx, p, sub_h, kids = hit
    px, py = p["center"]
    time.sleep(0.3)
    target = None
    want = (sub_want or "").strip()
    for k in kids:
        if want and k.get("aid") == want:
            target = k
            break
    if target is None and want.isdigit():
        n = int(want)
        if 0 <= n < len(kids):
            target = kids[n]
    if target is None:
        close_menu()
        return {"ok": False,
                "error": "子菜单里没找到 %r（可给的 aid 见 clickable，或改用序号）" % want,
                "menu": menu_name, "parent_idx": parent_idx,
                "sub_count": len(kids),
                "clickable": [k["aid"] for k in kids if k.get("aid") and k.get("enabled")]}

    if not target.get("enabled"):
        close_menu()
        return {"ok": False, "menu": menu_name, "parent_idx": parent_idx,
                "aid": target.get("aid"),
                "error": "这一项目前不可用（enabled=false，通常是灰色禁用）"}

    cx, cy = target["center"]
    real_click(cx, cy)
    tail = after_click()
    tail.update({"ok": True, "menu": menu_name, "parent_idx": parent_idx,
                 "parent_center": [px, py], "aid": target.get("aid"),
                 "clicked": [cx, cy], "sub_count": len(kids)})
    return tail


def real_click(x, y):
    u32.SetCursorPos(int(x), int(y))
    time.sleep(0.12)
    u32.mouse_event(0x0002, 0, 0, 0, None)   # LEFTDOWN
    time.sleep(0.05)
    u32.mouse_event(0x0004, 0, 0, 0, None)   # LEFTUP


def after_click(extra=None):
    """点完之后收尾：等一会儿，菜单还开着就 ESC 关掉。
    带子菜单的项（AutomationId 为空）点下去只会展开子菜单，不执行命令，
    而且菜单开着的时候 PS 主线程被占，jsx.eval 会全部阻塞。"""
    time.sleep(1.2)
    submenu = False
    if u32.FindWindowW("#32768", None):
        submenu = True
        esc()
        time.sleep(0.6)
        for _ in range(3):
            if not u32.FindWindowW("#32768", None):
                break
            esc()
            time.sleep(0.4)
    d = {"menu_closed": not bool(u32.FindWindowW("#32768", None)),
         "submenu_expanded": submenu}
    if extra:
        d.update(extra)
    return d


def esc():
    auto.SendKeys("{ESC}")


def close_menu():
    if u32.FindWindowW("#32768", None):
        esc()
        time.sleep(0.5)
    return u32.FindWindowW("#32768", None) is None


def main():
    if len(sys.argv) < 2:
        out({"ok": False, "error": "用法: ps_ui.py menubar|items|click|click-aid|click-sub ..."})
    cmd = sys.argv[1]
    hwnd = ps_hwnd()
    if not hwnd:
        out({"ok": False, "error": "拿不到 PS 窗口句柄（psagent 8771 通不通？PS 开没开？）"})
    bar = get_menubar(hwnd)
    if bar is None:
        out({"ok": False, "error": "找不到 MenuBarControl（PS 最小化时 UIA 报垃圾坐标，先 window.activate restore）"})

    if cmd == "menubar":
        items = top_items(bar)
        out({"ok": True, "hwnd": hwnd, "count": len(items), "items": items})

    if cmd == "items":
        want = sys.argv[2] if len(sys.argv) > 2 else ""
        mh, items, picked = open_menu(hwnd, bar, want)
        if mh is None:
            close_menu()
            out({"ok": False, "error": "点开 %r 后没出现 #32768 菜单窗口" % want,
                 "menubar": items})
        subs = menu_items(mh)
        close_menu()
        out({"ok": True, "menu": picked["name"], "count": len(subs), "items": subs})

    if cmd == "click":
        want = sys.argv[2] if len(sys.argv) > 2 else ""
        idx = int(sys.argv[3]) if len(sys.argv) > 3 else 0
        mh, items, picked = open_menu(hwnd, bar, want)
        if mh is None:
            close_menu()
            out({"ok": False, "error": "菜单没打开", "menubar": items})
        subs = menu_items(mh)
        real_ = [s for s in subs if s["type"] == "MenuItemControl"]
        if idx < 0 or idx >= len(real_):
            close_menu()
            out({"ok": False, "error": "序号越界：%d，实际 MenuItem %d 个" % (idx, len(real_))})
        tgt = real_[idx]
        if not tgt.get("aid"):
            # 没有 AutomationId = 子菜单项或标记项，点了只会展开子菜单
            close_menu()
            out({"ok": False, "submenu": True,
                 "error": "第 %d 项没有 AutomationId（是子菜单或分隔标记），点了只会展开子菜单。"
                          "改用 click-aid，或换一个有 aid 的序号。" % idx,
                 "aid": "",
                 "available": [s["aid"] for s in real_ if s["aid"]]})
        if not tgt.get("enabled"):
            close_menu()
            out({"ok": False, "error": "第 %d 项目前不可用（enabled=false，通常是灰色禁用）" % idx,
                 "aid": tgt["aid"]})
        x, y = tgt["center"]
        real_click(x, y)
        d = after_click()
        d.update({"ok": True, "menu": picked["name"], "index": idx,
                  "aid": tgt["aid"], "clicked": [x, y],
                  "menu_name_note": "PS 自绘菜单不给文字，Name 全是空串；aid 才是命令 ID"})
        out(d)

    if cmd == "click-aid":
        want = sys.argv[2] if len(sys.argv) > 2 else ""
        aid = sys.argv[3] if len(sys.argv) > 3 else ""
        mh, items, picked = open_menu(hwnd, bar, want)
        if mh is None:
            close_menu()
            out({"ok": False, "error": "菜单没打开", "menubar": items})
        subs = menu_items(mh)
        tgt = None
        for s in subs:
            if s["type"] == "MenuItemControl" and s["aid"] == aid:
                tgt = s
                break
        if tgt is None:
            close_menu()
            out({"ok": False, "error": "没找到 aid=%r" % aid,
                 "available": [s["aid"] for s in subs if s["type"] == "MenuItemControl" and s["aid"]]})
        if not tgt.get("enabled"):
            close_menu()
            out({"ok": False, "error": "aid=%r 目前不可用（enabled=false）" % aid})
        x, y = tgt["center"]
        real_click(x, y)
        d = after_click()
        d.update({"ok": True, "menu": picked["name"], "aid": aid, "clicked": [x, y]})
        out(d)

    if cmd == "click-sub":
        want = sys.argv[2] if len(sys.argv) > 2 else ""
        pidx = sys.argv[3] if len(sys.argv) > 3 else "0"
        sub = sys.argv[4] if len(sys.argv) > 4 else ""
        if not want or not sub:
            out({"ok": False, "error": "用法: ps_ui.py click-sub <主菜单> <父项序号> <子项 aid 或序号>"})
        try:
            pi = int(pidx)
        except ValueError:
            out({"ok": False, "error": "父项序号要是整数，收到 %r" % pidx})
        out(click_sub(hwnd, bar, want, pi, sub))

    if cmd == "close":
        ok = close_menu()
        out({"ok": ok, "menu_closed": ok})

    out({"ok": False, "error": "未知命令 %r" % cmd})


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        out({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})
