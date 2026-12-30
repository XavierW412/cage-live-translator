# 在 Cage 中统一接入本机 `AGENTS.md`、`Skills` 与 `MCP`

很多开发者在宿主机已经维护了一套统一的 AI 开发规范（如 `~/.agents/AGENTS.md`）、全局 `Skills` 库（如通过 CC Switch 统一管理的 `~/.agents/skills/`）以及各种 `MCP` 服务，希望进入 [Claude-Cage](https://github.com/Lee-xeo/Claude-Cage) 后也能无缝沿用，同时**不想重复维护两份配置，也不想把密钥与凭据拷贝进隔离环境**。

本指南总结了经过实机验证的统一接入架构，并附带开箱即用的单向同步脚本 [`scripts/cage-sync/`](../scripts/cage-sync/)。

---

## 整体架构：宿主机为唯一维护源（SSOT）

```text
你的宿主机（唯一维护源）                        Claude-Cage 环境
──────────────────────────────                ──────────────────────────────
~/.agents/
├── AGENTS.md   ────────── 单向同步 ─────────▶ ~/.claude/AGENTS.md
├── skills/     ────────── 单向同步 ─────────▶ ~/.claude/skills/
└── (本地工具继续读中文主库)                      ~/.claude/CLAUDE.md（英文交互+中文Git+@./AGENTS.md）

本机开发工具链（JDK/Maven/Node/Docker/Git） ◀── Cage 内置「主机模式 commands」(run_command)
本机通用/隔离 MCP 能力                      ──▶ Cage 官方插件市场（统一由 computer MCP 聚合）
含密钥或本机专属 MCP / UI 扩展               ──▶ Cage host 插件（密钥加密存在宿主机）
```

核心原则：
1. **宿主机保持唯一真源**：平时只在宿主机修改 `~/.agents/AGENTS.md` 和 `~/.agents/skills/`，绝不在 Cage 内手改同步副本。
2. **凭据与权限留在宿主机**：不复制 Git 凭据、SSH 私钥、数据库密码、API Key 或云端配置文件进隔离环境。
3. **规则按场景微调，不污染主库**：通过 Cage 专属的 `~/.claude/CLAUDE.md` 覆写“英文交互 + 中文 Git”，末行用 `@./AGENTS.md` 引用同步来的全局规则；宿主机上的其他工具（Codex、Antigravity、Cursor 等）继续保持中文沟通不受影响。

---

## 一、`AGENTS.md` 与 `CLAUDE.md` 单向同步

> 说明：将宿主机 `AGENTS.md` 与 `Skills` 同步进 Cage **不是** Cage 内置功能，需要通过单向同步脚本完成。

本仓库在 [`scripts/cage-sync/`](../scripts/cage-sync/) 提供了完整可用的同步工具，包含以下安全机制：
- **默认只读预检**：执行 `status` 仅向环境传递相对路径、SHA-256 和权限。显式执行 `apply` 预检后才传正文并写入；
- **更新前自动备份**：每次写入前将被覆盖的旧文件备份到 `~/.local/state/cage-sync/before-*`；
- **防冲突保护**：通过 `manifest.json` 记录 SHA-256 与权限，如果文件在环境内被手工修改过，同步会自动中止并列出冲突文件，绝不盲目覆盖；
- **零软链与敏感词拦截**：拒绝同步软链接、二进制文件、疑似私密文件（`credentials.*` / `secrets.*` / `tokens.*` 等）以及正文中的疑似私钥/API Key；
- **失败自动回滚**：写入或校验阶段异常时自动恢复变更前状态；
- **去重避免双倍上下文**：将宿主机 `AGENTS.md` 同步到 `~/.claude/AGENTS.md`，并在 `~/.claude/CLAUDE.md` 末行通过 `@./AGENTS.md` 引用（**不要**同时在 `~/.claude/rules/` 放一份重复副本，否则会被加载两次）。多账号场景下，账号目录内的 `CLAUDE.md` 与 `AGENTS.md` 已原生软链到 `~/.claude/`，一次同步即自动生效。

### 使用方法

1. 准备好入口规则文件（可直接复制 [docs/claude-md-template.md](claude-md-template.md) 中的正文保存为 `my-claude.md`，或使用脚本内置的默认模板）。
2. 先做只读差异预检：

```bash
python3 scripts/cage-sync/cage_sync.py status \
  --source ~/.agents \
  --claude-md path/to/my-claude.md
```

3. 核对输出无冲突后，执行备份并应用同步：

```bash
python3 scripts/cage-sync/cage_sync.py apply \
  --source ~/.agents \
  --claude-md path/to/my-claude.md
```

4. 来源目录必须存在且不能是软链接。模板引用的 AGENTS.md 必须存在。同步仅使用 claude-cage 命令，配置文件和目录名的敏感信息检测不能替代人工检查。若意外中断，status 会提示，下一次 apply 将核对事务清单和备份，只恢复仍匹配中断写入内容的文件，再进行冲突检查。
5. 以后每次在宿主机更新了 `~/.agents/AGENTS.md` 或增改了 `~/.agents/skills/`，重跑一次 `apply` 即可单向同步。

---

## 二、全局 `Skills` 单向同步

`scripts/cage-sync/cage_sync.py` 会自动扫描 `--source` 下的 `skills/<skill-name>/`（要求包含 `SKILL.md`）：
- 自动跳过隐藏目录、`.git`、`node_modules`、`__pycache__`、`venv`；
- 仅同步允许的文本/脚本扩展名（`.md`、`.txt`、`.py`、`.ts`、`.js`、`.sh`、`.toml`、`.json`、`.yaml` 等），并自动保留可执行脚本的 `+x` 权限；
- 源端删除某个 Skill 时，默认**不会**自动删除环境内旧文件，只会在结果中提示 `保留了源端已移除的文件`，避免误删。

---

## 三、`MCP` 的分类接入建议（不建议直接拷贝宿主机配置）

宿主机里的 MCP 往往包含本机路径、数据库密码、OAuth Token 或本地进程依赖，直接整份复制到隔离环境通常会路径报错或扩大凭据暴露面。推荐按以下 **4 类** 分别接入：

### 1. 本机工具链、构建、Git、Docker、数据库客户端 → 开启 Cage 内置「主机模式」
- 在 Cage 左侧「插件 → 主机模式（`commands`）」中启用即可；
- Claude 可通过 `computer` 的 `run_command` 直接在宿主机调用你已有的 SDKMAN/JDK、Maven、fnm/Node、pnpm、uv、Cargo、Docker 与 Git，无需在环境里重装一遍；
- **关键避坑（Shell 环境加载）**：Cage 主机模式执行命令时默认是非交互式 Shell，不会自动加载 `~/.zshrc` 中的函数和 `JAVA_HOME` 等变量。因此在 `CLAUDE.md` 中约定使用登录/交互式 Shell（例如 Linux 下 `/usr/bin/zsh -ic 'cd /path/to/repo && jdk 17 && mvn test-compile'`），即可完整复用本机版本管理器。

### 2. 通用开发与办公能力 → 优先从 Cage「插件市场」安装
- 浏览器自动化（`browser` / `chrome-devtools`）、Office 文档（`excel-workbooks` / `word-documents` / `powerpoint-slides`）、网页抓取（`web-fetch`）、`git-repository`、`sqlite`、`knowledge-memory`、`blender` 等，直接从 Cage 官方插件市场安装；
- Cage 会自动把所有已启用插件的 MCP 工具聚合到 `computer` 服务中，并提供统一的审批弹窗与权限边界。

### 3. 含密钥、需访问宿主机资源或带自定义浮窗的 MCP → 封装为 Cage `host` 插件
- 将自研 MCP 放进 `~/.claude-cage/plugins/<插件名>/`，清单设为 `"kind": "host"`；
- 敏感 API Key / Token 通过 `contributes.settings` 的 `"type": "secret"` 声明，由 Cage 加密保存在宿主机 `plugin-secrets.json` 中，不进入隔离环境；
- 如果某个工具只给插件自己的侧栏/浮窗 UI 调用（例如本仓库的 `live-translator`），给工具加上 `"_meta": {"ui": {"visibility": ["app"]}}`，Claude 根本看不到它，零上下文消耗。

### 4. 纯公开只读远程 MCP（如文档检索类）
- 若确实需要接入公开只读文档类 MCP（例如 Context7、DeepWiki 等），可按需在环境内单独配置；
- 注意数据边界：不要将公司内部代码、配置或凭据发往未经授权的第三方远程服务。

---

## 本地测试同步脚本

```bash
python3 -B -m unittest tests/test_cage_sync.py -v
```

### 中断恢复与版本升级

升级同步工具前，先用原版本执行 status，检查是否存在中断事务。新版在恢复前会核验旧文件的内容摘要和权限。如果提示备份丢失、损坏或旧事务缺少校验信息，请先保留 pending.json、相关 before-* 目录、清单以及目标文件副本，再人工对照。校验失败会停止恢复。请勿把缺失的备份当空文件重建。
