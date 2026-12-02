# Photoshop 接口全景 + JSX 配方库

> 目的：把「有哪些接口」和「每件事该怎么写」一次讲清。
> 找不到某个专用方法时，**99% 的情况是：用 `jsx.eval` 写 ExtendScript 就能做**，这一份就是配方表。

---

## 一、三个服务的全部端点（实测核对过）

### 1. 控制面 8771 —— 19 个方法（`POST /rpc`）

| # | 方法 | 参数 | 干什么 |
|---|---|---|---|
| 1 | `ping` | — | 探活，返回 `channels{panel,com_last_ok,com_age_s,usable,why}` + `can_exec_jsx` |
| 2 | `ps.exec` | `{jsx, timeout}` | 走 CEP 面板执行（最快 ~150ms，面板必须在线） |
| 3 | `panel.state` | — | 面板是否在线 `{alive, seen, queued}` |
| 4 | `app.launch` | — | 拉起 PS（最小化） |
| 5 | `app.quit` | — | **本版本不存在**，调用会报 `app.quit 不是函数` |
| 6 | `sys.exec` | `{cmd, timeout}` | 跑系统命令（继承 agent 权限） |
| 7 | `shell.exec` | `{cmd, timeout}` | 同上，受限权限 |
| 8 | `reg.fix` | — | 修 COM 注册（PS 重启后失效时） |
| 9 | `app.info` | `{live:true}` | PS 信息（语言/打开数）；不传 live 只读 exe 版本 |
| 10 | `doc.list` | — | 文档列表 |
| 11 | `doc.get` | `{name?}` | 文档全貌 + 图层数组 |
| 12 | `layer.list` | `{name?}` | 图层扁平表 |
| 13 | `jsx.eval` | `{source, timeout}` | **万能**：跑任意 ExtendScript |
| 14 | `doc.thumb` | `{max}` | 文档缩略图 base64（字段 `png_b64`） |
| 15 | `layer.thumb` | `{index, max}` | 单层缩略图 |
| 16 | `selection.get` | `{max}` | 选区掩膜 base64 |
| 17 | `image.put` | `{path}` | 图片作为新图层贴入（成功回 `YGPUT`） |
| 18 | `doc.export` | `{path, format}` 或 `{b64:true, max}` | 导出文件 / 或直接回 base64 |
| 19 | `ai.call` | `{op, path, mask?, return_b64?}` | 去背/超分/修补 |

**GET 路由**（不走 /rpc）：`/ping`、`/health`、`/panel/pull`、`/panel/reply`、`/panel/hello`

### 2. AI 桥 8770 —— 4 个端点

| 端点 | 方法 | body | 说明 |
|---|---|---|---|
| `/health` | GET | — | 返回 `onnxruntime`、`providers`、三个模型就绪状态 |
| `/remove_bg` | POST | `{path}` | RMBG-1.4 去背，~1 秒，回 `{file, ms, size}` |
| `/upscale` | POST | `{path, scale?}` | Swin2SR 4 倍超分，~100 秒 |
| `/inpaint` | POST | `{path, mask}` | LaMa 修补，~5 秒 |

### 3. MCP 服务 —— 14 个工具（stdio）

```
ps_status        → ping + app.info
ps_app_info      → app.info
ps_doc_list      → doc.list
ps_doc_get       → doc.get
ps_jsx_eval      → jsx.eval
ps_ai            → ai.call
ps_open          → jsx.eval（内部 JSX_OPEN：app.open）
ps_save_png      → jsx.eval（内部 JSX_SAVE：saveAs PNG）
ps_export_png    → jsx.eval（内部 JSX_FLAT：拍平 + 导出）
ps_doc_thumb     → doc.thumb
ps_layer_thumb   → layer.thumb
ps_selection_get → selection.get
ps_image_put     → image.put
ps_export_b64    → doc.export {b64:true}
```

启动命令：
```powershell
$env:PYTHONIOENCODING='utf-8'
& 'S:\yg-apps\PS-YG\包体\venv\Scripts\python.exe' -X utf8 'A:\工作区\photoshop\dist\PS-九尾\mcp\ps_mcp_server.py'
```

### 4. CLI

```powershell
Push-Location 'A:\工作区\photoshop\dist\PS-九尾\mcp'
& 'S:\yg-apps\PS-YG\包体\venv\Scripts\python.exe' pscli.py status
& 'S:\yg-apps\PS-YG\包体\venv\Scripts\python.exe' pscli.py doc list
& 'S:\yg-apps\PS-YG\包体\venv\Scripts\python.exe' pscli.py jsx "app.version"
```

> 必须先 `Push-Location` 到 mcp 目录，否则中文路径在子进程里会变 GBK 报 `can't open file`。

### 5. 现成脚本（`A:\工作区\photoshop\dist\PS-九尾\tools\`）

