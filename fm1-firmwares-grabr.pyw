"""fm1-firmwares-grabr: keep the latest .fwsc of chosen M-VAVE FM-1 firmwares in a local folder.

Put this one file in a folder of your own. Double-click it for the window.
Everything stays beside it:
    fm1-firmwares-grabr.pyw
    selected-firmwares.json   your ticks, layout and (optional) output folder
    firmwares_ffgrabr/        default output, created at the first sync

Command line (same file):  py fm1-firmwares-grabr.pyw list | select ID... | set --output PATH|default
                           --layout flat|folders | sync

Catalogue: https://thefirmwarehub.com/catalog.json (list, versions, sha256).
Files come from each project's own GitHub release, never from the hub's /fw/ mirror.
"""
import argparse
import hashlib
import json
import os
import queue
import re
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import webbrowser
from dataclasses import dataclass

try:
    import tkinter as tk
    from tkinter import filedialog, font as tkfont, messagebox, ttk
except ImportError:  # headless box: the CLI still works
    tk = None

APP_NAME = "fm1-firmwares-grabr"
CATALOG_URL = "https://thefirmwarehub.com/catalog.json"
APP_DIR = os.path.dirname(os.path.abspath(__file__))
SETTINGS_NAME = "selected-firmwares.json"
SETTINGS_PATH = os.path.join(APP_DIR, SETTINGS_NAME)
DEFAULT_OUTPUT = "firmwares_ffgrabr"
SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
VERSION = r"(?:[Vv]?\d[A-Za-z0-9._+-]*|latest)"


class SyncError(Exception):
    pass


class NotFound(Exception):
    pass


@dataclass
class Firmware:
    id: str
    name: str
    author: str
    kind: str
    repo: str
    version: str
    tag: str
    sha256: str
    pkg_name: str
    chip: str
    released: str = ""
    url: str = ""
    site: str = ""

    @property
    def dev_only(self):
        """No GitHub release and no direct URL: the developer's site is the only source."""
        return not self.tag and "/releases/download//" in self.url

    @property
    def readme(self):
        if self.dev_only and self.site:
            return self.site
        return f"https://github.com/{self.repo}#readme"

    @property
    def local(self):
        return f"{self.id}-{self.version}.fwsc"


def _kind(k):
    return ", ".join(k) if isinstance(k, list) else (k or "")


def parse_catalog(data):
    out = []
    for e in data["firmwares"]:
        pkg = e.get("pkg") or ""
        name = re.split(r"[\\/]", pkg)[-1]
        tag = e.get("tag") or ""
        repo = e.get("repo") or ""
        url = pkg if pkg.startswith("https://") else f"https://github.com/{repo}/releases/download/{tag}/{name}"
        out.append(Firmware(
            id=e.get("id", ""), name=e.get("name", ""), author=e.get("author", ""),
            kind=_kind(e.get("kind")), repo=repo,
            version=str(e.get("version") or "") or tag.lstrip("vV"),
            tag=tag, sha256=(e.get("sha256") or "").lower(),
            pkg_name=name, chip=e.get("chip") or "",
            released=(e.get("published") or e.get("date") or "")[:10], url=url,
            site=e.get("release") or ""))
    return out


def urllib_fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": APP_NAME})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise NotFound(url)
        raise SyncError(f"HTTP {e.code} for {url}")


def fetch_catalog(fetch=urllib_fetch):
    return parse_catalog(json.loads(fetch(CATALOG_URL)))


def _dir(root, fw_id, flat):
    return root if flat else os.path.join(root, fw_id)


def _files(root, fw_id, flat):
    """[(filename, version)] of this firmware's files. Strict <id>-<version>.fwsc,
    so 'hortator' never matches 'hortator-bt-1.0.fwsc'."""
    d = _dir(root, fw_id, flat)
    if not root or not os.path.isdir(d):
        return []
    pat = re.compile("^" + re.escape(fw_id) + "-(" + VERSION + r")\.fwsc$")
    return [(f, m.group(1)) for f in os.listdir(d) if (m := pat.match(f))]


