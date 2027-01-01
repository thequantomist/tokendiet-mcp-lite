"""TokenDiet MCP Lite — Zero-dependency, read-only local MCP stdio server.

Provides 4 deterministic tools to cut AI coding agent token usage:
- code_outline
- read_symbol
- compress_text
- summarize_large_file

Zero external dependencies, zero network calls, zero disk writes.
Supports both newline-delimited JSON-RPC (standard MCP stdio) and
Content-Length framed JSON-RPC.
"""

from __future__ import annotations

import ast
import collections
import csv
import io
import json
import os
import pathlib
import re
import sys
from typing import Any, Optional

from . import __version__

SERVER_NAME = "tokendiet-mcp-lite"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
MAX_READ_BYTES = 10 * 1024 * 1024  # 10 MB safety cap

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_PRIORITY_RE = re.compile(
    r"\b(error|exception|traceback|fatal|panic|fail|failed|failure|critical|warn|warning|assert)\b",
    re.IGNORECASE,
)

# Regex patterns for non-Python code outlines
_LANG_PATTERNS: dict[str, list[tuple[str, re.Pattern[str]]]] = {
    ".js": [
        ("class", re.compile(r"^\s*(?:export\s+(?:default\s+)?)?class\s+([A-Za-z_$][\w$]*)")),
        ("fn", re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\(([^)]*)\)")),
        ("const-fn", re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>")),
        ("method", re.compile(r"^\s*(?:async\s+|static\s+|get\s+|set\s+)*([A-Za-z_$][\w$]*)\s*\(([^)]*)\)\s*\{")),
    ],
    ".go": [
        ("type", re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+(?:struct|interface)\b")),
        ("func", re.compile(r"^\s*func\s+(?:\([^)]+\)\s*)?([A-Za-z_]\w*)\s*\(([^)]*)\)")),
    ],
    ".rs": [
        ("struct/enum/trait", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|impl)\s+([A-Za-z_]\w*)")),
        ("fn", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+([A-Za-z_]\w*)\s*(?:<[^>]*>)?\s*\(([^)]*)\)")),
    ],
    ".java": [
        ("type", re.compile(r"^\s*(?:public|private|protected)?\s*(?:static\s+|abstract\s+|final\s+)*(?:class|interface|enum|record)\s+([A-Za-z_]\w*)")),
        ("method", re.compile(r"^\s*(?:public|private|protected)\s+(?:static\s+|final\s+|synchronized\s+|abstract\s+)*[\w<>\[\], ?]+\s+([A-Za-z_]\w*)\s*\(([^)]*)\)\s*(?:throws[^{;]+)?[\{;]")),
    ],
    ".c": [
        ("type", re.compile(r"^\s*(?:typedef\s+)?(?:struct|enum|union|class|namespace)\s+([A-Za-z_]\w*)")),
        ("fn", re.compile(r"^\s*(?:[\w:*&<>]+\s+)+([A-Za-z_][\w:]*)\s*\(([^;{}]*)\)\s*(?:const\s*)?\{")),
    ],
}
_EXT_MAP = {
    ".js": ".js",
    ".jsx": ".js",
    ".mjs": ".js",
    ".cjs": ".js",
    ".ts": ".js",
    ".tsx": ".js",
    ".go": ".go",
    ".rs": ".rs",
    ".java": ".java",
    ".kt": ".java",
    ".cs": ".java",
    ".c": ".c",
    ".h": ".c",
    ".cc": ".c",
    ".cpp": ".c",
    ".hpp": ".c",
}
_JS_SKIP_KEYWORDS = {"if", "for", "while", "switch", "catch", "else", "do", "try", "finally", "return"}


def _estimate_pct(raw_len: int, out_len: int) -> float:
    if raw_len <= 0:
        return 0.0
    return max(0.0, round((1.0 - (out_len / raw_len)) * 100.0, 1))


def _read_text_capped(file_path: str) -> tuple[pathlib.Path, str, bool]:
    path = pathlib.Path(file_path).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")
    if not path.is_file():
        raise IsADirectoryError(f"Not a regular file: {file_path}")
    file_size = path.stat().st_size
    truncated = file_size > MAX_READ_BYTES
    with path.open("rb") as f:
        raw = f.read(MAX_READ_BYTES)
    return path, raw.decode("utf-8", errors="replace"), truncated


def _py_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    args_str = ast.unparse(node.args) if hasattr(ast, "unparse") else "..."
    ret = ""
    if getattr(node, "returns", None) is not None and hasattr(ast, "unparse"):
        ret = f" -> {ast.unparse(node.returns)}"
    return f"{prefix} {node.name}({args_str}){ret}"


def _node_start_line(node: ast.AST) -> int:
    decs = getattr(node, "decorator_list", None) or []
    if decs:
        return min(getattr(d, "lineno", node.lineno) for d in decs)
    return int(getattr(node, "lineno", 1))


def _node_end_line(node: ast.AST, total_lines: int) -> int:
    end = getattr(node, "end_lineno", None)
    if end is not None:
        return int(end)
    return min(total_lines, _node_start_line(node))


def _outline_python(path: pathlib.Path, text: str) -> list[str]:
    lines = text.splitlines()
    total = len(lines)
    tree = ast.parse(text, filename=str(path))
    items: list[str] = []

    def walk(body: list[ast.stmt], indent: str = "") -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                s = _node_start_line(node)
                e = _node_end_line(node, total)
                bases = ""
                if node.bases and hasattr(ast, "unparse"):
                    bases = "(" + ", ".join(ast.unparse(b) for b in node.bases) + ")"
                items.append(f"{indent}- class {node.name}{bases} [L{s}-L{e}]")
                walk(node.body, indent + "  ")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                s = _node_start_line(node)
                e = _node_end_line(node, total)
                items.append(f"{indent}- {_py_signature(node)} [L{s}-L{e}]")

    walk(tree.body)
    return items


def _outline_generic(ext: str, text: str) -> list[str]:
    lang_key = _EXT_MAP.get(ext.lower())
    if not lang_key:
        return []
    patterns = _LANG_PATTERNS[lang_key]
    items: list[str] = []
    for idx, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("//", "/*", "*", "#")):
            continue
        for kind, pat in patterns:
            m = pat.match(line)
            if not m:
                continue
            name = m.group(1)
            if lang_key == ".js" and kind == "method" and name in _JS_SKIP_KEYWORDS:
                continue
            sig = m.group(2).strip() if m.lastindex and m.lastindex >= 2 else ""
            if len(sig) > 60:
                sig = sig[:57] + "..."
            label = f"{kind} {name}({sig})" if m.lastindex and m.lastindex >= 2 else f"{kind} {name}"
            items.append(f"- {label} [L{idx}]")
            break
    return items


def tool_code_outline(file_path: str) -> str:
    path, text, truncated = _read_text_capped(file_path)
    lines = text.splitlines()
    raw_len = len(text)
    ext = path.suffix.lower()

    if ext == ".py":
        try:
            items = _outline_python(path, text)
        except SyntaxError as exc:
            items = [f"- (Python syntax error at line {exc.lineno}: {exc.msg}; falling back to regex)"]
            for idx, ln in enumerate(lines, start=1):
                m = re.match(r"^\s*(class|async\s+def|def)\s+([A-Za-z_]\w*)", ln)
                if m:
                    items.append(f"- {m.group(1)} {m.group(2)} [L{idx}]")
    elif ext in _EXT_MAP:
        items = _outline_generic(ext, text)
    else:
        return (
            f"OUTLINE: {path.name} ({len(lines)} lines, {raw_len} chars) — "
            f"unsupported code extension '{ext or '(none)'}'. "
            "Try summarize_large_file for .json/.csv/.tsv/.md/.log/.txt."
        )

    body = "\n".join(items) if items else "(no classes or functions detected)"
    trunc_note = " [read capped at 10 MB]" if truncated else ""
    header_placeholder = f"OUTLINE: {path.name} ({len(lines)} lines, {raw_len} chars -> 00000 chars, 100.0% saved){trunc_note}\n"
    out_len = len(header_placeholder) + len(body)
    pct = _estimate_pct(raw_len, out_len)
    header = f"OUTLINE: {path.name} ({len(lines)} lines, {raw_len} chars -> {out_len} chars, {pct}% saved){trunc_note}"
    return f"{header}\n{body}"


def _find_brace_block_end(lines: list[str], start_idx: int) -> int:
    depth = 0
    seen_open = False
    for i in range(start_idx, len(lines)):
        ln = lines[i]
        # Simple comment/string strip for brace balance
        in_str: Optional[str] = None
        j = 0
        while j < len(ln):
            ch = ln[j]
            if in_str:
                if ch == "\\":
                    j += 2
                    continue
                if ch == in_str:
                    in_str = None
            else:
                if ch in ('"', "'", "`"):
                    in_str = ch
                elif ch == "/" and j + 1 < len(ln) and ln[j + 1] == "/":
                    break
                elif ch == "{":
                    depth += 1
                    seen_open = True
                elif ch == "}":
                    depth -= 1
                    if seen_open and depth <= 0:
                        return i + 1
            j += 1
    return min(len(lines), start_idx + 80)


def tool_read_symbol(file_path: str, symbol_name: str) -> str:
    symbol_name = symbol_name.strip()
    if not symbol_name:
        raise ValueError("symbol_name cannot be empty")
    path, text, truncated = _read_text_capped(file_path)
    lines = text.splitlines()
    total = len(lines)
    raw_len = len(text)
    ext = path.suffix.lower()

    start_line: Optional[int] = None
    end_line: Optional[int] = None

    if ext == ".py":
        tree = ast.parse(text, filename=str(path))
        parts = symbol_name.split(".")

        def find_py(body: list[ast.stmt], target_parts: list[str]) -> Optional[ast.AST]:
            head = target_parts[0]
            for node in body:
                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == head:
                    if len(target_parts) == 1:
                        return node
                    if isinstance(node, ast.ClassDef):
                        return find_py(node.body, target_parts[1:])
            return None

        match = find_py(tree.body, parts)
        if match is None and len(parts) == 1:
            # Fallback: search methods inside top-level classes
            for node in ast.walk(tree):
                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == parts[0]:
                    match = node
                    break
        if match is not None:
            start_line = _node_start_line(match)
            end_line = _node_end_line(match, total)
    elif ext in _EXT_MAP:
        lang_key = _EXT_MAP[ext]
        patterns = _LANG_PATTERNS[lang_key]
        target = symbol_name.split(".")[-1]
        for idx, line in enumerate(lines):
            stripped = line.strip()
            if not stripped or stripped.startswith(("//", "/*", "*")):
                continue
            for kind, pat in patterns:
                m = pat.match(line)
                if m and m.group(1) == target:
                    if lang_key == ".js" and kind == "method" and target in _JS_SKIP_KEYWORDS:
                        continue
                    start_line = idx + 1
                    end_line = _find_brace_block_end(lines, idx)
                    break
            if start_line is not None:
                break
    else:
        raise ValueError(f"Unsupported extension for read_symbol: '{ext or '(none)'}'")

    if start_line is None or end_line is None:
        return f"SYMBOL NOT FOUND: '{symbol_name}' in {path.name} ({total} lines). Run code_outline first."

    numbered = [f"{ln_no:>5}: {lines[ln_no - 1]}" for ln_no in range(start_line, end_line + 1)]
    snippet = "\n".join(numbered)
    trunc_note = " [read capped at 10 MB]" if truncated else ""
    pct = _estimate_pct(raw_len, len(snippet))
    header = (
        f"SYMBOL: {symbol_name} in {path.name} [L{start_line}-L{end_line} of {total} lines] "
        f"({raw_len} chars -> {len(snippet)} chars, {pct}% saved){trunc_note}"
    )
    return f"{header}\n{snippet}"


def _collapse_lines(lines: list[str]) -> tuple[list[str], dict[str, int]]:
    # Collapse consecutive identical lines first
    consecutive: list[str] = []
    prev: Optional[str] = None
    run = 0
    for ln in lines:
        if ln == prev:
            run += 1
        else:
            if prev is not None:
                consecutive.append(f"{prev} (x{run})" if run > 1 else prev)
            prev = ln
            run = 1
    if prev is not None:
        consecutive.append(f"{prev} (x{run})" if run > 1 else prev)

    # Also track non-consecutive exact repeats for summary stats
    counts = collections.Counter(ln.strip() for ln in lines if ln.strip())
    return consecutive, dict(counts)


def _compress_lines(raw_text: str, max_lines: int = 60, label: str = "TEXT") -> str:
    max_lines = max(10, min(500, int(max_lines)))
    cleaned = _ANSI_RE.sub("", raw_text)
    raw_lines = cleaned.splitlines()
    raw_len = len(raw_text)

    if len(raw_lines) <= max_lines:
        body = "\n".join(raw_lines)
        collapsed, _ = _collapse_lines(raw_lines)
        if len(collapsed) < len(raw_lines):
            body = "\n".join(collapsed)
        pct = _estimate_pct(raw_len, len(body))
        return f"COMPRESSED {label} ({len(raw_lines)} lines, {raw_len} -> {len(body)} chars, {pct}% saved):\n{body}"

    collapsed, counts = _collapse_lines(raw_lines)
    if len(collapsed) <= max_lines:
        body = "\n".join(collapsed)
        pct = _estimate_pct(raw_len, len(body))
        return f"COMPRESSED {label} ({len(raw_lines)} -> {len(collapsed)} lines, {raw_len} -> {len(body)} chars, {pct}% saved):\n{body}"

    head_n = max(4, max_lines // 4)
    tail_n = max(4, max_lines // 4)
    budget_mid = max(2, max_lines - head_n - tail_n - 4)

    head = collapsed[:head_n]
    tail = collapsed[-tail_n:]
    middle = collapsed[head_n : len(collapsed) - tail_n]

    priority: list[str] = []
    seen_prio: set[str] = set()
    for ln in middle:
        if _PRIORITY_RE.search(ln):
            key = ln.strip()[:160]
            if key not in seen_prio:
                seen_prio.add(key)
                priority.append(ln)
            if len(priority) >= budget_mid:
                break

    omitted = max(0, len(middle) - len(priority))
    out_lines: list[str] = []
    out_lines.extend(head)
    if priority:
        out_lines.append(f"... [{len(priority)} priority error/warning lines retained, {omitted} lines omitted] ...")
        out_lines.extend(priority)
    else:
        out_lines.append(f"... [{omitted} lines omitted] ...")
    out_lines.extend(tail)

    top_dupes = [(txt, cnt) for txt, cnt in sorted(counts.items(), key=lambda kv: -kv[1]) if cnt >= 3][:3]
    if top_dupes:
        dupe_desc = "; ".join(f"'{t[:50]}' (x{c})" for t, c in top_dupes)
        out_lines.append(f"Top repeated lines: {dupe_desc}")

    body = "\n".join(out_lines)
    pct = _estimate_pct(raw_len, len(body))
    return (
        f"COMPRESSED {label} ({len(raw_lines)} -> {len(out_lines)} lines, "
        f"{raw_len} -> {len(body)} chars, {pct}% saved):\n{body}"
    )


def tool_compress_text(text: str, max_lines: int = 60) -> str:
    return _compress_lines(text, max_lines=max_lines, label="TEXT")


def _summarize_json(text: str, max_lines: int) -> str:
    data = json.loads(text)
    lines: list[str] = []

    def describe(val: Any, depth: int = 0) -> str:
        if isinstance(val, dict):
            keys = list(val.keys())
            sample = ", ".join(repr(k) for k in keys[:6])
            more = f", +{len(keys) - 6} more" if len(keys) > 6 else ""
            return f"object({len(keys)} keys: {sample}{more})"
        if isinstance(val, list):
            if not val:
                return "array(0)"
            first = type(val[0]).__name__
            return f"array({len(val)} items, first={first})"
        if isinstance(val, str):
            return f"str(len={len(val)})"
        return type(val).__name__

    if isinstance(data, dict):
        lines.append(f"JSON root: object with {len(data)} keys")
        for k in list(data.keys())[: max(10, max_lines - 4)]:
            v = data[k]
            lines.append(f"  - {k}: {describe(v)}")
        if len(data) > max(10, max_lines - 4):
            lines.append(f"  ... (+{len(data) - max(10, max_lines - 4)} more keys)")
    elif isinstance(data, list):
        lines.append(f"JSON root: array with {len(data)} items")
        if data and isinstance(data[0], dict):
            keys = list(data[0].keys())
            lines.append(f"  item[0] keys ({len(keys)}): {', '.join(keys[:20])}")
            preview = json.dumps(data[0], ensure_ascii=False)
            if len(preview) > 300:
                preview = preview[:297] + "..."
            lines.append(f"  item[0] sample: {preview}")
        elif data:
            lines.append(f"  sample items: {repr(data[:5])[:300]}")
    else:
        lines.append(f"JSON root: {describe(data)} = {repr(data)[:200]}")

    return "\n".join(lines[:max_lines])


def _summarize_csv(text: str, delimiter: str, max_lines: int) -> str:
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = list(reader)
    if not rows:
        return "Empty delimited file (0 rows)."
    header = rows[0]
    data_rows = rows[1:]
    lines = [
        f"Delimited table: {len(data_rows)} data rows, {len(header)} columns",
        f"Columns: {', '.join(h.strip() for h in header[:25])}" + (f" (+{len(header)-25} more)" if len(header) > 25 else ""),
    ]
    sample_n = min(5, max(1, max_lines - 4), len(data_rows))
    for i in range(sample_n):
        row_s = " | ".join(c.strip()[:40] for c in data_rows[i][:12])
        lines.append(f"Row {i+1}: {row_s}")
    if len(data_rows) > sample_n:
        lines.append(f"... ({len(data_rows) - sample_n} more rows)")
    return "\n".join(lines)


def _summarize_markdown(text: str, max_lines: int) -> str:
    raw_lines = text.splitlines()
    headings = [f"L{idx}: {ln.strip()}" for idx, ln in enumerate(raw_lines, start=1) if re.match(r"^#{1,6}\s+\S", ln)]
    lines = [f"Markdown file: {len(raw_lines)} lines, {len(headings)} headings"]
    if headings:
        lines.append("TOC:")
        for h in headings[: max(5, max_lines - 10)]:
            lines.append(f"  {h}")
        if len(headings) > max(5, max_lines - 10):
            lines.append(f"  ... (+{len(headings) - max(5, max_lines - 10)} more headings)")
    preview = [ln for ln in raw_lines[:8] if ln.strip()]
    if preview:
        lines.append("Head preview:")
        lines.extend(f"  {ln[:120]}" for ln in preview[:5])
    return "\n".join(lines[:max_lines])


def tool_summarize_large_file(file_path: str, max_lines: int = 60) -> str:
    path, text, truncated = _read_text_capped(file_path)
    raw_len = len(text)
    max_lines = max(10, min(500, int(max_lines)))
    ext = path.suffix.lower()

    if ext == ".json":
        try:
            body = _summarize_json(text, max_lines)
        except json.JSONDecodeError as exc:
            body = f"(Invalid JSON: {exc})\n" + _compress_lines(text, max_lines=max_lines, label=path.name)
    elif ext == ".csv":
        body = _summarize_csv(text, ",", max_lines)
    elif ext == ".tsv":
        body = _summarize_csv(text, "\t", max_lines)
    elif ext == ".md":
        body = _summarize_markdown(text, max_lines)
    else:
        return _compress_lines(text, max_lines=max_lines, label=path.name)

    trunc_note = " [read capped at 10 MB]" if truncated else ""
    pct = _estimate_pct(raw_len, len(body))
    header = f"SUMMARY: {path.name} ({len(text.splitlines())} lines, {raw_len} -> {len(body)} chars, {pct}% saved){trunc_note}"
    return f"{header}\n{body}"


TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "code_outline",
        "description": "Return a compact AST/regex structural outline (classes, methods, functions with line ranges) for a source file to save tokens.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the source file (.py, .js, .ts, .jsx, .tsx, .go, .rs, .java, .cs, .c, .cpp)."},
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "read_symbol",
        "description": "Extract only one named class, function, or Class.method with line numbers instead of reading the entire file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the source file."},
                "symbol_name": {"type": "string", "description": "Symbol name, e.g. 'parse_config' or 'Client.connect'."},
            },
            "required": ["file_path", "symbol_name"],
        },
    },
    {
        "name": "compress_text",
        "description": "Deterministically compress bulky logs or terminal output by stripping ANSI codes, collapsing repeats, and prioritizing errors/warnings plus head/tail.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Raw text or log output to compress."},
                "max_lines": {"type": "integer", "description": "Maximum output lines (10-500, default 60).", "default": 60},
            },
            "required": ["text"],
        },
    },
    {
        "name": "summarize_large_file",
        "description": "Read a bulky .json, .csv, .tsv, .md, .log, or .txt file (capped at 10 MB) and return a compact structural summary with token savings.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the file to summarize."},
                "max_lines": {"type": "integer", "description": "Maximum summary lines (10-500, default 60).", "default": 60},
            },
            "required": ["file_path"],
        },
    },
]


