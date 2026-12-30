"""Adapt the Python Claude Agent SDK to the relay's session and event format."""

from __future__ import annotations

import asyncio
import pathlib
import time
from contextlib import aclosing
from functools import partial
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    StreamEvent,
    TextBlock,
    get_session_messages,
    list_sessions,
    query,
)
from record_trace import RelayTrace


def list_local_projects() -> list[str]:
    seen: set[str] = set()
    for session in list_sessions():
        if not session.cwd:
            continue
        try:
            directory = pathlib.Path(session.cwd).resolve(strict=True)
            if directory.is_dir():
                seen.add(str(directory))
        except (OSError, ValueError):
            continue
    return sorted(seen or {str(pathlib.Path.cwd().resolve())})


def list_local_sessions(projects: list[str]) -> list[dict[str, Any]]:
    sessions = []
    for directory in projects:
        for item in list_sessions(directory=directory, include_worktrees=False):
            sessions.append(
                {
                    "id": item.session_id,
                    "project": directory,
                    "title": item.custom_title or item.summary or item.first_prompt or "Untitled",
                    "modified": item.last_modified,
                }
            )
    return sorted(sessions, key=lambda item: item["modified"], reverse=True)


def read_local_session(session: dict[str, Any]) -> list[dict[str, str]]:
    messages = []
    for entry in get_session_messages(session["id"], directory=session["project"]):
        content = entry.message.get("content") if isinstance(entry.message, dict) else None
        if isinstance(content, list):
            content = "\n".join(
                block["text"] for block in content if isinstance(block, dict) and block.get("type") == "text"
            )
        if isinstance(content, str) and content and not entry.parent_tool_use_id:
            messages.append({"role": entry.type, "text": content})
    return messages


async def run_local_turn(
    session: dict[str, Any],
    prompt: str,
    resume: bool,
    events: asyncio.Queue[dict[str, Any] | None],
    ask: Any,
    execution: dict[str, Any],
) -> None:
    """Stream one turn and close the SDK process when the relay cancels its worker."""
    options_overrides = execution.copy()
    trace = options_overrides.pop("trace", None) or RelayTrace(None)
    request = options_overrides.pop("trace_request", None)
    options: dict[str, Any] = {
        "cwd": session["project"],
        "cli_path": pathlib.Path.home() / ".local" / "bin" / "claude.exe",
        "permission_mode": "default",
        "setting_sources": ["user", "project", "local"],
        "include_partial_messages": True,
        "stderr": partial(record_cli_stderr, trace=trace, request=request),
        **options_overrides,
        "can_use_tool": ask,
        "resume" if resume else "session_id": session["id"],
    }

    async def prompt_stream():
        # The SDK permission callback needs the streaming input transport.
        yield {"type": "user", "message": {"role": "user", "content": prompt}}

    streamed = False
    started = time.monotonic()
    received = 0
    trace.event("claude.launch", request=request, resumed=resume, custom_cli=options["cli_path"] is not None)
    try:
        async with aclosing(query(prompt=prompt_stream(), options=ClaudeAgentOptions(**options))) as result:
            async for item in result:
                received += 1
                if received == 1:
                    trace.event("claude.first_event", request=request, duration_ms=round((time.monotonic() - started) * 1000))
                if isinstance(item, StreamEvent) and not item.parent_tool_use_id:
                    delta = item.event.get("delta", {})
                    if item.event.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
                        streamed = True
                        events.put_nowait({"type": "text", "text": delta["text"]})
                elif isinstance(item, AssistantMessage) and not item.parent_tool_use_id:
                    if item.error:
                        raise RuntimeError(f"Claude Code reported {item.error}")
                    if not streamed:
                        for block in item.content:
                            if isinstance(block, TextBlock):
                                events.put_nowait({"type": "text", "text": block.text})
                    streamed = False
                elif isinstance(item, ResultMessage):
                    trace.event("claude.result", request=request, succeeded=not item.is_error)
                    if item.is_error:
                        raise RuntimeError("Claude Code could not finish. Check sign-in and project access.")
                    events.put_nowait({"type": "done"})
                    return
        raise RuntimeError("Claude Code stopped before returning a result.")
    except asyncio.CancelledError:
        trace.event("claude.cancelled", request=request)
        raise
    except Exception as error:
        trace.failure("claude.failed", error, request=request)
        events.put_nowait({"type": "error", "message": str(error)})
    finally:
        trace.event(
            "claude.closed", request=request, events=received,
            duration_ms=round((time.monotonic() - started) * 1000),
        )
        events.put_nowait(None)


def record_cli_stderr(line: str, *, trace: RelayTrace, request: int | None) -> None:
    """Classify known failure signals in CLI output without storing the line."""
    if not trace.enabled:
        return
    lowered = line.lower()
    trace.event(
        "claude.stderr", request=request, characters=len(line),
        authentication=any(signal in lowered for signal in ("401", "403", "not logged in", "authentication")),
        connection=any(signal in lowered for signal in ("econnrefused", "econnreset", "timed out", "certificate")),
        rate_limit=any(signal in lowered for signal in ("429", "rate limit")),
    )
