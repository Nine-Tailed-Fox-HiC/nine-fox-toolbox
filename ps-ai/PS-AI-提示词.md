<!-- edition-banner-pure -->
# 这是「纯净版」

这个包只做 Photoshop 控制面：**117 个 RPC 方法、88 个 MCP 工具、75 个 CLI 命令**，
覆盖图层 / 选区 / 路径 / 文字 / 通道 / 图层样式 / 面板 / 快捷键 / 变换 / 视图 / 动作。
**不含 AI 模块**（去背 / 放大 / 补图 / 抠图合成在另一个包里）。

| | 本包（纯净版） | 同门的「Ps-AI优化」 |
|---|---|---|
| Photoshop 控制面（8771 / 117 方法 / 88 个 MCP 工具） | 有 | 有 |
| AI 去背 / 放大 / 补图 / 抠图合成 | 没有 | **有** |
| 体积 | **约 2.5 MB** | 约 290 MB |
| 装完要 pip 的包 | **4 个（约 30 MB）** | 8 个（约 300 MB） |
| 端口 | 只有 8771 | 8771 + 8770 |

调用 `ps_ai` / `ps_ai_ctl` 会直接回一句人话告诉你「纯净版没有 AI 模块」，
不会让你对着 WinError 10061 猜。

想加 AI（三种装法，任选）：

```
① 让 Agent 调：plugin.install  {"source": "D:\\下载\\PS-AI优化.zip"}
② PS 菜单：文件 → 脚本 → 装PS-AI插件（弹出选文件框，选 zip 即可）
③ 命令行：双击包里的 装插件.cmd，或 装插件.cmd "D:\下载\PS-AI优化.zip"
```

装完 edition 会从 pure 变成 full，8770 自动起来。想卸载就删掉包根的 `ai` 目录。

---

# PS-AI 控制面 · 对外任务书 v3

> 这份文件是给「要驱动 Photoshop 的 Agent」看的操作手册。
> 每一条都对着后端源码核过（`psagent.py` 行号标在括号里），不是凭印象写的。
> 上一版（v2）有六处入参错误，已按实测全部改掉，改动处标 `【v3 改】`。

---

## 0. 先认清三件事

**三条通道，自动回退，不是一条。**
```
panel（PS 扩展面板，要人工点开一次） → generator（PS 进程内 node 插件，默认） → com（COM，这台机器上多数时候拿不到）
```
当前默认走 **generator**，最终都落 ExtendScript（JSX）。`ps_status` 返回的 `usable` 是最终选中那条。
`panel=False` 只是说面板没开，**不影响其他能力**。要真实界面截图或看 UI 跟着变，才需要人工在 PS 里点开一次「窗口 → 扩展（旧版）→ YG Agent」。

**端口**：8771 = MCP/RPC 主体（117 个 RPC 方法、88 个 MCP 工具、75 个 CLI 命令）；8770 = AI 桥（去背 / 修补 / 超分）；8772 = Generator 插件。

**弹框不关，整条链路堵死。**
PS 弹任何模态框，ExtendScript 就停在那儿。表现不是「报错」，而是 `COM 通道 n 秒无响应` 或直接超时。
所以每一步改完先 `ps_dialog_list`，有框就 `ps_dialog_answer`。

---

## 1. 工具清单里最容易写错的九个入参

> 以下九条是 v2 版本写错的地方，全部按源码与实际调用改过。

### 1.1 `layer.new` 的 kind 只有这些【v3 改】
```
normal | text
curves | levels | brightness | blackwhite | photofilter
channelmixer | vibrance | exposure | invert | posterize | selectivecolor
```
- 后十一种是**真·可回溯调整层**（`psagent.py:1410-1412` 白名单，`:1195-1208` 用 ActionManager 建）
- **没有** `solidfill` / `gradient` / `pattern` / `huesat`。前三个是「填充层」不是调整层；`huesat` 会直接抛错（`:1413-1417`）
- 要纯色/渐变填充：`layer.new kind=normal` 建普通层，再用 `selection.paint` 填色
- 要色相/饱和度：用 `vibrance` 或 `selectivecolor` 建调整层，或 `layer.hueSat` 对像素层做破坏性调整

