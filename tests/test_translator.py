"""Unit tests for live-translator Markdown 1:1 preservation, wrap_up cards, and 3-protocol SSE."""

from __future__ import annotations

import base64
import collections
import http.server
import json
import pathlib
import socket
import sys
import threading
import unittest

PLUGIN_DIR = pathlib.Path(__file__).resolve().parents[1] / "plugins/live-translator"
sys.path.insert(0, str(PLUGIN_DIR))
import server  # noqa: E402


def make_isolated_state(engine: str = "local") -> server.TranslatorState:
    st = server.TranslatorState.__new__(server.TranslatorState)
    st.lock = threading.Lock()
    st.engine = engine
    st.api_base = ""
    st.api_model = "test-model"
    st.api_key = ""
    st.target_label, st.target_en = "简体中文", "Simplified Chinese"
    st.translate_user = False
    st.show_thinking = True
    st.show_tools = True
    st.translate_images = True
    st.paused = False
    st.messages = []
    st.msg_index = {}
    st.active_plan_id = ""
    st.active_offset = 0
    st.session_cache = collections.OrderedDict()
    st.loading = False
    st.switch_cond = threading.Condition(st.lock)
    st.last_req_id = 0
    st.acked_req_id = 0
    st.watcher_proc = None
    st.cache = collections.OrderedDict()
    st.selected_session_id = ""
    st.sessions = []
    st.active_session = None
    st.last_error = ""
    st.companion_url = ""
    st.engine_ready = True
    st.generation = 1
    st.state_version = 0
    st.sse_clients = []
    st.stop_event = threading.Event()
    st.wake_translate = threading.Event()
    return st


