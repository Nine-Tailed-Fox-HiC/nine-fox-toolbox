# -*- coding: utf-8 -*-
"""图层样式回归：验两个能用的（styleExport / styleClear）与一个封条（style）。

比对基准（2026-11-18，PS 28.0.0.20）：
  saveStyleFile + null=layerRef + T=path        -> STY_EXP_OK|<bytes>|dHist=0
  clearStyle   + null=layerRef                  -> STY_CLR_OK|dHist=1|last=清除样式
  applyStyleFile 十二种参数组合                  -> 命令<未知的>当前不可用
  setd + Lefx 两种写法                           -> 非法参数
  app.doAction                                  -> 弹「命令播放当前不可用」
  app.actions                                   -> undefined
"""
import json
import os
import sys
import time
import urllib.request

AG = "http://127.0.0.1:8771/rpc"
TMP = "S:/Photoshop/数据"
OK = 0
BAD = 0


def rpc(m, p=None, t=120):
    b = json.dumps({"jsonrpc": "2.0", "id": 1, "method": m, "params": p or {}}).encode()
    r = urllib.request.Request(AG, data=b, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=t) as x:
            d = json.loads(x.read().decode())
    except Exception as e:
        return {"_exc": str(e)[:80]}
    if "error" in d:
        return {"err": d["error"].get("message"), "code": d["error"].get("code")}
    return d.get("result") or {}


def jsx(src, timeout=90):
    r = rpc("jsx.eval", {"source": src, "timeout": timeout}, timeout + 30)
    return (r.get("out") or "").strip()


def check(name, cond, detail=""):
    global OK, BAD
    if cond:
        OK += 1
        print("PASS %-2d %-34s %s" % (OK + BAD, name, detail))
    else:
        BAD += 1
        print("FAIL %-2d %-34s %s" % (OK + BAD, name, detail))


print("==== 图层样式回归 ====\n")

# 0) 准备一个干净文档 + 两个图层
# 2026-11-19 改：原来直接用 app.documents.add()，PS 刚起来时会偶发 IOError，
# try/catch 把异常吞了、文档其实没建成，但后面「PREP 建文档」只看 documents.length
# 不为 0 就放行（上一个套件留下的文档也算），于是后面每一条导出都报「找不到目标图层」。
# 现在改成 doc.new 重试 + 显式建层 + 断言层真的在。
def _prep():
    """建一个带 STY 层的文档，返回层数。失败重试三次。"""
    for attempt in range(3):
        r = rpc("doc.new", {"width": 300, "height": 200, "name": "yg-style"}, 180)
        if r.get("ok") or jsx("String(app.documents.length)") not in ("0", "", None):
            src = r"""
var o = '';
try {
  var d = app.activeDocument;
  var l = d.artLayers.add(); l.name = 'STY';
  var c = new SolidColor(); c.rgb.red = 40; c.rgb.green = 160; c.rgb.blue = 90;
  d.selection.selectAll(); d.selection.fill(c); d.selection.deselect();
  d.activeLayer = l;
  o = 'PREP_OK|doc=' + d.name + '|layers=' + d.layers.length + '|active=' + d.activeLayer.name;
} catch (e) { o = 'PREP_ERR|' + String(e.message || '').slice(0, 80); }
o;
"""
            out = jsx(src, 90)
            if "PREP_OK" in out:
                return out
            time.sleep(1.5)
        else:
            time.sleep(1.5)
    return "PREP_FAIL"


_prep_out = _prep()
print("  " + _prep_out)
_ndocs = jsx("String(app.documents.length)")
check("PREP 建文档", _ndocs not in ("0", "", None), "docs=" + str(_ndocs))
check("PREP 有 STY 图层", "PREP_OK" in _prep_out, _prep_out[:80])

time.sleep(0.5)

# 1) styleExport 导出
p1 = TMP + "/yg-t1.asl"
r1 = rpc("layer.styleExport", {"path": p1}, 90)
out1 = r1.get("out") or ""
check("styleExport 返回 ok", r1.get("ok") is True, out1[:80])
check("styleExport 文件字节 > 0", isinstance(r1.get("bytes"), int) and r1.get("bytes") > 0,
      "bytes=%s" % r1.get("bytes"))
check("styleExport 有 STY_EXP_OK", "STY_EXP_OK" in out1, out1[:60])
check("styleExport dHist=0（PD 不记步）", "dHist=0" in out1, out1[-20:])

# 2) 磁盘上真有这个文件，且头是 8BSL
hp = jsx("""
var o = '';
try {
  var f = new File('%s');
  if (!f.exists) { o = 'NOFILE'; }
  else if (f.open('r')) {
    f.encoding = 'BINARY';
    var hd = f.read(8);
    f.close();
    var hx = '';
    for (var i = 0; i < hd.length; i++) { var c = hd.charCodeAt(i).toString(16); hx += (c.length < 2 ? '0' : '') + c; }
    o = 'HEAD|' + hx + '|len=' + f.length;
  } else { o = 'OPENFAIL'; }
} catch (e) { o = 'ERR|' + String(e.message || '').slice(0, 60); }
o;
""" % p1)
check("导出的 .asl 头含 8BSL", "3842534c" in hp.lower() or "8bsl" in hp.lower(), hp[:60])

