# nine-fox-toolbox

自己折腾出来的一些工具。能跑、有测试、在用，不是 toy demo。

分成三块，互相独立：

| 目录 | 干什么 | 依赖 |
|---|---|---|
| `dy-pipeline/` | 抖音私信接收链路：检测 → 唤智能体 → 领槽 → 派子代理 | Windows + Edge CDP + [DSH](https://github.com/deepseek-ai) 宿主 |
| `asr-post/` | whisper 转写后处理：词表纠错 + 判分 | Python 3 + faster-whisper + Node 22 |
| `starmap/` | 把记忆库画成单文件 3D 星图 | Node 22，零依赖 |

---

## dy-pipeline：让人给 agent 发一条抖音，agent 自己醒

问题不是「怎么抓到视频」，是「**消息到了 agent 却不知道**」。

agent 平时在睡觉，没有轮询就没有反应。轮询又费 token 又慢。

所以拆成两件事：常驻的钩子负责「看见」，唤醒通路负责「叫醒」，两者之间不经过模型。

```
Edge 9223 ── dy-hook.mjs ──(排序变了)──> dy-wake.mjs ──POST──> agent 开新一轮
   │            │                                                    │
   │            └── dy-watch.mjs ──> dy-inbox.json ──> 队列          │
   │                                                                 │
   └── dy-boot.mjs 拉起全套   dy-keeper.mjs 计划任务兜底  ←──────────┘
```

**关键设计**（每条都是踩过坑才这么写的）：

- **钩子只负责叫醒，不负责判断。** 早期版本让钩子先判断「这条能不能读」，读不出就静默跳过——结果分享的是一条评论卡片，钩子判成「读不到」直接丢弃，人以为没收到。现在排序一变就叫，能不能读是醒过来之后的事。
- **钩子必须活在 DSH 进程树之外。** `detached: true` 挡不住 Windows 的 `taskkill /F /T`（那个开关按 `ParentProcessId` 递归杀，跟进程组无关）。实测把所有 `detached` 选项试遍，宿主一重启钩子就死。最后改成由**计划任务**拉起，父进程是 `svchost.exe`，宿主怎么重启都影响不到它。
- **叫醒走的是宿主自己的 HTTP 接口**，不是伪造输入、不是模拟点击。DSH Web GUI 用 HMAC 签名的 cookie 认证，secret 在 `%DSH_HOME%\.credentials.yaml` 里。`dy-wake.mjs` 自己算签名、自己 POST `session/prompt`，实测 469–603 ms 送达。
- **端口每次重启都会变。** 62471 → 63248 → 52689 → 51333。所以 `dy-wake` 不写死端口，按「环境变量 → 缓存文件 → 问 Windows 谁在监听」的顺序找。
- **查重按会话排序号（sortOrder），不按未读数。** 未读数是已读回执也会动（自己点开读了，未读 1 → 0），拿它当判据会误报。

具体用法、参数、踩过的坑见 `dy-pipeline/README.md`。

## asr-post：whisper 听错的英文产品名，改回来

本地 whisper 转中文口播时，英文产品名基本全废。实测一条视频里：

| 听到的 | 实际是 |
|---|---|
| OCD | Obsidian |
| Person | Python |
| Gate | Git |
| Visper | Whisper |
| FM Pack | FFmpeg |
| Cloud Code | Claude Code |

同一条 314 秒视频，17 个期望词：

| 处理 | 命中率 | 噪点 |
|---|---|---|
| 原稿 | 41.2%（7/17） | 15 |
| 套默认词表 | **88.2%（15/17）** | 0 |
| 套全部（含低置信度） | 100%（17/17） | 0 |

`asr-bench.mjs` 是判分工具，`term-glossary.json` 是词表。

**判分最容易写错的地方**：用 `\b` 卡英文词边界。`\b` 在 `Node.js` 里会在 `N` 前面成立、在 `.` 前后乱跳，判 `Node` 会把 `Notes` 也判中。这里用的是 `(?<![A-Za-z0-9_])term(?![A-Za-z0-9_])`。

跑自检：`node asr-bench.mjs --self-test`（16 条全过）。

## starmap：记忆库的 3D 星图

`starmap-gen.mjs` 读记忆库的 jsonl，生成一个单文件 HTML。零依赖，Canvas 2D 手写 3D 投影。

一条命令：`node starmap-gen.mjs --in <memory.jsonl> --out starmap.html`

节点按池分四层（锚 / 经验 / 坐标 / 碎片），半径按真实条数开方分配。边上带 why（标签命中 / 关键词重合 / 同类 / 语义近）。

性能上做了四件事，一千节点不卡：空间哈希物理（27 邻格，250px 截断）、光晕预算（超了退化平涂）、视口剔除、自适应画质（24 帧滑窗 >26ms 降档）。

打开看：`?glow=6&zoom=2.4&q=0` 这些参数能直接观察上面四种机制在工作。

---

## 通用的几条

**Windows 上写 Node 脚本的三个坑**（每个都真踩过）：

- `Set-Content -Encoding utf8` 在 PowerShell 5.1 下会加 BOM，node 报 `SyntaxError: Invalid or unexpected token` 指着第一行。要用 `[IO.File]::WriteAllText($p, $s, (New-Object Text.UTF8Encoding $false))`。
- `node -e "...正则..."` 里的反斜杠会被 PowerShell 吃一层。要写正则就落成独立 `.js` 文件。
- 页面表达式（`Runtime.evaluate` 的字符串）也别写在模板字符串里，反斜杠会被吃两次。独立文件。

**给 profile 装自研插件时，不能静态 `import` 宿主的工具包**——ESM 解析走不到 Electron 的 `node_modules`，整份模块加载失败。要从 `process.argv[1]` / `process.resourcesPath` / `process.execPath` 里找宿主的 `package.json`，再用 `createRequire` 探。

## License

MIT
