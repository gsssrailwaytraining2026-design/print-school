const { cmd, pipe } = require('../lib/redis');
const { send, readRaw, wrap } = require('../lib/http');
const { requireTeacher } = require('../lib/auth');
const { putChunk } = require('../lib/blob');
const MAX = 4.4 * 1024 * 1024;           // Vercel accepts request bodies up to 4.5 MB

// One piece (up to 3 MB) of an uploaded file. The browser sends big files in pieces.
module.exports = wrap(async (req, res) => {
  if (req.method !== 'POST') return send(res, 405, { error: 'POST only' });
  const who = await requireTeacher(req, res, true); if (!who) return;
  if (Number(await cmd('EXISTS', 'agent:alive')) !== 1)
    return send(res, 503, { error: 'The school PC is offline. Please try again in a few minutes.' });
  const q = new URL(req.url, 'http://x').searchParams;
  const id = q.get('u') || '', n = Number(q.get('n')), total = Number(q.get('total'));
  if (!/^[a-f0-9-]{16,40}$/.test(id) || !Number.isInteger(n) || n < 0 || n >= 20 || !Number.isInteger(total) || total < 1 || total > 20 || n >= total)
    return send(res, 400, { error: 'Bad upload request.' });
  const key = 'up:' + id;
  const fresh = Number(await cmd('HSETNX', key, 'owner', who));
  if (!fresh && (await cmd('HGET', key, 'owner')) !== who) return send(res, 403, { error: 'Not your upload.' });
  const body = await readRaw(req, MAX);
  if (!body.length) return send(res, 400, { error: 'Empty file part.' });
  const blob = await putChunk(`chunks/${id}/${n}`, body);
  await pipe([['HSET', key, 'c' + n, blob.url], ['EXPIRE', key, 3600], ['ZADD', 'uploads', Date.now(), id]]);
  send(res, 200, { ok: true });
});
