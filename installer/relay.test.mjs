import { test } from 'node:test';
import assert from 'node:assert/strict';
import { request } from 'node:https';
import { createHash } from 'node:crypto';
import { mkdir, mkdtemp, readFile, rm, realpath } from 'node:fs/promises';
import { join } from 'node:path';
import { once } from 'node:events';
import { createInterface } from 'node:readline';
import { startRelay, loadOrCreateCertificate } from './relay.mjs';
import { listLocalSessions } from './local.mjs';

const fixture = async (t, provider) => {
  const temporaryRoot = process.env.CERATOPS_RELAY_TEST_ROOT || '.tmp';
  await mkdir(temporaryRoot, { recursive: true });
  const dir = await mkdtemp(join(temporaryRoot, 'relay-test-'));
  const project = await realpath(dir);
  let qr, server, token, cert;
  let time = 0;
  const start = async () => {
    qr = undefined;
    server = await startRelay({
      host: '127.0.0.1', port: 0, projects: [project], dir, provider,
      show: data => { qr = data; }, now: () => time
    });
    cert = JSON.parse(await readFile(join(dir, 'identity.json'), 'utf8')).cert;
  };
  const stop = async () => {
    const closed = once(server, 'close');
    server.close();
    server.closeAllConnections();
    await closed;
  };
  t.after(async () => {
    if (server?.listening) await stop();
    await rm(dir, { recursive: true });
  });
  await start();
  const call = (path, body = {}, fingerprint, stream = false) => new Promise((resolve, reject) => {
    const req = request({
      host: '127.0.0.1', port: server.address().port, path, method: 'POST', ca: cert,
      headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token },
      checkServerIdentity(host, peer) {
        const actual = createHash('sha256').update(peer.raw).digest('hex');
        if (fingerprint && actual !== fingerprint) return new Error('Wrong fingerprint');
      }
    }, async response => {
      if (stream && response.statusCode === 200) {
        resolve(createInterface({ input: response })[Symbol.asyncIterator]());
        return;
      }
      let text = '';
      for await (const chunk of response) text += chunk.toString();
      resolve({ status: response.statusCode, ...JSON.parse(text) });
    });
    req.on('error', reject);
    req.end(JSON.stringify(body));
  });
  const pair = async () => {
    const reply = await call('/pair', { code: qr.code }, qr.fingerprint);
    assert.equal(reply.status, 200);
    token = reply.token;
  };
  return { project, call, pair, start, stop, get qr() { return qr; }, advance: ms => { time += ms; } };
};

test('pairing is single use and survives restart until revoked', async t => {
  const f = await fixture(t);
  const qr = f.qr;
  assert.equal((await f.call('/sessions')).status, 401);
  await f.pair();
  assert.equal((await f.call('/pair', { code: qr.code })).status, 401);
  await f.stop();
  await f.start();
  assert.equal(f.qr, undefined);
  const result = await f.call('/sessions', {}, qr.fingerprint);
  assert.deepEqual(result.sessions, await listLocalSessions([f.project]));
  assert.equal((await f.call('/unpair')).status, 200);
  assert.equal((await f.call('/sessions')).status, 401);
  await f.stop();
  await f.start();
  assert.notEqual(f.qr.code, qr.code);
  assert.equal(f.qr.fingerprint, qr.fingerprint);
});

test('a changed IP replaces the certificate and revokes the old device', async t => {
  const f = await fixture(t);
  const old = f.qr;
  await f.pair();
  await f.stop();
  await loadOrCreateCertificate(f.project, '192.168.10.22');
  await f.start();
  assert.notEqual(f.qr.fingerprint, old.fingerprint);
  assert.equal((await f.call('/sessions')).status, 401);
  await f.pair();
});

test('certificate mismatch stops the request before the pairing code is sent', async t => {
  const f = await fixture(t);
  await assert.rejects(f.call('/pair', { code: f.qr.code }, 'wrong'), /Wrong fingerprint/);
  await f.pair();
});

test('pairing expires at five minutes', async t => {
  const f = await fixture(t);
  f.advance(300000);
  assert.equal((await f.call('/pair', { code: f.qr.code })).status, 401);
});

test('local history and new or resumed turns stay inside the selected project', async t => {
  const entries = [];
  const f = await fixture(t, {
    listLocalSessions: async () => entries,
    readLocalSession: async () => [{ role: 'user', text: 'Hello' }],
    runLocalTurn: async ({ id, project, emit, resume }) => {
      if (!resume) entries.push({ id, project });
      emit({ type: 'text', text: resume ? 'Resumed' : 'New' });
    }
  });
  await f.pair();
  const body = { project: f.project, prompt: 'Hello' };
  assert.equal((await f.call('/turn', { ...body, project: '..' })).status, 404);
  const read = async turn => JSON.parse((await turn.next()).value);
  const first = await f.call('/turn', body, undefined, true);
  const { id } = await read(first);
  assert.equal((await read(first)).text, 'New');
  assert.equal((await read(first)).type, 'done');
  assert.equal((await f.call('/history', { id, project: '..' })).status, 404);
  assert.equal((await f.call('/history', { ...body, id })).messages[0].text, 'Hello');
  const next = await f.call('/turn', { ...body, id }, undefined, true);
  assert.equal((await read(next)).id, id);
  assert.equal((await read(next)).text, 'Resumed');
  assert.equal((await read(next)).type, 'done');
});

test('permissions apply only to the pending request and cancellation denies it', async t => {
  const decisions = [];
  const f = await fixture(t, {
    listLocalSessions: async () => [{ id: 'existing', project: f.project }],
    runLocalTurn: async ({ controller, requestPermission }) => {
      decisions.push(await requestPermission('Write', { file_path: 'example' }, { signal: controller.signal }));
    }
  });
  await f.pair();
  const body = { id: 'existing', project: f.project, prompt: 'Write' };
  for (const action of ['allow', 'deny', 'cancel']) {
    const turn = await f.call('/turn', body, undefined, true);
    await turn.next();
    const permission = JSON.parse((await turn.next()).value);
    assert.equal(permission.tool, 'Write');
    assert.equal((await f.call('/turn', body)).status, 409);
    const reply = { id: body.id, request: permission.id, allow: action === 'allow' };
    assert.equal((await f.call('/permission', { ...reply, request: 'stale' })).status, 409);
    const path = action === 'cancel' ? '/cancel' : '/permission';
    assert.equal((await f.call(path, reply)).status, 200);
    assert.equal(JSON.parse((await turn.next()).value).type, action === 'cancel' ? 'cancelled' : 'done');
    assert.equal((await f.call('/permission', reply)).status, 409);
  }
  assert.deepEqual(decisions.map(d => d.behavior), ['allow', 'deny', 'deny']);
});

test('a disconnected turn aborts without replaying the prompt', async t => {
  let calls = 0;
  let finish;
  const stopped = new Promise(resolve => { finish = resolve; });
  const f = await fixture(t, {
    runLocalTurn: async ({ controller }) => {
      calls++;
      await once(controller.signal, 'abort');
      finish();
    }
  });
  await f.pair();
  const turn = await f.call('/turn', { project: f.project, prompt: 'Hello' }, undefined, true);
  await turn.next();
  await f.stop();
  await stopped;
  assert.equal(calls, 1);
});
