// Which sub-action was asked for? Works whether the platform shows the original address or the rewritten one.
function getOp(req, valid) {
  const u = new URL(req.url, 'http://x');
  const last = u.pathname.split('/').filter(Boolean).pop();
  if (valid.includes(last)) return last;
  const q = u.searchParams.get('op');
  return valid.includes(q) ? q : null;
}
module.exports = { getOp };
