"""P2Pool Node: frosted-glass window + tray icon. Started by nodectl.py with no arguments."""
import ctypes, html, math, os, re, socket, subprocess, sys, threading, time, tomllib, webbrowser
from pathlib import Path

from PySide6.QtCore import (QAbstractAnimation, QEasingCurve, QEvent, QObject, QParallelAnimationGroup, QPoint,
                            QPointF, QPropertyAnimation, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal)
from PySide6.QtGui import (QAction, QColor, QFontDatabase, QIcon, QPainter, QPainterPath, QPixmap, QRegion,
                           QSyntaxHighlighter, QTextCharFormat, QFont)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel,
                               QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
                               QStackedWidget, QSystemTrayIcon, QVBoxLayout, QWidget)

import nodectl as core

ASSETS = Path(__file__).resolve().parent / "assets"
ORANGE, RED, AMBER = "#F7931A", "#FF6B5B", "#F5C26B"
GREEN, YELLOW = "#4ADE80", "#F5D04C"  # node state dots
GLASS = QColor(20, 17, 15, 178)        # tint over KWin's blur
GLASS_NO_BLUR = QColor(20, 17, 15, 236)
# dot centres of the p2poolv2.org mark (16-unit viewBox). Left pair = Bitcoin Core, right pair = P2Pool.
DOTS = [((4.268, 3.679), 0), ((5.394, 10.343), 0), ((10.695, 5.605), 1), ((11.732, 12.321), 1)]
DOT_R = 1.733
NAMES = {"bitcoind": "Bitcoin Core", "p2poolv2": "P2Pool"}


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


