# dji-avata360-mcp

[English](README.en.md)

让 AI Agent 帮你剪 DJI Avata 360 全景视频的 MCP 服务。

Agent 看素材、设计运镜、排时间线，DJI Studio 负责拼接、增稳、色彩还原和导出。成片和你自己在 DJI Studio 里剪的一样，项目也能随时打开接着改。

> 非官方项目，与 DJI（大疆）无关。它会直接读写 DJI Studio 的项目文件，而 DJI 没有公开这个格式，**DJI Studio 更新后可能会失效**。

## 本地剪辑工作台

在 Windows 上双击项目根目录的 [启动工作台.cmd](启动工作台.cmd)，浏览器会打开本地工作台。首次运行需要 uv、FFmpeg 和 FFprobe。也可以在项目根目录运行 `uv run --locked python -m dji360.workbench`。原有 MCP 命令仍使用标准输入输出，可独立运行。

1. **导入素材**。选择 OSV 和同名 LRF、SRT 文件。工作台将它们复制到 `footage/imports/` 后再分析，遇到同名文件会跳过。已有素材可以放到 `footage/` 下并刷新。不要将项目或导出目录放在 E、F 素材盘。
2. **选择剪辑方案**。点击顶栏方案名切换或新建。勾选最多 32 个素材，设置画幅、时长、运镜和转场，然后点「生成粗剪」。点「已选」可切换素材筛选。想保留当前选段时，点「仅更新运镜」。花飞模式在强度达到 50%、转场选自动且时长足够时可以安排一次翻滚。
3. **调整镜头**。拖动片段排序，双击修改出入点。点运镜轨道的菱形可改水平旋转、俯仰、横滚、视场角和畸变。时间尺定位后可添加关键帧。空格播放或暂停，左右键微调播放头，Ctrl+Z 撤销，Ctrl+Shift+Z 重做。
4. **预览和保存**。剪辑改动后先显示单帧，点播放或「生成预览」会渲染 H.264 小样。代理画质、接缝、色彩与增稳效果可能和成片有差别。Ctrl+S 将时间线和设置另存到 `.workbench/projects/`，小样在 `.workbench/previews/`。工作台也会识别 `footage/previews/` 中使用本地素材的剪辑 JSON 和同名 MP4。
5. **导出成片**。在「导出」中下载现有小样，或选择分辨率和帧率后点「用 DJI Studio 导出」。工作台从已有项目复制出独立工程，预检时间线，写入并导出到 Studio 设置的目录。导出期间请保持桌面解锁，避免操作编辑器。遇到恢复编辑等弹窗，请自行处理后重试。

服务只监听本机回环地址，默认端口 8765，如果被占用会依次尝试到 8774。再次启动会复用同一工作区的服务。可加 `--no-browser` 禁用自动打开浏览器，或用 `--port 8800` 指定起始端口。关闭网页后后台任务会继续，在启动窗口按 Ctrl+C 可结束服务。

## 能做什么

直接跟 Agent 说：

> 看一下 `D:\素材\海边` 的素材，剪一条 30 秒的竖版，重点拍灯塔和礁石。先给我看预览，再用 DJI Studio 导出，加上还原 LUT。

Agent 会：

1. 把每段素材展开成带角度网格的全景图，找到灯塔、礁石在哪个方向
2. 设计镜头，渲染小样给你看
3. 在 DJI Studio 里新建项目，写入多段剪辑、运镜关键帧和 D-Log M 还原 LUT
4. 后台操作 DJI Studio 导出，不抢你的鼠标键盘

### 锁定主体

绕着灯塔、礁石、房子这类**不会动的**东西飞的时候，Agent 只要在某一时刻指出它在哪，`track_subject` 就会在画面里自动追踪它，再用飞行数据核对，算出它在整段里的位置，让镜头全程对准它。被遮挡、追丢的时段会标出来，还会给一张核对图。跟 Agent 说“全程锁定灯塔”就行。

不适合拍移动的人和车。无人机悬停不动，或素材里没有 GPS 数据时，镜头只会在你标记的几个位置之间平滑过渡。

### 镜头风格

锁定主体时可以选一种拍法，镜头会根据飞行轨迹自己算角度和视野：

