import sys, os, re, json, time, shutil, threading, subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, unquote
from PySide6.QtCore import *
from PySide6.QtWidgets import *
from PySide6.QtGui import QIcon
import yt_dlp, psutil

HOME = os.path.join(os.path.expanduser("~"), "Downloads", "GrabDM")
# kept outside the download folder so saving doesn't keep refreshing it
DATA = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~/.config"), "GrabDM")
DB = os.path.join(DATA, "list.json")
CATS = {"Video": "mp4 mkv webm avi mov", "Music": "mp3 m4a wav flac ogg opus",
        "Compressed": "zip rar 7z gz tar", "Documents": "pdf docx xlsx pptx txt",
        "Programs": "exe msi dmg deb apk iso"}
SETTINGS = os.path.join(DATA, "settings.json")
CFG = {"show": True, "opacity": 80, "hide": 30, "prefetch": True, "multi": True, "cookies": False, "capture": True, "maxn": 3, "limit": 0}
try:
    with open(SETTINGS, encoding="utf-8") as f:
        CFG.update({k: v for k, v in json.load(f).items() if k in CFG and type(v) is type(CFG[k])})
except (OSError, ValueError, AttributeError): pass

CACHE, SLOTS = {}, threading.Semaphore(3)

def lookup(url):
    hit = CACHE.get(url)
    if hit and time.time() - hit[0] < 600: return hit[1]
    with SLOTS:
        hit = CACHE.get(url)
        if hit and time.time() - hit[0] < 600: return hit[1]
        with yt_dlp.YoutubeDL({"quiet": True, "noplaylist": True, "socket_timeout": 20}) as y:
            info = y.extract_info(url, download=False)
        out = {"title": info.get("title"), "qualities": [c[0] for c in choices(info)]}
        if len(CACHE) > 200: CACHE.clear()
        CACHE[url] = (time.time(), out)
        return out

COLS = ["File Name", "Category", "Quality", "Status", "Progress", "Speed", "Time left", ""]
KEYS = ["name", "cat", "quality", "status", "progress", "speed", "eta"]

def ext_of(url): return os.path.splitext(urlparse(url).path)[1][1:].lower()
def category(ext): return next((c for c, e in CATS.items() if ext in e.split()), "Other")
def is_web(url): return urlparse(url).scheme in ("http", "https")
def is_file(url): return category(ext_of(url)) != "Other"

class Stop(Exception): pass

def persist(j):
    d = {k: v for k, v in j.items() if k not in ("thread", "stop")}
    if d.get("headers"): d["headers"] = {k: v for k, v in d["headers"].items() if k != "Cookie"}  # never write cookies to disk
    return d

def clean_headers(h):
    ok = {"Referer", "Origin", "User-Agent", "Cookie"}
    return {k: v[:8000] for k, v in (h if isinstance(h, dict) else {}).items()
            if k in ok and isinstance(v, str) and "\r" not in v and "\n" not in v}

def clean(title):
    t = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", title or "")
    t = " ".join(t.split())[:120].strip(" .") or "video"
    return "_" + t if re.match(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\.|$)", t) else t

def unique(base, folder, taken):
    used = {t.lower() for t in taken}
    if os.path.isdir(folder): used |= {os.path.splitext(f)[0].lower() for f in os.listdir(folder)}
    name, n = base, 2
    while name.lower() in used: name, n = f"{base} ({n})", n + 1
    return name

class Bus(QObject):
    add = Signal(str)
    formats = Signal(str, object, str)
    start = Signal(str, str, str)
    grab = Signal(object)

