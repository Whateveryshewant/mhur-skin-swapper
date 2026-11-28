"""MHUR Skin Swapper - desktop app (PySide6)."""
from __future__ import annotations

import glob
import hashlib
import json
import os
import shutil
import time
import subprocess
import sys
import traceback
import urllib.request

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThread, QThreadPool, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFileDialog, QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton,
    QRadioButton, QScrollArea, QSplitter, QStackedWidget, QToolBar, QVBoxLayout, QWidget,
)

from . import outfit, season, swap

APP = "MHUR Skin Swapper"
VERSION = "1.0.2"


def base_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def resource_dir() -> str:
    """Bundled read-only data (PyInstaller puts it in _MEIPASS)."""
    return getattr(sys, "_MEIPASS", base_dir())


BASE = base_dir()
SEASONS = os.path.join(BASE, "data", "seasons")
CACHE = os.path.join(BASE, "cache", "img")
CONFIG = os.path.join(BASE, "config.json")


# --------------------------------------------------------------------------- config
def downloads_dir() -> str:
    """The user's Downloads folder (finished .pak files go here by default)."""
    d = os.path.join(os.path.expanduser("~"), "Downloads")
    if sys.platform == "win32":
        try:  # honours a moved Downloads folder
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders") as k:
                d = winreg.QueryValueEx(k, "{374DE290-123F-4565-9164-39C4925E467B}")[0]
        except OSError:
            pass
    return d


def default_config() -> dict:
    cand_exp = [os.path.join(BASE, "tools", "MhurExport", "MhurExport.exe"),
                os.path.join(BASE, "exporter", "bin", "Release", "net10.0", "MhurExport.dll")]
    cand_bl = [r"C:\Program Files\Blender Foundation\Blender 4.2\blender.exe",
               r"C:\Program Files\Blender Foundation\Blender 4.1\blender.exe",
               r"C:\Program Files\Blender Foundation\Blender 4.3\blender.exe"]
    cand_paks = [r"C:\Program Files (x86)\Steam\steamapps\common\MyHeroUltraRumble\HerovsGame\Content\Paks",
                 r"D:\SteamLibrary\steamapps\common\MyHeroUltraRumble\HerovsGame\Content\Paks"]
    first = lambda xs: next((x for x in xs if os.path.exists(x)), "")
    return {"exporter": first(cand_exp), "blender": first(cand_bl), "ue_cmd": "",
            "game_paks": first(cand_paks), "aes": "", "output": downloads_dir(),
            "work": os.path.join(BASE, "work"), "season": "",
            "mods_dir": "", "copy_to_mods": True}


def mods_dir(cfg: dict) -> str:
    """The game's ~Mods folder: set in Settings, or worked out from the Paks folder."""
    if cfg.get("mods_dir"):
        return cfg["mods_dir"]
    paks = cfg.get("game_paks") or ""
    if paks and os.path.isdir(paks):
        for name in ("~Mods", "~mods"):
            if os.path.isdir(os.path.join(paks, name)):
                return os.path.join(paks, name)
        return os.path.join(paks, "~Mods")
    return ""


def load_config() -> dict:
    cfg = default_config()
    if os.path.exists(CONFIG):
        try:
            saved = json.load(open(CONFIG, encoding="utf-8"))
            # keep a detected default only when the saved value is an empty string
            cfg.update({k: v for k, v in saved.items() if v != "" or not cfg.get(k)})
        except Exception:
            pass
    return cfg


def save_config(cfg: dict):
    json.dump(cfg, open(CONFIG, "w", encoding="utf-8"), indent=1)


def seed_seasons():
    """Copy the bundled season database next to the exe on first run."""
    if os.path.isdir(SEASONS) and glob.glob(os.path.join(SEASONS, "*", "season.json")):
        return
    src = os.path.join(resource_dir(), "data", "seasons")
    if os.path.isdir(src) and os.path.abspath(src) != os.path.abspath(SEASONS):
        import shutil
        shutil.copytree(src, SEASONS, dirs_exist_ok=True)


# --------------------------------------------------------------------------- images
class _ImgSignals(QObject):
    loaded = Signal(str, str)   # url, local file


IMG = _ImgSignals()


