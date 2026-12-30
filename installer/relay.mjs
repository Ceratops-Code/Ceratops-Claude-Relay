import { createServer } from 'node:https';
import { execFileSync } from 'node:child_process';
import { networkInterfaces } from 'node:os';
import { isIPv4 } from 'node:net';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { mkdir, readFile, realpath, stat, writeFile, unlink } from 'node:fs/promises';
import { createHash, randomBytes, randomUUID, timingSafeEqual, X509Certificate } from 'node:crypto';
import { once } from 'node:events';
import QRCode from 'qrcode';
import selfsigned from 'selfsigned';
import * as local from './local.mjs';
import { readCredential, writeCredential, deleteCredential } from './credentials.mjs';

const identityName = 'relay-tls-identity';
const deviceName = 'relay-paired-device';
const digest = value => createHash('sha256').update(value).digest();
const secret = () => randomBytes(32).toString('base64url');
const error = (status, message) => Object.assign(new Error(message), { status });

// Keep the private key and certificate together so a partial rotation cannot mix identities.
export async function loadOrCreateCertificate(dir, host) {
  if (dir) await mkdir(dir, { recursive: true, mode: 0o700 });
  const path = dir && join(dir, 'identity.json');
  let identity;
  try {
    identity = JSON.parse(dir ? await readFile(path, 'utf8') : readCredential(identityName));
  } catch (err) {
    if (err.code !== 'ENOENT') throw err;
  }
  if (identity) {
    const cert = new X509Certificate(identity.cert);
    if (cert.checkIP(host) && Date.parse(cert.validTo) > Date.now()) return identity;
    // An IP change or expiry invalidates the phone's pin and its bearer token together.
    if (dir) {
      await unlink(join(dir, 'device.sha256')).catch(err => {
        if (err.code !== 'ENOENT') throw err;
      });
      await unlink(path);
    } else deleteCredential(deviceName);
  }
  const pem = await selfsigned.generate([{ name: 'commonName', value: 'Ceratops Claude Relay' }], {
    algorithm: 'sha256',
    keyType: 'ec',
    extensions: [
      { name: 'basicConstraints', cA: false },
      { name: 'keyUsage', digitalSignature: true },
      { name: 'extKeyUsage', serverAuth: true },
      { name: 'subjectAltName', altNames: [{ type: 7, ip: host }] }
    ]
  });
  identity = { cert: pem.cert, key: pem.private };
  if (dir) await writeFile(path, JSON.stringify(identity), { flag: 'wx', mode: 0o600 });
  else writeCredential(identityName, JSON.stringify(identity));
  return identity;
}

export async function showPairingCode(pairing) {
  console.log(await QRCode.toString(JSON.stringify(pairing), { type: 'terminal', small: true }));
  console.log('Scan in Ceratops Claude Relay within 5 minutes. Restart for a fresh code.');
}

function authenticate(request, device) {
  const token = request.headers.authorization;
  if (!device || !token?.startsWith('Bearer ') ||
      !timingSafeEqual(digest(token.slice(7)), device)) {
    throw error(401, 'Pair this phone again.');
  }
}

async function readRequest(request) {
  if (request.method !== 'POST' || request.headers['content-type'] !== 'application/json') {
    throw error(400, 'Expected a JSON POST.');
  }
  let size = 0;
  const chunks = [];
  for await (const chunk of request) {
    size += chunk.length;
    if (size > 1024 * 1024) throw error(413, 'Request is too large.');
    chunks.push(chunk);
  }
  try {
    const body = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    if (body && typeof body === 'object' && !Array.isArray(body)) return body;
  } catch {
    // Reject malformed input before invoking Claude.
  }
  throw error(400, 'Expected a JSON object.');
}

function requestPermission(turn, tool, input, { signal }) {
  if (signal.aborted || turn.controller.signal.aborted || turn.permission) {
    return { behavior: 'deny', message: 'No active permission channel.' };
  }
  return new Promise(done => {
    const id = randomUUID();
    const deny = () => finish(false);
    const finish = allowed => {
      clearTimeout(timer);
      signal.removeEventListener('abort', deny);
      turn.controller.signal.removeEventListener('abort', deny);
      turn.permission = null;
      done(allowed ? { behavior: 'allow', updatedInput: input } :
        { behavior: 'deny', message: 'Permission declined or expired.' });
    };
    const timer = setTimeout(deny, 120000);
    turn.permission = { id, finish };
    signal.addEventListener('abort', deny, { once: true });
    turn.controller.signal.addEventListener('abort', deny, { once: true });
    turn.emit({ type: 'permission', id, tool, input });
  });
}

function respondToPermission(turn, body) {
  if (!turn?.permission || turn.permission.id !== body.request || typeof body.allow !== 'boolean') {
    throw error(409, 'This permission request is no longer active.');
  }
  turn.permission.finish(body.allow);
}

function cancelTurn(turn) {
  if (turn) turn.controller.abort();
}

async function sendMessage(state, body, response) {
  if (typeof body.prompt !== 'string' || !body.prompt.trim()) throw error(400, 'Enter a message.');
  const resume = body.id != null;
  const session = resume ? (await state.local.listLocalSessions(state.projects))
    .find(item => item.id === body.id && item.project === body.project) :
    { id: randomUUID(), project: body.project };
  if (response.destroyed) return;
  if (!session || !state.projects.includes(session.project)) throw error(404, 'Unknown session or project.');
  if (state.turns.has(session.id)) throw error(409, 'This session already has a running turn.');
  const controller = new AbortController();
  const turn = {
    controller,
    emit(event) {
      if (!response.destroyed) response.write(JSON.stringify(event) + '\n');
    }
  };
  state.turns.set(session.id, turn);
  response.once('close', () => cancelTurn(turn));
  response.writeHead(200, { 'Content-Type': 'application/x-ndjson' });
  turn.emit({ type: 'start', id: session.id });
  try {
    await state.local.runLocalTurn({
      ...session, resume, prompt: body.prompt, controller, emit: turn.emit,
      requestPermission: (...args) => requestPermission(turn, ...args)
    });
    turn.emit({ type: controller.signal.aborted ? 'cancelled' : 'done' });
  } catch (err) {
    turn.emit(controller.signal.aborted ? { type: 'cancelled' } :
      { type: 'error', message: err.message });
  } finally {
    cancelTurn(turn);
    state.turns.delete(session.id);
    response.end();
  }
}

