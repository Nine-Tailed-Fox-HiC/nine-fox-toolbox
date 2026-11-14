# dy-pipeline

让「有人给你发一条抖音」这件事，能把正在睡觉的 agent 叫起来。

不是抓取工具，是**通知链路**。

## 它解决什么

用 agent 干活的人大概都遇到过这个：干完一轮，agent 睡了。你发个东西给它，它不知道。
下一次你问「看到我发的了吗」，它才去看。

轮询能解决，但代价是：要么每 5 分钟烧一次 token，要么等很久才反应。

这套东西的做法是：**常驻一个不花 token 的钩子盯着页面，看见变化就直接给 agent 开新一轮。**

## 装起来（Windows）

需要：Edge 开着 `--remote-debugging-port=9223`（一个独立 user-data-dir，扫过码），Node 22+，
以及一个 DSH 宿主（这套的唤醒走的是 DSH 的 `session/prompt` 接口；换别的宿主得自己改 `dy-wake.mjs` 的投递部分）。

```powershell
node dy-boot.mjs --check   # 先看五步各是什么状态
node dy-boot.mjs           # 缺什么补什么（幂等，跑几遍都行）
```

`dy-boot` 做五件事：起 Edge → 确认有抖音标签 → 起钩子 → 起登录台 → 挂备份守门人。

然后注册一个兜底看护（**这一步别省**，宿主重启会把下面挂的东西全带走）：

```powershell
node dy-keeper.mjs --install   # 注册成每分钟一次的 Windows 计划任务
node dy-keeper.mjs --check     # 只报不修
node dy-keeper.mjs --json      # 机读
```

## 每个脚本

| 脚本 | 干什么 | 常驻 |
|---|---|---|
| `dy-hook.mjs` | 连 CDP，每 3 秒读一次会话列表的 `sortOrder`，变了就 `dy-wake` 叫醒 | 是（计划任务） |
| `dy-wake.mjs` | 自己算 HMAC cookie，往宿主 `POST /api/session/prompt` | 否 |
| `dy-watch.mjs` | 打开会话，从页面发出的 `multi/aweme/detail` 请求里捞 aweme_id | 否 |
| `dy-inbox.mjs` | 收件箱队列（pending / acked），支持单条 ack | 否 |
| `dy-slots.mjs` | 9 个并发槽位，防止同时处理 20 条把上下文撑爆 | 否 |
| `dy-pick.mjs` | 一条命令：读队列 → 跳过已完成的 → 领槽 → 输出任务书 | 否 |
| `dy-boot.mjs` | 五步幂等拉起 | 否 |
| `dy-keeper.mjs` | 计划任务里的看护，一分钟探一次，坏了修、修不好叫人 | 是 |
| `dy-pin.mjs` | 把唤醒钉死在指定会话（多窗口时必需） | 否 |
| `status.mjs` | 六层体检：浏览器 / 标签页 / 登录态 / 钩子 / 唤醒通路 / 收件箱 | 否 |
| `probe-pid.mjs` | 判断 pid 到底活没活（被 `dy-hook`/`dy-boot` 复用） | 否 |

## 必须知道的三件事

### 一、钩子不能是宿主的子孙进程

这是整套里最反直觉的一条。

第一版用 `spawn(..., { detached: true, stdio: 'ignore' })` + `child.unref()`，看上去已经完全脱离父进程了。
实际测：宿主重启时用 `taskkill /F /T` 杀进程树，钩子照样死。

原因：Windows 的 `/T` 不是按进程组杀，是**按 `ParentProcessId` 递归**。`detached` 只影响控制台和进程组，不改 ParentProcessId。

```js
// 探针，跑一次就知道
spawn(node, ['-e', 'setTimeout(()=>{}, 600000)'], { detached: true, stdio: 'ignore' }).unref();
// 然后 taskkill /F /T /PID <父>  → 孙子也死了
```

所以钩子改由计划任务起，父进程是 `svchost.exe`。

```js
spawnSync('schtasks', ['/create', '/tn', TASK, '/tr',
  `"${process.execPath}" "${hookPath}" --interval 3000 --port 9223`,
  '/sc', 'once', '/st', '00:00', '/f']);
spawnSync('schtasks', ['/run', '/tn', TASK]);
```

**不要在 PowerShell 里直接调 `schtasks /create /tr`**——带空格的路径会被吃掉一层引号，
报 `ERROR: Invalid argument/option - 'Files\nodejs\node.exe ...'`。必须在 node 里 `spawnSync`，数组传参不经过 shell。

