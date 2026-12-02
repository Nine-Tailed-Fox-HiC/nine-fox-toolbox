"""验收脚本：五件事 —— 建文档 / 改图层 / 导出 / 读缩略图 / 调 AI 桥。

前置条件：**Photoshop 在运行**。执行通道二选一，自动挑：
  1) COM（默认可用，实测 700–870 ms）—— 走 ps-run.ps1 的 CLSID 直连；
  2) CEP 面板（面板打开时优先，最快）。
2026-11-12 更正：早前「COM 恒 0x80080005」的结论有前提 —— 只要
%TEMP%\\Photoshop Temp* 没残留、且控制面与 PS 同权限，COM 是稳定的。

两条通道都不通时退出码 3 并打印处理办法，不会傻等。
跑法: ai\\.venv\\Scripts\\python.exe tools\\verify_five.py
"""
import base64
import json
import os
import sys
import time
import urllib.request

AGENT = "http://127.0.0.1:8771/"
OUT = r"A:\工作区\photoshop\WORKSPACE"
PHOTO = r"C:\Users\黄金斌\Pictures\微信图片_20260810124652_117707_1.jpg"


def rpc(method, params=None, timeout=300):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}).encode()
    req = urllib.request.Request(AGENT, data=body, headers={"Content-Type": "application/json; charset=utf-8"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        j = json.loads(r.read().decode())
    if "error" in j:
        raise RuntimeError(f"{method} -> {j['error']}")
    return j["result"], round((time.time() - t0) * 1000)


def jsx(src, timeout=300):
    res, ms = rpc("jsx.eval", {"source": src}, timeout)
    err = (res.get("err") or "").strip()
    if err:
        raise RuntimeError(err)
    return (res.get("out") or ""), ms


rows = []


def rec(name, ok, detail):
    rows.append((name, ok, detail))
    print(("  OK  " if ok else " FAIL ") + f"{name:<10} {detail}")


print("==== YG Photoshop 五件事验收 ====")

# 前置 0：控制面 + 面板
try:
    st, _ = rpc("panel.state", timeout=10)
except Exception as e:
    print(f"[!] 连不上控制面 8771: {e!r}")
    print("    先双击 启动.cmd")
    sys.exit(2)
# 面板不在就试 COM；两条都不通才算失败
_channel = "panel" if st.get("alive") else None
if _channel is None:
    try:
        _v, _ms = rpc("jsx.eval", {"source": 'app.version'}, 90)
        if (_v.get("err") or "").strip() == "" and (_v.get("out") or "").strip():
            _channel = "com"
            print(f"[i] 执行通道 = COM（jsx.eval 往返 {_ms} ms）")
    except Exception as _e:
        print(f"[!] COM 通道也不通: {_e!r}")
if _channel is None:
    print("[!] 没有可用的 PS 执行通道")
    print("    ① 确认 PS 在跑（启动.cmd 会拉起）")
    print("    ② 清掉 %TEMP%\\Photoshop Temp* 残留后重启 PS（残留会让 COM 变成 0x80080005）")
    print("    ③ 或在 PS 里点一次：窗口(W) → 扩展 (旧版)（带 ▶）→ YG Agent")
    print("    点完 PS 会记住工作区，以后自动恢复；然后重跑本脚本")
    sys.exit(3)

# 0) 基本信息
try:
    info, ms = rpc("app.info")
    rec("通道", bool(info.get("ok")), f"PS {info.get('version')} {info.get('locale')} ({ms} ms)")
except Exception as e:
    rec("通道", False, repr(e))
    print("\n通道不可用，中止")
    sys.exit(2)

# 0) 清场：先关掉残留文档
#    不这么做的话，上一次跑留下的文档会让「改图层」「缩略图」这些步骤
#    作用在错的文档上，表现成一两项随机失败（2026-11-18 实测过两种不同的失败组合）。
#    注意：别在这里调 dialog.answer —— 没框时它会连带把 COM 探测拖进 40 秒超时。
try:
    rpc("doc.close", {"all": True, "save": False}, 120)
except Exception:
    pass

# 1) 建文档 + 图层
# 2026-11-25 修：app.documents.add 在这台机器上会「抛 IOError 但文档真的建出来」
# （见 capability.json 的 doc_new_ioerror_ruling）。原来不带 try/catch，
# 一抛异常整段就断，out 里没有 DOC_OK，被判成失败 —— 明明文档是好的。
src = r'''
var old = null;
for (var i = app.documents.length - 1; i >= 0; i--) {
  if (app.documents[i].name === 'YG-Verify') { old = app.documents[i]; }
}
try { if (old) { old.close(SaveOptions.DONOTSAVECHANGES); } } catch (e0) {}
var before = app.documents.length;
var d = null;
try {
  d = app.documents.add(900, 600, 72, 'YG-Verify', NewDocumentMode.RGB, DocumentFill.WHITE);
} catch (e1) {
  // 抛错但可能已经建出来了，回读一次
  if (app.documents.length > before) { d = app.documents[app.documents.length - 1]; }
  if (!d) { 'DOC_ERR|' + e1.name + '|' + e1.message; }
}
if (d) {
  app.activeDocument = d;
  var t = d.artLayers.add(); t.kind = LayerKind.TEXT; t.name = '标题';
  t.textItem.contents = 'YG 五件事验收';
  t.textItem.size = 64;
  t.textItem.color.rgb.red = 30; t.textItem.color.rgb.green = 90; t.textItem.color.rgb.blue = 200;
  t.textItem.position = [60, 300];
  var r = d.artLayers.add(); r.name = '色块';
  d.selection.select([[520,120],[820,120],[820,380],[520,380]]);
  var c = new SolidColor(); c.rgb.red = 255; c.rgb.green = 138; c.rgb.blue = 61;
  d.selection.fill(c); d.selection.deselect();
  'DOC_OK ' + d.name + ' layers=' + d.layers.length + ' size=' + d.width + 'x' + d.height;
}
'''
try:
    out, ms = jsx(src)
    ok = "DOC_OK" in out
    rec("建文档", ok, f"{(out.strip().splitlines() or [''])[-1]} ({ms} ms)")
except Exception as e:
    rec("建文档", False, repr(e))

# 2) 改图层（改名 + 改文字 + 不透明度）
src2 = r'''
var d = app.activeDocument;
var t = null, r = null;
for (var i = 0; i < d.layers.length; i++) {
  if (d.layers[i].name === '标题') t = d.layers[i];
  if (d.layers[i].name === '色块') r = d.layers[i];
}
if (!t || !r) { throw new Error('图层没找到'); }
t.name = '主标题';
t.textItem.contents = 'YG x Photoshop 27.9.1';
t.textItem.justification = Justification.CENTER;
r.name = '橙色块';
r.opacity = 85;
"LAYER_OK " + t.name + "|" + r.name + "|op=" + Math.round(r.opacity);
'''
try:
    out, ms = jsx(src2)
    ok = "LAYER_OK" in out
    rec("改图层", ok, f"{(out.strip().splitlines() or [''])[-1]} ({ms} ms)")
except Exception as e:
    rec("改图层", False, repr(e))

# 3) 缩略图
try:
    th, ms = rpc("doc.thumb", {"max": 480})
    b = th.get("png_b64") or ""
    ok = th.get("ok") and len(b) > 2000
    raw = base64.b64decode(b) if b else b""
    rec("缩略图", bool(ok), f"base64 {len(b)} 字符 / {len(raw)} 字节 PNG ({ms} ms)")
except Exception as e:
    rec("缩略图", False, repr(e))

# 4) 导出
try:
    p = OUT + "/verify-five.png"
    ex, ms = rpc("doc.export", {"path": p})
    ok = ex.get("ok") and os.path.getsize(p.replace("/", os.sep)) > 2000
    rec("导出", bool(ok), f"{ex.get('path')} {ex.get('bytes')} 字节 ({ms} ms)")
except Exception as e:
    rec("导出", False, repr(e))

# 5) AI 桥：去背 → 回贴图层
try:
    if not os.path.exists(PHOTO):
        rec("AI 桥", False, "测试图片不存在")
    else:
        ai, ms = rpc("ai.call", {"op": "remove_bg", "path": PHOTO, "return_b64": True, "max": 1400}, timeout=300)
        b64 = (ai.get("result") or {}).get("png_b64") or ""
        rec("AI 桥", bool(ai.get("ok")), f"remove_bg {ai.get('result', {}).get('ms')} ms  回传 {len(b64)} 字符")
        if ai.get("ok") and b64:
            put, ms2 = rpc("image.put", {"png_b64": b64, "name": "AI 去背", "x": 0, "y": 0}, timeout=300)
            lines = [l for l in (put.get("out") or "").splitlines() if "YGPUT" in l]
            rec("AI 回贴", bool(put.get("ok")), f"{lines[-1] if lines else '?'} ({ms2} ms)")
except Exception as e:
    rec("AI 桥", False, repr(e))

# 汇总
ok_n = sum(1 for _, ok, _ in rows if ok)
print("\n---- 汇总 ----")
for n, ok, d in rows:
    print(f"{'OK  ' if ok else 'FAIL'} {n:<10} {d}")
print(f"\n通过 {ok_n}/{len(rows)}")
sys.exit(0 if ok_n == len(rows) else 1)
