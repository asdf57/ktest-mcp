"""The pages of a large answer: the Pager and the tool result_page. The server sends each answer through
Pager.reply(), in one place (AuditedServer.call_tool).

The result contract of each tool:
- null ("not there"),
- or a small object,
- or an object with exactly one of items (a list) or text (a str). Scalar context fields can stand beside
  them. truncated (a bool) is the one context field with a header name: the header carries it.

The rules of a reply:
- An answer of at most page_bytes (UTF-8 bytes of its JSON) goes as it is, with no header.
- Else the Pager keeps a snapshot of the answer and sends one page: the header, the context fields and a
  slice of items or text. result_page(cursor, page) gives each other page of the snapshot.
- A page holds at least one item. A text page ends at a line end, else at a character.
- An item, or a small object, of more than object_bytes is an error. So is an answer of more than
  cache_bytes.
- The tools of NEWEST_FIRST start on the last page: the newest data. The pages fill from the newest end.

The Pager runs only in the event loop of the server (result_page is async), so it needs no lock."""

import collections
import dataclasses
import json
import secrets
import time
from typing import TYPE_CHECKING, Any

from mcp.server.mcpserver.exceptions import ToolError

if TYPE_CHECKING:
    from .profiles import Bounds  # profiles.py imports the tool modules

PAGE_TOOL = "result_page"

# The page number for the size of the header: a page number has fewer digits.
PAGE_NUMBER = 10**9

# The fields of the header of a page, in their order. A context field of a tool must not use one, except
# truncated (a bool from the tool).
HEADER = ("count", "page", "pages", "cursor", "truncated", "hint", "fetched_at")

# The tools whose newest data is at the end: their first reply is the last page.
NEWEST_FIRST = ("k8s_logs", "node_container_logs", "node_journal", "node_kernel_problems", "k8s_events", "ci_build_log")

# The arguments of each tool that narrow its answer (the line "Narrow with:" of its docstring). A tool that is not
# here has no arguments that narrow it.
NARROW: dict[str, tuple[str, ...]] = {
    "node_journal": ("units", "match", "boot", "since", "until", "priority", "kernel", "tail"),
    "node_kernel_problems": ("boot", "tail"),
    "node_processes": ("name",),
    "node_packages": ("pattern",),
    "node_apt_history": ("package", "since"),
    "node_containers": ("state", "pod", "name"),
    "node_neighbors": ("interface",),
    "node_nftables_chains": ("family",),
    "node_link_stats": ("match",),
    "node_images": ("name",),
    "node_modules": ("name",),
    "node_sandboxes": ("namespace", "state"),
    "k8s_top_pods": ("node", "namespace", "limit"),
    "ci_builds": ("limit",),
    "k8s_list": ("namespace", "label_selector", "field_selector", "limit"),
    "k8s_events": ("namespace", "object_name", "warnings_only", "limit"),
    "k8s_nodes": ("limit",),
    "k8s_pods": ("namespace", "label_selector", "node", "limit"),
    "k8s_workloads": ("kind", "namespace", "limit"),
    "k8s_logs": ("tail", "since", "until", "match", "context"),
    "node_container_logs": ("tail", "since", "until", "match", "context"),
    "ci_build_log": ("tail", "start", "match"),
}

# The hint of k8s_logs and node_container_logs for truncated: true. log_bytes cut the answer, or (with until or
# match) log_scan_bytes stopped the scan. The answer does not tell which, so the hint tells both.
LOG_TRUNCATED = (
    "the newest lines are missing: give a smaller tail; "
    "with until or match, the scan stopped before the end of the log: give a later since"
)
# The hint of a tool for truncated: true. Each other tool gets TRUNCATED.
TRUNCATED = "truncated: the source has more; give narrowing arguments"
TRUNCATED_HINTS = {
    "k8s_logs": LOG_TRUNCATED,
    "node_container_logs": LOG_TRUNCATED,
    "ci_build_log": "the log is longer than the bound; these lines are not the end of the build",
}

# The hint of a tool with tail when the answer has tail entries or lines: older data can exist.
# The default tail is the bound, and a larger tail gives the bound: thus the hints tell until= or start=.
OLDER_HINTS = {
    "node_journal": "the newest {tail} entries; older data can exist: use until= (a larger tail stops at the bound)",
    "node_kernel_problems": (
        "the newest {tail} entries; older data can exist: use node_journal with kernel=true and until="
    ),
    "k8s_logs": "the newest {tail} lines; older data can exist: use until= (a larger tail stops at the bound)",
    "node_container_logs": (
        "the newest {tail} lines; older data can exist: use until= (a larger tail stops at the bound)"
    ),
    "ci_build_log": "the newest {tail} lines; older data can exist: use start=",
}


