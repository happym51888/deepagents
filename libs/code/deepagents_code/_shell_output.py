"""Decode the output of local shell commands."""

from __future__ import annotations

import sys


def _fallback_encoding() -> str:
    """Return the encoding for lines that are not valid UTF-8.

    `cmd` built-ins such as `dir` write text in the OEM code page, for example
    cp936 on Chinese Windows. Python only has the `oem` codec on Windows.
    """
    return "oem" if sys.platform == "win32" else "utf-8"


def _decode_line(line: bytes) -> str:
    try:
        return line.decode("utf-8")
    except UnicodeDecodeError:
        return line.decode(_fallback_encoding(), errors="replace")


def decode_shell_output(data: bytes | None) -> str:
    """Decode one captured stream of a shell command.

    Output that is not all UTF-8 is decoded line by line because a command can
    mix encodings. In `dir && git log`, `dir` writes the code page and `git`
    writes UTF-8.

    Args:
        data: Captured bytes, or `None` when the stream was not captured.

    Returns:
        The text of the stream. Lines that are not valid UTF-8 are read with the
            Windows code page, and bytes that neither can decode are replaced.
    """
    if not data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return "".join(_decode_line(line) for line in data.splitlines(keepends=True))
