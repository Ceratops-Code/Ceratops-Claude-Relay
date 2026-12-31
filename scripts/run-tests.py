#!/usr/bin/env python3
"""Run the complete PC relay suite, including real Claude Code over a local API.

The test gateway supplies Anthropic Messages responses. It has no upstream
client, handles only loopback requests and accepts an in-memory test key.
The child process runs the production Python relay with isolated state.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import io
import json
import os
import pathlib
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

ROOT = pathlib.Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "installer"
HOST = "127.0.0.1"
PROMPT = "Confirm the local API test."
REPLY = "Reply from the local model fixture."
REJECTION = "The local model fixture rejected this request."
APPROVAL_SEED = "Create an emulator test session"
APPROVAL_FOLLOWUP = "Continue the emulator test with approval"
APPROVAL_REPLY = "The emulator approval completed."
APPROVAL_MARKER = "The Android app approved this fixture write."
APPROVAL_TOOL_ID = "toolu_01CeratopsEmulatorTest"

# The test supplies an isolated SDK environment and can stop the relay by
# closing stdin; the production entry point has neither test behavior.
RELAY_ENTRY = """
import asyncio
import json
import os
import pathlib
import sys
import threading
import time
from types import SimpleNamespace
from relay import start_relay
import local_sessions
from record_trace import RelayTrace

state = pathlib.Path(os.environ['CERATOPS_TEST_STATE'])
project = os.environ['CERATOPS_TEST_PROJECT']

async def scripted_turn(session, prompt, resume, events, ask, execution):
    try:
        if prompt == 'permission':
            answer = await ask('TestTool', {'input': 'fixture'}, None)
            events.put_nowait({'type': 'text', 'text': answer.behavior})
            events.put_nowait({'type': 'done'})
        else:
            (state / 'active').touch()
            await asyncio.Event().wait()
    finally:
        if prompt == 'hang':
            (state / 'active').unlink(missing_ok=True)
            await asyncio.sleep(1.5)
        (state / 'idle').touch()
        events.put_nowait(None)

provider = local_sessions
if os.environ.get('CERATOPS_TEST_SCRIPTED_TURN'):
    provider = SimpleNamespace(
        list_local_sessions=lambda projects: [
            {'id': 'fixture', 'project': directory, 'title': 'Fixture'}
            for directory in projects
        ],
        run_local_turn=scripted_turn,
    )
trace = RelayTrace(state / 'trace')
if os.environ.get('CERATOPS_TEST_TRACE'):
    trace.set_enabled(True)

