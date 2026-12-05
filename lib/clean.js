// Cleans uploads that were never collected (older than 30 minutes).
const { cmd, pipe, toObj } = require('./redis');
const { delUrls } = require('./blob');
async function cleanOld() {
  const old = await cmd('ZRANGEBYSCORE', 'uploads', '-inf', Date.now() - 1800000, 'LIMIT', 0, 20);
  for (const id of old || []) {
    const o = toObj(await cmd('HGETALL', 'up:' + id));
    await delUrls(Object.keys(o).filter((k) => /^c\d+$/.test(k)).map((k) => o[k]));
    await pipe([['DEL', 'up:' + id], ['ZREM', 'uploads', id]]);
  }
}
module.exports = { cleanOld };
