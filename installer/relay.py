"""Run the Windows relay without requiring a Python installation on the target PC."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import os
import pathlib
import secrets
import socket
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import ExitStack, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

import local_sessions
import qrcode
import uvicorn
from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny
from credentials import delete_credential, read_credential, write_credential
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from record_trace import RelayTrace
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

TLS_IDENTITY = "relay-tls-identity"
PAIRED_DEVICE = "relay-paired-device"
# Bind only to loopback for tests or a private IPv4 address on the user's LAN.
PRIVATE_NETWORKS = [ipaddress.ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]


@dataclass
class Turn:
    trace: RelayTrace
    request: int
    events: asyncio.Queue[dict[str, Any] | None] = field(default_factory=asyncio.Queue)
    worker: asyncio.Task[None] | None = None
    approval: tuple[str, asyncio.Future[bool]] | None = None


@dataclass
class RelayState:
    projects: list[str]
    directory: pathlib.Path | None
    execution: dict[str, Any]
    provider: Any
    clock: Callable[[], float]
    trace: RelayTrace
    device: bytes | None = None
    pairing: tuple[bytes, float] | None = None
    turns: dict[str, Turn] = field(default_factory=dict)
    request_count: int = 0


def detect_lan_address() -> str:
    """Ask the IP stack which address owns the default route without sending packets."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
        route.connect(("192.0.2.1", 9))
        address = ipaddress.IPv4Address(route.getsockname()[0])
    if not any(address in network for network in PRIVATE_NETWORKS):
        raise RuntimeError("Connect the PC to a private IPv4 network and restart the relay.")
    return str(address)


def load_or_create_certificate(
    directory: pathlib.Path | None, host: str, trace: RelayTrace | None = None,
) -> dict[str, str]:
    trace = trace or RelayTrace(None)
    target = directory / "identity.json" if directory is not None else None
    trace.event("tls.identity.read", credential_manager=target is None)
    old = target.read_bytes() if target is not None and target.exists() else None
    if target is None:
        old = read_credential(TLS_IDENTITY)
    address = ipaddress.IPv4Address(host)
    now = datetime.now(UTC)
    if old:
        identity = json.loads(old)
        certificate = x509.load_pem_x509_certificate(identity["cert"].encode())
        addresses = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        if address in addresses.value.get_values_for_type(x509.IPAddress) and certificate.not_valid_after_utc > now:
            trace.event("tls.identity.reused")
            return identity
        trace.event("tls.identity.rotating")
        if directory is None:
            delete_credential(PAIRED_DEVICE)
        else:
            (directory / "device.sha256").unlink(missing_ok=True)

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Ceratops Claude Relay")])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(address)]), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    identity = {
        "cert": certificate.public_bytes(serialization.Encoding.PEM).decode(),
        "key": key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode(),
    }
    encoded = json.dumps(identity).encode()
    trace.event("tls.identity.write", credential_manager=target is None)
    if target is None:
        write_credential(TLS_IDENTITY, encoded)
    else:
        target.write_bytes(encoded)
    trace.event("tls.identity.created")
    return identity


async def authenticate(request: Request, call_next: Any) -> Any:
    """Authenticate before reading bodies and bound each JSON request."""
    state: RelayState = request.app.state.relay
    state.request_count += 1
    sequence = state.request_count
    request.state.sequence = sequence
    path = request.url.path
    route = path[1:] if any(isinstance(item, Route) and item.path == path for item in request.app.routes) else "unknown"
    started = time.monotonic()
    status = 500
    state.trace.event(f"http.{route}.received", request=sequence)
    try:
        if request.method != "POST" or request.headers.get("content-type") != "application/json":
            status = 400
            return JSONResponse({"message": "Expected a JSON POST."}, status)
        if path != "/pair":
            header = request.headers.get("authorization", "")
            token = hashlib.sha256(header.removeprefix("Bearer ").encode()).digest()
            if not header.startswith("Bearer ") or state.device is None or not hmac.compare_digest(token, state.device):
                status = 401
                return JSONResponse({"message": "Pair this phone again."}, status)
        raw = bytearray()
        async for part in request.stream():
            if len(raw) + len(part) > 1024 * 1024:
                status = 413
                return JSONResponse({"message": "Request is too large."}, status)
            raw.extend(part)
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        if not isinstance(body, dict):
            status = 400
            return JSONResponse({"message": "Expected a JSON object."}, status)
        request.state.body = body
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        status = response.status_code
        return response
    except asyncio.CancelledError:
        state.trace.event(f"http.{route}.interrupted", request=sequence)
        raise
    except Exception as error:
        state.trace.failure(f"http.{route}.failed", error, request=sequence)
        raise
    finally:
        state.trace.event(
            f"http.{route}.response", request=sequence, status=status, duration_ms=round((time.monotonic() - started) * 1000),
        )