| 脚本 | 用途 |
|---|---|
| `selftest.ps1` | 五项自检（3 秒） |
| `doctor.ps1` | 完整体检（PS/通道/桥/磁盘） |
| `verify_five.py` | 五件事验收（建文档/改图层/缩略图/导出/AI） |
| `verify_channels.py` | 三通道验收（HTTP/MCP/CLI） |
| `demo_offline.py` | 不依赖 PS 的离线演示（去背+超分） |
| `doubao_task_2.py` | 完整业务示例：人像 → 1 寸证件照 |
| `face_align.py` | 人脸方向矫正 + 证件照裁剪（YuNet） |
| `ps-env-apply.cmd` | 重启 PS（最小化，20 秒） |
| `restart-agent.cmd` | 重启控制面 |
| `quiet-ps.ps1` | 把 PS 最小化（不抢前台） |
| `killall.ps1` / `.cmd` | 全停 |
| `cep-check.ps1` | 只读预检面板 |

### 6. 目录约定

```
A:\工作区\photoshop\WORKSPACE\         ← 你的输出都放这里
A:\工作区\photoshop\dist\PS-九尾\ai\out\ ← AI 去背/超分产物
A:\工作区\photoshop\dist\PS-九尾\logs\   ← 报告
S:\yg-apps\Photoshop2026\              ← PS 本体
S:\yg-apps\PS-YG\包体\venv\                ← Python 环境
S:\yg-apps\models\                     ← ONNX 模型
S:\PS-Scratch\                         ← PS 暂存（TEMP 已指过来）
```

---

## 二、JSX 配方库（找不到专用接口时，从这里抄）

> 统一用这个外壳发送：
> ```powershell
> $jsx = @" ...JSX... "@
> $b=[Text.Encoding]::UTF8.GetBytes((@{method='jsx.eval';params=@{source=$jsx}}|ConvertTo-Json -Compress -Depth 8))
> Invoke-RestMethod 'http://127.0.0.1:8771/rpc' -Method Post -Body $b -ContentType 'application/json; charset=utf-8' -TimeoutSec 120
> ```

### A. 文件与文档

**打开图片**
```javascript
var f = new File('A:/工作区/photoshop/WORKSPACE/in.jpg');
var d = app.open(f);
'OPEN_OK ' + d.name + ' ' + d.width + 'x' + d.height;
```

**另存为 PNG（含透明度）**
```javascript
var o = new PNGSaveOptions(); o.compression = 6;
app.activeDocument.saveAs(new File('A:/.../out.png'), o, true, Extension.LOWERCASE);
'PNG_OK';
```

**另存为 JPG（质量 10）**
```javascript
var o = new JPEGSaveOptions(); o.quality = 10;
app.activeDocument.saveAs(new File('A:/.../out.jpg'), o, true);
'JPG_OK';
```

**另存为 PSD**
```javascript
app.activeDocument.saveAs(new File('A:/.../out.psd'), new PhotoshopSaveOptions(), true);
```

**另存为 WEBP**（需要 PS 支持；不支持就报错）
```javascript
var o = new ExportOptionsSaveForWeb();
o.format = SaveDocumentType.WEBP; o.quality = 80;
app.activeDocument.exportDocument(new File('A:/.../out.webp'), ExportType.SAVEFORWEB, o);
```

**关闭文档（不保存）**
```javascript
app.activeDocument.close(SaveOptions.DONOTSAVECHANGES);
'CLOSED';
```

**关闭全部**
```javascript
var n = 0;
while (app.documents.length > 0) { app.documents[0].close(SaveOptions.DONOTSAVECHANGES); n++; }
'CLOSED_ALL ' + n;
```

### B. 尺寸与变换

**改图像尺寸（重采样）**
```javascript
app.activeDocument.resizeImage(UnitValue(1080,'px'), UnitValue(1080,'px'), 72, ResampleMethod.BICUBICSHARPER);
'done ' + app.activeDocument.width + 'x' + app.activeDocument.height;
```

**只改画布大小（不重采样）**
```javascript
app.activeDocument.resizeCanvas(UnitValue(1080,'px'), UnitValue(1080,'px'), AnchorPosition.MIDDLECENTER);
```

**裁剪到选区**
```javascript
app.activeDocument.crop(app.activeDocument.selection.bounds);
```

**旋转 90 度**
```javascript
app.activeDocument.rotateCanvas(90);
```

**水平翻转**
```javascript
app.activeDocument.flipCanvas(Direction.HORIZONTAL);
```

### C. 图层

**新建空图层**
```javascript
var l = app.activeDocument.artLayers.add();
l.name = '我的图层';
```

**复制图层**
```javascript
app.activeDocument.activeLayer.duplicate();
```