| 风格 | 效果 |
|---|---|
| `center` | 主体一直在画面正中（默认） |
| `flyby` 飞越 | 接近时主体偏向一侧，给飞行方向留出空间；最近点视野自动变宽，飞过后回头看它 |
| `reveal` 揭示 | 开头俯视前方的地面或海面，再抬头转向主体 |
| `orbit` 环绕 | 绕飞时主体稍稍偏离中心，画面更稳 |

还可以加 `bank`，让地平线像 FPV 穿越机一样随转弯倾斜。横版和竖版用不同的转速上限，超出舒适范围时会提示。

### 找精彩片段

`find_moments` 只看飞行数据，就能找出值得剪的段落：贴近主体飞过、绕飞、急转弯、俯冲、拉升、低空高速、平稳长镜头和悬停。每段都给出入点、出点、关键数字和建议的拍法，并画一张俯视航线图。告诉它主体在哪，还能找出飞过和绕飞主体的片段。

### 多段素材自动粗剪

> 从这几条海边的航拍里挑 16 秒，每个镜头约 4 秒。做成竖版，先给我看切点和运镜。

把 `list_footage` 返回的素材路径传给 `suggest_edit`，就能得到一条可继续调整的时间线。

```json
{
  "files": ["D:/素材/海岸.OSV", "D:/素材/日落.OSV"],
  "target_seconds": 16,
  "shot_seconds": 4,
  "aspect": "9:16",
  "transition": "cut"
}
```

一次可选 1–32 个文件，目标时长 1–180 秒，建议单镜头时长 2–20 秒。工具按飞行动作打分，优先选择不同航段和动作，再按输入顺序和原片时间排列。镜头跟随机头方向，竖版转动更慢。若要突出某个主体，先核对预览，再用 `track_subject` 调整对应镜头。

- 将返回的 `clips` 和 `aspect` 直接交给 `preview_timeline` 或 `render_draft`。写入项目时将 `aspect` 传给 `dji_write_timeline` 的 `ratio`。选片本身不会修改项目。
- `selections` 列出每段的时间线起点、动作和原始评分。GPS 缺失或精彩片段用完时，会从未选区间取景并标为 `generic`。素材不足时返回实际可用时长，不循环凑时长。
- `skipped` 说明重复路径、损坏文件或无法使用的素材，`notes` 提示需要检查的镜头。如果没有可用素材，`clips` 为空。

### 自动运镜与花飞

> 保留竖版粗剪的四个镜头和切点。转弯时向弯内倾斜，选一个合适的切点做整圈翻滚。

`auto_camera` 可以接收 `suggest_edit` 返回的 `clips`，也可以只给原片的入点和出点。它在返回的副本中重算运镜关键帧，保留已有的主体跟拍、LUT 和转场。原始文件和 Studio 项目保持不变。

```json
{
  "clips": [{"file": "D:/素材/海岸.OSV", "in": 3.75, "out": 11.75}],
  "aspect": "9:16",
  "style": "freestyle",
  "intensity": 0.85,
  "auto_roll": true
}
```

| 风格 | 运镜 |
|---|---|
| `steady` | 保持水平，平滑跟随机头方向 |
| `fpv` | 根据真实转向倾斜画面，进出弯时平滑回正 |
| `freestyle` | 加大压弯和视野变化，按航段做俯冲拉起、拉升揭示等动作 |

`intensity` 取 0–1。花飞模式下，强度达到 0.5 且开启 `auto_roll` 时，最多自动加一圈翻滚。工具优先选择动作明显、两侧各至少 2.5 秒的空闲切点。单镜头满 5 秒时会在中点拆成两段连续的原片，让翻滚跨过 ±180°。关闭 `auto_roll` 可以只保留倾斜和变焦。

从头选片时，直接给 `suggest_edit` 加上 `"camera_style": "freestyle", "transition": "auto"` 就能一次完成。若指定 `"transition": "roll"`，则每个长度足够的切点都会翻滚。先用 `preview_timeline` 检查 `roll_at` 前后约半秒的画面。

### 镜头转场

相邻两段之间可以加三种只靠镜头运动完成的转场，DJI Studio 照常硬切，看起来却是连贯的：

