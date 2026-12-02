# -*- coding: utf-8 -*-
"""atn_token.py —— .atn 文件的 token 流解析器（实验版）。

## 已经确认的事实（2026-11-20，Frames.atn 交叉验证）

对 Frames.atn 全文件统计每个 4 字符 token 前面连续零字节的个数，分布极其干净：

    Mk     28 处  前置 6 零
    setd   65 处  前置 6 零
    Lyr    82 处  前置 6 零
    Actn    4 处  前置 6 零
    RGBC    1 处  前置 6 零
    Chnl  168 处  前置 6 零   （另有 6 处前置 4 零）

    Nw      5 处  前置 4 零
    At      4 处  前置 4 零
    Usng   43 处  前置 4 零
    Nm     31 处  前置 4 零
    Msk     4 处  前置 4 零
    UsrM    4 处  前置 4 零
    RvlA    4 处  前置 4 零
    null  219 处  前置 4 零
    T      81 处  前置 4 零   （另有 10 处前置 6 零）

    type   11 处  裸 4 字符
    Objc   49 处  裸 4 字符
    obj   272 处  裸 4 字符
    Enmr   72 处  裸 4 字符
    enum  110 处  裸 4 字符
    long   25 处  裸 4 字符
    doub    9 处  裸 4 字符
    bool   25 处  裸 4 字符
    VlLs    6 处  裸 4 字符
    UntF  100 处  裸 4 字符

所以编码宽度有三档，且由**上下文**决定，不由 token 本身决定：

    10 字节 = u32(0) + u16(0) + 4 字符    事件名、type 的类名、enum 第一个类名
     8 字节 = u32(0) + 4 字符             键名、enum 第二个类名
     4 字节 = 4 字符                      值类型标记

## 还没确定的地方

`type` 值之后紧跟 `u32 = 1`，两处独立位置都是 1：

    0x576 type  →  0x57a u32=1  →  0x57e u32(0)+u16(0)+"Chnl"
    0x75e9 Objc →  0x75ed u32=1 →  0x75f1 u32(0)+u16(0)+"Chnl"

而 enum 之后也是 `u32 = 1`（0x598 Enmr → 0x59c u32=1 → 0x5a0 类名）。

**假设（未验证）：这个 u32 是「能接受这个值的类 ID 数量」——ActionManager 里
一个属性可能同时属于多个类，Adobe 用一张表记着。实测值都是 1，没法从单一
文件反推更多。**

## 这个脚本能干什么

按上面的宽度表走一个 action，遇到不认识的东西就停下来报偏移，不猜。

用法：
    python atn_token.py <file.atn> [起始偏移] [最多走多少字节]
"""
import io
import struct
import sys

# 值类型标记：裸 4 字符
VAL_TYPES = {
    "type": "类",
    "Clss": "类",
    "Objc": "对象",
    "obj ": "对象",
    "Enmr": "枚举",
    "enum": "枚举",
    "TEXT": "文本",
    "long": "长整数",
    "comp": "大整数",
    "doub": "双精度",
    "UntF": "带单位双精度",
    "bool": "布尔",
    "VlLs": "列表",
    "Objs": "对象列表",
    "tdta": "原始数据",
    "alis": "别名",
    "Pth ": "文件路径",
    "Usng": "引用（using）",
    "null": "空",
    # 下面几个是 2026-11-20 从 Frames.atn 里一个个认出来的。
    # 它们都用 8 字节编码（4 个零 + 4 字符），出现在 `obj ` 里当内层类型。
    "TglO": "开关（toggle）",     # 值后面紧跟 bool
    "prop": "属性引用",            # u32(类ID数) + 类名 + 属性名
    "name": "名称引用",            # u32(类ID数) + 类名 + UTF-16 字符串
    "indx": "索引引用",            # u32(类ID数) + 索引
    "Pstn": "位置引用",
    "Idnt": "标识引用",
    "T   ": "目标引用",           # 值是一个完整值（实测 obj → Enmr）
}

# 事件名（10 字节编码）
EVENTS = {"Mk  ", "setd", "Opn ", "Cls ", "Dlt ", "Move", "TrnF", "Slct", "Crop"}


class AtnError(Exception):
    def __init__(self, msg, off):
        super().__init__("%s @0x%x" % (msg, off))
        self.off = off


