import os, json, uuid, queue, threading, subprocess, sqlite3, shutil, sys, time
import io, base64, socket, secrets, webbrowser
from urllib.parse import urlparse
import urllib.request, urllib.error
from datetime import datetime
from functools import wraps
from flask import (Flask, request, session, redirect, render_template, url_for,
                   jsonify, send_file)
from werkzeug.security import generate_password_hash, check_password_hash
from PIL import Image, ImageOps, ImageEnhance, ImageFilter, ImageChops, ImageDraw, ImageFont

# ---------- folders: works as a normal script AND as a packaged .exe ----------
FROZEN = getattr(sys, "frozen", False)
BASE = os.path.dirname(sys.executable) if FROZEN else os.path.dirname(os.path.abspath(__file__))
RES = getattr(sys, "_MEIPASS", BASE)      # files bundled inside the exe (templates)
WIN = sys.platform.startswith("win")
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # hide flashing console windows
PORT = 5000
UP = os.path.join(BASE, "uploads"); os.makedirs(UP, exist_ok=True)
DB = os.path.join(BASE, "log.db")
ALLOWED = {".pdf", ".jpg", ".jpeg", ".png"}
MAX_NUP_PAGES = 100        # most pages allowed when printing several pages per sheet
NUP2_LANDSCAPE = True      # 2 pages per sheet: A4 turned sideways (False = stack on portrait A4)
HASH_METHOD = "pbkdf2:sha256"
SESSION_HOURS = 12          # people must log in again after this long
SECOND_SIDE_MINUTES = 20   # how long the second side of a manual two-sided job is kept

_lock = threading.Lock()

def rm(p):
    try: os.remove(p)
    except OSError: pass

# ---------- settings (settings.json) ----------
SFILE = os.path.join(BASE, "settings.json")
DEFAULTS = {
    "admin_hash": "",
    "cloud_url": "",            # website on Vercel that the school PC takes print jobs from
    "cloud_key": "",            # secret key shared with that website
    "public_url": "",           # permanent https link from a tunnel (Cloudflare or Tailscale)
    "duplex_reverse": True,     # print the back sides in reverse order
    "duplex_rotate": False,     # turn the back sides upside down
    "duplex_hint": "Take the printed pages out of the printer and put them back in the paper "
                   "tray so that the blank side gets printed. Keep them in the same order.",
}

def load_settings():
    try: d = json.load(open(SFILE, encoding="utf-8-sig"))
    except Exception: d = {}
    return {**DEFAULTS, **d}

def save_settings(d):
    with _lock:
        with open(SFILE, "w", encoding="utf8") as f: json.dump(d, f, indent=2)

# ---------- teachers (teachers.json, PINs stored hashed) ----------
TFILE = os.path.join(BASE, "teachers.json")

def is_hash(v): return isinstance(v, str) and v.startswith(("pbkdf2:", "scrypt:"))

def save_teachers(d):
    with _lock:
        with open(TFILE, "w", encoding="utf8") as f: json.dump(d, f, indent=2, ensure_ascii=False)

def load_teachers():
    d, changed = {}, False
    if os.path.exists(TFILE):
        try: d = json.load(open(TFILE, encoding="utf-8-sig"))
        except Exception: print("WARNING: teachers.json could not be read - fix it or delete it.")
    else:
        changed = True                                    # create an empty file
    for k, v in list(d.items()):
        if not is_hash(v):                                # old plain PIN -> hash it
            d[k] = generate_password_hash(str(v), method=HASH_METHOD); changed = True
    if changed: save_teachers(d)
    return d

TEACHERS = load_teachers()

def get_secret():
    """Secret key: environment variable if set, else a random key saved in secret.key."""
    k = os.environ.get("SECRET_KEY")
    if k: return k
    kf = os.path.join(BASE, "secret.key")
    if not os.path.exists(kf):
        with open(kf, "w") as f: f.write(secrets.token_hex(32))
    return open(kf).read().strip()

app = Flask(__name__, template_folder=os.path.join(RES, "templates"))
app.secret_key = get_secret()
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024  # 50 MB
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"


# ---------- who is calling? (needed when a tunnel forwards requests) ----------
PROXY_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "Forwarded", "X-Real-Ip",
                 "Cf-Connecting-Ip", "Cf-Ray", "Cf-Visitor", "True-Client-Ip")
LOCALHOSTS = ("localhost", "127.0.0.1", "[::1]")

def loopback(): return request.remote_addr in ("127.0.0.1", "::1")

def is_proxied():
    """True when the request came through a tunnel (so it is NOT someone sitting at this PC)."""
    h = request.headers
    if any(k in h for k in PROXY_HEADERS): return True
    if any(k.lower().startswith("tailscale-") for k in h.keys()): return True
    host = request.host.split(":")[0].lower() if not request.host.startswith("[") else "[::1]"
    return loopback() and host not in LOCALHOSTS

def is_local(): return loopback() and not is_proxied()

def client_ip():
    if loopback() and is_proxied():          # trust forwarded addresses only from our own tunnel program
        ip = request.headers.get("Cf-Connecting-Ip") or request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        if ip: return ip
    return request.remote_addr or "?"

def clean_url(u):
    u = (u or "").strip().rstrip("/")
    if not u: return ""
    p = urlparse(u)
    if p.scheme not in ("http", "https") or not p.hostname or " " in u:
        raise ValueError("Type the full link, for example https://print.yourschool.in")
    return f"{p.scheme}://{p.netloc}"

def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80)); return s.getsockname()[0]
    except OSError:
        try: return socket.gethostbyname(socket.gethostname())
        except OSError: return "127.0.0.1"
    finally:
        s.close()

def app_url():
    """The address teachers should use: the permanent link if set, else this PC's address."""
    return load_settings().get("public_url") or f"http://{local_ip()}:{PORT}"

def min_pin(): return 6 if load_settings().get("public_url") else 4

# ---------- wrong-PIN lockout ----------
FAILS = {}
LOCK_AFTER, LOCK_SECS = 5, 300

def lock_left(key):
    e = FAILS.get(key)
    return int(e["until"] - time.time()) + 1 if e and e["until"] > time.time() else 0