def run_job(j):
    try:
        os.makedirs(j["dir"], exist_ok=True)
        if (j.get("kind") == "file" or is_file(j["url"])) and shutil.which("aria2c"):
            cmd = ["aria2c", "-c", "-x16", "-s16", "-k1M", "-d", j["dir"], "--summary-interval=1",
                   f"--max-download-limit={j['limit']}K", "--", j["url"]]
            if j.get("base"): cmd[1:1] = ["-o", j["base"] + ("." + j["ext"] if j.get("ext") else os.path.splitext(urlparse(j["url"]).path)[1])]
            cmd[1:1] = [f"--header={k}: {v}" for k, v in (j.get("headers") or {}).items()]
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
            def watch():
                while p.poll() is None:
                    if j["stop"]: p.terminate()
                    time.sleep(0.3)
            threading.Thread(target=watch, daemon=True).start()
            for line in p.stdout:
                if line.startswith("[#") and "(" in line:
                    j["progress"] = line.split("(")[1].split(")")[0]
                    if "DL:" in line: j["speed"] = line.split("DL:")[1].split()[0].rstrip("]") + "/s"
                    j["eta"] = line.split("ETA:")[1].split("]")[0] if "ETA:" in line else ""
            code = p.wait()
            if j["stop"]: raise Stop()
            if code: raise RuntimeError(f"aria2c error {code}")
        else:
            def hook(d):
                if j["stop"]: raise Stop()
                total = d.get("total_bytes") or d.get("total_bytes_estimate")
                if total: j["progress"] = f"{d.get('downloaded_bytes', 0) * 100 / total:.1f}%"
                j["speed"] = f"{(d.get('speed') or 0) / 1048576:.2f} MB/s"
                j["eta"] = f"{int(d.get('eta') or 0)} s"
                if d.get("filename") and not j.get("base"): j["name"] = os.path.basename(d["filename"])
            opts = {"format": j["format"], "outtmpl": os.path.join(j["dir"].replace("%", "%%"), j["base"].replace("%", "%%") + ".%(ext)s") if j.get("base")
                    else os.path.join(j["dir"], "%(title).100B.%(ext)s"),
                    "format_sort": ["res", "vcodec:h264", "acodec:m4a"], "merge_output_format": "mp4/mkv",
                    "progress_hooks": [hook], "continuedl": True, "noplaylist": True,
                    "concurrent_fragment_downloads": 16, "http_chunk_size": 10485760, "retries": 10, "quiet": True, "noprogress": True}
            if j["limit"]: opts["ratelimit"] = j["limit"] * 1024
            if j["quality"] == "Audio MP3":
                opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3"}]
            if j.get("headers"): opts["http_headers"] = dict(j["headers"])
            if j.get("kind") == "hls": opts["postprocessors"] = [{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}]
            if j.get("kind") == "file" and j.get("ext") and j.get("base"):
                opts["outtmpl"] = os.path.join(j["dir"].replace("%", "%%"), j["base"].replace("%", "%%") + "." + j["ext"])
            if CFG["cookies"] and not j.get("kind"): opts["cookiesfrombrowser"] = ("edge",)
            done = threading.Event()
            if CFG["multi"] and shutil.which("aria2c") and j.get("base") and not j.get("kind"):
                opts.update(external_downloader="aria2c", external_downloader_args={"aria2c": [
                    "-x16", "-s16", "-k1M", "--file-allocation=none", "--summary-interval=0"]})
                def poll():
                    last, t0 = 0, time.time()
                    while not done.wait(1):
                        try: size = sum(e.stat().st_size for e in os.scandir(j["dir"]) if e.name.startswith(j["base"]))
                        except OSError: continue
                        now = time.time(); j["speed"] = f"{(size - last) / 1048576 / max(now - t0, .1):.2f} MB/s"
                        j["eta"] = f"{size / 1048576:.0f} MB"; j["progress"] = ""; last, t0 = size, now
                        if j["stop"]:
                            for c in psutil.Process().children(recursive=True):
                                if "aria2c" in c.name().lower():
                                    try: c.terminate()
                                    except psutil.Error: pass
                threading.Thread(target=poll, daemon=True).start()
            try:
                try:
                    with yt_dlp.YoutubeDL(opts) as y: y.download([j["url"]])
                except Exception as e:
                    if j["stop"]: raise
                    if "cookiesfrombrowser" in opts and "cookie" in str(e).lower():
                        opts.pop("cookiesfrombrowser")
                        with yt_dlp.YoutubeDL(opts) as y: y.download([j["url"]])
                        return j.update(status="Finished", progress="100%", speed="", eta="")
                    if "external_downloader" not in opts: raise
                    # aria2 failed (often a site refusing many connections): retry in normal mode
                    opts.pop("external_downloader"); opts.pop("external_downloader_args"); done.set()
                    j["quality"] = j["quality"].split(" ")[0] + " (single)"; j["speed"] = j["eta"] = ""
                    with yt_dlp.YoutubeDL(opts) as y: y.download([j["url"]])
            finally: done.set()
        j.update(status="Finished", progress="100%", speed="", eta="")
    except BaseException as e:
        j.update(status="Paused" if j["stop"] else "Error: " + str(e)[:200], speed="", eta="")

