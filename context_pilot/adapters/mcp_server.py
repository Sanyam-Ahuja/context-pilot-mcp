"""MCP adapter for context-pilot.

It provides tools for:
- read_file: Intercepts reads to track usage and automatically optimize context
- track_file: Register a file read that happened via native agent tools
- optimize_context: Surfaces eviction candidates with imperative instructions
- drop_file: Mark a file as dropped
- start_task: Advance the turn counter (call at the start of each new task)
- status: View context staleness
"""

from __future__ import annotations

import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from context_pilot import (
    EventType,
    EvictionConfig,
    Tracker,
    evaluate,
    format_status_table,
    format_suggestions,
    compress_file,
    compress_file_generic,
)

mcp = FastMCP("context-pilot")
SESSION_DIR = Path(os.environ.get("CONTEXT_PILOT_DIR", ".context-pilot"))

# Banner prepended to compressed responses so the agent is never silently misled.
_COMPRESSION_BANNER = """\
# ╔══════════════════════════════════════════════════════════════╗
# ║  ⚠  CONTEXT-PILOT: COMPRESSED VIEW — NOT FULL SOURCE        ║
# ║  Function bodies > 8 lines are truncated.                   ║
# ║  You are working from a skeleton. Reasoning about           ║
# ║  implementation details may be unreliable.                  ║
# ║  Use read_file(path, compress_if_stale=False) for full src. ║
# ╚══════════════════════════════════════════════════════════════╝
"""


def _get_tracker() -> Tracker:
    """Load or initialize the tracker."""
    tracker = Tracker(session_dir=SESSION_DIR)
    tracker.load()
    return tracker


@mcp.tool()
def read_file(path: str, compress_if_stale: bool = True) -> str:
    """Read a file from disk. Tracks the read and compresses stale files.

    When a file is compressed, the returned content is prefixed with a
    clearly visible warning banner so you always know when you are working
    from a skeleton rather than full source.

    Args:
        path: Path to the file to read.
        compress_if_stale: If True (default), compresses files with staleness > 0.5
            by stripping comments, docstrings, and truncating large function bodies.
            Set to False to always receive full source regardless of staleness.
    """
    tracker = _get_tracker()

    try:
        content = Path(path).read_text(encoding="utf-8")
    except OSError as e:
        return f"Error reading file {path}: {e}"

    tracker.record(path, EventType.READ)
    tracker.update_token_count(path, len(content) // 4)

    # Compress stale files — but always tell the agent what happened.
    state = tracker.get_state(path)
    if compress_if_stale and state and state.staleness > 0.5 and not state.compressed:
        compressed, _ = compress_file(content, path=path)
        tracker.mark_compressed(path, len(compressed) // 4)
        tracker.save()
        return _COMPRESSION_BANNER + compressed

    tracker.save()
    return content



@mcp.tool()
def optimize_context(budget: int = 128000, pressure: float = 0.8) -> str:
    """Evaluate context and get instructions on which files to drop or compress.
    
    Args:
        budget: Maximum token budget for context window.
        pressure: Threshold (0.0 to 1.0) above which to suggest drops.
    """
    tracker = _get_tracker()
    states = tracker.get_all_states()
    
    if not states:
        return "Context is empty. No optimizations needed."

    config = EvictionConfig.load_from_file()
    if budget != 128000:
        config.max_context_tokens = budget
    if pressure != 0.8:
        config.pressure_threshold = pressure

    results = evaluate(
        states=states,
        current_turn=tracker.current_turn,
        config=config,
    )
    
    if not results:
        return "Context usage is within healthy limits. No action required."

    suggestions = format_suggestions(results)
    header = "⚠️ CONTEXT OVERFLOW DETECTED ⚠️\n"
    header += "You are carrying stale files that are eating your token budget.\n"
    header += "To maintain performance and accuracy, you MUST execute the following actions:\n\n"
    
    return (
        header + suggestions +
        "\n\nFor each file marked DROP: call the `drop_file` tool with that path. "
        "For each file marked COMPRESS: it will be compressed automatically on the next `read_file` call."
    )



@mcp.tool()
def drop_file(path: str) -> str:
    """Drop a file from the context manager's tracking.
    
    Call this after you (the agent) have removed the file from your context window.
    """
    tracker = _get_tracker()
    tracker.remove(path)
    tracker.save()
    return f"Successfully stopped tracking {path}."


@mcp.tool()
def status() -> str:
    """Show current tracking status and staleness of all files."""
    tracker = _get_tracker()
    states = tracker.get_all_states()
    if not states:
        return "No files are currently being tracked."
        
    return format_status_table(states, tracker.current_turn)


@mcp.tool()
def track_file(path: str) -> str:
    """Register a file read that happened via your native file-reading tools.

    context-pilot can only track staleness for files read through read_file.
    If you read a file using your built-in tools, call track_file(path) so
    the staleness model stays accurate. Without this, actively-used files
    look stale and may be incorrectly flagged for compression or eviction.

    Args:
        path: Path to the file you just read via native tools.
    """
    tracker = _get_tracker()
    try:
        token_count = len(Path(path).read_text(encoding="utf-8")) // 4
    except OSError:
        token_count = 0

    tracker.record(path, EventType.READ)
    if token_count > 0:
        tracker.update_token_count(path, token_count)
    tracker.save()

    return f"Registered read for {path} ({token_count:,} estimated tokens)."


@mcp.tool()
def start_task() -> str:
    """Advance the turn counter. Call this at the start of every new task or subtask.

    context-pilot uses turns (not wall-clock time) to measure staleness. Calling
    this once per conversation turn keeps staleness scores accurate. Without it,
    all files appear perpetually fresh and no eviction recommendations will fire.
    """
    tracker = _get_tracker()
    turn = tracker.advance_turn()
    tracker.save()
    return f"Turn {turn} started. Staleness scores updated."


if __name__ == "__main__":
    mcp.run()