def installed(root, fw_id, flat=True):
    """Version of the newest-modified .fwsc for this firmware, or None."""
    files = _files(root, fw_id, flat)
    if not files:
        return None
    d = _dir(root, fw_id, flat)
    return max(files, key=lambda fv: os.path.getmtime(os.path.join(d, fv[0])))[1]


def sync_status(fw, root, flat=True):
    if fw.dev_only:
        return "dev site only"
    if root and os.path.exists(os.path.join(_dir(root, fw.id, flat), fw.local)):
        return "up to date"
    have = installed(root, fw.id, flat)
    return f"update: {have} \u2192 {fw.version}" if have else "not synced"


def _asset(fw, fetch):
    try:
        return fetch(fw.url)
    except NotFound:
        pass
    api = f"https://api.github.com/repos/{fw.repo}/releases/tags/{fw.tag}"
    try:
        assets = json.loads(fetch(api)).get("assets", [])
    except NotFound:
        raise SyncError(f"{fw.id}: no GitHub release {fw.tag} in {fw.repo}")
    fwsc = [a for a in assets if a["name"].endswith(".fwsc")]
    if len(fwsc) != 1:
        raise SyncError(f"{fw.id}: expected 1 .fwsc asset in release, found {len(fwsc)}")
    return fetch(fwsc[0]["browser_download_url"])


def sync_one(fw, root, fetch=urllib_fetch, keep=2, flat=True):
    if not root:
        raise SyncError("no output folder")
    if not SAFE.match(fw.id) or not SAFE.match(fw.version):
        raise SyncError(f"{fw.id!r}: unsafe id or version {fw.version!r}")
    if not re.fullmatch(r"[0-9a-f]{64}", fw.sha256):
        raise SyncError(f"{fw.id}: catalogue has no valid sha256, refusing")
    d = _dir(root, fw.id, flat)
    dest = os.path.join(d, fw.local)
    if os.path.exists(dest):
        with open(dest, "rb") as f:
            if hashlib.sha256(f.read()).hexdigest() == fw.sha256:
                return "up-to-date"
    data = _asset(fw, fetch)
    if hashlib.sha256(data).hexdigest() != fw.sha256:
        raise SyncError(f"{fw.id}: sha256 mismatch, file discarded")
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    mine = sorted((f for f, _ in _files(root, fw.id, flat)),
                  key=lambda f: os.path.getmtime(os.path.join(d, f)), reverse=True)
    for f in mine[keep:]:
        os.remove(os.path.join(d, f))
    return "downloaded"


def load_settings(path=SETTINGS_PATH):
    st = {"selected": [], "flat": True, "output": None}
    try:
        with open(path) as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
    except FileNotFoundError:
        return st
    except (OSError, ValueError) as e:
        raise SyncError(f"{os.path.basename(path)} is unreadable ({e}). Fix or delete it. It was not changed.")
    st["selected"] = [str(x) for x in data.get("selected", [])]
    st["flat"] = bool(data.get("flat", True))
    out = data.get("output")
    st["output"] = out if isinstance(out, str) and out else None
    return st


def save_settings(path, st):
    try:
        with open(path, "w") as f:
            json.dump(st, f, indent=1)
    except OSError as e:
        raise SyncError(f"Can't write {os.path.basename(path)} in {os.path.dirname(os.path.abspath(path))} "
                        f"({e.strerror}). Move the app folder somewhere you can write, e.g. Documents.")


def output_dir(st, base):
    """Chosen output folder, else <app folder>/firmwares_ffgrabr."""
    return st.get("output") or os.path.join(base, DEFAULT_OUTPUT)


def ticked_first(fws, selected, key, reverse=False):
    """Ticked firmwares on top, each group ordered by `key`."""
    ticked = [f for f in fws if f.id in selected]
    rest = [f for f in fws if f.id not in selected]
    return sorted(ticked, key=key, reverse=reverse) + sorted(rest, key=key, reverse=reverse)