def probe(url, bus):
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "noplaylist": True}) as y:
            bus.formats.emit(url, y.extract_info(url, download=False), "")
    except Exception as e:
        bus.formats.emit(url, None, str(e))

def choices(info):
    out = [("Best", "bv*+ba/b")]
    heights = {f["height"] for f in info.get("formats") or [] if f.get("height") and f.get("vcodec") != "none"}
    for h in sorted(heights, reverse=True):
        out.append((f"{h}p", f"bv*[height={h}]+ba/b[height={h}]"))
    out.append(("Audio MP3", "ba/b"))
    return out

class Main(QMainWindow):
    def __init__(self, bus):
        super().__init__()
        self.bus, self.jobs, self.limit, self.maxn, self.when, self.running = bus, [], CFG["limit"], CFG["maxn"], None, True
        self.shown = []
        self.setWindowTitle("GrabDM"); self.resize(1000, 520)
        bar = self.addToolBar("main"); bar.setMovable(False)
        bar.setToolButtonStyle(Qt.ToolButtonTextUnderIcon); bar.setIconSize(QSize(24, 24))
        for text, icon, fn in [("Add URL", "FileIcon", self.ask), ("Batch", "FileDialogListView", self.batch),
                ("Resume", "MediaPlay", self.resume), ("Pause", "MediaPause", self.stop), ("Stop All", "MediaStop", self.stop_all),
                ("Delete", "TrashIcon", self.delete), ("Start Queue", "MediaSkipForward", self.start_q),
                ("Scheduler", "BrowserReload", self.schedule), ("Settings", "FileDialogDetailedView", self.options),
                ("Open Folder", "DirOpenIcon", self.folder)]:
            bar.addAction(self.style().standardIcon(getattr(QStyle, "SP_" + icon)), text, fn)
        self.cats = QListWidget(); self.cats.setObjectName("side"); self.cats.setFixedWidth(210)
        self.cats.setFocusPolicy(Qt.NoFocus); self.cats.setCursor(Qt.PointingHandCursor)
        for icon, key in zip("📥 ⏳ ✅ 🎬 🎵 📦 📄 💻 📁".split(), ["All Downloads", "Unfinished", "Finished", *CATS, "Other"]):
            it = QListWidgetItem(); it.setData(Qt.UserRole, key); it.setData(Qt.UserRole + 1, icon); self.cats.addItem(it)
        self.cats.setCurrentRow(0)
        self.search = QLineEdit(); self.search.setPlaceholderText("Search downloads…"); self.search.setClearButtonEnabled(True)
        self.table = QTableWidget(0, len(COLS)); self.table.setHorizontalHeaderLabels(COLS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide(); self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setShowGrid(False); self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.setColumnWidth(4, 160); self.statusBar().showMessage("Ready")
        w = QWidget(); box = QHBoxLayout(w); box.addWidget(self.cats)
        right = QVBoxLayout(); right.addWidget(self.search); right.addWidget(self.table); box.addLayout(right)
        self.setCentralWidget(w)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu); self.table.customContextMenuRequested.connect(self.menu)
        self.table.doubleClicked.connect(self.open_file)
        self.table.horizontalHeader().setMinimumSectionSize(40); self.table.setColumnWidth(len(KEYS), 44)
        for c, width in ((1, 80), (2, 80), (3, 105), (4, 130), (5, 90), (6, 80)): self.table.setColumnWidth(c, width)
        self.table.viewport().setMouseTracking(True); self.table.viewport().installEventFilter(self)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.load()
        bus.add.connect(self.add_url); bus.formats.connect(self.pick); bus.start.connect(self.start_web); bus.grab.connect(self.grab)
        self.timer = QTimer(self); self.timer.timeout.connect(self.tick); self.timer.start(700)
        self.cats.currentRowChanged.connect(lambda _: self.tick()); self.search.textChanged.connect(lambda _: self.tick())
        self.tick()

    def load(self):
        try:
            with open(DB if os.path.exists(DB) else os.path.join(HOME, "list.json"), encoding="utf-8") as f: self.jobs = json.load(f)
        except (OSError, ValueError): return
        for j in self.jobs:
            j["thread"], j["stop"] = None, False
            if j["status"] in ("Downloading", "Queued"): j["status"] = "Paused"

    def save(self):
        data = json.dumps([persist(j) for j in self.jobs])
        if data == getattr(self, "saved", None): return
        os.makedirs(DATA, exist_ok=True)
        with open(DB + ".tmp", "w", encoding="utf-8") as f: f.write(data)
        os.replace(DB + ".tmp", DB); self.saved = data

    def new_job(self, url, quality="File", fmt="b", title=None, ext=None, kind="", headers=None):
        name = title or unquote(os.path.basename(urlparse(url).path)) or url
        cat = category(ext or ext_of(url))
        base = ""
        if title:
            base = unique(clean(title), os.path.join(HOME, cat), [j.get("base", "") for j in self.jobs if j["cat"] == cat])
            name = base
        self.jobs.append(dict(kind=kind, headers=headers or {}, ext=ext if kind else "", base=base, url=url, name=name, cat=cat, quality=quality, format=fmt, status="Queued",
            progress="", speed="", eta="", dir=os.path.join(HOME, cat), limit=self.limit, thread=None, stop=False))
        self.running = True

    def add_url(self, url):
        url = url.strip()
        if not is_web(url): return
        if is_file(url): self.new_job(url)
        else:
            self.statusBar().showMessage("Fetching video qualities...")
            threading.Thread(target=probe, args=(url, self.bus), daemon=True).start()

    def pick(self, url, info, err):
        self.statusBar().clearMessage(); self.showNormal(); self.raise_(); self.activateWindow()
        if not info: return QMessageBox.warning(self, "Cannot read this page", err[:600])
        opts = choices(info)
        q, ok = QInputDialog.getItem(self, "Quality", info.get("title") or url, [o[0] for o in opts], 0, False)
        if ok:
            self.new_job(url, q, dict(opts)[q], info.get("title"), "mp3" if q == "Audio MP3" else "mp4")

    def start_web(self, url, quality, title):
        fmt = "bv*+ba/b" if quality == "Best" else "ba/b"
        m = re.fullmatch(r"(\d{3,4})p", quality)
        if m: fmt = f"bv*[height={m[1]}]+ba/b[height={m[1]}]"
        self.new_job(url, quality, fmt, title or "video", "mp3" if quality == "Audio MP3" else "mp4")
        self.statusBar().showMessage("Started: " + (title or url), 5000)

    def grab(self, d):
        stem = os.path.splitext(d["filename"] or unquote(os.path.basename(urlparse(d["url"]).path)))[0]
        title = d["title"] or stem or "download"
        self.new_job(d["url"], "Stream" if d["kind"] == "hls" else "Direct file", "b", title,
                     "mp4" if d["kind"] == "hls" else d["ext"], d["kind"], d["headers"])
        j = self.jobs[-1]; j["name"] = j["base"] + "." + j["ext"]
        self.statusBar().showMessage("Started: " + j["name"], 5000)

    def ask(self):
        url, ok = QInputDialog.getText(self, "Add URL", "Address:")
        if ok: self.add_url(url)

    def batch(self):
        text, ok = QInputDialog.getMultiLineText(self, "Batch", "One URL per line (videos use Best quality):")
        if not ok: return
        for u in filter(is_web, map(str.strip, text.splitlines())):
            if is_file(u): self.new_job(u)
            else: self.new_job(u, "Best", "bv*+ba/b", ext="mp4")

    def selected(self):
        return [self.shown[i.row()] for i in self.table.selectionModel().selectedRows()]

    def active(self, j): return bool(j["thread"] and j["thread"].is_alive())

    def resume(self, jobs=None):
        for j in self.selected() if jobs is None else jobs:
            if not self.active(j) and j["status"] != "Finished":
                j.update(status="Queued", stop=False, limit=self.limit); self.running = True

    def halt(self, jobs):
        for j in jobs:
            j["stop"] = True
            if j["status"] == "Queued": j["status"] = "Paused"

    def stop(self): self.halt(self.selected())
    def stop_all(self): self.running = False; self.halt(self.jobs)

    def delete(self):
        for j in self.selected():
            if self.active(j): self.statusBar().showMessage("Stop a download before deleting it", 4000)
            else: self.jobs.remove(j)
        self.table.clearSelection()

    def start_q(self):
        self.running, self.when = True, None
        self.resume([j for j in self.jobs if j["status"] == "Paused"])

    def schedule(self):
        t, ok = QInputDialog.getText(self, "Scheduler", "Start queue at (HH:MM, 24h):")
        if ok and QTime.fromString(t, "HH:mm").isValid():
            at = QDateTime(QDate.currentDate(), QTime.fromString(t, "HH:mm"))
            if at <= QDateTime.currentDateTime(): at = at.addDays(1)
            self.stop_all(); self.when = at
            self.statusBar().showMessage("Queue starts " + at.toString("dd MMM HH:mm"))

    def options(self):
        d = QDialog(self); d.setWindowTitle("Settings"); d.setMinimumWidth(420); form = QFormLayout(d)
        show = QCheckBox("Show download button on videos"); show.setChecked(CFG["show"])
        multi = QCheckBox("Multi-connection video downloads (needs aria2)"); multi.setChecked(CFG["multi"])
        cook = QCheckBox("Use my Edge login for downloads (may help with slow/blocked videos)"); cook.setChecked(CFG["cookies"])
        cap = QCheckBox("Capture browser downloads (zip, exe, pdf...) like IDM"); cap.setChecked(CFG["capture"])
        pre = QCheckBox("Load qualities in the background"); pre.setChecked(CFG["prefetch"])
        op = QSlider(Qt.Horizontal); op.setRange(10, 100); op.setValue(CFG["opacity"])
        pct = QLabel(f"{op.value()}%"); op.valueChanged.connect(lambda v: pct.setText(f"{v}%"))
        row = QHBoxLayout(); row.addWidget(op); row.addWidget(pct)
        def spin(lo, hi, val, suffix, zero):
            w = QSpinBox(); w.setRange(lo, hi); w.setValue(val); w.setSuffix(suffix); w.setSpecialValueText(zero); return w
        hide = spin(0, 600, CFG["hide"], " s", "Never"); maxn = spin(1, 10, self.maxn, "", "")
        limit = spin(0, 1000000, self.limit, " KB/s", "Unlimited")
        form.addRow(show); form.addRow(cap); form.addRow(multi); form.addRow(cook); form.addRow(pre); form.addRow("Button opacity", row); form.addRow("Hide button after idle", hide)
        form.addRow("Simultaneous downloads", maxn); form.addRow("Speed limit per download", limit)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel); form.addRow(bb)
        bb.accepted.connect(d.accept); bb.rejected.connect(d.reject)
        if not d.exec(): return
        CFG.update(show=show.isChecked(), prefetch=pre.isChecked(), multi=multi.isChecked(), capture=cap.isChecked(), cookies=cook.isChecked(), opacity=op.value(), hide=hide.value(),
                   maxn=maxn.value(), limit=limit.value())
        self.maxn, self.limit = CFG["maxn"], CFG["limit"]
        os.makedirs(DATA, exist_ok=True)
        with open(SETTINGS, "w", encoding="utf-8") as f: json.dump(CFG, f)
        self.statusBar().showMessage("Settings saved", 4000)

    def open_file(self):
        from PySide6.QtGui import QDesktopServices
        for j in self.selected()[:1]:
            path = os.path.join(j["dir"], j["name"])
            if j.get("base") and os.path.isdir(j["dir"]):
                path = next((os.path.join(j["dir"], f) for f in os.listdir(j["dir"]) if os.path.splitext(f)[0] == j["base"]), path)
            # never launch programs directly; show their folder instead
            if j["status"] != "Finished" or j["cat"] in ("Programs", "Other") or not os.path.isfile(path): path = j["dir"]
            if os.path.exists(path): QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def menu(self, pos):
        row = self.table.rowAt(pos.y())
        if row < 0: return
        if not self.table.item(row, 0).isSelected(): self.table.selectRow(row)
        m = QMenu(self)
        m.addAction("Open", self.open_file); m.addAction("Resume", lambda: self.resume()); m.addAction("Pause", self.stop); m.addAction("Stop", lambda: self.cancel(self.selected()))
        m.addAction("Redownload", lambda: self.redownload(self.selected()))
        m.addAction("Copy link", lambda: QApplication.clipboard().setText("\n".join(j["url"] for j in self.selected())))
        m.addSeparator(); m.addAction("Remove from list", self.delete)
        m.exec(self.table.viewport().mapToGlobal(pos))

    def cancel(self, jobs):
        for j in jobs:
            if j["status"] != "Finished": j["cancel"] = True; self.halt([j])

    def clean_partial(self, j):
        if j.get("base") and os.path.isdir(j["dir"]):
            junk = re.escape(j["base"]) + r"\.(.*\.part(-Frag\d+)?|.*\.ytdl|f[\w-]+\.\w+)"
            for f in os.listdir(j["dir"]):
                if re.fullmatch(junk, f):
                    try: os.remove(os.path.join(j["dir"], f))
                    except OSError: pass
        j.update(cancel=False, status="Stopped", progress="", speed="", eta="")

    def redownload(self, jobs):
        for j in jobs:
            if self.active(j): self.statusBar().showMessage("Pause or stop it before redownloading", 4000); continue
            if j["status"] == "Finished":
                # keep the old file; save the new copy under the next free name
                old = j.get("base") or os.path.splitext(j["name"])[0]
                j["base"] = unique(clean(old), j["dir"], [x.get("base", "") for x in self.jobs])
                j["name"] = j["base"]
            else: self.clean_partial(j)
            j.update(status="Queued", stop=False, cancel=False, progress="", speed="", eta="", limit=self.limit)
            self.running = True

    def set_hover(self, row):
        for r in range(self.table.rowCount()):
            b = self.table.cellWidget(r, len(KEYS))
            if b: b.setText("⋮" if r == row else "")

    def dots(self):
        row = self.table.indexAt(self.sender().pos()).row()
        if row < 0: return
        j = self.shown[row]; m = QMenu(self); busy = self.active(j); done = j["status"] == "Finished"
        for text, fn, on in [("Pause", lambda: self.halt([j]), j["status"] in ("Downloading", "Queued")),
                ("Resume", lambda: self.resume([j]), not busy and not done and j["status"] != "Queued"),
                ("Stop", lambda: self.cancel([j]), not done and j["status"] != "Stopped"),
                ("Redownload", lambda: self.redownload([j]), not busy)]:
            m.addAction(text, fn).setEnabled(on)
        m.exec(self.sender().mapToGlobal(self.sender().rect().bottomLeft()))
        self.tick()

    def eventFilter(self, obj, e):
        if e.type() == QEvent.MouseMove: self.set_hover(self.table.rowAt(e.position().toPoint().y()))
        elif e.type() == QEvent.Leave and not self.table.viewport().underMouse(): self.set_hover(-1)
        return super().eventFilter(obj, e)

    def match(self, j, f):
        return f == "All Downloads" or j["cat"] == f or (f == "Finished" and j["status"] == "Finished") \
            or (f == "Unfinished" and j["status"] != "Finished")

    def folder(self):
        from PySide6.QtGui import QDesktopServices
        os.makedirs(HOME, exist_ok=True); QDesktopServices.openUrl(QUrl.fromLocalFile(HOME))

    def tick(self):
        if self.when and QDateTime.currentDateTime() >= self.when:
            self.statusBar().clearMessage(); self.start_q()
        for j in self.jobs:
            if j.get("cancel") and not self.active(j): self.clean_partial(j)
        busy = sum(self.active(j) for j in self.jobs)
        for j in self.jobs:
            if self.running and not self.when and busy < self.maxn and j["status"] == "Queued" and not self.active(j):
                j.update(status="Downloading", stop=False)
                j["thread"] = threading.Thread(target=run_job, args=(j,), daemon=True); j["thread"].start(); busy += 1
        for n in range(self.cats.count()):
            it = self.cats.item(n); key = it.data(Qt.UserRole)
            count = sum(self.match(j, key) for j in self.jobs)
            text = f"{it.data(Qt.UserRole + 1)}   {key}" + (f"  ({count})" if count else "")
            if it.text() != text: it.setText(text)
        f = self.cats.currentItem().data(Qt.UserRole)
        find = self.search.text().strip().lower()
        keep = {id(j) for j in self.selected()}
        shown = [j for j in self.jobs if self.match(j, f) and find in j["name"].lower()]
        changed = [id(j) for j in shown] != [id(j) for j in self.shown]
        if changed: self.table.clearSelection(); self.table.setRowCount(0); self.table.setRowCount(len(shown))
        self.shown = shown
        for r, j in enumerate(shown):
            if not self.table.cellWidget(r, len(KEYS)):
                b = QToolButton(); b.setObjectName("dots"); b.setCursor(Qt.PointingHandCursor)
                b.setToolTip("Options"); b.clicked.connect(self.dots); self.table.setCellWidget(r, len(KEYS), b)
            for c, k in enumerate(KEYS):
                if k == "progress":
                    bar = self.table.cellWidget(r, c)
                    if not bar:
                        bar = QProgressBar(); bar.setAttribute(Qt.WA_TransparentForMouseEvents); self.table.setCellWidget(r, c, bar)
                    try: bar.setValue(int(float(j[k].rstrip("%"))))
                    except ValueError: bar.setValue(0)
                    continue
                it = self.table.item(r, c)
                if not it: it = QTableWidgetItem(); self.table.setItem(r, c, it)
                if it.text() != str(j[k]): it.setText(str(j[k])); it.setToolTip(str(j[k]))
        if changed:
            self.table.setSelectionMode(QAbstractItemView.MultiSelection)
            for r, j in enumerate(shown):
                if id(j) in keep: self.table.selectRow(r)
            self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.save()

    def closeEvent(self, e):
        self.stop_all(); self.save(); e.accept()

