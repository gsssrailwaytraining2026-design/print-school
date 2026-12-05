const crypto = require('crypto');
const { cmd } = require('./redis');
const { send, cookies } = require('./http');
const HOURS = 12;
const secret = () => process.env.SESSION_SECRET || '';
const sign = (s) => crypto.createHmac('sha256', secret()).update(s).digest('hex');

function makeSession(name) {
  const p = Buffer.from(JSON.stringify({ n: name, e: Date.now() + HOURS * 3600e3 })).toString('base64url');
  return p + '.' + sign(p);
}
function readSession(req) {
  const c = cookies(req).ssp;
  if (!c || secret().length < 16) return null;
  const [p, s] = c.split('.');
  if (!p || !s) return null;
  const good = sign(p);
  if (s.length !== good.length || !crypto.timingSafeEqual(Buffer.from(s), Buffer.from(good))) return null;
  try { const o = JSON.parse(Buffer.from(p, 'base64url').toString()); return o.e > Date.now() ? o.n : null; }
  catch (e) { return null; }
}
function cookieHeader(value, maxAge) {
  const secure = process.env.INSECURE_COOKIES ? '' : '; Secure';
  return `ssp=${value}; HttpOnly; SameSite=Lax; Path=/; Max-Age=${maxAge}${secure}`;
}
// logged-in teacher, or null (after sending the 401). check=true also confirms the teacher still exists.
async function requireTeacher(req, res, check) {
  const n = readSession(req);
  if (!n) { send(res, 401, { error: 'Please log in again.' }); return null; }
  if (check && !(await cmd('HEXISTS', 'teachers', n))) { send(res, 401, { error: 'Please log in again.' }); return null; }
  return n;
}
function agentOk(req) {
  const k = process.env.AGENT_KEY || '';
  const h = String(req.headers.authorization || '').replace(/^Bearer /, '');
  return k.length >= 16 && h.length === k.length && crypto.timingSafeEqual(Buffer.from(h), Buffer.from(k));
}
module.exports = { makeSession, readSession, cookieHeader, requireTeacher, agentOk };