### 二、钩子只负责叫醒，不负责判断

早期版本让钩子先判断类型再决定要不要叫。结果：分享的是一条评论卡片，web 端渲染成
「暂不支持该消息类型展示」，钩子判成「读不到」直接静默丢弃。人那边以为消息发出去了，agent 这边什么都没收到。

现在排序一变就叫，把「能不能读」留给醒过来的 agent 判断。叫错了顶多多花一次唤醒（几十毫秒），
漏了就是真的丢消息。

### 三、判变化只认 sortOrder，不认 unread

`unread` 会因为已读回执而变化（自己点开读了，未读 1 → 0）。拿它当判据，读一次就误报一次。

```js
const changed = old === undefined || old.sort !== target.sort;
```

## 唤醒怎么走

DSH 的 Web GUI 用 HMAC 签名的 cookie 认证，secret 明文在 `%DSH_HOME%\.credentials.yaml`。

```js
const cookieName = 'dsh-auth-' + b64url(sha256(authority.replace(/:[0-9]+$/, '')));  // 名字里去端口
const payload = { version: 1, authority: '127.0.0.1:52689', issuedAt, expiresAt };     // 值里带端口
const value = `v1.${b64url(JSON.stringify(payload))}.${b64url(hmacSha256(secret, body))}`;
```

请求体三层壳，缺一层都 404：

```js
{ type: 'client-request', rpcId, method: 'session/prompt',
  payload: { args: { request: { requestId, sessionId, mode: 'queue',
    content: [{ type: 'text', text }], clientTimeZone } } } }
```

路径要带方法名：`POST /api/session/prompt`。`POST /api` 是 404，不是 401。

实测投递 469–603 ms。

**端口每次宿主重启都会变**（见过 62471 / 63248 / 52689 / 51333）。所以：
`--port` 参数 → `DSH_WEB_URL` 环境变量 → `runtime/dsh-port.txt` 缓存 → 扫端口段 → 问 Windows
`Get-NetTCPConnection -State Listen -OwningProcess <DSH pid>`。

**判断候选端口对不对，不能只看 HTTP 200**：DSH 主进程会监听两个端口，一个是 GUI，另一个不是。
唯一可靠的判据是 `--list --json` 的输出里有没有 `sessionId`。

## 多窗口时必须钉会话

同一个 cwd 下开着好几个窗口时，`session/list` 里全是 `title: "(无标题)"`、`cwd` 一模一样。
自动挑「第一个 running 的主会话」必然投错人。

```powershell
node dy-pin.mjs --here     # 在当前窗口里跑，钉住它自己
node dy-pin.mjs --show     # 现在钉的是谁
node dy-pin.mjs --clear
```

钉住的会话不在列表里时会**打印一行警告**再退回自动挑——静默投错人比报错难受得多。

## 收件箱与槽位

`dy-inbox.json` 存 `{pending: [], acked: []}`。
**`--ack` 一定要带 id**：不带参数是「全清」，会把还没汇报的条目一起冲掉。

`dy-slots.json` 存 9 个槽位。`dy-slots --next --id <aweme>` 从 1 到 9 找第一个空的。
满了报 `SLOTS_FULL` 退出码 3。

**槽位命令只给主线用。** 任务书里别把 `dy-slots --done` 交给子代理——
实测三个子代理各跑一次 `--done`，槽位表被清空。

## 体检

```powershell
node status.mjs            # 六层，人看
node status.mjs --brief    # 一行，给定时任务用
node status.mjs --json
```

六层：浏览器（CDP 通不通）→ 标签页（有没有抖音标签）→ 登录态（`Storage.getCookies`，browser 级——
`sessionid` 是 HttpOnly，页面里 `document.cookie` 看不见）→ 钩子（pid + 心跳新鲜度 + 失败率）→
唤醒通路（spawn `dy-wake --list`）→ 收件箱。

## 已知缺口

- 只测过 Windows。`probe-pid.mjs` 依赖 `tasklist.exe`，`dy-boot` 依赖 `schtasks`。
- 抖音「文章」类型的内容读不到（只处理 video / note）。
- 分享的评论 / 直播 / 商品卡片，web 端只渲染占位文本，拿不到 id。
- `dy-hook` 只看一个会话（`--name` 指定）。看多个要改。
