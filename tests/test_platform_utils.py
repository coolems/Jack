"""Tests for app/platform_utils.py - cross-platform process helpers."""

import os
import sys

import pytest

from app import platform_utils as pu


def test_llama_binary_name_uses_os():
    name = pu.llama_binary_name()
    if os.name == "nt":
        assert name == "llama-server.exe"
    else:
        assert name == "llama-server"


def test_no_window_kwargs_platform():
    kw = pu.no_window_kwargs()
    if os.name == "nt":
        assert "creationflags" in kw
    else:
        assert kw == {}


def test_detached_kwargs_platform():
    kw = pu.detached_kwargs()
    if os.name == "nt":
        assert "creationflags" in kw
    else:
        assert kw.get("start_new_session") is True


def test_pid_alive_current_process():
    assert pu.pid_alive(os.getpid()) is True


def test_pid_alive_rejects_invalid():
    assert pu.pid_alive(0) is False
    assert pu.pid_alive(-5) is False


def test_kill_pid_rejects_invalid():
    assert pu.kill_pid(0) is False


def test_listening_pids_returns_list():
    out = pu.listening_pids_on_port(1)   # privileged unused port - nothing listens there
    assert isinstance(out, list)


def test_get_process_commandline_current():
    cmd = pu.get_process_commandline(os.getpid())
    # Windows: wmic/powershell may be unavailable -> None is an accepted answer
    if os.name != "nt":
        assert cmd and "python" in cmd.lower()


@pytest.mark.skipif(os.name == "nt", reason="Linux /proc branch only")
def test_linux_cmdline_reads_proc():
    cmd = pu.get_process_commandline(os.getpid())
    assert isinstance(cmd, str) and cmd