async def pair_device(request: Request) -> JSONResponse:
    state: RelayState = request.app.state.relay
    pair = state.pairing
    code = request.state.body.get("code")
    if (
        pair is None
        or state.clock() >= pair[1]
        or not isinstance(code, str)
        or not hmac.compare_digest(hashlib.sha256(code.encode()).digest(), pair[0])
    ):
        state.trace.event("pair.rejected", request=request.state.sequence, offer_active=pair is not None)
        return JSONResponse({"message": "Invalid or expired pairing code."}, 401)
    # Keep consumption, persistence and publication in one event-loop turn.
    token = secrets.token_urlsafe(32)
    device = hashlib.sha256(token.encode()).digest()
    state.trace.event("pair.device.write", request=request.state.sequence)
    if state.directory is None:
        write_credential(PAIRED_DEVICE, device.hex().encode())
    else:
        (state.directory / "device.sha256").write_bytes(device)
    state.pairing = None
    state.device = device
    state.trace.event("pair.accepted", request=request.state.sequence)
    return JSONResponse({"token": token})


async def list_sessions(request: Request) -> JSONResponse:
    state: RelayState = request.app.state.relay
    sessions = await asyncio.to_thread(state.provider.list_local_sessions, state.projects)
    state.trace.event("sessions.listed", request=request.state.sequence, count=len(sessions))
    return JSONResponse({"projects": state.projects, "sessions": sessions})


async def read_history(request: Request) -> JSONResponse:
    state: RelayState = request.app.state.relay
    body = request.state.body
    sessions = await asyncio.to_thread(state.provider.list_local_sessions, state.projects)
    for session in sessions:
        if session["id"] == body.get("id") and session["project"] == body.get("project"):
            messages = await asyncio.to_thread(state.provider.read_local_session, session)
            state.trace.event("sessions.history.loaded", request=request.state.sequence, count=len(messages))
            return JSONResponse({"messages": messages})
    return JSONResponse({"message": "Session unavailable."}, 404)


async def request_permission(
    turn: Turn, tool: str, data: dict[str, Any], _context: Any
) -> PermissionResultAllow | PermissionResultDeny:
    if turn.approval is not None:
        turn.trace.event("approval.already_pending", request=turn.request)
        return PermissionResultDeny(message="Another tool request is awaiting approval.")
    identity = str(uuid.uuid4())
    answer: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
    turn.approval = (identity, answer)
    turn.trace.event("approval.requested", request=turn.request)
    turn.events.put_nowait({"type": "permission", "id": identity, "tool": tool, "input": data})
    try:
        allowed = await asyncio.wait_for(answer, timeout=120)
        turn.trace.event("approval.answered", request=turn.request, allowed=allowed)
        if allowed:
            return PermissionResultAllow(updated_input=data)
    except TimeoutError:
        turn.trace.event("approval.expired", request=turn.request)
    finally:
        turn.approval = None
    return PermissionResultDeny(message="Permission declined or expired.")


async def respond_to_permission(request: Request) -> JSONResponse:
    state: RelayState = request.app.state.relay
    body = request.state.body
    turn = state.turns.get(str(body.get("id")))
    if (
        turn is None
        or turn.approval is None
        or turn.approval[0] != body.get("request")
        or turn.approval[1].done()
        or not isinstance(body.get("allow"), bool)
    ):
        return JSONResponse({"message": "This permission request is no longer active."}, 409)
    turn.approval[1].set_result(body["allow"])
    state.trace.event("approval.received", request=request.state.sequence, turn_request=turn.request)
    return JSONResponse({})


async def cancel_turn(request: Request) -> JSONResponse:
    state: RelayState = request.app.state.relay
    turn = state.turns.get(str(request.state.body.get("id")))
    if turn is not None and turn.worker is not None and not turn.worker.done() and not turn.worker.cancelling():
        state.trace.event("turn.cancel.requested", request=request.state.sequence, turn_request=turn.request)
        turn.events.put_nowait({"type": "cancelled"})
        turn.events.put_nowait(None)
        turn.worker.cancel()
    return JSONResponse({})