- `whip` 甩镜：切点前后镜头快速横甩
- `planet` 小行星：前一段俯冲成小行星，后一段从小行星展开
- `roll` 翻滚：前一段翻转到倒置，后一段接着转回水平

### 写入前检查整条时间线

把准备交给 `dji_write_timeline` 的 `clips` 传给 `preview_timeline`，用 `aspect` 指定相同的画幅。它会按剪辑顺序生成一张预览图，包含跟拍、转场和逐段 LUT 设置，附上片段编号、原片时间及镜头角度。无需打开或改写 DJI Studio 项目。

例如，第一段从原片第 10 秒剪到第 14 秒，第二段从另一条原片第 20 秒开始，可以这样检查切点：

```json
{
  "clips": [
    {"file": "D:/素材/A.OSV", "in": 10, "out": 14, "transition": "planet"},
    {"file": "D:/素材/B.OSV", "in": 20, "out": 25}
  ],
  "aspect": "16:9",
  "times": [3.5, 3.967, 4, 4.5]
}
```

`times` 是拼接后的时间线秒数，最多 16 个。第 4 秒取第二段的首帧。不传时自动抽样，8 段以内会取切点两侧，更多片段按中点抽样。DJI Studio 写入时还会按项目帧率取整。

### 检查导出的成片

写入后，把 `dji_write_timeline` 返回的时长和片段数传给 `dji_export`，例如 `"expected_duration": 16, "expected_clips": 4`。工具会在打开项目前和确认导出前核对主视频轨。如果 Studio 处理丢失素材后缩短了时间线，就会停止导出。若在等待时间内完成，还会核对成片时长，失败时返回 `verification_failed`。

等导出结束后，将 MP4 或 MOV 的路径交给 `verify_export`。默认读取视频和音轨信息。要检查解码错误和实际帧数，可启用 `full_decode`。

```json
{
  "file": "D:/导出/海岸.mp4",
  "expected_duration": 16,
  "expected_size": "720x1280",
  "expected_fps": 29.97,
  "full_decode": true
}
```

三项预期值都可省略。尺寸按宽×高填写，时长允许相差一帧，帧率允许相差 0.01 fps。多段剪辑会逐段取整到输出帧，核对小样时优先用 `render_draft` 返回的实际时长。查看 `ok`、`errors` 和 `warnings` 判断结果。构图、接缝和色彩仍需看画面确认。

## 需要什么