class _ImgJob(QRunnable):
    def __init__(self, url, path):
        super().__init__()
        self.url, self.path = url, path

    def run(self):
        try:
            req = urllib.request.Request(self.url, headers={"User-Agent": "Mozilla/5.0 (MHUR-Skin-Swapper)"})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path + ".tmp", "wb") as f:
                f.write(data)
            os.replace(self.path + ".tmp", self.path)
            IMG.loaded.emit(self.url, self.path)
        except Exception:
            pass


_pool = QThreadPool()
_pool.setMaxThreadCount(8)
_pending: set[str] = set()


def image_file(url: str) -> str | None:
    """Local cached file for url (download in background if missing)."""
    if not url:
        return None
    if os.path.exists(url):
        return url
    path = os.path.join(CACHE, hashlib.sha1(url.encode()).hexdigest()[:16] + os.path.splitext(url)[1][:5])
    if os.path.exists(path):
        return path
    if url not in _pending:
        _pending.add(url)
        _pool.start(_ImgJob(url, path))
    return None


# --------------------------------------------------------------------------- worker
class Worker(QThread):
    log = Signal(str)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, *a, **kw):
        super().__init__()
        self.fn, self.a, self.kw = fn, a, kw

    def run(self):
        try:
            self.done.emit(self.fn(*self.a, log=self.log.emit, **self.kw))
        except Exception as e:  # noqa
            if not isinstance(e, RuntimeError):  # RuntimeError = friendly, expected message
                self.log.emit(traceback.format_exc())
            else:
                self.log.emit(str(e))
            self.failed.emit(str(e))


# --------------------------------------------------------------------------- widgets
def icon_grid(size: int) -> QListWidget:
    w = QListWidget()
    w.setViewMode(QListWidget.IconMode)
    w.setResizeMode(QListWidget.Adjust)
    w.setMovement(QListWidget.Static)
    w.setIconSize(QSize(size, size))
    w.setGridSize(QSize(size + 40, size + 52))
    w.setWordWrap(True)
    w.setSpacing(6)
    w.setUniformItemSizes(True)
    return w


class ImageItems:
    """Keeps QListWidgetItems in sync with background-downloaded pictures."""

    def __init__(self):
        self.by_url: dict[str, list] = {}
        IMG.loaded.connect(self._loaded)

    def set(self, target, url: str, size: int):
        f = image_file(url)
        if f:
            self._apply(target, f, size)
        else:
            self.by_url.setdefault(url, []).append((target, size))

    def _apply(self, target, f, size):
        pm = QPixmap(f)
        if pm.isNull():
            return
        pm = pm.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        try:
            if isinstance(target, QListWidgetItem):
                target.setIcon(QIcon(pm))
            else:
                target.setPixmap(pm)
        except RuntimeError:
            pass  # widget was deleted

    def _loaded(self, url, f):
        for target, size in self.by_url.pop(url, []):
            self._apply(target, f, size)


class SettingsDialog(QDialog):
    FIELDS = [
        ("exporter", "MhurExport (.exe/.dll)", "file"),
        ("blender", "Blender 4.x (blender.exe)", "file"),
        ("ue_cmd", "UE 4.27 (UE4Editor-Cmd.exe or engine folder)", "file"),
        ("game_paks", "Game Paks folder (…\\HerovsGame\\Content\\Paks)", "dir"),
        ("aes", "Game AES key (0x…)", "text"),
        ("output", "Save finished .pak files to (default: Downloads)", "dir"),
        ("mods_dir", "Game ~Mods folder (empty = Paks\\~Mods)", "dir"),
        ("work", "Work folder (temporary files)", "dir"),
    ]

    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(720)
        self.cfg = dict(cfg)
        lay = QFormLayout(self)
        self.edits = {}
        for key, label, kind in self.FIELDS:
            row = QHBoxLayout()
            e = QLineEdit(self.cfg.get(key, ""))
            row.addWidget(e)
            if kind != "text":
                b = QPushButton("Browse…")
                b.clicked.connect(lambda _=False, e=e, kind=kind: self._browse(e, kind))
                row.addWidget(b)
            self.edits[key] = e
            lay.addRow(label, row)
        self.copy_cb = QCheckBox("Also copy every finished .pak into the game's ~Mods folder")
        self.copy_cb.setChecked(bool(self.cfg.get("copy_to_mods", True)))
        lay.addRow(self.copy_cb)
        note = QLabel("Slot swap only needs the mod. Outfit transfer also needs MhurExport + Blender, "
                      "and Unreal Engine 4.27 to cook the new model. Game Paks + AES key give exact "
                      "results; without them the original models are downloaded from ultrarumble.com.")
        note.setWordWrap(True)
        note.setStyleSheet("color:#888")
        lay.addRow(note)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)

    def _browse(self, e, kind):
        if kind == "dir":
            p = QFileDialog.getExistingDirectory(self, "Choose folder", e.text())
        else:
            p, _ = QFileDialog.getOpenFileName(self, "Choose file", e.text())
        if p:
            e.setText(os.path.normpath(p))

    def values(self):
        v = {k: e.text().strip() for k, e in self.edits.items()}
        v["copy_to_mods"] = self.copy_cb.isChecked()
        return v


