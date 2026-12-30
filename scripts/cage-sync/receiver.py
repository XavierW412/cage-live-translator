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


def recover(home: Path, journal: Path, manifest: Path) -> None:
    # 仅恢复仍保持本次写入内容的文件，避免覆盖中断后的手工修改。
    txn = json.loads(journal.read_bytes())
    backup = journal.parent / txn["backup"]
    if backup.parent != journal.parent or not backup.name.startswith("before-"):
        raise ValueError("恢复目录无效")
    check_path(home, backup / "manifest.json")
    current = read(manifest)
    if signature(current) == txn["after"] and txn["after"] != txn["prior"]:
        journal.unlink()
        return
    if signature(current) != txn["prior"]:
        raise ValueError("中断后清单发生变化，请检查备份")
    # 所有备份验证完后再恢复，避免把缺少备份误判为首次创建。
    originals = txn.get("originals")
    if not isinstance(originals, dict) or originals.keys() != txn["files"].keys():
        raise ValueError("旧事务缺少原文件校验信息，请保留现场并人工核对备份")
    restore = []
    for name, expected in txn["files"].items():
        path, saved = home / ".claude" / name, backup / "files" / name
        check_path(home / ".claude", path)
        check_path(home, path)
        check_path(backup / "files", saved)
        check_path(home, saved)
        old = read(saved)
        if signature(old) != originals[name]:
            raise ValueError("备份缺失或校验失败 " + name)
        restore.append((path, expected, old))
    for path, expected, old in restore:
        check_path(home / ".claude", path)
        check_path(home, path)
        if signature(read(path)) == expected:
            write(path, old)
    journal.unlink()


def sync(home: Path, bundle: dict[str, list], apply: bool) -> dict:
    root = home / ".claude"
    state = home / ".local/state/cage-sync"
    manifest = state / "manifest.json"
    check_path(home, manifest)
    journal = state / "pending.json"
    check_path(home, journal)
    if apply and journal.exists():
        recover(home, journal, manifest)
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
        preview = not apply and encoded.startswith("sha256:")
        content = None if preview else (base64.b64decode(encoded, validate=True), mode)
        if mode not in (0o600, 0o700):
            raise ValueError("文件模式错误")
        before = read(path)
        new[name] = [encoded[7:], mode] if preview else signature(content)
        if signature(before) == new[name]:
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
        interrupted=journal.exists(),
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
    final = (json.dumps(old | new, sort_keys=True).encode(), 0o600)
    txn = {"prior": signature(prior), "after": signature(final), "backup": backup.name,
           "originals": {name: signature(entry[0]) for name, entry in changes.items()},
           "files": {name: new[name] for name in changes}}
    write(journal, (json.dumps(txn).encode(), 0o600))
    try:
        for name, (before, content) in changes.items():
            path = root / name
            check_path(home, path)
            if read(path) != before:
                raise ValueError("同步期间文件被修改 " + name)
            write(path, content)
        for name, sig in new.items():
            if signature(read(root / name)) != sig:
                raise ValueError("写入校验失败 " + name)
        write(manifest, final)
        journal.unlink()
        result.update(applied=True, verified=True)
    except Exception:
        recover(home, journal, manifest)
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
