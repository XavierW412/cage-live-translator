# `CLAUDE.md` 英文工作流规则模板

如果你希望 Claude 在交互中**默认全程使用英文**（配合本插件实时阅读中文译文），同时保持 **Git 提交信息为简体中文**、**代码注释遵循项目习惯**，且保留你本机原有的中文全局规范（如 `AGENTS.md`）作为唯一维护源，可以参考下面的配置结构。

---

## 推荐文件结构

在 Claude 配置目录（例如 `~/.claude/`）下保留两个文件：

```text
~/.claude/
├── CLAUDE.md       # 英文语言覆盖规则 + 开发命令约定 + 末行 @ 引用
└── AGENTS.md       # 从本机统一规范主库单向同步的完整规则（不放在 rules/ 下避免重复加载）
```

> 说明：不要同时在 `~/.claude/rules/` 中保留另一份同名全局规则副本，否则 Claude 会将同一份规则加载两次，浪费上下文。

---

## `CLAUDE.md` 模板（可直接按需微调）

```markdown
# Communication & Development Conventions

## Language & Interaction
- Communicate with the user in concise, natural **English** by default (responses, plans, explanations, and status updates). This overrides any default Chinese communication rule in the imported global rules below.
- Keep **Git commit messages** in **Simplified Chinese** using concise Conventional Commits format (e.g. `feat(auth): 增加用户刷新令牌机制`, `fix(order): 修复并发扣减库存异常`).
- Keep **code comments** aligned with each repository's existing convention—concise Chinese comments for key business rules, edge cases, and non-obvious intent, unless the project uses English comments.

## Development Commands & Tooling
- Before starting work, read any applicable project-level `AGENTS.md`, `CLAUDE.md`, or `GEMINI.md` and follow both project and global rules. Only operate on directories and repositories specified by the user.
- Prefer `computer`'s `run_command` for Git, build, test, package managers, Docker, database clients, and local tooling. Verify the actual working directory first (`pwd`, `git rev-parse --show-toplevel` when needed); never guess paths or substitute another repository.
- For commands that depend on version-managed toolchains (SDKMAN/JDK, Maven, fnm/Node, pnpm, uv, Cargo), run them via your login/interactive shell with directory selection, version switching, and execution in one call. Never install duplicate toolchains via system package managers or concatenate untrusted input.
- If a command is not found, check the tool, working directory, `PATH`, and version manager first.
- Preserve existing Git identity and credentials. Always check `git status` and `git diff` first; never run `git commit`, `git push`, `git merge`, `git rebase`, or destructive history/cleanup commands without explicit user instruction. Confirm before touching databases, company/production resources, or high-risk operations, and never expose credentials.
- During verification, report the exact tool, working directory, command, and observed output—distinguishing command availability, service connectivity, and passing tests, and clearly noting anything unverified.

@./AGENTS.md
```

---

## 说明

- 如果你没有额外的 `AGENTS.md`，删掉最后一行 `@./AGENTS.md` 即可单独使用。
- 规则仅声明清晰、正常的语言偏好与工程约定，不建议添加任何虚构身份或规避平台风控的提示词。