class LiveTranslatorTests(unittest.TestCase):
    def test_markdown_block_splitting(self) -> None:
        md = (
            "## Summary\n\n"
            "3. **First item.** Body text.\n"
            "4. **Second item.** More text.\n\n"
            "| Name | Status |\n"
            "| --- | --- |\n"
            "| DB | Ready |\n\n"
            "```python\n"
            "print(1)\n"
            "```\n\n"
            "- **Side A:** check `mvn test`."
        )
        blocks = server.split_markdown_blocks(md)
        kinds = [k for k, _ in blocks if k != "blank"]
        self.assertEqual(kinds, ["line_struct", "line_struct", "line_struct", "table", "code", "line_struct"])

    def test_inline_link_and_code_protection(self) -> None:
        src = "Review [CallbackSender](src/main/CallbackSender.java) and [refactor guides](docs/guide.md) with `mvn test`."
        prot, saved = server.protect_inline_tokens(src)
        # 标识符链接整段保护，自然语言链接仅保护路径
        self.assertIn("[refactor guides](", prot)
        self.assertNotIn("src/main/CallbackSender.java", prot)
        self.assertNotIn("docs/guide.md", prot)
        self.assertNotIn("`mvn test`", prot)
        restored = server.restore_inline_tokens(prot.replace("refactor guides", "重构指南"), saved)
        self.assertIn("[CallbackSender](src/main/CallbackSender.java)", restored)
        self.assertIn("[重构指南](docs/guide.md)", restored)
        self.assertIn("`mvn test`", restored)

    def test_structured_line_preserves_numbering_and_bold(self) -> None:
        st = make_isolated_state("openai")
        st._translate_one_segment = lambda txt, _cb: f"ZH({txt})"  # type: ignore[method-assign]
        out1 = st._translate_structured_line("4. **Slow receiver.** Delays callbacks.", lambda _p: None)
        self.assertTrue(out1.startswith("4. **ZH(Slow receiver.)**"))
        out2 = st._translate_structured_line("- **Your side:** check alerts.", lambda _p: None)
        self.assertTrue(out2.startswith("- **ZH(Your side:)**"))
        out3 = st._translate_structured_line("**What I'd do first**", lambda _p: None)
        self.assertEqual(out3, "**ZH(What I'd do first)**")

    def test_wrap_up_tool_formatting(self) -> None:
        kind, title, _body, want_tr, structured = server.format_tool_use(
            "mcp__ccd_turn__wrap_up",
            {
                "recap": "Reviewed both repos.",
                "ask": "Which part next?",
                "actions": [
                    {"label": "Plan fixes", "description": "Draft plan", "recommended": True},
                    {"label": "Write tests", "description": "Add edge cases"},
                ],
            },
        )
        self.assertEqual(kind, "wrap_up")
        self.assertTrue(want_tr)
        assert structured is not None
        self.assertEqual([a["letter"] for a in structured["actions"]], ["A", "B"])
        self.assertTrue(structured["actions"][0]["recommended"])

    def test_openai_and_anthropic_sse_protocols(self) -> None:
        class MockHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                _ = json.loads(self.rfile.read(length).decode())
                if self.path == "/v1/chat/completions":
                    assert self.headers.get("Authorization") == "Bearer k-openai"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for tok in ["你好", " OpenAI"]:
                        self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': tok}}]})}\n\n".encode())
                    self.wfile.write(b"data: [DONE]\n\n")
                elif self.path == "/v1/messages":
                    assert self.headers.get("x-api-key") == "k-anth"
                    assert self.headers.get("anthropic-version") == "2023-06-01"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for tok in ["你好", " Anthropic"]:
                        ev = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": tok}}
                        self.wfile.write(f"event: content_block_delta\ndata: {json.dumps(ev)}\n\n".encode())
                    self.wfile.write(b'event: message_stop\ndata: {"type":"message_stop"}\n\n')
                else:
                    self.send_response(404)
                    self.end_headers()

        srv = http.server.HTTPServer(("127.0.0.1", 0), MockHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        orig_urlopen = server.urllib.request.urlopen
        try:
            opener = server.urllib.request.build_opener(server.urllib.request.ProxyHandler({}))
            server.urllib.request.urlopen = opener.open  # type: ignore[assignment]

            st = make_isolated_state("openai")
            st.api_base = f"http://127.0.0.1:{port}/v1"
            st.api_key = "k-openai"
            chunks_o: list[str] = []
            self.assertEqual(st._stream_chunk_openai("Hello", chunks_o.append), "你好 OpenAI")
            self.assertEqual(len(chunks_o), 2)

            st.engine = "anthropic"
            st.api_base = f"http://127.0.0.1:{port}"
            st.api_key = "k-anth"
            chunks_a: list[str] = []
            self.assertEqual(st._stream_chunk_anthropic("Hello", chunks_a.append), "你好 Anthropic")
            self.assertEqual(len(chunks_a), 2)
        finally:
            server.urllib.request.urlopen = orig_urlopen
            srv.shutdown()
            srv.server_close()

    def test_local_connection_refused_message(self) -> None:
        # 分配一个临时空闲端口并立即关闭，模拟本地 Hy-MT2 服务未启动
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            unused_port = sock.getsockname()[1]

        orig_port = server.LOCAL_PORT
        try:
            server.LOCAL_PORT = unused_port
            st = make_isolated_state("local")
            with self.assertRaises(RuntimeError) as ctx:
                st._stream_chunk_local("Hello", lambda _p: None)
            msg = str(ctx.exception)
            self.assertIn(f"127.0.0.1:{unused_port}", msg)
            self.assertIn("未启动", msg)
        finally:
            server.LOCAL_PORT = orig_port

    def test_narration_thinking_treated_as_text(self) -> None:
        st = make_isolated_state("local")
        st.show_thinking = False
        st.show_tools = False
        sig_narration = base64.b64encode(b"\x08\x04\x12\x10\n\x0bnarration\x00\x01").decode("ascii")

        # 1. 带 thinkingDisplay='updates' 的播报应作为正文展示
        st._append_jsonl_row_locked({
            "type": "assistant",
            "thinkingDisplay": "updates",
            "timestamp": "2026-12-28T11:16:00Z",
            "message": {
                "id": "msg_1",
                "content": [{"type": "thinking", "thinking": "Your Figma account is on Starter."}],
            },
        })
        # 2. signature 含 narration 标记的播报也作为正文展示
        st._append_jsonl_row_locked({
            "type": "assistant",
            "timestamp": "2026-12-28T11:17:00Z",
            "message": {
                "id": "msg_2",
                "content": [{"type": "thinking", "thinking": "Next I'll build tokens.", "signature": sig_narration}],
            },
        })
        # 3. 普通内部思考仍受 show_thinking 控制
        st._append_jsonl_row_locked({
            "type": "assistant",
            "timestamp": "2026-12-28T11:18:00Z",
            "message": {
                "id": "msg_3",
                "content": [{"type": "thinking", "thinking": "Internal chain of thought."}],
            },
        })

        state = st.get_state()
        visible_kinds = [(m["kind"], m["source"]) for m in state["messages"]]
        self.assertEqual(
            visible_kinds,
            [
                ("text", "Your Figma account is on Starter."),
                ("text", "Next I'll build tokens."),
            ],
        )

    def test_update_plan_full_delta_and_translation(self) -> None:
        st = make_isolated_state("local")
        st.show_tools = False
        st._translate_one_segment = lambda txt, _cb: f"ZH({txt})"  # type: ignore[method-assign]

        st._append_jsonl_row_locked({
            "type": "assistant",
            "timestamp": "2026-12-28T11:15:15Z",
            "message": {
                "id": "msg_p1",
                "content": [{
                    "type": "tool_use",
                    "id": "tu_plan_1",
                    "name": "mcp__ccd_turn__update_plan",
                    "input": {
                        "intro": "I'll draft the prototype.",
                        "items": [
                            {"content": "Step one", "status": "in_progress"},
                            {"content": "Step two", "status": "pending"},
                            {"content": "Step three", "status": "pending"},
                            {"content": "Step four", "status": "pending"},
                        ],
                    },
                }],
            },
        })

        # 即使关闭工具显示，任务队列卡片仍应可见
        vis = st.get_state()["messages"]
        self.assertEqual(len(vis), 1)
        self.assertEqual(vis[0]["kind"], "plan")

        # 翻译卡片
        st._translate_plan(st.generation, vis[0]["id"], vis[0]["structured"])
        # 增量 advance 与 done/start 推进，应原地同步状态且保留译文
        st._append_jsonl_row_locked({
            "type": "assistant",
            "timestamp": "2026-12-28T11:16:00Z",
            "message": {
                "id": "msg_p2",
                "content": [{
                    "type": "tool_use",
                    "id": "tu_plan_2",
                    "name": "mcp__ccd_turn__update_plan",
                    "input": {"advance": True},
                }],
            },
        })
        st._append_jsonl_row_locked({
            "type": "assistant",
            "timestamp": "2026-12-28T11:17:00Z",
            "message": {
                "id": "msg_p3",
                "content": [{
                    "type": "tool_use",
                    "id": "tu_plan_3",
                    "name": "mcp__ccd_turn__update_plan",
                    "input": {"done": [2, 3], "start": 4},
                }],
            },
        })

        vis_after = st.get_state()["messages"]
        self.assertEqual(len(vis_after), 1)
        tr_st = vis_after[0]["structured_tr"]
        self.assertEqual(tr_st["intro"], "ZH(I'll draft the prototype.)")
        self.assertEqual(
            [(it["content"], it["status"]) for it in tr_st["items"]],
            [
                ("ZH(Step one)", "completed"),
                ("ZH(Step two)", "completed"),
                ("ZH(Step three)", "completed"),
                ("ZH(Step four)", "in_progress"),
            ],
        )

    def test_wrap_up_line_field_and_trim_preserves_text(self) -> None:
        kind, _title, _body, want_tr, structured = server.format_tool_use(
            "mcp__ccd_turn__wrap_up",
            {
                "recap": "Done.",
                "ask": "Next?",
                "actions": [{"label": "Configure Git", "line": "Ask for name and email first."}],
            },
        )
        self.assertEqual(kind, "wrap_up")
        self.assertTrue(want_tr)
        assert structured is not None
        self.assertEqual(structured["actions"][0]["desc"], "Ask for name and email first.")

        # 模拟大量普通 tool_use 超过 MAX_MESSAGES，正文与 plan 应被保留
        st = make_isolated_state("local")
        st._upsert_message_locked("a:keep:text", "assistant", "text", "Important reply.", "t0")
        for i in range(server.MAX_MESSAGES + 15):
            st._upsert_message_locked(f"t:bash:{i}", "assistant", "tool", f"cmd {i}", f"t{i}")
        st._trim_messages_locked()
        self.assertEqual(len(st.messages), server.MAX_MESSAGES)
        self.assertIn("a:keep:text", st.msg_index)

    def test_auto_user_prompt_filtered_but_tool_result_kept(self) -> None:
        st = make_isolated_state("local")
        st.translate_user = True
        st.show_tools = False

        # 先记录一次工具调用
        st._append_jsonl_row_locked({
            "type": "assistant",
            "timestamp": "2026-12-28T11:20:00Z",
            "message": {
                "id": "msg_read_1",
                "content": [{
                    "type": "tool_use",
                    "id": "tu_read_img",
                    "name": "Read",
                    "input": {"file_path": "/tmp/ref.png"},
                }],
            },
        })
        # Claude 自动压缩续接产生的非人类 user 消息：正文应被过滤，但 tool_result 缩略图应绑定成功
        st._append_jsonl_row_locked({
            "type": "user",
            "isCompactSummary": True,
            "isVisibleInTranscriptOnly": True,
            "timestamp": "2026-12-28T11:20:01Z",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "tu_read_img",
                        "content": [
                            {"type": "text", "text": "Loaded reference image"},
                            {"type": "image_thumb", "uri": "data:image/jpeg;base64,AAA="},
                        ],
                    },
                    {"type": "text", "text": "This session is being continued from a previous conversation..."},
                ],
            },
        })

        vis = st.get_state()["messages"]
        self.assertEqual(len(vis), 1)
        self.assertEqual(vis[0]["kind"], "tool")
        self.assertEqual(vis[0]["tool_thumbs"], ["data:image/jpeg;base64,AAA="])

    def test_subagent_and_background_job_cards(self) -> None:
        st = make_isolated_state("local")
        st.show_tools = False
        st._translate_one_segment = lambda txt, _cb: f"ZH({txt})"  # type: ignore[method-assign]

        st._append_jsonl_row_locked({
            "type": "assistant",
            "timestamp": "2026-12-28T11:21:00Z",
            "message": {
                "id": "msg_ag1",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "tu_ag_1",
                        "name": "Agent",
                        "input": {
                            "description": "Read Qt-Rust binding pages",
                            "subagent_type": "web-fetch",
                            "prompt": "Fetch docs...",
                        },
                    },
                    {
                        "type": "tool_use",
                        "id": "tu_bg_1",
                        "name": "mcp__computer__command_job",
                        "input": {"job": "job-1", "wait_seconds": 30},
                    },
                ],
            },
        })
        vis = st.get_state()["messages"]
        self.assertEqual([m["kind"] for m in vis], ["subagent", "subagent"])
        st._translate_subagent(st.generation, vis[0]["id"], vis[0]["structured"])
        # 收到 tool_result 后自动标为完成
        st._append_jsonl_row_locked({
            "type": "user",
            "timestamp": "2026-12-28T11:21:05Z",
            "message": {
                "content": [{"type": "tool_result", "tool_use_id": "tu_ag_1", "content": "Fetched OK"}],
            },
        })
        vis2 = st.get_state()["messages"]
        self.assertEqual(vis2[0]["structured_tr"]["desc"], "ZH(Read Qt-Rust binding pages)")
        self.assertTrue(vis2[0]["structured_tr"]["done"])

    def test_session_snapshot_instant_restore(self) -> None:
        st = make_isolated_state("local")
        sent_cmds: list[dict[str, object]] = []
        st._send_watcher_cmd = lambda payload: sent_cmds.append(dict(payload))  # type: ignore[method-assign]

        st._ingest_poll_data({
            "sessions": [
                {"id": "s1", "title": "S1", "project": "P1", "mtime_ms": 2},
                {"id": "s2", "title": "S2", "project": "P2", "mtime_ms": 1},
            ],
            "active": {"id": "s1", "title": "S1", "project": "P1", "mtime_ms": 2},
            "reset": True,
            "offset": 4096,
            "delta": json.dumps({
                "type": "assistant",
                "timestamp": "2026-12-28T11:00:00Z",
                "message": {"id": "m1", "content": [{"type": "text", "text": "Hello S1"}]},
            }) + "\n",
        })
        st.messages[0]["translation"] = "你好 S1"
        st.messages[0]["status"] = "done"

        # 切到未缓存的 s2（无后台线程回包，先模拟切回 s1 时验证快照瞬时恢复）
        st._save_current_session_locked()
        st.active_session = {"id": "s2", "title": "S2", "project": "P2", "mtime_ms": 1}
        st.messages = []
        st.msg_index = {}

        res = st.select_session("s1")
        self.assertFalse(res["loading"])
        self.assertEqual(len(res["messages"]), 1)
        self.assertEqual(res["messages"][0]["translation"], "你好 S1")
        self.assertEqual(sent_cmds[-1]["offset"], 4096)


if __name__ == "__main__":
    unittest.main()
