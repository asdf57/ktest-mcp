"""The shared parts of the tools: the call wrapper ask(), plain(), the bounds and the parsers."""

import dataclasses
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, ClassVar, Literal, ParamSpec, Protocol, TypeVar

from ktest_api import (
    Error,
    JSONError,
    Node,
    Platform,
    concourse,
)
from mcp.server.mcpserver.exceptions import ToolError

if TYPE_CHECKING:
    from ..profiles import Profile  # profiles.py imports this module for Toolset


@dataclasses.dataclass(frozen=True)
class ToolContext:
    """What the server gives each toolset when it starts.

    - api: the Platform of the site.
    - profile: the profile of the server.
    - ci: the Concourse. None: the server has no CI tool."""

    api: Platform
    profile: "Profile"
    ci: concourse.Concourse | None


class Toolset(Protocol):
    """The contract of a toolset: a class in tools/ whose public methods are tools.

    - category: the name of the toolset in the start log, for example "read".
    - read_only: the MCP hint read_only_hint of each tool of the toolset.
    - __init__ takes the ToolContext."""

    category: ClassVar[str]
    read_only: ClassVar[bool]

    def __init__(self, ctx: ToolContext) -> None: ...


P = ParamSpec("P")
R = TypeVar("R")

# Filesystems that node_filesystems leaves out unless pseudo=true: they use no disk.
PSEUDO_FILESYSTEMS = {"tmpfs", "devtmpfs", "overlay", "squashfs", "nsfs", "efivarfs"}

PRESSURE = ("cpu", "memory", "io")

# The families of nftables: the argument family of node_nftables_chains and node_nftables.
NftFamily = Literal["ip", "ip6", "inet", "arp", "bridge", "netdev"]

# The field of a row of k8s_top_pods that each value of its argument sort sorts by.
TOP_SORT = {"cpu": "cpu_cores", "memory": "memory_bytes"}