# Close active requests and SDK subprocesses before releasing the fixture paths.
stop = threading.Event()
threading.Thread(target=lambda: (sys.stdin.read(), stop.set()), daemon=True).start()
approval = os.environ.get('CERATOPS_TEST_APPROVAL') == '1'
asyncio.run(start_relay(
    host='127.0.0.1', projects=[project], port=0, directory=state,
    execution={
        'cli_path': None, 'env': dict(os.environ),
        'setting_sources': ['user'] if approval else [],
        'tools': ['Write'] if approval else [],
    },
    provider=provider, show=lambda pairing: print(json.dumps(pairing), flush=True),
    clock=lambda: time.monotonic() + (301 if (state / 'expire').exists() else 0),
    trace=trace,
    stop=stop,
))
"""


class MockGatewayHandler(BaseHTTPRequestHandler):
    """Serve the model endpoint Claude Code calls after the relay starts it."""

    def do_POST(self) -> None:
        fixture = vars(self.server)["fixture"]
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        endpoint = urlsplit(self.path).path
        stream: list[dict[str, Any]] | None = None
        response: dict[str, Any]
        if self.headers.get("x-api-key") != fixture["key"]:
            status = 401
            response = {"type": "error", "error": {"type": "authentication_error", "message": "Invalid test key"}}
        elif endpoint == "/v1/messages/count_tokens":
            status = 200
            response = {"input_tokens": 8}
        elif endpoint != "/v1/messages":
            status = 404
            response = {"type": "error", "error": {"type": "not_found_error", "message": "Unknown fixture endpoint"}}
        else:
            fixture["requests"].append(request)
            if fixture["reject"]:
                status = 400
                response = {"type": "error", "error": {"type": "invalid_request_error", "message": REJECTION}}
            else:
                status = 200
                block: dict[str, Any] = {"type": "text", "text": REPLY}
                start: dict[str, Any] = {"type": "text", "text": ""}
                delta: dict[str, Any] = {"type": "text_delta", "text": REPLY}
                stop_reason = "end_turn"
                approval_file = fixture.get("approval_file")
                if approval_file is not None:
                    messages = request["messages"]
                    result = next(
                        (segment for entry in messages if isinstance(entry.get("content"), list)
                         for segment in entry["content"] if isinstance(segment, dict)
                         and segment.get("type") == "tool_result" and segment.get("tool_use_id") == APPROVAL_TOOL_ID),
                        None,
                    )
                    if result is not None:
                        approved = (
                            not result.get("is_error") and approval_file.is_file()
                            and approval_file.read_text(encoding="utf-8") == APPROVAL_MARKER
                        )
                        reply = APPROVAL_REPLY if approved else "The fixture write did not run."
                        block["text"] = delta["text"] = reply
                    else:
                        transcript = json.dumps(messages)
                        if APPROVAL_FOLLOWUP in transcript:
                            can_continue = (
                                APPROVAL_SEED in transcript and REPLY in transcript
                                and any(tool.get("name") == "Write" for tool in request.get("tools", []))
                            )
                            if can_continue:
                                fixture["continued"] = True
                                tool_input = {"file_path": str(approval_file), "content": APPROVAL_MARKER}
                                start = {"type": "tool_use", "id": APPROVAL_TOOL_ID, "name": "Write", "input": {}}
                                block = {**start, "input": tool_input}
                                delta = {"type": "input_json_delta", "partial_json": json.dumps(tool_input)}
                                stop_reason = "tool_use"
                            else:
                                block["text"] = delta["text"] = "The resumed turn lacks its history or the Write tool."
                usage = {"input_tokens": 8, "output_tokens": 6}
                message = {
                    "id": "msg_local_fixture",
                    "type": "message",
                    "role": "assistant",
                    "model": request["model"],
                    "content": [block],
                    "stop_reason": stop_reason,
                    "stop_sequence": None,
                    "usage": usage,
                }
                response = message
                if request.get("stream"):
                    stream = [
                        {
                            "type": "message_start",
                            "message": {
                                **message,
                                "content": [],
                                "stop_reason": None,
                                "usage": {**usage, "output_tokens": 0},
                            },
                        },
                        {
                            "type": "content_block_start",
                            "index": 0,
                            "content_block": start,
                        },
                        {
                            "type": "content_block_delta",
                            "index": 0,
                            "delta": delta,
                        },
                        {"type": "content_block_stop", "index": 0},
                        {
                            "type": "message_delta",
                            "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                            "usage": {"output_tokens": 6},
                        },
                        {"type": "message_stop"},
                    ]
        self.send_response(status)
        self.send_header("content-type", "text/event-stream" if stream else "application/json")
        self.end_headers()
        if stream:
            for event in stream:
                wire_event = f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
                self.wfile.write(wire_event.encode())
                self.wfile.flush()
        else:
            self.wfile.write(json.dumps(response).encode())


@contextmanager
def start_test_relay(
    scratch: pathlib.Path, *, reject: bool = False,
    provision: bool = True, scripted: bool = False, trace_enabled: bool = False,
    approval: bool = False,
) -> Iterator[tuple[http.client.HTTPSConnection, dict[str, str], pathlib.Path, dict[str, Any]]]:
    """Start the relay on loopback and optionally pair the test HTTPS client."""
    scratch.mkdir(exist_ok=True)
    project = scratch / "project"
    project.mkdir(exist_ok=True)
    config = scratch / "claude"
    config.mkdir(exist_ok=True)
    state = scratch / "relay"
    fixture: dict[str, Any] = {"key": uuid.uuid4().hex, "requests": [], "reject": reject}
    if approval:
        fixture["approval_file"] = project / "approved-note.txt"
        (config / "settings.json").write_text(
            json.dumps({"permissions": {"ask": ["Write"]}}), encoding="utf-8",
        )
    with ThreadingHTTPServer((HOST, 0), MockGatewayHandler) as gateway:
        vars(gateway)["fixture"] = fixture
        gateway_thread = threading.Thread(target=gateway.serve_forever, daemon=True)
        gateway_thread.start()
        url = f"http://{HOST}:{gateway.server_port}"
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith(("ANTHROPIC_", "CLAUDE_", "CLAUDECODE"))
            and key.upper() not in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"}
        }
        environment.update(
            ANTHROPIC_BASE_URL=url,
            ANTHROPIC_API_KEY=fixture["key"],
            CLAUDE_CONFIG_DIR=str(config),
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            HTTP_PROXY=url,
            HTTPS_PROXY=url,
            NO_PROXY=HOST,
            CERATOPS_TEST_PROJECT=str(project),
            CERATOPS_TEST_STATE=str(state),
            CERATOPS_TEST_APPROVAL="1" if approval else "0",
        )
        if scripted:
            environment["CERATOPS_TEST_SCRIPTED_TURN"] = "1"
        else:
            environment.pop("CERATOPS_TEST_SCRIPTED_TURN", None)
        if trace_enabled:
            environment["CERATOPS_TEST_TRACE"] = "1"
        else:
            environment.pop("CERATOPS_TEST_TRACE", None)
        command = [sys.executable, "-B", "-c", RELAY_ENTRY]
        try:
            with (
                ThreadPoolExecutor(max_workers=1) as readers,
                subprocess.Popen(
                    command,
                    cwd=INSTALLER,
                    env=environment,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                ) as child,
            ):
                assert child.stdin is not None and child.stdout is not None
                try:
                    ready = readers.submit(child.stdout.readline).result(timeout=30)
                    if not ready.startswith("{"):
                        raise RuntimeError(f"The Python relay could not start. First output: {ready or '[empty]'}")
                    pairing = json.loads(ready)
                    certificate = json.loads((state / "identity.json").read_text(encoding="utf-8"))["cert"]
                    context = ssl.create_default_context(cadata=certificate)
                    endpoint = urlsplit(pairing["address"])
                    assert endpoint.hostname == HOST and endpoint.port is not None
                    connection = http.client.HTTPSConnection(HOST, endpoint.port, context=context, timeout=50)
                    try:
                        headers = {"Content-Type": "application/json"}
                        if provision:
                            connection.request("POST", "/pair", json.dumps({"code": pairing["code"]}), headers)
                            response = connection.getresponse()
                            payload = json.loads(response.read())
                            assert response.status == 200, (response.status, payload.get("message"))
                            headers["Authorization"] = "Bearer " + payload["token"]
                        fixture.update(pairing=pairing, state=state, context=context, port=endpoint.port)
                        yield connection, headers, project.resolve(), fixture
                    finally:
                        connection.close()
                finally:
                    child.stdin.close()
                    child.stdin = None
                    try:
                        output, _ = child.communicate(timeout=15)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.communicate()
                        raise
                    if child.returncode:
                        raise RuntimeError(
                            f"{sys.executable} -B -c RELAY_ENTRY exited {child.returncode}.\n"
                            f"stdout and stderr:\n{output or '[empty]'}"
                        )
        finally:
            gateway.shutdown()
            gateway_thread.join(timeout=5)


def test_claude_gateway(scratch: pathlib.Path) -> None:
    """Exercise pairing, a streamed prompt and stored history through Claude Code."""
    with start_test_relay(scratch) as (connection, headers, project, fixture):
        connection.request("POST", "/turn", json.dumps({"project": str(project), "prompt": PROMPT}), headers)
        response = connection.getresponse()
        assert response.status == 200, (response.status, response.read().decode())
        events = [json.loads(line) for line in response.read().splitlines()]
        assert events[0]["type"] == "start", events
        assert events[-1]["type"] == "done", events
        assert "".join(event["text"] for event in events if event["type"] == "text") == REPLY, events
        requests = fixture["requests"]
        assert requests and any(PROMPT in json.dumps(request["messages"]) for request in requests), requests
        session_id = events[0]["id"]
        connection.request("POST", "/history", json.dumps({"id": session_id, "project": str(project)}), headers)
        response = connection.getresponse()
        history = json.loads(response.read())
        assert response.status == 200, history
        assert any(message["role"] == "assistant" and REPLY in message["text"] for message in history["messages"]), history


def test_claude_gateway_failure(scratch: pathlib.Path) -> None:
    """Expose an upstream rejection as a relay error instead of a successful reply."""
    with start_test_relay(scratch, reject=True) as (connection, headers, project, fixture):
        connection.request("POST", "/turn", json.dumps({"project": str(project), "prompt": PROMPT}), headers)
        response = connection.getresponse()
        assert response.status == 200, (response.status, response.read().decode())
        events = [json.loads(line) for line in response.read().splitlines()]
        assert fixture["requests"], "Claude Code never reached the local model endpoint."
        assert events[-1]["type"] == "error", events
        assert not any(event["type"] == "done" for event in events), events


def test_pairing_lifecycle(scratch: pathlib.Path) -> None:
    with start_test_relay(scratch) as (connection, headers, _, fixture):
        connection.request("POST", "/sessions", "{}", {"Content-Type": "application/json"})
        result = connection.getresponse()
        assert result.status == 401 and result.read()
        connection.request("POST", "/pair", json.dumps({"code": fixture["pairing"]["code"]}), headers)
        result = connection.getresponse()
        assert result.status == 401 and result.read()
        credentials = dict(headers)
    with start_test_relay(scratch, provision=False) as (connection, headers, _, fixture):
        assert "code" not in fixture["pairing"]
        connection.request("POST", "/sessions", "{}", credentials)
        result = connection.getresponse()
        assert result.status == 200 and result.read()
        connection.request("POST", "/unpair", "{}", credentials)
        result = connection.getresponse()
        assert result.status == 200 and result.read()
        connection.request("POST", "/sessions", "{}", credentials)
        result = connection.getresponse()
        assert result.status == 401 and result.read()
    with start_test_relay(scratch, provision=False) as (connection, headers, _, fixture):
        (fixture["state"] / "expire").touch()
        connection.request("POST", "/pair", json.dumps({"code": fixture["pairing"]["code"]}), headers)
        result = connection.getresponse()
        assert result.status == 401 and result.read()


def test_certificate_rotation(scratch: pathlib.Path) -> None:
    with start_test_relay(scratch) as (connection, headers, _, fixture):
        old_pin = fixture["pairing"]["fingerprint"]
        token = dict(headers)
        # A client without the expected trust anchor cannot send credentials.
        with closing(http.client.HTTPSConnection(HOST, fixture["port"], timeout=5)) as foreign:
            try:
                foreign.connect()
            except ssl.SSLCertVerificationError:
                pass
            else:
                raise AssertionError("The untrusted TLS certificate was accepted.")
    # Use the production certificate rotation routine with a different IP.
    subprocess.run(
        [sys.executable, "-B", "-c",
         "import pathlib,sys; from relay import load_or_create_certificate; "
         "load_or_create_certificate(pathlib.Path(sys.argv[1]),'192.168.41.1')",
         str(scratch / "relay")],
        cwd=INSTALLER, check=True, capture_output=True, text=True,
    )
    with start_test_relay(scratch, provision=False) as (connection, headers, _, fixture):
        assert fixture["pairing"]["fingerprint"] != old_pin
        connection.request("POST", "/sessions", "{}", token)
        result = connection.getresponse()
        assert result.status == 401 and result.read()


def test_session_scope(scratch: pathlib.Path) -> None:
    with start_test_relay(scratch) as (connection, headers, project, fixture):
        for route, data in (
            ("/turn", {"project": str(project.parent), "prompt": PROMPT}),
            ("/history", {"project": str(project), "id": "missing"}),
            ("/turn", {"project": str(project), "id": "missing", "prompt": PROMPT}),
        ):
            connection.request("POST", route, json.dumps(data), headers)
            result = connection.getresponse()
            assert result.status == 404 and result.read(), route
        assert not fixture["requests"]
        connection.request("POST", "/turn", json.dumps({"project": str(project), "prompt": PROMPT}), headers)
        result = connection.getresponse()
        first = [json.loads(line) for line in result.read().splitlines()]
        assert result.status == 200 and first[-1]["type"] == "done", first
        connection.request(
            "POST", "/turn",
            json.dumps({"project": str(project), "id": first[0]["id"], "prompt": "Continue."}), headers,
        )
        result = connection.getresponse()
        second = [json.loads(line) for line in result.read().splitlines()]
        assert result.status == 200 and second[0]["id"] == first[0]["id"] and second[-1]["type"] == "done", second
        assert len(fixture["requests"]) == 2


def test_permissions(scratch: pathlib.Path) -> None:
    with start_test_relay(scratch, scripted=True) as (connection, headers, project, fixture):
        body = json.dumps({"project": str(project), "id": "fixture", "prompt": "permission"})
        with closing(http.client.HTTPSConnection(
            HOST, fixture["port"], context=fixture["context"], timeout=10
        )) as controls:
            for decision in ("allow", "deny", "cancel"):
                connection.request("POST", "/turn", body, headers)
                stream = connection.getresponse()
                assert stream.status == 200
                session = json.loads(stream.readline())
                approval = json.loads(stream.readline())
                assert approval["type"] == "permission"
                controls.request("POST", "/turn", body, headers)
                response = controls.getresponse()
                assert response.status == 409 and response.read()
                request = {"id": session["id"], "request": "stale", "allow": True}
                controls.request("POST", "/permission", json.dumps(request), headers)
                response = controls.getresponse()
                assert response.status == 409 and response.read()
                request.update(request=approval["id"], allow=decision == "allow")
                route = "/cancel" if decision == "cancel" else "/permission"
                controls.request("POST", route, json.dumps(request), headers)
                response = controls.getresponse()
                assert response.status == 200 and response.read()
                events = [json.loads(line) for line in stream.read().splitlines()]
                if decision == "cancel":
                    assert events[-1]["type"] == "cancelled"
                else:
                    assert events == [{"type": "text", "text": decision}, {"type": "done"}]


def test_disconnect(scratch: pathlib.Path) -> None:
    with start_test_relay(scratch, scripted=True) as (connection, headers, project, fixture):
        command = json.dumps({"project": str(project), "id": "fixture", "prompt": "hang"})
        connection.request("POST", "/turn", command, headers)
        stream = connection.getresponse()
        assert stream.status == 200
        assert json.loads(stream.readline())["type"] == "start"
        state = fixture["state"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not (state / "active").exists():
            time.sleep(0.02)
        assert (state / "active").exists(), "The worker did not start."
        stream.close()
        connection.close()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and (state / "active").exists():
            time.sleep(0.02)
        assert not (state / "active").exists()
        connection.request("POST", "/turn", command, headers)
        response = connection.getresponse()
        assert response.status == 409 and response.read()
        while time.monotonic() < deadline and not (state / "idle").exists():
            time.sleep(0.02)
        assert (state / "idle").exists(), "The relay did not cancel the disconnected worker."


def test_trace_toggle(scratch: pathlib.Path) -> None:
    with patch.object(sys, "path", [str(INSTALLER), *sys.path]):
        from record_trace import RelayTrace

    trace_file = scratch / "relay.log"
    with patch("record_trace.MAX_TRACE_SIZE", 850):
        trace = RelayTrace(scratch)
        try:
            trace.event("fixture.inactive")
            assert not scratch.exists()
            trace.set_enabled(True)
            trace.event("fixture.active")
            trace.set_enabled(False)
            stopped = trace_file.read_text(encoding="utf-8")
            trace.event("fixture.inactive")
            assert trace_file.read_text(encoding="utf-8") == stopped
            trace.set_enabled(True)
            for index in range(60):
                trace.event("fixture.active", index=index)
        finally:
            trace.close()
        trace = RelayTrace(scratch)
        try:
            trace.set_enabled(True)
            trace.event("fixture.reopened")
        finally:
            trace.close()
        assert sorted(path.name for path in scratch.iterdir()) == ["relay.log", "relay.log.1", "relay.log.2"]
        assert all(path.stat().st_size <= 850 for path in scratch.iterdir())
        assert "fixture.reopened" in trace_file.read_text(encoding="utf-8")


def test_trace_boundaries(scratch: pathlib.Path) -> None:
    with start_test_relay(scratch, trace_enabled=True) as (connection, headers, project, fixture):
        trace_file = fixture["state"] / "trace" / "relay.log"
        private_route = "/do-not-record-this-route"
        connection.request("POST", private_route, "{}", headers)
        response = connection.getresponse()
        assert response.status == 404 and response.read()
        connection.request("POST", "/turn", json.dumps({"project": str(project), "prompt": PROMPT}), headers)
        response = connection.getresponse()
        assert response.status == 200 and REPLY.encode() in response.read()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            content = trace_file.read_text(encoding="utf-8")
            if "turn.stream.closed" in content:
                break
            time.sleep(0.02)
        events = [json.loads(line) for line in content.splitlines()]
        event_names = {entry["event"] for entry in events}
        assert {
            "server.bound", "tls.context.ready", "pair.accepted", "http.unknown.response",
            "claude.launch", "claude.result", "turn.stream.done", "turn.stream.closed",
        } <= event_names, event_names
        assert len({entry["request"] for entry in events if entry["event"] in (
            "claude.launch", "claude.result", "turn.stream.done", "turn.stream.closed",
        )}) == 1
        assert all(value not in content for value in (
            fixture["key"], fixture["pairing"]["code"], headers["Authorization"],
            private_route, str(project), PROMPT, REPLY, "PRIVATE KEY",
        ))


def test_update_selection(scratch: pathlib.Path) -> None:
    with patch.object(sys, "path", [str(INSTALLER), *sys.path]):
        from manage_updates import DOWNLOAD_ROOT, RelayUpdates
        from record_trace import RelayTrace

    updates = RelayUpdates("0.2.9", scratch, RelayTrace(None), threading.Event())
    name = "Ceratops-Claude-Relay-Setup-0.2.10.exe"
    url = f"{DOWNLOAD_ROOT}/v0.2.10/{name}"
    asset = {
        "name": name, "digest": "sha256:" + "0" * 64, "size": 8, "state": "uploaded",
        "browser_download_url": url,
    }
    release = {
        "tag_name": "v0.2.10", "draft": False, "prerelease": False,
        "immutable": True, "assets": [asset],
    }
    assert updates.find_update(release) == {
        "version": "0.2.10", "name": name, "url": url, "sha256": "0" * 64, "size": 8,
    }
    assert all(updates.find_update(candidate) is None for candidate in (
        None, {**release, "tag_name": "v0.2.9"}, {**release, "tag_name": "v0.2.8"},
        {**release, "tag_name": "v0.02.10"}, {**release, "prerelease": True}, {**release, "draft": True},
    ))
    for candidate in (
        {**release, "immutable": False}, {**release, "assets": [asset, asset]},
        {**release, "assets": [{**asset, "browser_download_url": "https://example.invalid/setup.exe"}]},
        {**release, "assets": [{**asset, "digest": "invalid"}]},
    ):
        try:
            updates.find_update(candidate)
        except ValueError:
            continue
        raise AssertionError("Invalid release metadata was accepted.")

    response = MagicMock()
    response.geturl.return_value = "https://api.github.com/repos/Ceratops-Code/Ceratops-Claude-Relay/releases/latest"
    response.read.return_value = json.dumps(release).encode()
    with (
        patch("manage_updates.urlopen") as fetch,
        patch.object(updates, "show_update", side_effect=[False, True]) as prompt,
        patch.object(updates, "download_installer", return_value=scratch / name) as download,
        patch.object(updates, "launch_installer") as launch,
        patch.object(updates.requested, "wait", side_effect=[False, True]) as wait,
    ):
        fetch.return_value.__enter__.return_value = response
        updates.run(MagicMock())
        assert wait.call_count == 2 and all(call.args == (3600,) for call in wait.call_args_list)
        assert prompt.call_count == 2  # The hourly offer is suppressed after Decline.
        download.assert_called_once_with(updates.find_update(release))
        launch.assert_called_once_with(scratch / name)


def test_update_download(scratch: pathlib.Path) -> None:
    with patch.object(sys, "path", [str(INSTALLER), *sys.path]):
        from manage_updates import DOWNLOAD_ROOT, RelayUpdates, ReleaseInstaller
        from record_trace import RelayTrace

    updates = RelayUpdates("0.1.5", scratch, RelayTrace(None), threading.Event())
    content = b"Fixture installer"
    name = "Ceratops-Claude-Relay-Setup-0.2.0.exe"
    asset = ReleaseInstaller(
        version="0.2.0", name=name, url=f"{DOWNLOAD_ROOT}/v0.2.0/{name}",
        sha256=hashlib.sha256(content).hexdigest(), size=len(content),
    )
    target = scratch / name
    partial_file = target.with_suffix(".exe.partial")
    scratch.mkdir()
    partial_file.write_bytes(b"interrupted")
    updates.clean_downloads()
    assert not partial_file.exists()

    with patch("manage_updates.urlopen") as fetch:
        response = fetch.return_value.__enter__.return_value
        response.geturl.return_value = "https://release-assets.githubusercontent.com/fixture"
        for payload in (content[:-1], content[::-1], content + b"!"):
            response.read.side_effect = io.BytesIO(payload).read
            try:
                updates.download_installer(asset)
            except (ValueError, OSError):
                assert not partial_file.exists() and not target.exists()
            else:
                raise AssertionError("An incomplete or changed installer was accepted.")
        response.read.side_effect = io.BytesIO(content).read
        path = updates.download_installer(asset)
        assert path == target and path.read_bytes() == content and not partial_file.exists()
    updates.clean_downloads()
    updates.clean_downloads()
    assert not target.exists()


def run_tests() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--temporary-root", type=pathlib.Path)
    args = parser.parse_args()
    temporary_root = args.temporary_root
    if temporary_root is None:
        git = shutil.which("git")
        if git is None:
            raise SystemExit("Install Git or supply the SDLC's --temporary-root.")
        git_directory = subprocess.run(
            [git, "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        primary = pathlib.Path(git_directory).parent
        temporary_root = primary.parent / "tmp" / primary.name / ROOT.name
    temporary_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="_relay-tests-", dir=temporary_root) as directory:
        scratch = pathlib.Path(directory).resolve()
        for test in (
            test_claude_gateway, test_claude_gateway_failure, test_pairing_lifecycle,
            test_certificate_rotation, test_session_scope, test_permissions, test_disconnect,
            test_trace_toggle, test_trace_boundaries,
            test_update_selection, test_update_download,
        ):
            test(scratch / test.__name__)
            print(f"PASS: {test.__name__}")


if __name__ == "__main__":
    run_tests()