async def unpair_device(request: Request) -> JSONResponse:
    state: RelayState = request.app.state.relay
    state.trace.event("pair.device.delete", request=request.state.sequence)
    if state.directory is None:
        delete_credential(PAIRED_DEVICE)
    else:
        (state.directory / "device.sha256").unlink(missing_ok=True)
    state.device = None
    for turn in state.turns.values():
        if turn.worker is not None and not turn.worker.done() and not turn.worker.cancelling():
            turn.events.put_nowait({"type": "cancelled"})
            turn.events.put_nowait(None)
            turn.worker.cancel()
    state.trace.event("pair.revoked", request=request.state.sequence)
    return JSONResponse({})


async def stream_turn(request: Request) -> JSONResponse | StreamingResponse:
    state: RelayState = request.app.state.relay
    body = request.state.body
    project = body.get("project")
    prompt = body.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return JSONResponse({"message": "Enter a message."}, 400)
    if project not in state.projects:
        return JSONResponse({"message": "Unknown session or project."}, 404)
    resume = body.get("id") is not None
    if resume:
        sessions = await asyncio.to_thread(state.provider.list_local_sessions, [project])
        session = next((entry for entry in sessions if entry["id"] == body["id"]), None)
        if session is None:
            return JSONResponse({"message": "Unknown session or project."}, 404)
    else:
        session = {"id": str(uuid.uuid4()), "project": project}
    session_id = session["id"]
    if session_id in state.turns:
        return JSONResponse({"message": "This session already has a running turn."}, 409)
    turn = Turn(state.trace, request.state.sequence)
    state.turns[session_id] = turn

    async def stream_events() -> AsyncIterator[bytes]:
        started = time.monotonic()
        sent = 0
        finished = False
        turn.trace.event("turn.started", request=turn.request, resumed=resume)
        turn.worker = asyncio.create_task(
            state.provider.run_local_turn(
                session, prompt, resume, turn.events, partial(request_permission, turn),
                {**state.execution, "trace": turn.trace, "trace_request": turn.request},
            )
        )
        try:
            yield (json.dumps({"type": "start", "id": session_id}) + "\n").encode()
            while (event := await turn.events.get()) is not None:
                sent += 1
                if event["type"] in ("permission", "done", "error", "cancelled"):
                    turn.trace.event(f"turn.stream.{event['type']}", request=turn.request)
                yield (json.dumps(event) + "\n").encode()
            finished = True
        finally:
            if turn.worker.done():
                state.turns.pop(session_id, None)
            else:
                # The streaming task can be cancelled before the worker has
                # reaped Claude. Keep this session busy until the worker exits.
                turn.worker.add_done_callback(partial(state.turns.pop, session_id))
                if not turn.worker.cancelling():
                    turn.worker.cancel()
                with suppress(asyncio.CancelledError):
                    await asyncio.shield(turn.worker)
            turn.trace.event(
                "turn.stream.closed", request=turn.request, finished=finished, events=sent,
                worker_pending=not turn.worker.done(),
                duration_ms=round((time.monotonic() - started) * 1000),
            )

    return StreamingResponse(stream_events(), media_type="application/x-ndjson")