**⚠️ `kind=text` 必须给 `size` 且必须大于 0。**
实测 `textItem.size = UnitValue(0,'px')`（或任何 ≤ 0 的值）会让 PS 主线程卡死 180 秒以上，之后 `jsx.eval` 也不再应答，只能重启 PS。合法区…3 大号文字"}`
**长度上限实测 60 字符**，超了报错。

### 1.14 `selection.store`（`psagent.py:1927`）—— 现在是好的
```
{"name": "yg-sel-xyz"}        不给也行，自动起名 yg-sel-<时间戳>
```
三种情况都能用：没有同名通道 → 自动建；有同名 → 复用（返回 `reused=True`）；没选区 → 报 `-32602` + 人话提示。
返回 `SELSTORE_OK|<通道名>|created 或 reused|<宽x高>|ch=N`。

### 1.15 `shortcut.list` 的数字【v3 改】
```
104 条命令 / 99 条有 id / 103 条带快捷键
```
`75` 是 **CLI 的 command_count**，不是快捷键数量。别混。
`shortcut.send` 只认 `id`（数字）或 `command`（名字），且 **PS 必须在前台**，否则键发出去没人收，还不报错。

---

## 2. 已判定做不到的（入口直接拒，别绕着试）

| 能力 | 现状 | 替代路径 |
|---|---|---|
| `layer.mask` 加/删蒙版 | DOM 七个属性全 undefined；AM 一律 -25920/-1715 | Alpha 通道链：`channel.op add → store → load → fill → remove` |
| `layer.style` **加效果** | `layerStyle` 只读不写 | 人工在 PS 里加，或用 `layer.style` 的「导出/清除」两半个 |
| `convertToShape` 文字转形状 | DOM undefined；`CnvS` 执行后 kind 仍 TEXT | `path.build` 画路径 / `layer.rasterize` 转像素层 |
| `text.range` 改部分文字 | `textRange` / `characters` 全 undefined | 整层改（`layer.set` 的 `contents`） |
| `edit.fade` 渐隐 | 调了会堵引擎 | 不做，用图层不透明度代替 |
| `layer.transform` / `skew` / `flip` | 三个 DOM 函数 undefined | `layer.trnf` 的 scale/rotate/translate |
| `text.format` 的 `justification` | 写不进 | 不设，用默认对齐 |
| `view.zoom` 的 AM 事件通道 | 事件不触发 | `view.zoom` 走快捷键，可用 |
| `doc.trim` | 不可用 | `doc.crop` 手算边界 |
| `selection.get` 在 `selection.set` 之后 | 两次读回不一致 | 改完重新 `selection.get` 一次再判 |

---

## 3. 铁律（都是踩出来的）

**① 弹框必须关。** 见第 0 节。

**② PS 不在前台时，快捷键 100% 失效，而且不报错。**
`shortcut.send` / `view.zoom` / `view.fit` / `view.rulers` / `layer.menu` 全走 `keybd_event`。PS 在后台时键发出去没人收，方法返回 `ok:true` 但什么都没发生。
先 `ps_window_activate`（`explicit:true`）再发键。

**③ `doc.new` 报失败，先回读文档数。**
这个构建的 `app.documents.add` 偶发抛 `IOError`「发生了常规 Photoshop 错误」，**但文档其实建出来了**。
`doc.new` 已经带兜底：失败时回读 `app.documents.length`，数变了就当成功，返回里带 `note` 说明。

**④ 一次只改一件事，改完立刻回读。**
每次写操作都返回 `out`，里面是 `OK|实际值`。只信这个回读，不要凭「应该成功了」往下走。
写操作返回 `ok:false` 时带 `requested` / `actual`，看这两个字段判断是参数没生效还是根本没进去。

**⑤ 不要连发快捷键。** PS 处理不过来会丢键。每次之间留 300ms 以上，或者干脆用非快捷键的方法。

**⑥ `ps_edit_fade` 不要调。** 它会把 ExtendScript 堵死。

**⑦ `doc.resize` 的 `resolution` 不要给 0 或负数。** 会按「物理尺寸不变」重算像素，小文档能瞬间变成几万像素见方，吃光内存把机器拖死（这台机器上真发生过一次整机假死重启）。

