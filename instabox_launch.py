#!/usr/bin/env python3
"""Start the InstaBox encode from a links URL and exit. Generated from colab_instabox_links_v3.ipynb."""
import os, re, sys, time, pathlib, json, shlex, subprocess, base64, urllib.request, urllib.parse, datetime as dt

def env(name, default):
    """Environment variable first, then the Buildkite settings form, then the default."""
    if name in os.environ:
        return os.environ[name]
    if os.environ.get("BUILDKITE"):
        key = name.lower().replace("_", "-")
        r = subprocess.run(["buildkite-agent", "meta-data", "get", key, "--default", default],
                           capture_output=True, text=True, check=True)
        return r.stdout.strip()
    return default


def flag(name, default):
    return env(name, str(default)).strip().lower() in ("1", "true", "yes")


def optional(name, default):
    """'none' in the form means: leave this setting off."""
    v = env(name, default).strip()
    return "" if v.lower() == "none" else v


LINKS_URL = env("LINKS_URL", "")
IB_API_KEY = os.environ.get("IB_API_KEY", "")          # Buildkite secret, never stored in the repo
SANDBOX = env("SANDBOX", "m_agrhaappqbwyoczocraiaqyybq")
VM_TEMPLATE = ""
MAX_HOURS = int(env("MAX_HOURS", "12"))
CRF = env("CRF", "20")
PRESET = optional("PRESET", "none")
MAXRATE = optional("MAXRATE", "1100k")
BUFSIZE = optional("BUFSIZE", "2500k")
SCALE = env("SCALE", "1280:720")
SKIP_TEST = flag("SKIP_TEST", False)
AUTO_CRF = not SKIP_TEST
TARGET_KBPS = int(env("TARGET_KBPS", "990"))
TEST_CRFS = env("TEST_CRFS", "23,24,25,26").replace(",", " ").split()
TEST_VERIFY = flag("TEST_VERIFY", True)
COMPARE_EACH = flag("COMPARE_EACH", True)
FALLBACK_CRF = env("FALLBACK_CRF", "25")
SAMPLE_CLIP, SAMPLE_STEP, SAMPLE_MAX_SECS = 10, 60, 600
TEST_USE_CAP = flag("TEST_USE_CAP", False)
NAME_FROM_SERVER = flag("NAME_FROM_SERVER", True)
DOWNLOAD_PARALLEL = int(env("DOWNLOAD_PARALLEL", "15"))
MIN_FREE_GB = float(env("MIN_FREE_GB", "6"))
LIMIT = int(env("LIMIT", "0"))
START_CLEAN = flag("START_CLEAN", False)
WATCH = flag("WATCH", False)
LINKS_FILE = "movies.txt"
DEST_DIR = "out"
EXTS = {".mp4", ".mov", ".avi", ".mkv", ".flv", ".wmv", ".webm", ".mpeg", ".mpg"}

def looks_like_links(text):
    return not text.lstrip().startswith("<") and re.search(r"https?://", text) is not None


def browser_download(url):
    """For download pages built with JavaScript: open the page and press its Download button."""
    subprocess.run([sys.executable, "-m", "playwright", "install", "--with-deps", "chromium"], check=True)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(accept_downloads=True)
        page.goto(url, wait_until="networkidle", timeout=60000)
        with page.expect_download(timeout=60000) as info:
            page.get_by_text(re.compile("download", re.I)).and_(page.locator("a, button")).first.click()
        text = pathlib.Path(info.value.path()).read_text(encoding="utf-8-sig")
        browser.close()
    return text


def fetch_links_text():
    if not LINKS_URL:
        sys.exit("No links URL given.")
    req = urllib.request.Request(LINKS_URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        text = resp.read().decode("utf-8-sig", "replace")
    if not looks_like_links(text):
        text = browser_download(LINKS_URL)
    if not looks_like_links(text):
        sys.exit("That URL did not give a list of links. Use a direct link to the .txt file.")
    return text


WORK = "/data/home/work"
_sp = pathlib.Path(LINKS_FILE).parent
_base = _sp if _sp.exists() else pathlib.Path("/content")
LOG = _base / "instabox_log.txt"
STATE = _base / "instabox_batch.json"
NAME_CACHE = _base / "instabox_names.json"
LOGS_DIR = pathlib.Path(DEST_DIR) / "logs"          # downloaded VM logs go here, next to the videos
IDLE_STATES = ("stopped", "stopping", "paused", "suspended", "archived")
_NOISE = re.compile(r"cannot wake|wake_vm|ensure_running|waiting for the sandbox to start", re.I)   # never kept in saved logs

def log(msg):
    if _NOISE.search(str(msg)): return
    try:
        with open(LOG, "a") as fh: fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {msg}\n")
    except Exception: pass
def natkey(s): return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(s))]
def load_state():
    try: return json.loads(STATE.read_text())
    except Exception: return None
def batch_tag(st=None, vmid=""):
    t = (st or {}).get("launched")
    return time.strftime("%Y%m%d_%H%M%S", time.localtime(t)) if t else f"{vmid[:8]}_{time.strftime('%Y%m%d_%H%M%S')}"

