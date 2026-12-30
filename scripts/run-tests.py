#!/usr/bin/env python3
"""Run the complete PC relay suite, including real Claude Code over a local API.

The test gateway supplies Anthropic Messages responses. It has no upstream
client, handles only loopback requests and accepts an in-memory test key.
Python owns the service and child lifecycle. Node loads the production relay
because that is the runtime under test.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import pathlib
import shutil
import ssl
import subprocess
import tempfile
import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

ROOT = pathlib.Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "installer"
HOST = "127.0.0.1"
PROMPT = "Confirm the local API test."
REPLY = "Reply from the local model fixture."
REJECTION = "The local model fixture rejected this request."

# Keep the relay launch small. Only the test supplies alternate SDK settings.
RELAY_ENTRY = """
import { startRelay } from './relay.mjs';
import * as local from './local.mjs';
const execution = {
  pathToClaudeCodeExecutable: undefined,
  env: process.env,
  settingSources: [],
  tools: []
};
const server = await startRelay({
  host: '127.0.0.1',
  port: 0,
  projects: [process.env.CERATOPS_TEST_PROJECT],
  dir: process.env.CERATOPS_TEST_STATE,
  provider: { ...local, runLocalTurn: input => local.runLocalTurn(input, execution) },
  show: pairing => console.log(JSON.stringify(pairing))
});
process.stdin.on('end', server.close.bind(server));
process.stdin.resume();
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
                block = {"type": "text", "text": REPLY}
                usage = {"input_tokens": 8, "output_tokens": 6}
                message = {
                    "id": "msg_local_fixture",
                    "type": "message",
                    "role": "assistant",
                    "model": request["model"],
                    "content": [block],
                    "stop_reason": "end_turn",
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
                            "content_block": {"type": "text", "text": ""},
                        },
                        {
                            "type": "content_block_delta",
                            "index": 0,
                            "delta": {"type": "text_delta", "text": REPLY},
                        },
                        {"type": "content_block_stop", "index": 0},
                        {
                            "type": "message_delta",
                            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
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
    node: str, scratch: pathlib.Path, *, reject: bool
) -> Iterator[tuple[http.client.HTTPSConnection, dict[str, str], pathlib.Path, list[dict[str, Any]]]]:
    """Pair a test client over the real relay's HTTPS API and clean up both servers."""
    scratch.mkdir()
    project = scratch / "project"
    project.mkdir()
    config = scratch / "claude"
    config.mkdir()
    state = scratch / "relay"
    fixture: dict[str, Any] = {"key": uuid.uuid4().hex, "requests": [], "reject": reject}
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
        )
        command = [node, "--input-type=module", "-e", RELAY_ENTRY]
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
                    pairing = json.loads(ready)
                    certificate = json.loads((state / "identity.json").read_text(encoding="utf-8"))["cert"]
                    context = ssl.create_default_context(cadata=certificate)
                    endpoint = urlsplit(pairing["address"])
                    assert endpoint.hostname == HOST and endpoint.port is not None
                    connection = http.client.HTTPSConnection(HOST, endpoint.port, context=context, timeout=50)
                    try:
                        connection.request(
                            "POST",
                            "/pair",
                            json.dumps({"code": pairing["code"]}),
                            {"Content-Type": "application/json"},
                        )
                        response = connection.getresponse()
                        payload = json.loads(response.read())
                        assert response.status == 200, (response.status, payload.get("message"))
                        headers = {"Content-Type": "application/json", "Authorization": "Bearer " + payload["token"]}
                        yield connection, headers, project.resolve(), fixture["requests"]
                    finally:
                        connection.close()
                finally:
                    child.stdin.close()
                    child.stdin = None
                    try:
                        output, _ = child.communicate(timeout=8)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.communicate()
                        raise
                    if child.returncode:
                        raise RuntimeError(
                            f"{node} --input-type=module -e RELAY_ENTRY exited {child.returncode}.\n"
                            f"stdout and stderr:\n{output or '[empty]'}"
                        )
        finally:
            gateway.shutdown()
            gateway_thread.join(timeout=5)


def test_claude_gateway(node: str, scratch: pathlib.Path) -> None:
    """Exercise pairing, a streamed prompt and stored history through Claude Code."""
    with start_test_relay(node, scratch, reject=False) as (connection, headers, project, requests):
        connection.request("POST", "/turn", json.dumps({"project": str(project), "prompt": PROMPT}), headers)
        response = connection.getresponse()
        assert response.status == 200, (response.status, response.read().decode())
        events = [json.loads(line) for line in response.read().splitlines()]
        assert events[0]["type"] == "start", events
        assert events[-1]["type"] == "done", events
        assert "".join(event["text"] for event in events if event["type"] == "text") == REPLY, events
        assert requests and any(PROMPT in json.dumps(request["messages"]) for request in requests), requests
        session_id = events[0]["id"]
        connection.request("POST", "/history", json.dumps({"id": session_id, "project": str(project)}), headers)
        response = connection.getresponse()
        history = json.loads(response.read())
        assert response.status == 200, history
        assert any(message["role"] == "assistant" and REPLY in message["text"] for message in history["messages"]), history


def test_claude_gateway_failure(node: str, scratch: pathlib.Path) -> None:
    """Expose an upstream rejection as a relay error instead of a successful reply."""
    with start_test_relay(node, scratch, reject=True) as (connection, headers, project, requests):
        connection.request("POST", "/turn", json.dumps({"project": str(project), "prompt": PROMPT}), headers)
        response = connection.getresponse()
        assert response.status == 200, (response.status, response.read().decode())
        events = [json.loads(line) for line in response.read().splitlines()]
        assert requests, "Claude Code never reached the local model endpoint."
        assert events[-1]["type"] == "error", events
        assert not any(event["type"] == "done" for event in events), events


def run_tests() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--temporary-root", type=pathlib.Path)
    args = parser.parse_args()
    node = shutil.which("node")
    if node is None:
        raise SystemExit("Install Node.js to start the relay under test.")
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
        command = [node, "--test", "relay.test.mjs"]
        result = subprocess.run(
            command,
            cwd=INSTALLER,
            env={**os.environ, "CERATOPS_RELAY_TEST_ROOT": str(scratch)},
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if result.returncode:
            raise SystemExit(
                f"{command!r} exited {result.returncode}.\n"
                f"stdout:\n{result.stdout or '[empty]'}\n"
                f"stderr:\n{result.stderr or '[empty]'}"
            )
        print(result.stdout, end="")
        test_claude_gateway(node, scratch / "success")
        print("PASS: real Claude Code streamed the local model reply and saved its history.")
        test_claude_gateway_failure(node, scratch / "failure")
        print("PASS: the relay surfaced the local model rejection.")


if __name__ == "__main__":
    run_tests()
