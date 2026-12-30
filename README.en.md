# Cage Live Translator

A transcript-based Markdown live bilingual translation plugin for [Claude-Cage](https://github.com/Lee-xeo/Claude-Cage) (`>= 0.2.1`).

It watches active coding session `.jsonl` transcripts through a persistent stream and renders live translated Markdown previews inside a resizable floating panel—keeping code blocks, links, numbered lists, tables, reasoning blocks, option previews (`wrap_up`), and optional image OCR available.

[中文文档](README.md) · [AGENTS.md / Skills / MCP Sync Guide](docs/sync-agents-skills-mcp.md) · [CLAUDE.md Template](docs/claude-md-template.md) · [Cross-Platform Input Translation Guide](docs/input-translation-guide.md) · [Marketplace Submission Guide](docs/marketplace-submission.md)

## Motivation

The floating reader keeps original replies and translations together, so you can compare long technical discussions without repeatedly switching windows.

Reading long architectural discussions or writing nuanced requirements purely in English slows down daily engineering work, while copying back and forth breaks flow and screen-OCR tools suffer from window occlusion, broken Markdown, and high memory usage. This project moves translation completely to the host side: you read Markdown translations in a floating panel while the Claude session stays clean, natural English and unaware of the plugin.

## Highlights

- **No screen capture**: Reads local `.jsonl` session deltas directly—immune to window occlusion and display scaling issues.
- **Markdown Preservation**: Preserves headings, exact `<ol start="N">` numbering, bullets, task checkboxes, blockquotes, inline code, relative file links, tables, and fenced code blocks with one-click copy.
- **Session timeline**: Renders assistant responses, collapsible reasoning blocks, tool activity cards, `wrap_up` A/B/C option cards, and OCR translation for embedded images.
- **Three Streaming Protocols**: `local` (offline OpenAI-compatible server such as `Hy-MT2-1.8B` on `127.0.0.1:18765`), `openai` (DeepSeek, OpenAI, SiliconFlow, etc.), and `anthropic` (Anthropic Messages SSE).
- **Invisible to Claude**: Every MCP tool declares `_meta.ui.visibility: ["app"]`—zero extra tokens and zero tool approval prompts.
- **Pure Python 3 Standard Library**: No external `pip` dependencies required.

## Quick Install

```bash
git clone https://github.com/XavierW412/cage-live-translator.git
cd cage-live-translator
./scripts/install-local.sh
```

Then open **Plugins** in Cage, click **Reload**, enable **Live Translator**, and open it from the sidebar. Choose a service on first use or click the gear on the status bar. The panel shows one protocol at a time. Enter cloud addresses, models and keys in native plugin settings. The panel only shows whether a key is present.

Local discovery checks four loopback ports on request. You can use Ollama, LM Studio, llama.cpp, Hy-MT2 or another local, keyless OpenAI-compatible streaming server. Refresh the model list or enter a model manually. The plugin never downloads models. See the [local setup guide](docs/local-model-setup.md). A test uses a fixed example and reports first output and total latency. Cloud tests may incur charges. Applying a different service clears translation caches and keeps the selected session.

**Upgrading from 0.3.0 to 0.6.2** requires entering a trusted HTTPS endpoint, model and key separately for each cloud protocol. Shared 0.3.0 credentials are ignored. Direct requests bypass system proxies and reject redirects. Cloud translation sends selected text, including enabled reasoning, tool summaries and OCR text, to that endpoint. Use a trusted offline service for sensitive sessions. See the [plugin guide](plugins/live-translator/README.md).

Use the control at the top of the timeline to load earlier messages. The Queue switch defaults to on. Tools controls tool previews and subagents independently. Closing choices appear after each reply by default. Desktop progress updates remain visible. Only text written to the session log can be mirrored.

### Version 0.6.2

The panel remembers reading positions for up to eight sessions while the page stays open. A missing local selection requires confirmation before local translation resumes. Cloud approval covers loaded history, pages loaded later and new messages. The plugin sends ordinary tool descriptions separately from commands, paths and plan previews. Text and descriptions can contain private information. A loopback service can forward requests to another provider. Verify the service before using sensitive data.

Reload the plugin and reopen its panel after updating. Switching services respects a manual pause. On reconnect, the panel restores the selected service, session and pause state before translation starts. Local discovery preserves custom addresses and model aliases. Enabling OCR inserts images into loaded history in their original order. Disabling OCR removes them and keeps the nearest available reading position.

Cloud translation starts paused. Check the service hostname and enabled content types before authorizing the current session. Switching sessions, changing the translation scope or restarting requires fresh approval. Hiding the panel pauses cloud translation. A connection loss expires approval after five seconds without polling.

The timeline shows up to 80 records per page and updates changed rows during translation. With Tools off, closing cards still show summaries, questions and choices by default. The plugin follows the log, so desktop-only elements and unsaved output are outside its scope. Image OCR defaults to off and needs the system Tesseract CLI with English data. User images require both image and user translation. The installer validates a staged copy and keeps a backup of an existing installation.

## Validation & Tests

```bash
python3 -B -m unittest discover -s tests -v
node --test tests/test_translator_ui.mjs
python3 -B scripts/validate_marketplace.py
```

## License

[MIT](LICENSE)