def tinted(icon, size, color="#FFFFFF"):
    pm = icon.pixmap(size, size)
    out = QPixmap(pm.size())
    out.setDevicePixelRatio(pm.devicePixelRatio())
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.drawPixmap(0, 0, pm)
    p.setCompositionMode(QPainter.CompositionMode_SourceIn)
    p.fillRect(out.rect(), QColor(color))
    p.end()
    return QIcon(out)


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
    follow_line = Signal(int, str)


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
    QPushButton#win {{ border: none; background: rgba(255,255,255,0.08); border-radius: 16px; padding: 0; }}
    QPushButton#win:hover {{ background: rgba(255,255,255,0.18); }}
    QPushButton#win:pressed {{ background: rgba(255,255,255,0.2); }}
    QPushButton#win:focus {{ border: 1px solid rgba(255,255,255,0.6); }}
    QPushButton#winclose {{ border: none; background: rgba(255,255,255,0.08); border-radius: 16px; padding: 0; }}
    QPushButton#winclose:hover {{ background: #E5484D; }}
    QPushButton#winclose:pressed {{ background: #C8373C; }}
    QPushButton#winclose:focus {{ border: 1px solid rgba(255,255,255,0.6); }}
    QFrame#banner {{ background: rgba(247,147,26,0.10); border: 1px solid rgba(247,147,26,0.38); border-radius: 10px; }}
    QPlainTextEdit {{ font-family: "{mono}"; font-size: 12px; color: rgba(255,255,255,0.74);
                      background: rgba(0,0,0,0.30); border: 1px solid rgba(255,255,255,0.08); border-radius: 10px;
                      padding: 6px; selection-background-color: rgba(247,147,26,0.45); }}
    QPlainTextEdit:focus {{ border-color: rgba(255,255,255,0.28); }}
    QCheckBox {{ spacing: 9px; }}
    QCheckBox:focus {{ color: #FFFFFF; text-decoration: underline; }}
    QCheckBox::indicator {{ width: 30px; height: 16px; image: url("{ASSETS}/switch-off.svg"); }}
    QCheckBox::indicator:checked {{ image: url("{ASSETS}/switch-on.svg"); }}
    QProgressBar {{ border: none; background: rgba(255,255,255,0.10); border-radius: 2px; max-height: 4px; }}
    QProgressBar::chunk {{ background: {ORANGE}; border-radius: 2px; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: rgba(255,255,255,0.18); border-radius: 3px; min-height: 28px; }}
    QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ height: 0; background: none; }}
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
        top.addWidget(self.dot)
        top.addWidget(self.state)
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
            units = ("p2poolv2", "bitcoind") if self.unit == "bitcoind" else ("p2poolv2",)
            self.app.run_job(f"Stopping {NAMES[self.unit]}", lambda log: core.systemctl("stop", *units, log=log))
        else:
            self.app.run_job(f"Starting {NAMES[self.unit]}", lambda log: core.systemctl("start", self.unit, log=log))

    def set_state(self, s, busy):
        st = s.get(self.unit, "unknown")
        self.active = st == "active"
        text, color = STATE_TEXT.get(st, ("Stopped", RED))
        err = s.get("btc_err" if self.unit == "bitcoind" else "p2p_err")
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
        self.setWindowFlag(Qt.FramelessWindowHint)  # our own title bar, in line with the tabs
        self.setMouseTracking(True)
        self.setWindowTitle("P2Pool Node")
        self.setFocusPolicy(Qt.ClickFocus)
        self.resize(880, 600)
        self.setMinimumSize(760, 600)
        self.blurred = False
        self.told_tray = False

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 18)
        root.setSpacing(14)

        head = QHBoxLayout()
        head.setSpacing(14)
        self.mark = Mark()
        head.addWidget(self.mark)
        titles = QVBoxLayout()
        titles.setSpacing(1)
        titles.addWidget(label("P2Pool Node", "title"))
        self.sub = label("Checking your nodes…", "sub")
        titles.addWidget(self.sub)
        head.addLayout(titles)
        head.addStretch()
        self.stack = QStackedWidget()
        group = QButtonGroup(self)
        for i, name in enumerate(("Overview", "Configuration", "Logs")):
            t = button(name, lambda _=False, i=i: self.show_page(i), "nav")
            t.setCheckable(True)
            group.addButton(t, i)
            head.addWidget(t)
        group.button(0).setChecked(True)
        self.tabs = group
        self.pill = Pill(self)
        self.pill.lower()
        self.pill_anim = QPropertyAnimation(self.pill, b"geometry", duration=ms(320), easingCurve=EASE)
        head.addSpacing(18)
        self.btn_max = None
        for icon, fallback, tip, slot, name in (
                ("window-minimize", "\u2212", "Minimize", self.showMinimized, "win"),
                ("window-maximize", "+", "Maximize", self.toggle_max, "win"),
                ("window-close", "\u2715", "Close to tray", self.close, "winclose")):
            b = button("", slot, name)
            b.setFixedSize(32, 32)
            b.setToolTip(tip)
            ic = QIcon.fromTheme(icon)
            b.setIcon(tinted(ic, 18)) if not ic.isNull() else b.setText(fallback)
            b.setIconSize(QSize(18, 18))
            head.addWidget(b)
            if tip == "Maximize":
                self.btn_max = b
        root.addLayout(head)
        root.addWidget(self.stack, 1)

        # overview
        ov = QWidget()
        o = QVBoxLayout(ov)
        o.setContentsMargins(0, 4, 0, 0)
        o.setSpacing(0)
        self.panels = {u: ServicePanel(u, app) for u in core.UNITS}
        o.addWidget(rule())
        o.addWidget(self.panels["bitcoind"])
        o.addWidget(rule())
        o.addWidget(self.panels["p2poolv2"])
        o.addWidget(rule())
        o.addStretch()
        foot = QHBoxLayout()
        self.boot = QCheckBox("Start both nodes when the computer boots")
        self.boot.setChecked(core.boot_enabled())
        self.boot.toggled.connect(app.set_boot)
        foot.addWidget(self.boot)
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
        for i, (key, name) in enumerate((("p2poolv2", "P2Pool"), ("bitcoind", "Bitcoin Core"), ("job", "Install output"))):
            t = button(name, lambda _=False, k=key: self.show_log(k), "tab")
            t.setCheckable(True)
            self.log_group.addButton(t, i)
            lrow.addWidget(t)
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

        self.setStyleSheet(qss(app.sans, app.mono))

    # glass
    RADIUS, EDGE = 14, 6

    def shape(self):
        path = QPainterPath()
        r = 0 if self.isMaximized() else self.RADIUS
        path.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), r, r)
        return path

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        path = self.shape()
        p.fillPath(path, GLASS if self.blurred else GLASS_NO_BLUR)
        p.setPen(QColor(255, 255, 255, 30))  # hairline edge; frameless windows get no KWin border
        p.drawPath(path)
        p.end()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        QTimer.singleShot(0, lambda: self.move_pill(False))
        if self.isVisible():
            self._blur(focus=False)

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.WindowStateChange and self.btn_max:
            m = self.isMaximized()
            self.btn_max.setIcon(tinted(QIcon.fromTheme("window-restore" if m else "window-maximize"), 18))
            self.btn_max.setToolTip("Restore" if m else "Maximize")
            self.update()

    def toggle_max(self):
        self.showNormal() if self.isMaximized() else self.showMaximized()

    # frameless move/resize: hand both to the compositor (works on Wayland)
    def edges_at(self, pos):
        if self.isMaximized():
            return Qt.Edges()
        e, w, h, d = Qt.Edges(), self.width(), self.height(), self.EDGE
        if pos.x() <= d: e |= Qt.LeftEdge
        if pos.x() >= w - d: e |= Qt.RightEdge
        if pos.y() <= d: e |= Qt.TopEdge
        if pos.y() >= h - d: e |= Qt.BottomEdge
        return e

    def in_title_bar(self, pos):
        return pos.y() <= self.mark.geometry().bottom() + 12

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return super().mousePressEvent(e)
        pos = e.position().toPoint()
        edges = self.edges_at(pos)
        if edges:
            self.windowHandle().startSystemResize(edges)
        elif self.in_title_bar(pos):
            self.windowHandle().startSystemMove()
        else:
            super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton and self.in_title_bar(e.position().toPoint()):
            self.toggle_max()

    def mouseMoveEvent(self, e):
        edges = self.edges_at(e.position().toPoint())
        cursors = {Qt.LeftEdge: Qt.SizeHorCursor, Qt.RightEdge: Qt.SizeHorCursor,
                   Qt.TopEdge: Qt.SizeVerCursor, Qt.BottomEdge: Qt.SizeVerCursor,
                   Qt.LeftEdge | Qt.TopEdge: Qt.SizeFDiagCursor, Qt.RightEdge | Qt.BottomEdge: Qt.SizeFDiagCursor,
                   Qt.RightEdge | Qt.TopEdge: Qt.SizeBDiagCursor, Qt.LeftEdge | Qt.BottomEdge: Qt.SizeBDiagCursor}
        c = cursors.get(edges)
        self.setCursor(c) if c else self.unsetCursor()
        super().mouseMoveEvent(e)

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, self._blur)  # the Wayland surface must exist first
        QTimer.singleShot(0, lambda: self.move_pill(False))

    def _blur(self, focus=True):
        self.blurred = enable_blur(self, QRegion(self.shape().toFillPolygon().toPolygon()))
        self.update()
        if focus:
            self.setFocus()  # don't start with a focus ring on the first tab

    def closeEvent(self, e):
        e.ignore()
        self.hide()
        self.app.stop_follow()
        if not self.told_tray:
            self.told_tray = True
            self.app.tray.showMessage("P2Pool Node", "Still running in the tray. Your nodes keep running too.",
                                      mark_icon((True, True)), 4000)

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
        if changed and ANIM:
            page = self.stack.widget(i)
            eff = QGraphicsOpacityEffect(page)
            page.setGraphicsEffect(eff)
            grp = QParallelAnimationGroup(page)
            fade = QPropertyAnimation(eff, b"opacity", duration=ms(260), easingCurve=EASE, startValue=0.0, endValue=1.0)
            rise = QPropertyAnimation(page, b"pos", duration=ms(320), easingCurve=EASE,
                                      startValue=QPoint(0, 14), endValue=QPoint(0, 0))
            grp.addAnimation(fade)
            grp.addAnimation(rise)
            grp.finished.connect(lambda: page.setGraphicsEffect(None))
            grp.start(QAbstractAnimation.DeleteWhenStopped)
        if i == 2:
            self.show_log(self.log_key)
        else:
            self.app.stop_follow()

    def show_log(self, key):
        self.log_key = key
        self.log_group.button(("p2poolv2", "bitcoind", "job").index(key)).setChecked(True)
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
                             + (" Restarting Bitcoin Core also restarts P2Pool." if unit == "bitcoind" else ""))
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
        self.follow_gen, self.follow_proc = 0, None
        self.pulse_t = 0.0

        self.win = Window(self)
        self.tray = QSystemTrayIcon(mark_icon((False, False)))
        self.tray.setToolTip("P2Pool Node")
        menu = QMenu()
        self.m_btc = menu.addAction("Bitcoin Core")
        self.m_p2p = menu.addAction("P2Pool")
        self.m_btc.setEnabled(False)
        self.m_p2p.setEnabled(False)
        menu.addSeparator()
        for text, fn in (("Open P2Pool Node", self.show_window),
                         ("Start both nodes", lambda: self.run_job("Starting both nodes",
                                                                   lambda log: core.systemctl("start", "p2poolv2", log=log))),
                         ("Stop both nodes", lambda: self.run_job("Stopping both nodes",
                                                                  lambda log: core.systemctl("stop", "p2poolv2", "bitcoind", log=log)))):
            a = QAction(text, menu)
            a.triggered.connect(fn)
            menu.addAction(a)
        menu.addSeparator()
        q = QAction("Quit P2Pool Node", menu)
        q.triggered.connect(qapp.quit)
        menu.addAction(q)
        self.menu = menu
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda r: self.toggle_window() if r == QSystemTrayIcon.Trigger else None)

        self.bus.status.connect(self.on_status)
        self.bus.versions.connect(self.on_versions)
        self.bus.job_log.connect(self.on_job_log)
        self.bus.job_done.connect(self.on_job_done)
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
        self.win.close() if self.win.isVisible() else self.show_window()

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
        try:
            subprocess.run(["systemctl", "--user", "enable" if on else "disable", *core.UNITS],
                           check=True, capture_output=True, timeout=15)
        except Exception as e:
            QMessageBox.warning(self.win, "Start at boot", f"Could not change it: {e}")
        self.win.boot.blockSignals(True)
        self.win.boot.setChecked(core.boot_enabled())
        self.win.boot.blockSignals(False)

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
        for p in self.win.panels.values():
            p.set_state(s, self.busy)
        lit = self.lit()
        self.win.mark.lit = lit
        self.win.mark.update()
        self.tray.setIcon(mark_icon(lit))
        if not self.busy:
            chain = s.get("chain", "testnet5")
            self.win.sub.setText({(True, True): f"Both nodes are running on {chain}",
                                  (True, False): "Bitcoin Core is running. P2Pool is stopped.",
                                  (False, True): "P2Pool is running without Bitcoin Core",
                                  (False, False): "Both nodes are stopped"}[lit])
        btc = "Running" if lit[0] else "Stopped"
        p2p = "Running" if lit[1] else "Stopped"
        if "blocks" in s:
            btc += f", block {s['blocks']:,}"
        if s.get("tip") is not None:
            p2p += f", share {s['tip']:,}"
        self.m_btc.setText(f"Bitcoin Core: {btc}")
        self.m_p2p.setText(f"P2Pool: {p2p}")
        self.tray.setToolTip(f"Bitcoin Core: {btc}\nP2Pool: {p2p}")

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
        failed = [n for k, n in (("p2p_err", "P2Pool"), ("btc_err", "Bitcoin Core")) if k in v]
        self.win.checked.setText(f"Couldn't reach the update server for {' and '.join(failed)}" if failed
                                 else f"Checked for updates at {time.strftime('%H:%M')}")
        ups = self.updates()
        self.render_banners()
        self.on_status(self.status) if self.status else None
        new = set(ups) - had
        if new:
            self.tray.showMessage("Update available",
                                  " and ".join(NAMES[u] for u in new) + " can be updated. Open P2Pool Node to install.",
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
                    p.banner_text.setText(f"P2Pool {ups[unit]} is available. You have {self.versions['p2p_cur']}.")
                else:
                    p.banner_text.setText(f"Bitcoin Core build {ups[unit][:8]} is available. You have {self.versions['btc_cur'][:8]}.")
                reveal(p.banner, True)
            else:
                reveal(p.banner, False)

    def install(self, unit):
        if unit == "p2poolv2":
            rel = self.versions["release"]
            notes = rel.get("body", "")
            warn = ("\n\nThese release notes mention a reset. Read them before installing."
                    if re.search(r"\breset\b", notes, re.I) else "")
            box = QMessageBox(QMessageBox.Question, "Install P2Pool update",
                              f"Install P2Pool {rel['tag_name']}? P2Pool restarts, and the current version is kept "
                              f"so it can be put back automatically if the new one fails to start.{warn}",
                              QMessageBox.Cancel, self.win)
            box.setDetailedText(notes)
            ok = box.addButton("Install update", QMessageBox.AcceptRole)
            box.exec()
            if box.clickedButton() is ok:
                self.run_job(f"Installing P2Pool {rel['tag_name']}", lambda log: core.update_p2pool(rel, log))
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
        self.win.on_modified(self.win.editor.document().isModified())
        if not self.win.isVisible() or not ok:
            self.tray.showMessage("P2Pool Node", msg if not ok else f"{msg}: done", mark_icon(self.lit()), 6000)
        self.poll()
        if was.startswith("Installing"):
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
    qapp.setApplicationName("P2Pool Node")
    qapp.setDesktopFileName("p2pool-node")
    qapp.setWindowIcon(QIcon(str(ASSETS / "mark.svg")))
    qapp.setQuitOnLastWindowClosed(False)

    name = f"p2pool-node-{os.getuid()}"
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
