# asr-post

本地 whisper 转中文口播，英文产品名会听错一大片。这套东西把错字改回来，并且**能算出改对了多少**。

## 为什么难

不是「替换一下就行」。三个坑：

**一、产品名错得离谱但毫无规律。** 同一条视频里：OCD→Obsidian、Person→Python、Gate→Git、Visper→Whisper、FM Pack→FFmpeg、Cloud Code→Claude Code。whisper 不是听成近音词，是按发音重新「创造」了一个词。

**二、词表只能用一条条视频攒。** 我攒了两批（一批从产品名，一批从真实转写稿反推），两批几乎不重叠。指望一份通用词表解决所有视频，不现实。

**三、判分本身容易写错。** 见下面。

## 判分：别用 `\b`

第一版判分用 `\b(Obsidian)\b` 卡边界，结果 `Obsidi` 被当成命中 `Obsidian`——因为 `\b` 在 `i` 和句末之间成立，而正则没要求词尾。

换成 lookaround：

```js
const re = new RegExp(`(?<![A-Za-z0-9_])${escaped}(?![A-Za-z0-9_])`, 'gu');
```

`\b` 在 `Node.js` 这种带点的词上行为更怪：`\bNode\b` 会命中 `Node.js` 里的 `Node`（对），
但 `\bNod\b` 也会命中（错，`Nod` 后面是 `e`，不该成立……实际上 `\b` 认为 `d` 和 `e` 之间没有边界，
但把正则写短了就会误判）。lookaround 明确说「前后不能是字母数字下划线」，没有歧义。

中文按字面匹配（中日韩字符没有词边界概念）。

## 实测数字

一条 314 秒的中文视频，人工标了 17 个期望出现的专有词：

| 处理 | 命中 | 噪点（把正常词改错） |
|---|---|---|
| 原稿 | 41.2%（7/17） | 15 |
| 套 `certain` + `high` | **88.2%（15/17）** | **0** |
| 套全部含 `medium` | 100%（17/17） | 若干 |

`medium` 那档不能默认开：`全线→权限`、`推进→推荐`、`cloud→Claude` 这些规则在别的语境里会误伤
（「全线通车」「推进项目」「cloud 是云」）。

## 用法

```powershell
# 判分自检（16 条，全过才算判分函数是对的）
node asr-bench.mjs --self-test

# 拿词表处理一份转写稿
node asr-bench.mjs --apply transcript.txt --out fixed.txt
node asr-bench.mjs --apply transcript.txt --all     # 连 medium 一起套

# 判分
node asr-bench.mjs --score fixed.txt --expect expect.json

# 两份对比（看词表到底改了什么）
node asr-bench.mjs --diff raw.txt fixed.txt --expect expect.json
```

`expect.json` 就是一串词：

```json
{ "terms": ["Obsidian", "Python", "Git", "Whisper", "FFmpeg"] }
```

## 词表格式

```json
{
  "en": [
    { "from": "OCD", "to": "Obsidian", "confidence": "certain",
      "why": "whisper small 把 Obsidian 听成 OCD，三个音节丢成两个" }
  ],
  "zh": [
    { "from": "支持库", "to": "知识库", "confidence": "high", "why": "…" }
  ],
  "keep": [],
  "unresolved": ["改落了", "医科查询"]
}
```

`confidence` 四档：`certain` / `high`（默认生效）/ `medium`（要 `--all`）/ `low`。
`unresolved` 是听不出原词的，留着当线索，不参与替换。

**替换顺序按 `from` 长度降序**。不然 `Cloud Code` 会被更短的规则拆开，`知识户` 会被更短的东西先吃掉半截。

**首字母大写的规则才做大小写敏感**：小写 `person` 不该改成 `Python`，大写 `Person` 才改。

## asr.py

转写本体。改自 faster-whisper 的常规用法，三个值得说的：

**线程数默认 4，不是「吃满全核」。** 实测同一台机器（16C/32T）：

| 配置 | 单条耗时 | 9 条总墙钟 | 吞吐 |
|---|---|---|---|
| 1 条 × 32 线程 | 65.5s | — | 0.92 条/分 |
| 1 条 × 4 线程 | 26.0s | — | 2.31 条/分 |
| 9 条 × 3 线程 | 63.6s | **72.5s** | **7.45 条/分** |
| 3 条 × 32 线程 | 153.8s | 159.5s | 1.13 条/分 |

`ctranslate2` 默认吃满全核是最差配置。32 线程 × 3 进程 = 96 线程抢 32 核，超线程互相打断，
上下文切换把收益全吃了。并发时给每个进程 3~4 线程，总吞吐差 6.6 倍。

`ASR_THREADS` 环境变量调。

**缓存判据要比 mtime，不能只看文件在不在。** 原来写 `if not os.path.exists(wav)`，
换一条新视频它还在听上一份 wav——转出来的内容完全是另一条视频的。改成
「wav 缺失或比 mp4 旧就重抽」。

**工作目录要能改。** 原来 mp4/wav/输出全硬编码在脚本目录，两条转写同时跑会互相覆盖。
现在 `ASR_WORK` 环境变量指定，模型仍从脚本目录的 `models/` 共享（模型几百 MB，没必要每个进程一份）。

## GPU？

这台机器是 AMD 核显（Radeon 8060S），faster-whisper 走 CUDA（`ctranslate2.get_cuda_device_count()` = 0），
whisper.cpp 的官方 Windows 包里只有 CUDA 和 ARM64 的 OpenCL，没有 x64 Vulkan / ROCm。
要上 GPU 得自己装 cmake + ninja + Vulkan SDK 编 Vulkan 后端，没测。
CPU 用 4 线程已经把 314 秒的视频压到 30 秒以内，够用了。