# 3) 按名字导出
r2 = rpc("layer.styleExport", {"name": "STY", "path": TMP + "/yg-t2.asl"}, 90)
check("styleExport 按 name 定位", r2.get("ok") is True, (r2.get("out") or "")[:60])

# 4) 换 index 导出
r3 = rpc("layer.styleExport", {"index": 0, "path": TMP + "/yg-t3.asl"}, 90)
check("styleExport 按 index 定位", r3.get("ok") is True, (r3.get("out") or "")[:60])

# 5) 缺 path 拒绝
r4 = rpc("layer.styleExport", {}, 30)
check("styleExport 缺 path 拒绝", r4.get("code") == -32602 or "path" in (r4.get("err") or ""),
      (r4.get("err") or "")[:70])

# 6) 坏层名
r5 = rpc("layer.styleExport", {"name": "no-such-layer", "path": TMP + "/yg-t4.asl"}, 60)
check("styleExport 坏层名报错", r5.get("code") is not None or "找不到" in (r5.get("err") or ""),
      (r5.get("err") or "")[:70])

# 7) styleClear
r6 = rpc("layer.styleClear", {}, 60)
out6 = r6.get("out") or ""
check("styleClear 返回 ok", r6.get("ok") is True, out6[:70])
check("styleClear 有 STY_CLR_OK", "STY_CLR_OK" in out6, out6[:60])
check("styleClear 历史栈记「清除样式」", "清除样式" in out6, out6[:70])

# 8) styleClear 按 name
r7 = rpc("layer.styleClear", {"name": "STY"}, 60)
check("styleClear 按 name 定位", r7.get("ok") is True, (r7.get("out") or "")[:60])

# 9) 坏层名
r8 = rpc("layer.styleClear", {"name": "nope-xyz"}, 60)
check("styleClear 坏层名报错", r8.get("code") is not None or "找不到" in (r8.get("err") or ""),
      (r8.get("err") or "")[:70])

# 10) layer.style 现在是真方法（v2.35 起）：空参要按「缺 effects」拦，不再走封条
t0 = time.time()
r9 = rpc("layer.style", {}, 30)
dt = (time.time() - t0) * 1000
check("layer.style 空参被拒 -32602", r9.get("code") == -32602, (r9.get("err") or "")[:60])
check("layer.style 空参 <2 秒", dt < 2000, "%.0f ms" % dt)
msg = (r9.get("err") or "")
check("拒绝理由说得清", ("effects" in msg) or ("index" in msg) or ("name" in msg), msg[:70])

# 11) applyStyleFile 仍是空壳（直接发 AM 验一次）
am = jsx("""
var o = '';
try {
  var desc = new ActionDescriptor();
  var ref = new ActionReference();
  ref.putEnumerated(charIDToTypeID('Lyr '), charIDToTypeID('Ordn'), charIDToTypeID('Trgt'));
  desc.putReference(charIDToTypeID('null'), ref);
  desc.putPath(charIDToTypeID('null'), new File('%s/yg-t1.asl'));
  executeAction(stringIDToTypeID('applyStyleFile'), desc, DialogModes.NO);
  o = 'APPLIED';
} catch (e) { o = 'ERR|' + String(e.message || '').slice(0, 80); }
o;
""" % TMP, 60)
check("applyStyleFile 仍是空壳", "当前不可用" in am or "ERR" in am, am[:80])

# 12) 链路没被拖累
d = rpc("ping", {}, 20)
ch = d.get("channels") or {}
check("ping 仍可用", bool(ch.get("usable")), "usable=%s" % ch.get("usable"))
t0 = time.time()
v = jsx("String(app.version)")
check("jsx 仍可执行", v.startswith("28."), "out=%s" % v)

# 13) 零弹框
dl = rpc("dialog.list", {}, 20)
check("零弹框", (dl.get("count") or 0) == 0, "count=%s" % dl.get("count"))

# 收尾
jsx("""
var o = '';
try { while (app.documents.length > 0) { app.documents[0].close(SaveOptions.DONOTSAVECHANGES); } o = 'CLOSED|' + app.documents.length; }
catch (e) { o = 'CLOSE_ERR|' + String(e.message || '').slice(0, 60); }
o;
""", 120)
for f in ("yg-t1.asl", "yg-t2.asl", "yg-t3.asl", "yg-t4.asl"):
    try:
        os.remove(os.path.join(TMP, f))
    except Exception:
        pass

print("\n" + "=" * 44)
print("PASS %d / FAIL %d" % (OK, BAD))
print("exit=%d" % (0 if BAD == 0 else 1))
sys.exit(0 if BAD == 0 else 1)