def encode(value: Any) -> str:
    """Write a value as compact JSON, with the characters as they are (not as \\u escapes).

    Returns:
        The JSON text.

    Raises:
        Nothing for plain data."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def size(text: str) -> int:
    """Returns the count of UTF-8 bytes of the text. Raises nothing."""
    return len(text.encode())


def text_size(piece: str) -> int:
    """Returns the count of bytes of the piece inside a JSON string (with its escapes). Raises nothing."""
    return size(encode(piece)) - 2


def lines_of(text: str) -> list[str]:
    """Split a text into lines. Each line keeps its "\\n". Thus "".join() of the lines is the text.

    Returns:
        The lines. An empty text gives [].

    Raises:
        Nothing."""
    parts = text.split("\n")
    return [p + "\n" for p in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def split_line(line: str, budget: int) -> list[str]:
    """Cut a line into pieces of at most budget bytes each (in a JSON string), at a character boundary.

    Returns:
        The pieces, at least one character each. "".join() of the pieces is the line.

    Raises:
        Nothing."""
    pieces = []
    while line:
        low, high = 1, len(line)  # the longest start of line that fits; one character always goes
        while low < high:
            middle = (low + high + 1) // 2
            if text_size(line[:middle]) <= budget:
                low = middle
            else:
                high = middle - 1
        pieces.append(line[:low])
        line = line[low:]
    return pieces


def groups(sizes: list[int], budget: int, gap: int, newest_first: bool) -> list[tuple[int, int]]:
    """Put units of the given sizes on pages, in order. A page holds at most budget bytes (each unit and a
    gap between two units), but at least one unit.

    newest_first: fill the pages from the end. Then only the first page can be partly full.

    Returns:
        The (start, end) of the units of each page, in the order of the units.

    Raises:
        Nothing."""
    order = range(len(sizes) - 1, -1, -1) if newest_first else range(len(sizes))
    found: list[list[int]] = []
    used = 0
    for i in order:
        if found and used + gap + sizes[i] <= budget:
            found[-1].append(i)
            used += gap + sizes[i]
        else:
            found.append([i])
            used = sizes[i]
    spans = [(min(g), max(g) + 1) for g in found]
    return sorted(spans)


def narrow(tool: str) -> str:
    """Returns the words that tell how to make the answer of a tool smaller. Raises nothing."""
    names = NARROW.get(tool)
    return f"narrow with {', '.join(names)}" if names else "the tool has no arguments that narrow it"


def hint(tool: str, truncated: bool, tail: Any, count: int) -> str:
    """Get the hint of a page: what the agent can do next.

    Returns:
        The parts that apply, joined with "; ".

    Raises:
        Nothing."""
    if tool == "k8s_events":
        parts = ["Narrow with namespace, object_name or warnings_only first; or call result_page(cursor, page)"]
    elif tool in NARROW:
        parts = [f"Narrow with {', '.join(NARROW[tool])} first; or call result_page(cursor, page)"]
    else:
        parts = ["Call result_page(cursor, page) for another page"]
    if truncated:
        parts.append(TRUNCATED_HINTS.get(tool, TRUNCATED))
    if tool in OLDER_HINTS and isinstance(tail, int) and count >= tail:
        parts.append(OLDER_HINTS[tool].format(tail=tail))
    return "; ".join(parts)


@dataclasses.dataclass(frozen=True)
class Reply:
    """The text of one reply, and where it is in its snapshot (page 0: the answer as it is)."""

    text: str
    page: int = 0
    pages: int = 0
    cursor: str = ""
    origin: str = ""  # the tool that gave the answer


@dataclasses.dataclass(frozen=True)
class Snapshot:
    """The pages of one answer."""

    tool: str
    pages: list[str]
    size: int  # the bytes of all pages


class Pager:
    """The snapshots of the large answers of one server process. The cache holds at most cache_bytes of
    pages: a new snapshot removes the oldest snapshots until it fits."""

    def __init__(self, bounds: "Bounds") -> None:
        """Keep the bounds: page_bytes, object_bytes and cache_bytes. Raises nothing."""
        self.bounds = bounds
        self.snapshots: collections.OrderedDict[str, Snapshot] = collections.OrderedDict()
        self.used = 0  # the bytes of all snapshots

    def reply(self, tool: str, value: Any) -> Reply:
        """Make the reply of a tool to its answer. A large answer becomes pages: the reply is its first page
        (the last page for a tool of NEWEST_FIRST).

        Returns:
            The Reply.

        Raises:
            ToolError: an item, or an answer without items or text, is larger than object_bytes; the answer
                is larger than cache_bytes. The message names the narrowing arguments of the tool, except for an
                answer without items or text."""
        text = encode(value)
        total = size(text)
        if total <= self.bounds.page_bytes:
            return Reply(text)
        body = next((k for k in ("items", "text") if isinstance(value, dict) and k in value), None)
        if body is None:
            if total > self.bounds.object_bytes:
                raise ToolError(f"{tool}: the object is larger than the bound object_bytes ({total} bytes)")
            return Reply(text)  # a small object: it cannot be cut
        if total > self.bounds.cache_bytes:
            raise ToolError(f"{tool}: the answer is larger than the bound cache_bytes ({total} bytes); {narrow(tool)}")
        cursor = secrets.token_urlsafe(12)
        pages = self.pages(tool, value, body, cursor)
        self.keep(cursor, Snapshot(tool, pages, sum(map(size, pages))))
        page = len(pages) if tool in NEWEST_FIRST else 1
        return Reply(pages[page - 1], page, len(pages), cursor, tool)

    def pages(self, tool: str, value: dict[str, Any], body: str, cursor: str) -> list[str]:
        """Cut the answer into the JSON texts of its pages. Each page has the header, the context fields and
        a slice of value[body].

        Returns:
            The texts of the pages, in order.

        Raises:
            ToolError: an item is larger than object_bytes."""
        whole = value[body]
        if body == "items":
            units: list[Any] = list(whole)
            sizes = [size(encode(u)) for u in units]
            largest = max(sizes, default=0)
            if largest > self.bounds.object_bytes:
                raise ToolError(
                    f"{tool}: an item is larger than the bound object_bytes ({largest} bytes); {narrow(tool)}"
                )
            count, gap = len(units), 1  # the comma between two items
        else:
            units = lines_of(whole)
            count, gap = len(units), 0
        truncated = bool(value.get("truncated", False))
        context = {k: v for k, v in value.items() if k not in (body, "truncated")}
        header = {
            "count": count,
            "page": PAGE_NUMBER,
            "pages": PAGE_NUMBER,
            "cursor": cursor,
            "truncated": truncated,
            "hint": hint(tool, truncated, value.get("tail"), count),
            "fetched_at": int(time.time()),
        }
        empty: Any = [] if body == "items" else ""
        budget = max(self.bounds.page_bytes - size(encode(header | context | {body: empty})), 1)
        if body == "text":
            units = [piece for line in units for piece in split_line(line, budget)]
        sizes = [size(encode(u)) for u in units] if body == "items" else [text_size(u) for u in units]
        spans = groups(sizes, budget, gap, tool in NEWEST_FIRST)
        return [
            encode(
                header
                | {"page": i, "pages": len(spans)}
                | context
                | {body: units[start:end] if body == "items" else "".join(units[start:end])}
            )
            for i, (start, end) in enumerate(spans, 1)
        ]

    def keep(self, cursor: str, snapshot: Snapshot) -> None:
        """Put a snapshot in the cache. Remove the oldest snapshots until it fits in cache_bytes.

        Raises:
            ToolError: the snapshot alone is larger than cache_bytes."""
        if snapshot.size > self.bounds.cache_bytes:
            raise ToolError(
                f"{snapshot.tool}: the answer is larger than the bound cache_bytes ({snapshot.size} bytes); "
                f"{narrow(snapshot.tool)}"
            )
        while self.snapshots and self.used + snapshot.size > self.bounds.cache_bytes:
            _, old = self.snapshots.popitem(last=False)
            self.used -= old.size
        self.snapshots[cursor] = snapshot
        self.used += snapshot.size

    def origin(self, cursor: Any) -> Snapshot | None:
        """Returns the snapshot of a cursor, or None if the cache does not have it. Raises nothing."""
        return self.snapshots.get(cursor) if isinstance(cursor, str) else None

    async def result_page(self, cursor: str, page: int) -> str:
        """One page of a large answer of another tool. A tool sends a large answer in pages: its reply has
        count, page, pages, cursor, truncated, hint and fetched_at, and one page of items or text. Give the
        cursor of that reply and a page number from 1 to pages. The pages are a snapshot: they do not change.
        truncated tells if the source has more data than the answer; the pages do not set it.

        Returns:
            The page, with the same header.

        Raises:
            ToolError: the server does not have the cursor (it is from another server process, or a newer
                answer pushed it out of the cache): call the tool again. This is the one "not there" that is
                an error, not null. Also: page is not 1 to pages."""
        found = self.snapshots.get(cursor)
        if found is None:
            raise ToolError("no answer for this cursor: call the tool again")
        if not 1 <= page <= len(found.pages):
            raise ToolError(f"page must be 1 to {len(found.pages)}")
        return found.pages[page - 1]
