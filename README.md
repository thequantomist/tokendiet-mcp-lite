# TokenDiet MCP Lite

[![tokendiet-mcp-lite MCP server](https://glama.ai/mcp/servers/thequantomist/tokendiet-mcp-lite/badges/score.svg)](https://glama.ai/mcp/servers/thequantomist/tokendiet-mcp-lite)

**Cut AI coding agent token usage 70–90% locally — zero dependencies, zero API keys, 100% read-only.**

Stop pasting entire 1,000-line source files, noisy terminal logs, or huge JSON/CSV dumps into Claude, Cursor, Codex, or Windsurf. **TokenDiet MCP Lite** is a tiny pure-Python (stdlib-only) Model Context Protocol (`stdio`) server that returns compact structural outlines, single-symbol slices, and deduplicated log/file summaries so your coding agent reads only what it actually needs.

- **Zero dependencies** (Python 3.9+ stdlib only)
- **Zero network calls & zero API keys** (runs 100% offline on your machine)
- **100% read-only** (never edits files, never executes shell commands)
- **MIT licensed**

---

## Included Tools (4 Read-Only Tools)

| Tool | Arguments | What It Returns |
| --- | --- | --- |
| `code_outline` | `file_path` | AST outline for Python (classes, methods, functions, signatures, `Lstart-Lend`) and regex outline for JS/TS/JSX/TSX/Go/Rust/Java/C/C++/C#, plus line count & estimated token savings. |
| `read_symbol` | `file_path`, `symbol_name` | Only the requested function, class, or `Class.method` with line numbers and `% saved` vs reading the full file. |
| `compress_text` | `text`, `max_lines` (default `60`) | Strips ANSI codes, collapses repeated log lines with `(xN)`, prioritizes error/exception/traceback/warning/FAIL lines plus head & tail, and reports `raw -> compressed (% saved)`. |
| `summarize_large_file` | `file_path`, `max_lines` (default `60`) | Structural summary for `.json`, `.csv`, `.tsv`, `.md`, `.log`, `.txt` (up to 10 MB read) with `% saved`: JSON top-level keys/types/lengths, CSV header/row count/sample, Markdown headings TOC, log error counts + deduplicated head/tail. |

### Example Output (`code_outline`)

```text
OUTLINE: server.py (385 lines, 14210 chars -> 1140 chars, 92.0% saved)
- def _estimate_pct(raw_len, out_len) [L42-L46]
- def tool_code_outline(file_path) [L88-L132]
- def tool_read_symbol(file_path, symbol_name) [L135-L185]
- def tool_compress_text(text, max_lines=60) [L188-L234]
- def tool_summarize_large_file(file_path, max_lines=60) [L237-L301]
- def main() [L358-L385]
```

*(Note: exact line counts reflect the file analyzed.)*

---

## Quick Install & Run

### Option 1: Run directly with `uvx` (no manual virtualenv)

```bash
uvx --from git+https://github.com/thequantomist/tokendiet-mcp-lite tokendiet-mcp-lite
```

### Option 2: Install with `pip`

```bash
pip install git+https://github.com/thequantomist/tokendiet-mcp-lite
tokendiet-mcp-lite
```

### Option 3: Docker

```bash
docker build -t tokendiet-mcp-lite .
docker run -i --rm -v "$(pwd):/workspace:ro" tokendiet-mcp-lite
```

---

## MCP Client Configuration

Add this entry to your MCP config for **Claude Desktop**, **Cursor**, **Windsurf**, **Claude Code**, **Cline**, **Roo Code**, or **OpenAI Codex**:

```json
{
  "mcpServers": {
    "tokendiet-lite": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/thequantomist/tokendiet-mcp-lite",
        "tokendiet-mcp-lite"
      ]
    }
  }
}
```

Or if installed via `pip`:

```json
{
  "mcpServers": {
    "tokendiet-lite": {
      "command": "tokendiet-mcp-lite",
      "args": []
    }
  }
}
```

---

## Lite (Free, MIT) vs TokenDiet Studio Pro ($9 One-Time)

Need automatic setup across all your AI apps, LLM-powered compression, a privacy firewall, and an auto-fix loop?

| Feature | TokenDiet MCP Lite (Free) | [TokenDiet Studio Pro ($9)](https://thequantomist.gumroad.com/l/tokendiet-studio-pro) |
| --- | :---: | :---: |
| AST `code_outline` & `read_symbol` | Yes | Yes |
| Deterministic `compress_text` & `summarize_large_file` | Yes | Yes |
| Zero-dependency local stdio MCP | Yes | Yes |
| 1-Click Auto-Connector for **11 AI apps** + reversible global rules | — | Yes |
| Desktop & Web GUI (standalone `.exe` + cross-platform `.pyz`) | — | Yes |
| **Privacy Shield** firewall (blocks secrets, `.env`, emails, paths) | — | Yes |
| Hybrid free-tier cloud + local **Ollama** router (`offload_prompt`) | — | Yes |
| `auto_fix_loop`, `edit_file_with_aider`, `summarize_diff` | — | Yes |
| Live `/compact` context-bloat monitor & export (DOCX/PDF/HTML/CSV) | — | Yes |

- **Get Pro ($9 one-time):** https://thequantomist.gumroad.com/l/tokendiet-studio-pro
- **Watch the 40s Demo:** https://youtube.com/shorts/Y0g8jdVldFw
- **More Tools by The Quantomist:** https://thequantomist.github.io/

---

## Try It on Glama

**TokenDiet MCP Lite** is listed on [Glama MCP Directory](https://glama.ai/mcp/servers/thequantomist/tokendiet-mcp-lite), where you can:

- browse the server's 4 read-only tools and check its quality score
- test the server online using [MCP Inspector](https://glama.ai/mcp/inspector)

[![tokendiet-mcp-lite MCP server](https://glama.ai/mcp/servers/thequantomist/tokendiet-mcp-lite/badges/card.svg)](https://glama.ai/mcp/servers/thequantomist/tokendiet-mcp-lite)

---

## License

MIT License — see [LICENSE](LICENSE).