---

## 4. 报错对照表

| 报错原文 | 真实原因 | 怎么办 |
|---|---|---|
| `没有打开的文档。先 doc.new 建一个` | 文档数 0 | `doc.new`，或 `doc.open` |
| `COM 通道 n 秒无响应：这台机器上 COM 是机会通道，多数时候拿不到` | Generator 探活失败后退到 COM，COM 拿不到 | 先 `ps_status` 看 `usable`；不是 `generator` 就重启 8771 |
| `-25920` / `-1715` | ActionManager 不接受这套参数 | 这条能力就是做不到，看第 2 节的替代路径 |
| `no-document` / `no-selection` / `no-layer` / `no-channel` | 前置条件不满足 | 按名字回读一遍再操作 |
| `选区操作失败` 但没细节 | 通道错误被吞了 | 看返回里的 `via` / `rc` / `err` 三个字段 |
| `文字样式失败` | 目标不是文字层，或层不存在 | `layer.list` 确认 `kind` 是 `LayerKind.TEXT` |
| `发生了常规 Photoshop 错误。该功能可能无法在这个版本的 Photoshop 中使用` | 这个 PS 构建不支持该 DOM 属性 | 看第 2 节 |

---

## 5. 四条最常用的链条

**改图导出**
```
ps_open(path) → ps_doc_thumb() 看现状 → ps_layer_list()
→ ps_layer_adjust / ps_layer_hue_sat / ps_selection_*
→ ps_export_png(out)
```

**从零做图**
```
ps_doc_new({width, height, resolution, name, fill})
→ ps_layer_new({kind:"normal", name:"底"})
→ ps_selection_set({mode:"replace", bounds:[x1,y1,x2,y2]})
→ ps_selection_paint({mode:"fill", color:"FF6600"})
→ ps_selection_set({mode:"none"})
→ ps_layer_new({kind:"text", name:"标题", text:"…", size:72, x:60, y:90, color:"FFFFFF"})
→ ps_export_png(out)
```

**做软遮罩（蒙版做不到，用 Alpha 通道）**
```
ps_channel_op({op:"add", name:"MASK"})
ps_selection_set({mode:"replace", bounds:[…]})
ps_channel_op({op:"store", name:"MASK"})
ps_channel_op({op:"load", name:"MASK"})
ps_selection_paint({mode:"fill", color:"000000", opacity:60})
ps_channel_op({op:"remove", name:"MASK"})   ← 用完删掉
```

**AI 去背**
```
ps_ai({op:"remove_bg", path:"…png", as_json:true})
  → {"ok":true,"file":"…bg_xxx.png","ms":608,"size":[800,600]}
ps_image_put({path:"…bg_xxx.png"})   把结果贴回 PS 当前层
```

---

## 6. 干活的方式

- 每批操作前先 `ps_status` + `ps_doc_list` + `ps_layer_list`，摸清现状比猜快
- 长任务分步做，每步之间看一眼 `ps_dialog_list`
- 失败先看 `ok` / `reason` / `err` / `via` 四个字段，不要重试同一个调用超过两次
- 要截图就 `ps_window_capture`，要文档内容就 `ps_doc_thumb` / `ps_layer_thumb`
- 需要 PS 真的显示某个状态时，`ps_window_activate` 之后等 1 秒以上再截图

---

## 7. 这个包是什么

`Adobe Python Shop 2027 PS-AI V91.2`，一个让外部 Agent（豆包、Claude、Cursor 等）通过 MCP 协议驱动本机 Photoshop 的桥。

```
install.cmd     解压后双击，探测 PS 与 Python，写 config.json，注册计划任务
start.cmd       启动 8771（psagent）与 8770（AI 桥）
tools\install-mcp.ps1 -Client doubao    把 MCP 配置写进豆包
config.json     每台机器自己生成：ps_exe / python / python_ai / data_dir / 两个端口
```

换台电脑怎么用：解压 → `install.cmd`（要管理员，会弹 UAC 点「是」）→ `start.cmd` → 让豆包接 MCP。
