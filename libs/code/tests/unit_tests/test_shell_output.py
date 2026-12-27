"""Tests for decoding local shell command output."""

from __future__ import annotations

import io
import sys
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

import pytest
from rich.console import Console

from deepagents_code import _shell_output
from deepagents_code._shell_output import decode_shell_output
from deepagents_code.app import DeepAgentsApp
from deepagents_code.client.non_interactive import _run_startup_command
from deepagents_code.tui.widgets.messages import AssistantMessage

if TYPE_CHECKING:
    from pathlib import Path

_TEXT = "修复登录"


def _finished_process(stdout: bytes, stderr: bytes) -> AsyncMock:
    process = AsyncMock()
    process.communicate = AsyncMock(return_value=(stdout, stderr))
    process.returncode = 0
    process.pid = 12345
    return process


@pytest.fixture
def _chinese_code_page(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_shell_output, "_fallback_encoding", lambda: "cp936")


@pytest.mark.usefixtures("_chinese_code_page")
@pytest.mark.parametrize("encoding", ["utf-8", "cp936"])
def test_utf8_and_code_page_output_are_both_readable(encoding: str) -> None:
    """Tools write UTF-8 and `cmd` built-ins write the code page."""
    assert decode_shell_output(_TEXT.encode(encoding)) == _TEXT


@pytest.mark.usefixtures("_chinese_code_page")
def test_one_command_can_mix_encodings() -> None:
    """In `dir && git log`, only the lines from `dir` use the code page."""
    data = f"{_TEXT}\r\n".encode("cp936") + f"{_TEXT}\n".encode()

    assert decode_shell_output(data) == f"{_TEXT}\r\n{_TEXT}\n"


@pytest.mark.parametrize("data", [None, b""])
def test_missing_output_is_empty(data: bytes | None) -> None:
    assert decode_shell_output(data) == ""


def test_undecodable_output_is_replaced_outside_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")

    assert decode_shell_output(b"ok \xff\nnext") == "ok \ufffd\nnext"


@pytest.mark.usefixtures("_chinese_code_page")
async def test_bang_command_shows_and_buffers_code_page_output(tmp_path: Path) -> None:
    """`!` output in the code page reaches the transcript and the model intact."""
    app = DeepAgentsApp(cwd=tmp_path)
    process = _finished_process(_TEXT.encode("cp936"), f"{_TEXT}!".encode())
    async with app.run_test() as pilot:
        await pilot.pause()
        with patch("asyncio.create_subprocess_shell", return_value=process):
            await app._run_shell_task("dir")
            await pilot.pause()
        shown = app.query_one(AssistantMessage)._content

    expected = f"{_TEXT}\n[stderr]\n{_TEXT}!"
    assert expected in shown
    assert expected in app._pending_shell_messages[0].content


@pytest.mark.usefixtures("_chinese_code_page")
async def test_startup_command_prints_code_page_output() -> None:
    """`--startup-cmd` decodes output the same way as `!`."""
    buffer = io.StringIO()
    console = Console(file=buffer, width=200, highlight=False)
    process = _finished_process(_TEXT.encode("cp936"), b"")
    with patch("asyncio.create_subprocess_shell", return_value=process):
        await _run_startup_command("dir", console, quiet=True)

    assert buffer.getvalue().strip() == _TEXT
