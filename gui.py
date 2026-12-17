#!/usr/bin/env python3
"""
Media Renamer - a small desktop window for rename_media.py.

Pick (or drop) a folder, let the local model describe each photo/video, tweak any
names you don't like, then rename. Everything runs on this computer.

    rename-media-gui           (after running install.py)
    python3 gui.py             (needs: pip install PySide6)
"""
import base64
import re
import sys
import time
from pathlib import Path

from PySide6.QtCore import QSettings, QSize, Qt, QThread, Signal
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QHeaderView,
    QLabel, QMainWindow, QMessageBox, QPushButton, QProgressBar, QSplitter, QStackedWidget,
    QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rename_media as rm  # noqa: E402

LENGTHS = {"Short (2–4 words)": (2, 4), "Medium (3–6 words)": (3, 6), "Long (5–8 words)": (5, 8)}
COL_CHECK, COL_OLD, COL_NEW, COL_STATUS = range(4)
BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


# --------------------------------------------------------------------------- background work

class Describer(QThread):
    """Runs the model over the rows one at a time, off the UI thread."""
    preview = Signal(int, bytes)        # row, JPEG bytes
    described = Signal(int, str, str)   # row, stem, raw model text
    failed = Signal(int, str)           # row, error
    started_row = Signal(int)

    def __init__(self, items, model, lo, hi):
        super().__init__()
        self.items, self.model, self.lo, self.hi = items, model, lo, hi
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        for row, it in enumerate(self.items):
            if self._stop:
                return
            if it["stem"] is not None:      # already done (e.g. after a stop/restart)
                continue
            self.started_row.emit(row)
            try:
                images = rm.load_images(it["primary"])
                self.preview.emit(row, base64.b64decode(images[len(images) // 2]))
                raw = rm.describe(it["primary"], self.model, self.lo, self.hi, images=images)
                self.described.emit(row, rm.slugify(raw, self.hi), raw.strip())
            except Exception as e:
                self.failed.emit(row, str(e))


# --------------------------------------------------------------------------- window

class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Media Renamer")
        self.resize(1100, 680)
        self.setAcceptDrops(True)
        self.settings = QSettings("media-renamer", "gui")
        self.items = []           # one dict per row
        self.sources = []         # what the user picked: folder(s) or files
        self.worker = None
        self.touched_folders = set()
        self.started_at = None
        self._updating = False

        # ---- top bar
        self.pick_btn = QPushButton("Choose Folder…")
        self.pick_btn.clicked.connect(self.choose_folder)
        self.path_label = QLabel("No folder chosen")
        self.path_label.setStyleSheet("color: palette(placeholder-text);")
        self.recursive = QCheckBox("Include subfolders")
        self.recursive.setChecked(self.settings.value("recursive", False, type=bool))
        self.recursive.toggled.connect(self.reload)
        self.model_box = QComboBox()
        self.model_box.setMinimumWidth(160)
        self.length_box = QComboBox()
        self.length_box.addItems(LENGTHS)
        self.length_box.setCurrentText(self.settings.value("length", "Medium (3–6 words)"))

        top = QHBoxLayout()
        top.addWidget(self.pick_btn)
        top.addWidget(self.path_label, 1)
        top.addWidget(self.recursive)
        top.addSpacing(12)
        top.addWidget(QLabel("Model:"))
        top.addWidget(self.model_box)
        top.addWidget(QLabel("Length:"))
        top.addWidget(self.length_box)

        # ---- table (or a drop hint when empty)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["", "Current name", "New name (double-click to edit)", "Status"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setIconSize(QSize(44, 44))
        self.table.verticalHeader().setDefaultSectionSize(50)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(COL_CHECK, QHeaderView.Fixed)
        self.table.setColumnWidth(COL_CHECK, 80)
        h.setSectionResizeMode(COL_OLD, QHeaderView.Stretch)
        h.setSectionResizeMode(COL_NEW, QHeaderView.Stretch)
        h.setSectionResizeMode(COL_STATUS, QHeaderView.ResizeToContents)
        self.table.itemChanged.connect(self.on_item_changed)
        self.table.itemSelectionChanged.connect(self.show_selected)

        hint = QLabel("Drop a folder or photos/videos here\n\nor click “Choose Folder…”")
        hint.setAlignment(Qt.AlignCenter)
        hint.setStyleSheet("font-size: 18px; color: palette(placeholder-text); border: 2px dashed palette(placeholder-text);"
                           "border-radius: 12px; margin: 30px;")
        self.stack = QStackedWidget()
        self.stack.addWidget(hint)
        self.stack.addWidget(self.table)

        # ---- preview pane
        self.preview = QLabel("Select a row to preview")
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumSize(280, 220)
        self.preview.setStyleSheet("color: palette(placeholder-text);")
        self.detail = QTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setMaximumHeight(130)
        side = QWidget()
        sl = QVBoxLayout(side)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.addWidget(self.preview, 1)
        sl.addWidget(self.detail)

        split = QSplitter()
        split.addWidget(self.stack)
        split.addWidget(side)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        split.setSizes([760, 320])

        # ---- bottom bar
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setMaximumWidth(220)
        self.status = QLabel("")
        self.describe_btn = QPushButton("Describe")
        self.describe_btn.clicked.connect(self.start_or_stop)
        self.undo_btn = QPushButton("Undo Last Rename")
        self.undo_btn.clicked.connect(self.undo)
        self.rename_btn = QPushButton("Rename")
        self.rename_btn.setDefault(True)
        self.rename_btn.clicked.connect(self.rename)

        bottom = QHBoxLayout()
        bottom.addWidget(self.progress)
        bottom.addWidget(self.status, 1)
        bottom.addWidget(self.describe_btn)
        bottom.addWidget(self.undo_btn)
        bottom.addWidget(self.rename_btn)

        root = QWidget()
        lay = QVBoxLayout(root)
        lay.addLayout(top)
        lay.addWidget(split, 1)
        lay.addLayout(bottom)
        self.setCentralWidget(root)

        self.load_models()
        self.update_buttons()

    # ------------------------------------------------------------------ setup / loading

    def load_models(self):
        self.model_box.clear()
        try:
            models = rm.list_models()
        except RuntimeError:
            models = []
            self.status.setText("⚠️ Ollama isn't running. Start the Ollama app (or run install.py), then reopen this window.")
        self.model_box.addItems(models or [rm.DEFAULT_MODEL])
        want = self.settings.value("model", rm.DEFAULT_MODEL)
        for name in (want, f"{want}:latest", rm.DEFAULT_MODEL):
            if name in models:
                self.model_box.setCurrentText(name)
                break

    def choose_folder(self):
        start = self.settings.value("folder", str(Path.home() / "Pictures"))
        folder = QFileDialog.getExistingDirectory(self, "Choose a folder of photos and videos", start)
        if folder:
            self.open_sources([Path(folder)])

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [Path(u.toLocalFile()) for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.open_sources(paths)

    def open_sources(self, paths):
        if self.busy():
            return
        self.sources = paths
        self.path_label.setStyleSheet("")
        if len(paths) == 1 and paths[0].is_dir():
            self.settings.setValue("folder", str(paths[0]))
            self.path_label.setText(str(paths[0]))
        else:
            self.path_label.setText(f"{len(paths)} items dropped")
        self.touched_folders = set()
        self.reload()
        if self.items:
            self.start()

    def reload(self):
        if not self.sources or self.busy():
            return
        self.settings.setValue("recursive", self.recursive.isChecked())
        groups = rm.group_files(rm.collect(self.sources, self.recursive.isChecked()))
        self.items = [{"primary": p, "members": m, "stem": None, "raw": "", "jpeg": None,
                       "state": "waiting", "error": "", "locked": bool(rm.locked_members(m))}
                      for p, m in groups]
        self._updating = True
        self.table.setRowCount(len(self.items))
        for row, it in enumerate(self.items):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            chk.setCheckState(Qt.Unchecked)
            self.table.setItem(row, COL_CHECK, chk)
            for col in (COL_OLD, COL_NEW, COL_STATUS):
                cell = QTableWidgetItem()
                flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
                cell.setFlags(flags | Qt.ItemIsEditable if col == COL_NEW else flags)
                self.table.setItem(row, col, cell)
            self.refresh_row(row)
        self._updating = False
        self.stack.setCurrentIndex(1 if self.items else 0)
        self.progress.setMaximum(max(1, len(self.items)))
        self.progress.setValue(0)
        if not self.items and self.sources:
            self.status.setText("No photos or videos found there.")
        else:
            self.status.setText(f"{len(self.items)} item(s).")
        self.update_buttons()

    # ------------------------------------------------------------------ rows

    def refresh_row(self, row):
        it = self.items[row]
        prev, self._updating = self._updating, True
        old = it["primary"].name
        extra = len(it["members"]) - 1
        old_cell = self.table.item(row, COL_OLD)
        old_cell.setText(old + (f"  (+{extra})" if extra else ""))
        old_cell.setToolTip("\n".join(m.name for m in it["members"]))
        new_cell = self.table.item(row, COL_NEW)
        new_cell.setText(it["stem"] + it["primary"].suffix if it["stem"] else "")
        labels = {"waiting": "Waiting", "working": "Describing…", "ready": "Ready",
                  "same": "Already named", "failed": "Failed", "renamed": "✓ Renamed"}
        st = self.table.item(row, COL_STATUS)
        st.setText(labels[it["state"]] + ("  🔒" if it.get("locked") else ""))
        st.setToolTip(it["error"] or ("Locked in Finder. It can still be renamed and stays locked."
                                      if it.get("locked") else ""))
        if it["jpeg"]:
            img = QImage.fromData(it["jpeg"])
            self.table.item(row, COL_CHECK).setIcon(QIcon(QPixmap.fromImage(img).scaled(
                44, 44, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
        self._updating = prev

    def set_checked(self, row, on):
        prev, self._updating = self._updating, True
        self.table.item(row, COL_CHECK).setCheckState(Qt.Checked if on else Qt.Unchecked)
        self._updating = prev

    def on_item_changed(self, cell):
        if self._updating:
            return
        row = cell.row()
        it = self.items[row]
        if cell.column() == COL_NEW:
            text = cell.text().strip()
            if text.lower().endswith(it["primary"].suffix.lower()):
                text = text[: -len(it["primary"].suffix)]
            text = re.sub(r"\s+", " ", BAD_CHARS.sub(" ", text)).strip(" .")
            if text:
                it["stem"] = text
                if it["state"] in ("same", "failed", "waiting"):
                    it["state"] = "ready"
                self.set_checked(row, text != it["primary"].stem)
            self.refresh_row(row)
        self.update_buttons()

    def show_selected(self):
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        it = self.items[rows[0].row()]
        if it["jpeg"]:
            pm = QPixmap.fromImage(QImage.fromData(it["jpeg"]))
            self.preview.setPixmap(pm.scaled(self.preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            self.preview.setText("No preview yet")
        lines = [f"<b>{it['primary'].name}</b>"]
        if len(it["members"]) > 1:
            lines.append("Renamed together: " + ", ".join(m.name for m in it["members"]))
        if it["raw"]:
            lines.append(f"Model said: <i>{it['raw']}</i>")
        if it["error"]:
            lines.append(f"<span style='color:#c33'>Error: {it['error']}</span>")
        self.detail.setHtml("<br>".join(lines))

    # ------------------------------------------------------------------ describing

    def busy(self):
        return self.worker is not None and self.worker.isRunning()

    def start_or_stop(self):
        if self.busy():
            self.worker.stop()
            self.describe_btn.setEnabled(False)
            self.status.setText("Stopping after the current item…")
        else:
            self.start()

    def start(self):
        if not self.items:
            return
        model = self.model_box.currentText()
        try:
            rm.check_ollama(model)
        except RuntimeError as e:
            QMessageBox.warning(self, "Can't describe", str(e))
            return
        self.settings.setValue("model", model)
        self.settings.setValue("length", self.length_box.currentText())
        lo, hi = LENGTHS[self.length_box.currentText()]
        self.worker = Describer(self.items, model, lo, hi)
        self.worker.started_row.connect(self.on_started_row)
        self.worker.preview.connect(self.on_preview)
        self.worker.described.connect(self.on_described)
        self.worker.failed.connect(self.on_failed)
        self.worker.finished.connect(self.on_finished)
        self.started_at = time.time()
        self.done_count = 0
        self.todo_count = sum(1 for it in self.items if it["stem"] is None)
        self.worker.start()
        self.update_buttons()

    def on_started_row(self, row):
        self.items[row]["state"] = "working"
        self.refresh_row(row)
        eta = ""
        if self.done_count:
            left = (time.time() - self.started_at) / self.done_count * (self.todo_count - self.done_count)
            eta = f" — about {int(left // 60)}m {int(left % 60)}s left" if left >= 60 else f" — about {int(left)}s left"
        self.status.setText(f"Describing {self.done_count + 1} of {self.todo_count}{eta}")

    def on_preview(self, row, jpeg):
        self.items[row]["jpeg"] = jpeg
        self.refresh_row(row)
        if self.table.currentRow() == row:
            self.show_selected()

    def on_described(self, row, stem, raw):
        it = self.items[row]
        it.update(stem=stem, raw=raw, state="same" if stem == it["primary"].stem else "ready")
        self.refresh_row(row)
        self.set_checked(row, it["state"] == "ready")
        self.step_done(row)

    def on_failed(self, row, err):
        it = self.items[row]
        it.update(state="failed", error=err)
        self.refresh_row(row)
        self.step_done(row)

    def step_done(self, row):
        self.done_count += 1
        self.progress.setValue(sum(1 for it in self.items if it["state"] not in ("waiting", "working")))
        if self.table.currentRow() == row:
            self.show_selected()
        self.update_buttons()

    def on_finished(self):
        failed = sum(1 for it in self.items if it["state"] == "failed")
        ready = sum(1 for it in self.items if it["state"] == "ready")
        waiting = sum(1 for it in self.items if it["state"] in ("waiting", "working"))
        for row, it in enumerate(self.items):
            if it["state"] == "working":
                it["state"] = "waiting"
                self.refresh_row(row)
        msg = f"{ready} ready to rename"
        if failed:
            msg += f", {failed} failed (hover the status to see why)"
        if waiting:
            msg += f", {waiting} not described yet"
        self.status.setText(msg + ".")
        self.update_buttons()

    # ------------------------------------------------------------------ rename / undo

    def checked_rows(self):
        return [r for r in range(len(self.items))
                if self.table.item(r, COL_CHECK).checkState() == Qt.Checked and self.items[r]["stem"]]

    def rename(self):
        rows = self.checked_rows()
        if not rows:
            return
        locked = [r for r in rows if rm.locked_members(self.items[r]["members"])]
        allow_locked = False
        if locked:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Question)
            box.setWindowTitle("Locked files")
            box.setText(f"{len(locked)} of the selected items are locked in Finder.")
            box.setInformativeText("Rename them anyway? They'll stay locked under the new name.")
            yes = box.addButton("Rename Them Too", QMessageBox.AcceptRole)
            box.addButton("Skip Locked Files", QMessageBox.RejectRole)
            box.setDefaultButton(yes)
            box.exec()
            allow_locked = box.clickedButton() is yes
            if not allow_locked:
                rows = [r for r in rows if r not in locked]
        run_id = rm.new_run_id()
        taken, done, errors = set(), 0, []
        for row in rows:
            it = self.items[row]
            try:
                pairs = rm.rename_group(it["members"], it["stem"], run_id, taken, allow_locked=allow_locked)
            except OSError as e:
                errors.append(f"{it['primary'].name}: {e}")
                continue
            mapping = dict(pairs)
            it["members"] = [mapping.get(m, m) for m in it["members"]]
            it["primary"] = mapping.get(it["primary"], it["primary"])
            it["stem"] = it["primary"].stem
            it["state"] = "renamed"
            it["locked"] = bool(rm.locked_members(it["members"]))
            self.touched_folders.add(it["primary"].parent)
            self.set_checked(row, False)
            self.refresh_row(row)
            done += 1
        self.status.setText(f"Renamed {done} item(s). Use “Undo Last Rename” to put them back.")
        if errors:
            QMessageBox.warning(self, "Some files couldn't be renamed", "\n".join(errors[:20]))
        self.update_buttons()

    def undo_folders(self):
        folders = set(self.touched_folders)
        for s in self.sources:
            if s.is_dir():
                folders.add(s)
        return [f for f in folders if rm.has_undo(f)]

    def undo(self):
        folders = self.undo_folders()
        if not folders:
            return
        if QMessageBox.question(self, "Undo", "Put back the original names from the last rename?") != QMessageBox.Yes:
            return
        total = 0
        for f in folders:
            try:
                total += rm.undo(f, out=lambda *_: None)
            except RuntimeError:
                pass
        self.touched_folders = set()
        # names changed on disk: rebuild the list from the folder(s)
        if any(s.is_dir() for s in self.sources):
            self.reload()
        self.status.setText(f"Restored {total} file name(s).")
        self.update_buttons()

    # ------------------------------------------------------------------ state

    def update_buttons(self):
        busy = self.busy()
        n = len(self.checked_rows()) if self.items else 0
        self.rename_btn.setText(f"Rename {n} Selected" if n else "Rename")
        self.rename_btn.setEnabled(n > 0 and not busy)
        self.undo_btn.setEnabled(not busy and bool(self.undo_folders()))
        pending = any(it["stem"] is None for it in self.items)
        self.describe_btn.setText("Stop" if busy else "Describe")
        self.describe_btn.setEnabled(busy or pending)
        for w in (self.pick_btn, self.recursive, self.model_box, self.length_box):
            w.setEnabled(not busy)

    def closeEvent(self, e):
        if self.busy():
            self.worker.stop()
            self.worker.wait(2000)
        super().closeEvent(e)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Media Renamer")
    icon = Path(__file__).resolve().parent / "assets" / "icon.png"
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))  # also the Dock icon on macOS
    w = Window()
    w.show()
    if len(sys.argv) > 1:
        w.open_sources([Path(a).expanduser() for a in sys.argv[1:]])
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
