"""环境内接收指定文件并在写入前检查冲突、备份、校验与失败回滚。通过标准输入运行。"""

from __future__ import annotations

import base64
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile


def check_path(base: Path, path: Path) -> None:
    if not path.is_relative_to(base) or ".." in path.parts:
        raise ValueError("非法路径")
    for item in (path, *path.parents):
        if item == base:
            break
        if item.is_symlink():
            raise ValueError("拒绝写入软链接 " + item.name)
        if item != path and item.exists() and not item.is_dir():
            raise ValueError("父目录异常 " + item.name)
    if path.exists() and not path.is_file():
        raise ValueError("目标不是普通文件 " + path.name)


def read(path: Path) -> tuple[bytes, int] | None:
    if not path.exists():
        return None
    return path.read_bytes(), stat.S_IMODE(path.stat().st_mode)


def signature(entry: tuple[bytes, int] | None) -> list | None:
    if entry is None:
        return None
    data, mode = entry
    return [hashlib.sha256(data).hexdigest(), mode]


def write(path: Path, entry: tuple[bytes, int] | None) -> None:
    if entry is None:
        path.unlink(missing_ok=True)
        return
    data, mode = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def sync(home: Path, bundle: dict[str, list], apply: bool) -> dict:
    root = home / ".claude"
    state = home / ".local/state/cage-sync"
    manifest = state / "manifest.json"
    check_path(home, manifest)
    prior = read(manifest)
    old = json.loads(prior[0]) if prior else {}
    new, changes, conflicts = {}, {}, []

    for name, (encoded, mode) in bundle.items():
        parts = Path(name).parts
        skill = len(parts) >= 3 and parts[0] == "skills"
        if not (skill or name in ("CLAUDE.md", "AGENTS.md")):
            raise ValueError("拒绝非同步范围的路径")
        path = root / name
        check_path(home, path)
        content = base64.b64decode(encoded, validate=True), mode
        if mode not in (0o600, 0o700):
            raise ValueError("文件模式错误")
        before = read(path)
        new[name] = signature(content)
        if before == content:
            continue
        # 初次允许接管空入口，不覆盖已有手工内容。
        empty = name in ("CLAUDE.md", "AGENTS.md") and before is not None and not before[0] and name not in old
        if not empty and signature(before) != old.get(name):
            conflicts.append(name)
        else:
            changes[name] = (before, content)

    removed = sorted(set(old) - set(new))
    result = dict(
        files=len(new),
        skills=len({Path(n).parts[1] for n in new if n.startswith("skills/")}),
        changes=len(changes),
        conflicts=conflicts,
        retained=removed,
        verified=False,
        backup=None,
        applied=False,
    )
    if conflicts or not apply:
        result["verified"] = not conflicts and not changes
        return result
    if not changes and all(old.get(n) == v for n, v in new.items()):
        result["verified"] = True
        return result

    backup = Path(tempfile.mkdtemp(prefix="before-", dir=state))
    missing = []
    for name, (before, _) in changes.items():
        if before is None:
            missing.append(name)
        else:
            write(backup / "files" / name, before)
    write(backup / "new-files.json", (json.dumps(missing).encode(), 0o600))
    if prior:
        write(backup / "manifest.json", prior)
    result["backup"] = str(backup.relative_to(home))
    updated = []
    try:
        for name, (before, content) in changes.items():
            path = root / name
            check_path(home, path)
            if read(path) != before:
                raise ValueError("同步期间文件被修改 " + name)
            write(path, content)
            updated.append(name)
        for name, sig in new.items():
            if signature(read(root / name)) != sig:
                raise ValueError("写入校验失败 " + name)
        write(manifest, (json.dumps(old | new, sort_keys=True).encode(), 0o600))
        result.update(applied=True, verified=True)
    except Exception:
        for name in reversed(updated):
            if read(root / name) == changes[name][1]:
                write(root / name, changes[name][0])
        raise
    return result


def main() -> None:
    os.umask(0o077)
    request = json.loads(gzip.decompress(base64.b64decode(sys.stdin.buffer.read())))
    home = Path.home()
    state = home / ".local/state/cage-sync"
    apply = request["apply"]
    if apply:
        check_path(home, state / "manifest.json")
        state.mkdir(parents=True, exist_ok=True)
        lock = os.open(state, os.O_DIRECTORY)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    print("CAGE_SYNC_RESULT=" + json.dumps(sync(home, request["files"], apply)))


if __name__ == "__main__":
    main()
