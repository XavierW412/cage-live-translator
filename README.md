# Cage Live Translator（实时双语翻译插件）

面向 [Claude-Cage](https://github.com/Lee-xeo/Claude-Cage) 的**零 OCR、零截图、1:1 Markdown 实时双语阅读插件**。

如果你希望在 Claude Desktop（Work / Code 模式）中全程使用英文界面与英文工作流，同时又能以接近原生的排版实时阅读中文译文，这个项目提供了一整套开箱即用的本地解决方案，并附带推荐的 `CLAUDE.md` 语言规则模板与 Linux / macOS / Windows 输入端翻译搭配指南。

[English README](README.en.md) · [AGENTS.md / Skills / MCP 接入指南](docs/sync-agents-skills-mcp.md) · [CLAUDE.md 英文工作流模板](docs/claude-md-template.md) · [多系统输入翻译建议](docs/input-translation-guide.md) · [上架官方插件市场指南](docs/marketplace-submission.md)

---

## 为什么要做这个项目

很多在隔离环境中使用 Claude-Cage 的中文开发者，出于保守起见，会更希望 Claude Desktop 本身保持**纯英文界面与纯英文对话上下文**——一方面希望对话语种与英文工作环境保持一致、尽量减少因会话内容语言特征带来不必要风控关注的顾虑（仅属个人预防偏好），另一方面也希望在英文技术语境下获得更稳定的代码与术语输出。

但真正在日常高强度开发里全程读英文长文、写英文需求，手动反复复制粘贴翻译非常打断心流；而使用屏幕 OCR 翻译工具又容易遇到窗口遮挡、排版错乱、代码块被误翻和内存占用过高等问题。

因此本项目将「中英双语翻译」完全剥离到本机外围：
- **输入端**交给本机输入法实时中译英；
- **输出端**由本插件直读本地会话记录，在侧边毛玻璃浮窗里 1:1 复刻 Claude 的 Markdown 排版实时展示中文译文；
- **Claude 会话内部**始终保持干净自然的英文交互，且插件工具完全对模型隐藏，互不干扰。

---

## 核心特性

- **零 OCR，直读本地会话记录**：不截屏、不依赖屏幕 OCR、不怕窗口遮挡，通过单条常驻流式监听直接读取活跃会话 `.jsonl` 增量内容。
- **1:1 Markdown 结构保真与排版复刻**：
  - 逐行剥离并回填 Markdown 结构（多级标题、有序列表原始编号 `3./4./5.`、无序圆点、任务清单、引用块、项首加粗），避免小模型破坏列表序号与排版；
  - 围栏代码块原样保留并附带语言标签与一键复制；行内代码、URL 与相对文件路径链接（如 `[CallbackSender](src/.../CallbackSender.java)`）全部完整保留并渲染为可点击链接；
  - Markdown 表格在本地离线模式下自动逐单元格翻译，保证列对齐不崩；
  - 1:1 复刻 Claude Desktop 暖炭灰深色 / 暖纸白浅色主题、字号、行高与呼吸间距。
- **完整覆盖会话全形态**：
  - 正文回复、思考过程（可折叠卡片）、工具调用链与执行结果预览；
  - 专门适配 Claude Desktop 底部 `wrap_up` 交互卡片（总结、提问与 `A / B / C` 选项及「推荐」标签）、`AskUserQuestion` 与 `TodoWrite`；
  - 支持识别并翻译会话图片中的英文文字（本机离线 Tesseract OCR，按需自动启用）。
- **三种流式翻译协议自由切换**：
  - `local`：本机离线 OpenAI 兼容服务（默认 `http://127.0.0.1:18765`，推荐配合腾讯混元 `Hy-MT2-1.8B` + Vulkan/GPU 加速，单句约 `0.2s`，零费用、数据不出本机）；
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
    ├── test_translator.py          # 翻译插件单元测试（Markdown 1:1、卡片、三协议流式）
    └── test_cage_sync.py           # 单向同步工具单元测试（备份/防冲突/软链/凭据拦截/回滚）
```

---

## 快速安装与使用

### 前置要求
- [Claude-Cage](https://github.com/Lee-xeo/Claude-Cage) `>= 0.2.1`
- 本机已安装 `python3`（3.10+，无需额外 `pip` 依赖）
- 翻译后端（二选一）：
  - **本地离线模式（`local`）**：本机在 `http://127.0.0.1:18765/v1/chat/completions` 运行 OpenAI 兼容翻译服务（推荐 `Hy-MT2-1.8B` + `llama-server`）；
  - **云端接口模式（`openai` / `anthropic`）**：准备自己的 API Key，填入 Cage 插件加密设置框即可。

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
3. 如使用云端翻译接口，进入插件详情页的 **「设置」** 标签：
   - 将 **翻译协议** 切换为 `openai` 或 `anthropic`；
   - 填写 **接口地址 (Base URL)**、**模型名称** 与 **API 密钥**（由 Cage 加密保存，不回显、不进入隔离环境）；
4. 点击左侧边栏的 **「实时双语翻译」** 图标打开毛玻璃浮窗，拖动右边缘 / 底边缘 / 右下角可自由调整大小。

---

## 配套工作流推荐

这套插件解决的是**“输出端实时看懂英文”**；搭配下面三份文档与工具，即可在 Cage 中完整复用本机全套 AI 开发资产并形成「英文对话环境 + 中文自然使用」闭环：

1. **宿主机 `AGENTS.md` + `Skills` + `MCP` 统一接入**：详见 [docs/sync-agents-skills-mcp.md](docs/sync-agents-skills-mcp.md)，附带开箱即用的单向同步脚本 [`scripts/cage-sync/`](scripts/cage-sync/)（保留宿主机为唯一维护源，支持备份、防冲突、凭据拦截与失败回滚）；
2. **英文交流 + 中文 Git 规则模板**：详见 [docs/claude-md-template.md](docs/claude-md-template.md)；
3. **输入端（打中文实时上屏英文）**：详见 [docs/input-translation-guide.md](docs/input-translation-guide.md)，覆盖 Linux（Fcitx5 + ShadowBar 双分组 + Vulkan GPU 加速）、macOS 与 Windows 推荐方案。

---

## 隐私与安全边界

- 仅只读解析活跃会话 `.jsonl` 中的用户文本、助手正文、思考块、工具摘要与图片块，**不读取任何 Cookie、登录凭据或密钥环文件**。
- 翻译缓存仅保存在运行期内存中，关闭即清空，不将对话正文写入磁盘。
- 在 `local` 模式下全程零外网流量；若处理公司或敏感项目，建议优先使用 `local` 离线模式，避免向第三方 API 发送内部文本。
- 浮窗页面运行在 Cage 沙箱 iframe 中，仅通过安全 DOM 节点渲染 Markdown（不使用 `innerHTML` 拼接），所有工具仅对页面开放（`visibility: ["app"]`）。

---

## 已知边界与局限

- **覆盖模式**：直读 `.jsonl` 覆盖 Claude Desktop 的 **Work / Code 模式**及 Claude Code CLI；普通网页 **Chat** 页签不落盘明文 `.jsonl`，无法通过本插件读取。
- **落盘时机**：Claude Code 按内容块（思考 / 工具 / 正文段）完成时追加写入 `.jsonl`，因此无法在单个长段尚未落盘前读取半截字。
- **浮窗上限**：当前 Cage 0.2.x 主程序对 `floating` 浮窗的宽高钳位在 `220×80` 至 `720×720`，且暂不支持拖拽边缘停靠分屏。

---

## 本地校验与测试

```bash
# 1. 运行单元测试
python3 -B -m unittest discover -s tests -v

# 2. 运行 Cage 插件市场合规自检（清单、15 国语言、保留词、无软链、体积限制）
python3 -B scripts/validate_marketplace.py
```

---

## 许可证

本项目采用 [MIT License](LICENSE) 开源。