def add_fail(key, after=LOCK_AFTER, secs=LOCK_SECS):
    e = FAILS.setdefault(key, {"n": 0, "until": 0})
    if e["until"] and e["until"] <= time.time(): e["until"] = 0; e["n"] = 0
    e["n"] += 1
    if e["n"] >= after: e["until"] = time.time() + secs; e["n"] = 0

def clear_fails(key): FAILS.pop(key, None)

def fresh(): return time.time() - session.get("ts", 0) < SESSION_HOURS * 3600

# ---------- login ----------
_ctx = threading.local()          # lets the background agent say whose job it is

def who():
    t = getattr(_ctx, "t", None)
    if t: return t
    try: return session.get("t") or ("Admin" if session.get("admin") else "?")
    except RuntimeError: return "?"

def need_login(f):
    @wraps(f)
    def w(*a, **k):
        return f(*a, **k) if ("t" in session and fresh()) else redirect(url_for("login"))
    return w

def need_any(f):                       # teacher OR admin
    @wraps(f)
    def w(*a, **k):
        return f(*a, **k) if ((session.get("t") or session.get("admin")) and fresh()) else redirect(url_for("login"))
    return w

@app.route("/", methods=["GET", "POST"])
def login():
    err = ""
    if request.method == "POST":
        n, p = request.form.get("name", ""), request.form.get("pin", "")
        k1, k2 = f"{client_ip()}|{n}", f"name|{n}"
        left = max(lock_left(k1), lock_left(k2))
        if left:
            err = f"Too many wrong PINs. Try again in {-(-left // 60)} minute(s)."
        elif n in TEACHERS and check_password_hash(TEACHERS[n], p):
            clear_fails(k1); session.clear(); session["t"] = n; session["ts"] = time.time()
            return redirect(url_for("home"))
        else:
            add_fail(k1)
            if load_settings().get("public_url"): add_fail(k2, 12, 900)   # guessing from many places
            err = "Wrong PIN"
    note = "" if TEACHERS else "No teachers have been added yet. Ask the administrator to add them on the Admin page."
    return render_template("login.html", teachers=list(TEACHERS.keys()), err=err, note=note)

@app.route("/home")
@need_login
def home(): return render_template("home.html", t=session["t"])

@app.route("/logout")
def logout(): session.clear(); return redirect(url_for("login"))

