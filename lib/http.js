function send(res, code, obj) {
  const b = JSON.stringify(obj);
  res.statusCode = code;
  res.setHeader('Content-Type', 'application/json; charset=utf-8');
  res.setHeader('Cache-Control', 'no-store');
  res.end(b);
}
function empty(res, code) { res.statusCode = code || 204; res.end(); }
async function readRaw(req, max) {
  let pre; try { pre = req.body; } catch (e) { pre = undefined; }      // Vercel may already have read the body
  if (Buffer.isBuffer(pre)) { if (pre.length > max) { const e = new Error('too big'); e.status = 413; throw e; } return pre; }
  if (typeof pre === 'string') return Buffer.from(pre, 'utf8');
  const parts = []; let n = 0;
  for await (const c of req) {
    n += c.length;
    if (n > max) { const e = new Error('too big'); e.status = 413; throw e; }
    parts.push(c);
  }
  return Buffer.concat(parts);
}
async function readJson(req) {
  if (req.body && typeof req.body === 'object' && !Buffer.isBuffer(req.body)) return req.body;
  if (typeof req.body === 'string') { try { return JSON.parse(req.body); } catch (e) { return {}; } }
  const buf = await readRaw(req, 1e6);
  try { return JSON.parse(buf.toString('utf8') || '{}'); } catch (e) { return {}; }
}
function cookies(req) {
  const o = {};
  String(req.headers.cookie || '').split(';').forEach((p) => {
    const i = p.indexOf('='); if (i > 0) o[p.slice(0, i).trim()] = p.slice(i + 1).trim();
  });
  return o;
}
function clientIp(req) {
  return String(req.headers['x-real-ip'] || (req.headers['x-forwarded-for'] || '').split(',')[0] ||
    (req.socket && req.socket.remoteAddress) || '?').trim();
}
// wraps a handler so a crash becomes a clean JSON error
const wrap = (fn) => async (req, res) => {
  try { await fn(req, res); }
  catch (e) { console.error('handler error:', req.url, e && e.stack || e); send(res, e.status || 500, { error: e.status === 413 ? 'File part too large.' : 'Server error. Please try again.' }); }
};
module.exports = { send, empty, readRaw, readJson, cookies, clientIp, wrap };
