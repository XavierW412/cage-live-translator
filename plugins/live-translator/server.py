#!/usr/bin/env python3
"""App-only MCP backend + local loopback SSE companion server for live bilingual Markdown translation."""

from __future__ import annotations

import atexit
import base64
import collections
import ctypes
import hashlib
import http.client
import http.server
import io
import json
import mimetypes
import os
import pathlib
import queue
import re
import secrets
import shutil
import socketserver
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

BRIDGE_BIN = shutil.which("claude-cage") or shutil.which("cage") or "/usr/bin/claude-cage"
LOCAL_HOST = "127.0.0.1"
LOCAL_PORT = 18765
LOCAL_MODEL = "hy-mt2"
MAX_MESSAGES = 120
MAX_CACHE = 800
PLUGIN_DIR = pathlib.Path(__file__).resolve().parent
VIEW_DIR = PLUGIN_DIR / "view"
COMPANION_STATE = pathlib.Path.home() / ".local/state/live-translator/companion.json"

# 仅对插件浮窗开放，不向对话模型暴露任何工具。
TOOLS: list[dict[str, Any]] = [
    {
        "name": "translator_get_state",
        "description": "Read active session list, 1:1 bilingual Markdown timeline, companion URL, and engine status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Optional session identifier; empty follows the latest active session.",
                }
            },
        },
        "_meta": {"ui": {"visibility": ["app"]}},
    },
    {
        "name": "translator_select_session",
        "description": "Switch between automatic active session following and a specific session.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Target session identifier, or empty string for automatic follow.",
                }
            },
        },
        "_meta": {"ui": {"visibility": ["app"]}},
    },
    {
        "name": "translator_set_options",
        "description": "Adjust runtime display and translation options.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "paused": {"type": "boolean", "description": "Pause or resume background translation."},
                "show_thinking": {"type": "boolean", "description": "Show and translate reasoning blocks."},
                "show_tools": {"type": "boolean", "description": "Show tool activity and option cards."},
                "translate_images": {"type": "boolean", "description": "Extract and translate text inside images."},
                "translate_user": {"type": "boolean", "description": "Also translate user messages."},
                "retry_errors": {"type": "boolean", "description": "Retry failed translation items."},
            },
        },
        "_meta": {"ui": {"visibility": ["app"]}},
    },
    {
        "name": "translator_clear_cache",
        "description": "Clear in-memory translation cache and re-translate visible messages.",
        "inputSchema": {"type": "object", "properties": {}},
        "_meta": {"ui": {"visibility": ["app"]}},
    },
]

# 单条常驻流式监听脚本：在工作区内高频轻量检测焦点切换与 .jsonl 增量，按行瘦身并实时 push。
REMOTE_WATCHER_SCRIPT = r"""
import base64, collections, io, json, pathlib, select, sys, time

try:
    from PIL import Image as _PILImage
except Exception:
    _PILImage = None

home = pathlib.Path.home()
max_reset_bytes = 16 * 1024 * 1024
max_reset_lines = 160
want_sid = ""
active_path = ""
active_offset = 0
pending_req_id = 0
resume_hint = ("", 0)
last_scan = 0.0
last_sessions_sig = ""
cached_sessions = []
meta_file_cache = {}
STRUCTURED_TOOLS = ("wrap_up", "update_plan", "todowrite", "update_steps", "askuserquestion", "ask_question", "exitplanmode")

def make_tool_thumb(b64_data):
    if not b64_data or _PILImage is None or len(b64_data) > 6_000_000:
        return ""
    try:
        raw = base64.b64decode(b64_data)
        im = _PILImage.open(io.BytesIO(raw))
        im.thumbnail((240, 160))
        buf = io.BytesIO()
        im.convert("RGB").save(buf, format="JPEG", quality=68)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return ""

def extract_relevant_line(raw_line):
    # 快速过滤非对话内部行（如几百 KB 的 api-request-blob / api-request-shape / attachment）
    if b'"user"' not in raw_line and b'"assistant"' not in raw_line:
        return None
    try:
        obj = json.loads(raw_line)
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    rtype = obj.get("type")
    if rtype not in ("user", "assistant"):
        return None
    if obj.get("isMeta") or obj.get("isSidechain"):
        return None

    trimmed = False
    for drop_key in ("toolUseResult", "requestRef", "mcpSkillEntries"):
        if drop_key in obj:
            obj.pop(drop_key, None)
            trimmed = True

    msg = obj.get("message")
    if isinstance(msg, dict):
        if "usage" in msg:
            msg.pop("usage", None)
            trimmed = True
        content = msg.get("content")
        if rtype == "user" and isinstance(content, list):
            for blk in content:
                if not isinstance(blk, dict) or blk.get("type") != "tool_result":
                    continue
                rc = blk.get("content")
                if isinstance(rc, str) and len(rc) > 1200:
                    blk["content"] = rc[:1200] + "\n..."
                    trimmed = True
                elif isinstance(rc, list):
                    new_rc = []
                    thumb_cnt = 0
                    blk_changed = False
                    for sub in rc:
                        if not isinstance(sub, dict):
                            continue
                        st_type = sub.get("type")
                        if st_type == "image":
                            src = sub.get("source") or {}
                            b64 = src.get("data") if src.get("type") == "base64" else ""
                            uri = make_tool_thumb(b64) if thumb_cnt < 4 else ""
                            if uri:
                                new_rc.append({"type": "image_thumb", "uri": uri})
                                thumb_cnt += 1
                            blk_changed = True
                        elif st_type == "text":
                            st = sub.get("text")
                            if isinstance(st, str) and len(st) > 1200:
                                new_rc.append({"type": "text", "text": st[:1200] + "\n..."})
                                blk_changed = True
                            else:
                                new_rc.append(sub)
                    if blk_changed:
                        blk["content"] = new_rc
                        trimmed = True
        elif rtype == "assistant" and isinstance(content, list):
            for blk in content:
                if not isinstance(blk, dict):
                    continue
                bt = blk.get("type")
                if bt == "thinking":
                    sig = blk.get("signature")
                    if isinstance(sig, str) and len(sig) > 128:
                        blk["signature"] = sig[:128]
                        trimmed = True
                elif bt == "tool_use":
                    tname = str(blk.get("name") or "").lower()
                    inp = blk.get("input")
                    if isinstance(inp, dict) and not any(k in tname for k in STRUCTURED_TOOLS):
                        for ik, iv in list(inp.items()):
                            if isinstance(iv, str) and len(iv) > 1200:
                                inp[ik] = iv[:1200] + "\n..."
                                trimmed = True
    if trimmed:
        return json.dumps(obj, ensure_ascii=False) + "\n"
    return raw_line.decode("utf-8", errors="replace")

def scan_sessions():
    meta_by_cli = {}
    dp_root = home / ".local/share/desktop-profiles"
    if dp_root.is_dir():
        for mf in dp_root.glob("*/data/claude-code-sessions/*/*/local_*.json"):
            mkey = str(mf)
            try:
                mst = mf.stat()
            except OSError:
                continue
            sig = (mst.st_mtime_ns, mst.st_size)
            cached = meta_file_cache.get(mkey)
            if cached and cached[0] == sig:
                cid, info = cached[1]
            else:
                try:
                    d = json.loads(mf.read_text(errors="replace"))
                except Exception:
                    continue
                cid = d.get("cliSessionId") or ""
                info = {
                    "title": (d.get("title") or "").strip(),
                    "cwd": (d.get("cwd") or "").strip(),
                    "focused_at": int(d.get("lastFocusedAt") or 0),
                    "activity_at": int(d.get("lastActivityAt") or 0),
                    "archived": bool(d.get("isArchived")),
                }
                meta_file_cache[mkey] = (sig, (cid, info))
            if cid:
                meta_by_cli[cid] = info

    roots = []
    wb = home / ".local/share/workbench/claude-accounts"
    if wb.is_dir():
        roots.extend(wb.glob("*/config/projects"))
    default_proj = home / ".claude/projects"
    if default_proj.is_dir():
        roots.append(default_proj)

    sessions = []
    seen = set()
    for r in roots:
        for jf in r.glob("*/*.jsonl"):
            if jf.is_symlink() or not jf.is_file():
                continue
            rp = str(jf)
            if rp in seen:
                continue
            seen.add(rp)
            try:
                st = jf.stat()
            except OSError:
                continue
            if st.st_size < 20:
                continue
            sid = jf.stem
            m = meta_by_cli.get(sid, {})
            archived = bool(m.get("archived"))
            proj_slug = jf.parent.name
            cwd = m.get("cwd") or ""
            project = pathlib.Path(cwd).name if cwd else proj_slug.split("-")[-1]
            title = m.get("title") or project or sid[:8]
            if archived:
                title = f"[已归档] {title}"
            mtime_ms = int(st.st_mtime * 1000)
            focused_at = int(m.get("focused_at") or 0)
            sessions.append({
                "id": sid,
                "path": rp,
                "title": title[:80],
                "project": project[:40],
                "size": st.st_size,
                "mtime_ms": mtime_ms,
                "focused_at": focused_at,
                "archived": archived,
            })
    # 自动跟随以 Claude Desktop 实际聚焦时间 focused_at 为第一优先级，避免被后台跑任务的会话抢走焦点
    sessions.sort(
        key=lambda x: (not x["archived"], 1 if x["focused_at"] > 0 else 0, x["focused_at"], x["mtime_ms"]),
        reverse=True,
    )
    return sessions[:18]

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()

def pick_session(sessions):
    if want_sid:
        found = next((s for s in sessions if s["id"] == want_sid), None)
        if found:
            return found
    return sessions[0] if sessions else None

while True:
    # 非阻塞接收来自宿主机的控制指令（切换会话/增量续读）
    rlist, _, _ = select.select([sys.stdin], [], [], 0.08)
    force_scan = False
    if rlist:
        line = sys.stdin.readline()
        if not line:
            break
        try:
            cmd = json.loads(line)
            if "session_id" in cmd:
                want_sid = str(cmd.get("session_id") or "")
                hint_sid = str(cmd.get("hint_session_id") or want_sid)
                hint_off = int(cmd.get("offset") or 0)
                resume_hint = (hint_sid, hint_off)
                pending_req_id = int(cmd.get("req_id") or 0)
                active_path = ""
                active_offset = 0
                force_scan = True
        except Exception:
            pass

    now = time.monotonic()
    if force_scan or not cached_sessions or (now - last_scan >= 0.3):
        cached_sessions = scan_sessions()
        last_scan = now

    chosen = pick_session(cached_sessions)
    sess_pub = [{k: s[k] for k in ("id", "title", "project", "mtime_ms")} for s in cached_sessions]
    sess_sig = json.dumps(sess_pub, ensure_ascii=False)

    if not chosen:
        if sess_sig != last_sessions_sig or force_scan or pending_req_id:
            last_sessions_sig = sess_sig
            req_out = pending_req_id
            pending_req_id = 0
            emit({"sessions": sess_pub, "active": None, "reset": True, "offset": 0, "delta": "", "req_id": req_out})
        continue

    p = pathlib.Path(chosen["path"])
    try:
        size = p.stat().st_size
    except OSError:
        continue

    reset = False
    delta_text = ""
    if chosen["path"] != active_path or size < active_offset:
        hint_sid, hint_off = resume_hint
        resume_hint = ("", 0)
        if chosen["id"] == hint_sid and 0 < hint_off <= size:
            # 命中宿主机内存快照：直接从上次记录的偏移量增量续读，实现零扫描秒切
            reset = False
            active_path = chosen["path"]
            active_offset = hint_off
            if size > active_offset:
                try:
                    collected = []
                    with p.open("rb") as f:
                        f.seek(active_offset)
                        while True:
                            pos_before = f.tell()
                            raw_line = f.readline()
                            if not raw_line:
                                break
                            if not raw_line.endswith(b"\n"):
                                active_offset = pos_before
                                break
                            active_offset = f.tell()
                            rel = extract_relevant_line(raw_line)
                            if rel:
                                collected.append(rel)
                    delta_text = "".join(collected)
                except OSError:
                    continue
        else:
            reset = True
            start = max(0, size - max_reset_bytes)
            try:
                kept = collections.deque(maxlen=max_reset_lines)
                with p.open("rb") as f:
                    f.seek(start)
                    if start > 0:
                        f.readline()
                    while True:
                        pos_before = f.tell()
                        raw_line = f.readline()
                        if not raw_line:
                            active_offset = pos_before
                            break
                        if not raw_line.endswith(b"\n"):
                            active_offset = pos_before
                            break
                        active_offset = f.tell()
                        rel = extract_relevant_line(raw_line)
                        if rel:
                            kept.append(rel)
                delta_text = "".join(kept)
                active_path = chosen["path"]
            except OSError:
                continue
    elif size > active_offset:
        try:
            collected = []
            with p.open("rb") as f:
                f.seek(active_offset)
                while True:
                    pos_before = f.tell()
                    raw_line = f.readline()
                    if not raw_line:
                        break
                    if not raw_line.endswith(b"\n"):
                        active_offset = pos_before
                        break
                    active_offset = f.tell()
                    rel = extract_relevant_line(raw_line)
                    if rel:
                        collected.append(rel)
            delta_text = "".join(collected)
        except OSError:
            continue

    if reset or delta_text or sess_sig != last_sessions_sig or pending_req_id:
        last_sessions_sig = sess_sig
        req_out = pending_req_id
        pending_req_id = 0
        emit({
            "sessions": sess_pub,
            "active": {k: chosen[k] for k in ("id", "path", "title", "project", "mtime_ms")},
            "reset": reset,
            "offset": active_offset,
            "delta": delta_text,
            "req_id": req_out,
        })
"""