def ask(fn: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> R:
    """Call a ktest-api method for a tool.

    Returns:
        The result of fn, as fn returns it.

    Raises:
        ToolError: fn raises a ktest_api.Error. The agent gets its message. Other exceptions of fn
            pass through unchanged."""
    try:
        return fn(*args, **kwargs)
    except Error as e:
        raise ToolError(str(e)) from e


def parse_meminfo(node: str, text: str) -> dict[str, int]:
    """Read /proc/meminfo: "Name:   1234 kB" lines.

    Returns:
        The values in MiB, by name. An empty text gives {}.

    Raises:
        JSONError: a line has no colon, or its value is not a number."""
    found: dict[str, int] = {}
    for line in text.splitlines():
        name, sep, value = line.partition(":")
        words = value.split()
        if not sep or not words or not words[0].isdigit():
            raise JSONError(f"{node}: /proc/meminfo: a line of a wrong form: {line[:100]!r}")
        found[name.strip()] = int(words[0]) // 1024
    return found


def parse_loadavg(node: str, text: str) -> dict[str, str]:
    """Read /proc/loadavg: "0.10 0.20 0.30 1/234 5678".

    Returns:
        The load of 1, 5 and 15 minutes, and the running and the total count of tasks.

    Raises:
        JSONError: the text has fewer than 4 fields."""
    words = text.split()
    if len(words) < 4:
        raise JSONError(f"{node}: /proc/loadavg: a wrong form: {text[:100]!r}")
    return {"1m": words[0], "5m": words[1], "15m": words[2], "running/total": words[3]}


def bound(arg: int | None, ceiling: int, name: str) -> int:
    """The size for a call of ktest-api: the value of the agent, at most the ceiling (a field of Bounds).
    No value gives the ceiling.

    Returns:
        min(arg or ceiling, ceiling).

    Raises:
        ToolError: arg is less than 1."""
    if arg is not None and arg < 1:
        raise ToolError(f"{name} must be 1 or more")
    return min(arg or ceiling, ceiling)


def literal(text: str | None, chars: int, name: str) -> str | None:
    """Check a free-text argument of the agent: at most `chars` characters.

    Returns:
        The text as it is, or None for None.

    Raises:
        ToolError: the text is longer than chars, or it has a NUL character."""
    if text is not None and len(text) > chars:
        raise ToolError(f"{name} must have at most {chars} characters")
    if text is not None and "\x00" in text:
        raise ToolError(f"{name} must not have a NUL character")
    return text


# The suffixes of a Kubernetes quantity, and their factors.
QUANTITY_SUFFIXES = {
    "Ki": 2**10,
    "Mi": 2**20,
    "Gi": 2**30,
    "Ti": 2**40,
    "Pi": 2**50,
    "Ei": 2**60,
    "n": 1e-9,
    "u": 1e-6,
    "m": 1e-3,
    "": 1,
    "k": 1e3,
    "M": 1e6,
    "G": 1e9,
    "T": 1e12,
    "P": 1e15,
    "E": 1e18,
}
QUANTITY = re.compile(r"([0-9.]+(?:[eE][+-]?[0-9]+)?)(Ki|Mi|Gi|Ti|Pi|Ei|n|u|m|k|M|G|T|P|E|)")


def quantity(text: str | None) -> float | None:
    """Read a Kubernetes quantity, for example "4", "3800m", "16318472Ki" or "2Gi".

    Returns:
        The value as a number (cores or bytes), or None if the text is None or not a quantity.

    Raises:
        Nothing."""
    match = QUANTITY.fullmatch(text or "")
    if match is None:
        return None
    try:
        return float(match.group(1)) * QUANTITY_SUFFIXES[match.group(2)]
    except ValueError:
        return None


def percent(used: float | None, total: float | None) -> int | None:
    """The part of total that used is, in percent.

    Returns:
        The rounded percent, or None if a value is None or total is 0.

    Raises:
        Nothing."""
    if used is None or not total:
        return None
    return round(100 * used / total)


def file_text(node: Node, path: str, max_bytes: int) -> str | None:
    """Read a file for a tool with node.file(), at most max_bytes bytes. The read ends after the max_seconds
    of the profile.

    Returns:
        The text of the file, or None if the file does not exist.

    Raises:
        ToolError: node.file() raises a ktest_api.Error (for example Refused)."""
    found = ask(node.file, path, max_bytes=max_bytes)
    return found.text if found is not None else None


# The value of plain() for a value that is not plain data: the caller leaves it out.
SKIP = object()


def plain(value: Any) -> Any:
    """Convert a value to plain data for a tool result. The only serializer of the tools.

    - str, int, float, bool and None stay as they are.
    - A list or a tuple becomes a list. A dict keeps its str keys.
    - A dataclass becomes a dict of its fields. The field raw is always left out: a Kubernetes tool adds
      raw itself, with the values removed (api_row).
    - Each other value (a back-reference such as Interface.netns, a node or a client) is left out.

    Returns:
        The plain data, or SKIP if the value is not plain data.

    Raises:
        Nothing."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [v for v in (plain(i) for i in value) if v is not SKIP]
    if isinstance(value, dict):
        pairs = ((k, plain(v)) for k, v in value.items() if isinstance(k, str))
        return {k: v for k, v in pairs if v is not SKIP}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        fields = (f.name for f in dataclasses.fields(value) if f.name != "raw")
        pairs = ((name, plain(getattr(value, name))) for name in fields)
        return {k: v for k, v in pairs if v is not SKIP}
    return SKIP


def as_dicts(items: list[Any]) -> list[dict[str, Any]]:
    """Convert dataclass objects to plain dicts with plain().

    Returns:
        One dict for each item, in the same order.

    Raises:
        Nothing."""
    return [plain(i) for i in items]


def tool_names(cls: type) -> list[str]:
    """Get the names of the tools of a tool class: its public methods.

    Returns:
        The names, in the order of the class.

    Raises:
        Nothing."""
    return [name for name, value in vars(cls).items() if not name.startswith("_") and callable(value)]
