"""The log search of the tools k8s_logs and node_container_logs: since, until, match and context.

ANSI also serves ci_build_log: it removes the color codes of a terminal log."""

import dataclasses
import datetime
import re
from typing import TYPE_CHECKING, Any

from ktest_api import (
    Items,
    LogLine,
)
from mcp.server.mcpserver.exceptions import ToolError

from .utils import (
    bound,
    literal,
)

if TYPE_CHECKING:
    from .profiles import Bounds  # profiles.py imports the toolsets, and they import this module


ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")  # a color or cursor code in a terminal log


@dataclasses.dataclass(frozen=True)
class LogQuery:
    """The checked arguments of a log search of k8s_logs or node_container_logs (log_query()), and what the tool
    asks of the source."""

    tail: int  # the tail that the tool applies
    since: datetime.datetime | None
    until: datetime.datetime | None
    match: str | None
    context: int
    source_tail: int | None  # the tail that the source gets: None for a scan (until or match)
    max_bytes: int  # the bytes that the source sends: log_bytes, or log_scan_bytes for a scan


def rfc3339(text: str, name: str) -> datetime.datetime:
    """Read a time argument of a log tool: RFC 3339 with a zone, for example "2026-12-20T10:00:00Z".

    Returns:
        The time, with its zone.

    Raises:
        ToolError: the text is not such a time, or it has no zone."""
    try:
        found = datetime.datetime.fromisoformat(text)
    except ValueError as e:
        raise ToolError(f"{name} {text[:40]!r} is not an RFC 3339 time such as 2026-12-20T10:00:00Z") from e
    if found.tzinfo is None:
        raise ToolError(f"{name} {text[:40]!r} has no zone: add Z (UTC) or an offset such as +01:00")
    return found


def log_query(
    bounds: "Bounds",
    tail: int | None,
    since: str | None,
    until: str | None,
    match: str | None,
    context: int | None,
) -> LogQuery:
    """Check the arguments of a log search and select what the tool asks of the source.

    Returns:
        The LogQuery.

    Raises:
        ToolError: tail is less than 1; since or until is not an RFC 3339 time with a zone; match is empty, longer
            than text_arg_chars, or has a NUL; context is given without match, or is not 0 to bounds.log_context."""
    size = bound(tail, bounds.log_lines, "tail")
    literal(match, bounds.text_arg_chars, "match")
    if context is not None and match is None:
        raise ToolError("context needs match")
    if context is not None and not 0 <= context <= bounds.log_context:
        raise ToolError(f"context must be 0 to {bounds.log_context}")
    scan = until is not None or match is not None
    return LogQuery(
        tail=size,
        since=rfc3339(since, "since") if since is not None else None,
        until=rfc3339(until, "until") if until is not None else None,
        match=match,
        context=context or 0,
        source_tail=None if scan else size,
        max_bytes=bounds.log_scan_bytes if scan else bounds.log_bytes,
    )


def log_groups(lines: list[LogLine], match: str, context: int, tail: int) -> list[list[LogLine]]:
    """Select the last `tail` lines that contain match, each with `context` lines before and after it. Two
    groups that overlap or touch become one group.

    Returns:
        The groups, in the order of the lines.

    Raises:
        Nothing."""
    hits = [i for i, line in enumerate(lines) if match in line.text][-tail:]
    spans: list[list[int]] = []
    for i in hits:
        lo, hi = max(0, i - context), min(len(lines), i + context + 1)
        if spans and lo <= spans[-1][1]:
            spans[-1][1] = hi
        else:
            spans.append([lo, hi])
    return [lines[lo:hi] for lo, hi in spans]


def log_answer(found: Items[LogLine] | None, q: LogQuery, log_bytes: int) -> dict[str, Any] | None:
    """Make the answer of k8s_logs and node_container_logs: select the lines by since and until (to the
    microsecond), select the tail or the matches with their context, and cut the text to log_bytes (the
    start stays, as in ci_build_log). Each line starts with its time.

    Returns:
        {tail, truncated, text}, or None if found is None. truncated is True if the source cut the log
        (log_bytes, or log_scan_bytes for a scan) or if log_bytes cut the text.

    Raises:
        Nothing."""
    if found is None:
        return None
    lines = [
        line
        for line in found
        if (q.since is None or line.time >= q.since) and (q.until is None or line.time <= q.until)
    ]
    groups = log_groups(lines, q.match, q.context, q.tail) if q.match is not None else [lines[-q.tail :]]
    text = "\n--\n".join("\n".join(f"{log_stamp(line.time)} {line.text}" for line in g) for g in groups if g)
    data = text.encode()
    cut = len(data) > log_bytes
    if cut:
        text = data[:log_bytes].decode(errors="ignore")
    return {"tail": q.tail, "truncated": found.truncated or cut, "text": text}


def log_stamp(when: datetime.datetime) -> str:
    """Write the time of a log line: RFC 3339 in UTC, to the microsecond. Returns the text. Raises nothing."""
    return when.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
