const crypto = require('crypto');
const { cmd, pipe, toObj } = require('../lib/redis');
const { send, readJson, wrap } = require('../lib/http');
const { requireTeacher } = require('../lib/auth');
// The teacher taps "Print second side" (or Cancel) for a two-sided job on a printer without duplex.
module.exports = wrap(async (req, res) => {
  if (req.method !== 'POST') return send(res, 405, { error: 'POST only' });
  const who = await requireTeacher(req, res, true); if (!who) return;
  const b = await readJson(req);
  const id = String(b.id || '');
  if (!/^[a-f0-9]{12}$/.test(id)) return send(res, 400, { error: 'Bad request.' });
  const j = toObj(await cmd('HGETALL', 'job:' + id));
  if (j.teacher !== who || !j.second) return send(res, 400, { error: 'The second side is no longer available. Please print again.' });
  const jid = crypto.randomBytes(6).toString('hex');
  await pipe([
    ['HSET', 'job:' + jid, 'teacher', who, 'type', 'second', 'name', j.name + ' (second side)', 'status', 'queued',
      'gid', j.second, 'cancel', b.cancel ? '1' : '0', 'opts', '{}', 'files', '[]', 'second', '', 'created', Date.now()],
    ['EXPIRE', 'job:' + jid, 86400], ['HSET', 'job:' + id, 'second', ''], ['RPUSH', 'queue', jid],
  ]);
  send(res, 200, { id: b.cancel ? null : jid });
});
