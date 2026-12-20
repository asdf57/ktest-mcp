"""The rules of node_file: the directories that it reads, the files that it refuses, and the size of
an answer."""

import fnmatch
import posixpath

# node_file reads only under these directories, and never a file that matches STREAM_FILES or the
# exclude_files of the profile. fnmatch: "*" also matches "/". The check is on the path that the agent
# gives. The read runs as the SSH user without sudo: the permissions of that user are the other limit.
FILE_DIRS = ("/etc/", "/proc/", "/sys/", "/var/log/")

# Files that do not end, or that hold kernel data: a read can block or show memory.
STREAM_FILES = [
    "/proc/kmsg",
    "/proc/*/environ",
    "/proc/*/mem",
    "/sys/kernel/tracing",
    "/sys/kernel/tracing/*",
    "/sys/kernel/debug",
    "/sys/kernel/debug/*",
]

FILE_LIMIT = 65536  # bytes of a file in one answer
FILE_TIMEOUT = 10  # seconds for one read of node_file: a FIFO does not end


def file_refusal(path: str, exclude_files: tuple[str, ...]) -> str | None:
    """Tell why node_file does not read the path.

    Returns:
        The reason as text, or None if node_file reads the path.

    Raises:
        Nothing."""
    if not path.startswith("/") or posixpath.normpath(path) != path:
        return "give an absolute path without '.', '..' or '//'"
    if not path.startswith(FILE_DIRS):
        return f"node_file reads only under {', '.join(FILE_DIRS)}"
    if any(fnmatch.fnmatchcase(path.lower(), p) for p in exclude_files):
        return "the profile of the server excludes the file"
    if any(fnmatch.fnmatchcase(path, p) for p in STREAM_FILES):
        return "the file does not end, or it holds kernel data"
    return None