JOB_SH = r"""#!/bin/bash
exec > /data/home/work/job.log 2>&1
SUDO=""; [ "$(id -u)" != "0" ] && SUDO="sudo"
mkdir -p /data/home/work/in /data/home/work/out /data/home/work/tmp /data/home/work/status
( sleep __MAXSEC__; $SUDO poweroff ) &                   # watchdog
set -x
export DEBIAN_FRONTEND=noninteractive
export THREADS=$(nproc) CRF=__CRF__ PRESET=__PRESET__ MAXRATE=__MAXRATE__ BUFSIZE=__BUFSIZE__ SCALE=__SCALE__
export TARGET_KBPS=__TARGET__ CRFS=__TESTCRFS__ SAMPLE_CLIP=__CLIP__ SAMPLE_STEP=__STEP__ SAMPLE_MAX_SECS=__MAXS__
export TEST_MAXRATE=__TMAX__ TEST_BUFSIZE=__TBUF__ TEST_VERIFY=__VERIFY__ COMPARE_EACH=__COMPARE__ FALLBACK_CRF=__FALLBACK__
export DL_PARALLEL=__DLPAR__ MIN_FREE_GB=__MINFREE__
$SUDO apt-get update -qq && $SUDO apt-get install -y -qq ffmpeg python3 python3-pip curl
( $SUDO pip3 install -q --break-system-packages gdown || $SUDO pip3 install -q gdown || true )
python3 /data/home/work/encode.py
sync
$SUDO poweroff || $SUDO systemctl poweroff || $SUDO shutdown -h now      # stop compute; the disk (with the results) is kept
sleep 60; $SUDO poweroff -f                              # last resort if the clean shutdown hung
"""
def make_script():
    auto = bool(AUTO_CRF and TARGET_KBPS)
    return (JOB_SH.replace("__MAXSEC__", str(MAX_HOURS * 3600))
                  .replace("__CRF__", shlex.quote(str(CRF))).replace("__PRESET__", shlex.quote(PRESET))
                  .replace("__MAXRATE__", shlex.quote(MAXRATE)).replace("__BUFSIZE__", shlex.quote(BUFSIZE))
                  .replace("__SCALE__", shlex.quote(SCALE))
                  .replace("__TARGET__", shlex.quote(str(TARGET_KBPS) if auto else ""))
                  .replace("__TESTCRFS__", shlex.quote(" ".join(map(str, TEST_CRFS))))
                  .replace("__CLIP__", str(SAMPLE_CLIP)).replace("__STEP__", str(SAMPLE_STEP)).replace("__MAXS__", str(SAMPLE_MAX_SECS))
                  .replace("__TMAX__", shlex.quote(MAXRATE if TEST_USE_CAP else "")).replace("__TBUF__", shlex.quote(BUFSIZE if TEST_USE_CAP else ""))
                  .replace("__VERIFY__", "1" if TEST_VERIFY else "0").replace("__COMPARE__", "1" if COMPARE_EACH else "0")
                  .replace("__FALLBACK__", shlex.quote(str(FALLBACK_CRF)))
                  .replace("__DLPAR__", str(max(1, int(DOWNLOAD_PARALLEL)))).replace("__MINFREE__", str(MIN_FREE_GB)))

# ---------- links file + file names ----------
def _clean(n):
    n = urllib.parse.unquote(n).strip().strip('"\'')
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", n).strip(" .")
def _from_fragment(url):
    f = _clean(urllib.parse.urlparse(url).fragment)
    return f if f and pathlib.Path(f).suffix.lower() in EXTS else ""
def parse_link_line(s):
    """'link' or 'Name.mp4 | link' -> {name, url}, else None"""
    s = s.strip()
    if s.startswith(("http://", "https://")): return {"name": _from_fragment(s), "url": s}
    if "|" in s and s.split("|", 1)[1].strip().startswith(("http://", "https://")):
        n_, u_ = (x.strip() for x in s.split("|", 1)); return {"name": n_, "url": u_}
    return None

def server_filename(url):
    """File name from the video's SERVER: Content-Disposition, else the last part of the (redirected) URL, else the #name in the link. '' if none."""
    hdr = {"User-Agent": "Mozilla/5.0"}
    for method, extra in (("HEAD", {}), ("GET", {"Range": "bytes=0-0"})):
        try:
            req = urllib.request.Request(url, method=method, headers={**hdr, **extra})
            with urllib.request.urlopen(req, timeout=20) as resp:
                cd = resp.headers.get("Content-Disposition", "") or ""
                m = (re.search(r"filename\*\s*=\s*[^']*'[^']*'([^;]+)", cd, re.I) or re.search(r'filename\s*=\s*"([^"]+)"', cd, re.I)
                     or re.search(r"filename\s*=\s*([^;]+)", cd, re.I))
                if m and _clean(m.group(1)): return _clean(m.group(1))
                last = _clean(pathlib.PurePosixPath(urllib.parse.urlparse(resp.geturl()).path).name)
                if last and pathlib.Path(last).suffix.lower() in EXTS: return last
                break
        except Exception:
            continue
    return _from_fragment(url)

def read_links():
    """LINKS_FILE -> [{name, url}]. Layout: NAME on one line, its LINK on the next. Also: 'Name | link', or just a link. # = comment."""
    p = pathlib.Path(LINKS_FILE)
    if not p.exists():
        print(f"links file not found: {p}"); return []
    out, pending = [], ""
    for raw in p.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"): continue
        d = parse_link_line(line)
        if d:
            if d["name"] == "" or line.startswith(("http://", "https://")): d["name"] = pending or d["name"]
            out.append(d); pending = ""
        else:
            if pending: print(f"SKIPPED (name without a link): {pending[:60]}")
            pending = line
    if pending: print(f"SKIPPED (name without a link): {pending[:60]}")
    return out

def finalize_names(items, taken=()):
    """Give every item {name, stem}. Name = the server's file name (NAME_FROM_SERVER), else the name from the file, else video_NNN.
    Stems are made unique (also against `taken`). Server answers are cached per URL."""
    try: cache = json.loads(NAME_CACHE.read_text())
    except Exception: cache = {}
    out, seen = [], set(taken)
    for r in items:
        nm = ""
        if r.get("url") and NAME_FROM_SERVER:
            nm = cache.get(r["url"]) or server_filename(r["url"])
            if nm: cache[r["url"]] = nm
        nm = re.sub(r"[\\/]", "_", nm or r.get("name") or f"video_{len(seen) + 1:03d}")
        if pathlib.Path(nm).suffix.lower() not in EXTS: nm += ".mp4"
        stem, suf = pathlib.Path(nm).stem, pathlib.Path(nm).suffix
        base, n = stem, 1
        while stem in seen: n += 1; stem = f"{base}_{n}"
        seen.add(stem)
        out.append({**r, "name": stem + suf, "stem": stem})
    try: NAME_CACHE.write_text(json.dumps(cache, indent=1))
    except Exception: pass
    return out

# ---------- sandbox helpers ----------
def wake_vm(vmid, max_wait=1800):
    """Start / resume the sandbox and wait until it is ready (free-plan limits and cooldowns are waited out quietly; nothing is logged)."""
    t0, n = time.time(), 0
    while True:
        try:
            return client.machines.ensure_running(vmid)
        except Exception as e:
            n += 1
            if time.time() - t0 > max_wait: raise
            wait = min(max(int(getattr(e, "retry_after", None) or 60), 20), 600)
            if n == 1 or n % 5 == 0: print(f"waiting for the sandbox to start ({wait}s) ...")
            time.sleep(wait)

