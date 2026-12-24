# SPDX-License-Identifier: GPL-2.0-or-later
"""Uncharted Trilogy ucmod Tool: browse the games' characters, models and textures, export them, make mods, start the game."""
import hashlib
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback

from PySide6.QtCore import (QAbstractListModel, QFile, QItemSelectionModel, QModelIndex, QObject, QPointF, QProcess, QProcessEnvironment,
                            QRectF, QRunnable, QSize, Qt, QThreadPool, QTimer, QUrl, Signal)
from PySide6.QtGui import (QAction, QColor, QDesktopServices, QFont, QFontDatabase, QFontMetrics, QGuiApplication, QIcon,
                           QImage, QKeySequence, QOffscreenSurface, QOpenGLContext, QPainter, QPainterPath, QPen, QPixmap, QSurfaceFormat)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QAbstractButton, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListView, QMainWindow, QMenuBar,
                               QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy,
                               QStackedLayout, QStyle, QStyledItemDelegate, QToolButton, QVBoxLayout, QWidget)

from . import library as lib
from . import looks
from .viewer import ImageView, ModelView, Snapshots, surface_format

TITLE = 'Uncharted Trilogy ucmod Tool'
HERE = os.path.dirname(os.path.abspath(__file__))
SERIF, MONO, SANS = 'Lora', 'Space Mono', 'DM Sans'
BG, PANEL, RAISED, LINE = '#15171b', '#1b1e23', '#262a31', '#2c313a'
TEXT, MUTED, FAINT, ACCENT, BLUE = '#eceae5', '#949ca8', '#646c78', '#e39b83', '#86a3bb'

STYLE = f'''
* {{ font-family: "{SANS}"; font-size: 14px; color: {TEXT}; outline: none; }}
#window, QDialog, QMessageBox {{ background: {BG}; }}
#bar {{ background: {PANEL}; border-bottom: 1px solid {LINE}; }}
#side, #inspector {{ background: {PANEL}; }}
#side {{ border-right: 1px solid {LINE}; }}
#inspector {{ border-left: 1px solid {LINE}; }}
#brand {{ font-family: "{SERIF}"; font-size: 17px; }}
#name {{ font-family: "{SERIF}"; font-size: 25px; }}
#mono {{ font-family: "{MONO}"; font-size: 11px; color: {MUTED}; }}
#small {{ font-size: 12px; color: {MUTED}; }}
#small[bad="true"] {{ color: {ACCENT}; }}
#section {{ font-size: 12px; font-weight: 600; color: {MUTED}; }}
#message {{ font-size: 15px; color: {MUTED}; }}
QMenuBar {{ background: transparent; }}
QMenuBar::item {{ padding: 5px 11px; background: transparent; color: {MUTED}; border-radius: 6px; }}
QMenuBar::item:selected {{ background: {RAISED}; color: {TEXT}; }}
QMenu {{ background: #20242a; border: 1px solid #363c46; padding: 5px; border-radius: 8px; }}
QMenu::item {{ padding: 7px 30px 7px 13px; border-radius: 5px; }}
QMenu::item:selected {{ background: #323843; }}
QMenu::item:disabled {{ color: {FAINT}; }}
QMenu::separator {{ height: 1px; background: #323843; margin: 5px 8px; }}
QLineEdit {{ background: {BG}; border: 1px solid {LINE}; border-radius: 8px; padding: 7px 10px; selection-background-color: #4b6377; }}
QLineEdit:focus {{ border-color: {BLUE}; }}
#search {{ padding-left: 32px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; background: {BG}; border: 1px solid #59626f; border-radius: 4px; }}
QCheckBox::indicator:checked {{ background: #e39b80; border-color: #e39b80; image: url("{HERE.replace(os.sep, '/')}/check.svg"); }}
QListView {{ background: transparent; border: none; }}
QFileDialog QListView, QFileDialog QTreeView {{ background: {BG}; color: #e6e3dc; border: 1px solid {LINE}; border-radius: 8px;
    selection-background-color: #323843; }}
QFileDialog QTreeView::item {{ padding: 3px; }}
QFileDialog QTreeView::item:selected, QFileDialog QListView::item:selected {{ background: #323843; color: #ffffff; }}
QHeaderView, QHeaderView::section {{ background: {BG}; color: #9aa1ab; border: none; padding: 4px 6px; }}
QScrollArea, #plain {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 11px; margin: 0; }}
QScrollBar::handle:vertical {{ background: #3b414c; border-radius: 3px; min-height: 36px; margin: 2px 3px 2px 2px; }}
QScrollBar::handle:vertical:hover {{ background: #59626f; }}
QScrollBar:horizontal {{ background: transparent; height: 11px; }}
QScrollBar::handle:horizontal {{ background: #3b414c; border-radius: 3px; min-width: 36px; margin: 2px; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; height: 0; width: 0; }}
QPushButton {{ background: {RAISED}; border: 1px solid #363c46; border-radius: 8px; padding: 8px 14px; }}
QPushButton:hover {{ background: #303640; border-color: #465060; }}
QPushButton:pressed {{ background: #22262c; }}
QPushButton:focus {{ border-color: {BLUE}; }}
QPushButton:disabled {{ color: {FAINT}; background: #1f2227; border-color: #282c33; }}
#main {{ background: {ACCENT}; border-color: {ACCENT}; color: #23150f; font-weight: 600; }}
#main:hover {{ background: #efb09a; border-color: #efb09a; }}
#main:pressed {{ background: #cf8770; }}
#main:focus {{ border-color: #ffffff; }}
#main:disabled {{ background: #4a3d39; border-color: #4a3d39; color: #a08c85; }}
#link {{ background: transparent; border: none; padding: 2px 0; color: {BLUE}; text-align: left; }}
#link:hover {{ color: #b3cbdf; }}
#link:focus {{ color: #ffffff; }}
#icon {{ background: transparent; border: none; border-radius: 6px; color: {MUTED}; font-size: 15px; padding: 0; }}
#icon:hover {{ background: #343a45; color: {TEXT}; }}
#icon:focus {{ background: #343a45; }}
#shut {{ background: transparent; border: none; border-radius: 6px; color: {MUTED}; font-size: 15px; }}
#shut:hover {{ background: #c8553d; color: #ffffff; }}
#tools {{ background: rgba(24, 27, 32, 225); border: 1px solid #343a45; border-radius: 12px; }}
#tool {{ background: transparent; border: none; border-radius: 8px; padding: 7px 13px; color: {MUTED}; }}
#tool:hover {{ color: {TEXT}; background: #2b3038; }}
#tool:checked {{ color: {TEXT}; background: #39414d; }}
#tool:focus {{ color: #ffffff; }}
#part {{ background: #21252b; border: 1px solid #2b3038; border-radius: 9px; }}
QComboBox {{ background: {BG}; border: 1px solid {LINE}; border-radius: 8px; padding: 7px 11px; }}
QComboBox:focus {{ border-color: {BLUE}; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox QAbstractItemView {{ background: #20242a; selection-background-color: #323843; border: 1px solid #363c46; padding: 4px; }}
QPlainTextEdit {{ background: #101215; border: 1px solid {LINE}; border-radius: 8px; padding: 6px; font-family: "{MONO}"; font-size: 12px; }}
QToolTip {{ background: #2b3038; color: {TEXT}; border: 1px solid #434b58; padding: 5px 7px; font-size: 12px; }}
'''


def count(n, what):
    return f'{n:,} {what}' + ('' if n == 1 else 's')


def font(family, size, weight=QFont.Weight.Normal):
    f = QFont(family)
    f.setPixelSize(size)
    f.setWeight(weight)
    return f


def draw_switch(p, r, on, enabled=True):
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor((ACCENT if on else '#3b424d') if enabled else '#2a2e35'))
    p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
    d = r.height() - 6
    x = r.right() - d - 2 if on else r.left() + 3
    p.setBrush(QColor('#ffffff' if on else '#aab2be' if enabled else '#4a505a'))
    p.drawEllipse(QRectF(x, r.top() + 3, d, d))


class Switch(QAbstractButton):
    def __init__(self, on=False, tip=''):
        super().__init__(checkable=True, checked=on, toolTip=tip)
        self.setFixedSize(34, 20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        draw_switch(p, QRectF(1, 1, 32, 18), self.isChecked(), self.isEnabled())
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(BLUE), 1.2))
            p.drawRoundedRect(QRectF(0.6, 0.6, 32.8, 18.8), 9.4, 9.4)


class Segments(QWidget):
    """A row of choices with a lit background under the chosen one."""
    chosen = Signal(str)

    def __init__(self, items, stretch=False):
        super().__init__()
        self.items, self.current, self.hover, self.stretch = items, items[0][0], None, stretch
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setFixedHeight(34)
        self.font_ = font(SANS, 13, QFont.Weight.Medium)
        self.setMinimumWidth(self.sizeHint().width())

    def sizeHint(self):
        return QSize(sum(QFontMetrics(self.font_).horizontalAdvance(t) + 24 for _, t in self.items) + 6, 34)

    def boxes(self):
        fm = QFontMetrics(self.font_)
        widths = [fm.horizontalAdvance(t) + 24 for _, t in self.items]
        more = (self.width() - 6 - sum(widths)) / len(widths) if self.stretch else 0
        x, out = 3.0, []
        for w in widths:
            out.append(QRectF(x, 3, w + more, self.height() - 6))
            x += w + more
        return out

    def set(self, key):
        self.current = key
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(BLUE if self.hasFocus() else LINE), 1))
        p.setBrush(QColor(BG))
        p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), 9, 9)
        p.setFont(self.font_)
        for (key, text), r in zip(self.items, self.boxes()):
            if key == self.current:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor('#343b46'))
                p.drawRoundedRect(r, 7, 7)
            p.setPen(QColor(TEXT if key in (self.current, self.hover) else MUTED))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)

    def at(self, pos):
        return next((k for (k, _), r in zip(self.items, self.boxes()) if r.contains(pos)), None)

    def mouseMoveEvent(self, e):
        self.hover = self.at(e.position())
        self.update()

    def leaveEvent(self, _e):
        self.hover = None
        self.update()

    def mousePressEvent(self, e):
        self.choose(self.at(e.position()))

    def choose(self, key):
        if key and key != self.current:
            self.set(key)
            self.chosen.emit(key)

    def keyPressEvent(self, e):
        step = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1}.get(e.key())
        if step is None:
            return super().keyPressEvent(e)
        keys = [k for k, _ in self.items]
        self.choose(keys[max(0, min(len(keys) - 1, keys.index(self.current) + step))])


class Choice(QComboBox):
    """A combo box with its arrow (style sheets drop the usual one)."""

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(MUTED), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        x, y = self.width() - 19, self.height() // 2 - 2
        p.drawLine(x, y, x + 4, y + 4)
        p.drawLine(x + 4, y + 4, x + 8, y)


class SearchBox(QLineEdit):
    def __init__(self, **more):
        super().__init__(objectName='search', clearButtonEnabled=True, **more)

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(MUTED), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        y = self.height() / 2
        p.drawEllipse(QPointF(16.5, y - 1), 4.8, 4.8)
        p.drawLine(QPointF(20.2, y + 2.7), QPointF(23.6, y + 6.1))