def sync_selected(st, base, fetch=urllib_fetch, log=print):
    if not st["selected"]:
        return {}
    out = output_dir(st, base)
    cat = {fw.id: fw for fw in fetch_catalog(fetch)}
    results = {}
    for i in st["selected"]:
        fw = cat.get(i)
        if not fw:
            results[i] = "error: not in catalogue"
        elif fw.dev_only:
            results[i] = "skipped: dev site only, " + (fw.site or fw.readme)
        else:
            try:
                results[i] = sync_one(fw, out, fetch, flat=st["flat"])
            except (SyncError, OSError) as e:
                results[i] = f"error: {e}"
        log(f"{i}: {results[i]}")
    return results


def main(argv=None):
    p = argparse.ArgumentParser(prog=APP_NAME)
    p.add_argument("--settings", default=SETTINGS_PATH)
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("list")
    sub.add_parser("sync")
    sel = sub.add_parser("select")
    sel.add_argument("ids", nargs="+")
    sset = sub.add_parser("set")
    sset.add_argument("--output", help="folder for the .fwsc files, or 'default'")
    sset.add_argument("--layout", choices=["flat", "folders"])
    a = p.parse_args(argv)
    if a.cmd is None:
        return run_gui()
    base = os.path.dirname(os.path.abspath(a.settings))
    try:
        st = load_settings(a.settings)
        if a.cmd == "list":
            if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
                sys.stdout.reconfigure(errors="replace")
            out = output_dir(st, base)
            for fw in fetch_catalog():
                print(f"{fw.id:24} {fw.version:10} {fw.released:10} {fw.chip:5} "
                      f"{sync_status(fw, out, st['flat']):24} {fw.name} ({fw.author})")
        elif a.cmd == "select":
            st["selected"] = sorted(set(st["selected"]) | set(a.ids))
            save_settings(a.settings, st)
        elif a.cmd == "set":
            if a.output:
                st["output"] = None if a.output == "default" else os.path.abspath(a.output)
            if a.layout:
                st["flat"] = a.layout == "flat"
            if a.output or a.layout:
                save_settings(a.settings, st)
            print(json.dumps(st, indent=1))
        else:
            res = sync_selected(st, base)
            return 1 if any(v.startswith("error") for v in res.values()) else 0
    except SyncError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


# ---------------------------------------------------------------- window

ON, OFF = "\u2611", "\u2610"
LINK = "open \u2197"
COLS = ("tick", "name", "author", "kind", "version", "released", "chip", "status", "readme")
HEAD = {"tick": "", "name": "Name", "author": "Author", "kind": "Kind", "version": "Version",
        "released": "Released", "chip": "Chip", "status": "Sync status", "readme": "README"}
WIDTH = {"tick": 30, "name": 190, "author": 130, "kind": 80, "version": 80, "released": 90, "chip": 50,
         "status": 160, "readme": 70}
ALL = "all kinds"
UP, DOWN = " \u25b2", " \u25bc"
FONT = "Segoe UI"
PAL = {"stripe": "#f5f7fa", "ticked": "#e3effd", "muted": "#6b7280", "err": "#b42318", "ok": "#12730e",
       "log_bg": "#fafafa"}


def dpi_aware():
    """Windows only: stop the OS bitmap-scaling the window (blurry text on high-DPI screens)."""
    if sys.platform == "win32":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass


class App(tk.Tk if tk else object):
    def __init__(self):
        self.st = load_settings()  # raises SyncError before any window exists
        super().__init__()
        self.title(APP_NAME)
        self.geometry("1080x620")
        self.style_up()
        self.selected = set(self.st["selected"])
        self.fws = []
        self.by_id = {}
        self.q = queue.Queue()
        self.sort_col, self.sort_rev = "released", True

        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=12, pady=(12, 4))
        ttk.Label(bar, text="Search:").pack(side="left")
        self.search = tk.StringVar()
        self.search.trace_add("write", lambda *_: self.refresh())
        e = ttk.Entry(bar, textvariable=self.search, width=30)
        e.pack(side="left", padx=(4, 10))
        e.focus_set()
        self.kind = tk.StringVar(value=ALL)
        self.kind_box = ttk.Combobox(bar, textvariable=self.kind, values=[ALL], state="readonly", width=16)
        self.kind_box.pack(side="left")
        self.kind_box.bind("<<ComboboxSelected>>", lambda _e: self.refresh())
        self.only = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text="Ticked only", variable=self.only, command=self.refresh).pack(side="left", padx=10)
        self.count = ttk.Label(bar, text="")
        self.count.pack(side="left")
        self.btn = ttk.Button(bar, text="Sync ticked", command=self.sync, style="Accent.TButton")
        self.btn.pack(side="right")
        ttk.Button(bar, text="Default output", command=self.default_output).pack(side="right", padx=4)
        ttk.Button(bar, text="Output folder\u2026", command=self.pick_output).pack(side="right")
        self.flat = tk.BooleanVar(value=self.st["flat"])
        ttk.Checkbutton(bar, text="Flat (no subfolders)", variable=self.flat, command=self.set_layout).pack(side="right", padx=8)
        self.out_lbl = ttk.Label(self, text="", foreground=PAL["muted"])
        self.out_lbl.pack(anchor="w", padx=12)
        self.show_output()

        frame = ttk.Frame(self)
        frame.pack(fill="both", expand=True, padx=12, pady=6)
        self.tree = ttk.Treeview(frame, columns=COLS, show="headings", selectmode="browse")
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        for c in COLS:
            self.tree.heading(c, text=HEAD[c], command=(lambda c=c: self.sort_by(c)) if c not in ("tick", "readme") else "")
            self.tree.column(c, width=WIDTH[c], anchor="w", stretch=c == "name")
        self.tree.tag_configure("even", background="white")
        self.tree.tag_configure("odd", background=PAL["stripe"])
        self.tree.tag_configure("ticked", background=PAL["ticked"])  # configured last: wins over stripes
        self.tree.bind("<Button-1>", self.on_click)

        self.log = tk.Text(self, height=6, state="disabled", font=("Consolas", 9), bg=PAL["log_bg"], relief="flat",
                           borderwidth=1, highlightthickness=1, highlightbackground="#d0d5dd", padx=8, pady=6)
        self.log.tag_configure("err", foreground=PAL["err"])
        self.log.tag_configure("ok", foreground=PAL["ok"])
        self.log.pack(fill="x", padx=12, pady=(0, 12))
        self.say("Loading catalogue\u2026")
        threading.Thread(target=self.load, daemon=True).start()
        self.after(100, self.pump)

    def style_up(self):
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            tkfont.nametofont(name).configure(family=FONT, size=10)
        tkfont.nametofont("TkHeadingFont").configure(weight="bold")
        st = ttk.Style(self)
        st.configure("Treeview", rowheight=28)
        st.configure("Treeview.Heading", padding=(6, 6))
        st.configure("TButton", padding=(10, 5))
        st.configure("Accent.TButton", padding=(14, 5), font=(FONT, 10, "bold"))
        st.configure("TEntry", padding=4)
        st.configure("TCombobox", padding=4)

    def out(self):
        return output_dir(self.st, APP_DIR)

    def show_output(self):
        tag = "  (default: next to the app)" if not self.st["output"] else ""
        self.out_lbl.config(text=f"Output: {self.out()}{tag}")

    def save(self):
        self.st["selected"] = sorted(self.selected)
        self.st["flat"] = self.flat.get()
        try:
            save_settings(SETTINGS_PATH, self.st)
        except SyncError as e:
            self.say(str(e))

    def say(self, msg):
        self.log.config(state="normal")
        low = msg.lower()
        tag = "err" if "error" in low or "failed" in low or "unreadable" in low else "ok" if low.endswith("downloaded") else ""
        self.log.insert("end", msg + "\n", tag)
        self.log.see("end")
        self.log.config(state="disabled")

    def pump(self):
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "log":
                    self.say(val)
                elif kind == "catalog":
                    self.fws = val
                    self.by_id = {fw.id: fw for fw in val}
                    kinds = sorted({k.strip() for fw in val for k in fw.kind.split(",") if k.strip()})
                    self.kind_box.config(values=[ALL] + kinds)
                    self.say(f"{len(val)} firmwares.")
                    self.refresh()
                elif kind == "done":
                    self.btn.config(state="normal")
                    self.refresh()
        except queue.Empty:
            pass
        self.after(100, self.pump)

    def load(self):
        try:
            self.q.put(("catalog", fetch_catalog()))
        except Exception as e:
            self.q.put(("log", f"catalogue failed: {e}"))

    def sort_by(self, col):
        self.sort_rev = not self.sort_rev if col == self.sort_col else (col == "released")
        self.sort_col = col
        self.refresh()

    def row(self, fw):
        return {"tick": ON if fw.id in self.selected else OFF, "name": fw.name, "author": fw.author,
                "kind": fw.kind, "version": fw.version, "released": fw.released, "chip": fw.chip,
                "status": sync_status(fw, self.out(), self.flat.get()), "readme": LINK}

    def refresh(self):
        q = self.search.get().lower().strip()
        kind = self.kind.get()
        shown = []
        for fw in self.fws:
            if q and q not in f"{fw.name} {fw.author} {fw.kind} {fw.id} {fw.repo}".lower():
                continue
            if kind != ALL and kind not in [k.strip() for k in fw.kind.split(",")]:
                continue
            if self.only.get() and fw.id not in self.selected:
                continue
            shown.append(fw)
        col = self.sort_col
        shown = ticked_first(shown, self.selected, lambda fw: str(self.row(fw)[col]).lower(), self.sort_rev)
        self.tree.delete(*self.tree.get_children())
        for i, fw in enumerate(shown):
            r = self.row(fw)
            self.tree.insert("", "end", iid=fw.id, values=[r[c] for c in COLS], tags=self.tags(i, fw.id))
        for c in COLS:
            if c not in ("tick", "readme"):
                self.tree.heading(c, text=HEAD[c] + ((UP if not self.sort_rev else DOWN) if c == col else ""))
        self.update_count()

    def tags(self, i, iid):
        return ("odd" if i % 2 else "even",) + (("ticked",) if iid in self.selected else ())

    def update_count(self):
        self.count.config(text=f"{len(self.tree.get_children())} shown, {len(self.selected)} ticked")

    def on_click(self, ev):
        if self.tree.identify_region(ev.x, ev.y) != "cell":
            return
        iid = self.tree.identify_row(ev.y)
        col = COLS[int(self.tree.identify_column(ev.x)[1:]) - 1]
        if not iid:
            return
        if col == "tick":
            self.selected ^= {iid}
            self.save()
            self.tree.set(iid, "tick", ON if iid in self.selected else OFF)
            self.tree.item(iid, tags=self.tags(self.tree.index(iid), iid))
            self.update_count()
        elif col == "readme":
            webbrowser.open(self.by_id[iid].readme)

    def set_layout(self):
        self.save()
        self.refresh()

    def pick_output(self):
        d = filedialog.askdirectory(initialdir=self.out() if os.path.isdir(self.out()) else APP_DIR,
                                    title="Choose where the .fwsc files go")
        if d:
            self.st["output"] = os.path.abspath(d)
            self.save()
            self.show_output()
            self.refresh()

    def default_output(self):
        self.st["output"] = None
        self.save()
        self.show_output()
        self.refresh()

    def sync(self):
        if not self.selected:
            self.say("Nothing ticked.")
            return
        self.save()
        self.btn.config(state="disabled")
        st = dict(self.st)
        self.say(f"Syncing to {self.out()}")

        def work():
            try:
                sync_selected(st, APP_DIR, log=lambda m: self.q.put(("log", m)))
            except Exception as e:
                self.q.put(("log", f"sync failed: {e}"))
            self.q.put(("done", None))
        threading.Thread(target=work, daemon=True).start()


def run_gui():
    if tk is None:
        print("tkinter is not installed; use the command line (see the top of this file).", file=sys.stderr)
        return 1
    dpi_aware()
    try:
        App().mainloop()
    except Exception as e:  # pythonw has no console: show errors in a dialog
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(APP_NAME, str(e))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
