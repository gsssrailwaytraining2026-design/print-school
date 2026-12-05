const { pipe, toObj } = require('../lib/redis');
const { send, wrap } = require('../lib/http');
const { requireTeacher } = require('../lib/auth');
module.exports = wrap(async (req, res) => {
  const who = await requireTeacher(req, res, false); if (!who) return;
  const ids = (new URL(req.url, 'http://x').searchParams.get('ids') || '').split(',').filter((i) => /^[a-f0-9]{12}$/.test(i)).slice(0, 30);
  const out = {};
  if (ids.length) {
    const rows = await pipe(ids.map((i) => ['HGETALL', 'job:' + i]));
    rows.forEach((r, k) => {
      const j = toObj(r);
      if (j.teacher === who) out[ids[k]] = { name: j.name, status: j.status, second: j.second || '' };
    });
  }
  send(res, 200, out);
});