class Reader:
    def __init__(self, data, off=0):
        self.b = data
        self.o = off
        self.log = []

    def _take(self, n):
        if self.o + n > len(self.b):
            raise AtnError("越过文件末尾（要 %d 字节）" % n, self.o)
        v = self.b[self.o:self.o + n]
        self.o += n
        return v

    def u8(self):
        return self._take(1)[0]

    def u16(self):
        return int.from_bytes(self._take(2), "big")

    def u32(self):
        return int.from_bytes(self._take(4), "big")

    def i32(self):
        return int.from_bytes(self._take(4), "big", signed=True)

    def f64(self):
        return struct.unpack(">d", self._take(8))[0]

    def zeros(self, n):
        got = self._take(n)
        if any(got):
            raise AtnError("期望 %d 个零，拿到 %s" % (n, got.hex()), self.o - n)

    def ascii4(self):
        raw = self._take(4)
        try:
            return raw.decode("latin-1")
        except Exception:
            raise AtnError("4 字符解不出来：%s" % raw.hex(), self.o - 4)

    # ---- 三种宽度 ----
    def key8(self):
        """键名：u32(0) + 4 字符"""
        self.zeros(4)
        return self.ascii4()

    def wide10(self):
        """事件名 / type 的类名 / enum 第一个类名：u32(0) + u16(0) + 4 字符"""
        self.zeros(6)
        return self.ascii4()

    def key8flex(self):
        """类名，前置零 4 或 6 个都可能 —— 按实际零的个数自适应"""
        z = 0
        while z < 6 and self.o < len(self.b) and self.b[self.o] == 0:
            z += 1
            self.o += 1
        if z not in (4, 6):
            raise AtnError("类名前置零 %d 个，不是 4 也不是 6" % z, self.o - z)
        return self.ascii4()

    def key8tag(self):
        """键名：u32(0) + 4 字符，前导必须全零。

        2026-11-20 试过给 `00 01 00 00` 这种前导开一个分支，后来发现那个位置
        后面跟的是 `TEXT`（值类型标记），不是键名 —— 说明 `00 01 00 00` 属于
        「某个值的头」，不是键前导。所以这里坚持只认全零，遇到别的就报错，
        不把没搞懂的结构猜进去。
        """
        self.zeros(4)
        return self.ascii4()

    def valtype4(self):
        """值类型标记：裸 4 字符"""
        return self.ascii4()

    def peek_valtype(self):
        """读值类型标记，若前面有 4 个零（Usng 的 8 字节编码）则一并吃掉"""
        if self.o + 8 <= len(self.b) and self.b[self.o:self.o + 4] == b"\x00\x00\x00\x00":
            nxt = self.b[self.o + 4:self.o + 8]
            if nxt == b"Usng" or nxt == b"null" or nxt == b"T   ":
                self.zeros(4)
        return self.ascii4()

    def stepname(self):
        """步骤名块：动作名 + 显示名 +（可选）UTF-16 显示名。

        2026-11-20 解出来（全文件 297 块、0 失败）：

            u32 标记  00 01 00 00（带宽名）或 00 01 00 02（不带宽名）
            'TEXT'
            u32 n + n 字节 ASCII          小写动作名
            u32 m + m 字节 ASCII          大写显示名
            i32 尾部                      -1 = 后面还有宽名，0 = 到此为止
            [尾部为 -1 时] u32 k + (k-1)*2 字节 UTF-16BE 宽名

        全文件统计：`00 01 00 00` 143 处、`00 01 00 02` 154 处。
        后者的 i32 是 0，没有宽名部分，直接接下一个块。

        以前 `00 01 00 00` 被当成「某个值的头，语义未解」，只好报错停住。
        现在知道了：它是步骤名块的起点，整块长度能精确算出来，所以能让
        `walk()` 跨过它继续解下一个事件。
        """
        mark = self.b[self.o:self.o + 4]
        if mark == b"\x00\x01\x00\x00":
            has_wide = True
        elif mark == b"\x00\x01\x00\x02":
            has_wide = False
        else:
            raise AtnError("步骤名块标记 %s 不认识（只见过 00010000 与 00010002）"
                           % mark.hex(), self.o)
        self.o += 4
        if self.b[self.o:self.o + 4] != b"TEXT":
            raise AtnError("步骤名块的值类型不是 TEXT", self.o)
        self.o += 4

        n = self.u32()
        if n > 64:
            raise AtnError("动作名长度 %d 太离谱" % n, self.o - 4)
        low = self.b[self.o:self.o + n].decode("ascii", "replace")
        self.o += n

        m = self.u32()
        if m > 64:
            raise AtnError("显示名长度 %d 太离谱" % m, self.o - 4)
        up = self.b[self.o:self.o + m].decode("ascii", "replace")
        self.o += m

        tail = self.i32()
        wide = ""
        # 是否带宽名由尾部 i32 决定，不由标记决定 ——
        # 0x76a 处的块标记是 00 01 00 02，但尾部是 -1，后面照样跟了宽名。
        if tail == -1:
            k = self.u32()
            if k > 64:
                raise AtnError("UTF-16 长度 %d 太离谱" % k, self.o - 4)
            wide = self.b[self.o:self.o + (k - 1) * 2].decode("utf-16-be", "replace")
            self.o += (k - 1) * 2

        return {"动作名": low, "显示名": up, "尾部": tail, "宽字符": wide,
                "带宽名": tail == -1}


