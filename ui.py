"""p2poolv2ctl: frosted-glass window + tray icon. Started by p2poolv2ctl.py with no arguments."""
import ctypes, datetime, html, math, os, re, shlex, socket, subprocess, sys, threading, time, tomllib, webbrowser
from pathlib import Path

from PySide6.QtCore import (QAbstractAnimation, QEasingCurve, QEvent, QObject, QParallelAnimationGroup, QPoint,
                            QPointF, QPropertyAnimation, QRectF, Qt, QTimer, QVariantAnimation, Signal)
from PySide6.QtGui import (QAction, QColor, QFontDatabase, QIcon, QPainter, QPainterPath, QPixmap, QRegion,
                           QSyntaxHighlighter, QTextCharFormat, QFont)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QLineEdit,
                               QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
                               QStackedWidget, QSystemTrayIcon, QVBoxLayout, QWidget)

import p2poolv2ctl as core

ASSETS = Path(__file__).resolve().parent / "assets"
ORANGE, RED, AMBER = "#F7931A", "#FF6B5B", "#F5C26B"
GREEN, YELLOW = "#4ADE80", "#F5D04C"  # node state dots
GLASS = QColor(20, 17, 15, 178)        # tint over KWin's blur
GLASS_NO_BLUR = QColor(20, 17, 15, 236)
# dot centres of the p2poolv2.org mark (16-unit viewBox). Left pair = Bitcoin Core, right pair = P2Poolv2.
DOTS = [((4.268, 3.679), 0), ((5.394, 10.343), 0), ((10.695, 5.605), 1), ((11.732, 12.321), 1)]
DOT_R = 1.733
NAMES = {"bitcoind": "Bitcoin Core", "p2poolv2": "P2Poolv2", core.PEER_UNIT: "Peer data"}
LOG_KEYS = ("p2poolv2", "bitcoind", core.PEER_UNIT, "job")  # order of the Logs tabs


def _anim_factor():
    """KDE's System Settings animation speed (0 = animations off)."""
    try:
        v = subprocess.run(["kreadconfig6", "--group", "KDE", "--key", "AnimationDurationFactor"],
                           capture_output=True, text=True, timeout=3).stdout.strip()
        return float(v) if v else 1.0
    except Exception:
        return 1.0


ANIM = _anim_factor()
EASE = QEasingCurve.OutCubic


def ms(d):
    return int(d * ANIM)


def flash(lbl):
    """A value just changed (new block or share): flash it orange, fade back to white."""
    if not ANIM:
        return
    a = QVariantAnimation(lbl, startValue=QColor(ORANGE), endValue=QColor(255, 255, 255, 235),
                          duration=ms(1400), easingCurve=EASE)
    a.valueChanged.connect(lambda c: lbl.setStyleSheet(f"color: {c.name(QColor.HexArgb)}"))
    a.start(QAbstractAnimation.DeleteWhenStopped)


def reveal(w, show):
    """Slide a widget open/closed with a fade."""
    if getattr(w, "_want", w.isVisible()) == show:
        return
    w._want = show
    if getattr(w, "_anim", None):
        w._anim.stop()
    if not ANIM:
        w.setVisible(show)
        return
    eff = QGraphicsOpacityEffect(w)
    w.setGraphicsEffect(eff)
    h = w.sizeHint().height()
    start_h = w.height() if w.isVisible() else 0
    if show:
        w.setMaximumHeight(start_h)
        w.show()
    grp = QParallelAnimationGroup(w)
    for target, prop, a, b in ((w, b"maximumHeight", start_h, h if show else 0),
                               (eff, b"opacity", eff.opacity() if not show else 0.0, 1.0 if show else 0.0)):
        an = QPropertyAnimation(target, prop, duration=ms(300), easingCurve=EASE)
        an.setStartValue(a)
        an.setEndValue(b)
        grp.addAnimation(an)

    def done():
        w.setGraphicsEffect(None)
        w.setMaximumHeight(16777215)
        w.setVisible(show)
        w._anim = None
    grp.finished.connect(done)
    w._anim = grp
    grp.start()


class StatusDot(QWidget):
    """State dot that fades between colours and pulses a ring while starting or stopping."""
    def __init__(self):
        super().__init__()
        self.setFixedSize(20, 20)
        self.color, self.target, self.halo = QColor(RED), QColor(RED), 0.0
        self.fade = QVariantAnimation(self, duration=ms(450), easingCurve=EASE)
        self.fade.valueChanged.connect(self._set_color)
        self.pulse = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=max(ms(1500), 1), loopCount=-1)
        self.pulse.valueChanged.connect(self._set_halo)

    def _set_color(self, c):
        self.color = c
        self.update()

    def _set_halo(self, v):
        self.halo = v
        self.update()

    def set(self, color, pulsing):
        c = QColor(color)
        if c != self.target:
            self.target = c
            if ANIM:
                self.fade.stop()
                self.fade.setStartValue(self.color)
                self.fade.setEndValue(c)
                self.fade.start()
            else:
                self._set_color(c)
        if pulsing and ANIM and self.pulse.state() != QAbstractAnimation.Running:
            self.pulse.start()
        elif not pulsing and self.pulse.state() == QAbstractAnimation.Running:
            self.pulse.stop()
            self._set_halo(0.0)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        c = QPointF(self.width() / 2, self.height() / 2)
        if self.halo:
            ring = QColor(self.color)
            ring.setAlphaF(0.55 * (1 - self.halo))
            p.setBrush(ring)
            p.drawEllipse(c, 4.5 + 5 * self.halo, 4.5 + 5 * self.halo)
        p.setBrush(self.color)
        p.drawEllipse(c, 4.5, 4.5)
        p.end()


class Pill(QWidget):
    """The highlight behind the active tab; slides between tabs."""
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 26))
        p.drawRoundedRect(QRectF(self.rect()), 7, 7)
        p.end()


def draw_mark(p, rect, lit, off=QColor(255, 255, 255, 46), alpha=1.0):
    s = min(rect.width(), rect.height()) / 16
    ox, oy = rect.x() + (rect.width() - 16 * s) / 2, rect.y() + (rect.height() - 16 * s) / 2
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    for (cx, cy), i in DOTS:
        c = QColor(ORANGE) if lit[i] else QColor(off)
        if lit[i]:
            c.setAlphaF(alpha)
        p.setBrush(c)
        p.drawEllipse(QPointF(ox + cx * s, oy + cy * s), DOT_R * s, DOT_R * s)


def mark_icon(lit):
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    draw_mark(p, QRectF(0, 0, 64, 64), lit, off=QColor(150, 150, 150, 150))
    p.end()
    return QIcon(pm)


def enable_blur(win, region=None):
    """Ask KWin to blur what's behind the window (KWindowEffects::enableBlurBehind)."""
    try:
        import shiboken6
        f = ctypes.CDLL("libKF6WindowSystem.so.6")._ZN14KWindowEffects16enableBlurBehindEP7QWindowbRK7QRegion
        f.argtypes, f.restype = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_void_p], None
        win._blur_region = region or QRegion()  # empty region = whole window; keep it alive
        f(shiboken6.getCppPointer(win.windowHandle())[0], True, shiboken6.getCppPointer(win._blur_region)[0])
        return True
    except Exception:
        return False