async function pairDevice(state, body) {
  const pending = state.pairing;
  if (!pending || state.now() >= pending.expires || typeof body.code !== 'string' ||
      !timingSafeEqual(digest(body.code), pending.hash)) {
    throw error(401, 'Invalid or expired pairing code.');
  }
  // Consume the code before the first await so concurrent requests cannot both pair.
  state.pairing = null;
  const token = secret();
  const device = digest(token);
  if (state.devicePath) await writeFile(state.devicePath, device, { flag: 'wx', mode: 0o600 });
  else writeCredential(deviceName, device.toString('hex'));
  state.device = device;
  return { token };
}

async function handleRequest(state, request, response) {
  response.setHeader('Cache-Control', 'no-store');
  response.setHeader('Content-Type', 'application/json');
  const body = await readRequest(request);
  let result = {};
  if (request.url === '/pair') {
    result = await pairDevice(state, body);
  } else {
    authenticate(request, state.device);
    switch (request.url) {
      case '/sessions':
        result = { projects: state.projects, sessions: await state.local.listLocalSessions(state.projects) };
        break;
      case '/history': {
        const session = (await state.local.listLocalSessions(state.projects))
          .find(item => item.id === body.id && item.project === body.project);
        if (!session) throw error(404, 'Session unavailable.');
        result = { messages: await state.local.readLocalSession(session) };
        break;
      }
      case '/turn':
        return sendMessage(state, body, response);
      case '/permission':
        respondToPermission(state.turns.get(body.id), body);
        break;
      case '/cancel':
        cancelTurn(state.turns.get(body.id));
        break;
      case '/unpair':
        if (state.devicePath) await unlink(state.devicePath);
        else deleteCredential(deviceName);
        state.device = null;
        for (const turn of state.turns.values()) cancelTurn(turn);
        break;
      default:
        throw error(404, 'Unknown operation.');
    }
  }
  response.end(JSON.stringify(result));
}

export async function startRelay({ host, projects, port = 8443, dir,
  provider = local, now = Date.now, show = showPairingCode }) {
  const addresses = Object.values(networkInterfaces()).flat().map(item => item.address);
  if (!isIPv4(host) || !addresses.includes(host) ||
      !/^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|127\.0\.0\.1$)/.test(host)) {
    throw new Error('Select an assigned private IPv4 address or 127.0.0.1 for testing.');
  }
  if (!projects.length) throw new Error('Specify at least one project directory.');
  const roots = [...new Set(await Promise.all(projects.map(path => realpath(path))))];
  for (const root of roots) {
    if (!(await stat(root)).isDirectory()) throw new Error('Expected a project directory: ' + root);
  }
  const identity = await loadOrCreateCertificate(dir, host);
  const state = {
    projects: roots, local: provider, turns: new Map(), now, devicePath: dir && join(dir, 'device.sha256')
  };
  try {
    const stored = dir ? await readFile(state.devicePath) : readCredential(deviceName);
    state.device = typeof stored === 'string' ? Buffer.from(stored, 'hex') : stored;
    if (state.device && state.device.length !== 32) throw new Error('Invalid device record.');
  } catch (err) {
    if (err.code !== 'ENOENT') throw err;
  }
  const server = createServer({ ...identity, minVersion: 'TLSv1.2' }, (request, response) => {
    handleRequest(state, request, response).catch(err => {
      if (response.headersSent) return response.destroy();
      response.statusCode = err.status || 500;
      response.end(JSON.stringify({ message: err.status ? err.message : 'Relay operation failed.' }));
      if (!err.status) console.error(request.url, err.message);
    });
  });
  server.listen(port, host);
  await once(server, 'listening');
  const address = 'https://' + host + ':' + server.address().port;
  if (!state.device) {
    const code = secret();
    state.pairing = { hash: digest(code), expires: now() + 300000 };
    try {
      await show({ address, code, fingerprint: digest(new X509Certificate(identity.cert).raw).toString('hex') });
    } catch (err) {
      server.close();
      throw err;
    }
  }
  return server;
}

export function detectLanAddress() {
  // The default route identifies the physical network even when VM adapters have private IPs.
  const command = [
    '$ErrorActionPreference = "Stop"',
    '$configuration = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq "Up" }',
    '$preferred = $configuration | Sort-Object { $_.NetIPv4Interface.InterfaceMetric }',
    '$preferred | ForEach-Object { $_.IPv4Address.IPAddress }'
  ].join('; ');
  const addresses = execFileSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', command], {
    encoding: 'utf8', timeout: 10000, windowsHide: true
  });
  for (const value of addresses.split(/\s+/)) {
    if (isIPv4(value) && /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(value)) return value;
  }
  throw new Error('Connect the PC to your LAN and start Ceratops Claude Relay again.');
}

export async function startInstalledRelay() {
  const host = detectLanAddress();
  await startRelay({ host, projects: await local.listLocalProjects() });
  console.log('Ceratops Claude Relay listening at https://' + host + ':8443');
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    await startInstalledRelay();
  } catch (err) {
    console.error(err.message);
    process.exitCode = 1;
  }
}
