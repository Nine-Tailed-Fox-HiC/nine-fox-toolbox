/* YG Agent 面板逻辑
 * 双通道：
 *   A) 直连 psagent.py（127.0.0.1:8771，JSON-RPC over HTTP）—— 需要外部服务
 *   B) 降级直调 CSInterface.evalScript —— 服务没起也能用
 */
const AGENT = "http://127.0.0.1:8771";
const CS = (typeof CSInterface !== "undefined") ? new CSInterface() : null;

const $ = (id) => document.getElementById(id);
const dot = $("dot"), st = $("st"), out = $("out");

function log(s) {
  const t = new Date().toLocaleTimeString("zh-CN", { hour12: false });
  out.textContent = `[${t}] ${typeof s === "string" ? s : JSON.stringify(s, null, 2)}`;
}
function mark(on, text) {
  dot.className = on ? "on" : "off";
  st.textContent = text;
}

async function rpc(method, params = {}) {
  const r = await fetch(AGENT + "/", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id: Date.now(), method, params }),
  });
  const j = await r.json();
  if (j.error) throw new Error(j.error.message);
  return j.result;
}

/* A 通道 */
async function A(method) {
  try {
    const r = await rpc(method, {});
    mark(true, "已连接");
    log(r);
  } catch (e) {
    mark(false, "服务未起");
    log("psagent 不可用：" + e.message + "\n→ 先运行 python agent\\psagent.py");
  }
}

/* B 通道：直接 evalScript */
function evalInPS(jsx) {
  return new Promise((res, rej) => {
    if (!CS) return rej(new Error("不在 CEP 环境里"));
    CS.evalScript(jsx, (r) => (r && r.startsWith("EvalScript error") ? rej(new Error(r)) : res(r)));
  });
}

async function EvalJsx() {
  try {
    const r = await evalInPS($("jsx").value);
    mark(true, "CEP 直连");
    log(r);
  } catch (e) {
    log("执行失败：" + e.message);
  }
}

/* AI 按钮：把当前文档导出 → 调 8770 → 结果回贴 */
async function AI(op) {
  try {
    const r = await rpc("ai.call", { op, from_ps: true });
    log(r);
  } catch (e) {
    log("AI 调用失败：" + e.message + "\n（先跑 start_bridge.ps1 起 8770）");
  }
}

/* 启动时探活 */
(async () => {
  try {
    const r = await rpc("ping", {});
    mark(true, "已连接 " + r.agent);
  } catch {
    mark(false, "服务未起");
  }
  if (CS) {
    const env = CS.getHostEnvironment();
    $("ver").textContent = "psp/1 · PS " + (env.appVersion || "?");
  }
})();