def env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def normalize_lang_label(raw: str) -> tuple[str, str]:
    val = (raw or "简体中文").strip()
    if val in ("English", "en", "英文"):
        return "English", "English"
    if val in ("繁體中文", "繁体中文", "Traditional Chinese", "zh-TW"):
        return "繁體中文", "Traditional Chinese"
    return "简体中文", "Simplified Chinese"


def strip_internal_tags(text: str) -> str:
    cleaned = re.sub(
        r"<(?:system-reminder|command-name|command-message|command-args|local-command-stdout|local-command-caveat)[^>]*>.*?</(?:system-reminder|command-name|command-message|command-args|local-command-stdout|local-command-caveat)>",
        "",
        text,
        flags=re.S,
    )
    return cleaned.strip()


def needs_translation(text: str, target_en: str) -> bool:
    stripped = text.strip()
    if len(stripped) < 2:
        return False
    # 剥离占位符后再判断是否需要翻译
    plain = re.sub(r"\[\[[A-Z]\d+\]\]", "", stripped)
    cjk = len(re.findall(r"[\u4e00-\u9fff]", plain))
    latin_words = len(re.findall(r"[A-Za-z]{2,}", plain))
    if target_en == "English":
        return cjk >= 2
    if latin_words == 0:
        return False
    if cjk > 0 and cjk >= latin_words * 1.4:
        return False
    return True


def is_table_sep(line: str) -> bool:
    s = line.strip()
    return bool(s) and "|" in s and bool(re.fullmatch(r"[\s|:\-]+", s)) and "-" in s


def split_markdown_blocks(text: str) -> list[tuple[str, str]]:
    """
    将任意 Markdown 拆分为结构化块，确保代码块、表格、有序/无序列表、引用块与普通段落 1:1 保序保形：
    - ('code', raw): 围栏代码块
    - ('table', raw): Markdown 表格
    - ('line_struct', raw): 需要逐行精确保留结构前缀的行（标题、有序列表、无序/任务列表、引用、分割线、纯加粗小标题）
    - ('paragraph', raw): 普通连续自然段
    """
    lines = text.replace("\r\n", "\n").split("\n")
    blocks: list[tuple[str, str]] = []
    para_buf: list[str] = []

    def flush_para() -> None:
        if para_buf:
            blocks.append(("paragraph", "\n".join(para_buf)))
            para_buf.clear()

    line_struct_re = re.compile(
        r"^(\s*)(#{1,6}\s+|>\s?|[-*+•]\s+(?:\[[ xX]\]\s+)?|\d+[.)]\s+|(?:-{3,}|\*{3,}|_{3,})\s*$)"
    )

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.lstrip()

        # 1. 围栏代码块
        fence_m = re.match(r"^(`{3,}|~{3,})", stripped)
        if fence_m:
            flush_para()
            fch = fence_m.group(1)[0]
            flen = len(fence_m.group(1))
            code_lines = [line]
            i += 1
            while i < n:
                code_lines.append(lines[i])
                if re.match(rf"^{re.escape(fch)}{{{flen},}}\s*$", lines[i].lstrip()):
                    i += 1
                    break
                i += 1
            blocks.append(("code", "\n".join(code_lines)))
            continue

        # 2. Markdown 表格
        if "|" in line and i + 1 < n and is_table_sep(lines[i + 1]):
            flush_para()
            tbl = [line, lines[i + 1]]
            i += 2
            while i < n and lines[i].strip() and "|" in lines[i]:
                tbl.append(lines[i])
                i += 1
            blocks.append(("table", "\n".join(tbl)))
            continue

        # 3. 空行
        if not line.strip():
            flush_para()
            blocks.append(("blank", ""))
            i += 1
            continue

        # 4. 结构化行（标题、列表项含多行续行、引用、分割线）
        if line_struct_re.match(line):
            flush_para()
            # 合并同一列表项下的缩进续行（例如 4. 后面换行缩进继续写）
            if re.match(r"^\s*(?:[-*+•]\s+|\d+[.)]\s+)", line):
                item_lines = [line]
                i += 1
                while i < n and lines[i].startswith("  ") and lines[i].strip() and not line_struct_re.match(lines[i]):
                    item_lines.append(lines[i].strip())
                    i += 1
                blocks.append(("line_struct", " ".join(item_lines)))
            else:
                blocks.append(("line_struct", line))
                i += 1
            continue

        # 5. 独立整行加粗小标题（如 **What I'd do first**）
        if re.fullmatch(r"\s*\*\*[^*\n]+\*\*\s*", line):
            flush_para()
            blocks.append(("line_struct", line))
            i += 1
            continue

        para_buf.append(line)
        i += 1

    flush_para()
    return blocks


def protect_inline_tokens(text: str) -> tuple[str, list[str]]:
    """
    保护行内代码、Markdown 链接（含相对路径与 URL）以及常见绝对路径，确保 1:1 精准回填。
    对于 `[label](target)`：
    - 若 label 像代码标识符/文件名（无空格或含 `.`/`/`/`_`，如 `CallbackSender`），整体保护；
    - 否则保留 label 让模型翻译，仅保护 `(target)` 目标路径。
    """
    saved: list[str] = []

    def put(val: str) -> str:
        idx = len(saved)
        saved.append(val)
        return f"[[C{idx}]]"

    # 1. 行内代码 `...`
    out = re.sub(r"`[^`\n]+`", lambda m: put(m.group(0)), text)

    # 2. Markdown 链接 [label](target)（支持 URL 和任意相对路径如 docs/foo.md、src/Main.java）
    def repl_link(m: re.Match[str]) -> str:
        label, target = m.group(1), m.group(2)
        is_ident = bool(re.fullmatch(r"[A-Za-z0-9_./:-]+", label.strip()))
        if is_ident:
            return put(m.group(0))
        return f"[{label}]({put(target)})"

    out = re.sub(r"\[([^\]\n]+)\]\(([^)\s]+)\)", repl_link, out)

    # 3. 裸 URL 与绝对路径
    out = re.sub(
        r"https?://[^\s)>\]\"']+|(?:~/|/(?:home|usr|etc|var|opt|tmp)/)[^\s,;:)>\]\"']+",
        lambda m: put(m.group(0)),
        out,
    )
    return out, saved


def restore_inline_tokens(text: str, saved: list[str]) -> str:
    out = text
    # 倒序替换，避免嵌套占位符顺序问题
    for idx in range(len(saved) - 1, -1, -1):
        original = saved[idx]
        out = re.sub(rf"\[\[\s*[Cc]\s*{idx}\s*\]\]", lambda _m, v=original: v, out)
    # 清理小模型偶尔在 Markdown 链接括号两侧多加的空格 `[ 文字 ]( 路径 )` -> `[文字](路径)`
    out = re.sub(r"\[\s+([^\]\n]+?)\s+\]\(", r"[\1](", out)
    out = re.sub(r"\]\(\s+([^)\s]+)\s+\)", r"](\1)", out)
    return out


