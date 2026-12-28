#!/usr/bin/env python3
"""复刻 Lee-xeo/cage-plugins/scripts/build.py 的本地上架合规自检脚本。"""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugins/live-translator"

REQUIRED_LOCALES = (
    "zh-CN", "zh-TW", "ru", "ar", "fa", "ko", "es", "my",
    "be", "ps", "prs", "am", "so", "ti", "fr",
)
RESERVED = ("cage", "guest", "vm", "virtual machine", "虚拟机", "客机")
ALLOWED_FIELDS = {
    "name", "displayName", "version", "description", "engines", "kind",
    "platforms", "permissions", "categories", "activationEvents", "command",
    "icon", "contributes",
}
ALLOWED_PERMS = {"files", "commands", "screen", "input", "network"}
ALLOWED_CATS = {"desktop", "developer", "system", "network", "files", "productivity", "example"}


def fail(msg: str) -> None:
    sys.exit("校验失败: " + msg)


def check_reserved(label: str, text: str) -> None:
    for word in RESERVED:
        if word.isascii():
            if re.search(rf"(?i)\b{re.escape(word)}\b", text):
                fail(f"{label} 包含保留词 {word!r}")
        elif word in text:
            fail(f"{label} 包含保留词 {word!r}")


def main() -> None:
    if not PLUGIN.is_dir():
        fail(f"插件目录不存在: {PLUGIN}")

    # 1. 无软链、体积与文件数限制
    files = list(PLUGIN.rglob("*"))
    total_bytes = 0
    file_count = 0
    for p in files:
        if p.is_symlink():
            fail(f"插件目录不得包含软链接: {p.relative_to(PLUGIN)}")
        if p.is_file():
            if "__pycache__" in p.parts:
                fail(f"插件目录不得包含缓存文件: {p.relative_to(PLUGIN)}")
            file_count += 1
            sz = p.stat().st_size
            total_bytes += sz
            if sz > 20 * 1024 * 1024:
                fail(f"单文件超过 20 MiB: {p.relative_to(PLUGIN)}")
    if file_count > 2000 or total_bytes > 100 * 1024 * 1024:
        fail(f"插件体积或文件数超限: {file_count} files, {total_bytes} bytes")

    # 2. plugin.json 校验
    manifest = json.loads((PLUGIN / "plugin.json").read_text(encoding="utf-8"))
    unknown = set(manifest) - ALLOWED_FIELDS
    if unknown:
        fail(f"plugin.json 包含未知字段: {sorted(unknown)}")
    if manifest.get("name") != PLUGIN.name:
        fail("plugin.json name 必须与目录名一致")
    if set(manifest.get("permissions", [])) - ALLOWED_PERMS:
        fail("plugin.json 包含无效权限")
    if set(manifest.get("categories", [])) - ALLOWED_CATS:
        fail("plugin.json 包含无效分类")
    check_reserved("plugin.json description", manifest.get("description", ""))

    for s in manifest.get("contributes", {}).get("settings", []):
        if "default" in s and not isinstance(s["default"], str):
            fail(f"setting {s.get('id')} 的 default 必须为字符串类型")
        check_reserved(f"setting {s.get('id')}", f"{s.get('title','')} {s.get('description','')}")

    # 3. 15 国语言 i18n.json 校验
    i18n = json.loads((PLUGIN / "i18n.json").read_text(encoding="utf-8"))
    missing = [code for code in REQUIRED_LOCALES if code not in i18n]
    if missing:
        fail(f"i18n.json 缺少必需语言: {', '.join(missing)}")
    for code, entry in i18n.items():
        if set(entry) - {"displayName", "description"}:
            fail(f"i18n.json[{code}] 含未知字段")
        if not entry.get("description") or len(entry["description"]) > 600:
            fail(f"i18n.json[{code}].description 不合法")
        if "displayName" in entry and (not entry["displayName"] or len(entry["displayName"]) > 80):
            fail(f"i18n.json[{code}].displayName 不合法")
        check_reserved(f"i18n.json[{code}]", f"{entry.get('displayName','')} {entry.get('description','')}")

    # 4. 运行 MCP tools/list 检查所有工具可见性与保留词
    proc = subprocess.Popen(
        [sys.executable, str(PLUGIN / "server.py")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdin and proc.stdout
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n")
        proc.stdin.flush()
        reply = json.loads(proc.stdout.readline())
        tools = reply["result"]["tools"]
        if not tools:
            fail("tools/list 返回为空")
        for t in tools:
            vis = t.get("_meta", {}).get("ui", {}).get("visibility")
            if vis != ["app"]:
                fail(f"工具 {t.get('name')} 预期仅对页面可见 visibility=['app']，实际 {vis}")
            check_reserved(f"tool {t.get('name')}", json.dumps(t, ensure_ascii=False))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()

    # 5. 隐私与硬编码本机用户路径检查
    home_pat = re.compile(r"(?:/home|/Users)/[A-Za-z0-9._-]+/")
    for p in ROOT.rglob("*"):
        if ".git" in p.parts or not p.is_file():
            continue
        txt = p.read_text(encoding="utf-8", errors="replace")
        m = home_pat.search(txt)
        if m:
            fail(f"发现疑似硬编码本机用户路径 {m.group(0)!r}: {p.relative_to(ROOT)}")

    print(f"全部合规校验通过：{file_count} 个插件文件，{total_bytes} 字节，15 国语言完整，零保留词、零软链、零个人硬编码路径。")


if __name__ == "__main__":
    main()