- Windows，已装 DJI Studio，**界面语言为简体中文**
- Windows 的中文 OCR（中文版系统自带）
- [uv](https://docs.astral.sh/uv/getting-started/installation/)、[Git](https://git-scm.com/downloads/win)、[ffmpeg](https://www.gyan.dev/ffmpeg/builds/)，都要能在命令行里直接运行
- DJI Studio 里至少有一个带素材的项目，新项目要从它复制

## 安装

```powershell
uv tool install git+https://github.com/Fuzawa-dev/dji-avata360-mcp
```

```powershell
uv tool update-shell
```

重新打开终端，再添加到 Claude Code：

```powershell
claude mcp add --scope user dji-avata360 -- dji-avata360-mcp
```

其他支持 MCP 的客户端，在配置文件里加：

```json
{
  "mcpServers": {
    "dji-avata360": { "command": "dji-avata360-mcp" }
  }
}
```

更新用 `uv tool upgrade dji-avata360-mcp`，卸载用 `uv tool uninstall dji-avata360-mcp`。

## 工具

| 工具 | 作用 |
|---|---|
| `list_footage` | 列出文件夹里的 OSV 素材，损坏的文件会单独标出 |
| `panorama_sheet` | 带角度网格的全景图，用来找拍摄对象 |
| `preview_views` | 预览指定角度的画面 |
| `preview_path` | 预览一段运镜或锁定主体的镜头 |
| `preview_timeline` | 一次预览多段剪辑，核对转场、切点和原片时间 |
| `find_moments` | 从飞行数据里找精彩片段 |
| `suggest_edit` | 从多条素材生成可编辑的粗剪和运镜关键帧 |
| `auto_camera` | 保留选片范围，自动生成平稳跟随、FPV 压弯或花飞运镜 |
| `track_subject` | 指出主体一次，自动追踪它在整段里的位置 |
| `render_draft` | 用 ffmpeg 快速渲染小样 |
| `dji_list_projects` | 列出 DJI Studio 的项目 |
| `dji_read_project` | 读取项目的时间线和关键帧（旧版 DJI Studio 的项目也能读，但不能写） |
| `dji_new_project` | 新建项目 |
| `dji_write_timeline` | 写入时间线：多段剪辑、关键帧、锁定主体、镜头风格、转场、LUT、画幅 |
| `dji_open_project` / `dji_close_project` | 打开、关闭项目 |
| `dji_export` | 导出普通视频或 360° 全景视频 |
| `dji_export_status` | 查看导出进度 |
| `verify_export` | 核对 MP4 或 MOV 的规格，可选完整解码检查 |
| `dji_screenshot` | 截取 DJI Studio 窗口 |

## 使用须知

- **操作期间别把鼠标停在 DJI Studio 窗口上**，否则后台点击可能失效。窗口被挡住或最小化都没关系。
- 设置导出选项时，DJI Studio 的对话框有时只认真实鼠标。这时会借用鼠标指针不到半秒，再放回原位。
- DJI Studio 弹出“软件更新”时，会自动点“稍后提醒我”，不会安装也不会跳过更新。其他弹窗会停下来让你处理。
- `dji_write_timeline` 会**替换项目的主视频轨**。每次写入前会自动备份到 `%LOCALAPPDATA%\dji-avata360-mcp\backups`。
- 每次备份使用独立目录。写入时如果发现项目已被修改、重新打开，或无法确认正在运行的 DJI Studio 打开了哪些项目，会停止写入。可先用 `dry_run=true` 核对时间线。
- 同一服务进程最多缓存 16 张预览用的双鱼眼帧，重复调整角度可以复用。小样渲染会先试用 NVIDIA 硬件编码，不可用时改用软件编码。解码失败或帧数不足时不会替换已有输出。
- 转场只靠镜头运动，切点本身仍是硬切。音乐、字幕和 DJI Studio 自带的转场效果要在 DJI Studio 里加。
- 找精彩片段时的高度是相对起飞点的，不是离地或离海面的高度。
- 预览和小样按素材里的镜头标定数据拼接，D-Log M 用 DJI Studio 自带的还原 LUT，构图和颜色都与成片很接近。离镜头几米内的东西在两个镜头的接缝处可能有重影或断裂，以导出的为准。
- Agent 选的导出设置会被 DJI Studio 记住，成为下次的默认值。

### 恢复备份

在 DJI Studio 里关掉项目，然后用备份里的 `draft.proj` 文件夹整个替换 `%LOCALAPPDATA%\DJI Studio\project\<项目编号>\nova\draft.proj`。

## 测试情况

作者只在一台电脑上测过：Windows 10、DJI Studio 1.0.0.30440 和 1.2.46.36626、4K 屏 250% 缩放、同一架 Avata 360 的素材（普通色彩和 D-Log M，30 和 60 fps）。横版、竖版、360° 全景导出和修改分辨率、帧率都测过。

预览的准确度用 DJI Studio 导出的全景视频量过：在 13 段没有参与镜头校准的素材上，画面方向的偏差中位数是 0.02–0.35°（0.4.0 版是 1.2–2.3°）。

以下情况还没测：

- 其他屏幕缩放、窗口大小和 Windows 版本
- 项目多到首页要滚动才能找到
- 其他 Avata 360 机身的素材（镜头标定从素材里读取，只在一架上验证过）

代码改动可以用自动测试检查，不需要素材和 DJI Studio：

```powershell
uv run pytest
```

设置环境变量 `DJI360_TEST_OSV` 指向一个 OSV 文件，还会多跑几项读取真实素材的检查。

遇到问题欢迎提 [Issue](https://github.com/Fuzawa-dev/dji-avata360-mcp/issues)，附上 DJI Studio 的版本和报错。

## 技术细节

草稿格式、投影公式和界面控制方法见 [docs/INTERNALS.md](docs/INTERNALS.md)（英文）。

## 许可

[MIT](LICENSE)。DJI、Avata 和 DJI Studio 是其各自所有者的商标。