def read_value(r, vt, depth):
    """读一个值，返回可打印的 Python 对象"""
    pad = "  " * depth
    if vt in ("type", "Clss"):
        # type / Clss：u32(类ID数) + 类名（10 字节编码）
        nclass = r.u32()
        return {"类": r.wide10(), "类ID数": nclass}
    if vt == "Objc":
        # 新格式对象：u32(类ID数) + 类名（10 字节编码） + 描述符
        nclass = r.u32()
        cls = r.wide10()
        body = read_descriptor(r, depth + 1)
        return {"类": cls, "类ID数": nclass, "内容": body}
    if vt == "obj ":
        # 旧格式对象：u32(类ID数) + 内层值（内层从类型标记开始，不写类名）
        nclass = r.u32()
        inner_t = r.valtype4()
        inner = read_value(r, inner_t, depth + 1)
        return {"旧对象": {inner_t: inner}, "类ID数": nclass}
    if vt == "Enmr":
        # Enmr（大写）：u32(类ID数) + 第一个类名(10 字节) + 第二个类名(8 字节)
        nclass = r.u32()
        a = r.wide10()
        b_ = r.key8()
        return {"枚举": [a, b_], "类ID数": nclass}
    if vt == "enum":
        # enum（小写）：没有 u32，直接两个类名，都 8 字节编码
        # 实测 0x5c2 enum → 0x5c6 00 00 00 00 "UsrM" → 0x5ce 00 00 00 00 "RvlA"
        a = r.key8()
        b_ = r.key8()
        return {"枚举": [a, b_]}
    if vt == "TEXT":
        n = r.u32()
        raw = r._take(n * 2)
        try:
            s = raw.decode("utf-16-be")
        except Exception:
            s = repr(raw[:40])
        return {"文本": s, "字符数": n}
    if vt == "long":
        return {"long": r.i32()}
    if vt == "doub":
        return {"double": r.f64()}
    if vt == "UntF":
        # 带单位双精度：单位是**裸 4 字符**（`#Pxl` / `#Prc` 这类，不是 typeID）
        # 2026-11-20 从 0x6b6 解出来：#Pxl + 8 字节 double
        unit = r.ascii4()
        return {"单位": unit, "值": r.f64()}
    if vt == "bool":
        return {"bool": bool(r.u8())}
    if vt == "null":
        return None
    if vt == "T   ":
        # 目标引用：值是一个完整值。实测 0xa0f 处是 `obj ` → `Enmr(Lyr ,Ordn,Trgt)`
        inner = read_valtype(r)
        return {"目标": read_value(r, inner, depth + 1)}
    if vt == "TglO":
        # 开关：u8 或 4 字节 bool。实测 0x8bc 处是 `bool` + 01（2 字节的标志 + 1 字节值）
        inner_t = r.ascii4()
        return {"开关": {inner_t: read_value(r, inner_t, depth + 1)}}
    if vt == "indx":
        nclass = r.u32()
        return {"索引": r.u32(), "类ID数": nclass}
    if vt == "Pstn":
        nclass = r.u32()
        cls = r.wide10()
        n = r.u32()
        raw = r.b[r.o:r.o + n * 2]
        r.o += n * 2
        return {"位置": {"类": cls, "值": raw.decode("utf-16-be", "replace")},
                "类ID数": nclass}
    if vt == "name":
        # 名称引用：u32(类ID数) + 类名(10 字节) + 一个 UTF-16BE 字符串
        # 2026-11-20 从 0x63b 解出来：obj → u32(1) → 'name' → u32(1)
        # → 00 00 00 00 00 00 Chnl → u32(6) → 0073 0068 0061 0070 0065 0000
        # 最后那个 u32 是字符数，**包含一个没写出来的 NUL 终止符**，
        # 所以实际字节数是 (n-1)*2（和步骤名块的宽字符部分同一套约定）。
        nclass = r.u32()
        cls = r.wide10()
        n = r.u32()
        if n > 4096:
            raise AtnError("名称长度 %d 太离谱" % n, r.o - 4)
        # 这里 n 就是真实字符数，NUL 终止符也在里面并且真的写出去了
        # （和步骤名块的宽字符部分不一样 —— 那边 k 含终止符但终止符不写出）
        raw = r.b[r.o:r.o + n * 2]
        r.o += n * 2
        s = raw.decode("utf-16-be", "replace").rstrip("\x00")
        return {"名称": {"类": cls, "值": s}, "类ID数": nclass}
    if vt == "prop":
        # 属性引用：u32(类ID数) + 类名(10 字节) + 属性名(8 字节)
        # 2026-11-20 从 0x618 解出来：obj → u32(1) → 'prop' → u32(1) →
        # 00 00 00 00 00 00 Chnl → 00 00 00 00 fsel
        nclass = r.u32()
        cls = r.wide10()
        name = r.key8()
        return {"属性": {"类": cls, "属性名": name}, "类ID数": nclass}
    if vt == "Clss":
        # 类：u32(类ID数) + 类名(10 字节)
        nclass = r.u32()
        return {"类": r.wide10(), "类ID数": nclass}
    if vt == "Usng":
        # 引用：后面紧跟一个完整值（实测是 enum）
        inner_t = read_valtype(r)
        return {"引用": {inner_t: read_value(r, inner_t, depth + 1)}}
    if vt == "VlLs":
        n = r.u32()
        items = []
        for i in range(n):
            t = r.valtype4()
            items.append({t: read_value(r, t, depth + 1)})
        return {"列表": items, "项数": n}
    raise AtnError("未知值类型 %r" % vt, r.o)


