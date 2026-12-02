# ps-ai（纯净版）

把 Photoshop 变成一个可以被 AI 调用的服务。控制面跑在 8771，121 个方法，走 JSON-RPC。

这个目录是**纯净版**：装上去就能用，只做 Photoshop 本身的事——图层、选区、文字、
导出、动作、批量。AI 去背 / 放大 / 补图那些在另一个包里（见根目录的 `nine-fox-toolbox`
说明，或私有仓库）。

## 它解决的是什么

Photoshop 自带 ExtendScript，但只能从「文件 → 脚本」里跑，一次一段，跑完就没了。
要做连续操作（读画布 → 建图层 → 写字 → 导出 → 再校验）就得自己写一整段脚本，
中间出错没法停下来问人。

这里把 ExtendScript 拆成 121 个可单独调用的方法，外面套一层 HTTP JSON-RPC。
于是任何能发 HTTP 的东西都能操作 Photoshop：Python、Node、命令行、MCP 客户端、
Photoshop 自己的 CEP 面板。

## 三档回退

通道按「CEP 面板 → Generator 插件 → COM」的顺序探，前一个不通就降一个。

- **CEP 面板**（`agent/cep/`）：双向，能主动推事件，延迟最低。
- **Generator**（`agent/`）：Photoshop 自带的 Node 运行时，单向调用 ExtendScript。
- **COM**（`Photoshop.Application`）：系统级，最慢但最不容易挂。

实测数字：`jsx.eval` 走 Generator 约 205–290 ms；CEP 面板到 8771 的往返 10 ms 级。

## 组成

| 目录 | 是什么 |
|---|---|
| `agent/psagent.py` | 控制面本体，347 KB / 7,879 行，121 个方法 |
| `agent/cep/` | CEP 面板：`panel.js` 从 `psagent.token` 读令牌后调 8771 |
| `mcp/ps_mcp_server.py` | MCP 服务，把 121 个方法包成 88 个工具，`SERVER 3.15.0` |
| `mcp/pscli.py` | 命令行，75 个命令 |
| `mcp/capability.json` | 能力台账，287 KB / 175 个键，带实测与教训 |
| `tools/` | 73 个脚本：体检、重启、卸载、能力校验、回归 |
| `*.md` | 六份文档，每份都带完整的版本补丁史 |

## 启动

```powershell
.\install.ps1                  # 探 Photoshop 与 Python，写 config.json，注册计划任务
.\start.cmd                    # 起 8771
.\装插件.cmd                    # 装 AI 插件（要有插件包）
.\检查更新.cmd                   # 查有没有新版本
```

停止走 `tools\restart-agent.cmd`，它会先杀监听者再起新的。

## 一个坑值得单独说

`restart-agent.ps1` 我改了四版才通。启动一个常驻子进程，四种写法三种死法：

| 写法 | 结果 |
|---|---|
| `-WindowStyle Hidden` + `-RedirectStandardOutput` | 报「系统找不到指定的文件」，300 秒不返回（两个参数互斥） |
| `-NoNewWindow` + 重定向 | 计划任务能跑，但 `subprocess(capture_output=True)` 调它挂死 600 秒（借了调用方的管道，子进程永不退出，管道永不 EOF） |
| `ProcessStartInfo` + `RedirectStandardOutput` + `BeginOutputReadLine` | 脚本 15 秒返回 rc=0，**但 8771 变成「端口在听、请求一进来就断」**（stdout 的宿主退了，写日志那步断掉，响应还没发连接就关） |
| `-WindowStyle Hidden` **单独用** | 通了 |

结论：没人读 stdout 完全不影响子进程；真正致命的是「有管道、另一头关了」。

## 安全

RPC 面两道闸，都在 `agent/psagent.py` 的 `_guard()`：

1. `Content-Type` 必须是 `application/json`。这一道就挡住浏览器——带 JSON 的跨域 POST 会先发 `OPTIONS` 预检，本服务不返任何 `Access-Control-*` 头，预检必失败。
2. `X-YG-Token` 对得上 `agent/psagent.token`。**默认软模式**（对不上只打一行 warn，放行），设 `YG_PS_PS_STRICT=1` 或 `config.json` 的 `strict_rpc` 才强制 401。

为什么要软：包里的 MCP 服务、CEP 面板、几十个 tools 脚本原本都不带令牌，
硬开会让 88 个 MCP 工具全 401。改成软模式后老的调用方照常跑，想收紧的机器自己开。

令牌在首次启动时生成（`secrets.token_hex(32)`），`os.chmod 0o600`，**不随包发布**。

## 已知做不到

- `convertToShape`：Photoshop 不给 ExtendScript 暴露这个。
- 像素蒙版（layer mask by pixels）：只能建形状蒙版。
- `layer.new kind=text` 不给 `size` 时会卡死 Photoshop——`size=0` 会让 ExtendScript 引擎整个堵死，`jsx.eval` 也再不应答，只能重启。已把 0 与非正数夹到 24，但**不给 size 的路径还有第二个触发点没找到**。

## License

MIT
