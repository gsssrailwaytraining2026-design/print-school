// Checks a PIN against a hash made by Python's werkzeug (pbkdf2:sha256:ITERATIONS$salt$hex).
const crypto = require('crypto');
function verifyPin(stored, pin) {
  try {
    const [method, salt, hex] = String(stored).split('$');
    const parts = method.split(':');
    if (parts[0] !== 'pbkdf2') return false;
    const dk = crypto.pbkdf2Sync(Buffer.from(pin, 'utf8'), Buffer.from(salt, 'utf8'),
      parseInt(parts[2], 10), hex.length / 2, parts[1]);
    const a = Buffer.from(hex, 'hex');
    return a.length === dk.length && crypto.timingSafeEqual(a, dk);
  } catch (e) { return false; }
}
module.exports = { verifyPin };