def _call_tool(name: str, args: dict[str, Any]) -> tuple[str, bool]:
    try:
        if name == "code_outline":
            fp = args.get("file_path")
            if not isinstance(fp, str) or not fp.strip():
                return "Error: 'file_path' must be a non-empty string.", True
            return tool_code_outline(fp), False
        if name == "read_symbol":
            fp = args.get("file_path")
            sym = args.get("symbol_name")
            if not isinstance(fp, str) or not fp.strip():
                return "Error: 'file_path' must be a non-empty string.", True
            if not isinstance(sym, str) or not sym.strip():
                return "Error: 'symbol_name' must be a non-empty string.", True
            return tool_read_symbol(fp, sym), False
        if name == "compress_text":
            txt = args.get("text")
            if not isinstance(txt, str):
                return "Error: 'text' must be a string.", True
            ml = args.get("max_lines", 60)
            return tool_compress_text(txt, max_lines=int(ml)), False
        if name == "summarize_large_file":
            fp = args.get("file_path")
            if not isinstance(fp, str) or not fp.strip():
                return "Error: 'file_path' must be a non-empty string.", True
            ml = args.get("max_lines", 60)
            return tool_summarize_large_file(fp, max_lines=int(ml)), False
        return f"Error: Unknown tool '{name}'.", True
    except Exception as exc:
        return f"Error executing '{name}': {type(exc).__name__}: {exc}", True


