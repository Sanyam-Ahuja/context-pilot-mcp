"""Multi-language AST-based file compression using tree-sitter.

Supports Python, JavaScript, TypeScript, and Go.
Keeps: signatures, control flow, return/raise, imports, class defs
Drops: docstrings, comments, logging/print, large function bodies
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable

import tree_sitter_python as tspython
import tree_sitter_javascript as tsjs
import tree_sitter_typescript as tsts
import tree_sitter_go as tsgo
from tree_sitter import Language, Parser, Node, Query, QueryCursor


# Max body lines to keep per function when doing structural compression.
_MAX_BODY_LINES = 8

# Language-aware placeholder inserted when a large body is truncated.
# Must be valid syntax (or at least a comment) in the target language.
_PLACEHOLDER = {
    "py": "\n    # ... [structural compression] ...\n",
    "js": "\n    // ... [structural compression] ...\n",
    "ts": "\n    // ... [structural compression] ...\n",
    "go": "\n    // ... [structural compression] ...\n",
}

LANGUAGES = {
    "py": Language(tspython.language()),
    "js": Language(tsjs.language()),
    "ts": Language(tsts.language_typescript()),
    "go": Language(tsgo.language()),
}

# Queries to find nodes to strip (comments, docstrings, debug logs)
QUERIES = {
    "py": """
        (comment) @strip
        (module (expression_statement (string)) @strip)
        (class_definition body: (block (expression_statement (string)) @strip))
        (function_definition body: (block (expression_statement (string)) @strip))
        (call function: (identifier) @name (#match? @name "^(print|pprint)$")) @strip
        (call function: (attribute attribute: (identifier) @attr (#match? @attr "^(debug|info|warning|error|critical|log)$"))) @strip
    """,
    "js": """
        (comment) @strip
        (call_expression function: (member_expression property: (identifier) @attr (#match? @attr "^(log|debug|info|warn|error)$"))) @strip
    """,
    "ts": """
        (comment) @strip
        (call_expression function: (member_expression property: (identifier) @attr (#match? @attr "^(log|debug|info|warn|error)$"))) @strip
    """,
    "go": """
        (comment) @strip
        (call_expression function: (selector_expression field: (field_identifier) @attr (#match? @attr "^(Printf|Println|Log|Debug|Info|Warn|Error)$"))) @strip
    """,
}

# Queries to find bodies to truncate
BODY_QUERIES = {
    "py": "(function_definition body: (block) @body) (class_definition body: (block) @body)",
    "js": "(function_declaration body: (statement_block) @body) (method_definition body: (statement_block) @body) (arrow_function body: (statement_block) @body)",
    "ts": "(function_declaration body: (statement_block) @body) (method_definition body: (statement_block) @body) (arrow_function body: (statement_block) @body)",
    "go": "(function_declaration body: (block) @body) (method_declaration body: (block) @body)",
}


def _get_language(path: str) -> str | None:
    ext = path.split(".")[-1].lower() if "." in path else ""
    if ext in ("py"): return "py"
    if ext in ("js", "jsx"): return "js"
    if ext in ("ts", "tsx"): return "ts"
    if ext in ("go"): return "go"
    return None


def compress_file(source: str, path: str | None = None) -> tuple[str, float]:
    """Compress a source file using tree-sitter AST queries."""
    if not source or not source.strip():
        return source, 1.0

    original_size = len(source)
    lang_id = _get_language(path) if path else "py"
    
    if not lang_id or lang_id not in LANGUAGES:
        return compress_file_generic(source)

    # Encode once — all node.start_byte / node.end_byte values are byte offsets
    # into this UTF-8 representation, not string indices.
    source_bytes = source.encode("utf-8")

    language = LANGUAGES[lang_id]
    parser = Parser(language)
    tree = parser.parse(source_bytes)
    
    # 1. Strip comments, docstrings, logs
    query_scm = QUERIES.get(lang_id, "(comment) @strip")
    strip_matches = QueryCursor(Query(language, query_scm)).matches(tree.root_node)

    strip_ranges: list[tuple[int, int]] = []
    for _, capture_dict in strip_matches:
        for nodes in capture_dict.values():
            for node in nodes:
                strip_ranges.append((node.start_byte, node.end_byte))
        
    # 2. Truncate large bodies
    body_query_scm = BODY_QUERIES.get(lang_id, "")
    if body_query_scm:
        body_matches = QueryCursor(Query(language, body_query_scm)).matches(tree.root_node)
        body_nodes: list[Node] = [
            node
            for _, capture_dict in body_matches
            for nodes in capture_dict.values()
            for node in nodes
        ]
        for node in body_nodes:
            start_row = node.start_point[0]
            end_row = node.end_point[0]
            if end_row - start_row > _MAX_BODY_LINES + 2:
                # Find byte offset after the first N lines of the body.
                # We walk forward through source_bytes counting newlines so that
                # the arithmetic stays in byte-space (matches node.start_byte).
                mid_start_byte = node.start_byte
                curr_row = start_row
                while curr_row < start_row + _MAX_BODY_LINES:
                    nl_pos = source_bytes.find(b"\n", mid_start_byte)
                    if nl_pos == -1:
                        break
                    mid_start_byte = nl_pos + 1
                    curr_row += 1
                
                # Find the byte offset of the last line of the body.
                last_line_start = source_bytes.rfind(b"\n", 0, node.end_byte)
                if last_line_start > mid_start_byte:
                    strip_ranges.append((mid_start_byte, last_line_start))

    # Build compressed source (still working in bytes)
    strip_ranges.sort()
    merged: list[tuple[int, int]] = []
    if strip_ranges:
        curr_start, curr_end = strip_ranges[0]
        for next_start, next_end in strip_ranges[1:]:
            if next_start <= curr_end:
                curr_end = max(curr_end, next_end)
            else:
                merged.append((curr_start, curr_end))
                curr_start, curr_end = next_start, next_end
        merged.append((curr_start, curr_end))

    placeholder = _PLACEHOLDER.get(lang_id, "\n    # ... [structural compression] ...\n")
    result_bytes: list[bytes] = []
    last_end = 0
    for start, end in merged:
        result_bytes.append(source_bytes[last_end:start])
        # Insert a placeholder only for large stripped sections (> 100 bytes)
        if any(r for r in strip_ranges if r[0] == start and r[1] == end and (end - start) > 100):
            result_bytes.append(placeholder.encode("utf-8"))
        last_end = end
    result_bytes.append(source_bytes[last_end:])
    
    compressed = b"".join(result_bytes).decode("utf-8", errors="replace")
    
    # Remove excessive blank lines
    lines = [l for l in compressed.splitlines() if l.strip()]
    compressed = "\n".join(lines)
    
    ratio = len(compressed) / original_size if original_size > 0 else 1.0
    return compressed, ratio



def compress_file_generic(source: str) -> tuple[str, float]:
    """Fallback language-agnostic compression."""
    if not source or not source.strip():
        return source, 1.0

    original_size = len(source)
    lines: list[str] = []
    in_block_comment = False
    for line in source.splitlines():
        stripped = line.strip()
        if in_block_comment:
            # Look for the closing delimiter (may appear mid-line)
            if "*/" in stripped:
                in_block_comment = False
            continue  # skip everything inside the block comment
        if stripped.startswith("/*"):
            if "*/" not in stripped:  # multi-line: enter block-comment state
                in_block_comment = True
            continue  # skip the opening line regardless
        if not stripped or stripped.startswith("//") or stripped.startswith("#"):
            continue
        lines.append(line)

    compressed = "\n".join(lines)
    ratio = len(compressed) / original_size if original_size > 0 else 1.0
    return compressed, ratio



def estimate_tokens(text: str) -> int:
    """Rough token estimate."""
    return len(text) // 4
