const crypto = require('crypto');
const { cmd, pipe, toObj } = require('../lib/redis');
const { send, readJson, wrap } = require('../lib/http');
const { requireTeacher } = require('../lib/auth');
const ALLOWED = ['.pdf', '.jpg', '.jpeg', '.png'];
const ext = (n) => { const i = n.lastIndexOf('.'); return i < 0 ? '' : n.slice(i).toLowerCase(); };

function cleanOpts(o) {
  o = o || {};
  const copies = Math.max(1, Math.min(parseInt(o.copies, 10) || 1, 50));
  const rot = [0, 90, 180, 270].includes(Number(o.rotate)) ? Number(o.rotate) : 0;
  const rf = [0, 90, 180, 270].includes(Number(o.rf)) ? Number(o.rf) : 0;
  const rb = [0, 90, 180, 270].includes(Number(o.rb)) ? Number(o.rb) : 0;
  return {
    copies, mode: o.mode === 'color' ? 'color' : 'bw', rotate: rot, rf, rb,
    pages: String(o.pages || '').slice(0, 60), nup: ['1', '2', '4'].includes(String(o.nup)) ? String(o.nup) : '1',
    sides: ['long', 'short'].includes(o.sides) ? o.sides : 'one',
    enhance: o.enhance === true || o.enhance === '1', crop: o.crop === true || o.crop === '1',
  };
}

// Looks up the pieces of one finished upload (the browser only sends an id, never a web address).
async function fileInfo(who, f) {
  const name = String(f.name || '').slice(0, 120);
  if (!ALLOWED.includes(ext(name))) throw Object.assign(new Error('Only PDF, JPG and PNG files are allowed.'), { status: 400 });
  const o = toObj(await cmd('HGETALL', 'up:' + String(f.uploadId || '')));
  const total = Number(f.total);
  if (o.owner !== who || !Number.isInteger(total) || total < 1) throw Object.assign(new Error('Upload not found. Please try again.'), { status: 400 });
  const chunks = [];
  for (let i = 0; i < total; i++) { if (!o['c' + i]) throw Object.assign(new Error('Upload is incomplete. Please try again.'), { status: 400 }); chunks.push(o['c' + i]); }
  return { uploadId: f.uploadId, name, role: f.role === 'back' ? 'back' : 'front', chunks };
}

module.exports = wrap(async (req, res) => {
  if (req.method !== 'POST') return send(res, 405, { error: 'POST only' });
  const who = await requireTeacher(req, res, true); if (!who) return;
  if (Number(await cmd('EXISTS', 'agent:alive')) !== 1)
    return send(res, 503, { error: 'The school PC is offline. Please try again in a few minutes.' });
  const b = await readJson(req);
  const type = b.type === 'id' ? 'id' : 'doc';
  const list = Array.isArray(b.files) ? b.files.slice(0, 10) : [];
  if (!list.length || (type === 'id' && list.length !== 2)) return send(res, 400, { error: 'Choose the files first.' });
  let infos;
  try { infos = []; for (const f of list) infos.push(await fileInfo(who, f)); }
  catch (e) { return send(res, e.status || 500, { error: e.message }); }
  if (type === 'id' && infos.some((i) => ext(i.name) === '.pdf')) return send(res, 400, { error: 'ID card photos must be JPG or PNG.' });
  const opts = cleanOpts(b.opts);
  const groups = type === 'id' ? [[infos, 'ID card (front+back)']] : infos.map((i) => [[i], i.name]);
  const ids = [];
  for (const [files, name] of groups) {
    const jid = crypto.randomBytes(6).toString('hex');
    await pipe([
      ['HSET', 'job:' + jid, 'teacher', who, 'type', type, 'name', name, 'status', 'queued', 'opts', JSON.stringify(opts),
        'files', JSON.stringify(files), 'second', '', 'created', Date.now()],
      ['EXPIRE', 'job:' + jid, 86400], ['RPUSH', 'queue', jid],
    ]);
    ids.push(jid);
  }
  send(res, 200, { ids });
});