**删除当前图层**
```javascript
app.activeDocument.activeLayer.remove();
```

**合并所有（拍平）**
```javascript
app.activeDocument.flatten();
```

**合并可见图层**
```javascript
app.activeDocument.mergeVisibleLayers();
```

**改混合模式 + 透明度**
```javascript
var l = app.activeDocument.activeLayer;
l.blendMode = BlendMode.MULTIPLY;
l.opacity = 70;
```

**按名字找图层并操作**
```javascript
var d = app.activeDocument, hit = [];
for (var i = 0; i < d.layers.length; i++) {
  if (d.layers[i].name === '标题') { d.activeLayer = d.layers[i]; hit.push(i); }
}
'FOUND ' + hit.join(',');
```

**移动图层到最上层**
```javascript
app.activeDocument.activeLayer.move(app.activeDocument.layers[0], ElementPlacement.PLACEBEFORE);
```

**图层组**
```javascript
var g = app.activeDocument.layerSets.add(); g.name = '组1';
app.activeDocument.activeLayer.move(g, ElementPlacement.INSIDE);
```

### D. 文字

**新建文字层（中文）**
```javascript
var d = app.activeDocument;
var t = d.artLayers.add(); t.kind = LayerKind.TEXT;
t.textItem.contents = '豆包出品';
t.textItem.font = 'AdobeHeitiStd-Regular';
t.textItem.size = UnitValue(72,'px');
t.textItem.position = [UnitValue(80,'px'), UnitValue(200,'px')];
var c = new SolidColor(); c.rgb.hexValue = '1450DC'; t.textItem.color = c;
t.textItem.justification = Justification.CENTER;
'TXT_OK';
```

**改已有文字层的内容**
```javascript
var d = app.activeDocument, n = 0;
for (var i = 0; i < d.layers.length; i++) {
  var l = d.layers[i];
  if (l.kind === LayerKind.TEXT) { l.textItem.contents = '新内容'; n++; }
}
'CHANGED ' + n;
```

**读所有文字层内容**
```javascript
var d = app.activeDocument, out = [];
for (var i = 0; i < d.layers.length; i++) {
  var l = d.layers[i];
  if (l.kind === LayerKind.TEXT) out.push(l.name + '=' + l.textItem.contents);
}
out.join('|') || 'NO_TEXT_LAYER';
```

**文字描边 / 加粗**（走 ActionDescriptor）
```javascript
var d = app.activeDocument;
d.activeLayer = d.layers[0];
var idsetd = charIDToTypeID('setd'), desc = new ActionDescriptor();
desc.putReference(charIDToTypeID('null'), new ActionReference().putEnumerated(charIDToTypeID('Lyr '), charIDToTypeID('Ordn'), charIDToTypeID('Trgt')));
var d2 = new ActionDescriptor();
d2.putBoolean(stringIDToTypeID('fontSyntheticBold'), true);
desc.putObject(charIDToTypeID('T   '), charIDToTypeID('TxLr'), d2);
executeAction(idsetd, desc, DialogModes.NO);
```

### E. 选区与填充

**全选**
```javascript
app.activeDocument.selection.selectAll();
```

**矩形选区**
```javascript
var r = [[100,100],[500,100],[500,400],[100,400]];
app.activeDocument.selection.select(r);
```

**反选**
```javascript
app.activeDocument.selection.invert();
```

**取消选区**
```javascript
app.activeDocument.selection.deselect();
```

**填充前景色**
```javascript
app.activeDocument.selection.fill(app.foregroundColor, ColorBlendMode.NORMAL, 100, false);
```

**填充指定色**
```javascript
var c = new SolidColor(); c.rgb.hexValue = 'FF8A3D';
app.activeDocument.selection.fill(c);
```

**羽化**
```javascript
app.activeDocument.selection.feather(20);
```

### F. 图像调整

**亮度/对比度**
```javascript
app.activeDocument.adjustBrightnessContrast(10, 5);
```

**色相/饱和度**
```javascript
app.activeDocument.adjustHueSaturation(0, 20, 0);
```

**去色**
```javascript
app.activeDocument.desaturate();
```

**自动色阶**
```javascript
app.activeDocument.autoLevels();
```

**曲线**
```javascript
app.activeDocument.adjustCurves([[0,0],[128,140],[255,255]]);
```

**匹配尺寸后贴图**（把 A 图缩到 B 图大小）
```javascript
var src = app.open(new File('A:/.../素材.png'));
src.resizeImage(app.activeDocument.width, app.activeDocument.height);
```

### G. 滤镜

**高斯模糊**
```javascript
app.activeDocument.activeLayer.applyGaussianBlur(8);
```

**锐化**
```javascript
app.activeDocument.activeLayer.applySharpen();
```