def _handle_request(msg: dict[str, Any]) -> Optional[dict[str, Any]]:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    # Notifications have no id and must not receive a response
    if msg_id is None:
        return None

    if method == "initialize":
        proto = params.get("protocolVersion")
        if not isinstance(proto, str) or not proto:
            proto = DEFAULT_PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": __version__},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS_SCHEMA}}

    if method == "tools/call":
        tname = params.get("name", "")
        targs = params.get("arguments") or {}
        if not isinstance(targs, dict):
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": "Error: 'arguments' must be an object."}],
                    "isError": True,
                },
            }
        output_text, is_error = _call_tool(str(tname), targs)
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "content": [{"type": "text", "text": output_text}],
                "isError": is_error,
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def _read_message(stream: io.BufferedReader) -> tuple[Optional[dict[str, Any]], bool]:
    """Read one JSON-RPC message. Returns (msg_dict, use_content_length).

    Returns (None, False) on EOF.
    """
    while True:
        line = stream.readline()
        if not line:
            return None, False
        if line in (b"\r\n", b"\n"):
            continue
        if line.lower().startswith(b"content-length:"):
            try:
                content_len = int(line.split(b":", 1)[1].strip())
            except ValueError:
                sys.stderr.write(f"[{SERVER_NAME}] Invalid Content-Length header\n")
                sys.stderr.flush()
                continue
            # Consume remaining headers until empty line
            while True:
                hdr = stream.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = stream.read(content_len)
            if not body:
                return None, True
            return json.loads(body.decode("utf-8")), True
        # Standard newline-delimited JSON-RPC
        return json.loads(line.decode("utf-8")), False


def _write_message(stream: io.BufferedWriter, payload: dict[str, Any], use_content_length: bool) -> None:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if use_content_length:
        header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
        stream.write(header + raw)
    else:
        stream.write(raw + b"\n")
    stream.flush()


def main() -> None:
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    framed_mode = False

    while True:
        try:
            msg, is_cl = _read_message(stdin)
        except Exception as exc:
            sys.stderr.write(f"[{SERVER_NAME}] Parse error: {exc}\n")
            sys.stderr.flush()
            _write_message(
                stdout,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                framed_mode,
            )
            continue

        if msg is None:
            break

        framed_mode = is_cl
        if not isinstance(msg, dict):
            continue

        try:
            resp = _handle_request(msg)
        except Exception as exc:
            sys.stderr.write(f"[{SERVER_NAME}] Internal error: {exc}\n")
            sys.stderr.flush()
            msg_id = msg.get("id")
            if msg_id is not None:
                resp = {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32603, "message": f"Internal error: {exc}"},
                }
            else:
                resp = None

        if resp is not None:
            _write_message(stdout, resp, framed_mode)


if __name__ == "__main__":
    main()