def lan_ip():
    """This computer's address on the local network (the one used for outgoing traffic)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))  # UDP connect sends nothing; it only picks the route
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def make_popup(win):
    """Make the window a layer-shell surface anchored bottom-right, above the panel, like Plasma's popups."""
    if QApplication.platformName() != "wayland":
        return False
    try:
        import shiboken6
        L = ctypes.CDLL("libLayerShellQtInterface.so.6")
        get = L._ZN12LayerShellQt6Window3getEP7QWindow
        get.restype, get.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
        anchors = L._ZN12LayerShellQt6Window10setAnchorsE6QFlagsINS0_6AnchorEE
        margins = L._ZN12LayerShellQt6Window10setMarginsERK8QMargins
        keyboard = L._ZN12LayerShellQt6Window24setKeyboardInteractivityENS0_21KeyboardInteractivityE
        anchors.argtypes = keyboard.argtypes = [ctypes.c_void_p, ctypes.c_int]
        margins.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        win.winId()  # creates the QWindow; its Wayland role is assigned at first show, so this must come first
        lw = get(shiboken6.getCppPointer(win.windowHandle())[0])
        if not lw:
            return False
        anchors(lw, 2 | 8)  # AnchorBottom | AnchorRight; exclusive zone 0 keeps it clear of the panel
        win._margins = (ctypes.c_int * 4)(0, 0, 10, 10)  # left, top, right, bottom; kept alive
        margins(lw, ctypes.addressof(win._margins))
        keyboard(lw, 2)  # OnDemand: focus when shown or clicked, so clicking elsewhere deactivates it
        return True
    except Exception:
        return False


def rise_in(w):
    """Fade a widget in while it eases up a few pixels."""
    if not ANIM:
        return
    eff = QGraphicsOpacityEffect(w)
    w.setGraphicsEffect(eff)
    end = w.pos()
    grp = QParallelAnimationGroup(w)
    grp.addAnimation(QPropertyAnimation(eff, b"opacity", duration=ms(260), easingCurve=EASE, startValue=0.0, endValue=1.0))
    grp.addAnimation(QPropertyAnimation(w, b"pos", duration=ms(320), easingCurve=EASE,
                                        startValue=end + QPoint(0, 14), endValue=end))
    grp.finished.connect(lambda: w.setGraphicsEffect(None))
    grp.start(QAbstractAnimation.DeleteWhenStopped)


ANSI = re.compile(r"\x1b\[[0-9;]*m")
STAMP = re.compile(r"^(\d{4}-\d\d-\d\dT[\d:.]+Z?)\s*")


def log_html(line):
    line = ANSI.sub("", line)
    color = RED if " ERROR " in line[:48] or line.startswith("ERROR") else AMBER if " WARN " in line[:48] else "rgba(255,255,255,0.78)"
    m = STAMP.match(line)
    stamp = f'<span style="color:rgba(255,255,255,0.32)">{html.escape(m.group(1)[11:19])}</span> ' if m else ""
    rest = line[m.end():] if m else line
    if not m and color not in (RED, AMBER):  # continuation of a multi-line entry
        color = "rgba(255,255,255,0.5)"
    return f'{stamp}<span style="color:{color}">{html.escape(rest)}</span>'


class ConfigHighlighter(QSyntaxHighlighter):
    def __init__(self, doc):
        super().__init__(doc)

        def fmt(color, bold=False):
            f = QTextCharFormat()
            f.setForeground(QColor(color))
            if bold:
                f.setFontWeight(QFont.DemiBold)
            return f
        self.rules = [
            (re.compile(r"^\s*[\w.-]+(?=\s*=)"), fmt("#FFFFFF")),
            (re.compile(r'"[^"]*"'), fmt("#F2C48D")),
            (re.compile(r"^\s*\[[^\]]*\]"), fmt(ORANGE, True)),
            (re.compile(r"^\s*[#;].*"), fmt("#77706A")),
        ]

    def highlightBlock(self, text):
        for rx, f in self.rules:
            for m in rx.finditer(text):
                self.setFormat(m.start(), m.end() - m.start(), f)


class Bus(QObject):
    status = Signal(dict)
    versions = Signal(dict)
    job_log = Signal(str)
    job_done = Signal(str, bool)
    boot_done = Signal(str, bool)  # error text ("" if fine), boot enabled now
    follow_line = Signal(int, str)
    tool_done = Signal(str, bool, str)  # Tools command key, ok, output


def qss(sans, mono):
    return f"""
    QWidget {{ color: rgba(255,255,255,0.92); font-family: "{sans}"; font-size: 13px; background: transparent; }}
    QLabel#title {{ font-size: 19px; font-weight: 600; }}
    QLabel#sub, QLabel#cap, QLabel#meta {{ color: rgba(255,255,255,0.55); }}
    QLabel#cap {{ font-size: 12px; }}
    QLabel#section {{ font-size: 15px; font-weight: 600; }}
    QLabel#num {{ font-family: "{mono}"; font-size: 27px; font-weight: 500; }}
    QLabel#mono {{ font-family: "{mono}"; font-size: 12px; color: rgba(255,255,255,0.7); }}
    QLabel#error {{ color: {RED}; }}
    QLabel#faint {{ color: rgba(255,255,255,0.34); font-size: 12px; }}
    QLabel#cmd {{ color: rgba(255,255,255,0.34); font-family: "{mono}"; font-size: 11px; }}
    QFrame#rule {{ background: rgba(255,255,255,0.09); border: none; min-height: 1px; max-height: 1px; }}
    QPushButton {{ border: 1px solid rgba(255,255,255,0.16); border-radius: 7px; padding: 6px 14px;
                   background: rgba(255,255,255,0.05); }}
    QPushButton:hover {{ background: rgba(255,255,255,0.11); }}
    QPushButton:pressed {{ background: rgba(255,255,255,0.17); }}
    QPushButton:focus {{ border-color: rgba(255,255,255,0.75); }}
    QPushButton:disabled {{ color: rgba(255,255,255,0.3); border-color: rgba(255,255,255,0.07); background: transparent; }}
    QPushButton#primary {{ background: {ORANGE}; border-color: {ORANGE}; color: #1E1100; font-weight: 600; }}
    QPushButton#primary:hover {{ background: #FFA53D; border-color: #FFA53D; }}
    QPushButton#primary:focus {{ border-color: #FFFFFF; }}
    QPushButton#primary:disabled {{ background: rgba(247,147,26,0.3); border-color: transparent; color: rgba(30,17,0,0.6); }}
    QPushButton#tab {{ border: none; background: transparent; color: rgba(255,255,255,0.55); padding: 6px 12px; }}
    QPushButton#tab:hover {{ color: #FFFFFF; }}
    QPushButton#tab:checked {{ color: #FFFFFF; background: rgba(255,255,255,0.09); }}
    QPushButton#tab:focus {{ border: 1px solid rgba(255,255,255,0.6); }}
    QPushButton#nav {{ border: none; background: transparent; color: rgba(255,255,255,0.55); padding: 6px 12px; }}
    QPushButton#nav:hover, QPushButton#nav:checked {{ color: #FFFFFF; }}
    QPushButton#nav:focus {{ border: 1px solid rgba(255,255,255,0.6); }}
    QFrame#banner {{ background: rgba(247,147,26,0.10); border: 1px solid rgba(247,147,26,0.38); border-radius: 10px; }}
    QPlainTextEdit {{ font-family: "{mono}"; font-size: 12px; color: rgba(255,255,255,0.74);
                      background: rgba(0,0,0,0.30); border: 1px solid rgba(255,255,255,0.08); border-radius: 10px;
                      padding: 6px; selection-background-color: rgba(247,147,26,0.45); }}
    QPlainTextEdit:focus {{ border-color: rgba(255,255,255,0.28); }}
    QLineEdit#data {{ font-family: "{mono}"; font-size: 12px; }}
    QLineEdit, QComboBox {{ background: rgba(0,0,0,0.30);
                            border: 1px solid rgba(255,255,255,0.10); border-radius: 7px; padding: 5px 8px;
                            selection-background-color: rgba(247,147,26,0.45); }}
    QLineEdit:focus, QComboBox:focus {{ border-color: rgba(255,255,255,0.32); }}
    QComboBox::drop-down {{ border: none; width: 22px; }}
    QComboBox::down-arrow {{ image: url("{ASSETS}/chevron.svg"); width: 10px; height: 6px; }}
    QComboBox QAbstractItemView {{ background: #1E1A17; border: 1px solid rgba(255,255,255,0.12); outline: 0;
                                   selection-background-color: rgba(247,147,26,0.22); padding: 4px; }}
    QPushButton#menuitem {{ text-align: left; border: none; background: transparent; color: rgba(255,255,255,0.6);
                            padding: 5px 10px; border-radius: 6px; }}
    QPushButton#menuitem:hover {{ color: #FFFFFF; }}
    QPushButton#menuitem:checked {{ color: #FFFFFF; background: rgba(255,255,255,0.09); }}
    QPushButton#menuitem:focus {{ border: 1px solid rgba(255,255,255,0.6); }}
    QCheckBox {{ spacing: 9px; }}
    QCheckBox:focus {{ color: #FFFFFF; text-decoration: underline; }}
    QCheckBox::indicator {{ width: 30px; height: 16px; image: url("{ASSETS}/switch-off.svg"); }}
    QCheckBox::indicator:checked {{ image: url("{ASSETS}/switch-on.svg"); }}
    QProgressBar {{ border: none; background: rgba(255,255,255,0.10); border-radius: 2px; max-height: 4px; }}
    QProgressBar::chunk {{ background: {ORANGE}; border-radius: 2px; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: rgba(255,255,255,0.18); border-radius: 3px; min-height: 28px; }}
    QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
    QScrollBar::handle:horizontal {{ background: rgba(255,255,255,0.18); border-radius: 3px; min-width: 28px; }}
    QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ height: 0; width: 0; background: none; }}
    QMenu {{ background: #1E1A17; border: 1px solid rgba(255,255,255,0.12); padding: 4px; }}
    QMenu::item {{ background: transparent; padding: 6px 22px 6px 12px; border-radius: 5px; }}
    QMenu::item:selected {{ background: rgba(247,147,26,0.22); color: #FFFFFF; }}
    QMenu::item:disabled {{ color: rgba(255,255,255,0.35); }}
    QMenu::separator {{ height: 1px; background: rgba(255,255,255,0.10); margin: 4px 6px; }}
    """


