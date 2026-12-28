# Cage Live Translator

A zero-OCR, 1:1 Markdown live bilingual translation plugin for [Claude-Cage](https://github.com/Lee-xeo/Claude-Cage) (`>= 0.2.1`).

It watches active coding session `.jsonl` transcripts through a persistent stream and renders live translated Markdown previews inside a resizable floating panel—keeping code blocks, links, numbered lists, tables, reasoning blocks, interactive option cards (`wrap_up`), and image text intact.

[中文文档](README.md) · [AGENTS.md / Skills / MCP Sync Guide](docs/sync-agents-skills-mcp.md) · [CLAUDE.md Template](docs/claude-md-template.md) · [Cross-Platform Input Translation Guide](docs/input-translation-guide.md) · [Marketplace Submission Guide](docs/marketplace-submission.md)

## Motivation

Many non-English developers using Claude-Cage prefer to keep Claude Desktop's UI and conversation history strictly in English—both as a conservative personal precaution (keeping session language consistent with an English environment to minimize concerns around session-level review) and for consistent technical terminology.

Reading long architectural discussions or writing nuanced requirements purely in English slows down daily engineering work, while copying back and forth breaks flow and screen-OCR tools suffer from window occlusion, broken Markdown, and high memory usage. This project moves translation completely to the host side: you read 1:1 Markdown translations in a floating panel while the Claude session stays clean, natural English and unaware of the plugin.

## Highlights

- **Zero OCR / Zero Screen Capture**: Reads local `.jsonl` session deltas directly—immune to window occlusion and display scaling issues.
- **1:1 Markdown Preservation**: Preserves headings, exact `<ol start="N">` numbering, bullets, task checkboxes, blockquotes, inline code, relative file links, tables, and fenced code blocks with one-click copy.
- **Full Session Coverage**: Renders assistant responses, collapsible reasoning blocks, tool activity cards, `wrap_up` A/B/C option cards, and OCR translation for embedded images.
- **Three Streaming Protocols**: `local` (offline OpenAI-compatible server such as `Hy-MT2-1.8B` on `127.0.0.1:18765`), `openai` (DeepSeek, OpenAI, SiliconFlow, etc.), and `anthropic` (Anthropic Messages SSE).
- **Invisible to Claude**: Every MCP tool declares `_meta.ui.visibility: ["app"]`—zero extra tokens and zero tool approval prompts.
- **Pure Python 3 Standard Library**: No external `pip` dependencies required.

## Quick Install

```bash
git clone https://github.com/XavierW412/cage-live-translator.git
cd cage-live-translator
./scripts/install-local.sh
```

Then open **Plugins** in Cage, click **Reload**, enable **Live Translator**, and open it from the sidebar. Configure your preferred protocol (`local`, `openai`, or `anthropic`) under the plugin's **Settings** tab.

## Validation & Tests

```bash
python3 -B -m unittest discover -s tests -v
python3 -B scripts/validate_marketplace.py
```

## License

[MIT](LICENSE)