def read_valtype(r):
    """读值类型标记。

    绝大多数值类型是裸 4 字符（前置零 0）。但有两类带 4 字节零前导（共 8 字节）：

      - `Usng`（43 处全部前置 4 零）
      - `Trgt` 位置上的 `TglO`（`0x8b4` 等处）—— 这是 typeID 形式的标记，
        读出来要按 typeID 名字查表

    2026-11-20 之前只认 `Usng`，所以走到 `Trgt` 就报「未知类型 00000000」。
    现在改成：前 4 字节全零且后面 4 字符全是可打印 ASCII，就当 8 字节读。
    """
    if r.o + 8 <= len(r.b) and r.b[r.o:r.o + 4] == b"\x00\x00\x00\x00":
        nxt = r.b[r.o + 4:r.o + 8]
        if all(32 <= c < 127 for c in nxt):
            r.zeros(4)
            return r.ascii4()
    return r.ascii4()


def read_descriptor(r, depth=0, limit=64):
    """读一个描述符：u32 条数，然后每条 key + 值类型 + 值"""
    n = r.u32()
    if n > 200:
        raise AtnError("条数 %d 不合理" % n, r.o - 4)
    out = []
    for i in range(min(n, limit)):
        k = r.key8tag()
        vt = read_valtype(r)
        if vt not in VAL_TYPES:
            raise AtnError("条 %d 的 key=%r 后面是未知类型 %r" % (i, k, vt), r.o - 4)
        out.append({k: read_value(r, vt, depth + 1)})
    return {"条数": n, "项": out}


