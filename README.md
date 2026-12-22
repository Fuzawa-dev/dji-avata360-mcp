# dji-avata360-mcp

[English](README.en.md)

让 AI Agent 帮你剪 DJI Avata 360 全景视频的 MCP 服务。

Agent 看素材、设计运镜、排时间线，DJI Studio 负责拼接、增稳、色彩还原和导出。成片和你自己在 DJI Studio 里剪的一样，项目也能随时打开接着改。

> 非官方项目，与 DJI（大疆）无关。它会直接读写 DJI Studio 的项目文件，而 DJI 没有公开这个格式，**DJI Studio 更新后可能会失效**。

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

### 镜头转场

相邻两段之间可以加三种只靠镜头运动完成的转场，DJI Studio 照常硬切，看起来却是连贯的：

- `whip` 甩镜：切点前后镜头快速横甩
- `planet` 小行星：前一段俯冲成小行星，后一段从小行星展开
- `roll` 翻滚：前一段翻转到倒置，后一段接着转回水平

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
| `find_moments` | 从飞行数据里找精彩片段 |
| `track_subject` | 指出主体一次，自动追踪它在整段里的位置 |
| `render_draft` | 用 ffmpeg 快速渲染小样 |
| `dji_list_projects` | 列出 DJI Studio 的项目 |
| `dji_read_project` | 读取项目的时间线和关键帧（旧版 DJI Studio 的项目也能读，但不能写） |
| `dji_new_project` | 新建项目 |
| `dji_write_timeline` | 写入时间线：多段剪辑、关键帧、锁定主体、镜头风格、转场、LUT、画幅 |
| `dji_open_project` / `dji_close_project` | 打开、关闭项目 |
| `dji_export` | 导出普通视频或 360° 全景视频 |
| `dji_export_status` | 查看导出进度 |
| `dji_screenshot` | 截取 DJI Studio 窗口 |

## 使用须知

- **操作期间别把鼠标停在 DJI Studio 窗口上**，否则后台点击可能失效。窗口被挡住或最小化都没关系。
- 设置导出选项时，DJI Studio 的对话框有时只认真实鼠标。这时会借用鼠标指针不到半秒，再放回原位。
- DJI Studio 弹出“软件更新”时，会自动点“稍后提醒我”，不会安装也不会跳过更新。其他弹窗会停下来让你处理。
- `dji_write_timeline` 会**替换项目的主视频轨**。每次写入前会自动备份到 `%LOCALAPPDATA%\dji-avata360-mcp\backups`。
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