# --------------------------------------------------------------------------- main window
class Main(QMainWindow):
    FACE = 96
    THUMB = 128

    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP} {VERSION}")
        self.resize(1180, 820)
        seed_seasons()
        self.cfg = load_config()
        self.imgs = ImageItems()
        self.chars: list[season.Character] = []
        self.mod: swap.ModInfo | None = None
        self.slot: swap.ModSlot | None = None
        self.dst_char: season.Character | None = None
        self.dst_skin: season.Skin | None = None
        self.plan: outfit.OutfitPlan | None = None
        self.merged = None
        self.worker = None
        self._build_ui()
        self.reload_seasons(self.cfg.get("season"))
        self.setAcceptDrops(True)

    # ---------------- ui
    def _build_ui(self):
        tb = QToolBar("Main")
        tb.setMovable(False)
        self.addToolBar(tb)
        tb.addWidget(QLabel(" Season: "))
        self.season_box = QComboBox()
        self.season_box.setMinimumWidth(240)
        self.season_box.currentIndexChanged.connect(self._season_changed)
        tb.addWidget(self.season_box)
        for text, fn in [("Update season (online)", self.update_online),
                         ("Add new skins from game files", self.update_from_game),
                         ("Settings", self.open_settings),
                         ("Open output folder", self.open_output)]:
            a = QAction(text, self)
            a.triggered.connect(fn)
            tb.addAction(a)

        self.steps = QStackedWidget()
        self.crumbs = QHBoxLayout()
        self.crumb_btns = []
        for i, t in enumerate(["1  Mod", "2  Character", "3  Skin", "4  Swap"]):
            b = QPushButton(t)
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, i=i: self.go(i))
            self.crumb_btns.append(b)
            self.crumbs.addWidget(b)
        self.crumbs.addStretch()

        self.steps.addWidget(self._page_mod())
        self.steps.addWidget(self._page_chars())
        self.steps.addWidget(self._page_skins())
        self.steps.addWidget(self._page_swap())

        top = QWidget()
        tl = QVBoxLayout(top)
        tl.addLayout(self.crumbs)
        tl.addWidget(self.steps)
        self.logbox = QPlainTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setMaximumBlockCount(5000)
        self.logbox.setStyleSheet("font-family:Consolas,monospace;font-size:11px")
        split = QSplitter(Qt.Vertical)
        split.addWidget(top)
        split.addWidget(self.logbox)
        split.setSizes([620, 180])
        self.setCentralWidget(split)
        self.go(0)

    def _page_mod(self):
        w = QWidget()
        l = QVBoxLayout(w)
        h = QHBoxLayout()
        b = QPushButton("Open mod (.pak)…")
        b.setMinimumHeight(40)
        b.clicked.connect(self.open_mod_dialog)
        h.addWidget(b)
        h.addWidget(QLabel("or drag a .pak file onto this window"))
        h.addStretch()
        l.addLayout(h)
        self.mod_card = QGroupBox("Mod")
        g = QGridLayout(self.mod_card)
        self.mod_face = QLabel()
        self.mod_face.setFixedSize(self.FACE, self.FACE)
        self.mod_thumb = QLabel()
        self.mod_thumb.setFixedSize(self.THUMB, self.THUMB)
        self.mod_text = QLabel("No mod loaded")
        self.mod_text.setWordWrap(True)
        self.mod_text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        g.addWidget(self.mod_face, 0, 0)
        g.addWidget(self.mod_thumb, 0, 1)
        g.addWidget(self.mod_text, 0, 2)
        g.setColumnStretch(2, 1)
        l.addWidget(self.mod_card)
        self.slot_pick = QComboBox()
        self.slot_pick.currentIndexChanged.connect(self._slot_changed)
        sl = QHBoxLayout()
        sl.addWidget(QLabel("Skin inside the mod:"))
        sl.addWidget(self.slot_pick, 1)
        l.addLayout(sl)
        nb = QPushButton("Next: choose the character to put it on  →")
        nb.setMinimumHeight(36)
        nb.clicked.connect(lambda: self.go(1))
        l.addWidget(nb)
        l.addStretch()
        return w

    def _page_chars(self):
        w = QWidget()
        l = QVBoxLayout(w)
        self.char_search = QLineEdit()
        self.char_search.setPlaceholderText("Search character…")
        self.char_search.textChanged.connect(self._filter_chars)
        l.addWidget(self.char_search)
        self.char_grid = icon_grid(self.FACE)
        self.char_grid.itemClicked.connect(self._char_clicked)
        l.addWidget(self.char_grid)
        return w

    def _page_skins(self):
        w = QWidget()
        l = QVBoxLayout(w)
        self.skin_title = QLabel()
        self.skin_title.setStyleSheet("font-size:16px;font-weight:600")
        l.addWidget(self.skin_title)
        self.skin_grid = icon_grid(self.THUMB)
        self.skin_grid.itemClicked.connect(self._skin_clicked)
        l.addWidget(self.skin_grid)
        return w

    def _page_swap(self):
        w = QWidget()
        outer = QVBoxLayout(w)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        inner = QWidget()
        l = QVBoxLayout(inner)
        sc.setWidget(inner)
        outer.addWidget(sc)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet("font-size:14px")
        l.addWidget(self.summary)

        mode = QGroupBox("What should happen?")
        ml = QVBoxLayout(mode)
        self.rb_outfit = QRadioButton("Outfit transfer – put the mod's clothes on the target character's body "
                                      "(keeps the target's face, hair and body)")
        self.rb_slot = QRadioButton("Slot swap – move the whole modded model onto the chosen skin slot "
                                    "(the mod's own character body comes along)")
        self.rb_outfit.setChecked(True)
        grp = QButtonGroup(self)
        grp.addButton(self.rb_outfit)
        grp.addButton(self.rb_slot)
        self.rb_outfit.toggled.connect(self._mode_changed)
        ml.addWidget(self.rb_outfit)
        ml.addWidget(self.rb_slot)
        l.addWidget(mode)

        self.outfit_box = QGroupBox("Outfit transfer")
        ol = QVBoxLayout(self.outfit_box)
        ab = QHBoxLayout()
        self.btn_analyse = QPushButton("1. Analyse mod")
        self.btn_analyse.clicked.connect(self.analyse)
        self.btn_preview = QPushButton("2. Preview")
        self.btn_preview.clicked.connect(self.preview)
        ab.addWidget(self.btn_analyse)
        ab.addWidget(self.btn_preview)
        ab.addWidget(QLabel("  Push-out from body (mm):"))
        self.margin = QDoubleSpinBox()
        self.margin.setRange(0, 20)
        self.margin.setValue(2.0)
        self.margin.setSingleStep(0.5)
        ab.addWidget(self.margin)
        ab.addStretch()
        ol.addLayout(ab)
        lists = QHBoxLayout()
        g1 = QGroupBox("Mod parts to transfer (ticked = moved onto the target)")
        self.mod_parts = QVBoxLayout(g1)
        g2 = QGroupBox("Target skin parts to hide (ticked = removed, e.g. its old clothes)")
        self.tgt_parts = QVBoxLayout(g2)
        lists.addWidget(g1)
        lists.addWidget(g2)
        ol.addLayout(lists)
        self.preview_img = QLabel("Preview appears here")
        self.preview_img.setAlignment(Qt.AlignCenter)
        self.preview_img.setMinimumHeight(260)
        self.preview_img.setFrameShape(QFrame.StyledPanel)
        ol.addWidget(self.preview_img)
        l.addWidget(self.outfit_box)

        self.btn_build = QPushButton("Build .pak")
        self.btn_build.setMinimumHeight(44)
        self.btn_build.setStyleSheet("font-size:15px;font-weight:600")
        self.btn_build.clicked.connect(self.build)
        self.cb_copy = QCheckBox("Also put it straight into my game's ~Mods folder "
                                 "(a copy is always saved to Downloads)")
        self.cb_copy.setChecked(bool(self.cfg.get("copy_to_mods", True)))
        self.cb_copy.toggled.connect(self._copy_toggled)
        l.addWidget(self.cb_copy)
        l.addWidget(self.btn_build)
        l.addStretch()
        return w

    # ---------------- navigation
    def go(self, i):
        if i >= 1 and not self.mod:
            i = 0
        if i >= 3 and not self.dst_skin:
            i = 2 if self.dst_char else 1
        if i == 2 and not self.dst_char:
            i = 1
        self.steps.setCurrentIndex(i)
        for k, b in enumerate(self.crumb_btns):
            b.setChecked(k == i)
        if i == 3:
            self._refresh_summary()

    def log(self, msg):
        self.logbox.appendPlainText(str(msg))

    def busy(self, on: bool):
        for b in (self.btn_analyse, self.btn_preview, self.btn_build):
            b.setEnabled(not on)
        QApplication.setOverrideCursor(Qt.WaitCursor) if on else QApplication.restoreOverrideCursor()

    def run(self, fn, *a, done=None, **kw):
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self, APP, "Please wait for the current job to finish.")
            return
        self.busy(True)
        self.worker = Worker(fn, *a, **kw)
        self.worker.log.connect(self.log)
        self.worker.done.connect(lambda r: (self.busy(False), done and done(r)))
        self.worker.failed.connect(lambda e: (self.busy(False), QMessageBox.warning(self, APP, e)))
        self.worker.start()

    # ---------------- seasons
    def reload_seasons(self, select=None):
        self.season_box.blockSignals(True)
        self.season_box.clear()
        files = sorted(glob.glob(os.path.join(SEASONS, "*", "season.json")), key=os.path.getmtime, reverse=True)
        for f in files:
            try:
                label = json.load(open(f, encoding="utf-8")).get("label") or os.path.basename(os.path.dirname(f))
            except Exception:
                continue
            self.season_box.addItem(label, f)
        self.season_box.blockSignals(False)
        idx = max(0, self.season_box.findData(select)) if select else 0
        if self.season_box.count():
            self.season_box.setCurrentIndex(idx)
            self._season_changed()
        else:
            self.log("No season database yet – click 'Update season (online)'.")

    def _season_changed(self, *_):
        f = self.season_box.currentData()
        if not f:
            return
        label, self.chars = season.load(f)
        self.cfg["season"] = f
        save_config(self.cfg)
        self.log(f"Season: {label} – {len(self.chars)} characters, {sum(len(c.skins) for c in self.chars)} skins")
        self._fill_chars()
        if self.mod:
            self._show_mod()

    def update_online(self):
        label, ok = QInputDialog.getText(self, "Update season", "Name for this season:",
                                         text=time.strftime("Season %b %Y"))
        if not ok or not label.strip():
            return
        label = label.strip()

        def job(log):
            chars = season.fetch_online(lambda i, n, name: log(f"  {i}/{n} {name}"))
            folder = os.path.join(SEASONS, "".join(c if c.isalnum() or c in "-_ " else "_" for c in label))
            season.save(chars, folder, label)
            return os.path.join(folder, "season.json")
        self.log("Downloading the character and skin list from ultrarumble.com …")
        self.run(job, done=lambda f: (self.log("Season saved."), self.reload_seasons(f)))

    def update_from_game(self):
        paks = self.cfg.get("game_paks")
        if not paks or not os.path.isdir(paks):
            QMessageBox.information(self, APP, "Set the game Paks folder in Settings first.")
            return
        f = self.season_box.currentData()

        def job(log):
            log("Scanning game files …")
            meshes = season.scan_game_install(paks, self.cfg.get("aes") or None)
            if not meshes and self.cfg.get("exporter"):
                out = subprocess.run(outfit.Tools(exporter=self.cfg["exporter"]).exporter_cmd() +
                                     ["list", "--paks", paks, "--filter", "/Mesh/SK_Ch"] +
                                     (["--aes", self.cfg["aes"]] if self.cfg.get("aes") else []),
                                     capture_output=True, text=True).stdout
                meshes = [l.strip() for l in out.splitlines() if l.strip().endswith(".uasset")]
            label, chars = season.load(f)
            n = season.merge_game_meshes(chars, meshes)
            season.save(chars, os.path.dirname(f), label)
            log(f"{len(meshes)} meshes found, {n} new skins added")
            return f
        self.run(job, done=self.reload_seasons)

    # ---------------- mod
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            if u.toLocalFile().lower().endswith(".pak"):
                self.load_mod(u.toLocalFile())
                break

    def open_mod_dialog(self):
        p, _ = QFileDialog.getOpenFileName(self, "Open mod", "", "Unreal pak (*.pak)")
        if p:
            self.load_mod(p)

    def load_mod(self, path):
        try:
            self.mod = swap.open_mod(path)
        except Exception as e:
            QMessageBox.warning(self, APP, f"Could not open the mod:\n{e}")
            return
        self.plan = None
        self.slot_pick.blockSignals(True)
        self.slot_pick.clear()
        for s in sorted(self.mod.slots, key=lambda s: (not s.has_mesh, s.ch)):
            c, sk = season.find_skin(self.chars, s.ch, s.folder)
            name = f"{c.name if c else s.ch} – {sk.name if sk else s.folder}"
            self.slot_pick.addItem(f"{name}   ({'model' if s.has_mesh else 'textures only'}, {len(s.files)} files)", s)
        self.slot_pick.blockSignals(False)
        self.slot = self.mod.main_slot
        if self.slot:
            self.slot_pick.setCurrentIndex([self.slot_pick.itemData(i) for i in range(self.slot_pick.count())].index(self.slot))
        self.log(f"Opened {os.path.basename(path)}: {len(self.mod.files)} files")
        self._show_mod()

    def _slot_changed(self, i):
        if i >= 0:
            self.slot = self.slot_pick.itemData(i)
            self.plan = None
            self._show_mod()

    def _show_mod(self):
        if not self.mod:
            return
        s = self.slot
        if not s:
            self.mod_text.setText(f"<b>{os.path.basename(self.mod.path)}</b><br>No character files found in this mod.")
            return
        c, sk = season.find_skin(self.chars, s.ch, s.folder)
        self.mod_face.clear()
        self.mod_thumb.clear()
        if c:
            self.imgs.set(self.mod_face, c.face, self.FACE)
        if sk:
            self.imgs.set(self.mod_thumb, sk.img, self.THUMB)
        self.mod_text.setText(
            f"<b>{os.path.basename(self.mod.path)}</b><br>"
            f"Character: <b>{c.name if c else s.ch}</b> ({s.ch})<br>"
            f"Replaces skin: <b>{sk.name if sk else '?'}</b> ({s.folder})<br>"
            f"Contains: {'a full model + materials' if s.has_mesh else 'textures/materials only'} – {len(s.files)} files")

    # ---------------- characters / skins
    def _fill_chars(self):
        self.char_grid.clear()
        for c in self.chars:
            it = QListWidgetItem(c.name)
            it.setData(Qt.UserRole, c)
            it.setToolTip(f"{c.name} ({c.ch}) – {len(c.skins)} skins")
            self.char_grid.addItem(it)
            self.imgs.set(it, c.face, self.FACE)

    def _filter_chars(self, t):
        t = t.lower()
        for i in range(self.char_grid.count()):
            it = self.char_grid.item(i)
            c = it.data(Qt.UserRole)
            it.setHidden(bool(t) and t not in c.name.lower() and t not in c.ch.lower())

    def _char_clicked(self, it):
        self.dst_char = it.data(Qt.UserRole)
        self.dst_skin = None
        self.plan = None
        self.skin_title.setText(f"{self.dst_char.name} – pick the skin to swap onto")
        self.skin_grid.clear()
        for s in self.dst_char.skins:
            label = s.name + ((f"\n(+{len(s.colors)} colour" + ("s)" if len(s.colors) > 1 else ")")) if s.colors else "")
            si = QListWidgetItem(label)
            si.setData(Qt.UserRole, s)
            si.setToolTip(f"{s.name}\n{s.mesh}  ({s.folder})" + ("\nColours: " + ", ".join(s.colors) if s.colors else ""))
            self.skin_grid.addItem(si)
            self.imgs.set(si, s.img, self.THUMB)
        self.go(2)

    def _skin_clicked(self, it):
        self.dst_skin = it.data(Qt.UserRole)
        self.plan = None
        self._clear_parts()
        self.preview_img.setText("Preview appears here")
        self.go(3)

    # ---------------- swap page
    def _refresh_summary(self):
        if not (self.mod and self.slot and self.dst_char and self.dst_skin):
            return
        c, sk = season.find_skin(self.chars, self.slot.ch, self.slot.folder)
        self.summary.setText(
            f"From mod: <b>{c.name if c else self.slot.ch}</b> – {sk.name if sk else self.slot.folder}"
            f" &nbsp;&nbsp;→&nbsp;&nbsp; Onto: <b>{self.dst_char.name}</b> – <b>{self.dst_skin.name}</b>"
            f"<br><span style='color:#888'>Note: colour variants of a skin share its model, so they all get the change.</span>")
        self._mode_changed()

    def _mode_changed(self, *_):
        self.outfit_box.setVisible(self.rb_outfit.isChecked())
        self.btn_build.setText("Build outfit .pak" if self.rb_outfit.isChecked() else "Build slot-swap .pak")

    def tools(self) -> outfit.Tools:
        c = self.cfg
        return outfit.Tools(exporter=c.get("exporter", ""), blender=c.get("blender", ""), ue_cmd=c.get("ue_cmd", ""),
                            game_paks=c.get("game_paks", ""), aes=c.get("aes", ""),
                            work=c.get("work") or os.path.join(BASE, "work"))

    def _clear_parts(self):
        for lay in (self.mod_parts, self.tgt_parts):
            while lay.count():
                w = lay.takeAt(0).widget()
                if w:
                    w.deleteLater()

    def analyse(self):
        self.run(outfit.analyse, self.mod, self.slot, self.dst_char.ch, self.dst_skin.folder, self.tools(),
                 done=self._analysed)

    def _analysed(self, plan: outfit.OutfitPlan):
        self.plan = plan
        self._clear_parts()
        kinds = {"outfit": "clothing (new/reshaped)", "head": "head/face/hair", "retextured": "new texture only",
                 "unchanged": "unchanged"}
        for s in plan.slots:
            cb = QCheckBox(f"{s['material']}   – {kinds.get(s['kind'], s['kind'])}")
            cb.setChecked(s["transfer"])
            cb.setProperty("slot", s["material"])
            self.mod_parts.addWidget(cb)
        for m in dict.fromkeys(plan.target_slots):
            cb = QCheckBox(m)
            cb.setChecked(m in plan.default_hidden)
            cb.setProperty("slot", m)
            self.tgt_parts.addWidget(cb)
        for w in plan.warnings:
            self.log("! " + w)
        self.log("Analysis done – check the parts, then Preview or Build.")

    def _choices(self):
        ts = [self.mod_parts.itemAt(i).widget() for i in range(self.mod_parts.count())]
        hs = [self.tgt_parts.itemAt(i).widget() for i in range(self.tgt_parts.count())]
        return ([c.property("slot") for c in ts if c and c.isChecked()],
                [c.property("slot") for c in hs if c and c.isChecked()])

    def preview(self):
        if not self.plan:
            QMessageBox.information(self, APP, "Click 'Analyse mod' first.")
            return
        transfer, hide = self._choices()
        t = self.tools()
        png = os.path.join(t.work, "outfit", "preview.png")

        def job(log):
            merged = outfit.build_geometry(self.plan, transfer, hide, t, self.margin.value(), log=log)
            outfit.preview(t, png, [self.plan.mod_glb, self.plan.target_glb, merged], log=log)
            return png
        self.run(job, done=lambda p: self.preview_img.setPixmap(
            QPixmap(p).scaled(1000, 360, Qt.KeepAspectRatio, Qt.SmoothTransformation)))

    def build(self):
        if not (self.mod and self.slot and self.dst_char and self.dst_skin):
            return
        out_dir = self.cfg.get("output") or downloads_dir()
        os.makedirs(out_dir, exist_ok=True)
        ch, folder = self.dst_char.ch, self.dst_skin.folder
        if self.rb_slot.isChecked():
            out = os.path.join(out_dir, swap.output_name(self.mod.path, ch, folder))
            self.run(swap.slot_swap, self.mod, self.slot, ch, folder, out, done=self._built)
            return
        if not self.plan:
            QMessageBox.information(self, APP, "Click 'Analyse mod' first.")
            return
        transfer, hide = self._choices()
        if not transfer:
            QMessageBox.information(self, APP, "Tick at least one mod part to transfer.")
            return
        t = self.tools()
        out = os.path.join(out_dir, outfit.output_name(self.mod.path, ch, folder))

        def job(log):
            merged = outfit.build_geometry(self.plan, transfer, hide, t, self.margin.value(), log=log)
            return outfit.build_pak(self.mod, self.slot, ch, folder, self.plan, merged, transfer, hide, out, t, log=log)
        self.run(job, done=self._built)

    def _copy_toggled(self, on):
        self.cfg["copy_to_mods"] = bool(on)
        save_config(self.cfg)

    def copy_to_mods(self, out: str) -> tuple[str, str]:
        """Copy a finished .pak into ~Mods. Returns (copied path, problem)."""
        if not (self.cfg.get("copy_to_mods", True) and out.lower().endswith(".pak") and os.path.isfile(out)):
            return "", ""
        d = mods_dir(self.cfg)
        if not d:
            return "", ("Your game folder isn't set, so it wasn't copied to ~Mods.\n"
                        "Set 'Game Paks folder' in Settings to turn this on.")
        try:
            os.makedirs(d, exist_ok=True)
            dst = os.path.join(d, os.path.basename(out))
            shutil.copy2(out, dst)
            return dst, ""
        except OSError as e:
            return "", f"Couldn't copy it to {d}: {e}"

    def _built(self, out):
        self.log(f"Saved: {out}")
        copied, problem = self.copy_to_mods(out)
        if copied:
            self.log(f"Copied into the game: {copied}")
        if problem:
            self.log(problem)
        box = QMessageBox(self)
        box.setWindowTitle(APP)
        box.setIcon(QMessageBox.Information)
        text = f"Your mod is ready:\n{os.path.basename(out)}\n\nSaved in:\n{os.path.dirname(out)}"
        if copied:
            text += f"\n\nAlso copied into your game's mods folder:\n{os.path.dirname(copied)}\nJust start the game."
        box.setText(text)
        box.setInformativeText(problem or ("" if copied else
                               "To use it, copy the .pak into  …\\HerovsGame\\Content\\Paks\\~Mods\\"))
        show = box.addButton("Show in Downloads", QMessageBox.ActionRole)
        show_mods = box.addButton("Show in ~Mods", QMessageBox.ActionRole) if copied else None
        box.addButton(QMessageBox.Ok)
        box.exec()
        target = out if box.clickedButton() is show else copied if (show_mods and box.clickedButton() is show_mods) else ""
        if target:
            if sys.platform == "win32":
                subprocess.Popen(["explorer", "/select,", os.path.normpath(target)])
            else:
                QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(target)))

    # ---------------- misc
    def open_settings(self):
        d = SettingsDialog(self.cfg, self)
        if d.exec():
            self.cfg.update(d.values())
            save_config(self.cfg)
            self.cb_copy.setChecked(bool(self.cfg.get("copy_to_mods", True)))
            self.log("Settings saved.")

    def open_output(self):
        p = self.cfg.get("output") or downloads_dir()
        os.makedirs(p, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(p))


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP)
    app.setStyle("Fusion")
    icon = os.path.join(resource_dir(), "assets", "icon.png")
    if os.path.exists(icon):
        app.setWindowIcon(QIcon(icon))
    if sys.platform == "win32":  # show our icon (not Python's) on the taskbar
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MHURSkinSwapper")
        except Exception:
            pass
    w = Main()
    w.show()
    if len(sys.argv) > 1 and sys.argv[1].lower().endswith(".pak"):
        w.load_mod(sys.argv[1])
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
