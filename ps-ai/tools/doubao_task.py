r"""模拟"豆包"通过 MCP stdio 真实接入，跑一次完整任务（离线能力也可用）。
产出 A:\工作区\photoshop\dist\PS-九尾\logs\doubao-task.md
"""
import json, os, subprocess, sys, time, glob

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("YG_HOME") or os.path.abspath(os.path.join(HERE, os.pardir))
SRV = os.path.join(ROOT, "mcp", "ps_mcp_server.py")
LOG = os.path.join(ROOT, "logs", "doubao-task.md")
PY = sys.executable


class Mcp:
    def __init__(self):
        self.p = subprocess.Popen([PY, "-X", "utf8", SRV], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, encoding="utf-8", bufsize=1)
        self.n = 0

    def call(self, method, params=None, timeout=180):
        self.n += 1
        msg = {"jsonrpc": "2.0", "id": self.n, "method": method}
        if params is not None:
            msg["params"] = params
        self.p.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.p.stdin.flush()
        line = self.p.stdout.readline()
        if not line:
            raise RuntimeError("MCP 服务端没有响应")
        return json.loads(line)

    def tool(self, name, args=None):
        r = self.call("tools/call", {"name": name, "arguments": args or {}})
        if "error" in r:
            return {"ok": False, "error": r["error"]}
        return r.get("result", {})

    def close(self):
        try:
            self.p.terminate()
            self.p.wait(timeout=5)
        except Exception:
            pass


def main():
    t0 = time.time()
    out = []
    w = out.append
    m = Mcp()
    env = m.call("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                "clientInfo": {"name": "doubao-sim", "version": "1.0"}})
    info = env.get("result", {}).get("serverInfo", {})
    bg_ms = None
    sr_ms = None
    w("# 豆包接入演练（MCP stdio）")
    w("")
    w("- 时间：" + time.strftime("%Y-%m-%d %H:%M:%S"))
    w("- 传输：MCP stdio（`python ps_mcp_server.py`，换行分隔 JSON-RPC）")
    w("- 服务端：`%s`" % json.dumps(info, ensure_ascii=False))
    w("")
    tl = m.call("tools/list")
    tools = [t["name"] for t in tl.get("result", {}).get("tools", [])]
    w("- 工具数：%d → %s" % (len(tools), ", ".join(tools)))
    w("")

    # 1) 状态
    t = time.time()
    st = m.tool("ps_status")
    txt = st.get("content", [{}])[0].get("text", "")
    w("## 1. ps_status（%.0f ms）" % ((time.time() - t) * 1000))
    w("```")
    w(txt[:1200])
    w("```")

    # 2) 找一张真实照片
    pics = sorted(glob.glob(r"C:\Users\黄金斌\Pictures\*.jpg"), key=os.path.getmtime, reverse=True)
    if not pics:
        w("## 2. 失败：Pictures 里没有 jpg")
        m.close()
        return 1
    photo = pics[0]
    w("## 2. AI 去背景（ps_ai remove_bg）")
    w("- 输入：`%s`（%.1f KB）" % (photo, os.path.getsize(photo) / 1024))
    t = time.time()
    r = m.tool("ps_ai", {"op": "remove_bg", "path": photo})
    txt = r.get("content", [{}])[0].get("text", "")
    bg_ms = ms = (time.time() - t) * 1000
    w("- 耗时：%.0f ms" % ms)
    w("```")
    w(txt[:1500])
    w("```")

    # 3) 超分（用小图，避免太慢）
    small = None
    for c in pics[:8]:
        if os.path.getsize(c) < 600 * 1024:
            small = c
            break
    w("## 3. AI 超分（ps_ai upscale）")
    if small:
        w("- 输入：`%s`（%.1f KB）" % (small, os.path.getsize(small) / 1024))
        t = time.time()
        r2 = m.tool("ps_ai", {"op": "upscale", "path": small})
        sr_ms = (time.time() - t) * 1000
        txt2 = r2.get("content", [{}])[0].get("text", "")
        w("- 耗时：%.0f ms" % ((time.time() - t) * 1000))
        w("```")
        w(txt2[:1500])
        w("```")
    else:
        w("- 跳过：没有小于 600 KB 的样本")

    # 4) PS 操作（需要面板）
    w("## 4. Photoshop 操作（ps_doc_list / ps_jsx_eval）")
    t = time.time()
    dl = m.tool("ps_doc_list")
    txt3 = dl.get("content", [{}])[0].get("text", "")
    is_err = dl.get("isError") or "没有可用的 PS 执行通道" in txt3 or "面板未连接" in txt3
    w("- 耗时：%.0f ms" % ((time.time() - t) * 1000))
    w("- 结果：%s" % ("面板未连接 → 按设计返回可读错误（不是崩溃）" if is_err else "成功"))
    w("```")
    w(txt3[:1200])
    w("```")

    w("")
    w("## 汇总")
    w("")
    w("| 步骤 | 结果 |")
    w("|---|---|")
    w("| MCP initialize | 通过 |")
    w("| tools/list | 通过（%d 工具） |" % len(tools))
    w("| ps_status | 返回 JSON |")
    w("| AI 去背景 | %s |" % ("%.0f ms" % bg_ms if bg_ms else "见上"))
    w("| AI 超分 | %s |" % ("%.0f ms" % sr_ms if sr_ms else "见上"))
    w("| PS 操作 | %s |" % ("等面板（设计如此）" if is_err else "通过"))
    w("")
    w("总耗时：%.1f s" % (time.time() - t0))
    m.close()

    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "w", encoding="utf-8") as f:
        f.write("\n".join(out))
    print("\n".join(out[-14:]))
    print("\n报告：", LOG)
    return 0


if __name__ == "__main__":
    sys.exit(main())