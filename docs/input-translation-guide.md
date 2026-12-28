# 多系统输入端翻译建议（中文输入 → 英文上屏）

`Live Translator` 解决了**输出端**（Claude 英文回复实时翻译为中文 Markdown 预览）。  
为了形成完整闭环，**输入端**（你平时打中文，直接上屏英文发给 Claude）建议在本机操作系统层面配置输入法伴随翻译，这样在 Cage 与其他桌面应用里都能无感复用。

---

## Linux（Ubuntu / Debian / Arch + Wayland / X11）

### 推荐方案：Fcitx5 + [fcitx5-shadowbar](https://github.com/ang-XWBWZ/fcitx5-shadowbar) + 本地 `Hy-MT2-1.8B`（或云端 API）

> 注意：`fcitx5-shadowbar` 采用 **PolyForm Noncommercial 1.0.0** 协议，仅限**个人非商业用途**。用于商业/公司开发请改用遵循商用友好开源协议的方案（如 Rime + 自定义翻译脚本，或基于系统剪贴板热键的轻量脚本）。

#### 1. 最佳实践：Fcitx5 双分组两档位切换（零混乱）

不要把 3 个输入法混在同一个分组里，建议配置为 **2 个独立分组**：

- **分组 1「默认」（正常中英文）**：`keyboard-us` + `pinyin`
  - 绑定左 `Shift`（`AltTriggerKeys=Shift_L`）在中文与英文之间秒切；
- **分组 2「翻译」（纯翻译输入）**：仅放独立虚拟输入法 `shadowbar`
  - 绑定 `Ctrl + Space`（`EnumerateGroupForwardKeys=Control+space`）只在「默认（正常中英文）」↔「翻译」这 2 个模式间一键切换。

#### 2. Wayland + GTK3（Cage Linux 客户端）关键环境变量

在 `~/.config/environment.d/90-fcitx5.conf` 中确保包含 `GTK_IM_MODULE=fcitx`，避免 GTK3 应用退回 `im-wayland.so` 导致伴随翻译无法上屏：

```ini
GTK_IM_MODULE=fcitx
XMODIFIERS=@im=fcitx
QT_IM_MODULE=fcitx
QT_IM_MODULES=wayland;fcitx
```

若以用户目录方式安装 ShadowBar 插件，还需在 `91-shadowbar.conf` 与 Fcitx5 自启项中补上：

```ini
FCITX_ADDON_DIRS=/home/<你的用户名>/.local/lib/fcitx5:/usr/lib/x86_64-linux-gnu/fcitx5
```

#### 3. 本地离线模型提速与登录自启（强烈推荐开启 Vulkan GPU）

如果使用本地 `Hy-MT2-1.8B-2Bit.gguf` + `llama-server`（监听 `127.0.0.1:18765`，**输入端与本插件可共用同一个本地引擎**）：
- 先运行 `llama-server --list-devices` 检查可用 Vulkan GPU；
- 将 `-ngl 0` 改为 **`-ngl 99`**，可把单句翻译耗时从纯 CPU 的 ~1.3s 降至 **0.2s–0.4s**，同时大幅降低主内存占用；
- 将 ShadowBar 的 `debounce_ms` 调至 `260` 左右，打字体验更跟手；
- 若通过 systemd 用户服务托管 `llama-server`，务必在 `~/.config/systemd/user/cage-translation.service` 中加入 `Restart=on-failure` 与 `[Install]` 段，避免重启电脑后 `127.0.0.1:18765` 未自启导致翻译连接被拒：

```ini
[Service]
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
```

保存后执行 `systemctl --user daemon-reload && systemctl --user enable --now cage-translation.service` 即可随登录自动拉起。

---

## macOS

macOS 的系统输入法与辅助工具生态非常成熟，推荐以下两种无痛方案：

1. **行内输入法 / 快捷翻译（首选）**：
   - **[Bob](https://bobtranslate.com/)** / **[Easydict](https://github.com/tisfeng/Easydict)**（开源免费，MIT/Apache）：支持配置本地模型（Ollama / llama.cpp）或 OpenAI / DeepSeek / Anthropic API，结合「输入翻译」或「静默划词替换」快捷键，写完中文一键原地替换为英文。
   - **Raycast + 翻译扩展 / AI Command**：配置全局快捷键，输入中文后直接粘贴英文结果到当前聚焦的 Cage 输入框。
2. **输入法原生集成**：
   - **鼠须管（Squirrel / Rime）+ Lua 翻译插件**：可在 Rime 方案中挂载本地 `127.0.0.1:18765` 的 Hy-MT2 或云端 API 实现候选栏直出英文。

---

## Windows

1. **快捷原地替换 / 伴随翻译**：
   - **[Pot](https://github.com/pot-app/pot-desktop)**（开源，GPL-3.0）：支持接入本地 OpenAI 兼容接口（如 `127.0.0.1:18765`）或云端大模型，配合「输入翻译」快捷键，在任意输入框中打中文后按快捷键自动翻译并替换上屏。
   - **AutoHotkey v2 + 本地翻译接口脚本**：选中中文按自定义快捷键（如 `Alt+T`）调用本地 `Hy-MT2` 或云端 API，毫秒级回填英文到输入框。
2. **输入法级方案**：
   - **小狼毫（Weasel / Rime）** 配合 Lua 翻译脚本，可实现类似双模式切换的英文直出体验。

---

## 选型小贴士

| 场景 | 推荐翻译后端 | 特点 |
| --- | --- | --- |
| 日常个人开发、追求零费用与隐私 | 本机 `Hy-MT2-1.8B`（开启 GPU/Vulkan） | 约 `0.2s`/句，完全离线，输入端与浮窗共用同一服务 |
| 处理长技术文档、复杂架构讨论 | 云端高速接口（DeepSeek / OpenAI / Anthropic） | 专业术语与长句自然度更高，3 线程并发流式输出 |
| 公司敏感代码库 | 强制切回本机 `local` 离线模式 | 数据零出本机，合规无忧 |
