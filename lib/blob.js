let lib;
const load = async () => (lib = lib || (await import('@vercel/blob')));
async function putChunk(path, buf) {
  const { put } = await load();
  return put(path, buf, { access: 'public', addRandomSuffix: true, contentType: 'application/octet-stream' });
}
async function delUrls(urls) {
  const list = (urls || []).filter(Boolean);
  if (!list.length) return;
  const { del } = await load();
  await del(list);
}
module.exports = { putChunk, delUrls };
