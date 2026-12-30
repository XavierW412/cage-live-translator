#!/usr/bin/env python3
"""从宿主机统一规则与技能主库单向同步至 Cage 的 ~/.claude/ 目录。"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

BASE = Path(__file__).resolve().parent
DEFAULT_CLAUDE_MD = BASE.parent.parent / "docs/claude-md-template.md"
FORMATS = {
    ".md", ".txt", ".py", ".ts", ".js", ".sh", ".toml", ".html", ".csv",
    ".cmd", ".json", ".yaml", ".yml", ".cjs",
}
SENSITIVE = re.compile(
    rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|"
    rb"(?:AKIA|ASIA)[A-Z0-9]{16}|gh[pors]_[A-Za-z0-9]{32,}|"
    rb"sk-(?:ant-|proj-)[A-Za-z0-9_-]{28,}|"
    rb"(?im:^[ \t]*(?:export[ \t]+)?(?:[A-Z_]*(?:PASSWORD|API_KEY|SECRET|TOKEN))"
    rb"[ \t]*=[ \t]*[\"\x27]?[A-Za-z0-9_+.=/\-]{20,})"
)


CONFIG_VALUE = re.compile(
    rb"""(?im)(?:^|[\s,{])["']?(?:[\w-]*[_-])?(?:password|api[_-]?key|secret|token)["']?\s*[:=]\s*["']?[^\s"'{}\[\],#$]+"""
)


def extract_template_markdown(path: Path) -> bytes:
    """
    若传入的是本仓库的 docs/claude-md-template.md 文档，自动提取其中的 ```markdown 代码块；
    若传入的是普通 .md 规则文件，则原样读取。
    """
    raw = path.read_text(encoding="utf-8")
    if path.name == "claude-md-template.md":
        m = re.search(r"```markdown\n(.*?)\n```", raw, flags=re.S)
        if m:
            return (m.group(1).rstrip() + "\n").encode("utf-8")
    return raw.encode("utf-8")


def collect(source: Path, claude_md: Path) -> dict[str, tuple[str, int]]:
    if not source.is_dir() or source.is_symlink():
        raise ValueError("同步源目录不存在或为链接")
    files: dict[str, tuple[str, int]] = {}

    def add_bytes(data: bytes, name: str, mode: int = 0o600) -> None:
        if len(data) > 8_000_000:
            raise ValueError("文件过大 " + name)
        config = Path(name).suffix.lower() in (".json", ".yaml", ".yml", ".toml")
        if b"\x00" in data or SENSITIVE.search(data) or (config and CONFIG_VALUE.search(data)):
            raise ValueError("发现二进制或疑似凭据，已停止 " + name)
        files[name] = (base64.b64encode(data).decode(), mode)

    def add_file(path: Path, name: str) -> None:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 8_000_000:
            raise ValueError("源文件缺失、过大或是链接 " + name)
        mode = 0o700 if path.stat().st_mode & 0o111 else 0o600
        add_bytes(path.read_bytes(), name, mode)

    if claude_md.is_symlink() or not claude_md.is_file():
        raise ValueError("CLAUDE.md 源文件缺失或是链接: " + str(claude_md))
    template = extract_template_markdown(claude_md)
    add_bytes(template, "CLAUDE.md", 0o600)

    agents_md = source / "AGENTS.md"
    if agents_md.exists():
        add_file(agents_md, "AGENTS.md")
    elif re.search(rb"@(?:\./)?AGENTS\.md\b", template):
        raise ValueError("规则模板引用的 AGENTS.md 不存在")

    skills = source / "skills"
    if skills.exists():
        if skills.is_symlink() or not skills.is_dir():
            raise ValueError("请使用实际技能目录（禁止软链接）")
        for folder in sorted(skills.iterdir()):
            if not re.fullmatch("[a-zA-Z0-9_-]+", folder.name):
                continue
            if folder.is_symlink():
                raise ValueError("主库中有技能链接，请先检查 " + folder.name)
            if not (folder / "SKILL.md").is_file():
                continue
            for path in sorted(folder.rglob("*")):
                rel = path.relative_to(source)
                if any(n.startswith(".") or n in ("node_modules", "__pycache__", "venv") for n in rel.parts):
                    continue
                if path.is_symlink():
                    raise ValueError("拒绝跟随技能中的链接 " + str(rel))
                if path.is_dir():
                    continue
                if path.suffix.lower() not in FORMATS and path.name not in ("impeccable", "VERSION", "LICENSE"):
                    raise ValueError("需先检查新增的文件类型 " + str(rel))
                if re.search(r"(?i)^(credentials?|secrets?|auth|tokens?|passwords?)\.", path.name):
                    raise ValueError("拒绝同步敏感文件 " + str(rel))
                add_file(path, str(rel))

    if len(files) == 1:
        raise ValueError("未找到可同步的文件")
    return files


def payload(files: dict[str, tuple[str, int]], apply: bool) -> bytes:
    # 预览和执行使用同一份文件清单，预览只跨边界传递摘要。
    transmitted = files if apply else {
        name: ("sha256:" + hashlib.sha256(base64.b64decode(data)).hexdigest(), mode)
        for name, (data, mode) in files.items()
    }
    return base64.b64encode(
        gzip.compress(json.dumps(dict(files=transmitted, apply=apply)).encode("utf-8"), compresslevel=3)
    )


def find_cage_bin() -> str:
    found = shutil.which("claude-cage")
    if found:
        return found
    if Path("/usr/bin/claude-cage").is_file():
        return "/usr/bin/claude-cage"
    raise ValueError("未找到 claude-cage 命令，请确认已安装 Claude-Cage")


def call(cage_bin: str, args: list[str], **kwargs) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run([cage_bin, *args], cwd="/tmp", capture_output=True, timeout=90, **kwargs)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        nargs="?",
        choices=["status", "apply"],
        default="status",
        help="status 只核对差异，apply 备份后更新",
    )
    parser.add_argument(
        "--source",
        type=Path,
        default=Path.home() / ".agents",
        help="宿主机统一规则与技能主库目录（默认 ~/.agents）",
    )
    parser.add_argument(
        "--claude-md",
        type=Path,
        default=DEFAULT_CLAUDE_MD,
        help="要同步为 ~/.claude/CLAUDE.md 的规则文件或模板路径",
    )
    ns = parser.parse_args()
    apply = ns.action == "apply"

    if os.environ.get("CLAUDE_CAGE_CONFIG"):
        raise ValueError("检测到 CLAUDE_CAGE_CONFIG，请先确认目标环境后再同步")

    files = collect(ns.source.expanduser(), ns.claude_md.expanduser())
    cage_bin = find_cage_bin()

    identity = call(cage_bin, ["--help"])
    if identity.returncode or b"Claude Cage" not in identity.stdout + identity.stderr:
        raise ValueError("无法确认 claude-cage 命令身份")
    # 用只读执行结果确认就绪，避免依赖本地化的 status 描述。
    receiver = (BASE / "receiver.py").read_text(encoding="utf-8")

    def send(write: bool):
        return call(cage_bin, ["run", "python3", "-IB", "-c", receiver], input=payload(files, write))

    run = send(False)
    if apply and not run.returncode:
        preview = [json.loads(line.split(b"=", 1)[1]) for line in run.stdout.splitlines()
                   if line.startswith(b"CAGE_SYNC_RESULT=")]
        if len(preview) != 1:
            raise ValueError("同步预检未收到有效响应")
        if not preview[0]["conflicts"] or preview[0].get("interrupted"):
            print("同步范围", preview[0]["files"], "个文件，预计变更", preview[0]["changes"], flush=True)
            run = send(True)
    results = [l.split(b"=", 1)[1] for l in run.stdout.splitlines() if l.startswith(b"CAGE_SYNC_RESULT=")]
    if run.returncode or len(results) != 1:
        msg = next(
            (
                s[:160]
                for s in reversed(run.stderr.decode(errors="replace").splitlines())
                if s.startswith(("ValueError:", "OSError:", "PermissionError:", "FileNotFoundError:", "EOFError:"))
            ),
            "请检查 Cage 状态和传输通道",
        )
        raise ValueError("执行失败，" + msg)

    result = json.loads(results[0])
    print("技能数", result["skills"], "文件数", result["files"], "已更新" if result["applied"] else "待更新", result["changes"])
    if result.get("interrupted"):
        print("上次同步中断。下次 apply 将校验并恢复，再执行同步。")
        return 2
    if result["backup"]:
        print("更新前备份 ~/" + result["backup"])
    if result["retained"]:
        print("保留了源端已移除的文件", len(result["retained"]))
    if result["conflicts"]:
        print("检测到冲突，本次未写入", *result["conflicts"][:10], sep="\n")
        return 2
    if result["verified"]:
        print("逐文件内容及执行权限校验一致")
    elif not apply:
        print("仅检查。执行 apply 参数完成同步。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(
            "cage-sync:",
            str(exc) if not isinstance(exc, subprocess.SubprocessError) else "操作超时，请重新检查状态",
            file=sys.stderr,
        )
        sys.exit(1)
