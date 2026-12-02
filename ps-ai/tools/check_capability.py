#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
check_capability.py —— capability.json 与真实实现的一致性自检

为什么要有这个：本轮（N6）踩到的坑是「同一个数写在三个字段里，加命令时漏改一个」。
计数靠人记迟早会漂，所以改成跑这个脚本对。

检查四件事：
  1. methods 数量      对 8771 /health 的 method_count（服务没起就跳过，报 SKIP）
  2. mcp 工具数量      对 ps_mcp_server.py 里 TOOLS 的实际长度
  3. cli 命令数量      对 pscli.py 里 elif cmd == "..." 的个数；同时校验三个计数字段自洽
  4. 版本号            三处（capability / psagent / MCP SERVER）各自报出来，只是提示不算错

用法：
    python check_capability.py            # 打印报告，exit 0=一致 1=有漂移
    python check_capability.py --quiet    # 只打不一致的
"""
import json
import os
import re
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
MCPDIR = os.path.join(HERE, "..", "mcp")
CAP = os.path.join(MCPDIR, "capability.json")
MCP = os.path.join(MCPDIR, "ps_mcp_server.py")
CLI = os.path.join(MCPDIR, "pscli.py")
AGENT = os.path.join(HERE, "..", "agent", "psagent.py")


def load_cap():
    with open(CAP, "rb") as f:
        raw = f.read()
    return json.loads(raw.decode("utf-8-sig"))


def count_mcp_tools():
    """把 ps_mcp_server 当模块导进来数 TOOLS，比正则可靠。"""
    sys.path.insert(0, MCPDIR)
    import ps_mcp_server as s  # noqa: E402

    return len(s.TOOLS), s.SERVER.get("version")


def count_cli_commands():
    with open(CLI, encoding="utf-8") as f:
        txt = f.read()
    # main() 里的分支有两种写法：第一个是 if cmd == "rpc":，其余是 elif cmd == "xxx":
    # 只认四格缩进的，避免把函数体内的同名变量算进来
    hits = re.findall(r'^    (?:el)?if cmd == "([a-z_]+)":', txt, re.M)
    return len(set(hits)), sorted(set(hits))


def health():
    try:
        with urllib.request.urlopen("http://127.0.0.1:8771/health", timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        return {"_err": "%s: %s" % (type(e).__name__, e)}


def agent_version():
    try:
        with open(AGENT, encoding="utf-8") as f:
            txt = f.read()
        m = re.search(r'AGENT_VERSION\s*=\s*["\']([\d.]+)["\']', txt)
        return m.group(1) if m else "?"
    except OSError:
        return "?"


def main(argv):
    quiet = "--quiet" in argv
    d = load_cap()
    bad = []
    lines = []

    n_mcp, mcp_ver = count_mcp_tools()
    n_cli_real, cli_names = count_cli_commands()
    h = health()

    # 1. 方法数
    cap_methods = d.get("method_count") or len(d.get("methods") or [])
    if "_err" in h:
        lines.append("SKIP  methods  服务没起（%s），跳过 /health 对照，capability 自报 %s"
                     % (h["_err"][:40], cap_methods))
    else:
        real = h.get("method_count")
        ok = real == cap_methods
        lines.append("%s  methods  capability=%s  /health=%s"
                     % ("OK  " if ok else "FAIL", cap_methods, real))
        if not ok:
            bad.append("方法数漂移：capability %s vs 服务 %s" % (cap_methods, real))

    # 2. MCP 工具数
    cap_tools = (d.get("mcp") or {}).get("tool_count")
    ok = cap_tools == n_mcp
    lines.append("%s  mcp      capability=%s  源码 TOOLS=%s  SERVER.version=%s"
                 % ("OK  " if ok else "FAIL", cap_tools, n_mcp, mcp_ver))
    if not ok:
        bad.append("MCP 工具数漂移：capability %s vs 源码 %s" % (cap_tools, n_mcp))

    # 3. CLI 命令数（三个字段 + 源码）
    c = d.get("cli") or {}
    arr = len(c.get("commands") or [])
    c1, c2 = c.get("count"), c.get("command_count")
    ok = (arr == c1 == c2 == n_cli_real)
    lines.append("%s  cli      commands=%s  count=%s  command_count=%s  源码分支=%s"
                 % ("OK  " if ok else "FAIL", arr, c1, c2, n_cli_real))
    if not ok:
        bad.append("CLI 计数不一致：commands=%s count=%s command_count=%s 源码=%s"
                   % (arr, c1, c2, n_cli_real))
    # 名字集合也要一致 —— 数量对上但内容不对同样是漂移
    only_cap = sorted(set(c.get("commands") or []) - set(cli_names))
    only_src = sorted(set(cli_names) - set(c.get("commands") or []))
    if only_cap or only_src:
        lines.append("FAIL  cli名    capability 独有=%s  源码独有=%s" % (only_cap, only_src))
        bad.append("CLI 命令名漂移：capability 独有 %s / 源码独有 %s" % (only_cap, only_src))
    else:
        lines.append("OK    cli名    %d 个命令两边完全一致" % len(cli_names))

    # 4. 版本号（只报，不算错）
    lines.append("----  版本     capability=%s  agent=%s  mcp=%s  %s"
                 % (d.get("version"), agent_version(), mcp_ver,
                    h.get("version") if "_err" not in h else "服务未起"))

    if not quiet or bad:
        for x in lines:
            print(x)

    if bad:
        print("\n不一致 %d 处：" % len(bad))
        for x in bad:
            print("  - " + x)
        return 1
    print("\n全部一致")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