class Logo(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(26, 26)
        self.svg = QSvgRenderer(os.path.join(HERE, 'icon.svg'))

    def paintEvent(self, _e):
        self.svg.render(QPainter(self))


# ---- the list on the left -------------------------------------------------------------------------------------------

KIND, NAME, ITEM = Qt.ItemDataRole.UserRole, Qt.ItemDataRole.UserRole + 1, Qt.ItemDataRole.UserRole + 2
# the names people know and the ones the files use
ALIASES = {'drake': ('hero',), 'nathan': ('hero',), 'nate': ('hero',), 'sully': ('sullivan',), 'victor': ('sullivan',),
           'multiplayer': ('mp-',), 'enemy': ('sol-', 'pir-', 'pirate', 'agent', 'merc')}


class Entries(QAbstractListModel):
    """Everything of the chosen tab (rows), and what of it matches the search (shown)."""

    def __init__(self):
        super().__init__()
        self.rows, self.shown, self.on = [], [], set()

    def fill(self, rows, text=''):
        self.rows = rows           # (kind, name, item, title)
        self.search(text)

    def search(self, text):
        words = text.lower().split()

        def fits(row):
            t = f'{row[1]} {row[3]}'.lower()
            if row[0] == 'character':
                t += ' ' + row[2]['also']
            return all(w in t or row[0] != 'mod' and any(a in t for a in ALIASES.get(w, ())) for w in words)
        self.beginResetModel()
        self.shown = [r for r in self.rows if fits(r)] if words else self.rows
        self.endResetModel()

    def rowCount(self, _p=QModelIndex()):
        return len(self.shown)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        kind, name, item, title = self.shown[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return title
        if role == Qt.ItemDataRole.ToolTipRole:
            return name
        return {KIND: kind, NAME: name, ITEM: item}.get(role)


class Row(QStyledItemDelegate):
    """A picture, the name, and below it the name the game uses."""
    HEIGHT = 62

    def __init__(self, view, window):
        super().__init__(view)
        self.window, self.top, self.sub = window, font(SANS, 14, QFont.Weight.Medium), font(MONO, 11)

    def sizeHint(self, _option, _index):
        return QSize(100, self.HEIGHT)

    def switch_box(self, r):
        return QRectF(r.right() - 48, r.center().y() - 9, 32, 18)

    def paint(self, p, option, index):
        kind, name, item = index.data(KIND), index.data(NAME), index.data(ITEM)
        r = QRectF(option.rect).adjusted(8, 2, -4, -2)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        chosen = bool(option.state & QStyle.StateFlag.State_Selected)
        if chosen or option.state & QStyle.StateFlag.State_MouseOver:
            p.setBrush(QColor('#323a46' if chosen else '#22262d'))
            p.drawRoundedRect(r, 10, 10)
        if chosen:
            p.setBrush(QColor(ACCENT))
            p.drawRoundedRect(QRectF(r.left(), r.center().y() - 11, 3, 22), 1.5, 1.5)
        box = QRectF(r.left() + 8, r.center().y() - 23, 46, 46)
        shape = QPainterPath()
        shape.addRoundedRect(box, 8, 8)
        p.fillPath(shape, QColor('#2a2f37'))
        pix = self.window.thumbs.get(kind, name, item)
        if pix:
            p.setClipPath(shape)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawPixmap(box, pix, QRectF(pix.rect()))
            p.setClipping(False)
        left, right = box.right() + 11, r.right() - (56 if kind == 'mod' else 8)
        under = {'character': name, 'mod': ', '.join(lib.GAMES[g][0] for g in item.games()) if kind == 'mod' else ''}.get(kind)
        if kind == 'texture':
            under = item['fmt'].replace('_UNORM', '').replace('_SRGB', '')
        if kind == 'model':
            under = count(len(item['pieces']), 'piece') if len(item['pieces']) > 1 else ''
        for text, f, color, y in ((index.data(), self.top, TEXT, 11 if under else 20), (under, self.sub, MUTED, 31)):
            if text:
                p.setFont(f)
                p.setPen(QColor(color))
                line = QFontMetrics(f).elidedText(text, Qt.TextElideMode.ElideMiddle, int(right - left))
                p.drawText(QRectF(left, r.top() + y - 2, right - left, 20), Qt.AlignmentFlag.AlignVCenter, line)
        if kind == 'mod':
            draw_switch(p, self.switch_box(option.rect), name in self.window.entries.on, item.packed)
        p.restore()

    def editorEvent(self, event, model, option, index):
        if index.data(KIND) == 'mod' and event.type() == event.Type.MouseButtonRelease and \
                self.switch_box(option.rect).adjusted(-8, -10, 14, 10).contains(event.position()):
            self.window.toggle_mod(index.data(NAME), index.data(NAME) not in model.on)
            return True
        return super().editorEvent(event, model, option, index)


class Thumbs(QObject):
    """Small pictures for the list: read in the background, drawn when there is a moment, kept in the cache folder."""
    SIZE, VERSION = 112, 4

    def __init__(self, window):
        super().__init__(window)
        self.window, self.ready, self.wanted, self.busy, self.shots = window, {}, [], None, None
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.library, self.folder = None, os.path.join(lib.cache_dir(), 'pictures')
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.next)

    def open(self, library, game):
        """Another game."""
        self.library = lib.Library(library.game_dir)
        self.game, self.ready, self.wanted = game, {}, []

    def get(self, kind, name, item):
        if self.library is None or kind == 'mod' and not (item.packed and self.window.index['models']):
            return None
        key = (self.game, kind, name) + ((item.stamp,) if kind == 'mod' else ())
        if key not in self.ready:
            self.ready[key] = None
            pix = QPixmap(self.file(key))
            if not pix.isNull():
                self.ready[key] = pix
            else:
                self.wanted.append((key, item))
                if not self.timer.isActive():
                    self.timer.start(60)
        return self.ready[key]

    def file(self, key):
        return os.path.join(self.folder, hashlib.md5(f'{self.VERSION}{key}'.encode()).hexdigest() + '.png')

    def next(self):
        if self.busy or not self.wanted:
            return
        while len(self.wanted) > 40:                       # scrolled past long ago: asked for again when seen again
            self.ready.pop(self.wanted.pop(0)[0], None)
        key, item = self.wanted.pop()
        kind, name = key[1:3]
        library, window = self.library, self.window
        parts, person = [], False
        if kind == 'texture':
            home = window.index['paks'].get(item['paks'][0])

            def work(_t):
                return library.texture(item, home, size=128)[0]
        elif kind == 'mod':
            parts, person = window.mod_preview(item), True

            def work(_t):
                return library.model(parts, lib.Patches([item.file]), size=128)
        else:
            c = looks.of_model(name, item) if kind == 'model' else item
            parts, person = window.files_of(lib.chosen_parts(c, [])), c['human']

            def work(_t):
                return library.model(parts, size=128)

        def done(result):
            self.busy = None
            image = None
            if kind == 'texture':
                h, w = result.shape[:2]
                rgb = result.copy()
                rgb[..., 3] = 255
                k = min(w, h)
                image = QImage(rgb.tobytes(), w, h, w * 4, QImage.Format.Format_RGBA8888).copy((w - k) // 2, (h - k) // 2, k, k)
                image = image.scaled(self.SIZE, self.SIZE, mode=Qt.TransformationMode.SmoothTransformation)
            elif result and result['parts']:
                if self.shots is None:
                    self.shots = Snapshots(self.SIZE)
                image = self.shots.take(result, person)
            if image is not None and key[0] == self.game:
                self.ready[key] = QPixmap.fromImage(image)
                os.makedirs(self.folder, exist_ok=True)
                image.save(self.file(key))
                window.list.viewport().update()
            self.timer.start(5)

        def failed(_e):
            self.busy = None
            self.timer.start(5)
        self.busy = Task(work, done, failed, quiet=True)
        self.pool.start(self.busy)

    def close(self):
        self.wanted = []
        if self.busy:
            self.busy.cancelled = True
        self.pool.waitForDone(3000)
        if self.shots:
            self.shots.close()


# ---- background work --------------------------------------------------------------------------------------------------

class Signals(QObject):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(int, int)


class Task(QRunnable):
    def __init__(self, work, done, failed, progress=None, quiet=False):
        super().__init__()
        self.setAutoDelete(False)
        self.work, self.signals, self.cancelled, self.quiet = work, Signals(), False, quiet
        self.signals.done.connect(done)
        self.signals.failed.connect(failed)
        if progress:
            self.signals.progress.connect(progress)

    def run(self):
        if self.cancelled:
            return
        try:
            result = self.work(self)
        except (Exception, SystemExit) as e:
            if not self.quiet:
                traceback.print_exc()
            if not self.cancelled:
                self.signals.failed.emit(str(e) or type(e).__name__)
            return
        if not self.cancelled:
            self.signals.done.emit(result)


class Job(QDialog):
    """Runs ucmt.py commands one after the other and shows what they print."""

    def __init__(self, parent, title, commands):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(760, 380)
        box = QVBoxLayout(self)
        self.head = QLabel(title + ' …')
        self.head.setStyleSheet('font-size: 17px;')
        self.out = QPlainTextEdit(readOnly=True)
        self.button = QPushButton('Cancel')
        self.button.clicked.connect(self.stop)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(self.button)
        box.addWidget(self.head)
        box.addWidget(self.out)
        box.addLayout(row)
        self.title, self.todo, self.ok, self.quiet = title, list(commands), False, True
        self.p = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert('PYTHONUNBUFFERED', '1')
        env.insert('PYTHONIOENCODING', 'utf-8')
        self.p.setProcessEnvironment(env)
        self.p.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.p.readyReadStandardOutput.connect(self.read)
        self.p.finished.connect(self.next)
        self.p.errorOccurred.connect(lambda _e: self.finish(False) if self.p.state() == QProcess.ProcessState.NotRunning else None)
        self.start()

    def start(self):
        self.p.start(sys.executable, ['-s', '-X', 'utf8', os.path.join(lib.ROOT, 'ucmt.py'), *self.todo.pop(0)])

    def read(self):
        text = bytes(self.p.readAllStandardOutput()).decode('utf-8', 'replace')
        lines = [x for x in text.split('\n') if not x.startswith('Play with it:')]     # (the app does that part)
        self.out.moveCursor(self.out.textCursor().MoveOperation.End)
        self.out.insertPlainText('\n'.join(lines))

    def next(self, code, _status):
        self.read()
        if code == 0 and self.todo:
            self.start()
        else:
            self.finish(code == 0)

    def finish(self, ok):
        self.ok = ok
        self.head.setText(self.title + (': done' if ok else ': did not work'))
        self.button.setText('Close')
        if ok and '!' not in self.out.toPlainText():
            QTimer.singleShot(500, self.accept)            # nothing to read: no click needed

    def stop(self):
        if self.p.state() != QProcess.ProcessState.NotRunning:
            self.p.finished.disconnect()
            self.p.kill()
            self.p.waitForFinished(2000)
        self.accept() if self.ok else self.reject()

    def closeEvent(self, _e):
        self.stop()


class ImportDialog(QDialog):
    """Asks which mod an edited file goes into, and what missing objects mean."""

    def __init__(self, parent, what, mods, suggestion, missing=(), pictures=False):
        super().__init__(parent)
        self.setWindowTitle('Add to a mod')
        self.setMinimumWidth(560)
        form = QVBoxLayout(self)
        form.setSpacing(10)
        head = QLabel(what)
        head.setStyleSheet('font-size: 17px;')
        head.setWordWrap(True)
        form.addWidget(head)
        self.names = [m.name for m in mods]
        self.choice = Choice()
        self.choice.addItem('New mod')
        self.choice.addItems(self.names)
        self.name = QLineEdit(suggestion)
        self.name.setPlaceholderText('Name of the mod')
        row = QGridLayout()
        row.addWidget(QLabel('Mod'), 0, 0)
        row.addWidget(self.choice, 0, 1)
        self.name_label = QLabel('Name')
        row.addWidget(self.name_label, 1, 0)
        row.addWidget(self.name, 1, 1)
        row.setColumnStretch(1, 1)
        form.addLayout(row)
        self.note = QLabel()
        self.note.setObjectName('small')
        self.note.setWordWrap(True)
        form.addWidget(self.note)
        self.missing = []
        if missing:                    # [(id for --keep, what it is)]
            text = QLabel('These parts are not in your file. The ones switched on are removed in the game too, the others stay '
                          'as they are:', wordWrap=True)
            form.addWidget(text)
            area, holder = QScrollArea(widgetResizable=True), QWidget(objectName='plain')
            rows = QVBoxLayout(holder)
            rows.setContentsMargins(0, 0, 6, 0)
            rows.setSpacing(6)
            for key, label in missing:
                line = QHBoxLayout()
                line.addWidget(QLabel(label), 1)
                switch = Switch(True, 'Remove it in the game')
                line.addWidget(switch)
                rows.addLayout(line)
                self.missing.append((key, switch))
            rows.addStretch()
            area.setWidget(holder)
            area.setFixedHeight(min(28 * len(missing) + 8, 190))
            form.addWidget(area)
        self.files = []
        if pictures:
            line = QHBoxLayout()
            add = QPushButton('Add textures…')
            self.listed = QLabel('Optional: PNGs named like the game texture (drake-london-color.png)')
            self.listed.setObjectName('small')
            self.listed.setWordWrap(True)
            add.clicked.connect(self.pick)
            line.addWidget(add)
            line.addWidget(self.listed, 1)
            form.addLayout(line)
        buttons = QDialogButtonBox()
        self.ok = buttons.addButton('Make mod', QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok.setObjectName('main')
        buttons.addButton('Cancel', QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addWidget(buttons)
        self.choice.currentIndexChanged.connect(self.check)
        self.name.textChanged.connect(self.check)
        self.check()

    def offer(self, fitted, files):
        """The images that belong to a character made with fit_character.py come along by themselves."""
        if files:
            self.files = files
            self.listed.setText('Found and added: ' + ', '.join(os.path.basename(f) for f in files))
        elif fitted:
            self.listed.setText('This character has its own textures, but they are not in new_textures next to the .glb. '
                                'Add them here, or it will look wrong in the game.')
            self.listed.setProperty('bad', True)
            self.listed.style().unpolish(self.listed)
            self.listed.style().polish(self.listed)

    def pick(self):
        start = self.parent().settings['last_open']
        files, _ = QFileDialog.getOpenFileNames(self, 'Textures', start, 'Images (*.png *.jpg *.jpeg *.tga *.bmp)')
        if files:
            self.files = files
            self.listed.setText(', '.join(os.path.basename(f) for f in files))

    def check(self):
        new = self.choice.currentIndex() == 0
        self.name.setVisible(new)
        self.name_label.setVisible(new)
        name = lib.valid_name(self.name.text())
        taken = name.lower() in [n.lower() for n in self.names] or os.path.exists(os.path.join(lib.mods_dir(), name + '.ucmod'))
        if new:
            self.note.setText('A mod with this name exists: choose it in the list above, or take another name.' if name and taken
                              else f'Saved as mods/{name}' if name else '')
        else:
            self.note.setText('Added to this mod. The same model or texture in it is replaced by the new version.')
        self.ok.setEnabled(not new or bool(name) and not taken)

    def result_name(self):
        return lib.valid_name(self.name.text()) if self.choice.currentIndex() == 0 else self.choice.currentText()

    def kept(self):
        return [key for key, switch in self.missing if not switch.isChecked()]


class PickModel(QDialog):
    """Another model to show and save together with the current one."""

    def __init__(self, window, rows):
        super().__init__(window)
        self.setWindowTitle('Add a part')
        self.resize(420, 620)
        box = QVBoxLayout(self)
        box.setSpacing(10)
        box.addWidget(QLabel('Another model shown and saved together with this one'))
        search = SearchBox(placeholderText='Search')
        box.addWidget(search)
        self.entries = Entries()
        self.entries.fill(rows)
        self.view = make_list(self.entries, window)
        search.textChanged.connect(self.entries.search)
        self.view.doubleClicked.connect(self.accept)
        box.addWidget(self.view, 1)
        b = QDialogButtonBox()
        b.addButton('Add', QDialogButtonBox.ButtonRole.AcceptRole).setObjectName('main')
        b.addButton('Cancel', QDialogButtonBox.ButtonRole.RejectRole)
        b.accepted.connect(self.accept)
        b.rejected.connect(self.reject)
        box.addWidget(b)
        search.setFocus()

    def chosen(self):
        i = self.view.currentIndex()
        return i.data(NAME) if i.isValid() else None


class SwapDialog(QDialog):
    """Which characters get replaced by the one on the stage."""

    def __init__(self, window, title, rows, taken, pictures, notes=(), picked=()):
        super().__init__(window)
        self.setWindowTitle('Use instead of…')
        self.resize(520, 780)
        self.taken, self.picked, self.edited = {n.casefold() for n in taken}, {}, False
        box = QVBoxLayout(self)
        box.setSpacing(10)
        head = QLabel(f'Show “{title}” instead of:', wordWrap=True)
        head.setStyleSheet('font-size: 17px;')
        box.addWidget(head)
        search = SearchBox(placeholderText='Search')
        box.addWidget(search)
        self.entries = Entries()
        self.entries.fill(rows)
        self.view = make_list(self.entries, window)
        self.view.setSelectionMode(QListView.SelectionMode.MultiSelection)
        self.view.clicked.connect(self.click)
        search.textChanged.connect(self.search)
        box.addWidget(self.view, 1)
        self.list = QLabel(wordWrap=True)
        box.addWidget(self.list)
        if notes:
            area = QScrollArea(widgetResizable=True)
            text = QLabel('\n'.join(n.lstrip('! ') for n in notes), objectName='small', wordWrap=True)
            text.setAlignment(Qt.AlignmentFlag.AlignTop)
            area.setWidget(text)
            area.setFixedHeight(min(20 * sum(1 + len(n) // 72 for n in notes) + 8, 92))
            area.setStyleSheet('QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }')
            area.setFrameShape(QFrame.Shape.NoFrame)
            box.addWidget(area)
        self.images = {}                           # {(colour texture, 'color' or 'normal'): file}
        if pictures:
            box.addWidget(QLabel('Your own pictures (optional)'))
            holder, area = QWidget(), QScrollArea(widgetResizable=True)
            grid = QGridLayout(holder)
            grid.setContentsMargins(0, 0, 8, 0)
            grid.setColumnStretch(0, 1)
            for k, (name, (parts, from_file)) in enumerate(pictures.items()):
                label = QLabel(name.removesuffix('-color'), toolTip='Shown by: ' + ', '.join(parts))
                grid.addWidget(label, k, 0)
                buttons = []
                for column, (kind, text) in enumerate((('color', 'Picture…'), ('normal', 'Normal map…')), 1):
                    if kind == 'color' and from_file:
                        text = 'From your file'
                    b = QPushButton(text)
                    b.clicked.connect(lambda _=False, n=name, x=kind, w=b: self.pick_image(n, x, w))
                    grid.addWidget(b, k, column)
                    buttons.append((b, text))
                clear = QPushButton('×', toolTip='Back to the picture from before')
                clear.setFixedWidth(34)
                clear.clicked.connect(lambda _=False, n=name, w=buttons: self.clear_images(n, w))
                grid.addWidget(clear, k, 3)
            area.setWidget(holder)
            area.setFixedHeight(min(44 * len(pictures) + 6, 142))
            area.setFrameShape(QFrame.Shape.NoFrame)
            area.setStyleSheet('QScrollArea { background: transparent; }')
            holder.setObjectName('holder')
            holder.setStyleSheet('#holder { background: transparent; }')
            box.addWidget(area)
            self.plain = QCheckBox('New model: leave out the old bumps and shine')
            self.plain.setVisible(False)
            box.addWidget(self.plain)
        line = QHBoxLayout()
        line.addWidget(QLabel('Name of the mod'))
        self.name = QLineEdit(maxLength=60)
        self.name.textEdited.connect(self.typed)
        line.addWidget(self.name, 1)
        box.addLayout(line)
        self.note = QLabel(objectName='small', wordWrap=True)
        box.addWidget(self.note)
        b = QDialogButtonBox()
        self.ok = b.addButton('Make mod', QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok.setObjectName('main')
        b.addButton('Cancel', QDialogButtonBox.ButtonRole.RejectRole)
        b.accepted.connect(self.accept)
        b.rejected.connect(self.reject)
        box.addWidget(b)
        self.source = lib.valid_name(title.replace(',', '').replace(' ', '-').lower())
        for k in range(self.entries.rowCount()):
            i = self.entries.index(k)
            if i.data(NAME) in picked:
                self.view.selectionModel().select(i, QItemSelectionModel.SelectionFlag.Select)
                self.picked[i.data(NAME)] = i.data(Qt.ItemDataRole.DisplayRole) or i.data(NAME)
        search.setFocus()
        self.check()

    def clear_images(self, name, buttons):
        for button, text in buttons:
            button.setText(text)
            button.setToolTip('')
        self.images = {k: v for k, v in self.images.items() if k[0] != name}
        self.plain.setVisible(bool(self.images))

    def pick_image(self, name, kind, button):
        """An image for the parts with this colour texture."""
        settings = self.parent().settings
        path, _ = QFileDialog.getOpenFileName(self, f'{"Picture" if kind == "color" else "Normal map"} for {name}', settings['last_open'],
                                              'Images (*.png *.jpg *.jpeg *.tga *.bmp)')
        if not path:
            return
        self.images[name, kind] = path
        settings['last_open'] = os.path.dirname(path)
        settings.save()
        shown = os.path.basename(path)
        button.setText(shown if len(shown) < 20 else shown[:9] + '…' + shown[-9:])
        button.setToolTip(path)
        self.plain.setVisible(True)

    def image_options(self):
        out = []
        for (name, kind), path in self.images.items():
            out += ['--picture' if kind == 'color' else '--normal', f'{name}={path}']
        if self.images and self.plain.isChecked():
            for name in dict.fromkeys(n for n, _ in self.images):
                out += ['--plain', name]
        return out

    def click(self, index):
        name = index.data(NAME)
        if self.view.selectionModel().isSelected(index):
            self.picked[name] = index.data(Qt.ItemDataRole.DisplayRole) or name
        else:
            self.picked.pop(name, None)
        self.check()

    def search(self, text):
        self.entries.search(text)
        for k in range(self.entries.rowCount()):           # (what was clicked before stays chosen)
            i = self.entries.index(k)
            if i.data(NAME) in self.picked:
                self.view.selectionModel().select(i, QItemSelectionModel.SelectionFlag.Select)

    def typed(self):
        self.edited = True
        self.check()

    def check(self):
        self.list.setText('Click everybody you want replaced; every outfit is an entry of its own.' if not self.picked else
                          'Replaced: ' + '  ·  '.join(self.picked.values()))
        if not self.edited and self.picked:
            self.name.setText(lib.valid_name(f'{self.source}-for-{next(iter(self.picked))}')[:60])
        name = self.name.text().strip()
        used = name.casefold() in self.taken
        self.note.setText('There is a mod with this name already.' if used else
                          'Clothes that move as cloth stand still, and outfits you leave out can look wrong when they share a texture '
                          'with one you replace.')
        self.ok.setEnabled(bool(self.picked) and bool(name) and lib.valid_name(name) == name and not used)


def make_list(entries, window):
    view = QListView()
    view.setModel(entries)
    view.setItemDelegate(Row(view, window))
    view.setUniformItemSizes(True)
    view.setMouseTracking(True)
    view.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
    view.verticalScrollBar().setSingleStep(31)
    view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    return view


class SettingsDialog(QDialog):
    def __init__(self, parent, settings):
        super().__init__(parent)
        self.setWindowTitle('Folders')
        self.setMinimumWidth(680)
        box = QVBoxLayout(self)
        form = QFormLayout()
        self.game, self.port = QLineEdit(settings['game_dir']), QLineEdit(settings['port_dir'])
        if not lib.is_game_dir(settings['game_dir']):
            hello = QLabel('Where is your game? The app only reads from it; mods are kept in a folder of their own.', wordWrap=True)
            hello.setStyleSheet('font-size: 17px; padding-bottom: 8px;')
            box.addWidget(hello)
        self.lights = {}
        self.data = QLineEdit(settings['data_dir'], enabled=bool(lib.BUNDLE))
        for label, edit, test, hint in (
                ('Game folder', self.game, lib.is_game_dir, 'the one with eboot.bin, u1data, u2data and u3data'),
                ('Uncharted port', self.port, lib.is_port_dir, f'the one with {lib.start_script()}'),
                ('Mods and models', self.data, os.path.isdir, 'it is created')):
            line = QHBoxLayout()
            line.addWidget(edit, 1)
            b = QPushButton('Choose…')
            b.setEnabled(edit.isEnabled())
            b.clicked.connect(lambda _=0, e=edit, t=label: self.browse(e, t))
            line.addWidget(b)
            form.addRow(label, line)
            light = QLabel()
            light.setObjectName('small')
            form.addRow('', light)
            self.lights[edit] = (light, test, hint)
            edit.textChanged.connect(self.check)
        self.unpatched = QCheckBox('My version of the port is unpatched: it cannot load .ucmod files')
        self.unpatched.setChecked(bool(settings['unpatched']))
        self.unpatched.toggled.connect(self.check)
        form.addRow('', self.unpatched)
        self.second = QLineEdit(settings['second_dir'], placeholderText=lib.second_dir(settings) if settings['game_dir'] else '')
        line = QHBoxLayout()
        line.addWidget(self.second, 1)
        self.b_second = QPushButton('Choose…')
        self.b_second.clicked.connect(lambda: self.browse(self.second, 'Second game folder'))
        line.addWidget(self.b_second)
        self.b_remove = QPushButton('Delete it')
        self.b_remove.clicked.connect(self.remove_second)
        line.addWidget(self.b_remove)
        form.addRow('Second game folder', line)
        self.second_light = QLabel(objectName='small', wordWrap=True)
        form.addRow('', self.second_light)
        self.second.textChanged.connect(self.check)
        box.addLayout(form)
        b = QDialogButtonBox()
        self.ok = b.addButton('OK', QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok.setObjectName('main')
        b.addButton('Cancel', QDialogButtonBox.ButtonRole.RejectRole)
        b.accepted.connect(self.accept)
        b.rejected.connect(self.reject)
        box.addWidget(b)
        self.check()

    def browse(self, edit, title):
        d = QFileDialog.getExistingDirectory(self, title, edit.text())
        if d:
            edit.setText(os.path.normpath(d))

    def check(self):
        for edit, (light, test, hint) in self.lights.items():
            good = test(edit.text().strip())
            light.setText('found' if good else ('new folder: ' if edit is self.data else 'not found: ') + hint)
            light.setProperty('bad', not good and edit is not self.data)
            light.style().unpolish(light)
            light.style().polish(light)
        game, on = self.game.text().strip(), self.unpatched.isChecked()
        path = lib.second_dir({'second_dir': self.second.text().strip(), 'game_dir': game}) if game else ''
        self.second.setPlaceholderText(lib.second_dir({'second_dir': '', 'game_dir': game}) if game else '')
        problem = lib.second_dir_problem(path, game) if on and path else ''
        self.second.setEnabled(on)
        self.b_second.setEnabled(on)
        self.b_remove.setVisible(bool(path) and lib.is_second_dir(path))
        self.second_light.setText(problem or (
            'Launch Game builds it from the mods you have switched on: changed files are copies (up to 1.4 GB each), everything else '
            'is linked to your game, which stays untouched.' if on else 'Only for an unpatched port. Leave this off when your mods work.'))
        self.second_light.setProperty('bad', bool(problem))
        self.second_light.style().unpolish(self.second_light)
        self.second_light.style().polish(self.second_light)
        self.ok.setEnabled(lib.is_game_dir(game) and not problem)

    def remove_second(self):
        path = lib.second_dir({'second_dir': self.second.text().strip(), 'game_dir': self.game.text().strip()})
        if QMessageBox.question(self, TITLE, f'Delete the second game folder?\n\n{path}\n\nYour game and your mods stay. It is built '
                                'again when it is needed.') == QMessageBox.StandardButton.Yes:
            Job(self, 'Deleting the second game folder', [['mount', '--remove', '--out', path]]).exec()
            self.check()


# ---- the window -------------------------------------------------------------------------------------------------------

TABS = (('characters', 'Characters'), ('models', 'Models'), ('textures', 'Textures'), ('mods', 'My mods'))


class Window(QMainWindow):
    EDGE = 6

    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.setWindowTitle(TITLE)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setMinimumSize(1180, 640)
        self.resize(1360, 840)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.task = self.scan = None
        self.index = {'characters': [], 'models': {}, 'textures': {}, 'paks': {}}
        self.library = None
        self.thumbs = Thumbs(self)
        self.tab, self.searches = 'characters', {}
        self.current = None            # (kind, name)
        self.item = self.character = None
        self.choice, self.extra = [], []    # the option chosen in every slot; further models added by hand
        self.game_process = None
        self.build()
        self.refresh_mods()
        QTimer.singleShot(0, self.first_start)

    # ---- layout
    def build(self):
        root = QWidget(objectName='window')
        root.setMouseTracking(True)
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.bar = QFrame(objectName='bar')
        self.bar.setFixedHeight(58)
        top = QGridLayout(self.bar)
        top.setContentsMargins(16, 0, 12, 0)
        left, right = QHBoxLayout(), QHBoxLayout()
        self.menus = QMenuBar()
        self.menus.setNativeMenuBar(False)
        self.menus.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Maximum)
        left.addWidget(Logo())
        left.addSpacing(6)
        left.addWidget(QLabel('Uncharted Trilogy ucmod Tool', objectName='brand'))
        left.addSpacing(10)
        left.addWidget(self.menus, 0, Qt.AlignmentFlag.AlignVCenter)
        left.addStretch()
        self.game = Segments([(k, n) for k, (n, _) in lib.GAMES.items()])
        self.game.set(self.settings['game'])
        self.game.chosen.connect(self.change_game)
        self.mod_state = QLabel(objectName='small')
        self.launch = QPushButton('Launch Game', objectName='main')
        self.launch.clicked.connect(self.launch_game)
        right.addStretch()
        right.addWidget(self.mod_state)
        right.addSpacing(10)
        right.addWidget(self.launch)
        right.addSpacing(14)
        for text, tip, what in (('–', 'Minimize', self.showMinimized), ('▢', 'Maximize', self.toggle_max), ('✕', 'Close', self.close)):
            b = QToolButton(objectName='shut' if tip == 'Close' else 'icon', text=text, toolTip=tip)
            b.setFixedSize(28, 28)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(what)
            right.addWidget(b)
        top.addLayout(left, 0, 0)
        top.addWidget(self.game, 0, 1, Qt.AlignmentFlag.AlignVCenter)
        top.addLayout(right, 0, 2)
        top.setColumnStretch(0, 1)
        top.setColumnStretch(2, 1)
        self.bar.installEventFilter(self)
        outer.addWidget(self.bar)
        body = QHBoxLayout()
        body.setSpacing(0)
        outer.addLayout(body, 1)

        side = QFrame(objectName='side')
        side.setFixedWidth(352)
        s = QVBoxLayout(side)
        s.setContentsMargins(12, 14, 6, 6)
        s.setSpacing(10)
        self.tabs = Segments(list(TABS), True)
        self.tabs.chosen.connect(self.show_tab)
        self.search = SearchBox(placeholderText='Search')
        self.search.textChanged.connect(self.search_changed)
        head = QVBoxLayout()
        head.setContentsMargins(0, 0, 6, 0)
        head.setSpacing(10)
        head.addWidget(self.tabs)
        head.addWidget(self.search)
        line = QHBoxLayout()
        line.setContentsMargins(4, 0, 4, 0)
        self.found = QLabel(objectName='small')
        self.show_all = QPushButton('Show all', objectName='link')
        self.show_all.clicked.connect(self.search.clear)
        self.show_all.hide()
        line.addWidget(self.found, 1)
        line.addWidget(self.show_all)
        head.addLayout(line)
        s.addLayout(head)
        self.entries = Entries()
        self.list = make_list(self.entries, self)
        self.list.selectionModel().currentChanged.connect(self.select)
        s.addWidget(self.list, 1)
        body.addWidget(side)

        stage = QWidget()
        grid = QGridLayout(stage)
        grid.setContentsMargins(0, 0, 0, 0)
        views = QWidget()
        self.views = QStackedLayout(views)
        self.message = QLabel(objectName='message')
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message.setWordWrap(True)
        self.model_view, self.image_view = ModelView(), ImageView()
        self.model_view.failed.connect(self.say)
        for v in (self.message, self.model_view, self.image_view):
            self.views.addWidget(v)
        grid.addWidget(views, 0, 0)
        self.tools = QFrame(stage, objectName='tools')
        t = QHBoxLayout(self.tools)
        t.setContentsMargins(5, 5, 5, 5)
        t.setSpacing(3)

        def tool(text, tip, what, on=None):
            b = QPushButton(text, objectName='tool', toolTip=tip, checkable=on is not None, checked=bool(on))
            (b.clicked if on is None else b.toggled).connect(what)
            t.addWidget(b)
            return b
        self.textures = tool('Textures', 'Show the model with its textures', self.model_view.set_textured, True)
        self.with_mods = tool('Mods', 'Show it with the mods that are switched on', lambda _on: self.reload(True), False)
        self.spin = tool('Spin', 'Turn the model slowly', self.model_view.set_spin, False)
        self.center = tool('Reset view', 'Drag: turn · right drag: move · wheel: zoom · double-click: reset',
                           lambda: self.model_view.reset_view())
        self.toast = QLabel(stage, objectName='tools')
        self.toast.setContentsMargins(14, 9, 14, 9)
        self.toast.hide()
        self.stage = stage
        stage.installEventFilter(self)
        body.addWidget(stage, 1)

        self.inspector = QFrame(objectName='inspector')
        self.inspector.setFixedWidth(314)
        i = QVBoxLayout(self.inspector)
        i.setContentsMargins(18, 18, 18, 18)
        i.setSpacing(6)
        self.name = QLabel(objectName='name', wordWrap=True)
        self.ident = QLabel(objectName='mono', wordWrap=True)
        self.ident.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.facts = QLabel(objectName='small', wordWrap=True)
        for w in (self.name, self.ident):
            i.addWidget(w)
        i.addSpacing(4)
        i.addWidget(self.facts)
        self.whole = QPushButton('Show the whole character', objectName='link')
        self.whole.clicked.connect(self.show_whole)
        i.addWidget(self.whole)
        i.addSpacing(8)
        row = QHBoxLayout()
        self.parts_title = QLabel('Parts', objectName='section')
        self.shuffle = QPushButton('Shuffle', objectName='link', toolTip='The game picks these parts at random: another mix')
        self.shuffle.clicked.connect(self.mix)
        row.addWidget(self.parts_title, 1)
        row.addWidget(self.shuffle)
        i.addLayout(row)
        self.scroll = QScrollArea(widgetResizable=True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget(objectName='plain')
        self.parts_list = QVBoxLayout(holder)
        self.parts_list.setContentsMargins(0, 0, 4, 0)
        self.parts_list.setSpacing(6)
        self.scroll.setWidget(holder)
        i.addWidget(self.scroll, 1)
        i.addSpacing(6)

        def button(text, what, tip='', main=False):
            b = QPushButton(text, toolTip=tip)
            if main:
                b.setObjectName('main')
            b.clicked.connect(what)
            i.addWidget(b)
            return b
        self.b_glb = button('Save as .glb', self.save_glb, 'With skeleton and textures, for Blender', True)
        self.b_swap = button('Use instead of…', self.swap_character, 'Show this character in place of others, without Blender')
        self.b_import = button('Import edited .glb…', self.import_model, 'Put a model edited in Blender into a mod')
        self.b_replace = button('Replace image…', self.replace_texture, 'Put your own image into a mod', True)
        self.b_png = button('Save as .png', lambda: self.save_texture('png'))
        self.b_dds = button('Save as .dds', lambda: self.save_texture('dds'))
        self.b_rebuild = button('Rebuild', self.rebuild_mod, 'Pack the mod folder again', True)
        self.b_share = button('Save .ucmod as…', self.share_mod, 'One file you can share')
        self.b_folder = button('Open folder', self.open_mod_folder)
        self.b_delete = button('Delete…', self.delete_mod)
        self.kind_buttons = {'character': (self.b_import, self.b_glb, self.b_swap), 'model': (self.b_import, self.b_glb),
                             'texture': (self.b_replace, self.b_png, self.b_dds),
                             'mod': (self.b_rebuild, self.b_share, self.b_folder, self.b_delete)}
        body.addWidget(self.inspector)
        self.show_kind(None)
        self.build_menus()

    def place_overlays(self):
        self.tools.adjustSize()
        self.tools.move((self.stage.width() - self.tools.width()) // 2, self.stage.height() - self.tools.height() - 18)
        self.tools.raise_()
        self.toast.setMaximumWidth(max(self.stage.width() - 40, 200))
        self.toast.adjustSize()
        self.toast.move((self.stage.width() - self.toast.width()) // 2, 18)
        self.toast.raise_()

    def build_menus(self):
        def add(menu, text, what, keys=None):
            a = QAction(text, self)
            a.triggered.connect(lambda _=False: what())
            if keys:
                a.setShortcut(QKeySequence(keys))
            menu.addAction(a)
            return a
        f = self.menus.addMenu('File')
        self.a_import = add(f, 'Import edited .glb…', self.import_model, 'Ctrl+I')
        self.a_instead = add(f, 'Use a .glb instead of…', self.import_instead)
        add(f, 'Install .ucmod…', self.install_mod, 'Ctrl+O')
        f.addSeparator()
        self.a_save = add(f, 'Save selected…', self.save_current, 'Ctrl+S')
        f.addSeparator()
        add(f, 'Open mods folder', lambda: self.open_path(lib.mods_dir()))
        add(f, 'Open saved models folder', lambda: self.open_path(os.path.join(lib.data_dir(), 'models')))
        f.addSeparator()
        add(f, 'Launch game', self.launch_game, 'F5')
        add(f, 'Quit', self.close, 'Ctrl+Q')
        e = self.menus.addMenu('Edit')
        add(e, 'Search', lambda: (self.search.setFocus(), self.search.selectAll()), 'Ctrl+F')
        add(e, 'Switch all mods off', lambda: self.set_enabled([]))
        e.addSeparator()
        add(e, 'Folders…', self.edit_settings)
        add(e, 'Read game files again', lambda: self.load_game(False))
        e.addSeparator()
        add(e, 'Blender script for new characters', lambda: self.open_path(os.path.join(lib.data_dir(), 'blender')))
        add(e, 'Guide (README)', lambda: self.open_path(os.path.join(lib.data_dir(), 'README.md')))
        add(e, 'Log of the last game run', self.show_log)
        if sys.platform.startswith('linux'):
            add(e, 'Add this app to the application menu', self.add_to_menu)

    # ---- frameless window: moving and resizing
    def toggle_max(self):
        self.showNormal() if self.isMaximized() else self.showMaximized()

    def eventFilter(self, thing, e):
        if e.type() == e.Type.Resize and thing is getattr(self, 'stage', None):
            self.place_overlays()
        if thing is self.bar:
            if e.type() == e.Type.MouseButtonPress and e.button() == Qt.MouseButton.LeftButton:
                if not self.edges(self.mapFromGlobal(e.globalPosition().toPoint())):
                    self.windowHandle().startSystemMove()
                    return True
            elif e.type() == e.Type.MouseButtonDblClick:
                self.toggle_max()
                return True
        return super().eventFilter(thing, e)

    def edges(self, pos):
        if self.isMaximized():
            return Qt.Edge(0)
        out = Qt.Edge(0)
        if pos.x() < self.EDGE:
            out |= Qt.Edge.LeftEdge
        if pos.x() >= self.width() - self.EDGE:
            out |= Qt.Edge.RightEdge
        if pos.y() < self.EDGE:
            out |= Qt.Edge.TopEdge
        if pos.y() >= self.height() - self.EDGE:
            out |= Qt.Edge.BottomEdge
        return out

    def mouseMoveEvent(self, e):
        E = Qt.Edge
        edge = self.edges(e.position().toPoint())
        if edge in (E.LeftEdge, E.RightEdge):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif edge in (E.TopEdge, E.BottomEdge):
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        elif edge in (E.LeftEdge | E.TopEdge, E.RightEdge | E.BottomEdge):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif edge:
            self.setCursor(Qt.CursorShape.SizeBDiagCursor)
        else:
            self.unsetCursor()

    def mousePressEvent(self, e):
        edge = self.edges(e.position().toPoint())
        if edge and e.button() == Qt.MouseButton.LeftButton:
            self.windowHandle().startSystemResize(edge)

    def leaveEvent(self, _e):
        self.unsetCursor()

    # ---- the game's files
    def first_start(self):
        if not lib.is_game_dir(self.settings['game_dir']):
            self.say('Choose your game folder first.')
            self.edit_settings()
        else:
            self.load_game()

    def edit_settings(self):
        d = SettingsDialog(self, self.settings)
        if d.exec():
            self.settings['game_dir'], self.settings['port_dir'] = d.game.text().strip(), d.port.text().strip()
            self.settings['unpatched'], self.settings['second_dir'] = d.unpatched.isChecked(), d.second.text().strip()
            if lib.BUNDLE and d.data.text().strip() and d.data.text().strip() != self.settings['data_dir']:
                self.settings['data_dir'] = d.data.text().strip()
                lib.use_data_dir(self.settings['data_dir'])
                self.refresh_mods()
            self.settings.save()
            self.load_game()

    def change_game(self, game):
        self.settings['game'] = game
        self.settings.save()
        self.update_mod_state()
        self.load_game()

    def load_game(self, use_cache=True):
        folder, game = self.settings['game_dir'], self.settings['game']
        if not lib.is_game_dir(folder):
            return
        if self.scan:
            self.scan.cancelled = True
        self.library = lib.Library(folder)
        self.thumbs.open(self.library, game)
        self.index = {'characters': [], 'models': {}, 'textures': {}, 'paks': {}}
        self.fill_list()
        self.clear_view('Reading the game files …')

        def done(index):
            self.scan = None
            self.index = index
            self.fill_list()
            if not index['models']:
                self.say(f'No {lib.GAMES[game][0]} files in this game folder.')
            elif self.tab != 'mods' and self.entries.shown:
                self.list.setCurrentIndex(self.entries.index(0))
            else:
                self.say('Select something on the left')

        def progress(i, n):
            self.say(f'Reading the game files … {i} of {n}\n(only the first time)')
        self.scan = Task(lambda t: lib.load_index(folder, game, t.signals.progress.emit, use_cache), done,
                         lambda e: self.say('The game files could not be read: ' + e), progress)
        self.pool.start(self.scan)

    def rows_of(self, tab):
        if tab == 'characters':
            return [('character', c['id'], c, c['title']) for c in self.index['characters'] if c['human']]
        if tab == 'models':
            # (vehicles and the like that the game puts together from several pieces are listed with the models)
            made = [('character', c['id'], c, c['id']) for c in self.index['characters'] if not c['human']
                    and (c['id'] not in self.index['models'] or len(lib.chosen_parts(c, [])) > 1)]
            ids = {r[1] for r in made}
            return sorted(made + [('model', n, x, n) for n, x in self.index['models'].items() if n not in ids], key=lambda r: r[1])
        if tab == 'textures':
            return [('texture', n, e, n) for n, e in sorted(self.index['textures'].items())]
        return [('mod', x.name, x, x.name) for x in self.mods]

    def fill_list(self, keep=None):
        keep = keep or self.current
        self.entries.on = set(self.settings['enabled'])
        self.quietly(lambda: self.entries.fill(self.rows_of(self.tab), self.search.text()))
        self.show_count()
        if keep:
            self.point_at(keep)

    def quietly(self, change):
        self.list.selectionModel().blockSignals(True)
        change()
        self.list.selectionModel().blockSignals(False)

    def show_count(self):
        n, all_ = len(self.entries.shown), len(self.entries.rows)
        what = {'characters': 'character', 'models': 'model', 'textures': 'texture', 'mods': 'mod'}[self.tab]
        text = self.search.text().strip()
        self.found.setText(f'{n:,} of {all_:,} match “{text}”' if text else count(all_, what))
        self.show_all.setVisible(bool(text))

    def point_at(self, what):
        for i, row in enumerate(self.entries.shown):
            if row[:2] == what:
                j = self.entries.index(i)
                self.list.setCurrentIndex(j)
                self.list.scrollTo(j)
                return True
        return False

    def show_tab(self, tab):
        """Every tab has its own search, so what was typed in one does not hide things in another."""
        self.searches[self.tab] = self.search.text()
        self.tab = tab
        self.tabs.set(tab)
        self.search.blockSignals(True)
        self.search.setText(self.searches.get(tab, ''))
        self.search.blockSignals(False)
        self.fill_list()
        if not (self.current and self.list.currentIndex().isValid()):
            self.list.scrollToTop()
        if tab == 'mods' and not self.mods:
            self.clear_view('No mods yet.\nSave a character or texture, edit it, and import it again.')

    def search_changed(self, text):
        self.quietly(lambda: self.entries.search(text))
        self.show_count()
        self.list.scrollToTop()

    # ---- showing things
    def say(self, text):
        self.message.setText(text)
        self.views.setCurrentWidget(self.message)
        self.tools.hide()

    def clear_view(self, text):
        self.current = self.item = self.character = None
        self.show_kind(None)
        self.say(text)

    def show_kind(self, kind):
        for buttons in self.kind_buttons.values():
            for b in buttons:
                b.hide()
        for b in self.kind_buttons.get(kind, ()):
            b.show()
        model = kind in ('character', 'model')
        self.textures.setVisible(kind != 'texture')
        self.spin.setVisible(kind != 'texture')
        self.center.setVisible(kind != 'texture')
        self.with_mods.setVisible(kind != 'mod')
        self.parts_title.setText('Parts' if model else 'Used by' if kind == 'texture' else 'Contents')
        self.whole.setVisible(False)
        self.shuffle.setVisible(False)
        self.inspector.setVisible(kind is not None)
        if hasattr(self, 'a_save'):
            self.a_save.setEnabled(kind is not None)

    def select(self, index, _old=None):
        if index.isValid():
            self.open_item(index.data(KIND), index.data(NAME), index.data(ITEM))

    def open_item(self, kind, name, item):
        self.current, self.item = (kind, name), item
        self.character = looks.of_model(name, item) if kind == 'model' else item if kind == 'character' else None
        saved = self.settings['parts'].get(self.key(), {})
        saved = saved if isinstance(saved, dict) else {}
        slots = self.character['slots'] if self.character else []
        choice = saved.get('choice', [])
        self.choice = choice if len(choice) == len(slots) else [lib.first_choice(s) for s in slots]
        self.extra = [n for n in saved.get('extra', []) if n in self.index['models']]
        self.reload()

    def key(self):
        return f'{self.settings["game"]}/{self.current[1]}'

    def shown_parts(self):
        """[[pak, piece], ...] of the model on the stage."""
        out = lib.chosen_parts(self.character, self.choice)
        return out + [[n, p] for n in self.extra for p in self.index['models'][n]['pieces'] if [n, p] not in out]

    def files_of(self, parts):
        """[(relative path, [pieces]), ...]"""
        by = {}
        for pak, piece in parts:
            by.setdefault(pak, []).append(piece)
        return [(self.index['models'][n]['path'], p) for n, p in by.items() if n in self.index['models']]

    def parts_changed(self):
        plain = [lib.first_choice(s) for s in self.character['slots']]
        if self.choice == plain and not self.extra:
            self.settings['parts'].pop(self.key(), None)
        else:
            self.settings['parts'][self.key()] = {'choice': self.choice, 'extra': self.extra}
        self.settings.save()
        self.reload(True)

    def mix(self):
        for i, s in enumerate(self.character['slots']):
            if len(s['options']) > 1:
                self.choice[i] = random.randrange(len(s['options']))
        self.parts_changed()

    def add_part(self):
        d = PickModel(self, [('model', n, x, n) for n, x in sorted(self.index['models'].items())
                             if n not in self.extra and n not in [p[0] for p in self.shown_parts()]])
        if d.exec() and d.chosen():
            self.extra.append(d.chosen())
            self.parts_changed()

    def clear_parts(self):
        while self.parts_list.count():
            w = self.parts_list.takeAt(0).widget()
            if w:
                w.hide()
                w.deleteLater()

    def fill_parts(self):
        self.clear_parts()
        slots = self.character['slots']
        for i, s in enumerate(slots):
            self.parts_list.addWidget(self.part_row(i, s))
        for n in self.extra:
            f = QFrame(objectName='part')
            row = QHBoxLayout(f)
            row.setContentsMargins(11, 7, 7, 7)
            row.addWidget(self.short_label(n, 200), 1)
            x = QToolButton(objectName='icon', text='✕', toolTip='Take this part off')
            x.setFixedSize(24, 24)
            x.clicked.connect(lambda _=0, n=n: (self.extra.remove(n), self.parts_changed()))
            row.addWidget(x)
            self.parts_list.addWidget(f)
        b = QPushButton('+ Add a part', objectName='link', toolTip='Any other model, shown and saved together with this one')
        b.clicked.connect(self.add_part)
        self.parts_list.addWidget(b, 0, Qt.AlignmentFlag.AlignLeft)
        self.parts_list.addStretch()
        self.shuffle.setVisible(self.current[0] == 'character' and any(len(s['options']) > 1 for s in slots))

    @staticmethod
    def short_label(text, width, name='mono'):
        label = QLabel(objectName=name, toolTip=text)
        label.setText(QFontMetrics(font(MONO, 11)).elidedText(text, Qt.TextElideMode.ElideMiddle, width))
        return label

    def part_row(self, i, s):
        f = QFrame(objectName='part')
        box = QVBoxLayout(f)
        box.setContentsMargins(11, 8, 9, 8)
        box.setSpacing(3)
        k, options = self.choice[i], s['options']
        top = QHBoxLayout()
        now = options[k] if 0 <= k < len(options) else []
        last = next((o for o in ([now] if now else []) + options if o), [])
        top.addWidget(QLabel(s['label'] or ('Body' if i == 0 else 'Part')), 1)

        def pick(n):
            self.choice[i] = n
            self.parts_changed()
        if len(options) > 1:
            for text, step in (('‹', -1), ('›', 1)):
                b = QToolButton(objectName='icon', text=text, toolTip='Another one the game can pick')
                b.setFixedSize(24, 24)
                b.clicked.connect(lambda _=0, d=step: pick((max(k, 0) + d) % len(options)))
                if step == 1:
                    top.addWidget(QLabel(f'{k + 1} / {len(options)}' if k >= 0 else '–', objectName='small'))
                top.addWidget(b)
        switch = Switch(k >= 0 and bool(now), 'Show and save this part')
        switch.toggled.connect(lambda on: pick(lib.first_choice(s) if on else -1))
        top.addWidget(switch)
        box.addLayout(top)
        shown = [p[1] for p in now] if now else ['nothing' if k >= 0 else last[0][1] if last else '']
        for n in shown[:6]:
            box.addWidget(self.short_label(n, 236))
        return f

    def show_whole(self):
        c = lib.characters_with(self.index, [self.current[1]])[0]
        self.searches['characters'] = ''
        self.current = ('character', c['id'])
        self.show_tab('characters' if c['human'] else 'models')

    def reload(self, keep_view=False):
        if not self.current or self.library is None:
            return
        kind, name = self.current
        item = self.item
        self.show_kind(kind)
        title = item['title'] if kind == 'character' else name
        self.name.setText(title.replace('-', '-\u200b'))
        self.ident.setText(name if title != name else '')
        self.ident.setVisible(title != name)
        self.facts.setText(' ')
        if self.task:
            self.task.cancelled = True
        library, view = self.library, self.model_view
        files = [x.file for x in self.enabled_mods()] if self.with_mods.isChecked() and kind != 'mod' else []
        parts = []
        if kind == 'mod':
            self.show_mod(item)
            parts = self.mod_preview(item)
            if not parts or not item.packed:
                self.say(item.error and f'This mod file is damaged: {item.error}' or 'No preview for this mod')
                return
            files = [item.file]
        elif kind != 'texture':
            self.fill_parts()
            parts = self.files_of(self.shown_parts())
            whole = lib.characters_with(self.index, [name]) if kind == 'model' else []
            self.whole.setVisible(bool(whole) and len(lib.chosen_parts(whole[0], [])) > 1)
            if not parts:
                self.say('Every part is switched off')
                return
        if kind == 'texture':
            view = self.image_view
            home = self.index['paks'][item['paks'][0]]
            self.clear_parts()
            for n in item['paks'][:40]:
                self.parts_list.addWidget(self.short_label(n, 260))
            if len(item['paks']) > 40:
                self.parts_list.addWidget(QLabel(f'and {len(item["paks"]) - 40} more', objectName='small'))
            self.parts_list.addStretch()

            def work(_t):
                return library.texture(item, home, lib.Patches(files) if files else None)

            def done(result):
                pixels, info, _tex = result
                self.image_view.set_image(pixels)
                self.facts.setText(f'{info["size"]} · {info["format"]} · {count(info["mips"], "mip level")}')
                self.show_view(view)
        else:
            def work(t):
                return library.model(parts, lib.Patches(files) if files else None, stop=lambda: t.cancelled)

            def done(model):
                view.set_model(model, keep_view)
                view.set_textured(self.textures.isChecked())
                if kind != 'mod':
                    i = model['info']
                    self.facts.setText(f'{count(i["triangles"], "triangle")} · {count(len(set(i["materials"])), "material")} · '
                                       f'{count(len(set(i["textures"])), "texture")}')
                if model['parts']:
                    self.show_view(view)
                else:
                    self.say('Nothing to see: this model has no visible parts')

        def failed(e):
            self.facts.setText('')
            self.say('No preview: ' + e)
        self.task = Task(work, done, failed)
        self.pool.start(self.task)

    def show_view(self, view):
        self.views.setCurrentWidget(view)
        self.tools.show()
        self.place_overlays()

    def mod_preview(self, mod):
        """The character this mod changes most of, or the changed model alone."""
        found = {os.path.basename(r)[:-4]: r for r in mod.models()}
        if not found:
            return []
        if any(n in self.index['models'] for n in found):
            whole = lib.characters_with(self.index, list(found)[:3])
            if whole:
                return self.files_of(lib.chosen_parts(whole[0], []))
        first = next(iter(found.values()))
        return [(first, None)] if os.path.isfile(self.library.path(first)) else []

    # ---- saving
    def ask_save(self, suggestion, kind):
        folder = self.settings['last_save'] or os.path.join(lib.data_dir(), 'models' if kind == 'glb' else 'textures')
        os.makedirs(folder, exist_ok=True)
        path, _ = QFileDialog.getSaveFileName(self, 'Save as', os.path.join(folder, suggestion + '.' + kind), f'*.{kind}')
        if not path:
            return None
        if not path.lower().endswith('.' + kind):
            path += '.' + kind
        self.settings['last_save'] = os.path.dirname(path)
        self.settings.save()
        return path

    def save_current(self):
        {'texture': lambda: self.save_texture('png'), 'mod': self.share_mod}.get(self.current[0], self.save_glb)()

    def command_parts(self, parts):
        """--with and --piece arguments for [[pak, piece], ...]; the first pak goes in front."""
        files, out = self.files_of(parts), []
        for rel, _ in files[1:]:
            out += ['--with', self.library.path(rel)]
        for rel, pieces in files:
            name = os.path.basename(rel)[:-4]
            if set(pieces) != set(self.index['models'][name]['pieces']):
                out += [x for p in pieces for x in ('--piece', f'{name}:{p}')]
        return self.library.path(files[0][0]), out

    def save_glb(self):
        parts = self.shown_parts()
        if not parts:
            return
        path = self.ask_save(self.current[1], 'glb')
        if not path:
            return
        first, more = self.command_parts(parts)
        d = Job(self, f'Saving {os.path.basename(path)}', [['export-mesh', first, '-o', path] + more])
        d.exec()
        if d.ok:
            self.tell(f'Saved: {path}')

    def swap_character(self):
        """A mod in which other characters look like the one on the stage."""
        parts = self.shown_parts()
        if not parts or not self.character:
            return
        if not self.character.get('human', self.item.get('human')):
            QMessageBox.information(self, TITLE, 'This works for people only: they share one kind of skeleton.')
            return
        mine, me = {p[0] for p in parts}, self.current[1]
        people = {c['id']: c for c in self.index['characters'] if c.get('human') and c['id'] != me}
        people = {n: c for n, c in people.items() if not mine & {p[0] for p in lib.chosen_parts(c, [])}}
        first = self.character['title'].split(',')[0]
        rows = [r for r in self.rows_of('characters') if r[1] in people]
        rows.sort(key=lambda r: people[r[1]]['title'].split(',')[0] != first)       # (other outfits of the same person on top)
        pak, more = self.command_parts(parts)
        only = {}
        for flag, value in zip(more, more[1:]):
            if flag == '--piece':
                base, _, piece = value.partition(':')
                only.setdefault(base, set()).add(piece)
        try:
            pictures = lib.ucmt.part_pictures(lib.ucmt.character_parts([pak] + [v for f, v in zip(more, more[1:]) if f == '--with'], only)[0])
        except (ValueError, OSError):
            pictures = {}
        d = SwapDialog(self, self.character['title'], rows, [m.name for m in self.mods], pictures)
        if not d.exec():
            return
        name = d.name.text().strip()
        self.make(name, [self.swap_command(name, ['--pak', pak, *more, *d.image_options()], people[n]) for n in d.picked], f'Making “{name}”')

    def save_texture(self, kind):
        item, name = self.item, self.current[1]
        path = self.ask_save(item['name'], kind)
        if not path:
            return
        try:
            _, _, tex = self.library.texture(item, self.index['paks'][item['paks'][0]])
            if kind == 'dds':
                linear, levels = lib.ucmt.detile(tex, tex.read())
                with open(path, 'wb') as f:
                    f.write(lib.ucmt.dds_bytes(tex, linear, levels))
            else:
                lib.ucmt.texture_image(tex, 16384).save(path)
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, TITLE, f'{name} could not be saved:\n{e}')
            return
        self.tell(f'Saved: {path}')

    # ---- mods
    def refresh_mods(self):
        self.mods = lib.list_mods()
        names = [m.name for m in self.mods]
        self.settings['enabled'] = [n for n in self.settings['enabled'] if n in names]
        self.update_mod_state()

    def enabled_mods(self):
        by = {m.name: m for m in self.mods}
        return [by[n] for n in self.settings['enabled'] if n in by and by[n].packed]

    def toggle_mod(self, name, on):
        mod = next(m for m in self.mods if m.name == name)
        if on and not mod.packed:
            QMessageBox.information(self, TITLE, f'“{name}” ' + (f'is damaged: {mod.error}' if mod.error else
                                    'has no .ucmod file yet. Select it and press Rebuild.'))
            return
        now = [n for n in self.settings['enabled'] if n != name]
        if on:
            now = self.switch_on(mod)
        self.set_enabled(now)

    def switch_on(self, mod):
        """The mods to use with this one added; others that edit the same model go off."""
        others = [m for m in self.enabled_mods() if m.name != mod.name]
        off = [m.name for m in others if lib.exclusive(m, mod)]
        if off:
            self.tell('Switched off, it changes the same model: ' + ', '.join(off))
        return [m.name for m in others if m.name not in off] + [mod.name]

    def set_enabled(self, names):
        self.settings['enabled'] = names
        self.settings.save()
        self.entries.on = set(names)
        self.list.viewport().update()
        self.update_mod_state()
        if self.with_mods.isChecked() and self.current and self.current[0] != 'mod':
            self.reload(True)

    def update_mod_state(self):
        on = [m for m in self.enabled_mods() if self.settings['game'] in m.games() or not m.games()]
        clash = lib.conflicts(on)
        text = 'without mods' if not on else 'with ' + (f'“{on[0].name}”' if len(on) == 1 else f'{len(on)} mods')
        self.set_state(text + (', some change the same files' if clash else ''), bool(clash))
        self.mod_state.setToolTip('\n'.join(clash) + '\nThe one ticked last wins.' if clash else '\n'.join(m.name for m in on))

    def set_state(self, text, bad=False):
        self.mod_state.setText(text)
        self.mod_state.setProperty('bad', bad)
        self.mod_state.style().unpolish(self.mod_state)
        self.mod_state.style().polish(self.mod_state)

    def show_mod(self, mod):
        lines = [', '.join(lib.GAMES[g][0] for g in mod.games())]
        if mod.packed:
            lines.append(f'{os.path.getsize(mod.file) / 2**20:.1f} MB')
        self.facts.setText(' · '.join(x for x in lines if x) + ('\nChanged since it was packed: press Rebuild' if mod.outdated else ''))
        self.clear_parts()
        for text in mod.summary()[:60]:
            self.parts_list.addWidget(QLabel(text.replace('-', '-\u200b'), objectName='mono', wordWrap=True))
        self.parts_list.addStretch()
        self.b_rebuild.setVisible(mod.editable)
        self.b_share.setEnabled(mod.packed)

    def tell(self, text):
        self.toast.setText(text)
        self.toast.show()
        self.place_overlays()
        QTimer.singleShot(7000, lambda: self.toast.text() == text and self.toast.hide())

    def make(self, name, commands, title):
        """Runs make-mod/pack for a mod and shows it."""
        os.makedirs(lib.mods_dir(), exist_ok=True)
        folder, target = os.path.join(lib.mods_dir(), name), os.path.join(lib.mods_dir(), name + '.ucmod')
        fresh = not os.path.exists(folder)
        part = target + '.new'
        d = Job(self, title, commands + [['pack', '--game', self.settings['game_dir'], '-o', part, folder]])
        d.exec()
        if d.ok:
            os.replace(part, target)
        else:
            if os.path.exists(part):
                os.remove(part)
            if fresh and os.path.isdir(folder) and not os.path.isfile(target):
                shutil.rmtree(folder)              # a first try that failed leaves nothing behind
        self.settings.save()
        self.refresh_mods()
        if d.ok:
            before = self.settings['enabled']
            self.searches['mods'] = ''
            self.current = ('mod', name)
            self.show_tab('mods')
            self.tell(f'“{name}” is ready and switched on')
            self.set_enabled(self.switch_on(next(m for m in self.mods if m.name == name)))
            off = [n for n in before if n not in self.settings['enabled']]
            if off:
                self.tell(f'“{name}” is ready; switched off (same model): ' + ', '.join(off))
        else:
            self.fill_list()
        return d.ok

    def import_model(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Edited model', self.settings['last_open'] or os.path.join(lib.data_dir(), 'models'),
                                              'Blender export (*.glb)')
        if path:
            self.settings['last_open'] = os.path.dirname(path)
            self.settings.save()
            self.import_glb(path)

    def import_instead(self):
        path, _ = QFileDialog.getOpenFileName(self, 'A character put together in Blender',
                                              self.settings['last_open'] or os.path.join(lib.data_dir(), 'models'), 'Blender export (*.glb)')
        if path:
            self.settings['last_open'] = os.path.dirname(path)
            self.settings.save()
            self.swap_file(path)

    def swap_file(self, path, me=''):
        """A mod in which characters look like the parts in a .glb, which may come from several characters of the game."""
        try:
            names, _ = lib.glb_objects(path)
        except (ValueError, OSError) as e:
            QMessageBox.warning(self, TITLE, str(e))
            return
        models = self.index['models']
        paks = list(dict.fromkeys(n.split('.')[0] for n in names if n.split('.')[0] in models))
        if not paks:
            QMessageBox.warning(self, TITLE, f'No object in this file belongs to a character of {lib.GAMES[self.settings["game"]][0]}.\n\n'
                                'Keep the names of the objects (like elena.leather.3). For a character from somewhere else, fit it with '
                                'fit_character.py and use “Import edited .glb…”.')
            return
        people = {c['id']: c for c in self.index['characters'] if c.get('human')}
        # (whose parts are in the file, on top)
        rows = sorted((r for r in self.rows_of('characters') if r[1] in people),
                      key=lambda r: not {p[0] for p in lib.chosen_parts(people[r[1]], [])} & set(paks))
        try:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            pictures, notes = lib.glb_content(path, os.path.dirname(self.library.path(models[paks[0]]['path'])))
        except (ValueError, KeyError, OSError) as e:
            QMessageBox.warning(self, TITLE, f'This file could not be read: {e}')
            return
        finally:
            QApplication.restoreOverrideCursor()
        if not pictures:
            QMessageBox.warning(self, TITLE, 'Nothing in this file can be used.\n\n' + '\n'.join(notes))
            return
        d = SwapDialog(self, os.path.splitext(os.path.basename(path))[0], rows, [m.name for m in self.mods], pictures, notes, [me])
        if d.exec():
            name = d.name.text().strip()
            self.make(name, [self.swap_command(name, ['--model', path, *d.image_options()], people[n]) for n in d.picked], f'Making “{name}”')

    def swap_command(self, name, source, character):
        to, others = self.command_parts(lib.chosen_parts(character, []))
        return ['swap', os.path.join(lib.mods_dir(), name), *source, '--to', to] + [
            {'--with': '--to-with', '--piece': '--to-piece'}.get(x, x) for x in others]

    def is_mixed(self, have, doc):
        """True for a .glb with parts of several characters, or of one that stands on the skeleton of another."""
        used = {doc['skins'][n['skin']].get('name', '') for n in doc.get('nodes', []) if 'skin' in n and 'mesh' in n}
        paks = set(have) | {n[:-4] for n in used if n.endswith('_rig') and n[:-4] in self.index['models']}
        return len(paks) > 1 and not any(paks <= {p[0] for s in c['slots'] for o in s['options'] for p in o}
                                         for c in self.index['characters'])

    def import_glb(self, path):
        try:
            names, doc = lib.glb_objects(path)
        except (ValueError, OSError) as e:
            QMessageBox.warning(self, TITLE, str(e))
            return
        have = {}
        for n in names:
            bits = n.split('.')
            if bits[0] in self.index['models']:
                have.setdefault(bits[0], set()).update([int(bits[2])] if len(bits) >= 3 and re.fullmatch(r'0|[1-9]\d*', bits[2]) else [])
        if not have:
            QMessageBox.warning(self, TITLE, f'No object in this file belongs to a model of {lib.GAMES[self.settings["game"]][0]}.\n\n'
                                'Start from a model saved with “Save as .glb”, and keep the names of its objects '
                                '(like hero-london.shirt.8). New parts must be joined into one of them (Ctrl+J in Blender).')
            return
        if self.is_mixed(have, doc):
            self.swap_file(path)
            return
        # New materials and renamed parts need the other way: the character is put together anew, over itself
        changed, painted = False, {}
        try:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            changed, painted = lib.glb_changes(path, os.path.dirname(self.library.path(self.index['models'][next(iter(have))]['path'])))
        except (ValueError, KeyError, OSError, IndexError):
            pass                       # (an object without a skeleton: the simple way tells what it cannot use)
        finally:
            QApplication.restoreOverrideCursor()
        fitted = any(m.get('name', '').startswith('new_character') for m in doc.get('materials', []))
        if changed and not fitted:
            people = [c for c in self.index['characters'] if c.get('human') and set(have) <= {p[0] for p in lib.chosen_parts(c, [])}]
            if people:
                now = self.current[1] if self.current else ''
                self.swap_file(path, now if now in [c['id'] for c in people] else
                               min(people, key=lambda c: len(lib.chosen_parts(c, [])))['id'])
                return
        # What the file was saved from: the parts on the stage if they fit, else whole models.
        parts = self.shown_parts() if self.current and self.character else []
        if not have.keys() & {p[0] for p in parts}:
            parts = []
        main = max(have, key=lambda n: len(have[n]))
        packs = list(dict.fromkeys([main] + list(have) + [p[0] for p in parts]))
        scope = {n: [p[1] for p in parts if p[0] == n] for n in packs}
        missing = []
        for n in packs:
            meshes = lib.ucmt.read_submeshes(lib.ucmt.Pak(self.library.path(self.index['models'][n]['path'])))
            inside = scope[n] or {x.piece for x in meshes if x.index in have.get(n, ())}
            lost = [x for x in meshes if x.piece in inside and not x.far and 'shadowblocker' not in x.material
                    and x.index not in have.get(n, ())]
            missing += [(n, f'{n} (the whole part)')] if n not in have else [
                (f'{n}.{x.index}', x.short.replace(':default', '')) for x in lost]
        d = ImportDialog(self, f'{os.path.basename(path)}  →  {", ".join(packs)}', [m for m in self.mods if m.editable],
                         lib.valid_name(os.path.splitext(os.path.basename(path))[0]), missing, True)
        d.offer(*lib.fitted_textures(path, doc, {e['name'] for e in self.index['textures'].values()}))
        if painted and not fitted:
            d.listed.setText('Painted over in your file, comes along: ' + ', '.join(n.rpartition('_')[0] for n in painted))
        if not d.exec():
            return
        def path_of(n):
            return self.library.path(self.index['models'][n]['path'])
        cmd = ['make-mod', os.path.join(lib.mods_dir(), d.result_name()), '--pak', path_of(main)]
        for n in packs[1:]:
            if n in have or n not in d.kept():
                cmd += ['--with', path_of(n)]
        for n in packs:
            cmd += [x for p in scope[n] for x in ('--piece', f'{n}:{p}')]
        cmd += [x for k in d.kept() for x in ('--keep', k)]
        with tempfile.TemporaryDirectory() as folder:
            files = []
            given = {os.path.splitext(os.path.basename(f))[0] for f in d.files}
            for name, image in painted.items() if not fitted else ():
                if name.rpartition('_')[0] not in given:
                    files.append(f'{name}={os.path.join(folder, name + ".png")}')
                    image.save(os.path.join(folder, name + '.png'), compress_level=1)
            self.make(d.result_name(), [cmd + [path] + d.files + files], f'Making “{d.result_name()}”')

    def replace_texture(self):
        item = self.item
        path, _ = QFileDialog.getOpenFileName(self, 'Your image', self.settings['last_open'], 'Images (*.png *.jpg *.jpeg *.tga *.bmp)')
        if not path:
            return
        self.settings['last_open'] = os.path.dirname(path)
        if item['fmt'] not in lib.ucmt.WRITABLE:
            QMessageBox.information(self, TITLE, f'This texture uses the format {item["fmt"]}, which cannot be written yet.')
            return
        d = ImportDialog(self, f'{os.path.basename(path)}  →  {item["name"]}', [m for m in self.mods if m.editable],
                         lib.valid_name(item['name'] + '-mod'))
        if d.exec():
            cmd = ['make-mod', os.path.join(lib.mods_dir(), d.result_name()), '--pak', self.library.path(self.index['paks'][item['paks'][0]])]
            for p in item['paks'][1:]:
                cmd += ['--with', self.library.path(self.index['paks'][p])]
            self.make(d.result_name(), [cmd + [f'{item["name"]}_{item["key"].rsplit("/", 1)[-1]}={path}']], f'Making “{d.result_name()}”')

    def install_mod(self, path=None):
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, 'Install a mod', self.settings['last_open'], 'Mods (*.ucmod)')
        if not path:
            return
        try:
            lib.read_ucmod(path)
        except (ValueError, OSError) as e:
            QMessageBox.warning(self, TITLE, f'This mod cannot be used: {e}')
            return
        name = lib.valid_name(os.path.basename(path)[:-6]) or 'mod'
        target = os.path.join(lib.mods_dir(), name + '.ucmod')
        if os.path.abspath(path) != os.path.abspath(target):
            if (os.path.exists(target) or os.path.isdir(target[:-6])) and QMessageBox.question(
                    self, TITLE, f'“{name}” exists already. Replace its .ucmod file?') != QMessageBox.StandardButton.Yes:
                return
            os.makedirs(lib.mods_dir(), exist_ok=True)
            shutil.copyfile(path, target)
        self.refresh_mods()
        self.current = ('mod', name)
        self.searches['mods'] = ''
        self.show_tab('mods')
        self.toggle_mod(name, True)

    def rebuild_mod(self):
        self.make(self.current[1], [], f'Packing “{self.current[1]}”')

    def share_mod(self):
        mod = self.item
        path = self.ask_save(mod.name, 'ucmod')
        if path and os.path.abspath(path) != os.path.abspath(mod.file):
            shutil.copyfile(mod.file, path)
            self.tell(f'Saved: {path}')

    def open_mod_folder(self):
        mod = self.item
        self.open_path(mod.folder if os.path.isdir(mod.folder) else lib.mods_dir())

    def delete_mod(self):
        mod = self.item
        if QMessageBox.question(self, TITLE, f'Move the mod “{mod.name}” to the trash?') != QMessageBox.StandardButton.Yes:
            return
        for p in (mod.file, mod.folder):
            if os.path.exists(p):
                r = QFile.moveToTrash(p)
                if not (r[0] if isinstance(r, tuple) else r):
                    QMessageBox.warning(self, TITLE, f'Could not move to the trash:\n{p}')
        self.refresh_mods()
        self.settings.save()
        self.current = None
        self.fill_list()
        self.clear_view('Select a mod on the left')

    def open_path(self, path):
        os.makedirs(path, exist_ok=True) if not os.path.exists(path) else None
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    # ---- the game
    def launch_game(self):
        if self.game_process and self.game_process.poll() is None:
            return
        port = self.settings['port_dir']
        if not lib.is_port_dir(port):
            QMessageBox.information(self, TITLE, f'Choose the folder of the Uncharted port (with {lib.start_script()}) first.')
            self.edit_settings()
            if not lib.is_port_dir(self.settings['port_dir']):
                return
            port = self.settings['port_dir']
        game = self.settings['game']
        mods = [m for m in self.enabled_mods() if game in m.games() or not m.games()]
        if mods and not self.settings['unpatched'] and not lib.loads_mods(port):
            box = QMessageBox(QMessageBox.Icon.Warning, TITLE, 'No .ucmod loader was found in this version of the Uncharted port.\n\n'
                              'If your port is unpatched, the app can build a second game folder with the mods in it. That takes up '
                              'to 1.4 GB for each changed texture archive; your game stays untouched.', parent=self)
            second = box.addButton('My port is unpatched: build it', QMessageBox.ButtonRole.AcceptRole)
            start = box.addButton('Start without mods', QMessageBox.ButtonRole.DestructiveRole)
            box.addButton('Cancel', QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is second:
                self.settings['unpatched'] = True
                self.settings.save()
            elif box.clickedButton() is start:
                mods = []
            else:
                return
        second = ''
        if mods and self.settings['unpatched']:
            mods = self.enabled_mods()                     # (of all three games: switching the game builds nothing again)
            second = self.build_second(port, game, [m.file for m in mods])
            if not second:
                return
        env = {k: v for k, v in os.environ.items() if k not in ('BB_MOD_PATCHES', 'VIRTUAL_ENV', 'APPDIR', 'APPIMAGE', 'ARGV0',
               'OWD', 'UCMODTOOL_BUNDLE') and not k.startswith(('QT_', 'PYTHON'))}
        env['BB_GAME_DIR'] = self.settings['game_dir']
        if second:                     # (one folder per game: the port and its launcher take these before their own game folder)
            env.update({f'BB_GAME_DIR_{g.upper()}': second for g in lib.GAMES})
        elif mods:
            env['BB_MOD_PATCHES'] = ';'.join(m.file for m in mods)
        cmd = [os.path.join(port, 'Play Uncharted.exe'), game] if os.name == 'nt' else ['bash', os.path.join(port, 'play.sh'), game]
        try:
            self.game_process = subprocess.Popen(cmd, cwd=port, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                 stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            QMessageBox.warning(self, TITLE, f'The game could not be started:\n{e}')
            return
        self.game_mods, self.game_start = [] if second else mods, time.time()
        self.launch.setText('Game is running')
        self.launch.setEnabled(False)
        self.watch = QTimer(self)
        self.watch.timeout.connect(self.watch_game)
        self.watch.start(1500)

    def build_second(self, port, game, files):
        """The second game folder with just these mods; '' when that did not work."""
        folder, source = lib.second_dir(self.settings), self.settings['game_dir']
        problem = lib.second_dir_problem(folder, source)
        own = lib.own_folder_in_launcher(port, game)
        if own and os.path.realpath(own) != os.path.realpath(folder):
            problem = f'the launcher of the port has a folder of its own for this game ({own}) and would use that. Clear it there, on ' \
                      'the Game page'
        if problem:
            QMessageBox.warning(self, TITLE, f'The second game folder cannot be used: {problem}.\n\n{folder}\n\nEdit > Folders changes it.')
            return ''
        if not lib.second_dir_ready(folder, source, files):
            d = Job(self, 'Building the second game folder', [['mount', '--game', source, '--out', folder, *files]])
            d.exec()
            if not d.ok:
                return ''
        return folder

    def watch_game(self):
        code = self.game_process.poll()
        seen = lib.log_problems(self.settings['port_dir'], self.game_start)
        if self.game_mods and seen:
            changed, bad = seen
            if bad:
                self.set_state('Problem with a mod: ' + bad[0], True)
                self.mod_state.setToolTip('\n'.join(bad))
            elif changed:
                self.set_state(f'mods active: {count(changed, "game file")} changed so far')
        if code is None:
            return
        self.watch.stop()
        self.launch.setText('Launch Game')
        self.launch.setEnabled(True)
        if not (seen and seen[1]):
            self.update_mod_state()
        if code and time.time() - self.game_start < 90:
            box = QMessageBox(QMessageBox.Icon.Warning, TITLE, 'The game stopped with an error.', parent=self)
            log = box.addButton('Show log', QMessageBox.ButtonRole.ActionRole)
            box.addButton('Close', QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is log:
                self.show_log()

    def add_to_menu(self):
        try:
            write_menu_entry()
        except OSError as e:
            QMessageBox.warning(self, TITLE, f'The menu entry could not be written:\n{e}')
            return
        self.tell('Added: look for “Uncharted Trilogy ucmod Tool” in your application menu')

    def show_log(self):
        path = os.path.join(self.settings['port_dir'], 'user', 'last_run.log')
        try:
            with open(path, encoding='utf-8', errors='replace') as f:
                text = f.read()[-60000:]
        except OSError:
            text = 'No log yet.'
        d = QDialog(self)
        d.setWindowTitle('Log of the last game run')
        d.resize(1000, 600)
        box = QVBoxLayout(d)
        view = QPlainTextEdit(text, readOnly=True)
        view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        box.addWidget(view)
        b = QPushButton('Copy all')
        b.clicked.connect(lambda: QGuiApplication.clipboard().setText(text))
        box.addWidget(b, 0, Qt.AlignmentFlag.AlignRight)
        view.moveCursor(view.textCursor().MoveOperation.End)
        d.exec()

    # ---- files dropped on the window
    def dragEnterEvent(self, e):
        if any(u.toLocalFile().lower().endswith(('.glb', '.ucmod')) for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls()]
        e.acceptProposedAction()
        path = next((f for f in files if f.lower().endswith(('.glb', '.ucmod'))), None)
        if path:       # (after the drop has ended, so the window dropped from is not kept waiting)
            QTimer.singleShot(0, lambda: self.install_mod(path) if path.lower().endswith('.ucmod') else self.import_glb(path))

    def closeEvent(self, e):
        self.settings.save()
        for t in (self.task, self.scan):
            if t:
                t.cancelled = True
        self.pool.waitForDone(3000)
        self.thumbs.close()
        self.model_view.release()
        e.accept()


def write_menu_entry():
    """Puts the app into the application menu (file managers rarely run a script on a click)."""
    folder = os.path.join(os.environ.get('XDG_DATA_HOME') or os.path.expanduser('~/.local/share'), 'applications')
    os.makedirs(folder, exist_ok=True)
    start, icon = lib.BUNDLE or os.path.join(lib.ROOT, 'modtool.sh'), os.path.join(HERE, 'icon.svg')
    if lib.BUNDLE:                     # (inside the package the picture is only there while the app runs)
        kept = os.path.join(os.path.dirname(folder), 'uncharted-modtool', 'icon.svg')
        os.makedirs(os.path.dirname(kept), exist_ok=True)
        shutil.copyfile(icon, kept)
        icon = kept
    for c in '\\"`$':
        start = start.replace(c, '\\' + c)
    start = start.replace('\\', '\\\\').replace('%', '%%')
    with open(os.path.join(folder, 'uncharted-modtool.desktop'), 'w', encoding='utf-8') as f:
        f.write(f'[Desktop Entry]\nType=Application\nName={TITLE}\nComment=Models, textures and mods for the Uncharted games\n'
                f'Exec="{start}"\nIcon={icon}\nTerminal=false\nCategories=Game;Utility;\n'
                'StartupWMClass=uncharted-modtool\n')


def opengl_works():
    """Without OpenGL the window would stay empty, or not appear at all."""
    context, surface = QOpenGLContext(), QOffscreenSurface()
    surface.setFormat(QSurfaceFormat.defaultFormat())
    surface.create()
    if not context.create() or not context.makeCurrent(surface):
        return False
    version = context.format().version()
    context.doneCurrent()
    return tuple(version) >= (3, 3)


def main():
    if os.name == 'nt':                # (else the taskbar shows Python's icon)
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('uncharted.ucmodtool')
    QSurfaceFormat.setDefaultFormat(surface_format())
    app = QApplication(sys.argv)
    app.setApplicationName(TITLE)
    if not opengl_works():
        if app.platformName() == 'wayland' and os.environ.get('DISPLAY') and hasattr(sys, 'orig_argv'):
            print('No OpenGL on Wayland: starting again on X11', flush=True)
            os.environ['QT_QPA_PLATFORM'] = 'xcb'
            os.execv(sys.executable, [sys.executable] + sys.orig_argv[1:])
        QMessageBox.critical(None, TITLE, 'The graphics driver gives this app no OpenGL 3.3, which its window needs.\n\n'
                             'Installing or updating the driver of the graphics card usually helps.')
        return 1
    app.setDesktopFileName('uncharted-modtool')
    app.setStyle('Fusion')
    for f in ('Lora.ttf', 'SpaceMono-Regular.ttf', 'DMSans.ttf'):
        QFontDatabase.addApplicationFont(os.path.join(HERE, 'fonts', f))
    app.setWindowIcon(QIcon(os.path.join(HERE, 'icon.svg')))
    app.setStyleSheet(STYLE)
    settings = lib.Settings()
    home = lib.BUNDLE or lib.ROOT
    if sys.platform.startswith('linux') and settings.get('menu_entry') != home:
        try:                           # once, and again when the folder has moved; a deleted entry stays deleted
            write_menu_entry()
            settings['menu_entry'] = home
            settings.save()
        except OSError:
            pass
    w = Window(settings)
    w.show()
    return app.exec()