def label(text="", name=None):
    w = QLabel(text)
    if name:
        w.setObjectName(name)
    return w


def button(text, slot, name=None):
    b = QPushButton(text)
    if name:
        b.setObjectName(name)
    b.clicked.connect(slot)
    b.setCursor(Qt.PointingHandCursor)
    b.setFocusPolicy(Qt.TabFocus)  # focus ring for keyboard users only, not after every click
    return b


def rule():
    f = QFrame()
    f.setObjectName("rule")
    return f


class Subtitle(QLabel):
    def setText(self, text):  # hidden while empty, so the title alone centres beside the mark
        super().setText(text)
        self.setVisible(bool(text))


class Mark(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(46, 46)
        self.lit, self.alpha = (False, False), 1.0

    def paintEvent(self, _):
        p = QPainter(self)
        draw_mark(p, QRectF(self.rect()), self.lit, alpha=self.alpha)
        p.end()


STATE_TEXT = {"active": ("Running", GREEN), "activating": ("Starting", YELLOW), "deactivating": ("Stopping", YELLOW),
              "failed": ("Stopped after an error", RED), "reloading": ("Restarting", YELLOW)}


class ServicePanel(QWidget):
    def __init__(self, unit, app):
        super().__init__()
        self.unit, self.app = unit, app
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 18, 0, 18)
        v.setSpacing(12)

        top = QHBoxLayout()
        top.addWidget(label(NAMES[unit], "section"))
        top.addStretch()
        self.dot = StatusDot()
        self.state = label()
        st_row = QHBoxLayout()
        st_row.setSpacing(2)  # the dot widget already has room around it for its pulse ring
        st_row.addWidget(self.dot)
        st_row.addWidget(self.state)
        top.addLayout(st_row)
        v.addLayout(top)

        stats = QHBoxLayout()
        stats.setSpacing(44)
        self.nums, self.caps = [], []
        for _ in range(3):
            col = QVBoxLayout()
            col.setSpacing(0)
            n, c = label("–", "num"), label("", "cap")
            col.addWidget(n)
            col.addWidget(c)
            stats.addLayout(col)
            self.nums.append(n)
            self.caps.append(c)
        stats.addStretch()
        v.addLayout(stats)

        self.error = label("", "error")
        self.error.setWordWrap(True)
        self.error.hide()
        v.addWidget(self.error)

        row = QHBoxLayout()
        self.meta = label("", "meta")
        self.meta.setTextInteractionFlags(Qt.TextSelectableByMouse)
        row.addWidget(self.meta)
        row.addStretch()
        if unit == "p2poolv2":
            row.addWidget(button("Open dashboard", app.open_dashboard))
        self.restart = button("Restart", lambda: app.run_job(f"Restarting {NAMES[unit]}",
                                                             lambda log: core.systemctl("restart", unit, log=log)))
        self.toggle = button("Stop", self.on_toggle)
        row.addWidget(self.restart)
        row.addWidget(self.toggle)
        v.addLayout(row)

        self.banner = QFrame()
        self.banner.setObjectName("banner")
        b = QHBoxLayout(self.banner)
        b.setContentsMargins(14, 10, 10, 10)
        bv = QVBoxLayout()
        bv.setSpacing(6)
        self.banner_text = label()
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.hide()
        bv.addWidget(self.banner_text)
        bv.addWidget(self.progress)
        b.addLayout(bv, 1)
        self.install = button("Install update", lambda: app.install(unit), "primary")
        b.addWidget(self.install)
        self.banner.hide()
        v.addWidget(self.banner)
        self.active = False

    def on_toggle(self):
        if self.toggle.text() == "Stop":  # also "activating" (crash loop waiting to restart)
            units = ("p2poolv2", "bitcoind") if self.unit == "bitcoind" else (self.unit,)
            self.app.run_job(f"Stopping {NAMES[self.unit]}", lambda log: core.systemctl("stop", *units, log=log))
        else:
            self.app.run_job(f"Starting {NAMES[self.unit]}", lambda log: core.systemctl("start", self.unit, log=log))

    def set_state(self, s, busy):
        st = s.get(self.unit, "unknown")
        self.active = st == "active"
        text, color = STATE_TEXT.get(st, ("Stopped", RED))
        err = s.get({"bitcoind": "btc_err", "p2poolv2": "p2p_err"}.get(self.unit, ""))
        if st == "active" and err and (self.unit == "p2poolv2" or "-28" in err or "Loading" in err or "Verifying" in err):
            text, color = "Starting up", YELLOW  # process is up, RPC/API still warming up
        self.dot.set(color, color == YELLOW)
        self.state.setText(text)
        self.toggle.setText("Stop" if self.active or st == "activating" else "Start")
        self.toggle.setObjectName("" if self.active else "primary")
        self.toggle.style().unpolish(self.toggle)
        self.toggle.style().polish(self.toggle)
        for w in (self.toggle, self.restart):
            w.setEnabled(not busy)
        self.restart.setEnabled(not busy and self.active)
        self.install.setEnabled(not busy)

        if self.unit == "bitcoind" and s.get("chain") not in (None, "testnet5") and not err:
            err = f"Bitcoin Core is on {s['chain']}, not testnet5. Check bitcoin.conf."
        self.error.setText(err or "")
        self.error.setVisible(bool(err))
        if self.unit == "bitcoind":
            blocks, headers, prog = s.get("blocks"), s.get("headers"), s.get("progress")
            vals = [f"{blocks:,}" if blocks is not None else "–",
                    str(s["btc_peers"]) if "btc_peers" in s else "–",
                    f"{prog * 100:.1f}%" if prog is not None else "–"]
            caps = ["blocks" if not headers or blocks == headers else f"of {headers:,} blocks",
                    "peers", "verified" if prog is None or prog < 0.9999 else "synced"]
            rev = core.btc_installed_rev()
            self.meta.setText(f"Build {rev[:8]} of the testnet5 branch" if rev != "?" else "Not installed yet")
        elif self.unit == core.PEER_UNIT:
            n, last = s.get("peer_records"), s.get("peer_last")
            nxt = (datetime.datetime.now() + datetime.timedelta(hours=1)).strftime("%H:00")
            vals = [f"{n:,}" if n is not None else "–",
                    time.strftime("%H:%M", time.localtime(last)) if last else "–",
                    nxt if self.active else "–"]
            caps = ["records saved", "last saved", "next save"]
            self.meta.setText("Saves to peer_logs.db once an hour while P2Poolv2 runs")
        else:
            tip = s.get("tip")
            vals = [f"{tip:,}" if tip is not None else "–", str(s["p2p_peers"]) if "p2p_peers" in s else "–",
                    self.app.versions.get("p2p_cur", "–")]
            caps = ["share height", "peers", "version"]
            self.meta.setText(f"Miners connect to {self.app.stratum_url()}")
        for i, (n, c, val, cap) in enumerate(zip(self.nums, self.caps, vals, caps)):
            if i == 0 and n.text() not in ("–", val) and val != "–":
                flash(n)
            n.setText(val)
            c.setText(cap)


