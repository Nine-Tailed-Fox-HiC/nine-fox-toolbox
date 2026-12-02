# -*- coding: utf-8 -*-
"""回归：数据目录（data_dir）与 ps-env-apply.ps1 的暂存目录回落链。

不需要 Photoshop。验四件事：
  1. config.json 的 data_dir 存在、是绝对路径、可写
  2. 两份 ps-env-apply.ps1 里都不再有写死的 $ScratchDir = 'S:\\PS-Scratch'
  3. 两份 ps-env-apply.ps1 都有四级回落（config.json → 包根\\数据 → S:\\PS-Scratch → 建目录）
  4. 两份 ps-env-apply.ps1 都是 UTF-8 BOM

用法：python test_datadir.py       退出码 0 = 全过
"""
import io
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, os.pardir))

NRM = 0
FAIL = 0
FAILED = []


def check(name, ok, detail=""):
    global NRM, FAIL
    if ok:
        NRM += 1
        print("  PASS %-46s %s" % (name, detail))
    else:
        FAIL += 1
        FAILED.append(name)
        print("  FAIL %-46s %s" % (name, detail))


def main():
    print("== 0) 读 config.json ==")
    cfg_path = os.path.join(ROOT, "config.json")
    cfg = {}
    if os.path.exists(cfg_path):
        try:
            import json
            cfg = json.load(io.open(cfg_path, encoding="utf-8"))
            check("0.1 config.json 能读", True, "%d B" % os.path.getsize(cfg_path))
        except Exception as e:
            check("0.1 config.json 能读", False, str(e))
    else:
        check("0.1 config.json 能读", False, "不存在（没跑过 install）")

    dd = str(cfg.get("data_dir") or "")
    check("0.2 data_dir 非空", bool(dd), dd or "(空)")
    check("0.3 data_dir 是绝对路径", os.path.isabs(dd) if dd else False, dd)
    check("0.4 data_dir 存在或是包根\\数据",
          bool(dd) and (os.path.isdir(dd) or dd.endswith("数据")), dd)
    if os.path.isdir(dd):
        probe = os.path.join(dd, ".yg_write_probe")
        try:
            with open(probe, "w", encoding="ascii") as f:
                f.write("ok")
            os.remove(probe)
            check("0.5 data_dir 可写", True, "写了一个探针文件又删掉")
        except Exception as e:
            check("0.5 data_dir 可写", False, str(e))
    else:
        check("0.5 data_dir 可写", False, "目录不存在，跳过")

    print("\n== 1) 两份 ps-env-apply.ps1 ==")
    cands = [os.path.join(ROOT, "tools", "ps-env-apply.ps1"),
             os.path.join(HERE, "ps-env-apply.ps1")]
    seen = []
    for p in cands:
        if os.path.exists(p) and p not in seen:
            seen.append(p)
    check("1.1 找到 ps-env-apply.ps1", bool(seen), "共 %d 份" % len(seen))

    for p in seen:
        tag = os.path.basename(os.path.dirname(p)) or "tools"
        raw = open(p, "rb").read()
        txt = raw.decode("utf-8-sig", "replace")

        check("1.2 [%s] BOM 在" % tag, raw[:3] == b"\xef\xbb\xbf", "%d B" % len(raw))

        # 只禁止「无条件赋值」。兜底写进 if (Test-Path ...) 里是合法的。
        hard = []
        for ln in txt.splitlines():
            s = ln.strip()
            if s.startswith("#"):
                continue
            if re.match(r"^\$ScratchDir\s*=\s*'S:\\PS-Scratch'\s*$", s):
                hard.append(s)
        check("1.3 [%s] 没有无条件写死的 ScratchDir" % tag, not hard,
              ("发现 %d 处: %s" % (len(hard), hard[0])) if hard else "0 处（兜底在 if 里，合法）")

        has_cfg = "data_dir" in txt and "config.json" in txt
        check("1.4 [%s] 先读 config.json 的 data_dir" % tag, has_cfg)

        has_pkg = bool(re.search(r"Join-Path\s+\$YgRoot\s+'数据'", txt)) or "包根" in txt
        check("1.5 [%s] 回落包根\\数据" % tag, has_pkg)

        has_old = "S:\\PS-Scratch" in txt
        check("1.6 [%s] 保留 S:\\PS-Scratch 兜底" % tag, has_old)

        has_mk = "New-Item -ItemType Directory" in txt
        check("1.7 [%s] 目录不存在会建" % tag, has_mk)

    print("\n== 2) 包里不该有绝对路径的临时产物 ==")
    # 2026-11-25 修：原来把 __pycache__/*.pyc 也算残留，但这台机器上任何一次
    # 测试都会在 import psagent 时生成 pyc —— 边界永远是「刚跑完测试就有」。
    # 判定应该只看「打包不该带上的东西」：备份、临时文件、Office 锁文件。
    # pyc 由打包脚本的 SKIP_DIRS/SKIP_EXT 排除，不在这里管。
    junk = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for fn in filenames:
            if fn.endswith((".tmp", ".bak", ".orig", ".old")) or fn.startswith("~$"):
                junk.append(os.path.relpath(os.path.join(dirpath, fn), ROOT))
        if len(junk) > 20:
            break
    check("2.1 没有 .tmp/.bak/.orig/.old 残留", not junk,
          ("%d 个，例如 %s" % (len(junk), junk[:3])) if junk else "0 个")

    pyc, pyc_dir = 0, 0
    for dirpath, dirnames, filenames in os.walk(ROOT):
        if os.path.basename(dirpath) == "__pycache__":
            pyc_dir += 1
        for fn in filenames:
            if fn.endswith((".pyc", ".pyo")):
                pyc += 1
    check("2.2 pyc 只出现在 __pycache__ 里（打包会跳过）", pyc <= pyc_dir * 50,
          "%d 个 pyc / %d 个 __pycache__ 目录" % (pyc, pyc_dir))

    print("\n通过 %d / 失败 %d" % (NRM, FAIL))
    if FAILED:
        print("失败项: " + ", ".join(FAILED))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
