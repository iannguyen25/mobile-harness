"""Falsification / boundary-condition experiments (Review #001, round 1). Read-only w.r.t. harness."""

from __future__ import annotations

import os
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from repro import _agent, call, out, registry, tmp_repo  # noqa: E402


def e_fifo_nonblock_open():
    """Does O_NONBLOCK make open() on a FIFO return immediately so fstat can reject it?"""
    root = tmp_repo()
    p = root / "pipe"
    os.mkfifo(p)
    t0 = time.monotonic()
    fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    mode = os.fstat(fd).st_mode
    os.close(fd)
    out(
        case="e_fifo_nonblock_open",
        seconds=round(time.monotonic() - t0, 3),
        is_fifo=stat.S_ISFIFO(mode),
        is_reg=stat.S_ISREG(mode),
    )


def e_fifo_sigint():
    """Is the read_file FIFO hang interruptible by the operator (SIGINT)?"""
    code = (
        f"import sys;sys.path.insert(0,{str(Path(__file__).parent)!r});"
        f"from repro import h001_read_fifo;h001_read_fifo()"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=os.environ,
    )
    time.sleep(2)
    hung = proc.poll() is None
    t0 = time.monotonic()
    proc.send_signal(signal.SIGINT)
    try:
        _, err = proc.communicate(timeout=5)
        exited = True
    except subprocess.TimeoutExpired:
        proc.kill()
        _, err = proc.communicate()
        exited = False
    out(
        case="e_fifo_sigint",
        hung_after_2s=hung,
        exited_within_5s_of_sigint=exited,
        seconds_to_exit=round(time.monotonic() - t0, 2),
        last_stderr=(err.strip().splitlines() or [""])[-1][:120],
    )


def e_unix_socket():
    root = tmp_repo()
    s = socket.socket(socket.AF_UNIX)
    s.bind(str(root / "lib" / "sock"))
    t0 = time.monotonic()
    res = call(registry(root), "read_file", {"path": "lib/sock"})
    s.close()
    out(case="e_unix_socket", result=res, seconds=round(time.monotonic() - t0, 2))


def e_git_cannot_store_fifo():
    """Can a FIFO arrive via a git checkout? (threat-model question for HARNESS-001)"""
    d = Path(tempfile.mkdtemp())
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
    subprocess.run(["git", "init", "-q", str(d)], check=True, env=env)
    os.mkfifo(d / "pipe")
    add = subprocess.run(
        ["git", "-C", str(d), "add", "pipe"], capture_output=True, text=True, env=env
    )
    ls = subprocess.run(
        ["git", "-C", str(d), "ls-files", "--stage"], capture_output=True, text=True, env=env
    )
    out(
        case="e_git_cannot_store_fifo",
        add_rc=add.returncode,
        add_stderr=add.stderr.strip()[:160],
        index=ls.stdout.strip(),
    )


def e_read_file_late_nul():
    root = tmp_repo()
    (root / "lib" / "late.txt").write_bytes(b"line1\n" + b"y" * 20000 + b"\x00\n")
    res = call(registry(root), "read_file", {"path": "lib/late.txt"})
    out(
        case="e_read_file_late_nul",
        ok=res.get("ok"),
        error=res.get("error"),
        content_contains_nul="\x00" in (res.get("content") or ""),
    )


def e_redos(backend):
    root = tmp_repo()
    (root / "lib" / "evil.txt").write_text("a" * 30 + "!\n")
    t0 = time.monotonic()
    res = call(
        registry(root, backend, timeout_seconds=1),
        "search_code",
        {"query": "(a+)+$", "regex": True, "path": "lib/evil.txt"},
    )
    out(
        case=f"e_redos_{backend}",
        seconds=round(time.monotonic() - t0, 2),
        returned=res.get("returned"),
        timed_out=res.get("timed_out"),
        error=res.get("error"),
    )