class Window(QWidget):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowFlag(Qt.FramelessWindowHint)
        self.setWindowTitle("p2poolv2ctl")
        self.setFocusPolicy(Qt.ClickFocus)
        self.setFixedSize(880, 600)
        self.blurred = False

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 18)
        root.setSpacing(14)

        head = QHBoxLayout()
        head.setSpacing(14)
        self.mark = Mark()
        head.addWidget(self.mark)
        titles = QVBoxLayout()
        titles.setSpacing(1)
        titles.addWidget(label("p2poolv2ctl", "title"))
        self.sub = Subtitle("Checking your nodes…")
        self.sub.setObjectName("sub")
        titles.addWidget(self.sub)
        head.addLayout(titles)
        head.addStretch()
        self.stack = QStackedWidget()
        group = QButtonGroup(self)
        for i, name in enumerate(("Overview", "Configuration", "Logs", "Tools", "Settings")):
            t = button(name, lambda _=False, i=i: self.show_page(i), "nav")
            t.setCheckable(True)
            group.addButton(t, i)
            head.addWidget(t)
        group.button(0).setChecked(True)
        self.tabs = group
        self.pill = Pill(self)
        self.pill.lower()
        self.pill_anim = QPropertyAnimation(self.pill, b"geometry", duration=ms(320), easingCurve=EASE)
        root.addLayout(head)
        root.addWidget(self.stack, 1)

        # overview
        ov = QWidget()
        o = QVBoxLayout(ov)
        o.setContentsMargins(0, 4, 0, 0)
        o.setSpacing(0)
        self.panels = {u: ServicePanel(u, app) for u in core.UNITS}
        self.setup_box = self.build_setup_box(app)
        o.addWidget(self.setup_box)
        self.nodes = QWidget()  # hidden while the first-run setup is still needed
        nv = QVBoxLayout(self.nodes)
        nv.setContentsMargins(0, 0, 0, 0)
        nv.setSpacing(0)
        o.addWidget(self.nodes)
        nv.addWidget(rule())
        nv.addWidget(self.panels["bitcoind"])
        nv.addWidget(rule())
        nv.addWidget(self.panels["p2poolv2"])
        nv.addWidget(rule())
        self.panels[core.PEER_UNIT] = ServicePanel(core.PEER_UNIT, app)
        self.peer_section = QWidget()
        ps = QVBoxLayout(self.peer_section)
        ps.setContentsMargins(0, 0, 0, 0)
        ps.setSpacing(0)
        ps.addWidget(self.panels[core.PEER_UNIT])
        ps.addWidget(rule())
        self.peer_section.hide()  # shown while peer data collection is on
        nv.addWidget(self.peer_section)
        o.addStretch()
        foot = QHBoxLayout()
        foot.addStretch()
        self.checked = label("", "meta")
        foot.addWidget(self.checked)
        foot.addSpacing(10)
        self.check_btn = button("Check for updates", app.check_versions)
        foot.addWidget(self.check_btn)
        o.addLayout(foot)
        self.stack.addWidget(ov)

        # configuration
        cf = QWidget()
        c = QVBoxLayout(cf)
        c.setContentsMargins(0, 4, 0, 0)
        c.setSpacing(10)
        crow = QHBoxLayout()
        self.cfg_group = QButtonGroup(self)
        for i, u in enumerate(("p2poolv2", "bitcoind")):
            t = button(NAMES[u], lambda _=False, u=u: self.load_config(u), "tab")
            t.setCheckable(True)
            self.cfg_group.addButton(t, i)
            crow.addWidget(t)
        crow.addStretch()
        self.cfg_path = label("", "mono")
        self.cfg_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        crow.addWidget(self.cfg_path)
        c.addLayout(crow)
        self.editor = QPlainTextEdit()
        self.editor.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.editor.setTabStopDistance(28)
        self.hl = ConfigHighlighter(self.editor.document())
        c.addWidget(self.editor, 1)
        cbot = QHBoxLayout()
        self.cfg_msg = label("", "meta")
        self.cfg_msg.setWordWrap(True)
        cbot.addWidget(self.cfg_msg, 1)
        self.revert = button("Revert", lambda: self.load_config(self.cfg_unit, force=True))
        self.save = button("Save", lambda: self.save_config(False))
        self.save_restart = button("Save and restart", lambda: self.save_config(True), "primary")
        for w in (self.revert, self.save, self.save_restart):
            cbot.addWidget(w)
        c.addLayout(cbot)
        self.editor.document().modificationChanged.connect(self.on_modified)
        self.stack.addWidget(cf)
        self.cfg_unit = None
        self.cfg_group.button(0).setChecked(True)
        self.load_config("p2poolv2", force=True)

        # logs
        lg = QWidget()
        l = QVBoxLayout(lg)
        l.setContentsMargins(0, 4, 0, 0)
        l.setSpacing(10)
        lrow = QHBoxLayout()
        self.log_group = QButtonGroup(self)
        for i, (key, name) in enumerate(zip(LOG_KEYS, ("P2Poolv2", "Bitcoin Core", "Peer data", "Install output"))):
            t = button(name, lambda _=False, k=key: self.show_log(k), "tab")
            t.setCheckable(True)
            self.log_group.addButton(t, i)
            lrow.addWidget(t)
        self.log_group.button(LOG_KEYS.index(core.PEER_UNIT)).hide()  # shown while peer data collection is on
        lrow.addStretch()
        lrow.addWidget(label("Newest at the bottom", "meta"))
        l.addLayout(lrow)
        self.logview = QPlainTextEdit()
        self.logview.setReadOnly(True)
        self.logview.setMaximumBlockCount(4000)
        self.logview.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        l.addWidget(self.logview, 1)
        self.stack.addWidget(lg)
        self.log_key = "p2poolv2"
        self.log_group.button(0).setChecked(True)

        # tools: a form for each p2poolv2_cli command
        tl = QWidget()
        th = QHBoxLayout(tl)
        th.setContentsMargins(0, 4, 0, 0)
        th.setSpacing(28)
        menu = QWidget()
        menu.setFixedWidth(180)
        mv = QVBoxLayout(menu)
        mv.setContentsMargins(0, 0, 0, 0)
        mv.setSpacing(1)
        self.tool_group = QButtonGroup(self)
        group = None
        for key, (grp, title, *_) in core.CLI_TOOLS.items():
            if grp != group:
                group = grp
                if mv.count():
                    mv.addSpacing(10)
                g = label(grp, "faint")
                g.setContentsMargins(10, 0, 0, 3)
                mv.addWidget(g)
            b = button(title, lambda _=False, k=key: self.show_tool(k), "menuitem")
            b.setCheckable(True)
            b.setProperty("tool", key)
            self.tool_group.addButton(b)
            mv.addWidget(b)
        mv.addStretch()
        th.addWidget(menu)
        tv = self.tool_col = QVBoxLayout()
        tv.setSpacing(10)
        self.tool_title = label("", "section")
        self.tool_desc = label("", "meta")
        self.tool_desc.setWordWrap(True)
        tv.addWidget(self.tool_title)
        tv.addWidget(self.tool_desc)
        self.tool_form = QWidget()
        tv.addWidget(self.tool_form)
        trow = QHBoxLayout()
        self.tool_cmd = label("", "cmd")
        self.tool_cmd.setTextInteractionFlags(Qt.TextSelectableByMouse)
        trow.addWidget(self.tool_cmd, 1)
        self.tool_copy = button("Copy output", lambda: QApplication.clipboard().setText(self.tool_out.toPlainText()))
        self.tool_run = button("Run", self.run_tool, "primary")
        trow.addWidget(self.tool_copy)
        trow.addWidget(self.tool_run)
        tv.addLayout(trow)
        self.tool_out = QPlainTextEdit()
        self.tool_out.setReadOnly(True)
        self.tool_out.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.tool_out.setPlaceholderText("Output appears here.")
        tv.addWidget(self.tool_out, 1)
        th.addLayout(tv, 1)
        self.stack.addWidget(tl)
        self.tool_key, self.tool_fields, self.tool_outputs, self.tool_running = None, {}, {}, None
        app.bus.tool_done.connect(self.on_tool_done)
        self.show_tool("info")

        # settings
        st = QWidget()
        sv = QVBoxLayout(st)
        sv.setContentsMargins(0, 4, 0, 0)
        sv.setSpacing(0)
        self.boot = QCheckBox()
        self.boot.setAccessibleName("Start both nodes when the computer boots")
        self.boot.setChecked(core.boot_enabled())
        self.boot.toggled.connect(app.set_boot)
        sv.addWidget(rule())
        sv.addWidget(self.setting_row("Start both nodes when the computer boots",
                                      "Bitcoin Core and P2Poolv2 start at boot, even before you log in.", self.boot)[0])
        sv.addWidget(rule())
        self.autostart = QCheckBox()
        self.autostart.setAccessibleName("Show in the tray at login")
        self.autostart.setChecked(core.autostart_enabled())
        self.autostart.toggled.connect(core.set_autostart)
        sv.addWidget(self.setting_row("Show in the tray at login",
                                      "p2poolv2ctl starts in the system tray when you log in, so the nodes are one click away.",
                                      self.autostart)[0])
        sv.addWidget(rule())
        self.peer_toggle = QCheckBox()
        self.peer_toggle.setAccessibleName("Peer data collection")
        self.peer_toggle.toggled.connect(app.set_peer)
        script = core.PEER_SCRIPT or Path("peer_data.py")
        row, col = self.setting_row(
            "Peer data collection",
            f"Runs {script.name} alongside your nodes. Once an hour it saves this node's chain info and "
            f"peer list to peer_logs.db, in the same folder. Nothing is sent anywhere else.", self.peer_toggle)
        self.peer_info = label("", "faint")
        self.peer_info.setWordWrap(True)
        self.peer_info.setFixedWidth(560)
        col.addWidget(self.peer_info)
        self.peer_row = QWidget()  # only offered when paths.toml names a peer data script
        pr = QVBoxLayout(self.peer_row)
        pr.setContentsMargins(0, 0, 0, 0)
        pr.setSpacing(0)
        pr.addWidget(row)
        pr.addWidget(rule())
        sv.addWidget(self.peer_row)
        sv.addStretch()
        self.stack.addWidget(st)

        self.set_setup_mode(core.setup_needed())
        self.setStyleSheet(qss(app.sans, app.mono))
        self.popup = make_popup(self)

    def build_setup_box(self, app):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 18, 0, 0)
        v.setSpacing(10)
        v.addWidget(rule())
        v.addSpacing(8)
        v.addWidget(label("Set up your nodes", "section"))
        d = label("p2poolv2ctl downloads P2Poolv2, builds Bitcoin Core for testnet5 from source, writes both configs "
                  "with fresh passwords, and starts them as services. It takes 10 to 20 minutes and about 3 GB of disk. "
                  "Anything already set up is kept.", "meta")
        d.setWordWrap(True)
        d.setFixedWidth(620)
        drow = QHBoxLayout()  # a wrapped label straight in a column gets squeezed; in a row it keeps its height
        drow.addWidget(d)
        drow.addStretch()
        v.addLayout(drow)
        v.addSpacing(6)
        v.addWidget(label("Payout address", "cap"))
        row = QHBoxLayout()
        row.setSpacing(12)
        self.setup_addr = QLineEdit()
        self.setup_addr.setObjectName("data")
        self.setup_addr.setPlaceholderText("tb1…  the testnet address your mining rewards go to")
        self.setup_addr.setAccessibleName("Payout address")
        self.setup_addr.returnPressed.connect(self.start_setup)
        row.addWidget(self.setup_addr, 1)
        self.setup_btn = button("Set up and start", self.start_setup, "primary")
        row.addWidget(self.setup_btn)
        v.addLayout(row)
        self.setup_msg = label("Progress shows in Logs, under Install output.", "faint")
        self.setup_msg.setWordWrap(True)
        v.addWidget(self.setup_msg)
        return w

    def start_setup(self):
        addr = self.setup_addr.text().strip()
        if not core.TOML.exists() and not re.fullmatch(r"[A-Za-z0-9]{20,100}", addr):
            self.setup_msg.setText("Enter the testnet address your mining rewards should go to (it starts with tb1).")
            return
        self.setup_msg.setText("Progress shows in Logs, under Install output.")
        self.app.run_job("Setting up both nodes", lambda log: core.setup(addr, log))

    def set_setup_mode(self, needed):
        self.setup_box.setVisible(needed)
        self.nodes.setVisible(not needed)
        self.setup_addr.setVisible(not core.TOML.exists())  # an existing config already has an address

    def setting_row(self, title, desc, toggle):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 18, 0, 18)
        h.setSpacing(32)
        col = QVBoxLayout()
        col.setSpacing(5)
        col.addWidget(label(title, "section"))
        d = label(desc, "meta")
        d.setWordWrap(True)
        d.setFixedWidth(560)  # readable line length (~80 characters)
        col.addWidget(d)
        h.addLayout(col)
        h.addStretch(1)
        h.addWidget(toggle, 0, Qt.AlignTop)
        return w, col

    def set_peer_state(self, s, busy):
        found = bool(core.PEER_SCRIPT and core.PEER_SCRIPT.exists())
        on = s.get("peer_enabled", False)
        self.peer_row.setVisible(found or on)
        if not busy:
            self.peer_toggle.blockSignals(True)
            self.peer_toggle.setChecked(on)
            self.peer_toggle.blockSignals(False)
        self.peer_toggle.setEnabled(not busy and (found or on))
        if not found and not on:
            text = ""  # the row is hidden
        elif not on:
            text = "Off."
        else:
            text = {"active": "Running.", "failed": "Stopped after an error. See Logs, then Peer data.",
                    "activating": "Restarting after an error."}.get(s.get(core.PEER_UNIT), "Stopped. It starts with P2Poolv2.")
            if "peer_records" in s:
                n = s["peer_records"]
                text += f" {n:,} record{'' if n == 1 else 's'} saved so far."
        self.peer_info.setText(text)
        tab = self.log_group.button(LOG_KEYS.index(core.PEER_UNIT))
        tab.setVisible(on)
        height = 600 + (self.peer_section.sizeHint().height() if on else 0)
        if self.height() != height:
            self.setFixedSize(880, height)
        reveal(self.peer_section, on)
        if not on and self.log_key == core.PEER_UNIT:
            self.log_key = "p2poolv2"
            if self.stack.currentIndex() == 2:
                self.show_log("p2poolv2")

    # glass
    RADIUS = 14

    def shape(self):
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), self.RADIUS, self.RADIUS)
        return path

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        path = self.shape()
        p.fillPath(path, GLASS if self.blurred else GLASS_NO_BLUR)
        p.setPen(QColor(255, 255, 255, 30))  # hairline edge
        p.drawPath(path)
        p.end()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.isVisible():
            self.blurred = enable_blur(self, QRegion(self.shape().toFillPolygon().toPolygon()))

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, self._blur)  # the Wayland surface must exist first
        QTimer.singleShot(0, lambda: self.move_pill(False))
        QTimer.singleShot(0, lambda: rise_in(self.stack))

    def _blur(self):
        self.blurred = enable_blur(self, QRegion(self.shape().toFillPolygon().toPolygon()))
        self.update()
        self.setFocus()  # don't start with a focus ring on the first tab

    # popup: close on Escape, or when focus goes to another app
    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(e)

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.ActivationChange and self.isVisible() and not self.isActiveWindow():
            QTimer.singleShot(0, self._dismiss_if_elsewhere)

    def _dismiss_if_elsewhere(self):
        # focus went to our own dialog (install confirm, unsaved changes): stay open
        if QApplication.activeModalWidget() or QApplication.activeWindow() or not self.isVisible():
            return
        self.app.dismissed_at = time.monotonic()
        self.close()

    def closeEvent(self, e):
        e.ignore()
        self.hide()
        self.app.stop_follow()

    # pages
    def move_pill(self, animate):
        r = self.tabs.checkedButton().geometry()
        if animate and ANIM and self.pill.geometry().isValid() and self.pill.width() > 0:
            self.pill_anim.stop()
            self.pill_anim.setStartValue(self.pill.geometry())
            self.pill_anim.setEndValue(r)
            self.pill_anim.start()
        else:
            self.pill.setGeometry(r)

    def show_page(self, i):
        changed = i != self.stack.currentIndex()
        self.stack.setCurrentIndex(i)
        self.tabs.button(i).setChecked(True)
        self.move_pill(True)
        if changed:
            rise_in(self.stack.widget(i))
        if i == 2:
            self.show_log(self.log_key)
        else:
            self.app.stop_follow()

    def show_log(self, key):
        self.log_key = key
        self.log_group.button(LOG_KEYS.index(key)).setChecked(True)
        self.logview.clear()
        if key == "job":
            self.app.stop_follow()
            if not self.app.job_lines:
                self.logview.appendHtml('<span style="color:rgba(255,255,255,0.45)">'
                                        'Nothing has been installed or restarted from this window yet.</span>')
            for line in self.app.job_lines:
                self.logview.appendHtml(log_html(line))
        else:
            self.app.follow(key)

    def append_log(self, line):
        sb = self.logview.verticalScrollBar()
        at_end = sb.value() >= sb.maximum() - 4
        self.logview.appendHtml(log_html(line))
        if at_end:
            sb.setValue(sb.maximum())

    # tools
    def show_tool(self, key):
        if key == self.tool_key:
            return
        self.tool_key = key
        _, title, desc, _, fields = core.CLI_TOOLS[key]
        for b in self.tool_group.buttons():
            b.setChecked(b.property("tool") == key)
        self.tool_title.setText(title)
        self.tool_desc.setText(desc)
        self.tool_run.setText(core.CLI_VERB.get(key, "Run"))
        self.show_tool_output()
        # rebuild the form: inputs on one row, switches on the next
        old, self.tool_form = self.tool_form, QWidget()
        self.tool_col.replaceWidget(old, self.tool_form)
        old.hide()  # deleteLater waits for the event loop; don't paint both forms meanwhile
        old.deleteLater()
        fv = QVBoxLayout(self.tool_form)
        fv.setContentsMargins(0, 4, 0, 0)
        fv.setSpacing(10)
        inputs, switches = QHBoxLayout(), QHBoxLayout()
        inputs.setSpacing(14)
        switches.setSpacing(24)
        self.tool_fields = {}
        for k, name, _, kind, default, required in fields:
            if kind == "flag":
                w = QCheckBox(name)
                w.setChecked(default)
                w.toggled.connect(self.update_tool_cmd)
                switches.addWidget(w)
            else:
                if isinstance(kind, tuple):
                    w = QComboBox()
                    w.addItems(kind)
                    w.setCurrentText(default)
                    w.currentTextChanged.connect(self.update_tool_cmd)
                    w.setFixedWidth(150)
                else:
                    w = QLineEdit(default)
                    w.textChanged.connect(self.update_tool_cmd)
                    w.returnPressed.connect(self.run_tool)
                    w.setPlaceholderText("required" if required else "optional")
                    if kind == "int":
                        w.setFixedWidth(120)
                    if k == "password":
                        w.setEchoMode(QLineEdit.Password)
                    elif k != "user":
                        w.setObjectName("data")  # heights, hashes, ids, IPs: mono like other real data
                col = QVBoxLayout()
                col.setSpacing(5)
                col.addWidget(label(name, "cap"))
                col.addWidget(w)
                inputs.addLayout(col, 0 if kind == "int" or isinstance(kind, tuple) else 1)
            w.setAccessibleName(name)
            self.tool_fields[k] = w
        inputs.addStretch()
        switches.addStretch()
        if inputs.count() > 1:
            fv.addLayout(inputs)
        if switches.count() > 1:
            fv.addLayout(switches)
        self.tool_form.setVisible(bool(fields))
        self.update_tool_cmd()

    def tool_values(self):
        return {k: w.isChecked() if isinstance(w, QCheckBox) else w.currentText() if isinstance(w, QComboBox)
                else w.text() for k, w in self.tool_fields.items()}

    def update_tool_cmd(self, *_):
        vals = self.tool_values()
        if vals.get("password") not in (None, "", "-"):
            vals["password"] = "***"  # the label is always on screen
        try:
            args = core.cli_argv(self.tool_key, vals)
            self.tool_cmd.setText("p2poolv2_cli " + " ".join(a if a == "***" else shlex.quote(a) for a in args))
        except ValueError as e:
            self.tool_cmd.setText(str(e))

    def run_tool(self):
        if self.tool_running:
            return
        key = self.tool_key
        if key in ("block", "unblock") and self.app.busy:
            self.tool_outputs[key] = (False, f"Wait until “{self.app.job_title}” finishes: the node may be restarting.")
            return self.show_tool_output()
        try:
            args = core.cli_argv(key, self.tool_values())
        except ValueError as e:
            self.tool_outputs[key] = (False, str(e))
            return self.show_tool_output()
        self.tool_running = key
        self.tool_outputs.pop(key, None)
        self.tool_run.setEnabled(False)
        self.show_tool_output()

        def work():
            try:
                ok, text = core.run_cli(args)
            except Exception as e:  # missing binary, timeout
                ok, text = False, str(e)
            self.app.bus.tool_done.emit(key, ok, text)
        threading.Thread(target=work, daemon=True).start()

    def on_tool_done(self, key, ok, text):
        self.tool_running = None
        self.tool_run.setEnabled(True)
        self.tool_outputs[key] = (ok, text)  # kept per tool, so switching away doesn't lose a result
        self.show_tool_output()

    def show_tool_output(self):
        self.tool_out.clear()
        if self.tool_running == self.tool_key:
            return self.tool_out.setPlainText("Running…")
        ok, text = self.tool_outputs.get(self.tool_key, (True, ""))
        if not ok:
            self.tool_out.appendHtml(f'<span style="color:{RED}">Failed. The message below says why.</span><br>')
        self.tool_out.appendPlainText(text)
        self.tool_out.verticalScrollBar().setValue(0)

    # config
    def load_config(self, unit, force=False):
        if not force and unit == self.cfg_unit:
            return
        if not force and self.editor.document().isModified():
            if QMessageBox.question(self, "Unsaved changes",
                                    f"Discard your changes to the {NAMES[self.cfg_unit]} config?") != QMessageBox.Yes:
                self.cfg_group.button(("p2poolv2", "bitcoind").index(self.cfg_unit)).setChecked(True)
                return
        self.cfg_unit = unit
        path = core.CONFIGS[unit]
        self.cfg_group.button(("p2poolv2", "bitcoind").index(unit)).setChecked(True)
        self.cfg_path.setText(path.name)
        self.cfg_path.setToolTip(str(path))
        self.editor.setPlainText(path.read_text() if path.exists() else "")
        self.editor.document().setModified(False)
        self.cfg_msg.setStyleSheet("")
        self.cfg_msg.setText(f"Changes take effect after {NAMES[unit]} restarts."
                             + (" Restarting Bitcoin Core also restarts P2Poolv2." if unit == "bitcoind" else ""))
        self.on_modified(False)

    def on_modified(self, dirty):
        self.revert.setEnabled(dirty)
        self.save.setEnabled(dirty)
        self.save_restart.setEnabled(dirty and not self.app.busy)

    def save_config(self, restart):
        unit = self.cfg_unit
        try:
            core.save_config(unit, self.editor.toPlainText())
        except (ValueError, OSError) as e:
            self.cfg_msg.setStyleSheet(f"color: {RED}")
            self.cfg_msg.setText(str(e))
            return
        self.editor.document().setModified(False)
        self.cfg_msg.setStyleSheet("")
        if restart:
            self.cfg_msg.setText(f"Saved. Restarting {NAMES[unit]}…")
            self.app.run_job(f"Restarting {NAMES[unit]}", lambda log: core.systemctl("restart", unit, log=log))
        else:
            self.cfg_msg.setText(f"Saved. The previous version is in {core.CONFIGS[unit].name}.bak. "
                                 f"Restart {NAMES[unit]} to apply it.")