def walk(data, start, budget=4096, verbose=True):
    """从 start 往后走事件流。

    每个事件前面可能有一个「步骤名块」（`00 01 00 00` + `TEXT` + 三个名字），
    见到就整块跳过 —— 以前这里会报错停住，所以只能解一个事件。
    """
    r = Reader(data, start)
    end = min(len(data), start + budget)
    if verbose:
        print("从 0x%x 开始，最多走到 0x%x" % (start, end))
    step = 0
    skipped = 0
    previews = 0
    strings = 0
    while r.o < end:
        at = r.o
        try:
            # `00 00 00 00` + 4 个可打印字符，且后面紧跟步骤名块 —— 这是一类
            # 「事件前置标记」，固定 8 字节。已见两个：
            #   0xa31  `Prvs`（预览）  → 步骤名 select/Select  → 事件 slct
            #   0xaa1  `Frwr`（向前）  → 步骤名 mergeLayers/... → 事件 MrgL
            # `00 00 00 00` + u16(2) + u32 长度 + UTF-16BE = 一段本地化字符串。
            # 0xcd6 处：`00 00 00 00 00 02 00 00 00 3a` 后面是 58 个字符的
            # `$$$/Presets/Actions/Frames_atn/S...`。长度是字符数。
            if r.b[r.o:r.o + 4] == b"\x00\x00\x00\x00" \
                    and r.b[r.o + 4:r.o + 6] == b"\x00\x02":
                save = r.o
                r.o += 6
                n = r.u32()
                if 0 < n < 4096 and r.o + n * 2 <= len(r.b):
                    txt = r.b[r.o:r.o + n * 2].decode("utf-16-be", "replace")
                    if txt.startswith("$$$/"):
                        r.o += n * 2
                        # 串尾还有 2 字节 NUL 终止符（0xd52 处 `00 00`），
                        # 不跳它后面全歪。0xd54 那 1 字节 + `00 00 00 19` 是
                        # 下个块的属性，交给下面的分支处理。
                        if r.b[r.o:r.o + 2] == b"\x00\x00":
                            r.o += 2
                        strings += 1
                        if verbose:
                            print("\n    0x%04x 本地化串 %r" % (at, txt[:56]))
                        continue
                r.o = save
            if r.b[r.o:r.o + 4] == b"\x00\x00\x00\x00" \
                    and all(32 <= c < 127 for c in r.b[r.o + 4:r.o + 8]) \
                    and r.b[r.o + 8:r.o + 12] in (b"\x00\x01\x00\x00", b"\x00\x01\x00\x02") \
                    and r.b[r.o + 12:r.o + 16] == b"TEXT":
                tag = r.b[r.o + 4:r.o + 8].decode("ascii")
                r.o += 8
                previews += 1
                if verbose:
                    print("\n    0x%04x 前置标记 %r" % (at, tag))
                continue
            if r.b[r.o:r.o + 4] in (b"\x00\x01\x00\x00", b"\x00\x01\x00\x02") \
                    and r.b[r.o + 4:r.o + 8] == b"TEXT":
                s = r.stepname()
                skipped += 1
                if verbose:
                    print("\n    0x%04x 步骤名 %r / %r" % (at, s["动作名"], s["显示名"]))
                continue
            ev = r.wide10()
            if verbose:
                print("\n[%d] 0x%04x 事件 %r" % (step, at, ev))
            d = read_descriptor(r, 1)
            if verbose:
                print("      描述符：%d 条" % d["条数"])
                for item in d["项"]:
                    for k, v in item.items():
                        print("        %-6s %s" % (k, v))
            step += 1
        except AtnError as e:
            if verbose:
                print("\n[%d] 0x%04x 停：%s" % (step, at, e))
            break
    if verbose:
        print("\n共走 %d 个事件、跳过 %d 个步骤名块，停在 0x%x" % (step, skipped, r.o))
    return r.o


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    path = sys.argv[1]
    start = int(sys.argv[2], 0) if len(sys.argv) > 2 else 0x566
    budget = int(sys.argv[3], 0) if len(sys.argv) > 3 else 512
    data = io.open(path, "rb").read()
    print("文件 %s  %d 字节" % (path, len(data)))
    walk(data, start, budget)
    return 0


if __name__ == "__main__":
    sys.exit(main())
