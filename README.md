# Cage Live Translator（实时双语翻译插件）

面向 [Claude-Cage](https://github.com/Lee-xeo/Claude-Cage) 的**基于会话日志的 Markdown 实时双语阅读插件**。

如果你希望在 Claude Desktop（Work / Code 模式）中全程使用英文界面与英文工作流，同时又能以接近原生的排版实时阅读中文译文，这个项目提供了一整套开箱即用的本地解决方案，并附带推荐的 `CLAUDE.md` 语言规则模板与 Linux / macOS / Windows 输入端翻译搭配指南。

[English README](README.en.md) · [AGENTS.md / Skills / MCP 接入指南](docs/sync-agents-skills-mcp.md) · [CLAUDE.md 英文工作流模板](docs/claude-md-template.md) · [多系统输入翻译建议](docs/input-translation-guide.md) · [上架官方插件市场指南](docs/marketplace-submission.md)

---

## 为什么要做这个项目

使用英文开发工具时，长篇英文回复中的错误原因、参数和操作步骤往往需要反复对照。双语浮窗把原文和翻译放在一起，保留代码与常用 Markdown 格式。

但真正在日常高强度开发里全程读英文长文、写英文需求，手动反复复制粘贴翻译非常打断心流；而使用屏幕 OCR 翻译工具又容易遇到窗口遮挡、排版错乱、代码块被误翻和内存占用过高等问题。

因此本项目将「中英双语翻译」完全剥离到本机外围：
- **输入端**交给本机输入法实时中译英；
- **输出端**由本插件直读本地会话记录，在侧边毛玻璃浮窗里 按 Markdown 结构展示中文译文；
- **Claude 会话内部**始终保持干净自然的英文交互，且插件工具完全对模型隐藏，互不干扰。

---

## 核心特性

- **直读本地会话记录**：不截屏、不依赖屏幕 OCR、不怕窗口遮挡，通过单条常驻流式监听直接读取活跃会话 `.jsonl` 增量内容。
- **Markdown 结构与排版**：
  - 逐行剥离并回填 Markdown 结构（多级标题、有序列表原始编号 `3./4./5.`、无序圆点、任务清单、引用块、项首加粗），避免小模型破坏列表序号与排版；
  - 围栏代码块原样保留并附带语言标签与一键复制；行内代码、URL 与相对文件路径链接（如 `[CallbackSender](src/.../CallbackSender.java)`）在译前替换为标记，校验通过后恢复。链接只展示文本与目标；
  - Markdown 表格逐单元格翻译，支持转义竖线与行内代码；
  - 沿用 Claude Desktop 暖炭灰深色 / 暖纸白浅色主题、字号、行高与呼吸间距。
- **会话内容与历史回读**：
  - 区分同一回复的多个正文块和阶段播报，切换会话时优先恢复快照，顶部可按需加载更早消息；
  - 「队列」默认开启，可独立切换。「工具」默认关闭，收尾总结、提问与选项默认显示在本轮正文之后；
  - 正文回复、思考过程（可折叠卡片）、工具调用链与执行结果预览；
  - 专门适配 Claude Desktop 底部 `wrap_up` 交互卡片（总结、提问与 `A / B / C` 选项及「推荐」标签）、`AskUserQuestion` 与 `TodoWrite`；
  - 支持识别并翻译会话图片中的英文文字（本机离线 Tesseract OCR，默认关闭，按需开启）。
- **三种流式翻译协议自由切换**：
  - `local`：本机离线 OpenAI 兼容服务（默认 `http://127.0.0.1:18765`，推荐配合腾讯混元 `Hy-MT2-1.8B` + Vulkan/GPU 加速，速度取决于硬件与文本长度）；
  - `openai`：任意 OpenAI 兼容 API（如 DeepSeek、GPT、SiliconFlow 等，支持 3 线程并发流式翻译）；
  - `anthropic`：Anthropic Messages 协议（`x-api-key` + SSE `content_block_delta` 流式翻译）。
- **原生浮窗体验与零干扰隔离**：
  - 使用 Cage 0.2.1+ 原生 `presentation: "floating"` 可拖动毛玻璃浮窗，支持右边缘 / 底边缘 / 右下角三向自由拖拽缩放；
  - 所有工具声明 `_meta.ui.visibility: ["app"]`，**对 Claude 完全不可见**，不占用对话上下文，不触发工具审批弹窗；
  - 纯 Python 3 标准库实现，零第三方 pip 依赖。

---

## 目录结构

```text
cage-live-translator/
├── plugins/live-translator/        # 插件本体（符合 Lee-xeo/cage-plugins 市场规范）
│   ├── plugin.json                 # 清单与设置项定义
│   ├── i18n.json                   # 覆盖全部 15 种 Cage 界面语言
│   ├── icon.svg                    # 侧栏图标
│   ├── server.py                   # 纯标准库 MCP 后端 + 常驻流式监听 + 三协议流式翻译
│   └── view/                       # 沙箱浮窗前端（HTML / CSS / JS）
├── docs/
│   ├── sync-agents-skills-mcp.md   # 宿主机 AGENTS.md、Skills 与 MCP 统一接入 Cage 指南
│   ├── claude-md-template.md       # 英文对话 + 中文 Git 提交的 CLAUDE.md 规则模板
│   ├── input-translation-guide.md  # Linux / macOS / Windows 中文输入转英文推荐方案
│   └── marketplace-submission.md   # 上架 Lee-xeo/cage-plugins 插件市场的完整步骤清单
├── scripts/
│   ├── cage-sync/                  # 宿主机 AGENTS.md 与 Skills 单向同步工具（含备份/防冲突/回滚）
│   ├── install-local.sh            # 一键安装到本机 ~/.claude-cage/plugins/live-translator
│   └── validate_marketplace.py     # 本地合规自检（复刻官方 build.py 校验规则）
└── tests/
    ├── test_translator.py          # 翻译插件单元测试（Markdown 结构、卡片、三协议流式）
    └── test_cage_sync.py           # 单向同步工具单元测试（备份/防冲突/软链/凭据拦截/回滚）
```

---

## 快速安装与使用

### 前置要求
- [Claude-Cage](https://github.com/Lee-xeo/Claude-Cage) `>= 0.2.1`
- 本机已安装 `python3`（3.10+，无需额外 `pip` 依赖）
- 在浮窗选择已有的本地服务或已配置的云端服务。插件不会下载模型。已有 Ollama、LM Studio、llama.cpp 或其他本机兼容服务可以直接试用。参见[本地模型选择与 Hy-MT2 可选安装指南](docs/local-model-setup.md)。

**从 0.3.0 升级到 0.6.2** 时，旧版共享云端配置不再生效。请重新填写所用协议的三项设置。详见[数据流与配置](plugins/live-translator/README.md)。

### 0.6.2 阅读与隐私

- 本地服务需自行启动，Hy-MT2 是可选预设。请先用固定句试译。若浮窗没有读到本地服务选择，请核对目标并点击继续。回环地址只限定插件直连的第一站，服务本身可能使用远程推理。
- 云端授权包括当前会话已加载的正文、随后翻开的历史及新消息。思考、工具说明、提问和 OCR 文字取决于开关。普通工具的命令、路径和执行计划预览仅在本机显示。正文或工具说明本身仍可能包含敏感信息。
- 浮窗在本次页面存活期间记忆最近 8 个会话的分页和滚动位置。日志改写、快照淘汰和浮窗关闭可能使阅读位置失效。切换服务会清空旧译文。
- 只同步工作区中已写入的 Work / Code 日志。重写会触发重新加载，单行超过 8 MiB 会跳过。同页重试按钮显示整个已加载会话的可重试数。


- 手动暂停后切换模型仍会暂停。后端重连时，浮窗会先恢复所选服务、会话和暂停状态。检测本机服务或刷新列表会保留手填的地址和模型别名。
- 已加载历史中开启 OCR 会按原顺序补入图片。关闭 OCR 会移除图片，尽量保留当前阅读位置。
- 云端默认暂停。浮窗会列出接收主机与内容范围，点击“授权翻译”后才会发送。切换会话、重启、改变翻译范围后需重新授权。本地模式无需云端授权。
- 工具关闭时，收尾总结、提问和选项默认以卡片显示，可以在设置里单独关闭。时间线每页最多 80 条，使用顶部的历史入口、底部较新消息入口和“回到最新译文”导航。
- 正文来自会话日志。尚未写入日志的流式片段、桌面专有控件和超出读取限制的记录无法逐项复刻。图片识别默认关闭，需要系统 Tesseract 英文语言包，处理用户图片还需开启用户提问翻译。
- 安装脚本会先暂存和校验新版本，已有安装将移到输出显示的备份目录。更新后在插件页重新加载，再重新打开浮窗。

### 1. 本地一键安装

```bash
git clone https://github.com/XavierW412/cage-live-translator.git
cd cage-live-translator
./scripts/install-local.sh
```

或手动将 `plugins/live-translator` 复制到 `~/.claude-cage/plugins/live-translator`（注意不要使用软链接）。

### 2. 在 Cage 中启用

1. 打开 Cage 左侧 **「插件」**，点击右上角 **「重新加载」**；
2. 启用 **「实时双语翻译 / Live Translator」**；
3. 打开浮窗。首次使用选择服务，之后点击状态栏的齿轮切换。选择「本地模型」后可手动检测本机服务、刷新列表或填写地址与模型名。
4. 云端用户只需在原生插件设置里填写所选协议的地址、模型和密钥，保存并重新加载插件。浮窗按协议显示只读配置，密钥仅显示是否已配置。MiniMax 的 Anthropic 接口示例为 `https://api.minimax.cn/anthropic`。
5. 点击「试译一句」测试固定示例，查看首字和总耗时。云端试译可能产生费用。点击「使用此服务」应用选择。切换服务会清空旧译文缓存，保留当前会话。云端会话仍需单独授权。
6. 图片识别可在浮窗设置里临时切换，长期默认值由原生设置控制。更新时保留宿主已有配置。


---

## 配套工作流推荐

这套插件解决的是**“输出端实时看懂英文”**；搭配下面三份文档与工具，即可在 Cage 中完整复用本机全套 AI 开发资产并形成「英文对话环境 + 中文自然使用」闭环：

1. **宿主机 `AGENTS.md` + `Skills` + `MCP` 统一接入**：详见 [docs/sync-agents-skills-mcp.md](docs/sync-agents-skills-mcp.md)，附带开箱即用的单向同步脚本 [`scripts/cage-sync/`](scripts/cage-sync/)（保留宿主机为唯一维护源，支持备份、防冲突、凭据拦截与失败回滚）；
2. **英文交流 + 中文 Git 规则模板**：详见 [docs/claude-md-template.md](docs/claude-md-template.md)；
3. **输入端（打中文实时上屏英文）**：详见 [docs/input-translation-guide.md](docs/input-translation-guide.md)，覆盖 Linux（Fcitx5 + ShadowBar 双分组 + Vulkan GPU 加速）、macOS 与 Windows 推荐方案。

---

## 隐私与安全边界

- 只读扫描会话元数据并解析所选会话 `.jsonl` 中的用户文本、助手正文、思考块、工具摘要与图片块，**不读取任何 Cookie、登录凭据或密钥环文件**。
- 插件在后端内存中暂存正文和译文。收起或关闭浮窗时后端可能继续运行，后端进程退出后释放缓存。浮窗状态只保存服务选择、本地地址、模型与显示偏好。
- 在 `local` 模式下插件仅连接本机回环地址；若处理公司或敏感项目，建议优先使用确认不会代转的本机推理服务，避免向第三方 API 发送内部文本。
- 浮窗页面运行在 Cage 沙箱 iframe 中，仅通过安全 DOM 节点渲染 Markdown（不使用 `innerHTML` 拼接），所有工具仅对页面开放（`visibility: ["app"]`）。

---

## 已知边界与局限

- **覆盖模式**：直读 `.jsonl` 覆盖 Claude Desktop 的 **Work / Code 模式**及 Claude Code CLI；普通网页 **Chat** 页签不落盘明文 `.jsonl`，无法通过本插件读取。
- **落盘时机**：Claude Code 按内容块（思考 / 工具 / 正文段）完成时追加写入 `.jsonl`，因此无法在单个长段尚未落盘前读取半截字。
- **浮窗上限**：浮窗初始为 560 × 680。插件拖动最小尺寸为 220 × 100，实际显示尺寸还受宿主和可用屏幕空间限制。窄窗使用下拉框切换服务，短窗可滚动。

---

## 本地校验与测试

```bash
# 1. 运行单元测试
python3 -B -m unittest discover -s tests -v
node --test tests/test_translator_ui.mjs

# 2. 运行 Cage 插件市场合规自检（清单、15 国语言、保留词、无软链、体积限制）
python3 -B scripts/validate_marketplace.py
```

---

## 许可证

本项目采用 [MIT License](LICENSE) 开源。