def e_redos_python_sigint():
    """Can the operator interrupt a catastrophic Python regex (affects real-world impact)?"""
    code = (
        f"import sys;sys.path.insert(0,{str(Path(__file__).parent)!r});"
        f"from repro2 import e_redos;e_redos('python')"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=os.environ,
    )
    time.sleep(3)
    hung = proc.poll() is None
    t0 = time.monotonic()
    proc.send_signal(signal.SIGINT)
    try:
        proc.communicate(timeout=10)
        exited = True
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        exited = False
    out(
        case="e_redos_python_sigint",
        hung_after_3s=hung,
        exited_within_10s_of_sigint=exited,
        seconds_to_exit=round(time.monotonic() - t0, 2),
    )


def e_anthropic_provider_without_authorization():
    """Real AnthropicProvider + real SDK serializer, local MockTransport (no network)."""
    import anthropic
    import httpx2

    from harness.providers.anthropic_provider import AnthropicProvider

    os.environ["ANTHROPIC_API_KEY"] = "test-dummy-key"
    os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)
    os.environ.pop("ANTHROPIC_BASE_URL", None)
    hits = []

    def handler(request):
        hits.append(request.url.path)
        return httpx2.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
                "content": [{"type": "text", "text": "done"}],
                "stop_reason": "end_turn",
            },
        )

    client = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    provider = AnthropicProvider("claude-opus-5-5", 30, None, http_client=client)
    root = tmp_repo()
    agent, _ = _agent(root, provider, Path(tempfile.mkdtemp()), transmission_authorized=False)
    result = agent.run("task")
    out(
        case="e_anthropic_provider_without_authorization",
        http_requests_reaching_transport=hits,
        termination=str(result.termination_reason),
        summary_transmission_authorized=result.summary["transmission_authorized"],
    )


def e_anthropic_error_message_exposure():
    """Can an API error body carrying a secret reach summary.json via the real provider?"""
    import anthropic
    import httpx2

    from harness.providers.anthropic_provider import AnthropicProvider

    secret = "sk-ant-api03-ERRBODYSECRET00000003"
    os.environ["ANTHROPIC_API_KEY"] = "test-dummy-key"

    def handler(request):
        return httpx2.Response(
            400,
            json={
                "type": "error",
                "error": {"type": "invalid_request_error", "message": f"bad thing {secret}"},
            },
        )

    client = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    provider = AnthropicProvider("claude-opus-5-5", 30, None, http_client=client)
    agent, _ = _agent(tmp_repo(), provider, Path(tempfile.mkdtemp()), transmission_authorized=True)
    result = agent.run("task")
    out(
        case="e_anthropic_error_message_exposure",
        termination=str(result.termination_reason),
        detail=result.summary["termination_detail"],
        secret_in_summary=secret in (result.run_dir / "summary.json").read_text(),
        secret_in_events=secret in (result.run_dir / "events.jsonl").read_text(),
    )


def e_completed_without_investigation():
    from harness.providers.mock import MockProvider

    provider = MockProvider([{"stop_reason": "end_turn", "text": "I don't know."}])
    agent, _ = _agent(tmp_repo(), provider, Path(tempfile.mkdtemp()), transmission_authorized=True)
    result = agent.run("Analyze the notification initialization flow")
    tc = result.summary["tool_calls"]
    out(
        case="e_completed_without_investigation",
        termination=str(result.termination_reason),
        tool_calls_proposed=tc["proposed"],
        final_text=result.final_text,
    )


def e_coercion_effect_on_execution():
    """Does a coerced bool actually change tool behaviour (not just validation)?"""
    root = tmp_repo()
    (root / "lib" / "b.dart").write_text("a.b\naxb\n")
    reg = registry(root)
    as_str = call(reg, "search_code", {"query": "a.b", "regex": "false", "path": "lib/b.dart"})
    as_int = call(reg, "search_code", {"query": "a.b", "regex": 1, "path": "lib/b.dart"})
    out(
        case="e_coercion_effect_on_execution",
        regex_false_string_matches=as_str.get("returned"),
        regex_int_1_matches=as_int.get("returned"),
    )


CASES = {k: v for k, v in globals().items() if k.startswith("e_") and callable(v)}
CASES["e_redos_python"] = lambda: e_redos("python")
CASES["e_redos_ripgrep"] = lambda: e_redos("ripgrep")
del CASES["e_redos"]

if __name__ == "__main__":
    CASES[sys.argv[1]]()
