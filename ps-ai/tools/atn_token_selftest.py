# -*- coding: utf-8 -*-
"""atn_token_selftest.py —— .atn token 编码宽度的纯函数回归（不依赖 PS）。

为什么需要这套：atn_token.py 是纯字节解析器，它出错不会报错，只会「多读 2 字节然后
一路错下去」，在真实文件上表现为「走到某个偏移突然停」。所以把已经确定的宽度规律
写成断言，改坏任何一条立刻能发现。

已验证的事实（2026-11-20，Frames.atn 44724 字节，全文件统计）：
    Mk    28 处 前置 6 零        setd  65 处 前置 6 零
    Lyr   82 处 前置 6 零        Actn   4 处 前置 6 零
    Chnl 168 处 前置 6 零（另有 6 处前置 4 零）
    Nw     5 处 前置 4 零        Usng  43 处 前置 4 零
    Nm    31 处 前置 4 零        null 219 处 前置 4 零
    type  11 处 裸 4 字符        Objc  49 处 裸 4 字符
    Enmr  72 处 裸 4 字符        enum 110 处 裸 4 字符
"""
import io
import os
import sys

TOOLS = os.path.dirname(os.path.abspath(__file__))
ATN = r"S:\Photoshop\包体\Adobe Photoshop 2027\Presets\Actions\Frames.atn"

ok = 0
fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print("  PASS %-46s %s" % (name, detail))
    else:
        fail += 1
        print("  FAIL %-46s %s" % (name, detail))


def main():
    sys.path.insert(0, TOOLS)
    import atn_token as T

    print("=" * 60)
    print("0) 纯函数：Reader 的三种宽度")
    data = bytes([
        0, 0, 0, 0, ord("N"), ord("w"), ord(" "), ord(" "),          # key8
        0, 0, 0, 0, 0, 0, ord("C"), ord("h"), ord("n"), ord("l"),    # wide10
        ord("t"), ord("y"), ord("p"), ord("e"),                      # valtype4
    ])
    r = T.Reader(data, 0)
    check("0.1 key8 读 8 字节", r.key8() == "Nw  ", "off=0x%x" % r.o)
    check("0.2 key8 后偏移 8", r.o == 8, "")
    check("0.3 wide10 读 10 字节", r.wide10() == "Chnl", "off=0x%x" % r.o)
    check("0.4 wide10 后偏移 18", r.o == 18, "")
    check("0.5 valtype4 读 4 字节", r.valtype4() == "type", "off=0x%x" % r.o)
    check("0.6 valtype4 后偏移 22", r.o == 22, "")

    print("\n1) key8 遇到非零前导要报错，不能静默吃过去")
    bad = bytes([1, 2, 3, 4]) + b"Nw  "
    r2 = T.Reader(bad, 0)
    try:
        r2.key8()
        check("1.1 非零前导抛 AtnError", False, "没抛")
    except T.AtnError:
        check("1.1 非零前导抛 AtnError", True, "")

    print("\n2) 真实文件：三种宽度的出现次数分布")
    if not os.path.exists(ATN):
        check("2.0 测试文件存在", False, ATN)
    else:
        b = io.open(ATN, "rb").read()
        check("2.0 测试文件存在", True, "%d 字节" % len(b))

        def zeros_before(tok, limit=400):
            import re
            hits = [m.start() for m in re.finditer(re.escape(tok), b)][:limit]
            c = {}
            for h in hits:
                z = 0
                i = h - 1
                while i >= 0 and b[i] == 0 and z < 12:
                    z += 1
                    i -= 1
                c[z] = c.get(z, 0) + 1
            return len(hits), c

        n, c = zeros_before(b"Mk  ")
        check("2.1 Mk 全部前置 6 零", c == {6: n} and n > 0, "%d 处 %s" % (n, c))

        n, c = zeros_before(b"Nw  ")
        check("2.2 Nw 全部前置 4 零", c == {4: n} and n > 0, "%d 处 %s" % (n, c))

        n, c = zeros_before(b"Usng")
        check("2.3 Usng 全部前置 4 零", c == {4: n} and n > 0, "%d 处 %s" % (n, c))

        for tok, label in ((b"type", "type"), (b"Objc", "Objc"),
                           (b"Enmr", "Enmr"), (b"enum", "enum")):
            n, c = zeros_before(tok)
            check("2.4 %s 全部裸 4 字符" % label, c == {0: n} and n > 0,
                  "%d 处 %s" % (n, c))

        n, c = zeros_before(b"Chnl")
        check("2.5 Chnl 以 6 零为主", c.get(6, 0) > c.get(4, 0) and c.get(6, 0) > 100,
              "%d 处 %s" % (n, c))

    print("\n3) 事件级能走通：Mk 事件的三个键都要读出来")
    if os.path.exists(ATN):
        r3 = T.Reader(b, 0x560)
        try:
            ev = r3.wide10()
            check("3.1 第一个事件名是 Mk", ev == "Mk  ", repr(ev))
            n3 = r3.u32()
            check("3.2 描述符条数是 3", n3 == 3, "n=%d" % n3)
            k1 = r3.key8()
            check("3.3 第 1 条键是 Nw", k1 == "Nw  ", repr(k1))
            vt1 = T.read_valtype(r3)
            check("3.4 第 1 条值类型是 type", vt1 == "type", repr(vt1))
            v1 = T.read_value(r3, vt1, 1)
            check("3.5 第 1 条值是 Chnl 类", v1.get("类") == "Chnl", str(v1))

            k2 = r3.key8()
            check("3.6 第 2 条键是 At", k2 == "At  ", repr(k2))
            vt2 = T.read_valtype(r3)
            check("3.7 第 2 条值类型是 obj", vt2 == "obj ", repr(vt2))
            v2 = T.read_value(r3, vt2, 1)
            inner = (v2.get("旧对象") or {})
            check("3.8 第 2 条内层是 Enmr", "Enmr" in inner, str(v2))
            en = (inner.get("Enmr") or {})
            check("3.9 Enmr 的解是 Chnl/Chnl", en.get("枚举") == ["Chnl", "Chnl"], str(en))

            k3 = r3.key8()
            check("3.10 第 3 条键是 Msk", k3 == "Msk ", repr(k3))
            vt3 = T.read_valtype(r3)
            check("3.11 第 3 条值类型是 Usng", vt3 == "Usng", repr(vt3))
            v3 = T.read_value(r3, vt3, 1)
            inner3 = (v3.get("引用") or {})
            check("3.12 第 3 条引用的是 enum", "enum" in inner3, str(v3))
            en3 = (inner3.get("enum") or {})
            check("3.13 enum 的解是 UsrM/RvlA", en3.get("枚举") == ["UsrM", "RvlA"], str(en3))
            check("3.14 三条读完恰好停在 0x5d6", r3.o == 0x5d6, "off=0x%x" % r3.o)
        except T.AtnError as e:
            check("3.x 事件级走通", False, str(e))

    print("\n4) 全文件多事件走通（能连解多少个）")
    if os.path.exists(ATN):
        try:
            res = _walk(T, b, 0x560, 44724)
            n_ev = res["事件数"]
            check("4.1 至少连解 15 个事件", n_ev >= 15, "走通 %d 个" % n_ev)
            check("4.2 跳过步骤名块 ≥ 17 个", res["步骤名块"] >= 17,
                  "跳过 %d 个" % res["步骤名块"])
            check("4.3 认出了前置标记（Prvs / Frwr / Trgt）",
                  res["前置标记"] >= 3, "认出 %d 个" % res["前置标记"])
            check("4.4 认出了本地化串", res["本地化串"] >= 1,
                  "认出 %d 个" % res["本地化串"])
            check("4.5 第一个事件是 Mk", res["首事件"] == "Mk  ", repr(res["首事件"]))
            check("4.6 第 6 个事件是 Shw（显示）",
                  n_ev >= 6 and res["事件名"][6] == "Shw ",
                  repr(res["事件名"][6] if n_ev >= 6 else None))
            check("4.7 第 9 个事件是 move", n_ev >= 9 and res["事件名"][9] == "move",
                  repr(res["事件名"][9] if n_ev >= 9 else None))
            check("4.8 顺序不乱（无重复事件名连续出现三次以上）",
                  res["最长同名前缀"] < 3, "最长 %d" % res["最长同名前缀"])
        except Exception as e:
            check("4.x 多事件走通", False, str(e))

    print("\n" + "=" * 60)
    print("通过 %d / 失败 %d" % (ok, fail))
    return 0 if fail == 0 else 1


