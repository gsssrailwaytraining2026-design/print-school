// Tiny client for Upstash Redis over its REST API (no extra packages needed).
const base = () => process.env.UPSTASH_REDIS_REST_URL || process.env.KV_REST_API_URL;
const token = () => process.env.UPSTASH_REDIS_REST_TOKEN || process.env.KV_REST_API_TOKEN;

async function call(path, body) {
  if (!base() || !token()) throw new Error('Redis is not connected to this project');
  const r = await fetch(base() + path, {
    method: 'POST',
    headers: { Authorization: 'Bearer ' + token(), 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const j = await r.json();
  if (!r.ok || (j && j.error)) throw new Error('redis: ' + ((j && j.error) || r.status));
  return j;
}
async function cmd(...args) { return (await call('', args.map(String))).result; }
async function pipe(cmds) {
  const j = await call('/pipeline', cmds.map((c) => c.map(String)));
  return j.map((x) => { if (x.error) throw new Error('redis: ' + x.error); return x.result; });
}
function toObj(flat) {
  const o = {};
  if (Array.isArray(flat)) for (let i = 0; i + 1 < flat.length; i += 2) o[flat[i]] = flat[i + 1];
  return o;
}
module.exports = { cmd, pipe, toObj };