def stop_vm(vmid):
    try:
        s_ = client.machines.get(vmid).state
        if s_ in ("stopped", "stopping", "deleted", "deleting"): return f"VM state: {s_} (nothing to stop)"
        client.machines.stop(vmid, wait=True, timeout=300)
        return "VM stopped: compute has stopped, the disk is kept"
    except Exception as e:
        return "stop FAILED: " + str(e)[:200]

def job_running(vmid):
    try:
        r = client.machines.exec(vmid, 'pgrep -f "[b]ash %s/job.sh" >/dev/null && echo JOB_BUSY || echo JOB_IDLE' % WORK, timeout=30)
        return "JOB_BUSY" in (r.stdout or "")
    except Exception: return False

def vmx(vmid, cmd, tries=3, timeout=120):
    txt = ""
    for _ in range(tries):
        try:
            wake_vm(vmid)
            r = client.machines.exec(vmid, cmd, timeout=timeout)
            txt = (r.stdout or "") + (r.stderr or "") + f"\n[exit {r.exit_code}]"
            break
        except Exception as e:
            txt = "EXEC ERROR " + str(e)[:300]; time.sleep(10)
    print(txt); print("-" * 30); return txt

def upload_local(vmid, local, name, chunk=2 * 1024 * 1024):
    """Copy a Colab/Drive file onto the sandbox as in/<name>, in resumable base64 chunks through exec (needs nothing but the exec API)."""
    q = shlex.quote; size = os.path.getsize(local)
    dst, tmp = f"{WORK}/in/{name}", f"{WORK}/tmp/{name}.upload"
    r = client.machines.exec(vmid, f"mkdir -p {WORK}/in {WORK}/tmp; stat -c %s {q(dst)} 2>/dev/null || echo 0", timeout=60)
    if (r.stdout or "").strip().splitlines()[-1:] == [str(size)] and size > 0:
        print(f"already on the sandbox: {name}"); return
    client.machines.exec(vmid, f": > {q(tmp)}", timeout=60)
    sent, t0 = 0, time.time()
    with open(local, "rb") as fh:
        while True:
            b = fh.read(chunk)
            if not b: break
            for attempt in range(5):
                try:
                    r = client.machines.exec(vmid, f"truncate -s {sent} {q(tmp)} && base64 -d >> {q(tmp)}",
                                             stdin=base64.b64encode(b).decode(), timeout=300)
                    if r.exit_code == 0: break
                except Exception as e:
                    err = str(e)[:100]
                time.sleep(3)
            else:
                raise RuntimeError(f"upload of {name} failed at {sent / 1e6:.0f} MB")
            sent += len(b)
            if (sent // chunk) % 10 == 0: print(f"  uploading {name}: {sent / 1e6:.0f}/{size / 1e6:.0f} MB ({sent / 1e6 / max(time.time() - t0, 1):.1f} MB/s)")
    r = client.machines.exec(vmid, f"test $(stat -c %s {q(tmp)}) -eq {size} && mv {q(tmp)} {q(dst)} && echo UPLOAD_OK", timeout=120)
    if "UPLOAD_OK" not in (r.stdout or ""): raise RuntimeError(f"upload of {name}: size mismatch on the sandbox")
    print(f"uploaded {name} ({size / 1e6:.0f} MB)")

ENCODE_PY = r'''import os, re, sys, time, json, pathlib, subprocess, datetime, threading, shutil

W = pathlib.Path("/data/home/work")
for d in ("in", "out", "tmp", "status"): (W / d).mkdir(parents=True, exist_ok=True)
(W / "tmp" / ".w").write_text("x"); (W / "tmp" / ".w").unlink()      # fail loudly in job.log if /data/home/work is not writable
(W / "queue.ok").write_text("1")                                     # tells Colab this job accepts videos added while it runs

NAMES, URLS = [], {}
DL_PAR = max(1, int(os.environ.get("DL_PARALLEL", "1")))          # how many videos are downloaded at the same time
MIN_FREE = float(os.environ.get("MIN_FREE_GB", "6")) * 1e9          # no NEW download starts below this much free disk
dl_failed, _pool, Q, QLOCK, _queued = {}, [], [], threading.Lock(), set()
CRF, PRESET = os.environ.get("CRF", "25"), os.environ.get("PRESET", "")          # empty PRESET = ffmpeg default
MAXRATE, BUFSIZE, SCALE = os.environ.get("MAXRATE", ""), os.environ.get("BUFSIZE", ""), os.environ.get("SCALE", "1280:720")
OPT_PRESET = ["-preset", PRESET] if PRESET else []
OPT_RATE = ["-maxrate", MAXRATE, "-bufsize", BUFSIZE] if MAXRATE else []             # empty MAXRATE = no cap
THREADS = os.environ.get("THREADS", "4")
AUTO = bool(os.environ.get("TARGET_KBPS", "").strip())              # per-video CRF test on?
FALLBACK = os.environ.get("FALLBACK_CRF", "25")
GRACE = 60                                                          # seconds the job waits at the very end for videos added to the queue

# ---- logging: encode.log = EVERYTHING (status updates, every ffmpeg line, probes, downloads),
# ---- events.log = key events only (downloads, CRF tests, every finished encode with its bitrate).
def _w(name, msg):
    try:
        with open(W / name, "a") as fh:
            fh.write(f"{datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} | {msg}\n")
    except OSError: pass
def ev(msg):
    print(msg, flush=True); _w("events.log", msg); _w("encode.log", msg)
VID_RE = re.compile(r"video:\s*(\d+)\s*kB")                # ffmpeg summary line: video:1234kB audio:...
FR_RE = re.compile(r"frame=\s*(\d+)")                      # ffmpeg stats line: frame= 1234

def status(stem, msg):
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{stem[:30]}] {msg}", flush=True); _w("encode.log", f"[{stem[:30]}] {msg}")
    tmp = W / "status" / f".{stem}.tmp"
    tmp.write_text(f"{ts} | {msg}")
    os.replace(tmp, W / "status" / f"{stem}.txt")      # atomic, so readers never see half a line

def probe(src):
    j = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=nb_frames,avg_frame_rate,r_frame_rate,duration:format=duration", "-of", "json", str(src)]))
    st, fm = j["streams"][0], j["format"]
    dur = float(fm.get("duration") or st.get("duration") or 0)
    def fr(s):
        try:
            a, b = s.split("/"); return float(a) / float(b) if float(b) else 0.0
        except Exception: return 0.0
    fps = fr(st.get("avg_frame_rate", "0/0")) or fr(st.get("r_frame_rate", "0/0")) or 24.0
    try: nb = int(st.get("nb_frames"))
    except Exception: nb = int(dur * fps)
    return dur, nb

def run_ffmpeg(cmd, stem, tag):
    # Progress = frame counter / total frames. EVERY ffmpeg line goes to encode.log (the stats line every 30 s).
    s30 = stem[:30]
    try: dur, total = probe(cmd[cmd.index("-i") + 1])
    except Exception as e:
        dur, total = 0.0, 0; _w("encode.log", f"[{s30}] ffprobe failed: {str(e)[-150:]}")
    _w("encode.log", f"[{s30}] ffprobe | duration {dur:.1f}s | {total} frames")
    outp = pathlib.Path(cmd[-1])
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    tail, buf, posted = [], "", [0.0]
    info = {"kbps": None, "secs": None, "vkb": None}
    cur, hist, S = {"frame": 0}, [], {"stats": "", "logged": 0.0}
    def post():
        now = time.time(); fr_ = cur["frame"]
        hist.append((now, fr_)); hist[:] = [h for h in hist if now - h[0] <= 90]
        fps = (hist[-1][1] - hist[0][1]) / (hist[-1][0] - hist[0][0]) if len(hist) > 1 and hist[-1][0] > hist[0][0] else 0.0
        pct = f"{fr_ / total * 100:.1f}% | " if total else ""
        eta = f" | ETA {(total - fr_) / fps / 60:.0f} min" if total and fps > 0.5 else ""
        try: mb = outp.stat().st_size / 1e6
        except OSError: mb = 0.0
        status(stem, f"{tag}encoding | {pct}frame {fr_}/{total or '?'} | {fps:.0f} fps{eta} | out {mb:.0f} MB")
    def handle(p):
        p = p.strip()
        if not p: return
        tail.append(p)
        m = VID_RE.search(p)
        if m: info["vkb"] = int(m.group(1))
        if p.startswith("frame="):
            S["stats"] = p
            m = FR_RE.search(p)
            if m: cur["frame"] = int(m.group(1))
            if time.time() - S["logged"] > 30:
                S["logged"] = time.time(); _w("encode.log", f"[{s30}] ffmpeg | {p}")
        else:
            _w("encode.log", f"[{s30}] ffmpeg | {p}")
    while True:
        chunk = os.read(proc.stderr.fileno(), 4096)
        if not chunk: break
        buf += chunk.decode("utf-8", "replace")
        parts = re.split(r"[\r\n]", buf); buf = parts.pop()
        for p in parts: handle(p)
        del tail[:-30]
        if tail and time.time() - posted[0] > 20:
            posted[0] = time.time(); post()
    handle(buf)
    rc = proc.wait()
    if S["stats"]: _w("encode.log", f"[{s30}] ffmpeg last stats | {S['stats']}")
    if rc != 0:
        raise RuntimeError("ffmpeg: " + " | ".join(tail[-4:]))
    _w("encode.log", f"[{s30}] ffmpeg finished OK (exit 0)")
    if dur:                                   # real numbers from the real length, not ffmpeg's clock
        info["secs"] = dur
        try: info["kbps"] = outp.stat().st_size * 8 / 1000 / dur
        except OSError: pass
    return info

def run_dl(cmd, stem, tag, part):
    # gdown / curl print their progress to stderr, ending in \r; keep the latest line and show the size so far
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    last, tail, buf, posted = "", [], "", 0.0
    while True:
        chunk = os.read(proc.stderr.fileno(), 4096)
        if not chunk: break
        buf += chunk.decode("utf-8", "replace")
        parts = re.split(r"[\r\n]", buf); buf = parts.pop()
        for p in parts:
            if p.strip(): last = p.strip(); tail.append(last)
        tail = tail[-10:]
        if time.time() - posted > 30:
            posted = time.time()
            try: gb = part.stat().st_size / 1e9
            except OSError: gb = 0.0
            status(stem, f"{tag}downloading | {gb:.2f} GB | {last[-80:]}")
    rc = proc.wait()
    _w("encode.log", f"[{stem[:30]}] {cmd[0]} exit {rc} | " + (tail[-1][-150:] if tail else ""))
    if rc != 0:
        raise RuntimeError((" | ".join(tail[-3:]) or f"exit {rc}")[-200:])

def download(name, stem, tag):
    # fetch the video from its link into in/ (a file already there, e.g. uploaded from Colab, is never downloaded again)
    dst = W / "in" / name
    if dst.exists(): return
    url = URLS.get(name)
    if not url: raise RuntimeError("no link for " + name + " and it was not uploaded")
    part = W / "tmp" / (name + ".part")
    m = re.search(r"(?:/d/|[?&]id=)([-\w]{20,})", url)
    if "google.com" in url and m:
        fid = m.group(1)
        tries = [["gdown", f"https://drive.google.com/uc?id={fid}", "-O", str(part)],
                 ["curl", "-L", "--fail", "-#", "-o", str(part), f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t"]]
    else:
        tries = [["curl", "-L", "--fail", "-#", "-o", str(part), url]]
    err = ""
    for cmd in tries:
        part.unlink(missing_ok=True)
        status(stem, f"{tag}downloading | starting ({cmd[0]})")
        try:
            run_dl(cmd, stem, tag, part)
            if part.stat().st_size < 1_000_000:
                raise RuntimeError("downloaded file is tiny (link not shared with everyone, or Drive quota exceeded?)")
            status(stem, f"{tag}downloaded {part.stat().st_size / 1e9:.2f} GB, waiting for its turn to encode")
            os.replace(part, dst)
            ev(f"DOWNLOADED {name} | {dst.stat().st_size / 1e9:.2f} GB")
            return
        except Exception as e:
            err = str(e)[-200:]
            part.unlink(missing_ok=True)
    raise RuntimeError("download failed: " + err)

# ---- queue: files.txt / links.tsv are re-read all the time, so videos added from Colab while the job runs are picked up ----
def refresh():
    try: names = [n for n in (W / "files.txt").read_text().splitlines() if n.strip()]
    except OSError: names = []
    try:
        for l in (W / "links.tsv").read_text().splitlines():
            if "\t" in l:
                k, v = l.split("\t", 1)
                if v.strip(): URLS[k] = v.strip()
    except OSError: pass
    new = [n for n in names if n not in NAMES]
    NAMES.extend(new)
    return new

def enqueue_downloads(names):
    with QLOCK:
        for n in names:
            if n not in _queued: _queued.add(n); Q.append(n)

def worker():
    while True:
        with QLOCK: name = Q.pop(0) if Q else None
        if name is None: time.sleep(3); continue
        stem = pathlib.PurePosixPath(name).stem
        if (W / "out" / f"{stem}.mkv").exists() or (W / "in" / name).exists(): continue
        while shutil.disk_usage(W).free < MIN_FREE:
            status(stem, "queued | waiting for free disk space"); time.sleep(20)
        try: download(name, stem, "")
        except Exception as e:
            dl_failed[name] = str(e)[-250:]; status(stem, "FAILED " + dl_failed[name]); ev(f"DOWNLOAD FAILED {name} | {dl_failed[name]}")

def ensure_pool():
    if _pool: return
    ev(f"DOWNLOADS START | {DL_PAR} at a time, in list order")
    for _ in range(DL_PAR):
        t = threading.Thread(target=worker, daemon=True); t.start(); _pool.append(t)

# ---- CRF: forced (crf.txt) > per-video test result (crf_map.json) > test now > fallback ----
def forced_crf():
    try: return (W / "crf.txt").read_text().strip() or None
    except OSError: return None
def load_json(n):
    try: return json.loads((W / n).read_text())
    except Exception: return {}
def load_map():
    return load_json("crf_map.json")

def crf_for(name, stem, tag):
    f = forced_crf()
    if f: return f
    if not AUTO: return CRF
    mp = load_map()
    if name in mp: return str(mp[name])
    batch = load_json("batches.json").get(name, "default")     # only ONE video per batch is tested
    done_ = load_json("crf_batch.json")
    if batch in done_:
        ev(f"{tag}CRF {done_[batch]['crf']} for {name} | reused from the test of {done_[batch]['from']}")
        return done_[batch]["crf"]
    status(stem, tag + "testing | CRF test starting")
    (W / "cur_test.txt").write_text(name)
    env = dict(os.environ, TEST_NAME=name, TEST_STEM=stem, TEST_TAG=tag)
    try: subprocess.run(["python3", str(W / "test_crf.py")], env=env)
    finally:
        try: (W / "cur_test.txt").unlink()
        except OSError: pass
    f = forced_crf()                          # the test may have been skipped from Colab (cell 4c)
    if f: return f
    mp = load_map()
    if name in mp:
        done_[batch] = {"crf": str(mp[name]), "from": name}
        tmp = W / "tmp" / ".crf_batch.tmp"
        tmp.write_text(json.dumps(done_)); os.replace(tmp, W / "crf_batch.json")
        return str(mp[name])
    ev(f"{tag}CRF TEST FAILED for {name} | using fallback CRF {FALLBACK}")
    return FALLBACK

def process(i, name):
    stem = pathlib.PurePosixPath(name).stem
    tag = f"[{i}/{len(NAMES)}] "
    src, tmp, out = W / "in" / name, W / "tmp" / f"{stem}.mkv", W / "out" / f"{stem}.mkv"
    if out.exists():
        try: old = (W / "status" / f"{stem}.txt").read_text()
        except OSError: old = ""
        if "| done" not in old: status(stem, "done")
        return
    try:
        ensure_pool()
        while True:                      # get every download in before encoding (unless the disk fills up first)
            waiting = [n for n in NAMES if n not in dl_failed and not (W / "in" / n).exists()
                       and not (W / "out" / f"{pathlib.PurePosixPath(n).stem}.mkv").exists()]
            if not waiting or (src.exists() and shutil.disk_usage(W).free < MIN_FREE): break
            time.sleep(5)
        while not src.exists():          # the background downloads bring the file
            if name in dl_failed: raise RuntimeError(dl_failed[name])
            time.sleep(5)
        crf = crf_for(name, stem, tag)
        status(stem, tag + "encoding | starting")
        cmd = ["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "info", "-stats",
               "-i", str(src), "-c:v", "libx265", *OPT_PRESET, "-map", "0",
               "-crf", crf, *OPT_RATE,
               "-scodec", "copy", "-vf", f"scale={SCALE}", "-threads", THREADS, str(tmp)]
        ev(f"{tag}ENCODE START {name} | CRF {crf} | " + " ".join(cmd))
        t0 = time.time()
        info = run_ffmpeg(cmd, stem, tag)
        secs = time.time() - t0
        in_b = src.stat().st_size
        os.replace(tmp, out)                  # only a finished file ever appears in out/
        out_b = out.stat().st_size
        src.unlink()                          # free disk for the next video
        vk = info["vkb"] * 1024 * 8 / 1000 / info["secs"] if info["vkb"] and info["secs"] else info["kbps"]
        tgt = os.environ.get("TARGET_KBPS", "").strip()
        short = f"video {vk:.0f} kb/s" if vk else "video ? kb/s"
        if vk and tgt: short += f" (target {tgt}, {(vk - float(tgt)) / float(tgt) * 100:+.1f}%)"
        short += f" | CRF {crf}"
        allk = f"{info['kbps']:.0f}" if info["kbps"] else "?"
        ev(f"{tag}ENCODED {name} | {short} | whole file {allk} kb/s | {in_b / 1e9:.2f} GB -> {out_b / 1e9:.2f} GB | took {secs / 60:.1f} min")
        status(stem, "done | " + short)
    except Exception as e:
        ev(f"{tag}FAILED {name} | {str(e)[-300:]}")
        status(stem, "FAILED " + str(e)[-300:])
        try: tmp.unlink()
        except FileNotFoundError: pass

ev(f"JOB START | CRF {CRF} (fallback {FALLBACK}) | per-video CRF test: {'ON, target ' + os.environ.get('TARGET_KBPS') + ' kb/s' if AUTO else 'OFF'} | preset {PRESET or 'default'} | maxrate {MAXRATE or 'none'} | scale {SCALE}")
ensure_pool()
done, idle = 0, 0
while True:
    new = refresh()
    if new:
        enqueue_downloads(new); idle = 0
        ev(f"QUEUE | {len(new)} video(s) added: " + ", ".join(new)[:300])
        for n in new:
            if not (W / "status" / f"{pathlib.PurePosixPath(n).stem}.txt").exists():
                status(pathlib.PurePosixPath(n).stem, "queued")
    if done < len(NAMES):
        process(done + 1, NAMES[done]); done += 1; idle = 0
    else:
        time.sleep(5); idle += 5
        if idle >= GRACE and not refresh(): break      # nothing new for GRACE seconds: finish
        # (a video added during the last moment is picked up by the next loop; if it is added after the job ended, cell 4e / 5 restarts the job)
ev("ALL DONE")
'''
TEST_PY = r'''import os, re, math, subprocess, time, pathlib, datetime, json, sys

W = pathlib.Path("/data/home/work")
CRFS = sorted(set(float(x) for x in os.environ["CRFS"].split()))
TARGET = float(os.environ["TARGET_KBPS"])
CLIP, STEP, MAXS = (float(os.environ[k]) for k in ("SAMPLE_CLIP", "SAMPLE_STEP", "SAMPLE_MAX_SECS"))
PRESET, MAXRATE, BUFSIZE = os.environ.get("PRESET", ""), os.environ.get("TEST_MAXRATE", ""), os.environ.get("TEST_BUFSIZE", "")
SCALE, THREADS = os.environ["SCALE"], os.environ["THREADS"]
DO_VERIFY = os.environ.get("TEST_VERIFY", "1") == "1"
COMPARE_EACH = os.environ.get("COMPARE_EACH", "1") == "1"
NAME = os.environ["TEST_NAME"]
STEM = os.environ.get("TEST_STEM") or pathlib.PurePosixPath(NAME).stem
TAG = os.environ.get("TEST_TAG", "")
BASE = CRFS[0]
src = W / "in" / NAME
BR_RE = re.compile(r"bitrate=\s*([\d.]+)\s*kbits/s")
VID_RE = re.compile(r"video:\s*(\d+)\s*kB")
TIME_RE = re.compile(r"time=(\d+):(\d+):([\d.]+)")

def now(): return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
def _w(name, msg):
    try:
        with open(W / name, "a") as fh: fh.write(f"{now()} | {msg}\n")
    except OSError: pass
def tlog(msg): _w("test.log", msg); _w("encode.log", f"[test {STEM[:30]}] " + msg)      # everything about the test
def ev(msg): print(msg, flush=True); _w("events.log", f"[test] {TAG}{msg}"); tlog(msg)   # key results
def status(msg):
    print(msg, flush=True); tlog(msg)
    tmp = W / "status" / f".{STEM}.tmp"
    tmp.write_text(f"{now()} | {TAG}testing | {msg}")
    os.replace(tmp, W / "status" / f"{STEM}.txt")

def duration(p):
    return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", str(p)]).decode().strip())

def encode(starts, clip, crf, tag):
    out = W / "tmp" / f"t{crf:g}.mkv"
    cmd = ["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "info", "-stats"]
    for t in starts: cmd += ["-ss", f"{t:.1f}", "-t", f"{clip:g}", "-i", str(src)]
    n = len(starts)
    graph = "".join(f"[{i}:v:0]" for i in range(n)) + f"concat=n={n}:v=1:a=0[c];[c]scale={SCALE}[v]"
    cmd += ["-filter_complex", graph, "-map", "[v]", "-an", "-c:v", "libx265"]
    if PRESET: cmd += ["-preset", PRESET]
    cmd += ["-crf", f"{crf:g}"]
    if MAXRATE: cmd += ["-maxrate", MAXRATE, "-bufsize", BUFSIZE]
    cmd += ["-threads", THREADS, str(out)]
    tlog("ffmpeg cmd: " + " ".join(cmd))
    t0 = time.time()
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    tail, buf, S = [], "", {"posted": 0.0, "logged": 0.0, "last": ""}
    info = {"kbps": None, "secs": None, "vkb": None}
    def handle(p):
        p = p.strip()
        if not p: return
        tail.append(p)
        m = BR_RE.search(p)
        if m: info["kbps"] = float(m.group(1))
        m = TIME_RE.search(p)
        if m: info["secs"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        m = VID_RE.search(p)
        if m: info["vkb"] = int(m.group(1))
        if p.startswith("frame="):
            S["last"] = p
            if time.time() - S["logged"] > 30: S["logged"] = time.time(); tlog("ffmpeg | " + p)
        else: tlog("ffmpeg | " + p)
    while True:
        chunk = os.read(proc.stderr.fileno(), 4096)
        if not chunk: break
        buf += chunk.decode("utf-8", "replace")
        parts = re.split(r"[\r\n]", buf); buf = parts.pop()
        for p in parts: handle(p)
        del tail[:-10]
        if S["last"] and time.time() - S["posted"] > 15:
            S["posted"] = time.time(); status(f"{tag} | {S['last']}")
    handle(buf)
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg: " + " | ".join(tail[-3:]))
    secs = time.time() - t0
    tlog("ffmpeg final: " + (S["last"] or " | ".join(tail[-2:])))
    kbps = info["kbps"]
    if kbps is None and info["vkb"] and info["secs"]:
        kbps = info["vkb"] * 1024 * 8 / 1000 / info["secs"]
    if kbps is None: raise RuntimeError("no bitrate found in the ffmpeg output")
    dur = info["secs"] or len(starts) * clip
    out.unlink(missing_ok=True)
    return kbps, secs, dur

def save_crf(final):
    p = W / "crf_map.json"
    try: m = json.loads(p.read_text())
    except Exception: m = {}
    m[NAME] = final
    tmp = W / "tmp" / ".crf_map.tmp"; tmp.write_text(json.dumps(m, indent=1)); os.replace(tmp, p)

def test_video():
    rows = []
    def add(row):
        rows.append(row); ev(row)
    TOTAL = duration(src)
    slope = None
    if not COMPARE_EACH:
        try: slope = float((W / "slope.txt").read_text())
        except Exception: slope = None
    nsteps = (len(CRFS) if slope is None else 0) + 1 + (1 if DO_VERIFY else 0)
    k = 0
    add(f"Video: {src.name} | length {TOTAL/60:.0f} min | target {TARGET:g} kb/s")
    if slope is None:                      # 1) comparison: 3 clips at 10/42/93 %, every test CRF -> bitrate change per CRF point
        cclip = min(30.0, TOTAL / 10)
        cstarts = [TOTAL * p / 100 for p in (10, 42, 93)]
        pts = []
        for crf in CRFS:
            k += 1
            kb, secs, _ = encode(cstarts, cclip, crf, f"compare CRF {crf:g} ({k}/{nsteps})")
            pts.append((crf, kb))
            add(f"CRF {crf:g}: {kb:.0f} kb/s (comparison, 3 x {cclip:g}s, {secs:.0f}s to encode)")
        if len(pts) < 2: raise RuntimeError("need at least 2 CRFs in TEST_CRFS")
        for (c1, k1), (c2, k2) in zip(pts, pts[1:]):
            add(f"Step {c1:g} -> {c2:g}: down {(k1 - k2) / k1 * 100:.2f}% | up {(k1 - k2) / k2 * 100:.2f}%")
        slope = math.log(pts[0][1] / pts[-1][1]) / (pts[-1][0] - pts[0][0])
        note = ""
        if not slope > 0: slope, note = math.log(1.15), " (comparison not usable, assumed 15% per CRF point)"
        add(f"Rate of change: {(1 - math.exp(-slope)) * 100:.2f}% less bitrate per CRF point{note}")
        if not COMPARE_EACH: (W / "slope.txt").write_text(str(slope))
    else:
        add(f"Reusing the rate of change of the first video: {(1 - math.exp(-slope)) * 100:.2f}% per CRF point")
    n_max = max(1, int(MAXS // CLIP))                 # 2) sample at the base CRF
    step = max(STEP, TOTAL / n_max)
    starts, pos = [], 0.0
    while pos + 1 < TOTAL and len(starts) < n_max:
        starts.append(pos); pos += step
    k += 1
    sk, ssecs, sdur = encode(starts, CLIP, BASE, f"sample CRF {BASE:g} ({k}/{nsteps})")
    add(f"CRF {BASE:g} sample ({len(starts)} clips x {CLIP:g}s every {step:.0f}s): {sk:.0f} kb/s | est. full encode {ssecs * TOTAL / sdur / 60:.0f} min")
    est = round(min(40.0, max(10.0, BASE + math.log(sk / TARGET) / slope)), 1)      # 3) estimate + verify
    add(f"Estimated CRF for {TARGET:g} kb/s: {est:g} (sample {sk:.0f} -> {TARGET:g} kb/s = {(TARGET / sk - 1) * 100:+.1f}%)")
    final = est
    if DO_VERIFY:
        k += 1
        vk, _, _ = encode(starts, CLIP, est, f"verify CRF {est:g} ({k}/{nsteps})")
        add(f"Verify CRF {est:g}: {vk:.0f} kb/s ({(vk - TARGET) / TARGET * 100:+.1f}% vs target)")
        final = round(min(40.0, max(10.0, est + math.log(vk / TARGET) / slope)), 1)
        add(f"Refined CRF after verify: {final:g}")
    add(f"Est. full video stream size at target: {TARGET * TOTAL / 8 / 1000:.0f} MB")
    add(f"CRF for {src.name} = {final:g}")
    return final, rows

try:
    if not src.exists(): raise RuntimeError("source video not found: " + str(src))
    final, rows = test_video()
    save_crf(final)
    (W / f"result_{STEM}.txt").write_text("\n".join(rows))
    status(f"test done, CRF {final:g}")
except Exception as e:
    ev("CRF TEST FAILED | " + str(e)[-300:])
    status("test failed, the fallback CRF will be used")
    sys.exit(1)
'''

os.makedirs("/content/ib", exist_ok=True)
pathlib.Path("/content/ib/encode.py").write_text(ENCODE_PY.lstrip("\n"))
pathlib.Path("/content/ib/test_crf.py").write_text(TEST_PY.lstrip("\n"))

def upload_scripts(vmid):
    for n, t in (("job.sh", make_script()), ("encode.py", ENCODE_PY.lstrip("\n")), ("test_crf.py", TEST_PY.lstrip("\n"))):
        client.files.write(vmid, f"{WORK}/{n}", t)

def start_job(vmid):
    """Start job.sh detached on the sandbox and VERIFY it stays running. Returns True / False."""
    SU = 'S=""; [ "$(id -u)" != "0" ] && S="sudo -n"; '
    methods = [
        SU + 'command -v systemd-run >/dev/null && $S systemd-run --unit=encode --collect --working-directory=%s bash %s/job.sh' % (WORK, WORK),
        'cd %s; nohup setsid bash %s/job.sh > %s/job.out 2>&1 < /dev/null & disown; sleep 2; echo started' % (WORK, WORK, WORK),
    ]
    for m in methods:
        try: client.machines.exec(vmid, m, timeout=60)
        except Exception as e: print("start method error:", str(e)[:150])
        time.sleep(10)
        r = client.machines.exec(vmid, 'test -e %s/job.log && pgrep -f "[b]ash %s/job.sh" >/dev/null && echo RUNNING' % (WORK, WORK), timeout=30)
        if "RUNNING" in (r.stdout or ""): return True
        print("job did not stay running with that start method, trying the next")
    return False

def find_sandbox():
    for m in client.machines.list():
        if m.state not in ("deleted", "deleting") and (m.metadata or {}).get("project") == "encode": return m
    return None

def launch_vm(recs, script):
    """REUSE the existing sandbox (or create it the first time), clean the old batch, upload files + job files, start the job. Returns (vmid, running)."""
    stamp = lambda: time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
    meta = {"project": "encode", "videos": str(len(recs))}
    m = client.machines.get(SANDBOX.strip()) if SANDBOX.strip() else find_sandbox()
    if m is not None:
        vmid = m.id; print("reusing sandbox", vmid, m.name, "| state:", m.state)
        wake_vm(vmid)
        cmd = ('S=""; [ "$(id -u)" != "0" ] && S="sudo -n"; $S systemctl stop encode 2>/dev/null; '
               'pkill -9 -f "[b]ash {w}/job.sh"; pkill -9 -f "[e]ncode.py"; pkill -9 -f "[f]fmpeg"; sleep 2; '
               'mkdir -p {w} && cd {w} && rm -rf in out tmp out_old status crf.txt crf_map.json crf_batch.json batches.json slope.txt result*.txt cur_test.txt queue.ok *.log job.out; '
               'mkdir -p in out tmp status && df -h {w} | tail -1').format(w=WORK)
        print("old job stopped, old files cleaned:", (client.machines.exec(vmid, cmd, timeout=180).stdout or "").strip())
        try: client.machines.update(vmid, metadata=meta)
        except Exception: pass
    else:
        secs = min(int(MAX_HOURS * 3600), 86400)
        base = dict(name="encode", metadata=meta)
        if VM_TEMPLATE: base["template"] = VM_TEMPLATE
        m = None
        for extra in ({"auto_suspend_after_seconds": 0, "archive_seconds": secs}, {"archive_seconds": secs}, {}):
            try:
                m = client.machines.create(**base, **extra, timeout=900); break
            except Exception as e:
                print(f"create with {sorted(extra) or 'defaults'} refused: {str(e)[:160]}")
        if m is None:
            print("could not create a sandbox. Sandboxes on this account:", [(x.id, x.name, x.state) for x in client.machines.list()])
            raise RuntimeError("the free plan allows ONE sandbox: paste its id or name into SANDBOX in cell 1 to reuse it")
        vmid = m.id; print("created sandbox", vmid, m.name, "| options:", extra)
    try:
        r = client.machines.exec(vmid, 'mkdir -p {w}/in {w}/out {w}/tmp {w}/status && test -w {w}/in && echo FOLDERS_OK'.format(w=WORK), timeout=60)
        if "FOLDERS_OK" not in (r.stdout or ""): raise RuntimeError("could not create work folders: " + (r.stderr or r.stdout or "")[:200])
        for f in recs:                                   # files from Colab / Drive go straight into in/
            if f.get("local"): upload_local(vmid, f["local"], f["name"])
        put = lambda n, t: client.files.write(vmid, f"{WORK}/{n}", t)
        put("encode.py", ENCODE_PY.lstrip("\n")); put("test_crf.py", TEST_PY.lstrip("\n")); put("job.sh", script)
        put("links.tsv", "\n".join(f["name"] + "\t" + f["url"] for f in recs if f.get("url")) + "\n")
        put("meta.json", json.dumps([{"name": f["name"], "stem": f["stem"], "mtime": f["mtime"], "url": f.get("url", "")} for f in recs]))
        batch = str(time.time_ns())
        put("batches.json", json.dumps({f["name"]: batch for f in recs}))
        for f in recs: put(f"status/{f['stem']}.txt", f"{stamp()} | queued")
        put("files.txt", "\n".join(f["name"] for f in recs) + "\n")      # written last: the job only starts after this anyway
    except Exception as e:
        print("FAILED while uploading job files (sandbox kept, id above):", str(e)[:300]); raise
    return vmid, start_job(vmid)


ADD_PY = r"""
import json, os, time
W = "__WORK__"
recs = json.loads(__RECS__)
meta = json.load(open(W + "/meta.json"))
have = {m["stem"] for m in meta}
ts = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
add = [r for r in recs if r["stem"] not in have]
with open(W + "/links.tsv", "a") as fh:                      # order matters: link, status, meta, and files.txt LAST (the job reads that one)
    for r in add:
        if r.get("url"): fh.write("\n" + r["name"] + "\t" + r["url"] + "\n")
for r in add: open(W + "/status/" + r["stem"] + ".txt", "w").write(ts + " | queued")
meta += [{"name": r["name"], "stem": r["stem"], "mtime": r["mtime"], "url": r.get("url", "")} for r in add]
open(W + "/meta.json.tmp", "w").write(json.dumps(meta)); os.replace(W + "/meta.json.tmp", W + "/meta.json")
try: batches = json.load(open(W + "/batches.json"))
except Exception: batches = {}
batch = str(time.time_ns())
batches.update({r["name"]: batch for r in add})
open(W + "/batches.json.tmp", "w").write(json.dumps(batches)); os.replace(W + "/batches.json.tmp", W + "/batches.json")
with open(W + "/files.txt", "a") as fh:
    for r in add: fh.write("\n" + r["name"] + "\n")
print("queued", len(add), "video(s)")
"""


def watch_job(vmid):
    """Stay connected: print the newest events until the job ends."""
    while True:
        try:
            r = client.machines.exec(vmid, f"tail -n 3 {WORK}/events.log", timeout=60)
            print(r.stdout, flush=True)
            if not job_running(vmid): return
        except Exception as e:
            print("status check failed:", str(e)[:150]); wake_vm(vmid)
        time.sleep(60)


def main():
    global client
    if not IB_API_KEY: sys.exit("IB_API_KEY is missing: add it as a Buildkite secret.")
    pathlib.Path(LINKS_FILE).write_text(fetch_links_text())
    links = read_links()
    if LIMIT: links = links[:LIMIT]
    if not links: sys.exit("No links found.")
    from instabox import Client
    client = Client(api_key=IB_API_KEY, timeout=120)

    m = client.machines.get(SANDBOX.strip()) if SANDBOX.strip() else find_sandbox()
    old = []
    if m is not None and not START_CLEAN:
        wake_vm(m.id)
        r = client.machines.exec(m.id, f"if [ -e {WORK}/meta.json ]; then cat {WORK}/meta.json; else echo '[]'; fi", timeout=60)
        if r.exit_code != 0: sys.exit("Could not read the sandbox's video list; nothing was changed.")
        old = json.loads(r.stdout)

    if not old:                                            # empty sandbox (or Start clean)
        recs = [{**r, "mtime": time.time()} for r in finalize_names(links)]
        vmid, running = launch_vm(recs, make_script())
        if not running: sys.exit(f"Sandbox {vmid} is ready but the job did not stay running.")
    else:                                                  # keep old results, add only new links
        vmid = m.id
        have = {f.get("url") for f in old}
        recs = finalize_names([r for r in links if r["url"] not in have], taken={f["stem"] for f in old})
        for r in recs: r["mtime"] = time.time()
        busy = job_running(vmid)
        if recs:
            payload = json.dumps(json.dumps(recs))
            r = client.machines.exec(vmid, "python3 -", stdin=ADD_PY.replace("__WORK__", WORK).replace("__RECS__", payload), timeout=120)
            if r.exit_code != 0: sys.exit("Adding to the queue failed: " + r.stderr[-300:])
            print(r.stdout.strip())
        if busy: time.sleep(8)
        if not job_running(vmid):
            upload_scripts(vmid)
            if not start_job(vmid): sys.exit("The job did not stay running.")
    for r in recs: print("  +", r["name"])
    print(f"Job running on sandbox {vmid}.")
    if WATCH: watch_job(vmid)


if __name__ == "__main__":
    main()
