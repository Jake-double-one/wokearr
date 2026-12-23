"""
Files in /data, written so that a crash never leaves half a file.

A file is written next to its final place and moved there in one step: a
container stopped mid-write, a full disk or a second writer at the same
moment leave the previous version in place, complete, instead of a
truncated one.
"""
import json
import os
import threading
from pathlib import Path


def write_atomic(path: Path, data: bytes | str, mtime_ns: int | None = None) -> None:
    """Replaces path with data in one step (text as UTF-8). mtime_ns gives
    the new file that modification time. Raises OSError; whatever was at
    path before is then still there, untouched."""
    path = Path(path)
    payload = data.encode("utf-8") if isinstance(data, str) else data
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        if mtime_ns is not None:
            os.utime(tmp, ns=(mtime_ns, mtime_ns))
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def write_json(path: Path, value, indent: int | None = 2) -> None:
    write_atomic(path, json.dumps(value, indent=indent, ensure_ascii=False))


def read_json(path: Path, default, kind: type = dict):
    """The file's content, or default if it is missing, unreadable or not
    of the expected kind."""
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return value if isinstance(value, kind) else default
