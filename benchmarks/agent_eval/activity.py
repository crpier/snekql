"""Summarize observed Pi activity without retaining command or tool contents."""

import json
from dataclasses import dataclass
from typing import BinaryIO

_STANDALONE_SMOKE = {"python smoke.py", "python3 smoke.py"}


@dataclass(frozen=True)
class ActivityReport:
    assistant_messages: int
    bash_calls_completed: int
    bash_calls_failed: int
    bash_calls_unfinished: int
    first_standalone_smoke_success_seconds: float | None
    stream_parseable: bool


def _elapsed(start_ms: int | None, end_ms: object) -> float | None:
    if start_ms is None or type(end_ms) is not int or end_ms < start_ms:
        return None
    return (end_ms - start_ms) / 1000


def measure_activity(events: BinaryIO) -> ActivityReport:
    prompt_ms: int | None = None
    smoke_seconds: float | None = None
    assistant_messages = 0
    failed = 0
    parseable = True
    starts: set[str] = set()
    standalone: set[str] = set()
    finished: set[str] = set()
    for line in events:
        try:
            record = json.loads(line)
        except ValueError, UnicodeError:
            parseable = False
            continue
        match record:
            case {
                "type": "tool_execution_start",
                "toolName": "bash",
                "toolCallId": str() as id_,
                "args": {"command": str() as command},
            }:
                starts.add(id_)
                if command.strip() in _STANDALONE_SMOKE:
                    standalone.add(id_)
            case {
                "type": "message_end",
                "message": {"role": "user", "timestamp": int() as ms},
            } if prompt_ms is None:
                prompt_ms = ms
            case {"type": "message_end", "message": {"role": "assistant"}}:
                assistant_messages += 1
            case {
                "type": "message_end",
                "message": {
                    "role": "toolResult",
                    "toolName": "bash",
                    "toolCallId": str() as id_,
                    "isError": bool() as is_error,
                } as message,
            } if id_ not in finished:
                finished.add(id_)
                if is_error:
                    failed += 1
                elif smoke_seconds is None and id_ in standalone:
                    smoke_seconds = _elapsed(prompt_ms, message.get("timestamp"))
    return ActivityReport(
        assistant_messages,
        len(finished),
        failed,
        len(starts - finished),
        smoke_seconds,
        parseable,
    )
