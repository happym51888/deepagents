"""Poll Windows subprocess pipes without creating blocking reader threads."""

from __future__ import annotations

import codecs
import logging
import os
import subprocess
import sys
import time
from typing import IO, TextIO, cast

if sys.platform == "win32":
    import _winapi
    import msvcrt

logger = logging.getLogger(__name__)

_READ_SIZE = 32_768
_POLL_INTERVAL = 0.01

_END_OF_STREAM_ERRORS = frozenset({109, 232, 233})
"""Windows error codes that mean the write end of a pipe is gone.

`ERROR_BROKEN_PIPE` (109), `ERROR_NO_DATA` (232) and `ERROR_PIPE_NOT_CONNECTED`
(233). Windows selects one of the three based on how far the teardown of the
write end has gone, so all three mean end of stream. Windows does not
distinguish a pipe that broke early from one that reached its natural end, so
this reader cannot detect truncation.
"""


def _peek_pipe(descriptor: int) -> int:
    """Return available pipe bytes without consuming or waiting for output."""
    # Keep the literal `sys.platform` test. The type checker uses it to remove
    # the Windows-only imports on other platforms.
    if sys.platform == "win32":
        return _winapi.PeekNamedPipe(msvcrt.get_osfhandle(descriptor), 0)[-2]
    msg = "Windows pipe polling is only available on Windows"
    raise OSError(msg)


def _read_available(pipe: IO[str]) -> bytes | None:
    """Read available bytes, returning None for no data and empty bytes for EOF."""
    try:
        available = _peek_pipe(pipe.fileno())
        return os.read(pipe.fileno(), min(available, _READ_SIZE)) if available else None
    except OSError as error:
        # `_peek_pipe` raises this OSError without a `winerror`, so a non-Windows
        # caller always reaches the `raise` below.
        winerror = getattr(error, "winerror", None)
        if winerror in _END_OF_STREAM_ERRORS:
            logger.debug("Windows pipe reached end of stream with error %s", winerror)
            return b""
        raise


def _decode_output(pipe: IO[str] | None, chunks: list[bytes], *, final: bool) -> str:
    """Decode one captured stream as UTF-8, or with the pipe's encoding if that fails.

    Git, Node.js, and most other cross-platform tools write UTF-8 whatever the
    Windows code page is, but `cmd` built-ins write text in the code page. Text in
    a legacy code page is rarely valid UTF-8, so trying UTF-8 first reads both.

    Args:
        pipe: Text-mode pipe that supplies the fallback encoding and error handler.
        chunks: Bytes read from the pipe so far.
        final: Whether the stream has ended. If not, an incomplete character at
            the end is left out.

    Returns:
        Decoded text with every line ending normalized to LF.
    """
    if pipe is None:
        return ""
    stream = cast("TextIO", pipe)
    data = b"".join(chunks)
    try:
        output = codecs.getincrementaldecoder("utf-8")().decode(data, final=final)
    except UnicodeDecodeError:
        output = codecs.getincrementaldecoder(stream.encoding)(stream.errors or "strict").decode(data, final=final)
    return output.replace("\r\n", "\n").replace("\r", "\n")


class WindowsProcessReader:
    """Read both captured pipes by polling instead of with reader threads.

    `subprocess.communicate` starts a thread for each pipe on Windows. Those
    threads hold the pipe until the write end closes, so a caller cannot close
    the pipes to stop waiting for a descendant that inherited them. This reader
    polls instead, which leaves the caller free to close the pipes at any time.

    The process must be in text mode, because the reader takes the fallback
    encoding and error handler from each pipe. Nothing may read the pipes before
    this reader is created. Bytes stay buffered until the output is needed, so
    repeated calls to `communicate` keep what was already read, and the encoding
    is chosen from the whole stream instead of a single read.

    The caller owns termination and pipe cleanup if `communicate` raises.
    """

    def __init__(self, process: subprocess.Popen[str]) -> None:
        """Retain a newly created text-mode process before any pipe reads."""
        self._process = process
        self._pipes = (process.stdout, process.stderr)
        # Retain chunks separately so each read does not copy all prior output.
        self._chunks: list[list[bytes]] = [[], []]

    def snapshot(self) -> tuple[str, str]:
        """Decode captured output only when execution reaches its final timeout."""
        return self._decode(final=False)

    def _decode(self, *, final: bool) -> tuple[str, str]:
        """Decode everything read from both pipes so far."""
        return (
            _decode_output(self._pipes[0], self._chunks[0], final=final),
            _decode_output(self._pipes[1], self._chunks[1], final=final),
        )

    def _read(self) -> bool:
        """Read one bounded chunk from each open pipe without starving either."""
        progress = False
        for index, pipe in enumerate(self._pipes):
            if pipe is None or pipe.closed:
                continue
            data = _read_available(pipe)
            if data is not None:
                progress = True
                if data:
                    self._chunks[index].append(data)
                else:
                    pipe.close()
        return progress

    def communicate(self, *, timeout: float) -> tuple[str, str]:
        """Collect output and reap the direct process within a polling deadline.

        EOF is required on both pipes even if the shell has already exited.
        Descendants that inherited the pipes can still write to them, and their
        output is kept.

        Args:
            timeout: Maximum seconds for this communication attempt.

        Returns:
            Decoded stdout and stderr after both pipes reach EOF and the process exits.

        Raises:
            subprocess.TimeoutExpired: If output or process completion exceeds the
                deadline. Captured output remains available through `snapshot`.
            OSError: If reading a captured pipe fails.
            UnicodeError: If captured output cannot be decoded.
        """
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(self._process.args, timeout)
            progress = self._read()
            if all(pipe is None or pipe.closed for pipe in self._pipes) and self._process.poll() is not None:
                return self._decode(final=True)
            if not progress:
                time.sleep(min(remaining, _POLL_INTERVAL))
