// login, logout, me, teachers, printer and ping - one function (Vercel's free plan allows only 12 functions).
const { cmd, pipe } = require('../lib/redis');
const { send, readJson, clientIp, wrap } = require('../lib/http');
const { verifyPin } = require('../lib/pin');
const { makeSession, readSession, cookieHeader, requireTeacher } = require('../lib/auth');
const { getOp } = require('../lib/op');

const ops = {
  async ping(req, res) { res.setHeader('Content-Type', 'text/plain'); res.end('School Smart Print OK'); },

  async login(req, res) {
    if (req.method !== 'POST') return send(res, 405, { error: 'POST only' });
    const b = await readJson(req);
    const name = String(b.name || '').slice(0, 60), pin = String(b.pin || '').slice(0, 40);
    const k1 = `fail:${clientIp(req)}:${name}`, k2 = `fail:name:${name}`;
    const [c1, c2] = await Promise.all([cmd('GET', k1), cmd('GET', k2)]);
    if (Number(c1) >= 5 || Number(c2) >= 12) return send(res, 429, { error: 'Too many wrong PINs. Try again in a few minutes.' });
    const hash = name ? await cmd('HGET', 'teachers', name) : null;
    if (hash && verifyPin(hash, pin)) {
      await cmd('DEL', k1);
      res.setHeader('Set-Cookie', cookieHeader(makeSession(name), 12 * 3600));
      return send(res, 200, { ok: true, name });
    }
    await cmd('INCR', k1); await cmd('EXPIRE', k1, 300);        // 5 wrong PINs from one place: 5 minutes
    await cmd('INCR', k2); await cmd('EXPIRE', k2, 900);        // 12 wrong guesses from anywhere: 15 minutes
    return send(res, 401, { error: 'Wrong PIN' });
  },

  async logout(req, res) { res.setHeader('Set-Cookie', cookieHeader('', 0)); send(res, 200, { ok: true }); },

  async me(req, res) {
    const n = readSession(req);
    return n ? send(res, 200, { name: n }) : send(res, 401, { error: 'Not logged in' });
  },

  async teachers(req, res) {
    const names = (await cmd('HKEYS', 'teachers')) || [];
    send(res, 200, { names: names.sort() });
  },

  async printer(req, res) {
    if (!(await requireTeacher(req, res, true))) return;
    const [p, alive] = await pipe([['GET', 'printer'], ['EXISTS', 'agent:alive']]);
    let info = {}; try { info = JSON.parse(p || '{}'); } catch (e) { /* ignore */ }
    send(res, 200, { online: Number(alive) === 1, ...info });
  },
};

module.exports = wrap(async (req, res) => {
  const op = getOp(req, Object.keys(ops));
  if (!op) return send(res, 404, { error: 'Not found' });
  await ops[op](req, res);
});