class App:
    def __init__(self, qapp, hidden):
        self.qapp = qapp
        fams = [QFontDatabase.applicationFontFamilies(QFontDatabase.addApplicationFont(str(ASSETS / f)))
                for f in ("InterVariable.ttf", "JetBrainsMono.ttf")]
        self.sans = fams[0][0] if fams[0] else "sans-serif"
        self.mono = fams[1][0] if fams[1] else "monospace"
        self.bus = Bus()
        self.busy, self.job_title = False, ""
        self.status, self.versions, self.job_lines = {}, {}, []
        self.sub_hold = 0.0
        self.follow_gen, self.follow_proc = 0, None
        self.pulse_t = 0.0
        self.dismissed_at = 0.0

        self.win = Window(self)
        self.tray = QSystemTrayIcon(mark_icon((False, False)))
        self.tray.setToolTip("p2poolv2ctl")
        menu = QMenu()
        self.m_btc = menu.addAction("Bitcoin Core")
        self.m_p2p = menu.addAction("P2Poolv2")
        self.m_btc.setEnabled(False)
        self.m_p2p.setEnabled(False)
        menu.addSeparator()
        for text, fn in (("Open p2poolv2ctl", self.show_window),
                         ("Start both nodes", lambda: self.run_job("Starting both nodes",
                                                                   lambda log: core.systemctl("start", "p2poolv2", log=log))),
                         ("Stop both nodes", lambda: self.run_job("Stopping both nodes",
                                                                  lambda log: core.systemctl("stop", "p2poolv2", "bitcoind", log=log)))):
            a = QAction(text, menu)
            a.triggered.connect(fn)
            menu.addAction(a)
        self.m_jobs = menu.actions()[-2:]  # Start/Stop both: greyed out while a job runs
        menu.addSeparator()
        q = QAction("Quit p2poolv2ctl", menu)
        q.triggered.connect(qapp.quit)
        menu.addAction(q)
        self.menu = menu
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda r: self.toggle_window() if r == QSystemTrayIcon.Trigger else None)

        self.bus.status.connect(self.on_status)
        self.bus.versions.connect(self.on_versions)
        self.bus.job_log.connect(self.on_job_log)
        self.bus.job_done.connect(self.on_job_done)
        self.bus.boot_done.connect(self.on_boot_done)
        self.bus.follow_line.connect(lambda gen, line: gen == self.follow_gen and self.win.append_log(line))

        self.poll_lock = threading.Lock()
        self.t_poll = QTimer(interval=5000, timeout=self.poll)
        self.t_ver = QTimer(interval=30 * 60 * 1000, timeout=self.check_versions)  # GitHub: 60 anonymous calls/hour
        self.t_pulse = QTimer(interval=40, timeout=self.pulse)
        self.t_poll.start()
        self.t_ver.start()
        self.tray.show()
        self.poll()
        self.check_versions()
        if not hidden:
            self.show_window()

    # window
    def show_window(self):
        self.win.show()
        self.win.raise_()
        self.win.activateWindow()
        if self.win.stack.currentIndex() == 2:
            self.win.show_log(self.win.log_key)

    def toggle_window(self):
        if self.win.isVisible():
            self.win.close()
        elif time.monotonic() - self.dismissed_at > 0.4:  # this click is what just dismissed it
            self.show_window()

    def open_dashboard(self):
        webbrowser.open(core.api_url(core.TOML.read_text()) + "/dashboard")

    def stratum_url(self):
        try:
            st = tomllib.loads(core.TOML.read_text()).get("stratum", {})
        except Exception:
            st = {}
        host, port = st.get("hostname", "0.0.0.0"), st.get("port", 3333)
        if host in ("0.0.0.0", "::", ""):
            host = lan_ip()
        return f"stratum+tcp://{host}:{port}"

    def set_boot(self, on):
        self.win.boot.setEnabled(False)

        def work():  # systemctl can be slow; keep it off the UI thread
            err = ""
            try:
                core.set_boot(on, log=lambda _line: None)
            except Exception as e:
                err = str(e)
            self.bus.boot_done.emit(err, core.boot_enabled())
        threading.Thread(target=work, daemon=True).start()

    def on_boot_done(self, err, enabled):
        if err:
            QMessageBox.warning(self.win, "Start at boot", f"Could not change it: {err}")
        self.win.boot.blockSignals(True)
        self.win.boot.setChecked(enabled)
        self.win.boot.blockSignals(False)
        self.win.boot.setEnabled(True)

    def set_peer(self, on):
        self.run_job(f"Turning {'on' if on else 'off'} peer data collection",
                     lambda log: core.set_peer_data(on, log))

    # status
    def poll(self):
        if self.poll_lock.acquire(blocking=False):
            def work():
                try:
                    self.bus.status.emit(core.status())
                finally:
                    self.poll_lock.release()
            threading.Thread(target=work, daemon=True).start()

    def lit(self):
        return tuple(self.status.get(u) == "active" for u in core.UNITS)

    def on_status(self, s):
        self.status = s
        for a in self.m_jobs:
            a.setEnabled(not self.busy)
        for p in self.win.panels.values():
            p.set_state(s, self.busy)
        self.win.set_peer_state(s, self.busy)
        lit = self.lit()
        self.win.mark.lit = lit
        self.win.mark.update()
        self.tray.setIcon(mark_icon(lit))
        setup = core.setup_needed()
        self.win.set_setup_mode(setup)
        self.win.setup_btn.setEnabled(not self.busy)
        if setup and not self.busy and time.monotonic() >= self.sub_hold:
            self.win.sub.setText("Not set up yet")
        elif not self.busy and time.monotonic() >= self.sub_hold:
            # all good says nothing: the subtitle only speaks up when something is off
            self.win.sub.setText({(True, True): "",
                                  (True, False): "Bitcoin Core is running. P2Poolv2 is stopped.",
                                  (False, True): "P2Poolv2 is running without Bitcoin Core",
                                  (False, False): "Both nodes are stopped"}[lit])
        btc = "Running" if lit[0] else "Stopped"
        p2p = "Running" if lit[1] else "Stopped"
        if "blocks" in s:
            btc += f", block {s['blocks']:,}"
        if s.get("tip") is not None:
            p2p += f", share {s['tip']:,}"
        self.m_btc.setText(f"Bitcoin Core: {btc}")
        self.m_p2p.setText(f"P2Poolv2: {p2p}")
        self.tray.setToolTip(f"Bitcoin Core: {btc}\nP2Poolv2: {p2p}")

    # updates
    def check_versions(self):
        self.win.check_btn.setEnabled(False)

        def work():
            v = {"p2p_cur": core.p2pool_installed(), "btc_cur": core.btc_installed_rev()}
            try:
                v["release"] = core.p2pool_latest()
            except Exception as e:
                v["p2p_err"] = str(e)
            try:
                v["btc_rem"] = core.btc_remote_rev()
            except Exception as e:
                v["btc_err"] = str(e)
            self.bus.versions.emit(v)
        threading.Thread(target=work, daemon=True).start()

    def updates(self):
        v, out = self.versions, {}
        rel = v.get("release")
        try:
            if rel and v["p2p_cur"] != "?" and core.ver_tuple(rel["tag_name"]) > core.ver_tuple(v["p2p_cur"]):
                out["p2poolv2"] = rel["tag_name"]
        except ValueError:
            pass
        if v.get("btc_rem") and v.get("btc_cur") != v["btc_rem"]:
            out["bitcoind"] = v["btc_rem"]
        return out

    def on_versions(self, v):
        had = set(self.updates())
        self.versions = v
        self.win.check_btn.setEnabled(True)
        failed = [n for k, n in (("p2p_err", "P2Poolv2"), ("btc_err", "Bitcoin Core")) if k in v]
        self.win.checked.setText(f"Couldn't reach the update server for {' and '.join(failed)}" if failed
                                 else f"Checked for updates at {time.strftime('%H:%M')}")
        ups = self.updates()
        self.render_banners()
        self.on_status(self.status) if self.status else None
        new = set(ups) - had
        if new:
            self.tray.showMessage("Update available",
                                  " and ".join(NAMES[u] for u in new) + " can be updated. Open p2poolv2ctl to install.",
                                  mark_icon(self.lit()), 8000)

    def render_banners(self):
        ups = self.updates()
        for unit, p in self.win.panels.items():
            installing = self.busy and self.job_title.startswith(f"Installing {NAMES[unit]}")
            p.progress.setVisible(installing)
            p.install.setVisible(not installing)
            if installing:
                p.banner_text.setText(f"{self.job_title}…" + (" Building takes 10 to 20 minutes." if unit == "bitcoind" else ""))
                reveal(p.banner, True)
            elif unit in ups:
                if unit == "p2poolv2":
                    p.banner_text.setText(f"P2Poolv2 {ups[unit]} is available. You have {self.versions['p2p_cur']}.")
                else:
                    p.banner_text.setText(f"Bitcoin Core build {ups[unit][:8]} is available. You have {self.versions['btc_cur'][:8]}.")
                reveal(p.banner, True)
            else:
                reveal(p.banner, False)

    def install(self, unit):
        if unit == "p2poolv2":
            rel = self.versions["release"]
            notes = rel.get("body") or ""  # GitHub sends null for an empty description
            warn = ("\n\nThese release notes mention a reset. Read them before installing."
                    if re.search(r"\breset\b", notes, re.I) else "")
            box = QMessageBox(QMessageBox.Question, "Install P2Poolv2 update",
                              f"Install P2Poolv2 {rel['tag_name']}? P2Poolv2 restarts, and the current version is kept "
                              f"so it can be put back automatically if the new one fails to start.{warn}",
                              QMessageBox.Cancel, self.win)
            box.setDetailedText(notes)
            ok = box.addButton("Install update", QMessageBox.AcceptRole)
            box.exec()
            if box.clickedButton() is ok:
                self.run_job(f"Installing P2Poolv2 {rel['tag_name']}", lambda log: core.update_p2pool(rel, log))
        else:
            box = QMessageBox(QMessageBox.Question, "Install Bitcoin Core update",
                              "Build the newest testnet5 Bitcoin Core from source and install it? "
                              "Your nodes keep running during the build and restart once at the end.",
                              QMessageBox.Cancel, self.win)
            ok = box.addButton("Install update", QMessageBox.AcceptRole)
            box.exec()
            if box.clickedButton() is ok:
                self.run_job("Installing Bitcoin Core", core.update_bitcoind)

    # jobs
    def run_job(self, title, fn):
        if self.busy:
            return
        self.busy, self.job_title = True, title
        self.job_lines = []
        self.win.sub.setText(f"{title}…")
        self.t_pulse.start()
        self.render_banners()
        self.on_status(self.status) if self.status else None
        self.win.on_modified(self.win.editor.document().isModified())
        if self.win.stack.currentIndex() == 2 and self.win.log_key == "job":
            self.win.show_log("job")

        def work():
            try:
                fn(self.bus.job_log.emit)
                self.bus.job_done.emit(title, True)
            except Exception as e:
                self.bus.job_log.emit(f"ERROR {e}")
                self.bus.job_done.emit(f"{title} failed: {e}", False)
        threading.Thread(target=work, daemon=True).start()

    def on_job_log(self, line):
        self.job_lines.append(line)
        del self.job_lines[:-4000]
        if self.win.stack.currentIndex() == 2 and self.win.log_key == "job":
            self.win.append_log(line)

    def on_job_done(self, msg, ok):
        was = self.job_title
        self.busy, self.job_title = False, ""
        self.t_pulse.stop()
        self.win.mark.alpha = 1.0
        self.win.sub.setText(msg if not ok else f"{msg}: done")
        self.sub_hold = time.monotonic() + 6  # keep the result readable past the poll that follows
        self.win.on_modified(self.win.editor.document().isModified())
        if not self.win.isVisible() or not ok:
            self.tray.showMessage("p2poolv2ctl", msg if not ok else f"{msg}: done", mark_icon(self.lit()), 6000)
        self.poll()
        if was.startswith(("Installing", "Setting up")):
            self.check_versions()
        else:
            self.render_banners()

    def pulse(self):
        self.pulse_t += 0.04
        self.win.mark.alpha = 0.45 + 0.55 * (0.5 + 0.5 * math.cos(self.pulse_t * 5.2))
        self.win.mark.update()

    # journal
    def follow(self, unit):
        self.stop_follow()
        self.follow_gen += 1
        gen = self.follow_gen
        p = subprocess.Popen(["journalctl", "--user", "-fu", unit, "-n", "400", "-o", "cat"],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        self.follow_proc = p

        def read():
            for line in p.stdout:
                self.bus.follow_line.emit(gen, line.rstrip())
        threading.Thread(target=read, daemon=True).start()

    def stop_follow(self):
        self.follow_gen += 1
        if self.follow_proc:
            self.follow_proc.terminate()
            self.follow_proc = None


def run(hidden=False):
    qapp = QApplication(sys.argv)
    qapp.setApplicationName("p2poolv2ctl")
    qapp.setDesktopFileName(core.APP_ID)  # matches the installed .desktop file, so Wayland finds the icon
    qapp.setWindowIcon(QIcon(str(ASSETS / "mark.svg")))
    qapp.setQuitOnLastWindowClosed(False)

    name = f"p2poolv2ctl-{os.getuid()}"
    sock = QLocalSocket()
    sock.connectToServer(name)
    if sock.waitForConnected(300):  # already running: bring that window up instead
        sock.write(b"hidden" if hidden else b"show")
        sock.waitForBytesWritten(300)
        return
    QLocalServer.removeServer(name)
    server = QLocalServer()
    server.listen(name)
    app = App(qapp, hidden)

    def incoming():
        c = server.nextPendingConnection()
        c.waitForReadyRead(300)
        if bytes(c.readAll()) != b"hidden":
            app.show_window()
    server.newConnection.connect(incoming)
    qapp.aboutToQuit.connect(app.stop_follow)
    sys.exit(qapp.exec())
