// Everything the school PC calls: ping, next, ack, update, sync - one function, protected by AGENT_KEY.
const { cmd, pipe, toObj } = require('../lib/redis');
const { send, empty, readJson, wrap } = require('../lib/http');
const { agentOk } = require('../lib/auth');
const { delUrls } = require('../lib/blob');
const { cleanOld } = require('../lib/clean');
const { getOp } = require('../lib/op');

let lastBeat = 0;                       // "the school PC is online" is refreshed about every 40 seconds

const ops = {
  async ping(req, res) { send(res, 200, { ok: true }); },

  // Is there a job for me?
  async next(req, res) {
    const wantBeat = new URL(req.url, 'http://x').searchParams.get('hb') === '1';
    if (wantBeat || Date.now() - lastBeat > 40000) {
      lastBeat = Date.now();
      await cmd('SET', 'agent:alive', '1', 'EX', 120);
      await cleanOld();
    }
    const jid = await cmd('LPOP', 'queue');
    if (!jid) return empty(res, 204);
    const j = toObj(await cmd('HGETALL', 'job:' + jid));
    if (!j.teacher) return empty(res, 204);
    await cmd('HSET', 'job:' + jid, 'status', 'received');
    send(res, 200, {
      id: jid, teacher: j.teacher, type: j.type, name: j.name, gid: j.gid || '', cancel: j.cancel === '1',
      opts: JSON.parse(j.opts || '{}'), files: JSON.parse(j.files || '[]'),
    });
  },

  // The file has been downloaded: delete it from the cloud right away.
  async ack(req, res) {
    const b = await readJson(req);
    const id = String(b.id || '');
    if (!/^[a-f0-9]{12}$/.test(id)) return send(res, 400, { error: 'Bad id' });
    const j = toObj(await cmd('HGETALL', 'job:' + id));
    let files = []; try { files = JSON.parse(j.files || '[]'); } catch (e) { /* ignore */ }
    for (const f of files) {
      await delUrls(f.chunks);
      await pipe([['DEL', 'up:' + f.uploadId], ['ZREM', 'uploads', f.uploadId]]);
    }
    await cmd('HSET', 'job:' + id, 'files', '[]');
    send(res, 200, { ok: true });
  },

  async update(req, res) {
    const b = await readJson(req);
    const id = String(b.id || '');
    if (!/^[a-f0-9]{12}$/.test(id)) return send(res, 400, { error: 'Bad id' });
    await cmd('HSET', 'job:' + id, 'status', String(b.status || '').slice(0, 120), 'second', String(b.second || '').slice(0, 20));
    send(res, 200, { ok: true });
  },

  // Teacher list (PINs already hashed) and printer details.
  async sync(req, res) {
    const b = await readJson(req);
    const t = (b.teachers && typeof b.teachers === 'object') ? b.teachers : {};
    const names = Object.keys(t).filter((n) => typeof t[n] === 'string' && t[n].startsWith('pbkdf2:'));
    const old = (await cmd('HKEYS', 'teachers')) || [];
    const stale = old.filter((n) => !names.includes(n));
    if (stale.length) await cmd('HDEL', 'teachers', ...stale);
    if (names.length) await cmd('HSET', 'teachers', ...names.flatMap((n) => [n, t[n]]));
    await cmd('SET', 'printer', JSON.stringify(b.printer || {}));
    await cmd('SET', 'agent:alive', '1', 'EX', 120);
    lastBeat = Date.now();
    send(res, 200, { ok: true, teachers: names.length });
  },
};

module.exports = wrap(async (req, res) => {
  if (!agentOk(req)) return send(res, 401, { error: 'Wrong key' });
  const op = getOp(req, Object.keys(ops));
  if (!op) return send(res, 404, { error: 'Not found' });
  await ops[op](req, res);
});