def _walk(mod, data, start, budget):
    """走一段，返回统计。不打印。"""
    r = mod.Reader(data, start)
    end = min(len(data), start + budget)
    names, skipped, previews, strings = [], 0, 0, 0
    longest = 0
    run = 0
    prev = None
    while r.o < end:
        at = r.o
        try:
            if r.b[r.o:r.o + 4] == b"\x00\x00\x00\x00" \
                    and r.b[r.o + 4:r.o + 6] == b"\x00\x02":
                save = r.o
                r.o += 6
                n = r.u32()
                if 0 < n < 4096 and r.o + n * 2 <= len(r.b):
                    txt = r.b[r.o:r.o + n * 2].decode("utf-16-be", "replace")
                    if txt.startswith("$$$/"):
                        r.o += n * 2
                        if r.b[r.o:r.o + 2] == b"\x00\x00":
                            r.o += 2
                        strings += 1
                        continue
                r.o = save
            if r.b[r.o:r.o + 4] == b"\x00\x00\x00\x00" \
                    and all(32 <= c < 127 for c in r.b[r.o + 4:r.o + 8]) \
                    and r.b[r.o + 8:r.o + 12] in (b"\x00\x01\x00\x00", b"\x00\x01\x00\x02") \
                    and r.b[r.o + 12:r.o + 16] == b"TEXT":
                r.o += 8
                previews += 1
                continue
            if r.b[r.o:r.o + 4] in (b"\x00\x01\x00\x00", b"\x00\x01\x00\x02") \
                    and r.b[r.o + 4:r.o + 8] == b"TEXT":
                r.stepname()
                skipped += 1
                continue
            ev = r.wide10()
            mod.read_descriptor(r, 1)
            names.append(ev)
            if ev == prev:
                run += 1
                longest = max(longest, run)
            else:
                run = 1
                longest = max(longest, 1)
                prev = ev
        except mod.AtnError:
            break
    return {"事件数": len(names), "事件名": names, "步骤名块": skipped,
            "前置标记": previews, "本地化串": strings,
            "首事件": names[0] if names else None, "最长同名前缀": longest}


if __name__ == "__main__":
    sys.exit(main())
