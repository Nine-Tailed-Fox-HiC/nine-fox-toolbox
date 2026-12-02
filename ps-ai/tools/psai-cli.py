#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""psai-cli —— PS-AI 包的命令行工具（不依赖 8771 在跑）

用法：
  psai-cli.py state                     看这个包现在是纯净版还是完整版
  psai-cli.py install <zip|url>         装 AI 优化插件
  psai-cli.py uninstall                 卸掉 AI 优化插件（删 ai 目录，先备份）
  psai-cli.py check [url]               查有没有新版
  psai-cli.py update <component> <url> [sha256]
                                        应用更新，component = core / plugin / models
  psai-cli.py doctor                    体检：包完整、依赖、8771/8770、PS

退出码：0 成功 / 1 失败 / 2 用法错
"""
import io
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("YG_HOME") or os.path.abspath(os.path.join(HERE, os.pardir))
AGENT_DIR = os.path.join(ROOT, "agent")
if AGENT_DIR not in sys.path:
    sys.path.insert(0, AGENT_DIR)


def _human(n):
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return ("%.1f %s" % (n, u)) if u != "B" else ("%d B" % n)
        n /= 1024.0
    return str(n)


def _bar(got, total):
    if not total:
        return
    pct = 100.0 * got / total
    n = int(pct // 4)
    sys.stdout.write("\r  [%s%s] %5.1f%%  %s / %s"
                     % ("#" * n, "." * (25 - n), pct, _human(got), _human(total)))
    sys.stdout.flush()
    if got >= total:
        sys.stdout.write("\n")


def _cfg():
    p = os.path.join(ROOT, "config.json")
    if os.path.isfile(p):
        try:
            return json.loads(io.open(p, "rb").read().decode("utf-8-sig"))
        except Exception:
            pass
    return {}


def _updater():
    try:
        import updater
        return updater
    except Exception as e:
        print("[X] 加载 updater 失败：%s" % e)
        print("    这个文件应该在 %s" % os.path.join(AGENT_DIR, "updater.py"))
        return None


def cmd_state(argv):
    u = _updater()
    if not u:
        return 1
    st = u.plugin_state(ROOT)
    cfg = _cfg()
    print("包根      : %s" % ROOT)
    print("产品      : %s" % (cfg.get("display_name") or "(未写)"))
    print("版本      : %s / %s" % (cfg.get("version"), cfg.get("version_tag")))
    print("形态      : %s" % ("完整版（带 AI）" if st["edition"] == "full" else "纯净版（无 AI）"))
    print("ai 目录   : %s" % ("在" if os.path.isdir(st["ai_dir"]) else "不在"))
    print("模型      : %d 个" % st["models_count"])
    for k, v in sorted((st.get("models") or {}).items()):
        print("            %-38s %s" % (k, _human(v)))
    print("8770 AI   : %s" % ("在听" if st["port_ai_listening"] else "没在听"))
    print("装插件于  : %s" % (st.get("plugin_installed_at") or "—"))
    print("更新源    : %s" % (cfg.get("update_url") or u.UPDATE_URL_DEFAULT))
    return 0


def cmd_install(argv):
    if not argv:
        print("用法：psai-cli.py install <zip 路径 或 http(s) 地址> [sha256]")
        return 2
    u = _updater()
    if not u:
        return 1
    src = argv[0]
    sha = argv[1] if len(argv) > 1 else None
    print("装插件")
    print("  目标包 : %s" % ROOT)
    print("  来源   : %s" % src)
    if os.path.isfile(src):
        print("  本地大小: %s" % _human(os.path.getsize(src)))
    print()
    try:
        r = u.install_plugin(ROOT, src, sha256=sha, restart=True,
                             port_agent=int(_cfg().get("port_agent") or 8771),
                             port_ai=int(_cfg().get("port_ai") or 8770),
                             progress=_bar)
    except Exception as e:
        print()
        print("[X] 装失败：%s: %s" % (type(e).__name__, e))
        return 1
    print()
    print("[OK] 装好了")
    print("     复制的文件 : %d 个 / %s" % (r["files"], _human(r["bytes"])))
    print("     zip sha256 : %s" % r["sha256"])
    print("     旧的备份到 : %s" % (r["backed_up"] or "（原来没有 ai 目录）"))
    print("     8770       : %s" % ("起来了" if r["restarted"] else "没起来 —— 看 logs\\ai-bridge.err.log"))
    print("     形态       : %s" % r["edition"])
    print()
    print("验证：psai-cli.py state")
    return 0


def cmd_uninstall(argv):
    ai = os.path.join(ROOT, "ai")
    if not os.path.isdir(ai):
        print("这个包没有 ai 目录，已经是纯净版。")
        return 0
    u = _updater()
    bak = None
    if u:
        bak = os.path.join(u._archive_dir(ROOT, "ai-uninstall"), "ai")
    else:
        bak = os.path.join(ROOT, "_archive", "ai-uninstall-" + time.strftime("%Y%m%d-%H%M%S"), "ai")
    os.makedirs(os.path.dirname(bak), exist_ok=True)
    shutil.move(ai, bak)
    # 改 config
    p = os.path.join(ROOT, "config.json")
    if os.path.isfile(p):
        try:
            cfg = json.loads(io.open(p, "rb").read().decode("utf-8-sig"))
            cfg["edition"] = "pure"
            base = cfg.get("product_name") or "Adobe Photoshop 2027 九尾版"
            vt = cfg.get("version_tag") or ""
            cfg["display_name"] = (base + " " + vt + " 纯净版").replace("  ", " ").strip()  # 纯净版口径保持
            with io.open(p, "wb") as f:
                f.write(json.dumps(cfg, ensure_ascii=False, indent=2).encode("utf-8"))
        except Exception as e:
            print("[!] config.json 没改成功：%s" % e)
    print("[OK] 已卸掉 AI 模块（目录备份在 %s）" % bak)
    print("     要让 8770 停掉，重启一下包（8770 是独立进程，删目录不会自己退）。")
    return 0


def cmd_check(argv):
    u = _updater()
    if not u:
        return 1
    url = argv[0] if argv else None
    try:
        r = u.check_update(ROOT, url)
    except Exception as e:
        print("[X] 查不到：%s: %s" % (type(e).__name__, e))
        return 1
    print("更新源    : %s" % r["source"])
    print("通道      : %s" % r.get("channel"))
    print("本地      : %s %s" % (r["local_version"], r.get("local_tag") or ""))
    print("远端      : %s %s  (%s)" % (r["remote_version"], r.get("remote_tag") or "",
                                      r.get("released_at") or ""))
    print("有新版    : %s" % ("是" if r["has_update"] else "否"))
    if r.get("notes"):
        print("说明      : %s" % r["notes"])
    files = r.get("files") or {}
    if files:
        print()
        print("可更新的包：")
        for k in ("core", "pure", "plugin", "models"):
            v = files.get(k)
            if not v:
                continue
            print("  %-8s %-46s %s" % (k, v.get("name") or "", _human(v.get("size") or 0)))
            print("           %s" % (v.get("url") or ""))
    return 0


def cmd_update(argv):
    if len(argv) < 2:
        print("用法：psai-cli.py update <core|plugin|models> <url 或本地 zip> [sha256]")
        return 2
    u = _updater()
    if not u:
        return 1
    comp, url = argv[0], argv[1]
    sha = argv[2] if len(argv) > 2 else None
    print("应用更新")
    print("  组件 : %s" % comp)
    print("  来源 : %s" % url)
    print()
    try:
        r = u.apply_update(ROOT, component=comp, url=url, sha256=sha, restart=True, progress=_bar)
    except Exception as e:
        print()
        print("[X] 更新失败：%s: %s" % (type(e).__name__, e))
        return 1
    print()
    print("[OK] 更新完成")
    print("     文件 : %d 个 / %s" % (r["files"], _human(r["bytes"])))
    print("     备份 : %s" % r["backed_up"])
    print("     重启 : %s" % ("是" if r["restarted"] else "否"))
    return 0


def cmd_doctor(argv):
    print("PS-AI 体检")
    print("=" * 62)
    ok = True
    must = ["agent/psagent.py", "agent/updater.py", "mcp/ps_mcp_server.py", "mcp/capability.json",
            "tools/ps_ui.py", "install.ps1", "start.ps1"]
    for m in must:
        p = os.path.join(ROOT, m.replace("/", os.sep))
        e = os.path.isfile(p)
        ok = ok and e
        print("  %-30s %s" % (m, "有" if e else "缺  <-- 问题"))
    cfg = _cfg()
    print()
    print("  config.json      : %s" % ("有，%d 个字段" % len(cfg) if cfg else "缺  <-- 问题"))
    if not cfg:
        ok = False
    print("  ps_exe           : %s" % (cfg.get("ps_exe") or "（空，装的时候会探）"))
    print("  python           : %s" % (cfg.get("python") or sys.executable))
    print("  data_dir         : %s" % (cfg.get("data_dir") or "（空）"))
    print("  edition          : %s" % (cfg.get("edition") or "?"))
    print()
    print("  依赖：")
    for mod in ("fastapi", "uvicorn", "numpy", "cv2", "onnxruntime"):
        try:
            __import__(mod)
            print("    %-14s 有" % mod)
        except Exception:
            tag = "（纯净版不需要）" if mod in ("numpy", "cv2", "onnxruntime") else "  <-- 缺"
            print("    %-14s 没有%s" % (mod, tag))
    print()
    print("  进程与端口：")
    u = _updater()
    if u:
        for label, port in (("8771 控制面", int(cfg.get("port_agent") or 8771)),
                            ("8770 AI 桥", int(cfg.get("port_ai") or 8770))):
            print("    %-14s %s" % (label, "在听" if u._port_open(port) else "没在听"))
    print()
    print("=" * 62)
    print("结论：%s" % ("能跑" if ok else "有缺件，看上面标 <-- 的行"))
    return 0 if ok else 1


CMDS = {"state": cmd_state, "install": cmd_install, "uninstall": cmd_uninstall,
        "check": cmd_check, "update": cmd_update, "doctor": cmd_doctor}


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help", "help"):
        print(__doc__)
        return 0 if len(argv) > 1 else 2
    fn = CMDS.get(argv[1])
    if not fn:
        print("没有这个子命令：%s" % argv[1])
        print("可用：" + " / ".join(CMDS))
        return 2
    return fn(argv[2:])


if __name__ == "__main__":
    sys.exit(main(sys.argv))
