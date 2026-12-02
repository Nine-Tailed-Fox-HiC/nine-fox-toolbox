# -*- coding: utf-8 -*-
"""atn_dump.py — 读 Photoshop 动作文件（.atn）与样式文件（.asl）的字符串层。

.atn 格式（实测，PS 2027 28.0）：
    大端 u32 = 0x10（版本）
    大端 u32 = n（名字长度，UTF-16 字符数）
    n*2 字节 = 名字（UTF-16BE）
    之后是一串「大端 u32 长度 + UTF-16BE 字符串」字段，间隔着计数与标志字节。
    ActionDescriptor 的 token 是 Objc / VlLs / UntF / enum / long / TEXT / bool / indx。

.asl 格式：
    头 00 02 '8BSL' 00 03 …… 后面同样是 ActionDescriptor 序列化流。
    saveStyleFile 导出的最小文件是 331~335 字节。

用法：
    python atn_dump.py <文件路径 | 目录>
    python atn_dump.py <目标> --grep 关键词
    python atn_dump.py <目标> --json 输出路径
输出：
    最后一行永远是单行 JSON，形如 {"ok":true,"files":[...],"total_names":N,...}
"""
import io
import json
import os
import re
import struct
import sys

NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 _\-\.]{1,60}$")
MAX_STR = 400


def scan_strings(b):
    """扫出所有「大端 u32 长度 + UTF-16BE」字段，返回 [(offset, text), …]。"""
    out = []
    i = 4
    n_b = len(b)
    while i < n_b - 8:
        n = struct.unpack(">I", b[i:i + 4])[0]
        if 2 <= n <= MAX_STR:
            end = i + 4 + n * 2
            if end <= n_b + 2:
                try:
                    s = b[i + 4:end].decode("utf-16-be")
                except Exception:
                    s = None
                if s:
                    t = s.rstrip("\x00")
                    if t and all(32 <= ord(c) < 0x3000 for c in t):
                        out.append((i, t))
                        i = end
                        continue
        i += 1
    return out


def read_head(b):
    """读头部：版本 + 标题。"""
    if len(b) < 8:
        return {"version": None, "title": None}
    ver = struct.unpack(">I", b[0:4])[0]
    n = struct.unpack(">I", b[4:8])[0]
    title = None
    if 0 < n <= MAX_STR and 8 + n * 2 <= len(b):
        try:
            title = b[8:8 + n * 2].decode("utf-16-be").rstrip("\x00")
        except Exception:
            title = None
    return {"version": ver, "title": title}


def classify(s):
    """把字符串分成 label（本地化键=显示名）/ name（动作或命令名）/ other。"""
    if "=" in s and s.startswith("$"):
        _, _, v = s.partition("=")
        return "label", v
    if NAME_RE.match(s):
        return "name", s
    return "other", s


def dump_one(path):
    b = io.open(path, "rb").read()
    head = read_head(b)
    ss = scan_strings(b)
    names, labels, others = [], [], []
    for off, s in ss:
        kind, val = classify(s)
        if kind == "label":
            labels.append(val)
        elif kind == "name":
            names.append(val)
        else:
            others.append(val)
    is_asl = b[:4] == b"\x00\x028B" or b[2:6] == b"8BSL"
    return {
        "path": path,
        "name": os.path.basename(path),
        "kind": "asl" if is_asl else "atn",
        "bytes": len(b),
        "version": head["version"],
        "title": head["title"],
        "strings": len(ss),
        "names": names,
        "labels": labels,
        "name_count": len(names),
        "label_count": len(labels),
        "unique_names": sorted(set(names)),
        "unique_labels": sorted(set(labels)),
        "other_sample": others[:10],
    }


def collect(target):
    if os.path.isdir(target):
        out = []
        for root, _, files in os.walk(target):
            for f in sorted(files):
                if f.lower().endswith((".atn", ".asl")):
                    out.append(os.path.join(root, f))
        return sorted(out)
    return [target] if os.path.isfile(target) else []


def main(argv):
    if len(argv) < 2:
        print(json.dumps({"ok": False, "error": "用法：atn_dump.py <文件或目录> [--grep 词] [--json 路径]"},
                         ensure_ascii=False))
        return 2
    target = argv[1]
    grep = None
    json_out = None
    i = 2
    while i < len(argv):
        if argv[i] == "--grep" and i + 1 < len(argv):
            grep = argv[i + 1]
            i += 2
        elif argv[i] == "--json" and i + 1 < len(argv):
            json_out = argv[i + 1]
            i += 2
        else:
            i += 1

    files = collect(target)
    if not files:
        print(json.dumps({"ok": False, "error": "没找到 .atn / .asl 文件：%s" % target},
                         ensure_ascii=False))
        return 2

    results = []
    all_names = set()
    all_labels = set()
    for p in files:
        try:
            d = dump_one(p)
            results.append(d)
            all_names.update(d["unique_names"])
            all_labels.update(d["unique_labels"])
        except Exception as e:
            results.append({"path": p, "name": os.path.basename(p),
                            "error": "%s: %s" % (type(e).__name__, e)})

    hits_names = []
    hits_labels = []
    if grep:
        low = grep.lower()
        hits_names = sorted(x for x in all_names if low in x.lower())
        hits_labels = sorted(x for x in all_labels if low in x.lower())

    payload = {
        "ok": True,
        "target": target,
        "file_count": len(results),
        "files": results,
        "total_names": len(all_names),
        "total_labels": len(all_labels),
        "all_names": sorted(all_names),
        "grep": grep,
        "grep_names": hits_names,
        "grep_labels": hits_labels,
    }
    if json_out:
        with io.open(json_out, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)

    # 人读的结构化输出
    print("==== atn_dump ====")
    for d in results:
        if d.get("error"):
            print("  [ERR] %-26s %s" % (d["name"], d["error"]))
            continue
        print("  %-26s %-4s %8d B  字符串 %4d  名字 %3d  标签 %3d"
              % (d["name"], d["kind"], d["bytes"], d["strings"],
                 d["name_count"], d["label_count"]))
        if d.get("title"):
            print("       标题: %s" % d["title"])
    print("  合计唯一名字 %d 个，唯一标签 %d 个" % (len(all_names), len(all_labels)))
    if grep:
        print("  命中 [%s] 的名字 %d 个：%s" % (grep, len(hits_names), ", ".join(hits_names[:24])))
        print("  命中 [%s] 的标签 %d 个：%s" % (grep, len(hits_labels), ", ".join(hits_labels[:24])))
    # 最后一行给调用方（psagent 的 atn.parse 只读这一行），所以必须是完整 payload。
    # 但每个文件的 names/labels 全量太大，压成 unique + count；全量走 --json。
    slim_files = []
    for d in results:
        if d.get("error"):
            slim_files.append({"name": d["name"], "path": d["path"], "error": d["error"]})
            continue
        slim_files.append({
            "name": d["name"], "path": d["path"], "kind": d["kind"],
            "bytes": d["bytes"], "version": d["version"], "title": d["title"],
            "strings": d["strings"],
            "name_count": d["name_count"], "label_count": d["label_count"],
            "unique_names": d["unique_names"][:120],
            "unique_labels": d["unique_labels"][:120],
        })
    payload_out = {
        "ok": True,
        "target": target,
        "file_count": len(results),
        "files": slim_files,
        "total_names": len(all_names),
        "total_labels": len(all_labels),
        "grep": grep,
        "grep_names": hits_names,
        "grep_labels": hits_labels,
    }
    if json_out:
        print("  已写 %s" % json_out)
    print(json.dumps(payload_out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