def serve(bus):
    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            # only browser extensions may add downloads, not ordinary web pages
            if not self.headers.get("Origin", "").startswith(("chrome-extension://", "moz-extension://")):
                self.send_response(403); return self.end_headers()
            try:
                n = int(self.headers.get("Content-Length", 0))
                d = json.loads(self.rfile.read(max(0, min(n, 65536))))
                action = d.get("action")
                url = "" if action == "settings" else str(d["url"])
                if action != "settings" and not is_web(url): raise ValueError
            except (ValueError, KeyError, TypeError, AttributeError):
                self.send_response(400); return self.end_headers()
            if action in ("formats", "settings"):
                try: out = CFG if action == "settings" else lookup(url if action == "formats" else "")
                except Exception as e: out = {"error": str(e)[:300]}
                body = json.dumps(out).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
                return
            if action in ("media", "capture"):
                fn = os.path.basename(str(d.get("filename") or ""))[:200]
                ext = re.sub(r"[^a-z0-9]", "", str(d.get("ext") or os.path.splitext(fn)[1]).lower())[:5] or ext_of(url) or "bin"
                bus.grab.emit(dict(url=url, kind="hls" if action == "media" and d.get("kind") == "hls" else "file", ext=ext,
                    title=str(d.get("title") or "")[:300] if action == "media" else "", filename=fn,
                    headers=clean_headers(d.get("headers"))))
                self.send_response(204); return self.end_headers()
            if action == "download": bus.start.emit(url, str(d.get("quality")), str(d.get("title") or ""))
            else: bus.add.emit(url)
            self.send_response(204); self.end_headers()
        def log_message(self, *a): pass
    s = ThreadingHTTPServer(("127.0.0.1", 9614), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()

STYLE = """QWidget{background:#202124;color:#e8eaed;font-size:10pt}
QToolBar{border:0;border-bottom:1px solid #3c4043;padding:6px;spacing:4px}
QToolButton{padding:6px 10px;border-radius:6px} QToolButton:hover,QPushButton:hover{background:#35363a}
QTableWidget,QListWidget{background:#292a2d;alternate-background-color:#2d2e31;border:1px solid #3c4043;border-radius:6px;outline:0}
QListWidget::item{padding:7px} QListWidget::item:selected,QTableWidget::item:selected{background:#1a4f8b}
QHeaderView::section{background:#202124;color:#9aa0a6;border:0;padding:7px}
QProgressBar{background:#3c4043;border:0;border-radius:4px;margin:8px;text-align:center;font-size:8pt}
QProgressBar::chunk{background:#2f7dd1;border-radius:4px}
QListWidget#side{padding:6px} QListWidget#side::item{padding:9px 8px;border-radius:6px;margin:1px 0}
QListWidget#side::item:hover{background:#35363a} QListWidget#side::item:selected{background:#1a4f8b}
QLineEdit{background:#292a2d;border:1px solid #3c4043;border-radius:6px;padding:7px}
QMenu{border:1px solid #5f6368} QMenu::item{padding:6px 22px} QMenu::item:selected{background:#1a4f8b}
QToolButton#dots{background:transparent;border:0;padding:0;font-size:15pt}
QPushButton{padding:6px 14px;border:1px solid #5f6368;border-radius:6px}"""

if __name__ == "__main__":
    app = QApplication(sys.argv); app.setStyle("Fusion"); app.setStyleSheet(STYLE)
    app.setWindowIcon(QIcon(os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "icon.png")))
    bus = Bus(); win = Main(bus)
    try: serve(bus)
    except OSError:
        QMessageBox.critical(None, "GrabDM", "Already running, or port 9614 is busy."); sys.exit(1)
    win.show(); sys.exit(app.exec())
