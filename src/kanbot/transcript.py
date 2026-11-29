"""Readable transcripts of agent sessions, from Claude Code's stream-json logs.

kanbot-runner starts each agent as `claude -p --output-format stream-json`, writing one
JSON event per line to a log file. This turns those events into short entries a person
can follow: what the agent said, which tools it called and what came back, and how the
session ended. Thinking, hooks and rate-limit chatter are left out.

Reads go by byte offset, so a client that is following a live session asks only for
what was written since its last read. Only whole lines are read; a line still being
written waits for the next read.
"""

import json
from pathlib import Path

# How much of each piece of text an entry keeps.
TEXT_LIMIT = 4000
TOOL_LIMIT = 300
RESULT_LIMIT = 600
# How many entries a read returns at most, the newest ones.
ENTRY_LIMIT = 400
# What one tool's input is best summed up by, in order of preference.
INPUT_KEYS = ("command", "file_path", "pattern", "path", "url", "query", "description", "prompt")


def clip(text, limit):
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def tool_summary(name, data):
    if not isinstance(data, dict):
        return name
    for key in INPUT_KEYS:
        if isinstance(data.get(key), str) and data[key].strip():
            return f"{name}: {clip(data[key], TOOL_LIMIT)}"
    return name


def result_text(content):
    if isinstance(content, list):
        parts = [p.get("text", "") for p in content if isinstance(p, dict)]
        content = "\n".join(p for p in parts if p)
    return content if isinstance(content, str) else ""


def entries(event):
    """The transcript entries one stream-json event adds, as {kind, text} dicts."""
    kind, subtype = event.get("type"), event.get("subtype")
    if kind == "system" and subtype == "init":
        model = event.get("model")
        where = event.get("cwd") or "?"
        return [
            {
                "kind": "start",
                "text": f"Session started in {where}" + (f" ({model})" if model else ""),
            }
        ]
    if kind == "system" and subtype == "permission_denied":
        return [{"kind": "denied", "text": f"Refused {event.get('tool_name') or 'a tool'}"}]
    if kind == "result":
        failed = event.get("is_error") or subtype not in (None, "success")
        text = event.get("result") if isinstance(event.get("result"), str) else ""
        label = "Session failed" if failed else "Session finished"
        body = f"{label}: {clip(text, TEXT_LIMIT)}" if text.strip() else label
        return [{"kind": "error" if failed else "done", "text": body}]
    if kind not in ("assistant", "user"):
        return []
    content = (event.get("message") or {}).get("content")
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    found = []
    for part in content if isinstance(content, list) else []:
        if not isinstance(part, dict):
            continue
        if kind == "assistant" and part.get("type") == "text" and part.get("text", "").strip():
            found.append({"kind": "text", "text": clip(part["text"], TEXT_LIMIT)})
        elif kind == "assistant" and part.get("type") == "tool_use":
            text = tool_summary(part.get("name") or "tool", part.get("input"))
            found.append({"kind": "tool", "text": text})
        elif kind == "user" and part.get("type") == "tool_result":
            text = clip(result_text(part.get("content")), RESULT_LIMIT)
            found.append({"kind": "error" if part.get("is_error") else "output", "text": text})
    return found


def read_transcript(path, after=0):
    """Entries from the log at path, starting at byte offset after.

    Returns {"entries", "offset", "skipped"}: offset is where the next read should start,
    and skipped counts the older entries left out to keep within ENTRY_LIMIT.
    """
    path = Path(path) if path else None
    if path is None or not path.is_file():
        return {"entries": [], "offset": 0, "skipped": 0}
    with path.open("rb") as log:
        log.seek(after)
        data = log.read()
    end = data.rfind(b"\n") + 1
    found = []
    for line in data[:end].splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            found.extend(entries(event))
    skipped = max(0, len(found) - ENTRY_LIMIT)
    return {"entries": found[skipped:], "offset": after + end, "skipped": skipped}