**USM 锐化**
```javascript
app.activeDocument.activeLayer.applyUnSharpMask(80, 1.0, 2);
```

**杂色**
```javascript
app.activeDocument.activeLayer.applyAddNoise(5, NoiseDistribution.GAUSSIAN, true);
```

### H. 批量处理

**遍历文件夹批量导出 PNG**
```javascript
var dir = new Folder('A:/工作区/photoshop/WORKSPACE/in');
var files = dir.getFiles('*.jpg'), out = [];
for (var i = 0; i < files.length; i++) {
  var d = app.open(files[i]);
  d.resizeImage(UnitValue(1080,'px'), null, 72, ResampleMethod.BICUBICSHARPER);
  var o = new PNGSaveOptions();
  var t = new File('A:/工作区/photoshop/WORKSPACE/out/' + d.name.replace(/\.[^.]+$/, '') + '.png');
  d.saveAs(t, o, true, Extension.LOWERCASE);
  d.close(SaveOptions.DONOTSAVECHANGES);
  out.push(t.name);
}
'BATCH ' + out.length + ' ' + out.join(',');
```

### I. 读信息

**读当前文档所有属性**
```javascript
var d = app.activeDocument;
[d.name, d.width, d.height, d.resolution, d.mode, d.bitsPerChannel, d.layers.length].join('|');
```

**读某像素颜色**（在 1x1 选区上取样）
```javascript
var d = app.activeDocument;
d.selection.select([[0,0],[1,0],[1,1],[0,1]]);
var c = d.selection.sampleColors ? 'n/a' : 'n/a';
'skip';
```

**读图层边界**
```javascript
var d = app.activeDocument, out = [];
for (var i = 0; i < d.layers.length; i++) {
  var b = d.layers[i].bounds;  // [left, top, right, bottom]（UnitValue 对象）
  out.push(d.layers[i].name + ':' + String(b[0]) + ',' + String(b[1]));
}
out.join('|');
```

---

## 三、常见「以为没有接口」的误解（重点）

| 豆包可能以为做不到 | 实际怎么做 |
|---|---|
| 打开一张图片 | `jsx.eval` → `app.open(new File('A:/.../x.jpg'))`，或 MCP `ps_open` |
| 保存成 JPG / WEBP / PSD | `jsx.eval` → `saveAs` + 对应 SaveOptions（见配方 A） |
| 裁剪到指定尺寸 | `resizeCanvas` 或 `crop`（配方 B） |
| 删除图层 / 重命名 / 调顺序 | `jsx.eval` 操作 `layers[]`（配方 C） |
| 读文字层里的字 | `jsx.eval` 遍历 `textItem.contents`（配方 D） |
| 调整亮度/对比度/色相 | `adjustBrightnessContrast` / `adjustHueSaturation`（配方 F） |
| 加高斯模糊/锐化 | `applyGaussianBlur` / `applyUnSharpMask`（配方 G） |
| 批量处理一个文件夹 | `Folder.getFiles()` 循环（配方 H） |
| 拿导出图的 base64 直接给人看 | `doc.export {"b64":true,"max":800}` |
| 读选区范围 | `doc.get` 里的 `selBounds` |
| 把 PS 里的画面截给我看 | `doc.thumb {"max":480}` → `png_b64` 解码存文件 |
| 关掉 PS | 发 `WM_CLOSE`；`app.quit` 在这版不存在 |
| 退出前保存工作区（面板下次自动回来） | 用 `WM_CLOSE` 优雅退出，别 `taskkill /F` |

---

## 四、三条最容易踩的坑

**一、`jsx.eval` 的 `out` 有时带 `----- ExtendScript 返回 -----` 前缀。**
判结果用 `-match` / `includes`，别用 `startswith`。

**二、中文必须走 UTF-8 字节。**
`-Body '{"..."}'` 会按 ASCII 发，中文全变 `?`。

**三、路径用正斜杠。**
`doc.export` 和 `image.put` 传 `A:/...`，不要 `A:\...`。ExtendScript 的 `File()` 两种都吃，但 JSON 里反斜杠要转义，容易出错。

---

## 五、能力上限（别承诺做不到的）

**做不到**：
- 生成式填充（Firefly）—— 要 Adobe 账号 + 联网
- Camera Raw 的 AI 降噪 / 超分辨率（那是另一个组件）
- 视频、3D、动画时间轴的高级功能
- 任何需要 Creative Cloud 登录的功能（hosts 已被我们屏蔽，防它联网校验）

**慢**：
- 首次导出 3 分钟（PS 冷启动初始化），之后 1 秒
- 超分 100 秒（1024 → 4096）
- 新建文档 3 秒（首次）

**受限**：
- `doc.thumb` 返回的 base64 有大小上限，`max` 别超过 800
- `jsx.eval` 单次执行别超过 180 秒，长任务拆成多段
