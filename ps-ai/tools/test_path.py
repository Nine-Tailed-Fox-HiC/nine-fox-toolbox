"""路径读写回归测试（aim: 12 项断言）。

本构建的硬事实：
- pathItem 没有 pathPoints / entirePath / translate / resize / rotate，点集在 pathItem.subPathItems[i].pathPoints
- pathPoint 的 anchor / leftDirection / rightDirection / kind 都能读，但**写进去静默无效**（返回不报错，读回不变）
- 唯一能真改路径坐标的是 pathItems.add(name, [SubPathInfo])
"""
import json
import sys
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")
BASE = "http://127.0.0.1:8771"
PASS = 0
FAIL = 0
FAILS = []


def rpc(m, p=None, t=90):
    b = json.dumps({"method": m, "params": p or {}}, ensure_ascii=False).encode("utf-8")
    r = urllib.request.Request(BASE + "/rpc", data=b,
                               headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(r, timeout=t) as x:
            return json.loads(x.read().decode("utf-8"))
    except Exception as e:
        return {"_err": "%s: %s" % (type(e).__name__, e)}


def call(m, p=None, t=90):
    d = rpc(m, p, t)
    if "_err" in d:
        return {"ok": False, "reason": "TRANSPORT " + d["_err"]}
    if "error" in d:
        return {"ok": False, "code": d["error"].get("code"), "reason": d["error"].get("message")}
    return d.get("result") or {}


def jsx(src, t=90):
    r = call("jsx.eval", {"jsx": src, "timeout": t}, t + 40)
    if not r.get("ok"):
        return "ERR|" + str(r.get("reason"))[:200]
    return (r.get("out") or "").strip()


def ok(tag, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [OK]   %-34s %s" % (tag, detail))
    else:
        FAIL += 1
        FAILS.append(tag)
        print("  [FAIL] %-34s %s" % (tag, detail))


print("=== 准备：建文档 + 用选区造一条 4 角点路径 ===")
print(" ", jsx("""
var old=null;
for (var i=0;i<app.documents.length;i++){ if(app.documents[i].name==='yg-pt'){ old=app.documents[i]; } }
if (old) { try{old.selection.deselect();}catch(e){} old.close(SaveOptions.DONOTSAVECHANGES); }
var d = app.documents.add(UnitValue(600,'px'), UnitValue(400,'px'), 72, 'yg-pt', NewDocumentMode.RGB, DocumentFill.WHITE);
d.selection.select([[100,100],[400,100],[400,300],[100,300]]);
d.selection.makeWorkPath(2);
d.selection.deselect();
'SETUP|paths=' + d.pathItems.length;
"""))

print("\n=== 1) path.read 读点集 ===")
r = call("path.read", {"index": -1}, 90)
ok("path.read ok", r.get("ok") is True, str(r.get("out") or r.get("reason"))[:110])
d = r.get("data") or {}
ok("读到 4 个点", d.get("subPaths") and len(d["subPaths"][0]["points"]) == 4,
   "subPaths=%s" % (len(d.get("subPaths") or [])))
pt0 = (d.get("subPaths") or [{}])[0].get("points", [[None]])[0]
ok("第 0 点坐标 = 100,100", pt0[0] == 100 and pt0[1] == 100, str(pt0)[:60])

print("\n=== 2) path.build 重建（把第 0 点挪到 150,150，替换旧路径）===")
pts = [list(p) for p in (d.get("subPaths") or [{}])[0]["points"]]
old_name = d.get("name")
pts[0][0] = 150
pts[0][1] = 150
r = call("path.build", {"name": "rebuild", "replace": old_name,
                        "subPaths": [{"closed": True, "points": pts}]}, 120)
ok("path.build ok", r.get("ok") is True, str(r.get("out") or r.get("reason"))[:120])

print("\n=== 3) 回读确认改了 ===")
r2 = call("path.read", {"name": "rebuild"}, 90)
d2 = r2.get("data") or {}
p2 = (d2.get("subPaths") or [{}])[0].get("points", [[None, None]])[0]
ok("新路径第 0 点 = 150,150", p2[0] == 150 and p2[1] == 150, str(p2)[:60])

print("\n=== 4) path.build 简写 points ===")
r = call("path.build", {"name": "quick", "closed": True,
                        "points": [[10, 10], [110, 10], [110, 110]]}, 90)
ok("简写 points 建路径", r.get("ok") is True, str(r.get("out") or r.get("reason"))[:100])

print("\n=== 5) 建带平滑点的路径 ===")
r = call("path.build", {"name": "smooth", "subPaths": [{
    "closed": False,
    "points": [[80, 250, 40, 250, 120, 250, "smooth"],
               [280, 250, 240, 250, 320, 250, "smooth"]],
}]}, 90)
ok("平滑点建路径", r.get("ok") is True, str(r.get("out") or r.get("reason"))[:110])
r2 = call("path.read", {"name": "smooth"}, 90)
d2 = r2.get("data") or {}
sp = (d2.get("subPaths") or [{}])[0]
ok("kind = SMOOTHPOINT", "SMOOTHPOINT" in str(sp.get("points", [[None] * 7])[0][6]),
   str(sp.get("points", [[None] * 7])[0][6]))
ok("closed = false", sp.get("closed") is False, str(sp.get("closed")))

print("\n=== 6) path.move 平移（走选区绕）===")
r = call("path.move", {"name": "rebuild", "dx": 30, "dy": 20}, 120)
ok("path.move ok", r.get("ok") is True, str(r.get("out") or r.get("reason"))[:130])

print("\n=== 7) 异常参数 ===")
r = call("path.read", {"name": "不存在的路径"}, 60)
ok("不存在的名字如实报错", r.get("ok") is False and "no-path-named" in str(r.get("reason")), str(r.get("reason"))[:90])
r = call("path.read", {"index": 999}, 60)
ok("越界 index 如实报错", r.get("ok") is False and "out-of-range" in str(r.get("reason")), str(r.get("reason"))[:90])
r = call("path.move", {"name": "rebuild", "dx": 0, "dy": 0}, 60)
ok("dx/dy 都是 0 → -32602", r.get("code") == -32602, str(r.get("reason"))[:90])
r = call("path.build", {}, 60)
ok("path.build 空参数 → -32602", r.get("code") == -32602, str(r.get("reason"))[:90])

print("\n=== 收尾 ===")
print(" ", jsx("""
for (var i=app.documents.length-1;i>=0;i--){ if(app.documents[i].name==='yg-pt'){ try{app.documents[i].selection.deselect();}catch(e){} app.documents[i].close(SaveOptions.DONOTSAVECHANGES); } }
'CLOSED';
"""))
dlg = (call("dialog.list", {}, 40) or {}).get("count")
ok("没留对话框", dlg == 0, "count=%s" % dlg)
ok("PS 还活着", ((call("ping", {}, 25).get("channels") or {}).get("usable")) == "generator",
   str((call("ping", {}, 25).get("channels") or {}).get("usable")))

print("\n" + "=" * 32)
print("通过 %d / 失败 %d" % (PASS, FAIL))
if FAIL:
    print("  FAILED: " + ", ".join(FAILS))
    sys.exit(1)
print("全部通过 exit=0")