async def start_relay(
    host: str | None = None,
    projects: list[str] | None = None,
    port: int = 8443,
    directory: pathlib.Path | None = None,
    *,
    execution: dict[str, Any] | None = None,
    provider: Any = local_sessions,
    show: Callable[[dict[str, str]], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    trace: RelayTrace | None = None,
    stop: threading.Event | None = None,
) -> None:
    trace = trace or RelayTrace(None)
    trace.event("server.address.selecting")
    host = host or detect_lan_address()
    address = ipaddress.IPv4Address(host)
    if host != "127.0.0.1" and not any(address in network for network in PRIVATE_NETWORKS):
        raise ValueError("Select a private IPv4 address.")
    trace.event("server.address.selected", address=address)
    trace.event("sessions.projects.discovering")
    candidates = projects or await asyncio.to_thread(provider.list_local_projects)
    roots: list[str] = []
    for project in candidates:
        resolved = await asyncio.to_thread(pathlib.Path(project).resolve, strict=True)
        if not await asyncio.to_thread(resolved.is_dir):
            raise ValueError("Project path is not a directory.")
        if str(resolved) not in roots:
            roots.append(str(resolved))
    if not roots:
        raise ValueError("Select at least one project directory.")
    if directory is not None:
        await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=True)
    trace.event("sessions.projects.ready", count=len(roots))
    state = RelayState(roots, directory, execution or {}, provider, clock, trace)

    with ExitStack() as resources:
        listener = resources.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
        if sys.platform == "win32":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        trace.event("server.binding", port=port)
        listener.bind((host, port))
        listener.listen()
        endpoint = f"https://{host}:{listener.getsockname()[1]}"
        trace.event("server.bound", address=address, port=listener.getsockname()[1])
        identity = load_or_create_certificate(directory, host, trace)
        trace.event("pair.device.read", credential_manager=directory is None)
        if directory is None:
            device_hex = read_credential(PAIRED_DEVICE)
            state.device = bytes.fromhex(device_hex.decode()) if device_hex is not None else None
            tls_root = pathlib.Path(os.environ["LOCALAPPDATA"]) / "Ceratops Claude Relay" / ".tls"
        else:
            device_path = directory / "device.sha256"
            state.device = device_path.read_bytes() if device_path.exists() else None
            tls_root = directory
        if state.device is not None and len(state.device) != 32:
            raise ValueError("Invalid paired device record.")
        trace.event("pair.device.loaded", paired=state.device is not None)
        tls_root.mkdir(parents=True, exist_ok=True)
        if directory is None:
            # The mutex prevents cleanup from touching another launch's key files.
            for previous in await asyncio.to_thread(list, tls_root.glob("_tls-*")):
                if previous.is_symlink() or previous.is_junction():
                    continue
                (previous / "key.pem").unlink(missing_ok=True)
                (previous / "cert.pem").unlink(missing_ok=True)
                with suppress(OSError):
                    previous.rmdir()

        app = Starlette(routes=[
            Route("/pair", pair_device, methods=["POST"]),
            Route("/sessions", list_sessions, methods=["POST"]),
            Route("/history", read_history, methods=["POST"]),
            Route("/turn", stream_turn, methods=["POST"]),
            Route("/permission", respond_to_permission, methods=["POST"]),
            Route("/cancel", cancel_turn, methods=["POST"]),
            Route("/unpair", unpair_device, methods=["POST"]),
        ], middleware=[Middleware(BaseHTTPMiddleware, dispatch=authenticate)])
        app.state.relay = state
        with tempfile.TemporaryDirectory(prefix="_tls-", dir=tls_root) as temporary:
            key_path = pathlib.Path(temporary) / "key.pem"
            cert_path = pathlib.Path(temporary) / "cert.pem"
            key_path.write_text(identity["key"], encoding="ascii")
            cert_path.write_text(identity["cert"], encoding="ascii")
            config = uvicorn.Config(
                app, host=host, port=listener.getsockname()[1], http="h11", ws="none", loop="asyncio",
                lifespan="off", access_log=False, log_config=None, proxy_headers=False,
                timeout_graceful_shutdown=8,
                ssl_keyfile=str(key_path), ssl_certfile=str(cert_path),
            )
            trace.event("tls.context.loading")
            config.load()
            trace.event("tls.context.ready")
        if state.device is None:
            code = secrets.token_urlsafe(32)
            state.pairing = (hashlib.sha256(code.encode()).digest(), state.clock() + 300)
            trace.event("pair.offer.created", lifetime_seconds=300)
            certificate = x509.load_pem_x509_certificate(identity["cert"].encode())
            pairing = {"address": endpoint, "code": code, "fingerprint": certificate.fingerprint(hashes.SHA256()).hex()}
            if show is not None:
                show(pairing)
            else:
                qr = qrcode.QRCode()
                qr.add_data(json.dumps(pairing, separators=(",", ":")))
                qr.print_ascii(invert=True)
                print("Scan the QR code in the Android app within five minutes.")
        elif show is not None:
            show({"address": endpoint})
        if show is None:
            print(f"Ceratops Claude Relay listening at {endpoint}")
        server = uvicorn.Server(config)
        trace.event("server.listening")
        if stop is None:
            await server.serve(sockets=[listener])
        else:
            worker = asyncio.create_task(server.serve(sockets=[listener]))
            while not worker.done():
                if stop.is_set():
                    trace.event("server.shutdown.requested")
                    server.should_exit = True
                    break
                await asyncio.wait((worker,), timeout=0.2)
            await worker
        trace.event("server.stopped")
