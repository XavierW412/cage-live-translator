# 上架 `Lee-xeo/cage-plugins` 官方插件市场指南

本文档根据 [`Lee-xeo/cage-plugins`](https://github.com/Lee-xeo/cage-plugins) 的 `README.md`、`scripts/build.py` 与 `.github/PULL_REQUEST_TEMPLATE.md` 实测整理。

---

## 上架前的硬性核对清单

本仓库已内置 [`scripts/validate_marketplace.py`](../scripts/validate_marketplace.py)，用于初步自检，最终以官方 `build.py --check` 为准：

1. **目录规范**：插件位于 `plugins/live-translator/`，全部为普通文件和目录，**不能包含任何软链接**；解压后体积 ≤ 100 MiB、文件数 ≤ 2000。
2. **清单 `plugin.json`**：
   - 所有 `contributes.settings[].default` 均为字符串类型（含布尔值 `"true"` / `"false"`）；
   - `engines.cage` 需为 `>=0.2.1`（因使用了 `presentation: "floating"`）；
   - `permissions` 如实声明（当前为 `["commands", "files", "network"]`），`categories` 从官方列表选取（`["productivity"]`）。
3. **15 国语言 `i18n.json`**：
   - 必须完整包含全部 15 个 Cage 界面语言代码：`zh-CN`、`zh-TW`、`ru`、`ar`、`fa`、`ko`、`es`、`my`、`be`、`ps`、`prs`、`am`、`so`、`ti`、`fr`；
   - 每个条目仅含 `displayName`（≤80 字符）和 `description`（≤600 字符），且**严禁包含保留词**（`cage`、`guest`、`vm`、`virtual machine`、`虚拟机`、`客机`）。
4. **工具说明保留词检查**：
   - `server.py` 中所有 MCP 工具的 `name`、`description`、`inputSchema` 以及错误提示不得包含上述保留词；
   - 仅给浮窗调用的工具全部声明 `_meta.ui.visibility: ["app"]`。
5. **作者登记**：在 `cage-plugins` 仓库根目录的 `authors.json` 中添加：
   ```json
   "live-translator": "XavierW412"
   ```
6. **许可证**：需同意以 `cage-plugins` 仓库的 **MIT License** 发布插件代码（本仓库已是 MIT）。

---

## 提交 PR 到官方市场的标准步骤

```bash
# 1. Fork 并克隆 Lee-xeo/cage-plugins
gh repo fork Lee-xeo/cage-plugins --clone
cd cage-plugins

# 2. 复制插件目录
mkdir -p plugins/live-translator tests
cp -R /path/to/cage-live-translator/plugins/live-translator/. plugins/live-translator/
cp /path/to/cage-live-translator/tests/test_translator.py /path/to/cage-live-translator/tests/test_translator_ui.mjs tests/
node --test tests/test_translator_ui.mjs
python3 -B -m unittest discover -s tests -p test_translator.py

# 3. 在 authors.json 中按字母顺序加入 "live-translator": "<你的GitHub用户名>"

# 4. 运行官方打包与校验脚本（自动生成 dist/ 归档并更新 index.json）
python3 scripts/build.py
python3 scripts/build.py --check

# 5. 提交改动并推送到你的 Fork，按 PR 模板发起 Pull Request
```

---

## PR 描述必填项提醒

- **真实运行效果图（必填）**：直接将截图或 GIF 拖入 GitHub PR 描述框上传，**不要提交进 `plugins/` 或 `dist/` 目录**。建议包含：
  1. Cage「插件」页面显示 `Live Translator` 加载成功且状态为「运行中」；
  2. 浮窗在 Cage 工作台深色 / 浅色主题下实时渲染 Markdown 译文与选项卡片的画面；
  3. 浮窗设置按协议切换，展示本机检测和固定样例试译。云端仅展示配置状态，截图时用虚构数据。
- **隐私脱敏**：截图上传前务必遮盖账号信息、IP/节点、API Key、本机敏感路径与公司业务代码。
- **尚未实测范围**：如仅在 Linux 实机验证，请在 PR 模板中如实注明 `macOS / Windows` 尚未实机验证（并将 `plugin.json` 的 `platforms` 保持为实际验证过的平台，待跨平台实测通过后再放开）。