# ---------- default printer detection (Windows) ----------
PS_PRINTER = r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
try {
  Add-Type -AssemblyName System.Printing
  $q = (New-Object System.Printing.LocalPrintServer).DefaultPrintQueue
  if ($null -eq $q) { Write-Output '{"none":true}'; exit 0 }
  $r = [ordered]@{ name = $q.Name; duplex = @(); color = @() }
  try {
    $c = $q.GetPrintCapabilities()
    $r.duplex = @($c.DuplexingCapability | ForEach-Object { $_.ToString() })
    $r.color  = @($c.OutputColorCapability | ForEach-Object { $_.ToString() })
  } catch {}
  $r | ConvertTo-Json -Compress
} catch { Write-Output '{"error":"read failed"}' }
'''
PS_NAME = r'''
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$p = Get-CimInstance Win32_Printer | Where-Object { $_.Default }
if ($p) { Write-Output $p.Name }
'''

def run_ps(script, timeout=25):
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-EncodedCommand", enc], capture_output=True, timeout=timeout, creationflags=NOWIN)
        return r.returncode == 0, r.stdout.decode("utf-8", "replace").strip()
    except Exception:
        return False, ""

def detect_printer():
    info = {"name": "", "can_duplex": None, "can_color": None, "none": False}
    if not WIN:
        info["name"] = "System default printer"; return info
    ok, out = run_ps(PS_PRINTER)
    d = {}
    if ok and out:
        try: d = json.loads(out.splitlines()[-1])
        except ValueError: d = {}
    if d.get("none"):
        info["none"] = True; return info
    name = d.get("name") or ""
    if not name:                                   # second method
        ok2, out2 = run_ps(PS_NAME)
        if ok2:
            name = out2.splitlines()[0].strip() if out2 else ""
            if not name: info["none"] = True; return info
    info["name"] = name
    dup, col = d.get("duplex") or [], d.get("color") or []
    if isinstance(dup, str): dup = [dup]
    if isinstance(col, str): col = [col]
    if dup: info["can_duplex"] = any(x.startswith("TwoSided") for x in dup)
    if col: info["can_color"] = "Color" in col
    return info

_pc = {"t": 0, "v": None}
def get_printer(force=False):
    if force or not _pc["v"] or time.time() - _pc["t"] > 10:
        _pc["v"] = detect_printer(); _pc["t"] = time.time()
    return _pc["v"]

@app.route("/printer")
@need_any
def printer_info():
    p = dict(get_printer())
    p["no_sumatra"] = bool(WIN and not find_sumatra())
    p["hint"] = load_settings()["duplex_hint"]
    return jsonify(p)

# ---------- printer connection ----------
def find_sumatra():
    for p in (os.path.join(BASE, "SumatraPDF.exe"), os.path.join(RES, "SumatraPDF.exe")):
        if os.path.exists(p): return p
    return shutil.which("SumatraPDF")

def print_file(path, copies, color, duplex=None):
    """duplex: None, 'simplex', 'long' or 'short'. Prints to the default printer."""
    if WIN:
        sumatra = find_sumatra()
        if sumatra:
            parts = [f"{copies}x"]
            if not color: parts.append("monochrome")
            d = {"long": "duplexlong", "short": "duplexshort", "simplex": "simplex"}.get(duplex)
            if d: parts.append(d)
            subprocess.run([sumatra, "-print-to-default", "-print-settings", ",".join(parts),
                            "-silent", path], check=True, creationflags=NOWIN)
        else:
            raise RuntimeError("SumatraPDF.exe is missing from the program folder")
    else:   # Linux or Mac
        cmd = ["lp", "-n", str(copies)]
        if not color: cmd += ["-o", "ColorModel=Gray"]
        sides = {"long": "two-sided-long-edge", "short": "two-sided-short-edge",
                 "simplex": "one-sided"}.get(duplex)
        if sides: cmd += ["-o", f"sides={sides}"]
        subprocess.run(cmd + [path], check=True)

# ---------- queue, log, worker ----------
def db():
    c = sqlite3.connect(DB)
    c.execute("CREATE TABLE IF NOT EXISTS log(t TEXT, teacher TEXT, file TEXT, copies INT, status TEXT)")
    return c

jobs = {}      # job_id -> dict(status, teacher, name, path, copies, color, duplex, second)
pending = {}   # second-side id -> dict(path, name, color, teacher, expires)
q = queue.Queue()

def queue_job(path, name, copies, color, duplex=None, second=None):
    jid = uuid.uuid4().hex[:8]
    jobs[jid] = dict(status="queued", teacher=who(), name=name, path=path,
                     copies=copies, color=color, duplex=duplex, second=second)
    q.put(jid); return jid

def worker():
    while True:
        jid = q.get(); j = jobs[jid]; j["status"] = "printing"
        try:
            print_file(j["path"], j["copies"], j["color"], j.get("duplex")); j["status"] = "printed"
        except Exception as e:
            j["status"] = "error: " + str(e)[:80]
            if j.get("second"):                       # first side failed: drop the second side
                d = pending.pop(j["second"], None)
                if d: rm(d["path"])
        finally:
            time.sleep(2)
            rm(j["path"])                             # privacy: delete after print
            with db() as c:
                c.execute("INSERT INTO log VALUES(?,?,?,?,?)",
                          (datetime.now().isoformat(" ", "seconds"), j["teacher"],
                           j["name"], j["copies"], j["status"]))

def janitor():                                        # forget second sides nobody finished
    while True:
        time.sleep(30)
        for gid in [g for g, d in list(pending.items()) if d["expires"] < time.time()]:
            d = pending.pop(gid, None)
            if d: rm(d["path"])

threading.Thread(target=worker, daemon=True).start()
threading.Thread(target=janitor, daemon=True).start()

@app.route("/status")
@need_any
def status():
    out = {}
    for i in request.args.get("ids", "").split(","):
        j = jobs.get(i)
        if not j: continue
        d = {"name": j["name"], "status": j["status"]}
        g = j.get("second")
        if g and j["status"] == "printed" and g in pending: d["second"] = g
        out[i] = d
    return jsonify(out)

@app.route("/second_side", methods=["POST"])
@need_any
def second_side():
    gid = request.form.get("gid", "")
    d = pending.get(gid)
    if not d or d["teacher"] != who():
        return jsonify(error="The second side is no longer available. Please print again."), 400
    pending.pop(gid, None)
    if request.form.get("cancel") == "1":
        rm(d["path"]); return jsonify(cancelled=True)
    return jsonify(id=queue_job(d["path"], d["name"] + " (second side)", 1, d["color"]))

# ---------- editing tools (rotate, enhance, auto-crop) ----------
def prep(img, rotate=0, enhance=False, autocrop=False):
    img = ImageOps.exif_transpose(img)                  # fix phone photo orientation
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA"); bg = Image.new("RGB", rgba.size, "white")
        bg.paste(rgba, mask=rgba.split()[3]); img = bg  # transparent areas become white
    img = img.convert("RGB")
    if rotate: img = img.rotate(-rotate, expand=True)
    if autocrop:   # trim white borders
        bg = Image.new("RGB", img.size, (255, 255, 255))
        box = ImageChops.difference(img, bg).convert("L").point(lambda v: 255 if v > 25 else 0).getbbox()
        if box: img = img.crop(box)
    if enhance:
        img = ImageOps.autocontrast(img, cutoff=1)
        img = ImageEnhance.Brightness(img).enhance(1.08)
        img = ImageEnhance.Contrast(img).enhance(1.15)
        img = img.filter(ImageFilter.UnsharpMask(radius=2, percent=120, threshold=3))
    return img

# ---------- page ranges and pages per sheet (PDF only) ----------
def get_nup(v): return int(v) if v in ("1", "2", "4") else 1
def get_sides(v): return v if v in ("long", "short") else "one"

def parse_pages(spec, total):
    """'1-3, 5, 8-' -> sorted list of 0-based page numbers. Empty text = all pages."""
    spec = (spec or "").replace(" ", "")
    if not spec: return list(range(total))
    out = set()
    for part in spec.split(","):
        if not part: continue
        if "-" in part:
            a, _, b = part.partition("-")
            if not ((a == "" or a.isdigit()) and (b == "" or b.isdigit()) and (a or b)):
                raise ValueError(f"Cannot read '{part}'. Example: 1-3, 5, 8-10")
            lo = int(a) if a else 1
            hi = int(b) if b else total
        else:
            if not part.isdigit():
                raise ValueError(f"Cannot read '{part}'. Example: 1-3, 5, 8-10")
            lo = hi = int(part)
        if lo < 1 or hi < lo:
            raise ValueError(f"'{part}' is not a valid page range.")
        if hi > total:
            raise ValueError(f"Page {hi} does not exist (this file has {total} pages).")
        out.update(range(lo - 1, hi))
    if not out: raise ValueError("No pages selected.")
    return sorted(out)

def pdf_select(path, spec, rot):
    """Keep only the chosen pages (and rotate them). Vector quality is kept."""
    from pypdf import PdfReader, PdfWriter
    r = PdfReader(path)
    idxs = parse_pages(spec, len(r.pages))
    w = PdfWriter()
    for i in idxs:
        pg = r.pages[i]
        if rot: pg.rotate(rot)
        w.add_page(pg)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f: w.write(f)
    os.replace(tmp, path)

def sheet_layout(nup, dpi):
    mm = lambda v: int(round(v * dpi / 25.4))
    M, G = mm(6), mm(4)                                   # outer margin, gap between pages
    if nup == 2 and NUP2_LANDSCAPE:
        W, H, cols, rows, extra = mm(297), mm(210), 2, 1, 0   # sideways A4, pages side by side
    elif nup == 2:
        W, H, cols, rows, extra = mm(210), mm(297), 1, 2, 90  # portrait A4, pages turned
    else:
        W, H, cols, rows, extra = mm(210), mm(297), 2, 2, 0   # 4 per sheet
    cw = (W - 2 * M - (cols - 1) * G) // cols
    ch = (H - 2 * M - (rows - 1) * G) // rows
    cells = [(M + c * (cw + G), M + r * (ch + G)) for r in range(rows) for c in range(cols)]
    return W, H, cw, ch, cells, extra

def render_fit(pdf, i, eff, box_w, box_h):
    page = pdf[i]
    w, h = page.get_size()
    if eff in (90, 270): w, h = h, w
    scale = min(box_w / w, box_h / h, 6)
    im = page.render(scale=scale).to_pil().convert("RGB")
    return im.rotate(-eff, expand=True) if eff else im

def make_sheets(pdf, idxs, rot, nup, dpi, gray):
    W, H, cw, ch, cells, extra = sheet_layout(nup, dpi)
    eff = (rot + extra) % 360
    for start in range(0, len(idxs), nup):
        group = idxs[start:start + nup]
        sheet = Image.new("L" if gray else "RGB", (W, H), "white"); d = ImageDraw.Draw(sheet)
        for (cx, cy), i in zip(cells, group):
            im = render_fit(pdf, i, eff, cw, ch)
            if gray: im = im.convert("L")
            x = cx + (cw - im.width) // 2; y = cy + (ch - im.height) // 2
            sheet.paste(im, (x, y))
            d.rectangle([x - 1, y - 1, x + im.width, y + im.height],
                        outline=170 if gray else (170, 170, 170), width=1)
        yield sheet, group

def pdf_nup(path, spec, rot, nup, gray):
    import pypdfium2 as pdfium
    from pypdf import PdfReader, PdfWriter
    pdf = pdfium.PdfDocument(path)
    keep = []
    try:
        idxs = parse_pages(spec, len(pdf))
        if len(idxs) > MAX_NUP_PAGES:
            raise ValueError(f"Too many pages for {nup} per sheet (limit {MAX_NUP_PAGES}). Choose a page range.")
        w = PdfWriter()
        for sheet, _ in make_sheets(pdf, idxs, rot, nup, 300, gray):
            buf = io.BytesIO(); sheet.save(buf, "PDF", resolution=300)
            rd = PdfReader(buf); keep.append((buf, rd))
            for pg in rd.pages: w.add_page(pg)
        out = path.rsplit(".", 1)[0] + "_n.pdf"
        with open(out, "wb") as f: w.write(f)
    finally:
        pdf.close()
    rm(path)
    return out

def to_pdf(path, rotate=0, enhance=False, autocrop=False, pages="", nup=1, gray=False):
    if path.lower().endswith(".pdf"):
        if nup > 1:
            return pdf_nup(path, pages, rotate, nup, gray)
        if (pages or "").strip() or rotate:
            pdf_select(path, pages, rotate)
        return path
    out = path.rsplit(".", 1)[0] + ".pdf"
    prep(Image.open(path), rotate, enhance, autocrop).save(out, "PDF", resolution=150)
    os.remove(path); return out

# ---------- both sides ----------
def count_pages(path):
    from pypdf import PdfReader
    return len(PdfReader(path).pages)

def duplex_split(path, copies, reverse, rot180):
    """For printers without two-sided printing: make a front-sides PDF and a back-sides PDF."""
    from pypdf import PdfReader, PdfWriter
    r = PdfReader(path); n = len(r.pages)
    sheets = [(i, i + 1 if i + 1 < n else None) for i in range(0, n, 2)] * copies
    w1, w2 = PdfWriter(), PdfWriter()
    for f, _ in sheets: w1.add_page(r.pages[f])
    for f, b in (list(reversed(sheets)) if reverse else sheets):
        if b is None:                                   # odd page count: blank back
            ref = r.pages[f]
            w2.add_blank_page(width=float(ref.mediabox.width), height=float(ref.mediabox.height))
        else:
            w2.add_page(r.pages[b])
        if rot180: w2.pages[-1].rotate(180)
    base = path.rsplit(".", 1)[0]
    p1, p2 = base + "_s1.pdf", base + "_s2.pdf"
    for p, w in ((p1, w1), (p2, w2)):
        with open(p, "wb") as fh: w.write(fh)
    return p1, p2

def submit(path, name, copies, color, sides, pr, manual=False):
    """Queue one finished PDF, handling one-sided, automatic two-sided and manual two-sided."""
    n = count_pages(path) if sides != "one" else 1
    if sides == "one" or n < 2:
        return queue_job(path, name, copies, color, "simplex" if pr.get("can_duplex") else None)
    if pr.get("can_duplex") and not manual:
        return queue_job(path, name, copies, color, sides)
    s = load_settings()
    p1, p2 = duplex_split(path, copies, s["duplex_reverse"], s["duplex_rotate"])
    rm(path)
    gid = uuid.uuid4().hex[:8]
    pending[gid] = dict(path=p2, name=name, color=color, teacher=who(),
                        expires=time.time() + SECOND_SIDE_MINUTES * 60)
    return queue_job(p1, name + " (first side)", 1, color, None, gid)

@app.route("/print", methods=["POST"])
@need_login
def do_print():
    copies = max(1, min(int(request.form.get("copies", 1)), 50))
    color = request.form.get("mode") == "color"
    rot = int(request.form.get("rotate", 0)) % 360
    enh = request.form.get("enhance") == "1"; crop = request.form.get("crop") == "1"
    spec = request.form.get("pages", "").strip()
    nup = get_nup(request.form.get("nup"))
    sides = get_sides(request.form.get("sides"))
    pr = get_printer()
    if pr.get("none"):
        return jsonify(error="No default printer is set on this PC. Ask the administrator to set one in Windows."), 400
    if WIN and not find_sumatra():
        return jsonify(error="Printing is not ready: SumatraPDF.exe is missing from the program folder. Ask the administrator."), 400
    if pr.get("can_color") is False: color = False
    ready = []                                   # (path, original name); queued only if all are fine
    for f in request.files.getlist("files"):
        ext = os.path.splitext(f.filename)[1].lower()
        if ext not in ALLOWED: continue
        is_pdf = ext == ".pdf"
        p = os.path.join(UP, uuid.uuid4().hex[:8] + ext); f.save(p)
        try:
            p2 = to_pdf(p, rot, enh, crop, spec if is_pdf else "", nup if is_pdf else 1, not color)
        except (ValueError, ImportError) as e:
            rm(p)
            for rp, _ in ready: rm(rp)
            msg = str(e) if isinstance(e, ValueError) else \
                "Pages per sheet needs the pypdfium2 library (python -m pip install pypdfium2)."
            return jsonify(error=f"{f.filename}: {msg}"), 400
        except Exception:
            rm(p); continue
        ready.append((p2, f.filename))
    ids = [submit(p, name, copies, color, sides, pr) for p, name in ready]
    return jsonify(ids)

# ---------- ID card, front and back on one A4 sheet ----------
def id_page(front, back, rf=0, rb=0, enhance=True):
    W, H = 2480, 3508            # A4 at 300 dpi
    cw, ch = 1011, 638           # card size about 85.6 x 54 mm
    page = Image.new("RGB", (W, H), "white"); d = ImageDraw.Draw(page)
    for i, (f, r) in enumerate(((front, rf), (back, rb))):
        im = prep(Image.open(f), r, enhance, autocrop=True)
        im.thumbnail((cw, ch))
        x = (W - im.width) // 2; y = 400 + i * (ch + 150)
        page.paste(im, (x, y))
        d.rectangle([x-2, y-2, x+im.width+1, y+im.height+1], outline=(150, 150, 150), width=2)
    return page

def id_sheet(front, back, out, rf=0, rb=0, enhance=True):
    id_page(front, back, rf, rb, enhance).save(out, "PDF", resolution=300)

@app.route("/idcard", methods=["POST"])
@need_login
def idcard():
    copies = max(1, min(int(request.form.get("copies", 1)), 50))
    color = request.form.get("mode") == "color"
    pr = get_printer()
    if pr.get("none"):
        return jsonify(error="No default printer is set on this PC. Ask the administrator to set one in Windows."), 400
    if WIN and not find_sumatra():
        return jsonify(error="Printing is not ready: SumatraPDF.exe is missing from the program folder. Ask the administrator."), 400
    if pr.get("can_color") is False: color = False
    files = [request.files.get("front"), request.files.get("back")]
    exts = [os.path.splitext(f.filename)[1].lower() if f else "" for f in files]
    if any(e not in {".jpg", ".jpeg", ".png"} for e in exts):
        return jsonify([]), 400           # check both before saving anything
    paths = []
    out = os.path.join(UP, uuid.uuid4().hex[:8] + ".pdf")
    try:
        for f, e in zip(files, exts):
            p = os.path.join(UP, uuid.uuid4().hex[:8] + e); f.save(p); paths.append(p)
        id_sheet(paths[0], paths[1], out, int(request.form.get("rf", 0)) % 360,
                 int(request.form.get("rb", 0)) % 360, request.form.get("enhance") == "1")
    except Exception:
        rm(out)
        return jsonify([]), 400
    finally:
        for p in paths: rm(p)
    return jsonify([queue_job(out, "ID card (front+back)", copies, color,
                              "simplex" if pr.get("can_duplex") else None)])

# ---------- print preview (nothing is saved to disk) ----------
def to_data_url(img, color, max_side=900):
    img = img.copy()
    if not color: img = img.convert("L")          # show grey if printing black and white
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO(); img.convert("RGB").save(buf, "JPEG", quality=75)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()

def pdf_preview(data, spec, rot, nup, gray, limit):
    """Returns ([(image, label), ...], pages_selected, pages_total)."""
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(data)
    try:
        total = len(pdf)
        idxs = parse_pages(spec, total)
        out = []
        if nup == 1:
            for i in idxs[:limit]:
                out.append((render_fit(pdf, i, rot, 900, 1300), f"page {i+1}"))
        else:
            for sheet, group in make_sheets(pdf, idxs[:limit * nup], rot, nup, 100, gray):
                out.append((sheet, "sheet with pages " + ", ".join(str(i + 1) for i in group)))
        return out, len(idxs), total
    finally:
        pdf.close()

@app.route("/preview", methods=["POST"])
@need_login
def preview():
    color = request.form.get("mode") == "color"
    if get_printer().get("can_color") is False: color = False
    enh = request.form.get("enhance") == "1"
    pages, notes = [], []
    try:
        if request.form.get("kind") == "id":
            files = [request.files.get("front"), request.files.get("back")]
            exts = [os.path.splitext(f.filename)[1].lower() if f else "" for f in files]
            if any(e not in {".jpg", ".jpeg", ".png"} for e in exts):
                return jsonify(error="Choose both photos (JPG or PNG)."), 400
            page = id_page(files[0].stream, files[1].stream,
                           int(request.form.get("rf", 0)) % 360,
                           int(request.form.get("rb", 0)) % 360, enh)
            pages.append({"label": "A4 sheet (front above back)", "src": to_data_url(page, color)})
        else:
            rot = int(request.form.get("rotate", 0)) % 360
            crop = request.form.get("crop") == "1"
            spec = request.form.get("pages", "").strip()
            nup = get_nup(request.form.get("nup"))
            sides = get_sides(request.form.get("sides"))
            budget = 6                                   # max pages or sheets shown
            for f in request.files.getlist("files"):
                ext = os.path.splitext(f.filename)[1].lower()
                if ext not in ALLOWED: continue
                if budget <= 0:
                    notes.append("Preview shows the first 6 pages or sheets only."); break
                if ext == ".pdf":
                    try:
                        shown, n_sel, total = pdf_preview(f.read(), spec, rot, nup, not color, budget)
                    except ValueError as e:
                        return jsonify(error=f"{f.filename}: {e}"), 400
                    except ImportError:
                        notes.append(f"{f.filename}: PDF preview needs a library. Run: python -m pip install pypdfium2, then restart the app."); continue
                    except Exception:
                        notes.append(f"{f.filename}: could not be previewed."); continue
                    for im, label in shown:
                        pages.append({"label": f"{f.filename} - {label}",
                                      "src": to_data_url(im, color, 1100 if nup > 1 else 900)})
                    budget -= len(shown)
                    units = -(-n_sel // nup)                       # printed sides
                    paper = units if sides == "one" else -(-units // 2)
                    word = "sheets" if nup > 1 else "pages"
                    if spec or nup > 1 or sides != "one":
                        notes.append(f"{f.filename}: {n_sel} of {total} pages selected - uses {paper} {'sheet' if paper == 1 else 'sheets'} of paper.")
                    if units > len(shown):
                        notes.append(f"{f.filename}: preview shows the first {len(shown)} of {units} {word}.")
                else:
                    im = ImageOps.exif_transpose(Image.open(f.stream)); im.thumbnail((1600, 1600))
                    im = prep(im, rot, enh, crop)
                    pages.append({"label": f.filename, "src": to_data_url(im, color)}); budget -= 1
    except Exception:
        return jsonify(error="Preview failed. Check the file and try again."), 400
    if not pages:
        return jsonify(error=" ".join(notes) or "No valid files to preview (use PDF, JPG or PNG)."), 400
    return jsonify(pages=pages, notes=notes)

# ---------- QR code page ----------
@app.route("/qr.png")
def qr_png():
    import qrcode
    buf = io.BytesIO(); qrcode.make(app_url()).save(buf, "PNG"); buf.seek(0)
    return send_file(buf, mimetype="image/png", max_age=0)

@app.route("/qr")
def qr_page():
    return ('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<body style="font-family:sans-serif;text-align:center;padding:24px">'
            '<h2>School Smart Print</h2><img src="/qr.png" style="max-width:320px;width:100%">'
            f'<p>Scan with a phone<br><b>{app_url()}</b></p>'
            '<p>Right-click the picture to save or print it.</p></body>')

@app.route("/ping")
def ping(): return "School Smart Print OK"

# ---------- admin page ----------
def local_request(): return is_local()

def need_admin(f):
    @wraps(f)
    def w(*a, **k):
        return f(*a, **k) if (session.get("admin") and fresh()) else redirect(url_for("admin"))
    return w

def flash(msg=None, err=None):
    if msg: session["msg"] = msg
    if err: session["err"] = err
    return redirect(url_for("admin"))

@app.route("/admin")
def admin():
    s = load_settings()
    ctx = dict(msg=session.pop("msg", ""), err=session.pop("err", ""))
    if not s["admin_hash"]:
        return render_template("admin.html", state="setup", local=local_request(), **ctx)
    if not (session.get("admin") and fresh()):
        return render_template("admin.html", state="login", **ctx)
    return render_template("admin.html", state="main", teachers=sorted(TEACHERS),
                           printer=get_printer(True), s=s, sumatra_missing=bool(WIN and not find_sumatra()), url=app_url(), lan_url=f"http://{local_ip()}:{PORT}",
                           host_url=f"http://{socket.gethostname()}:{PORT}", min_pin=min_pin(), cloud=cloud_state, **ctx)

@app.route("/admin/setup", methods=["POST"])
def admin_setup():
    s = load_settings()
    if s["admin_hash"] or not local_request(): return redirect(url_for("admin"))
    pin, pin2 = request.form.get("pin", ""), request.form.get("pin2", "")
    if len(pin) < 6 or pin != pin2:
        return flash(err="The admin PIN needs at least 6 characters, and both boxes must match.")
    s["admin_hash"] = generate_password_hash(pin, method=HASH_METHOD); save_settings(s)
    session["admin"] = True; session["ts"] = time.time()
    return flash(msg="Admin PIN saved. Now add your teachers below.")

@app.route("/admin/login", methods=["POST"])
def admin_login():
    key = f"admin|{client_ip()}"
    left = lock_left(key); s = load_settings()
    if left: return flash(err=f"Too many wrong PINs. Try again in {-(-left // 60)} minute(s).")
    if s["admin_hash"] and check_password_hash(s["admin_hash"], request.form.get("pin", "")):
        clear_fails(key); session["admin"] = True; session["ts"] = time.time()
    else:
        add_fail(key); return flash(err="Wrong admin PIN.")
    return redirect(url_for("admin"))

@app.route("/admin/logout")
def admin_logout():
    session.pop("admin", None); return redirect(url_for("admin"))

@app.route("/admin/teacher", methods=["POST"])
@need_admin
def admin_teacher():
    act = request.form.get("act")
    name = request.form.get("name", "").strip(); pin = request.form.get("pin", "").strip()
    if act in ("add", "reset"):
        if not name or len(name) > 40: return flash(err="Type the teacher's name (up to 40 letters).")
        if not (pin.isdigit() and min_pin() <= len(pin) <= 8): return flash(err=f"The PIN must be {min_pin()} to 8 digits.")
        if act == "add" and name in TEACHERS: return flash(err=f"{name} already exists.")
        if act == "reset" and name not in TEACHERS: return flash(err="Teacher not found.")
        TEACHERS[name] = generate_password_hash(pin, method=HASH_METHOD); save_teachers(TEACHERS)
        return flash(msg=f"{name}: saved.")
    if act == "delete" and name in TEACHERS:
        del TEACHERS[name]; save_teachers(TEACHERS)
        return flash(msg=f"{name} removed.")
    return flash(err="Nothing changed.")

@app.route("/admin/pin", methods=["POST"])
@need_admin
def admin_pin():
    pin, pin2 = request.form.get("pin", ""), request.form.get("pin2", "")
    if len(pin) < 6 or pin != pin2:
        return flash(err="The admin PIN needs at least 6 characters, and both boxes must match.")
    s = load_settings(); s["admin_hash"] = generate_password_hash(pin, method=HASH_METHOD); save_settings(s)
    return flash(msg="Admin PIN changed.")

@app.route("/admin/settings", methods=["POST"])
@need_admin
def admin_settings():
    s = load_settings()
    s["duplex_reverse"] = request.form.get("rev") == "1"
    s["duplex_rotate"] = request.form.get("rot") == "1"
    s["duplex_hint"] = request.form.get("hint", "").strip()[:300] or DEFAULTS["duplex_hint"]
    save_settings(s)
    return flash(msg="Both-sides settings saved.")

def font(size):
    try: return ImageFont.load_default(size=size)
    except TypeError: return ImageFont.load_default()

@app.route("/admin/test_print", methods=["POST"])
@need_admin
def admin_test_print():
    pr = get_printer(True)
    page = Image.new("RGB", (1240, 1754), "white"); d = ImageDraw.Draw(page)
    d.text((100, 200), "School Smart Print", fill="black", font=font(90))
    d.text((100, 400), "Test page", fill="black", font=font(90))
    d.text((100, 700), "Printer: " + (pr.get("name") or "Windows default"), fill="black", font=font(50))
    d.text((100, 800), datetime.now().strftime("%d-%m-%Y %H:%M"), fill="black", font=font(50))
    path = os.path.join(UP, uuid.uuid4().hex[:8] + ".pdf"); page.save(path, "PDF", resolution=150)
    return jsonify(id=queue_job(path, "Test page", 1, False))

@app.route("/admin/test_duplex", methods=["POST"])
@need_admin
def admin_test_duplex():
    pages = []
    for k in range(1, 5):
        for side in ("FRONT", "BACK"):
            im = Image.new("RGB", (1240, 1754), "white"); d = ImageDraw.Draw(im)
            d.polygon([(620, 60), (500, 240), (740, 240)], fill="black")      # arrow = top of the page
            d.text((120, 400), f"SHEET {k}", fill="black", font=font(200))
            d.text((120, 800), side, fill="black", font=font(200))
            d.text((120, 1300), "The arrow points to the top of the page", fill="black", font=font(45))
            pages.append(im)
    path = os.path.join(UP, uuid.uuid4().hex[:8] + ".pdf")
    pages[0].save(path, "PDF", save_all=True, append_images=pages[1:], resolution=150)
    return jsonify(id=submit(path, "Both-sides test", 1, False, "long", get_printer(), manual=True))

# ---------- cloud link (Vercel): the school PC fetches print jobs from the website ----------
cloud_state = {"ok": False, "last": 0, "error": "Not set up", "jobs": 0}
linked = {}          # local job id -> {"cid": website job id, "sent": last status sent}

def cloud_conf():
    s = load_settings()
    return (s.get("cloud_url") or "").rstrip("/"), s.get("cloud_key") or ""

def cloud_call(method, path, body=None, timeout=25):
    url, key = cloud_conf()
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url + path, data=data, method=method,
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        return r.status, (json.loads(raw) if raw else {})

def blob_url_ok(u):
    """Only download from Vercel Blob (or the website itself) - never from arbitrary addresses."""
    try: h = urlparse(u).hostname or ""
    except ValueError: return False
    site = urlparse(cloud_conf()[0]).hostname or ""
    return h.endswith("blob.vercel-storage.com") or bool(site and h == site)

def cloud_fetch(entry, dest):
    with open(dest, "wb") as out:
        for u in entry["chunks"]:
            if not blob_url_ok(u): raise ValueError("The file came from an unexpected address.")
            with urllib.request.urlopen(u, timeout=60) as r: shutil.copyfileobj(r, out)

def cloud_report(cid, status, second=""):
    try: cloud_call("POST", "/api/agent/update", {"id": cid, "status": status, "second": second})
    except Exception: pass

def process_cloud_job(job):
    cid, kind = job["id"], job.get("type")
    _ctx.t = job.get("teacher") or "?"
    try:
        if kind == "second":
            d = pending.pop(job.get("gid", ""), None)
            if not d or d["teacher"] != _ctx.t:
                return cloud_report(cid, "error: The second side is no longer available. Please print again.")
            if job.get("cancel"):
                rm(d["path"]); return cloud_report(cid, "cancelled")
            lid = queue_job(d["path"], d["name"] + " (second side)", 1, d["color"])
            linked[lid] = {"cid": cid, "sent": ""}; return
        pr = get_printer()
        if pr.get("none"): return cloud_report(cid, "error: No default printer is set on the school PC.")
        if WIN and not find_sumatra(): return cloud_report(cid, "error: SumatraPDF.exe is missing on the school PC.")
        o = job.get("opts") or {}
        copies = max(1, min(int(o.get("copies", 1)), 50))
        color = o.get("mode") == "color" and pr.get("can_color") is not False
        def rot(v): return int(v) % 360 if str(v) in ("0", "90", "180", "270") else 0
        files = job.get("files") or []
        if kind == "id":
            if len(files) != 2: return cloud_report(cid, "error: Choose both photos.")
            paths = []
            out = os.path.join(UP, uuid.uuid4().hex[:8] + ".pdf")
            try:
                for f in sorted(files, key=lambda x: x.get("role") != "front"):
                    e = os.path.splitext(f["name"])[1].lower()
                    if e not in {".jpg", ".jpeg", ".png"}: return cloud_report(cid, "error: ID card photos must be JPG or PNG.")
                    p = os.path.join(UP, uuid.uuid4().hex[:8] + e); paths.append(p); cloud_fetch(f, p)
                try: cloud_call("POST", "/api/agent/ack", {"id": cid})
                except Exception: pass
                id_sheet(paths[0], paths[1], out, rot(o.get("rf", 0)), rot(o.get("rb", 0)), bool(o.get("enhance")))
            except Exception:
                rm(out); raise
            finally:
                for p in paths: rm(p)
            lid = queue_job(out, "ID card (front+back)", copies, color, "simplex" if pr.get("can_duplex") else None)
        else:
            if len(files) != 1: return cloud_report(cid, "error: Choose a file.")
            f = files[0]; name = f["name"]; ext = os.path.splitext(name)[1].lower()
            if ext not in ALLOWED: return cloud_report(cid, "error: Only PDF, JPG and PNG files can be printed.")
            p = os.path.join(UP, uuid.uuid4().hex[:8] + ext)
            try:
                cloud_fetch(f, p)
                try: cloud_call("POST", "/api/agent/ack", {"id": cid})
                except Exception: pass
                is_pdf = ext == ".pdf"
                p2 = to_pdf(p, rot(o.get("rotate", 0)), bool(o.get("enhance")), bool(o.get("crop")),
                            str(o.get("pages", ""))[:60] if is_pdf else "",
                            get_nup(str(o.get("nup", "1"))) if is_pdf else 1, not color)
            except Exception:
                rm(p); raise
            lid = submit(p2, name, copies, color, get_sides(o.get("sides")), pr)
        linked[lid] = {"cid": cid, "sent": ""}
    except ValueError as e:
        cloud_report(cid, "error: " + str(e)[:100])
    except ImportError:
        cloud_report(cid, "error: A needed library is missing on the school PC (pypdfium2).")
    except Exception:
        cloud_report(cid, "error: The file could not be read.")
    finally:
        _ctx.t = None

def cloud_sync_status():
    for lid, m in list(linked.items()):
        j = jobs.get(lid)
        if not j: linked.pop(lid, None); continue
        st = j["status"]
        sec = j.get("second") if (st == "printed" and j.get("second") in pending) else ""
        sig = f"{st}|{sec}"
        if sig != m["sent"]:
            cloud_call("POST", "/api/agent/update", {"id": m["cid"], "status": st, "second": sec}); m["sent"] = sig
        if (st == "printed" or st.startswith("error")) and not sec:
            linked.pop(lid, None)

def cloud_loop():
    n, busy_until, last_t, last_p = 0, 0, "", 0
    while True:
        url, key = cloud_conf()
        if not (url and key):
            cloud_state.update(ok=False, error="Not set up"); time.sleep(5); continue
        try:
            n += 1
            sig = json.dumps(TEACHERS, sort_keys=True)
            if sig != last_t or time.time() - last_p > 300:          # teachers + printer details
                p = dict(get_printer()); p["hint"] = load_settings()["duplex_hint"]
                p["no_sumatra"] = bool(WIN and not find_sumatra())
                cloud_call("POST", "/api/agent/sync", {"teachers": TEACHERS, "printer": p})
                last_t, last_p = sig, time.time()
            st, job = cloud_call("GET", "/api/agent/next" + ("?hb=1" if n % 5 == 1 else ""))
            if st == 200 and job.get("id"):
                busy_until = time.time() + 180; cloud_state["jobs"] += 1
                process_cloud_job(job)
            cloud_sync_status()
            cloud_state.update(ok=True, last=time.time(), error="")
        except urllib.error.HTTPError as e:
            cloud_state.update(ok=False, error=f"The website answered with error {e.code}" + (" - the key is wrong" if e.code == 401 else ""))
            time.sleep(10)
        except Exception as e:
            cloud_state.update(ok=False, error="Cannot reach the website (" + type(e).__name__ + ")"); time.sleep(10)
        time.sleep(2 if (time.time() < busy_until or linked) else 8)

threading.Thread(target=cloud_loop, daemon=True).start()

@app.route("/admin/cloud", methods=["POST"])
@need_admin
def admin_cloud():
    s = load_settings()
    try: s["cloud_url"] = clean_url(request.form.get("url", ""))
    except ValueError as e: return flash(err=str(e))
    key = request.form.get("key", "").strip()
    if key: s["cloud_key"] = key
    if not s["cloud_url"]: s["cloud_key"] = ""
    save_settings(s)
    return flash(msg="Saved. The school PC now takes print jobs from the website." if s["cloud_url"] else "Website link removed.")

@app.route("/admin/cloud_test", methods=["POST"])
@need_admin
def admin_cloud_test():
    url, key = cloud_conf()
    if not (url and key): return jsonify(error="Save the website address and the key first."), 400
    try: cloud_call("GET", "/api/agent/ping", timeout=15)
    except urllib.error.HTTPError as e:
        return jsonify(error="The website answered with error %d%s" % (e.code, " - the key does not match." if e.code == 401 else ".")), 400
    except Exception as e:
        return jsonify(error="Cannot reach the website (" + type(e).__name__ + ")."), 400
    return jsonify(ok=True)

@app.route("/admin/public_url", methods=["POST"])
@need_admin
def admin_public_url():
    s = load_settings()
    try: s["public_url"] = clean_url(request.form.get("url", ""))
    except ValueError as e: return flash(err=str(e))
    save_settings(s)
    return flash(msg="Permanent link saved. The QR code now uses it." if s["public_url"] else "Permanent link removed. The QR code uses this PC's address again.")

@app.route("/admin/test_link", methods=["POST"])
@need_admin
def admin_test_link():
    u = load_settings().get("public_url", "")
    if not u: return jsonify(error="Save the permanent link first."), 400
    import urllib.request
    try:
        with urllib.request.urlopen(u + "/ping", timeout=12) as r:
            ok = r.status == 200 and b"School Smart Print" in r.read(200)
    except Exception as e:
        return jsonify(error="The link did not answer. Check that the tunnel program is running (" + type(e).__name__ + ")."), 400
    if not ok: return jsonify(error="The link answered, but not from this program."), 400
    return jsonify(ok=True)

@app.before_request
def keep_admin_off_the_internet():
    if request.path.startswith("/admin") and is_proxied():
        return ("The administrator page can only be opened on the school PC or on the school WiFi, "
                "not through the public link.", 403)

@app.after_request
def safe_headers(r):
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["X-Frame-Options"] = "DENY"
    r.headers["Referrer-Policy"] = "no-referrer"
    if r.mimetype in ("text/html", "application/json"): r.headers["Cache-Control"] = "no-store"
    return r

# ---------- start-up ----------
def start_message():
    ip = local_ip(); lan = f"http://{ip}:{PORT}"; pub = load_settings().get("public_url", "")
    last = os.path.join(BASE, "last_ip.txt")
    old = open(last).read().strip() if os.path.exists(last) else ""
    with open(last, "w") as f: f.write(ip)
    try:
        import qrcode; qrcode.make(pub or lan).save(os.path.join(BASE, "school_qr.png"))
    except Exception: pass
    print("=" * 60); print(" School Smart Print is running")
    if pub: print(" Permanent link (any network):", pub)
    if load_settings().get("cloud_url"): print(" Website link: print jobs are taken from", load_settings()["cloud_url"])
    print(" On the school WiFi:", lan)
    print(" Administrator page: http://localhost:%d/admin" % PORT)
    print(" Keep this window open (you can minimise it)."); print("=" * 60)
    if not load_settings()["admin_hash"]:
        print(" First run: opening the setup page...")
        threading.Timer(2, webbrowser.open, [f"http://localhost:{PORT}/admin"]).start()
    elif not pub and ip != old:
        print(" The address changed - opening the QR page to print.")
        threading.Timer(2, webbrowser.open, [f"http://localhost:{PORT}/qr"]).start()

if __name__ == "__main__":   # keep this block at the very bottom
    for name in os.listdir(UP):            # clear leftovers from a crash (privacy)
        rm(os.path.join(UP, name))
    start_message()
    try:
        from waitress import serve
    except ImportError:
        app.run(host="0.0.0.0", port=PORT)
    else:
        serve(app, host="0.0.0.0", port=PORT, threads=6)