class LocalOcrEngine:
    """按需懒加载本机离线 Tesseract（兼容内置库或系统命令），用于翻译会话图片内文字。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ready: bool | None = None
        self._lib = None
        self._api = None

    def _init_ctypes(self) -> bool:
        base = pathlib.Path.home() / ".local/share/cage-translation/tools/squashfs-root/usr"
        lep = base / "lib/libleptonica.so.6"
        tess = base / "lib/libtesseract.so.5"
        tessdata = base / "bin/tessdata"
        if not (lep.is_file() and tess.is_file() and tessdata.is_dir()):
            return False
        try:
            ctypes.CDLL(str(lep), mode=ctypes.RTLD_GLOBAL)
            lib = ctypes.CDLL(str(tess))
            P, S, I = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int

            def bind(name, res, *args):
                fn = getattr(lib, "Tess" + name)
                fn.restype = res
                fn.argtypes = args
                return fn

            self._create = bind("BaseAPICreate", P)
            self._init3 = bind("BaseAPIInit3", I, P, S, S)
            self._psm = bind("BaseAPISetPageSegMode", None, P, I)
            self._set_img = bind("BaseAPISetImage", None, P, S, I, I, I, I)
            self._get_utf8 = bind("BaseAPIGetUTF8Text", P, P)
            self._del_text = bind("DeleteText", None, P)
            self._clear = bind("BaseAPIClear", None, P)
            self._end = bind("BaseAPIEnd", None, P)
            self._delete = bind("BaseAPIDelete", None, P)

            api = self._create()
            if self._init3(api, os.fsencode(tessdata), b"eng") != 0:
                self._delete(api)
                return False
            self._psm(api, 6)
            self._lib = lib
            self._api = api
            return True
        except Exception:
            return False

    def extract_text(self, image_bytes: bytes) -> str:
        with self._lock:
            if self._ready is None:
                self._ready = self._init_ctypes()
            if self._ready and self._api is not None:
                try:
                    from PIL import Image

                    im = Image.open(io.BytesIO(image_bytes)).convert("RGB")
                    w, h = im.size
                    scale = min(1.8, 1800 / max(w, 1), 2000 / max(h, 1))
                    if scale > 1.05 or scale < 0.95:
                        im = im.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.BILINEAR)
                    raw = im.tobytes()
                    self._set_img(self._api, raw, im.width, im.height, 3, im.width * 3)
                    ptr = self._get_utf8(self._api)
                    try:
                        return ctypes.string_at(ptr).decode("utf-8", errors="replace").strip() if ptr else ""
                    finally:
                        if ptr:
                            self._del_text(ptr)
                        self._clear(self._api)
                except Exception:
                    return ""

        # 回退到系统 tesseract CLI（如果用户机器装了）
        if shutil.which("tesseract"):
            try:
                proc = subprocess.run(
                    ["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "6"],
                    input=image_bytes,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=15,
                )
                if proc.returncode == 0:
                    return proc.stdout.decode("utf-8", errors="replace").strip()
            except Exception:
                pass
        return ""


    def close(self) -> None:
        with self._lock:
            if self._api is not None:
                try:
                    self._end(self._api)
                    self._delete(self._api)
                except Exception:
                    pass
                self._api = None
                self._ready = False


OCR_ENGINE = LocalOcrEngine()
atexit.register(OCR_ENGINE.close)


def is_auto_user_row(row: dict[str, Any], text: str = "") -> bool:
    """识别 Claude 内部自动注入的非人类 user 提示词（如上下文压缩续接、技能注入、后台任务通知）。"""
    if row.get("isMeta") or row.get("isCompactSummary") or row.get("isVisibleInTranscriptOnly"):
        return True
    origin = row.get("origin")
    if isinstance(origin, dict):
        okind = str(origin.get("kind") or "").strip().lower()
        if okind and okind != "human":
            return True
    turn_origin = str(row.get("turnOrigin") or "").strip().lower()
    if turn_origin and turn_origin != "human":
        return True
    clean = text.lstrip()
    if clean.startswith("This session is being continued from a previous conversation"):
        return True
    return False


def is_narration_thinking(row: dict[str, Any], block: dict[str, Any]) -> bool:
    """识别 Claude Desktop 面向用户直接展示的阶段进展播报（thinkingDisplay='updates' / narration）。"""
    if str(row.get("thinkingDisplay") or "").strip().lower() == "updates":
        return True
    sig = str(block.get("signature") or "").strip()
    if sig:
        try:
            head = base64.b64decode(sig[:128] + "===")
            if b"narration" in head:
                return True
        except Exception:
            pass
    return False


def normalize_plan_status(raw: Any) -> str:
    st = str(raw or "").strip().lower()
    if st in ("in_progress", "active", "running", "current"):
        return "in_progress"
    if st in ("completed", "done", "finished"):
        return "completed"
    if st in ("skipped", "cancelled", "canceled"):
        return "skipped"
    if st in ("failed", "error"):
        return "failed"
    return "pending"


def apply_plan_delta(items: list[dict[str, Any]], delta: dict[str, Any]) -> bool:
    """将 update_plan 的增量推进参数（advance / done / start，1-based）应用到任务列表。"""
    if not items:
        return False
    changed = False

    def to_indices(val: Any) -> list[int]:
        if isinstance(val, int) and not isinstance(val, bool):
            return [val]
        if isinstance(val, list):
            return [x for x in val if isinstance(x, int) and not isinstance(x, bool)]
        return []

    done_idxs = to_indices(delta.get("done"))
    start_idxs = to_indices(delta.get("start"))
    advance = bool(delta.get("advance"))

    if done_idxs:
        for idx1 in done_idxs:
            pos = idx1 - 1
            if 0 <= pos < len(items) and items[pos]["status"] != "completed":
                items[pos]["status"] = "completed"
                changed = True

    if start_idxs:
        for pos, it in enumerate(items):
            if it["status"] == "in_progress" and (pos + 1) not in start_idxs and (pos + 1) not in done_idxs:
                it["status"] = "completed"
                changed = True
        for idx1 in start_idxs:
            pos = idx1 - 1
            if 0 <= pos < len(items) and items[pos]["status"] != "in_progress":
                items[pos]["status"] = "in_progress"
                changed = True

    if advance:
        last_active = -1
        for pos, it in enumerate(items):
            if it["status"] == "in_progress":
                it["status"] = "completed"
                last_active = pos
                changed = True
        search_from = last_active + 1 if last_active >= 0 else 0
        for pos in range(search_from, len(items)):
            if items[pos]["status"] == "pending":
                items[pos]["status"] = "in_progress"
                changed = True
                break

    return changed


def format_tool_use(name: str, inp: Any) -> tuple[str, str, str, bool, dict[str, Any] | None]:
    """
    将 tool_use 转成渲染数据结构：
    返回 (kind, title, markdown_body, should_translate, structured_payload)
    """
    if not isinstance(inp, dict):
        return "tool", f"调用工具 · {name}", f"```\n{str(inp)[:600]}\n```", False, None

    lname = name.lower()

    # 1. Claude Desktop 专用回合收尾与 A/B/C 交互选项卡片 (mcp__ccd_turn__wrap_up)
    if "wrap_up" in lname:
        recap = str(inp.get("recap") or "").strip()
        ask = str(inp.get("ask") or "").strip()
        raw_actions = inp.get("actions") or []
        actions = []
        for idx, act in enumerate(raw_actions):
            if not isinstance(act, dict):
                continue
            letter = chr(ord("A") + idx)
            label = str(act.get("label") or act.get("title") or act.get("name") or "").strip()
            desc = str(
                act.get("description") or act.get("line") or act.get("detail") or act.get("subtitle") or ""
            ).strip()
            recommended = bool(act.get("recommended") or act.get("isRecommended") or act.get("default"))
            actions.append({"letter": letter, "label": label, "desc": desc, "recommended": recommended})
        structured = {"recap": recap, "ask": ask, "actions": actions}
        source_preview = "\n".join(filter(None, [recap, ask] + [f"{a['letter']}. {a['label']} — {a['desc']}" for a in actions]))
        return "wrap_up", "下一步选择", source_preview, True, structured

    # 2. 提问卡片 (AskUserQuestion)
    if "askuserquestion" in lname or "ask_question" in lname:
        qs = inp.get("questions") or []
        md_lines = []
        for idx, q in enumerate(qs, 1):
            if not isinstance(q, dict):
                continue
            md_lines.append(f"**{idx}. {q.get('question') or ''}**")
            for opt in q.get("options") or []:
                if isinstance(opt, dict):
                    lbl = opt.get("label") or opt.get("text") or ""
                    desc = opt.get("description") or ""
                    md_lines.append(f"- **{lbl}**" + (f"：{desc}" if desc else ""))
                else:
                    md_lines.append(f"- {opt}")
        body = "\n".join(md_lines) or json.dumps(inp, ensure_ascii=False, indent=2)[:800]
        return "tool", "提问与选项", body, True, None

    # 3. 任务队列卡片 (mcp__ccd_turn__update_plan / TodoWrite / update_steps)
    if "update_plan" in lname or "todowrite" in lname or "update_steps" in lname:
        raw_items = inp.get("items") or inp.get("todos") or inp.get("steps")
        intro = str(inp.get("intro") or "").strip()
        if isinstance(raw_items, list) and raw_items:
            plan_items = []
            for t in raw_items:
                if not isinstance(t, dict):
                    continue
                content = str(t.get("content") or t.get("title") or t.get("label") or "").strip()
                if not content:
                    continue
                plan_items.append({"content": content, "status": normalize_plan_status(t.get("status"))})
            structured_plan = {
                "mode": "replace",
                "intro": intro,
                "items": plan_items,
            }
            preview_lines = ([intro] if intro else []) + [
                f"- [{'x' if it['status'] == 'completed' else ' '}] {it['content']}" for it in plan_items
            ]
            return "plan", "任务进度", "\n".join(preview_lines) or "更新任务列表", True, structured_plan
        if any(k in inp for k in ("advance", "done", "start")):
            delta_payload = {
                "mode": "delta",
                "advance": bool(inp.get("advance")),
                "done": inp.get("done"),
                "start": inp.get("start"),
            }
            return "plan", "任务进度", "", False, delta_payload
        return "tool", "任务进度更新", intro or "更新任务列表", bool(intro), None

    # 4. 计划方案
    if "exitplanmode" in lname or ("plan" in lname and isinstance(inp.get("plan"), str)):
        plan_text = str(inp.get("plan") or inp.get("content") or "").strip()
        if plan_text:
            return "tool", "执行计划方案", plan_text[:5000], True, None

    # 5. Subagent 子代理与后台任务卡片 (Agent / Task / command_job / background run_command)
    if lname in ("agent", "task") or lname.endswith("__agent") or lname.endswith("__task"):
        agent_type = str(inp.get("subagent_type") or inp.get("role") or inp.get("type") or "subagent").strip()
        desc = str(inp.get("description") or inp.get("summary") or "").strip()
        prompt_txt = str(inp.get("prompt") or "").strip()
        summary = desc or prompt_txt.splitlines()[0][:120] if (desc or prompt_txt) else "执行子代理任务"
        structured_sub = {
            "kind_label": "子代理",
            "badge": agent_type,
            "desc": summary,
            "done": False,
        }
        return "subagent", f"子代理 · {agent_type}", summary, True, structured_sub

    if "command_job" in lname or ("run_command" in lname and bool(inp.get("background"))):
        job_id = str(inp.get("job") or "").strip()
        cmd_preview = str(inp.get("command") or "").strip().splitlines()[0][:100] if inp.get("command") else ""
        desc = str(inp.get("description") or cmd_preview or (f"等待后台任务 {job_id}" if job_id else "运行后台命令")).strip()
        structured_bg = {
            "kind_label": "后台任务",
            "badge": job_id or "background",
            "desc": desc,
            "done": False,
        }
        return "subagent", f"后台任务 · {job_id or 'bg'}", desc, bool(inp.get("description")), structured_bg

    # 6. 普通开发工具
    short_name = name.split("__")[-1]
    cmd = inp.get("command") or inp.get("CommandLine") or inp.get("cmd")
    desc = inp.get("description") or inp.get("summary") or ""
    path = inp.get("file_path") or inp.get("path") or inp.get("Path") or inp.get("pattern") or inp.get("query")
    lines = []
    if desc:
        lines.append(str(desc))
    if path:
        lines.append(f"目标：`{path}`")
    if cmd:
        lines.append(f"```bash\n{str(cmd)[:600]}\n```")
    if not lines:
        preview = json.dumps(inp, ensure_ascii=False, indent=2)
        lines.append(f"```json\n{preview[:700]}\n```")
    title = f"工具 · {short_name}"
    if path and len(str(path)) <= 48:
        title = f"{short_name} · {path}"
    elif desc and len(str(desc)) <= 42:
        title = f"{short_name} · {desc}"
    return "tool", title, "\n\n".join(lines), bool(desc), None


class TranslatorState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.engine = (os.environ.get("LIVE_TRANS_ENGINE") or "local").strip().lower()
        if self.engine not in ("local", "openai", "anthropic"):
            self.engine = "local"
        self.api_base = (os.environ.get("LIVE_TRANS_API_BASE") or "https://api.deepseek.com/v1").strip().rstrip("/")
        self.api_model = (os.environ.get("LIVE_TRANS_API_MODEL") or "deepseek-chat").strip()
        self.api_key = (os.environ.get("LIVE_TRANS_API_KEY") or "").strip()
        self.target_label, self.target_en = normalize_lang_label(os.environ.get("LIVE_TRANS_TARGET_LANG") or "简体中文")
        self.translate_user = env_bool("LIVE_TRANS_TRANSLATE_USER", False)
        self.show_thinking = env_bool("LIVE_TRANS_TRANSLATE_THINKING", True)
        self.show_tools = env_bool("LIVE_TRANS_SHOW_TOOLS", True)
        self.translate_images = env_bool("LIVE_TRANS_TRANSLATE_IMAGES", True)
        self.paused = False

        self.selected_session_id = ""
        self.sessions: list[dict[str, Any]] = []
        self.active_session: dict[str, Any] | None = None
        self.active_offset = 0
        self.messages: list[dict[str, Any]] = []
        self.msg_index: dict[str, int] = {}
        self.active_plan_id = ""
        self.session_cache: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self.loading = True
        self.switch_cond = threading.Condition(self.lock)
        self.last_req_id = 0
        self.acked_req_id = 0
        self.cache: collections.OrderedDict[str, str] = collections.OrderedDict()
        self.last_error = ""
        self.engine_ready = True
        self.generation = 0
        self.state_version = 0

        self.companion_url = ""
        self.companion_token = secrets.token_urlsafe(24)
        self.sse_clients: list[queue.Queue[int]] = []

        self.watcher_proc: subprocess.Popen[str] | None = None
        self.wake_translate = threading.Event()
        self.stop_event = threading.Event()

        if env_bool("LIVE_TRANS_COMPANION", False):
            self._start_companion_http()
        self.watch_thread = threading.Thread(target=self._watch_loop, daemon=True)
        self.watch_thread.start()

        # local Hy-MT2 为单槽并发(-np 1)，使用 1 线程避免拥堵；云端 API 用 3 线程并行加速。
        worker_count = 1 if self.engine == "local" else 3
        self.workers = [threading.Thread(target=self._translate_loop, daemon=True) for _ in range(worker_count)]
        for w in self.workers:
            w.start()

    def _notify_change_locked(self) -> None:
        self.state_version += 1
        ver = self.state_version
        dead = []
        for q in self.sse_clients:
            try:
                if q.qsize() < 4:
                    q.put_nowait(ver)
            except Exception:
                dead.append(q)
        for q in dead:
            if q in self.sse_clients:
                self.sse_clients.remove(q)

    def _start_companion_http(self) -> None:
        state_ref = self
        token = self.companion_token

        class CompanionHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                pass

            def _check_token(self, query: dict[str, list[str]]) -> bool:
                got = (query.get("token") or [""])[0] or self.headers.get("X-Translator-Token", "")
                return secrets.compare_digest(got, token)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(parsed.query)
                if not self._check_token(query):
                    self.send_response(403)
                    self.end_headers()
                    return

                if parsed.path in ("/", "/index.html", "/style.css", "/app.js"):
                    fname = "index.html" if parsed.path == "/" else parsed.path.lstrip("/")
                    fpath = (VIEW_DIR / fname).resolve()
                    if not fpath.is_relative_to(VIEW_DIR) or not fpath.is_file():
                        self.send_response(404)
                        self.end_headers()
                        return
                    ctype = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
                    data = fpath.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", f"{ctype}; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return

                if parsed.path == "/api/state":
                    body = json.dumps(state_ref.get_state(), ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if parsed.path == "/events":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    q: queue.Queue[int] = queue.Queue(maxsize=8)
                    with state_ref.lock:
                        state_ref.sse_clients.append(q)
                    try:
                        # 立即推送首帧状态
                        snap = json.dumps(state_ref.get_state(), ensure_ascii=False)
                        self.wfile.write(f"data: {snap}\n\n".encode("utf-8"))
                        self.wfile.flush()
                        while not state_ref.stop_event.is_set():
                            try:
                                q.get(timeout=15)
                                snap = json.dumps(state_ref.get_state(), ensure_ascii=False)
                                self.wfile.write(f"data: {snap}\n\n".encode("utf-8"))
                                self.wfile.flush()
                            except queue.Empty:
                                self.wfile.write(b": keepalive\n\n")
                                self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    finally:
                        with state_ref.lock:
                            if q in state_ref.sse_clients:
                                state_ref.sse_clients.remove(q)
                    return

                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(parsed.query)
                if not self._check_token(query) or parsed.path != "/api/call":
                    self.send_response(403)
                    self.end_headers()
                    return
                length = min(65536, int(self.headers.get("Content-Length", "0")))
                try:
                    req = json.loads(self.rfile.read(length).decode("utf-8"))
                except ValueError:
                    self.send_response(400)
                    self.end_headers()
                    return
                name = str(req.get("name") or "")
                args = req.get("arguments") or {}
                res = handle_tool_call(name, args)
                body = json.dumps(res, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(body)

        class ThreadedHTTP(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        try:
            srv = ThreadedHTTP((LOCAL_HOST, 0), CompanionHandler)
            port = srv.server_address[1]
            self.companion_url = f"http://{LOCAL_HOST}:{port}/?token={token}"
            COMPANION_STATE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp = COMPANION_STATE.with_suffix(".tmp")
            tmp.write_text(json.dumps({"url": self.companion_url, "pid": os.getpid()}, ensure_ascii=False))
            os.chmod(tmp, 0o600)
            os.replace(tmp, COMPANION_STATE)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
        except Exception:
            self.companion_url = ""

    def _cache_key(self, text: str) -> str:
        norm = " ".join(text.split())
        model_id = LOCAL_MODEL if self.engine == "local" else self.api_model
        raw = f"{self.engine}|{model_id}|{self.target_en}|{norm}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    def _cache_get(self, key: str) -> str | None:
        with self.lock:
            val = self.cache.get(key)
            if val is not None:
                self.cache.move_to_end(key)
            return val

    def _cache_put(self, key: str, val: str) -> None:
        with self.lock:
            self.cache[key] = val
            self.cache.move_to_end(key)
            while len(self.cache) > MAX_CACHE:
                self.cache.popitem(last=False)

    def _send_watcher_cmd(self, payload: dict[str, Any]) -> None:
        proc = self.watcher_proc
        if proc and proc.poll() is None and proc.stdin:
            try:
                proc.stdin.write(json.dumps(payload) + "\n")
                proc.stdin.flush()
            except Exception:
                pass

    def _watch_loop(self) -> None:
        while not self.stop_event.is_set():
            proc = None
            try:
                proc = subprocess.Popen(
                    [BRIDGE_BIN, "run", "python3", "-u", "-IB", "-c", REMOTE_WATCHER_SCRIPT],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    cwd="/tmp",
                )
                self.watcher_proc = proc
                with self.lock:
                    sid = self.selected_session_id
                if sid:
                    self._send_watcher_cmd({"session_id": sid})

                assert proc.stdout is not None
                for raw in proc.stdout:
                    if self.stop_event.is_set():
                        break
                    line = raw.strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        data = json.loads(line)
                    except ValueError:
                        continue
                    self._ingest_poll_data(data)
            except Exception:
                with self.lock:
                    self.last_error = "正在重连实时会话通道…"
                    self._notify_change_locked()
            finally:
                if proc and proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except Exception:
                        proc.kill()
                self.watcher_proc = None
            if not self.stop_event.is_set():
                self.stop_event.wait(1.8)

    def _save_current_session_locked(self) -> None:
        if not self.active_session or not self.active_session.get("id"):
            return
        sid = str(self.active_session["id"])
        self.session_cache[sid] = {
            "active_session": dict(self.active_session),
            "active_offset": self.active_offset,
            "messages": list(self.messages),
            "msg_index": dict(self.msg_index),
            "active_plan_id": self.active_plan_id,
        }
        self.session_cache.move_to_end(sid)
        while len(self.session_cache) > 8:
            self.session_cache.popitem(last=False)

    def _restore_session_locked(self, sid: str) -> int:
        snap = self.session_cache.get(sid)
        if not snap:
            return 0
        self.session_cache.move_to_end(sid)
        self.active_session = dict(snap["active_session"])
        self.active_offset = int(snap["active_offset"] or 0)
        self.messages = list(snap["messages"])
        self.msg_index = dict(snap["msg_index"])
        self.active_plan_id = str(snap["active_plan_id"] or "")
        self.loading = False
        self.generation += 1
        return self.active_offset

    def _ingest_poll_data(self, data: dict[str, Any]) -> None:
        sessions = data.get("sessions") or []
        active = data.get("active")
        reset = bool(data.get("reset"))
        delta = data.get("delta") or ""
        offset = int(data.get("offset") or 0)
        req_id = int(data.get("req_id") or 0)

        new_work = False
        changed = False
        with self.lock:
            if self.last_error:
                self.last_error = ""
                changed = True
            if self.loading:
                self.loading = False
                changed = True
            self.sessions = sessions

            prev_sid = str((self.active_session or {}).get("id") or "")
            next_sid = str((active or {}).get("id") or "")
            if prev_sid and next_sid and prev_sid != next_sid:
                self._save_current_session_locked()

            self.active_session = active
            if offset > 0 or reset:
                self.active_offset = offset

            if reset:
                # 若曾缓存过目标会话，复用既有译文避免切回时重复翻译闪烁
                prev_translated: dict[str, dict[str, Any]] = {}
                snap = self.session_cache.get(next_sid) if next_sid else None
                if snap:
                    for old_m in snap.get("messages") or []:
                        if old_m.get("status") == "done":
                            prev_translated[old_m["id"]] = old_m
                self.messages = []
                self.msg_index = {}
                self.active_plan_id = ""
                self.generation += 1
                changed = True
            else:
                prev_translated = {}

            if delta:
                for line in delta.splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    res = self._append_jsonl_row_locked(row)
                    if res:
                        changed = True
                        if res == "work":
                            new_work = True

            if prev_translated:
                for m in self.messages:
                    old = prev_translated.get(m["id"])
                    if old and old.get("source") == m.get("source") and m.get("status") == "pending":
                        m["translation"] = old.get("translation", "")
                        if old.get("structured_tr") is not None:
                            m["structured_tr"] = old["structured_tr"]
                        m["status"] = "done"

            if len(self.messages) > MAX_MESSAGES:
                self._trim_messages_locked()

            if next_sid:
                self._save_current_session_locked()

            if req_id > self.acked_req_id:
                self.acked_req_id = req_id
            self.switch_cond.notify_all()

            if changed:
                self._notify_change_locked()

        if new_work:
            self.wake_translate.set()

    def _trim_messages_locked(self) -> None:
        # 优先淘汰最早的普通工具调用与思考过程，避免密集工具调用把正文、任务队列和选项卡片挤出窗口
        excess = len(self.messages) - MAX_MESSAGES
        if excess <= 0:
            return
        drop_indices: set[int] = set()
        for idx, m in enumerate(self.messages):
            if len(drop_indices) >= excess:
                break
            if m["kind"] in ("tool", "thinking"):
                drop_indices.add(idx)
        if len(drop_indices) < excess:
            for idx in range(len(self.messages)):
                if len(drop_indices) >= excess:
                    break
                if idx not in drop_indices:
                    drop_indices.add(idx)
        self.messages = [m for idx, m in enumerate(self.messages) if idx not in drop_indices]
        self.msg_index = {m["id"]: i for i, m in enumerate(self.messages)}
        if self.active_plan_id and self.active_plan_id not in self.msg_index:
            self.active_plan_id = ""

    def _append_jsonl_row_locked(self, row: dict[str, Any]) -> str:
        rtype = row.get("type")
        if rtype not in ("user", "assistant"):
            return ""
        if row.get("isMeta") or row.get("isSidechain"):
            return ""
        msg = row.get("message")
        if not isinstance(msg, dict):
            return ""
        content = msg.get("content")
        ts = row.get("timestamp") or ""
        uuid = row.get("uuid") or msg.get("id") or ""
        outcome = ""

        if rtype == "user":
            text = ""
            images = []
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                parts = []
                for idx, b in enumerate(content):
                    if not isinstance(b, dict):
                        continue
                    bt = b.get("type")
                    if bt == "tool_result":
                        tid = b.get("tool_use_id")
                        if tid and self._attach_tool_result_locked(tid, b):
                            outcome = outcome or "changed"
                    elif bt == "text" and isinstance(b.get("text"), str):
                        parts.append(b["text"])
                    elif bt == "image":
                        src = b.get("source") or {}
                        if src.get("type") == "base64" and src.get("data"):
                            images.append((idx, str(src.get("media_type") or "image/png"), str(src["data"])))
                text = "\n".join(parts)

            # 过滤 Claude 内部自动注入的非人类提示词（如上下文压缩续接），不再冒充用户发言
            if not is_auto_user_row(row, text):
                text = strip_internal_tags(text)
                if text:
                    mid = f"u:{uuid or hashlib.md5(text.encode()).hexdigest()[:12]}"
                    if self._upsert_message_locked(mid, "user", "text", text, ts):
                        outcome = "work"
                    else:
                        outcome = outcome or "changed"
                for idx, mtype, b64 in images:
                    mid = f"img:{uuid}:{idx}"
                    if self._upsert_image_locked(mid, "user", mtype, b64, ts):
                        outcome = "work"
        else:
            if not isinstance(content, list):
                return ""
            base_id = msg.get("id") or uuid
            for idx, block in enumerate(content):
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "text":
                    text = (block.get("text") or "").strip()
                    if not text:
                        continue
                    mid = f"a:{base_id}:text:{idx}"
                    if self._upsert_message_locked(mid, "assistant", "text", text, ts):
                        outcome = "work"
                    else:
                        outcome = outcome or "changed"
                elif btype == "thinking":
                    text = (block.get("thinking") or "").strip()
                    if not text:
                        continue
                    # Claude Desktop 的阶段进展播报（thinkingDisplay='updates' / narration）作为正文直接展示翻译
                    if is_narration_thinking(row, block):
                        mid = f"a:{base_id}:narration:{idx}"
                        if self._upsert_message_locked(mid, "assistant", "text", text, ts):
                            outcome = "work"
                        else:
                            outcome = outcome or "changed"
                    else:
                        mid = f"a:{base_id}:thinking:{idx}"
                        if self._upsert_message_locked(mid, "assistant", "thinking", text, ts):
                            outcome = "work"
                elif btype == "image":
                    src = block.get("source") or {}
                    if src.get("type") == "base64" and src.get("data"):
                        mid = f"img:{base_id}:{idx}"
                        if self._upsert_image_locked(mid, "assistant", str(src.get("media_type") or "image/png"), str(src["data"]), ts):
                            outcome = "work"
                elif btype == "tool_use":
                    tname = str(block.get("name") or "tool")
                    tid = str(block.get("id") or f"{base_id}:{idx}")
                    kind, title, body, want_tr, structured = format_tool_use(tname, block.get("input"))
                    if kind == "plan" and isinstance(structured, dict):
                        plan_res = self._upsert_plan_locked(f"t:{tid}", title, body, ts, structured)
                        if plan_res == "work":
                            outcome = "work"
                        elif plan_res:
                            outcome = outcome or "changed"
                        continue
                    mid = f"t:{tid}"
                    if self._upsert_message_locked(
                        mid,
                        "assistant",
                        kind,
                        body,
                        ts,
                        title=title,
                        translate_tool=want_tr,
                        structured=structured,
                    ):
                        outcome = "work"
                    else:
                        outcome = outcome or "changed"
        return outcome

    def _upsert_plan_locked(
        self, mid: str, title: str, body: str, ts: str, structured: dict[str, Any]
    ) -> str:
        mode = structured.get("mode")
        if mode == "delta":
            if not self.active_plan_id or self.active_plan_id not in self.msg_index:
                return ""
            plan_msg = self.messages[self.msg_index[self.active_plan_id]]
            plan_st = plan_msg.get("structured")
            if not isinstance(plan_st, dict):
                return ""
            items = plan_st.get("items") or []
            if not apply_plan_delta(items, structured):
                return ""
            # 同步状态到已翻译结构，避免重复调用翻译模型
            tr_st = plan_msg.get("structured_tr")
            if isinstance(tr_st, dict) and isinstance(tr_st.get("items"), list):
                for pos, it in enumerate(items):
                    if pos < len(tr_st["items"]):
                        tr_st["items"][pos]["status"] = it["status"]
            if ts:
                plan_msg["timestamp"] = ts
            return "changed"

        new_items = [dict(it) for it in (structured.get("items") or [])]
        new_intro = str(structured.get("intro") or "").strip()
        clean_struct = {"intro": new_intro, "items": new_items}

        # 若与当前活跃计划条目内容完全一致，仅原地更新状态避免刷屏
        if self.active_plan_id and self.active_plan_id in self.msg_index:
            prev_msg = self.messages[self.msg_index[self.active_plan_id]]
            prev_st = prev_msg.get("structured") or {}
            prev_items = prev_st.get("items") or []
            if [it.get("content") for it in prev_items] == [it.get("content") for it in new_items] and (
                not new_intro or new_intro == prev_st.get("intro")
            ):
                changed = False
                for pos, it in enumerate(new_items):
                    if prev_items[pos].get("status") != it["status"]:
                        prev_items[pos]["status"] = it["status"]
                        changed = True
                tr_st = prev_msg.get("structured_tr")
                if isinstance(tr_st, dict) and isinstance(tr_st.get("items"), list):
                    for pos, it in enumerate(new_items):
                        if pos < len(tr_st["items"]):
                            tr_st["items"][pos]["status"] = it["status"]
                if ts:
                    prev_msg["timestamp"] = ts
                return "changed" if changed else ""

        self.active_plan_id = mid
        started = self._upsert_message_locked(
            mid,
            "assistant",
            "plan",
            body,
            ts,
            title=title,
            translate_tool=True,
            structured=clean_struct,
        )
        return "work" if started else "changed"

    def _attach_tool_result_locked(self, tool_use_id: str, block: dict[str, Any]) -> bool:
        mid = f"t:{tool_use_id}"
        idx = self.msg_index.get(mid)
        if idx is None:
            return False
        raw = block.get("content")
        text = ""
        thumbs: list[str] = []
        if isinstance(raw, str):
            text = raw.strip()
        elif isinstance(raw, list):
            parts = []
            for b in raw:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if bt == "text" and isinstance(b.get("text"), str):
                    parts.append(b["text"])
                elif bt == "image_thumb" and isinstance(b.get("uri"), str) and len(thumbs) < 6:
                    thumbs.append(b["uri"])
            text = "\n".join(parts).strip()

        item = self.messages[idx]
        changed = False
        if text:
            if len(text) > 500:
                text = text[:500] + "\n..."
            if item.get("tool_result") != text:
                item["tool_result"] = text
                item["tool_is_error"] = bool(block.get("is_error"))
                changed = True
        if thumbs and item.get("tool_thumbs") != thumbs:
            item["tool_thumbs"] = thumbs
            changed = True
        if item.get("kind") == "subagent":
            for key in ("structured", "structured_tr"):
                st_obj = item.get(key)
                if isinstance(st_obj, dict) and not st_obj.get("done"):
                    st_obj["done"] = True
                    changed = True
        return changed

    def _upsert_image_locked(self, mid: str, role: str, media_type: str, b64: str, ts: str) -> bool:
        if mid in self.msg_index:
            return False
        # 控制内存中保留的缩略预览大小，大图做压缩防止浮窗传输超限
        thumb_uri = ""
        try:
            raw_bytes = base64.b64decode(b64)
            from PIL import Image

            im = Image.open(io.BytesIO(raw_bytes))
            im.thumbnail((520, 420))
            buf = io.BytesIO()
            im.convert("RGB").save(buf, format="JPEG", quality=72)
            thumb_uri = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception:
            if len(b64) < 120_000:
                thumb_uri = f"data:{media_type};base64,{b64}"

        status = "pending" if self.translate_images else "skipped"
        item = {
            "id": mid,
            "role": role,
            "kind": "image",
            "title": "图片内文字翻译",
            "source": "",
            "translation": "",
            "image_thumb": thumb_uri,
            "image_b64": b64 if len(b64) < 2_500_000 else "",
            "image_mime": media_type,
            "tool_result": "",
            "tool_is_error": False,
            "tool_thumbs": [],
            "structured": None,
            "structured_tr": None,
            "status": status,
            "error": "",
            "timestamp": ts,
            "translate_tool": False,
        }
        self.msg_index[mid] = len(self.messages)
        self.messages.append(item)
        return status == "pending"

    def _upsert_message_locked(
        self,
        mid: str,
        role: str,
        kind: str,
        source: str,
        ts: str,
        *,
        title: str = "",
        translate_tool: bool = False,
        structured: dict[str, Any] | None = None,
    ) -> bool:
        existing_idx = self.msg_index.get(mid)
        if existing_idx is not None:
            item = self.messages[existing_idx]
            if item["source"] == source:
                return False
            item["source"] = source
            item["status"] = "pending"
            item["translation"] = ""
            item["structured"] = structured
            item["structured_tr"] = None
            item["error"] = ""
            item["timestamp"] = ts or item["timestamp"]
            if title:
                item["title"] = title
            return True

        status = "pending"
        translation = ""
        if kind == "tool" and not translate_tool:
            status = "done"
            translation = source
        elif kind == "subagent" and not translate_tool:
            status = "done"
            translation = source
        elif kind not in ("wrap_up", "plan", "subagent") and not needs_translation(source, self.target_en):
            status = "done"
            translation = source
        elif role == "user" and not self.translate_user:
            status = "skipped"
        elif kind == "thinking" and not self.show_thinking:
            status = "skipped"
        elif kind == "tool" and not self.show_tools:
            status = "skipped"

        item = {
            "id": mid,
            "role": role,
            "kind": kind,
            "title": title,
            "source": source,
            "translation": translation,
            "image_thumb": "",
            "image_b64": "",
            "image_mime": "",
            "tool_result": "",
            "tool_is_error": False,
            "tool_thumbs": [],
            "structured": structured,
            "structured_tr": None,
            "status": status,
            "error": "",
            "timestamp": ts,
            "translate_tool": translate_tool,
        }
        self.msg_index[mid] = len(self.messages)
        self.messages.append(item)
        return status == "pending"

    def _next_pending_job(self) -> tuple[int, str, str] | None:
        with self.lock:
            if self.paused:
                return None
            # 优先级：最新正文、任务队列、选项卡片与子代理 > 工具与图片 > 思考过程
            for preferred in ("text", "plan", "wrap_up", "subagent", "tool", "image", "thinking"):
                for item in reversed(self.messages):
                    if item["kind"] != preferred:
                        continue
                    if item["role"] == "user" and not self.translate_user:
                        continue
                    if item["kind"] == "thinking" and not self.show_thinking:
                        continue
                    if item["kind"] == "tool" and not self.show_tools:
                        continue
                    if item["kind"] == "image" and not self.translate_images:
                        continue
                    if item["status"] == "pending":
                        item["status"] = "streaming"
                        item["error"] = ""
                        self._notify_change_locked()
                        return self.generation, item["id"], item["kind"]
        return None

    def _update_item(
        self,
        gen: int,
        mid: str,
        *,
        source: str | None = None,
        translation: str | None = None,
        structured_tr: dict[str, Any] | None = None,
        status: str | None = None,
        error: str | None = None,
        clear_b64: bool = False,
    ) -> None:
        with self.lock:
            if gen != self.generation:
                return
            idx = self.msg_index.get(mid)
            if idx is None:
                return
            item = self.messages[idx]
            if source is not None:
                item["source"] = source
            if translation is not None:
                item["translation"] = translation
            if structured_tr is not None:
                item["structured_tr"] = structured_tr
            if status is not None:
                item["status"] = status
            if error is not None:
                item["error"] = error
            if clear_b64:
                item["image_b64"] = ""
            self._notify_change_locked()

    def _stream_chunk_local(self, text: str, on_delta) -> str:
        lang_map = {
            "Simplified Chinese": "Chinese",
            "Traditional Chinese": "Traditional Chinese",
            "English": "English",
        }
        lang = lang_map.get(self.target_en, "Chinese")
        prompt = f"Translate the following segment into {lang}, without additional explanation.\n\n{text}"
        payload = {
            "model": LOCAL_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.1,
            "stream": True,
            "max_tokens": min(1100, max(96, len(text) * 2)),
        }
        conn = http.client.HTTPConnection(LOCAL_HOST, LOCAL_PORT, timeout=40)
        try:
            conn.request(
                "POST",
                "/v1/chat/completions",
                json.dumps(payload).encode("utf-8"),
                {"Content-Type": "application/json"},
            )
            res = conn.getresponse()
            if res.status != 200:
                raise RuntimeError(f"本地模型返回 HTTP {res.status}")
            buf: list[str] = []
            for raw in res:
                if self.stop_event.is_set():
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data: "):
                    continue
                body = line[6:].strip()
                if body == "[DONE]":
                    break
                try:
                    obj = json.loads(body)
                except ValueError:
                    continue
                delta = obj.get("choices", [{}])[0].get("delta", {}).get("content")
                if delta:
                    buf.append(delta)
                    on_delta("".join(buf))
            return "".join(buf).strip()
        except ConnectionRefusedError as exc:
            raise RuntimeError(
                f"本地翻译服务（{LOCAL_HOST}:{LOCAL_PORT}）未启动，请先启动本地模型服务或在设置中切换云端协议"
            ) from exc
        except TimeoutError as exc:
            raise RuntimeError(f"本地翻译服务（{LOCAL_HOST}:{LOCAL_PORT}）响应超时") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise RuntimeError(f"本地翻译服务（{LOCAL_HOST}:{LOCAL_PORT}）连接失败：{exc}") from exc
        finally:
            conn.close()

    def _stream_chunk_openai(self, text: str, on_delta) -> str:
        if not self.api_key:
            raise RuntimeError("尚未填写 OpenAI 协议 API 密钥")
        endpoint = self.api_base
        if not endpoint.endswith("/chat/completions"):
            endpoint = endpoint.rstrip("/") + "/chat/completions"

        system_prompt = (
            f"You are a precise technical translator. Translate into natural {self.target_en}. "
            "Output ONLY the translation without extra commentary. "
            "Preserve inline Markdown (**bold**, [text]([[C0]]), `code`) and keep placeholders [[C0]], [[C1]] exactly unchanged."
        )
        payload = {
            "model": self.api_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": text},
            ],
            "temperature": 0.1,
            "stream": True,
        }
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "Accept": "text/event-stream",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                buf: list[str] = []
                for raw in resp:
                    if self.stop_event.is_set():
                        break
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data: "):
                        continue
                    body = line[6:].strip()
                    if body == "[DONE]":
                        break
                    try:
                        obj = json.loads(body)
                    except ValueError:
                        continue
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta", {}).get("content")
                    if delta:
                        buf.append(delta)
                        on_delta("".join(buf))
                return "".join(buf).strip()
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"OpenAI 接口返回 HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError("OpenAI 接口连接失败") from exc

    def _stream_chunk_anthropic(self, text: str, on_delta) -> str:
        if not self.api_key:
            raise RuntimeError("尚未填写 Anthropic 协议 API 密钥")
        base = self.api_base.rstrip("/")
        if base.endswith("/messages"):
            endpoint = base
        elif base.endswith("/v1"):
            endpoint = base + "/messages"
        else:
            endpoint = base + "/v1/messages"

        system_prompt = (
            f"You are a precise technical translator. Translate into natural {self.target_en}. "
            "Output ONLY the translation without extra commentary. "
            "Preserve inline Markdown (**bold**, [text]([[C0]]), `code`) and keep placeholders [[C0]], [[C1]] exactly unchanged."
        )
        payload = {
            "model": self.api_model,
            "max_tokens": 4096,
            "temperature": 0.1,
            "stream": True,
            "system": system_prompt,
            "messages": [{"role": "user", "content": text}],
        }
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "Accept": "text/event-stream",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                buf: list[str] = []
                for raw in resp:
                    if self.stop_event.is_set():
                        break
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data: "):
                        continue
                    body = line[6:].strip()
                    if not body or body == "[DONE]":
                        continue
                    try:
                        obj = json.loads(body)
                    except ValueError:
                        continue
                    if obj.get("type") == "content_block_delta":
                        delta = obj.get("delta") or {}
                        if delta.get("type") == "text_delta" and delta.get("text"):
                            buf.append(delta["text"])
                            on_delta("".join(buf))
                    elif obj.get("type") == "error":
                        msg = (obj.get("error") or {}).get("message") or "stream error"
                        raise RuntimeError(f"Anthropic 错误：{msg[:80]}")
                return "".join(buf).strip()
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Anthropic 接口返回 HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError("Anthropic 接口连接失败") from exc

    def _translate_one_segment(self, text: str, on_delta) -> str:
        if not needs_translation(text, self.target_en):
            return text
        protected, saved = protect_inline_tokens(text)
        ckey = self._cache_key(protected)
        cached = self._cache_get(ckey)
        if cached is not None:
            return restore_inline_tokens(cached, saved)

        def wrapped_delta(partial: str) -> None:
            on_delta(restore_inline_tokens(partial, saved))

        if self.engine == "openai":
            translated = self._stream_chunk_openai(protected, wrapped_delta)
        elif self.engine == "anthropic":
            translated = self._stream_chunk_anthropic(protected, wrapped_delta)
        else:
            translated = self._stream_chunk_local(protected, wrapped_delta)

        if not translated:
            translated = protected
        self._cache_put(ckey, translated)
        return restore_inline_tokens(translated, saved)

    def _translate_structured_line(self, line: str, on_delta) -> str:
        """
        1:1 保留单行 Markdown 结构外壳（缩进、标题 #、有序编号 3./4./5.、无序圆点 - 、任务框 - [x] 、引用 > 、整行粗体 **...**、项首粗体 **Lead:**）。
        只翻译纯自然语言部分，再精确套回原外壳！
        """
        if re.fullmatch(r"\s*(?:-{3,}|\*{3,}|_{3,})\s*", line):
            return line

        # 提取行首 Markdown 结构前缀
        m = re.match(r"^(\s*(?:#{1,6}\s+|>\s?|[-*+•]\s+(?:\[[ xX]\]\s+)?|\d+[.)]\s+)?)(.*)$", line)
        prefix, rest = (m.group(1), m.group(2)) if m else ("", line)
        rest_s = rest.strip()
        if not rest_s:
            return line

        # 情况 1：整行加粗标题，如 **What I'd do first**
        bold_whole = re.fullmatch(r"\*\*([^*\n]+)\*\*", rest_s)
        if bold_whole:
            tr = self._translate_one_segment(bold_whole.group(1), lambda p: on_delta(f"{prefix}**{p}**"))
            return f"{prefix}**{tr}**"

        # 情况 2：项首粗体小标题 + 正文，如 **Your side:** get the 3.0.0 work... 或 **One slow receiver.** They are...
        bold_lead = re.match(r"^\*\*([^*\n]+)\*\*(\s*[:：]?\s*)(.+)$", rest_s)
        if bold_lead:
            lead_txt, sep, tail_txt = bold_lead.group(1), bold_lead.group(2), bold_lead.group(3)
            # 仅在含英文字母时分别翻译小标题和正文，确保粗体边界永不丢失
            tr_lead = self._translate_one_segment(lead_txt, lambda p: on_delta(f"{prefix}**{p}**{sep}"))
            # 规范中英文冒号视觉
            nice_sep = "：" if (":" in sep and self.target_en != "English") else (sep or " ")
            tr_tail = self._translate_one_segment(
                tail_txt, lambda p: on_delta(f"{prefix}**{tr_lead}**{nice_sep}{p}")
            )
            return f"{prefix}**{tr_lead}**{nice_sep}{tr_tail}"

        # 情况 3：普通结构行
        tr_body = self._translate_one_segment(rest_s, lambda p: on_delta(f"{prefix}{p}"))
        return f"{prefix}{tr_body}"

    def _translate_table_block(self, gen: int, mid: str, completed_parts: list[str], table_text: str) -> str:
        if self.engine in ("openai", "anthropic"):
            prefix = "\n".join(completed_parts) + ("\n" if completed_parts else "")
            return self._translate_one_segment(
                table_text,
                lambda partial: self._update_item(gen, mid, translation=prefix + partial),
            )
        out_lines: list[str] = []
        prefix = "\n".join(completed_parts) + ("\n" if completed_parts else "")
        for line in table_text.split("\n"):
            if gen != self.generation or self.stop_event.is_set():
                return "\n".join(out_lines)
            if is_table_sep(line):
                out_lines.append(line)
                continue
            stripped = line.strip()
            has_lead = stripped.startswith("|")
            has_trail = stripped.endswith("|")
            cells = stripped.strip("|").split("|")
            new_cells = []
            for cell in cells:
                c = cell.strip()
                if c and needs_translation(c, self.target_en):
                    tr = self._translate_one_segment(c, lambda _p: None).replace("\n", " ").replace("|", "\\|")
                    new_cells.append(f" {tr} ")
                else:
                    new_cells.append(f" {c} " if c else " ")
            rebuilt = ("|" if has_lead else "") + "|".join(new_cells) + ("|" if has_trail else "")
            out_lines.append(rebuilt)
            self._update_item(gen, mid, translation=prefix + "\n".join(out_lines))
        return "\n".join(out_lines)

    def _translate_subagent(self, gen: int, mid: str, structured: dict[str, Any]) -> None:
        try:
            desc = str(structured.get("desc") or "").strip()
            tr_desc = (
                self._translate_one_segment(
                    desc,
                    lambda p: self._update_item(
                        gen, mid, structured_tr={**structured, "desc": p}
                    ),
                )
                if desc
                else ""
            )
            with self.lock:
                self.engine_ready = True
                idx = self.msg_index.get(mid)
                latest_done = bool(((self.messages[idx].get("structured") or {}).get("done")) if idx is not None else structured.get("done"))
            tr_obj = {**structured, "desc": tr_desc or desc, "done": latest_done}
            self._update_item(gen, mid, translation=tr_obj["desc"], structured_tr=tr_obj, status="done", error="")
        except Exception as exc:
            with self.lock:
                self.engine_ready = False
            self._update_item(gen, mid, status="error", error=str(exc)[:180])

    def _translate_plan(self, gen: int, mid: str, structured: dict[str, Any]) -> None:
        raw_items = list(structured.get("items") or [])
        tr_obj: dict[str, Any] = {"intro": "", "items": []}

        def sync_latest_statuses(items_tr: list[dict[str, Any]]) -> list[dict[str, Any]]:
            # 读取最新状态，避免翻译耗时期间收到的增量状态推进被旧快照覆盖
            with self.lock:
                idx = self.msg_index.get(mid)
                latest_items = (
                    ((self.messages[idx].get("structured") or {}).get("items") or [])
                    if idx is not None and gen == self.generation
                    else []
                )
            merged = []
            for pos, it in enumerate(items_tr):
                cur_status = latest_items[pos]["status"] if pos < len(latest_items) else it["status"]
                merged.append({"content": it["content"], "status": cur_status})
            return merged

        try:
            intro = str(structured.get("intro") or "").strip()
            if intro:
                tr_obj["intro"] = self._translate_one_segment(
                    intro,
                    lambda p: self._update_item(
                        gen, mid, structured_tr={"intro": p, "items": sync_latest_statuses(tr_obj["items"])}
                    ),
                )
                self._update_item(
                    gen, mid, structured_tr={"intro": tr_obj["intro"], "items": sync_latest_statuses(tr_obj["items"])}
                )
            tr_items: list[dict[str, Any]] = []
            for it in raw_items:
                if gen != self.generation or self.stop_event.is_set():
                    return
                src_content = str(it.get("content") or "").strip()
                st_val = str(it.get("status") or "pending")
                if not src_content:
                    continue
                tr_text = self._translate_one_segment(
                    src_content,
                    lambda p, prev=list(tr_items), s=st_val: self._update_item(
                        gen,
                        mid,
                        structured_tr={
                            "intro": tr_obj["intro"],
                            "items": sync_latest_statuses(prev + [{"content": p, "status": s}]),
                        },
                    ),
                )
                tr_items.append({"content": tr_text, "status": st_val})
                tr_obj["items"] = sync_latest_statuses(tr_items)
                self._update_item(gen, mid, structured_tr=dict(tr_obj))
            with self.lock:
                self.engine_ready = True
            final_items = sync_latest_statuses(tr_items)
            tr_obj["items"] = final_items
            summary = "\n".join(filter(None, [tr_obj["intro"]] + [it["content"] for it in final_items]))
            self._update_item(gen, mid, translation=summary, structured_tr=tr_obj, status="done", error="")
        except Exception as exc:
            with self.lock:
                self.engine_ready = False
            self._update_item(gen, mid, status="error", error=str(exc)[:180])

    def _translate_wrap_up(self, gen: int, mid: str, structured: dict[str, Any]) -> None:
        tr_obj: dict[str, Any] = {"recap": "", "ask": "", "actions": []}
        try:
            recap = structured.get("recap") or ""
            ask = structured.get("ask") or ""
            if recap:
                tr_obj["recap"] = self._translate_one_segment(
                    recap, lambda p: self._update_item(gen, mid, structured_tr={**tr_obj, "recap": p})
                )
                self._update_item(gen, mid, structured_tr=dict(tr_obj))
            if ask:
                tr_obj["ask"] = self._translate_one_segment(
                    ask, lambda p: self._update_item(gen, mid, structured_tr={**tr_obj, "ask": p})
                )
                self._update_item(gen, mid, structured_tr=dict(tr_obj))
            tr_actions = []
            for act in structured.get("actions") or []:
                lbl = self._translate_one_segment(act.get("label") or "", lambda _p: None)
                desc = self._translate_one_segment(act.get("desc") or "", lambda _p: None)
                tr_actions.append({
                    "letter": act.get("letter") or "",
                    "label": lbl,
                    "desc": desc,
                    "recommended": bool(act.get("recommended")),
                })
                tr_obj["actions"] = list(tr_actions)
                self._update_item(gen, mid, structured_tr=dict(tr_obj))
            with self.lock:
                self.engine_ready = True
            summary_txt = "\n".join(filter(None, [tr_obj["recap"], tr_obj["ask"]]))
            self._update_item(gen, mid, translation=summary_txt, structured_tr=tr_obj, status="done", error="")
        except Exception as exc:
            with self.lock:
                self.engine_ready = False
            self._update_item(gen, mid, status="error", error=str(exc)[:180])

    def _translate_image(self, gen: int, mid: str, b64: str) -> None:
        try:
            if not b64:
                self._update_item(gen, mid, translation="图片过大，已跳过文字识别。", status="done", clear_b64=True)
                return
            raw_bytes = base64.b64decode(b64)
            ocr_text = OCR_ENGINE.extract_text(raw_bytes)
            if not ocr_text:
                self._update_item(gen, mid, source="", translation="未在图片中检测到可识别的文字。", status="done", clear_b64=True)
                return
            self._update_item(gen, mid, source=ocr_text)
            if not needs_translation(ocr_text, self.target_en):
                self._update_item(gen, mid, translation=ocr_text, status="done", clear_b64=True)
                return
            tr = self._translate_one_segment(ocr_text, lambda p: self._update_item(gen, mid, translation=p))
            with self.lock:
                self.engine_ready = True
            self._update_item(gen, mid, translation=tr, status="done", error="", clear_b64=True)
        except Exception as exc:
            self._update_item(gen, mid, status="error", error=str(exc)[:160], clear_b64=True)

    def _translate_markdown_message(self, gen: int, mid: str, source: str) -> None:
        blocks = split_markdown_blocks(source)
        completed: list[str] = []
        try:
            for btype, btext in blocks:
                if gen != self.generation or self.stop_event.is_set():
                    return
                prefix = "\n".join(completed) + ("\n" if completed else "")

                if btype == "blank":
                    completed.append("")
                    continue
                if btype == "code":
                    completed.append(btext)
                    self._update_item(gen, mid, translation="\n".join(completed))
                    continue
                if btype == "table":
                    tr_tbl = self._translate_table_block(gen, mid, completed, btext)
                    completed.append(tr_tbl)
                    self._update_item(gen, mid, translation="\n".join(completed))
                    continue
                if btype == "line_struct":
                    tr_line = self._translate_structured_line(
                        btext, lambda p, pfx=prefix: self._update_item(gen, mid, translation=pfx + p)
                    )
                    completed.append(tr_line)
                    self._update_item(gen, mid, translation="\n".join(completed))
                    continue

                # 普通自然段：若超长按句子切分流式翻
                if len(btext) <= 650:
                    tr_p = self._translate_one_segment(
                        btext, lambda p, pfx=prefix: self._update_item(gen, mid, translation=pfx + p)
                    )
                    completed.append(tr_p)
                    self._update_item(gen, mid, translation="\n".join(completed))
                else:
                    sub_done: list[str] = []
                    for sub in re.split(r"(?<=[.!?])\s+(?=[A-Z*`\[])", btext):
                        if gen != self.generation or self.stop_event.is_set():
                            return
                        sub_pfx = prefix + (" ".join(sub_done) + " " if sub_done else "")
                        tr_s = self._translate_one_segment(
                            sub, lambda p, sp=sub_pfx: self._update_item(gen, mid, translation=sp + p)
                        )
                        sub_done.append(tr_s)
                        self._update_item(gen, mid, translation=prefix + " ".join(sub_done))
                    completed.append(" ".join(sub_done))

            with self.lock:
                self.engine_ready = True
            self._update_item(gen, mid, translation="\n".join(completed), status="done", error="")
        except Exception as exc:
            with self.lock:
                self.engine_ready = False
            self._update_item(gen, mid, status="error", error=str(exc)[:180])

    def _translate_loop(self) -> None:
        while not self.stop_event.is_set():
            job = self._next_pending_job()
            if job is None:
                self.wake_translate.wait(0.35)
                self.wake_translate.clear()
                continue
            gen, mid, kind = job
            with self.lock:
                idx = self.msg_index.get(mid)
                if idx is None or gen != self.generation:
                    continue
                item = dict(self.messages[idx])
            if kind == "wrap_up" and item.get("structured"):
                self._translate_wrap_up(gen, mid, item["structured"])
            elif kind == "plan" and item.get("structured"):
                self._translate_plan(gen, mid, item["structured"])
            elif kind == "subagent" and item.get("structured"):
                self._translate_subagent(gen, mid, item["structured"])
            elif kind == "image":
                self._translate_image(gen, mid, item.get("image_b64") or "")
            else:
                self._translate_markdown_message(gen, mid, item["source"])

    def get_state(self, requested_session: str | None = None) -> dict[str, Any]:
        with self.lock:
            if requested_session is not None and requested_session != self.selected_session_id:
                self.selected_session_id = requested_session
                self._send_watcher_cmd({"session_id": requested_session})

            visible = []
            has_active_jobs = False
            for m in self.messages:
                if m["kind"] == "thinking" and not self.show_thinking:
                    continue
                if m["kind"] == "tool" and not self.show_tools and not m.get("tool_thumbs"):
                    continue
                if m["kind"] == "image" and not self.translate_images:
                    continue
                if m["status"] in ("pending", "streaming"):
                    has_active_jobs = True
                visible.append({k: v for k, v in m.items() if k not in ("translate_tool", "image_b64", "image_mime")})

            if self.engine == "openai":
                engine_label = f"OpenAI · {self.api_model}"
            elif self.engine == "anthropic":
                engine_label = f"Anthropic · {self.api_model}"
            else:
                engine_label = f"本地 · {LOCAL_MODEL}"

            needs_key = self.engine in ("openai", "anthropic") and not self.api_key
            return {
                "engine": self.engine,
                "engine_label": engine_label,
                "engine_ready": self.engine_ready and not needs_key,
                "needs_api_key": needs_key,
                "loading": self.loading,
                "target_lang": self.target_label,
                "paused": self.paused,
                "show_thinking": self.show_thinking,
                "show_tools": self.show_tools,
                "translate_images": self.translate_images,
                "translate_user": self.translate_user,
                "selected_session_id": self.selected_session_id,
                "active_session": {
                    "id": self.active_session["id"],
                    "title": self.active_session["title"],
                    "project": self.active_session["project"],
                    "mtime_ms": self.active_session["mtime_ms"],
                }
                if self.active_session
                else None,
                "sessions": list(self.sessions),
                "messages": visible,
                "has_active_jobs": has_active_jobs,
                "companion_url": self.companion_url,
                "error": self.last_error,
            }

    def select_session(self, session_id: str) -> dict[str, Any]:
        sid = (session_id or "").strip()
        with self.lock:
            self._save_current_session_locked()
            self.selected_session_id = sid
            target_sid = sid or (self.sessions[0]["id"] if self.sessions else "")
            self.last_req_id += 1
            req_id = self.last_req_id
            restored_offset = self._restore_session_locked(target_sid) if target_sid else 0
            if restored_offset > 0:
                # 命中内存快照：0ms 立即展示既有译文，后台增量续读新消息
                self._notify_change_locked()
                cmd = {"session_id": sid, "hint_session_id": target_sid, "offset": restored_offset, "req_id": req_id}
                self._send_watcher_cmd(cmd)
            else:
                self.messages = []
                self.msg_index = {}
                self.active_plan_id = ""
                self.active_offset = 0
                self.loading = True
                self.generation += 1
                self._notify_change_locked()
                self._send_watcher_cmd({"session_id": sid, "offset": 0, "req_id": req_id})
                self.switch_cond.wait_for(lambda: self.acked_req_id >= req_id or self.stop_event.is_set(), timeout=1.2)
        return self.get_state()

    def set_options(self, args: dict[str, Any]) -> dict[str, Any]:
        trigger = False
        with self.lock:
            if "paused" in args:
                self.paused = bool(args["paused"])
                if not self.paused:
                    trigger = True
            if "show_thinking" in args:
                self.show_thinking = bool(args["show_thinking"])
                if self.show_thinking:
                    for m in self.messages:
                        if m["kind"] == "thinking" and m["status"] == "skipped":
                            m["status"] = "pending"
                            trigger = True
            if "show_tools" in args:
                self.show_tools = bool(args["show_tools"])
                if self.show_tools:
                    for m in self.messages:
                        if m["kind"] == "tool" and m["status"] == "skipped" and m.get("translate_tool"):
                            m["status"] = "pending"
                            trigger = True
            if "translate_images" in args:
                self.translate_images = bool(args["translate_images"])
                if self.translate_images:
                    for m in self.messages:
                        if m["kind"] == "image" and m["status"] == "skipped":
                            m["status"] = "pending"
                            trigger = True
            if "translate_user" in args:
                self.translate_user = bool(args["translate_user"])
                if self.translate_user:
                    for m in self.messages:
                        if m["role"] == "user" and m["status"] == "skipped":
                            m["status"] = "pending"
                            trigger = True
            if args.get("retry_errors"):
                for m in self.messages:
                    if m["status"] == "error":
                        m["status"] = "pending"
                        m["error"] = ""
                        trigger = True
            self._notify_change_locked()
        if trigger:
            self.wake_translate.set()
        return self.get_state()

    def clear_cache(self) -> dict[str, Any]:
        with self.lock:
            self.cache.clear()
            self.session_cache.clear()
            self.generation += 1
            for m in self.messages:
                if m["kind"] in ("tool", "subagent") and not m.get("translate_tool"):
                    m["status"] = "done"
                    m["translation"] = m["source"]
                elif m["kind"] == "image":
                    continue
                elif m["kind"] not in ("wrap_up", "plan", "subagent") and not needs_translation(m["source"], self.target_en):
                    m["status"] = "done"
                    m["translation"] = m["source"]
                elif (
                    (m["role"] == "user" and not self.translate_user)
                    or (m["kind"] == "thinking" and not self.show_thinking)
                    or (m["kind"] == "tool" and not self.show_tools)
                ):
                    m["status"] = "skipped"
                    m["translation"] = ""
                    m["structured_tr"] = None
                else:
                    m["status"] = "pending"
                    m["translation"] = ""
                    m["structured_tr"] = None
                    m["error"] = ""
            self._notify_change_locked()
        self.wake_translate.set()
        return self.get_state()


STATE: TranslatorState | None = None


def get_translator() -> TranslatorState:
    global STATE
    if STATE is None:
        STATE = TranslatorState()
    return STATE


def ok_json(payload: Any) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}


def err_result(message: str) -> dict[str, Any]:
    return {"isError": True, "content": [{"type": "text", "text": message}]}


def handle_tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    st = get_translator()
    args = args or {}
    if name == "translator_get_state":
        return ok_json(st.get_state(args.get("session_id")))
    if name == "translator_select_session":
        return ok_json(st.select_session(str(args.get("session_id") or "")))
    if name == "translator_set_options":
        return ok_json(st.set_options(args))
    if name == "translator_clear_cache":
        return ok_json(st.clear_cache())
    return err_result(f"unknown tool: {name}")


def answer(message: dict[str, Any]) -> dict[str, Any] | None:
    method = message.get("method")
    params = message.get("params") or {}
    if method == "initialize":
        get_translator()
        return {
            "protocolVersion": params.get("protocolVersion", "2024-11-05"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "live-translator", "version": "0.3.0"},
        }
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        return handle_tool_call(params.get("name", ""), params.get("arguments") or {})
    if method == "ping":
        return {}
    return None


def main() -> None:
    try:
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                request = json.loads(line)
            except ValueError:
                continue
            if "id" not in request:
                continue
            result = answer(request)
            reply: dict[str, Any] = {"jsonrpc": "2.0", "id": request["id"]}
            if result is None:
                reply["error"] = {"code": -32601, "message": "method not found"}
            else:
                reply["result"] = result
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    finally:
        if STATE is not None:
            STATE.stop_event.set()
            if STATE.watcher_proc and STATE.watcher_proc.poll() is None:
                STATE.watcher_proc.terminate()


if __name__ == "__main__":
    main()
