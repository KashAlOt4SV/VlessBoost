"""Cached Qt screens, bounded workers and native Windows window lifecycle."""
from __future__ import annotations

from collections import deque
from copy import deepcopy
import logging
import re
import queue
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QSize, QMargins, QVariantAnimation, QEasingCurve, QPointF, QPoint, QPropertyAnimation, QParallelAnimationGroup
from PySide6.QtGui import QColor, QBrush, QGradient, QLinearGradient, QPainter, QPen, QPainterPath, QFont, QFontDatabase, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QFrame, QLabel, QPushButton, QVBoxLayout,
    QHBoxLayout, QStackedWidget, QScrollArea, QLineEdit,
    QPlainTextEdit, QFileDialog, QDialog, QDialogButtonBox, QTableWidget,
    QTableWidgetItem, QHeaderView, QAbstractItemView, QSystemTrayIcon, QMenu,
    QToolButton, QSizePolicy, QButtonGroup, QGraphicsOpacityEffect, QGraphicsColorizeEffect,
)

from PySide6.QtCharts import QChart, QChartView, QBarSet, QBarSeries, QValueAxis
import qtawesome as qta

from app import __version__, veil_ota
from app.amneziawg import AmneziaWGManager, find_binary
from app.awg_profile import parse_awg_profile
from app.list_updater import update_all_remote
from app.paths import LOG_PATH
from app.log_utils import redact
from app.presets import CATALOG
from app.settings import load_settings, save_settings
from app.ui.veil_theme import STYLE, BLUE, MUTED

log = logging.getLogger(__name__)


def label(text, kind=None):
    item = QLabel(text)
    if kind:
        item.setProperty("kind", kind)
    if kind == "muted":
        item.setWordWrap(True)
    return item


def button(text, callback, primary=False):
    item = QPushButton(text)
    item.setProperty("primary", primary)
    item.setCursor(Qt.CursorShape.PointingHandCursor)
    item.clicked.connect(callback)
    return item


def box(parent=None, margins=20, gap=12, horizontal=False):
    layout = QHBoxLayout(parent) if horizontal else QVBoxLayout(parent)
    layout.setContentsMargins(margins, margins, margins, margins)
    layout.setSpacing(gap)
    return layout


def card():
    item = QFrame()
    item.setObjectName("card")
    return item


def bolt_icon():
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(BLUE), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    path = QPainterPath(QPointF(35, 8))
    for x, y in [(15, 35), (29, 35), (25, 56), (49, 27), (34, 27), (35, 8)]:
        path.lineTo(x, y)
    painter.drawPath(path)
    painter.end()
    return QIcon(pix)


IMAGES = Path(__file__).resolve().parents[1] / "image"


def nav_icon(kind):
    icon = ("house", "arrows-left-right", "gear", "file-text")[kind]
    return qta.icon("ph." + icon, color="#e1e6ee", color_on="#ffffff")


def service_icon(preset):
    if preset.id == "telegram":
        return qta.icon("ph.paper-plane-tilt-fill", color="#46b3f4")
    brands = {"facebook": "meta", "twitter": "x-twitter", "browsers": "chrome"}
    name = brands.get(preset.id, preset.id)
    color = {"discord": "#8391ff", "steam": "#79c7ff", "github": "#ffffff", "tiktok": "#68ece7",
             "twitter": "#ffffff", "linkedin": "#42aaff", "youtube": "#ff384c"}.get(preset.id, preset.color)
    if name in {"discord", "youtube", "meta", "instagram", "x-twitter", "tiktok", "twitch",
                "spotify", "telegram", "reddit", "steam", "cloudflare", "google", "github",
                "whatsapp", "linkedin", "chrome"}:
        return qta.icon("fa6b." + name, color=color)
    glyph = {"netflix": "film-strip", "openai": "chat-circle-dots", "claude": "asterisk",
             "gemini": "sparkle", "epic": "game-controller", "speedtest": "gauge",
             "custom": "sliders-horizontal"}.get(name, "stack")
    return qta.icon("ph." + glyph, color=color)


class Toggle(QToolButton):
    def __init__(self, checked=False, reduce_motion=False):
        super().__init__()
        self.setCheckable(True)
        self.setFixedSize(48, 34)
        self.setStyleSheet("QToolButton {background: transparent; border: 0} "
                           "QToolButton:focus {border: 1px solid #269eff; border-radius: 6px}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.reduce_motion = reduce_motion
        self.animation = QVariantAnimation(self)
        self.animation.setDuration(190)
        self.animation.setEasingCurve(QEasingCurve.Type.OutBack)
        self.animation.setStartValue(31)
        self.animation.setEndValue(42)
        self.animation.valueChanged.connect(lambda size: self.setIconSize(QSize(size, size)))
        self.setIconSize(QSize(42, 42))
        self.setChecked(checked)
        self._toggle(checked)
        self.toggled.connect(self._toggle)

    def _toggle(self, checked):
        self.setIcon(qta.icon("ph.toggle-right-fill" if checked else "ph.toggle-left-fill",
                              color="#139aff" if checked else "#788391", scale_factor=1.15))
        self.animation.stop()
        self.setIconSize(QSize(42, 42))
        if not self.reduce_motion and self.isVisible() and self.underMouse():
            self.animation.start()


class TitleBar(QWidget):
    """Use Windows system move/resize while keeping the panorama behind the controls."""
    def __init__(self, window):
        super().__init__(window)
        row = box(self, 0, 0, horizontal=True)
        row.addSpacing(23)
        mark = QLabel()
        mark.setPixmap(bolt_icon().pixmap(34, 34))
        row.addWidget(mark)
        name = label(" VEIL")
        name.setStyleSheet("font-family: Montserrat; font-size: 25px; font-weight: 800; color: white")
        row.addWidget(name)
        row.addStretch()
        for glyph, text, action in (("minus", "Свернуть", window.showMinimized),
                                    ("square", "Развернуть", self.maximize),
                                    ("x", "Закрыть", window.close)):
            control = button("", action)
            control.setObjectName("closeWindow" if glyph == "x" else "windowControl")
            control.setAccessibleName(text)
            control.setToolTip(text)
            control.setIcon(qta.icon("ph." + glyph, color="#dce8f9"))
            control.setIconSize(QSize(19, 19))
            control.setFixedSize(49, 44)
            row.addWidget(control)
            if glyph == "square":
                self.max_button = control

    def maximize(self):
        window = self.window()
        window.showNormal() if window.isMaximized() else window.showMaximized()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.window().windowHandle().startSystemMove()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.maximize()


class ResizeHandle(QWidget):
    def __init__(self, parent, edge, cursor):
        super().__init__(parent)
        self.edge = edge
        self.setCursor(cursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.window().windowHandle().startSystemResize(self.edge)


class Dock(QFrame):
    def __init__(self, navigate):
        super().__init__()
        self.setObjectName("dock")
        self.highlight = QFrame(self)
        self.highlight.setObjectName("highlight")
        self.highlight.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.motion = QPropertyAnimation(self.highlight, b"geometry", self)
        self.motion.setDuration(300)
        self.motion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.index = 0
        self.buttons = []
        row = box(self, 8, 6, horizontal=True)
        row.setContentsMargins(14, 8, 14, 8)
        for i, title in enumerate(("Главная", "Маршруты", "Настройки", "Журнал")):
            item = button("  " + title, lambda checked=False, i=i: navigate(i))
            item.setProperty("nav", True)
            item.setCheckable(True)
            item.setIcon(nav_icon(i))
            item.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self.buttons.append(item)
            row.addWidget(item, 1)
        self.buttons[0].setChecked(True)

    def select(self, index, animate):
        self.motion.stop()
        self.index = index
        for i, item in enumerate(self.buttons):
            item.setChecked(i == index)
        rect = self.buttons[index].geometry()
        if animate and self.highlight.geometry() != rect:
            self.motion.setStartValue(self.highlight.geometry())
            self.motion.setEndValue(rect)
            self.motion.start()
        else:
            self.highlight.setGeometry(rect)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.layout().activate()
        self.select(self.index, False)


class Pages(QStackedWidget):
    """Slide the two live pages together, with no screenshots or rebuilt controls."""
    def __init__(self):
        super().__init__()
        self.motion = QParallelAnimationGroup(self)
        self.motion.finished.connect(self.finish)
        self.previous = None

    def finish(self):
        self.motion.stop()
        if self.previous is not None:
            self.previous.hide()
            self.previous.move(0, 0)
            self.previous = None
        if self.currentWidget():
            self.currentWidget().move(0, 0)

    def go(self, index, animate):
        if index == self.currentIndex():
            return
        self.finish()
        old = self.currentWidget()
        distance = self.width() * (1 if index > self.currentIndex() else -1)
        self.setCurrentIndex(index)
        if not animate:
            return
        self.previous = old
        self.motion.clear()
        old.show()
        self.currentWidget().raise_()
        for page, start, end in ((old, 0, -distance), (self.currentWidget(), distance, 0)):
            slide = QPropertyAnimation(page, b"pos")
            slide.setDuration(310)
            slide.setEasingCurve(QEasingCurve.Type.InOutCubic)
            slide.setStartValue(QPoint(start, 0))
            slide.setEndValue(QPoint(end, 0))
            self.motion.addAnimation(slide)
        self.motion.start()

    def resizeEvent(self, event):
        self.finish()
        super().resizeEvent(event)


class Hero(QFrame):
    def __init__(self):
        super().__init__()
        path = (IMAGES / "peaks.png").as_posix()
        self.setStyleSheet('QFrame#connection {border-image: url("' + path + '") 0 0 0 0 stretch stretch;'
                           'border: none}')
        self.setObjectName("connection")
        self.setMinimumHeight(242)
        fade = QFrame(self)
        fade.setObjectName("fade")
        fade.setStyleSheet("QFrame#fade {background:qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 transparent,stop:1 #090e15)}")
        self.fade = fade
        # Native Qt effects illuminate the original texture. Only the background
        # participates, keeping text, controls and their hit targets stationary.
        self.light = QWidget(self)
        self.light.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.peaks = QFrame(self.light)
        self.peaks.setObjectName("connection")
        self.tint = QGraphicsColorizeEffect(self.peaks)
        self.peaks.setGraphicsEffect(self.tint)
        self.mask_effect = QGraphicsOpacityEffect(self.light)
        self.mask_effect.setOpacity(1)
        self.light.setGraphicsEffect(self.mask_effect)
        self.fade.raise_()
        self.light.hide()
        self.indicator = QLabel(self)
        self.connected = self.busy = False
        self.motion = True
        self.success = False
        self.releasing = False
        self.epoch = time.monotonic()
        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self._tick)
        self.set_state(False, False, True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.light.setGeometry(self.rect())
        self.peaks.setGeometry(self.rect())
        self.fade.setGeometry(0, int(self.height()*.75), self.width(), self.height()-int(self.height()*.75))

    def _tick(self):
        elapsed = time.monotonic() - self.epoch
        if self.busy:
            angle = int(elapsed * 30) % 30 * 12
            self.indicator.setPixmap(qta.icon("ph.spinner-gap-bold", color=BLUE,
                                              rotated=angle).pixmap(24, 24))
        if self.releasing:
            t = elapsed / .85
            if t >= 1:
                self.releasing = False
                self._sync()
                return
            center, spread, alpha = 1.12 - 1.2*t, .44, min(1., 5*t, 3*(1-t))
        elif self.success:
            t = elapsed / 1.65
            if t >= 1:
                self.success = False
                self._sync()
                return
            # One broad teal crest, then a soft fade back to the idle blue.
            center = 0.18 + 1.05 * (1 - (1 - t) ** 2)
            spread = 0.55
            alpha = min(1., 6 * t, 3 * (1 - t))
        elif self.busy:
            phase = (elapsed / 2.45) % 1
            center = -.36 + 1.72 * (1 - phase if self.connected else phase)
            spread, alpha = .36, .92
        else:
            return
        gradient = QLinearGradient((center - spread) * self.width(), self.height() * .65,
                                   (center + spread) * self.width(), self.height() * .35)
        for pos, intensity in ((0., 0.), (.25, .23), (.5, 1.), (.75, .23), (1., 0.)):
            gradient.setColorAt(pos, QColor(0, 0, 0, round(255 * alpha * intensity)))
        self.mask_effect.setOpacityMask(QBrush(gradient))

    def set_state(self, connected, busy, motion):
        self.success = bool(connected and not busy and not self.connected and self.busy and motion)
        self.releasing = bool(not connected and not busy and self.connected and self.busy and motion)
        self.connected, self.busy, self.motion = connected, busy, motion
        self.epoch = time.monotonic()
        self.tint.setColor(QColor("#006b56" if self.success else "#004276"))
        self.tint.setStrength(.82)
        if busy:
            self.indicator.setPixmap(qta.icon("ph.spinner-gap-bold", color=BLUE).pixmap(24, 24))
        else:
            self.indicator.setPixmap(qta.icon("ph.circle-fill", color="#5df4c7" if connected else MUTED).pixmap(20, 20))
        self._sync()

    def _sync(self):
        active = self.motion and self.isVisible() and not self.window().isMinimized()
        if not active:
            self.success = self.releasing = False
        playing = active and (self.busy or self.success or self.releasing)
        self.light.setVisible(playing)
        if playing:
            self._tick()
            if self.busy or self.success or self.releasing:
                self.timer.start()
        else:
            self.timer.stop()

    def showEvent(self, event):
        self._sync()
        super().showEvent(event)

    def hideEvent(self, event):
        self.success = self.releasing = False
        self.timer.stop()
        super().hideEvent(event)


class LatencyChart(QStackedWidget):
    """Qt Charts renders a fixed history. Unmeasured slots have no visible bar."""
    capacity = 44

    def __init__(self):
        super().__init__()
        self.samples = deque(maxlen=self.capacity)
        self.setMinimumHeight(54)
        self.empty = label("График появится после первой проверки HTTPS", "muted")
        self.addWidget(self.empty)
        self.plot = QChart()
        self.plot.legend().hide()
        self.plot.setBackgroundVisible(False)
        self.plot.setMargins(QMargins(0, 0, 0, 0))
        self.plot.layout().setContentsMargins(0, 0, 0, 0)
        self.plot.setAnimationDuration(390)
        self.plot.setAnimationEasingCurve(QEasingCurve.Type.OutCubic)
        self.bars = QBarSet("Отклик HTTPS, мс")
        self.bars.append([0.] * self.capacity)
        gradient = QLinearGradient(0, 0, 0, 1)
        gradient.setCoordinateMode(QGradient.CoordinateMode.ObjectBoundingMode)
        gradient.setColorAt(0, QColor("#60b6ff"))
        gradient.setColorAt(1, QColor("#477eaf"))
        self.bars.setBrush(QBrush(gradient))
        self.bars.setPen(QPen(Qt.PenStyle.NoPen))
        series = QBarSeries()
        series.append(self.bars)
        series.setBarWidth(.51)
        self.plot.addSeries(series)
        self.y = QValueAxis()
        self.y.setVisible(False)
        self.plot.addAxis(self.y, Qt.AlignmentFlag.AlignLeft)
        series.attachAxis(self.y)
        view = QChartView(self.plot)
        view.setStyleSheet("background: transparent; border: none")
        view.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.addWidget(view)
        self.setToolTip("Последние 44 проверки HTTPS через туннель, мс. Пропуски означают отсутствие ответа.")

    def reset(self):
        self.samples.clear()
        self.setCurrentIndex(0)
        self.plot.setAnimationOptions(QChart.AnimationOption.NoAnimation)
        for i in range(self.capacity):
            self.bars.replace(i, 0.)

    def add_sample(self, value):
        self.samples.append(value)
        peak = max(v or 0 for v in self.samples)
        self.setCurrentIndex(int(peak > 0))
        animate = self.isVisible() and not self.window().isMinimized() and not self.window().settings.reduce_motion
        self.plot.setAnimationOptions(QChart.AnimationOption.SeriesAnimations if animate else QChart.AnimationOption.NoAnimation)
        self.y.setRange(0, max(1, peak * 1.06))
        for i, sample in enumerate(self.samples):
            if self.bars.at(i) != (sample or 0):
                self.bars.replace(i, float(sample or 0))


class LogBridge(logging.Handler):
    def __init__(self):
        super().__init__()
        self.pending = deque(maxlen=500)
        self.setFormatter(logging.Formatter("%(asctime)s  %(levelname)-7s  %(message)s", "%H:%M:%S"))

    def emit(self, record):
        # A busy router must not flood Qt's unbounded queued-signal event queue.
        self.pending.append((record.levelname, redact(self.format(record))[:2000]))


class VeilWindow(QMainWindow):
    def __init__(self, settings=None, manager=None):
        super().__init__()
        self.settings = settings if settings is not None else load_settings()
        self.manager = manager if manager is not None else AmneziaWGManager()
        self.results = queue.SimpleQueue()
        self.workers = set()
        self.busy = False
        self.connected = False
        self.exiting = False
        self._exit_requested = False
        self._quitting = False
        self.started = None
        self._telemetry_pending = False
        self._last_read = 0.
        self._last_probe = 0.
        self._checking = False
        self._direct_errors = self._tunnel_errors = 0
        self._last_transfer = None
        self._session_id = 0
        self._release = None
        self._ota_cancel = threading.Event()
        self._installing = False
        self.records = deque(maxlen=1000)
        if "Montserrat" not in QFontDatabase.families():
            QFontDatabase.addApplicationFont(str(IMAGES / "Montserrat.ttf"))
        self.setWindowTitle("VEIL · Network Accelerator")
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        screen = self.screen().availableGeometry()
        self.setMinimumSize(820, 580)
        self.resize(min(1260, screen.width()-40), min(840, screen.height()-40))
        self.setWindowIcon(bolt_icon())
        self.setStyleSheet(STYLE)
        self._build()
        self._tray()
        self.bridge = LogBridge()
        logging.getLogger().addHandler(self.bridge)
        self.poll = QTimer(self)
        self.poll.setInterval(50)
        self.poll.timeout.connect(self._drain)
        self.poll.start()
        self.tick = QTimer(self)
        self.tick.setInterval(1000)
        self.tick.timeout.connect(self._tick)
        self.tick.start()
        self._profile_summary()
        QTimer.singleShot(0, self._initial_checks)

    def _build(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = box(central, 0, 0)
        self.stack = Pages()
        root.addWidget(self.stack, 1)
        home = QWidget()
        self._home(box(home, 0, 0))
        self.stack.addWidget(home)
        self.engine_status = label("Проверка ядра", "muted")
        for build_page in (self._routing, self._settings, self._logs):
            page = QWidget()
            body = box(page, 0, 14)
            body.setContentsMargins(45, 8, 45, 12)
            build_page(body)
            scroll = QScrollArea()
            scroll.setViewportMargins(0, 46, 0, 0)
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            self.stack.addWidget(scroll)
        self.notice = label("")
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet("color: #9bc8ff; padding: 7px 40px; background: #111e2b")
        self.notice.hide()
        root.addWidget(self.notice)
        self.dock = Dock(self._navigate)
        self.footer = box(margins=0, gap=0, horizontal=True)
        self.footer.addWidget(self.dock, 0, Qt.AlignmentFlag.AlignCenter)
        root.addLayout(self.footer)
        self.titlebar = TitleBar(self)
        self.titlebar.raise_()
        self.handles = []
        edge, cursor = Qt.Edge, Qt.CursorShape
        for direction, shape in ((edge.LeftEdge, cursor.SizeHorCursor), (edge.RightEdge, cursor.SizeHorCursor),
                                 (edge.TopEdge, cursor.SizeVerCursor), (edge.BottomEdge, cursor.SizeVerCursor),
                                 (edge.TopEdge | edge.LeftEdge, cursor.SizeFDiagCursor),
                                 (edge.BottomEdge | edge.RightEdge, cursor.SizeFDiagCursor),
                                 (edge.TopEdge | edge.RightEdge, cursor.SizeBDiagCursor),
                                 (edge.BottomEdge | edge.LeftEdge, cursor.SizeBDiagCursor)):
            self.handles.append(ResizeHandle(self, direction, shape))
        self._scale = None
        self._fit_window()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "handles"):
            self._fit_window()

    def _fit_window(self):
        w, h = self.width(), self.height()
        self.titlebar.setGeometry(0, 0, w, 46)
        for handle, rect in zip(self.handles, ((0,0,5,h), (w-5,0,5,h), (0,0,w,5), (0,h-5,w,5),
                                               (0,0,9,9), (w-9,h-9,9,9), (w-9,0,9,9), (0,h-9,9,9))):
            handle.setGeometry(*rect)
            handle.setVisible(not self.isMaximized())
            handle.raise_()
        scale = round(max(.65, min(w/1536, h/1024, 1.3)), 2)
        if self._scale == scale:
            return
        self._scale = scale
        def px(n):
            return round(scale*n)
        self.dock.setFixedSize(max(620, px(868)), max(54, px(76)))
        self.footer.setContentsMargins(0, px(48), 0, px(42))
        for button_item in self.dock.buttons:
            button_item.setIconSize(QSize(px(31), px(31)))
            button_item.setStyleSheet(f"font-size: {max(14, px(21))}px")
        self.intro.setContentsMargins(px(67), px(23), px(40), 0)
        self.intro.setSpacing(px(12))
        self.details.setContentsMargins(px(67), 0, px(57), px(37))
        self.details.setSpacing(px(48))
        self.connect_button.setFixedSize(px(272), px(68))
        self.connect_button.setIconSize(QSize(px(32), px(32)))
        self.connect_button.setStyleSheet(f"font-size: {px(24)}px; border-radius: {px(16)}px; font-weight: 600")
        self.server_label.setStyleSheet(f"font-family: Montserrat; font-size: {px(64)}px; font-weight: 750")
        self.server_label.setIconSize(QSize(px(30), px(30)))
        self.server_label.setMaximumWidth(int(w*.68))
        if hasattr(self, "_server_name"):
            self._set_profile_title(self._server_name)
        self.session_label.setStyleSheet(f"font-size: {px(24)}px; color: #a9b9cf")
        self._status_style()
        for heading in self.headings:
            heading.setStyleSheet(f"font-family: Montserrat; font-size: {px(35)}px; font-weight: 700")
        for value in self.metric_values:
            value.setStyleSheet(f"font-family: Montserrat; font-size: {px(38)}px; font-weight: 700")
        for note in self.metric_notes:
            note.setStyleSheet(f"font-size: {px(21)}px; color: #a9b9cf")
        self.edit_routes.setStyleSheet(f"font-size: {px(22)}px")
        for icon, text, check in self.route_rows:
            text.setStyleSheet(f"font-size: {px(25)}px")
            check.setPixmap(qta.icon("ph.check-bold", color="#51f3c7").pixmap(px(26), px(26)))
        self._update_routes()

    def _status_style(self):
        color = "#62f8ce" if self.connected and not self.busy else "#b1d5ff"
        self.connection_title.setStyleSheet(f"font-size: {round(22*self._scale)}px; color: {color}")

    def _home(self, layout):
        self.hero = Hero()
        self.intro = box(self.hero, 0, 10)
        self.intro.addStretch()
        status = box(margins=0, gap=10, horizontal=True)
        status.addWidget(self.hero.indicator)
        self.connection_title = label("Готовы к подключению")
        status.addWidget(self.connection_title, 1)
        self.intro.addLayout(status)
        self.server_label = button("Выбрать профиль ", self._profile_menu)
        self.server_label.setObjectName("profile")
        self.server_label.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.server_label.setIcon(qta.icon("ph.caret-down-bold", color="white"))
        profile = box(margins=0, gap=0, horizontal=True)
        self.server_label.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        profile.addWidget(self.server_label)
        profile.addStretch()
        self.intro.addLayout(profile)
        self.session_label = label("AmneziaWG 3.1   ·   00:00:00")
        self.intro.addWidget(self.session_label)
        self.intro.addSpacing(14)
        self.connect_button = button("  Подключить", self._connect, True)
        self.connect_button.setIcon(qta.icon("ph.power-bold", color="white"))
        self.intro.addWidget(self.connect_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.intro.addStretch()
        layout.addWidget(self.hero, 55)
        self.details = box(margins=0, gap=36, horizontal=True)
        layout.addLayout(self.details, 30)
        graph = box(margins=0, gap=8)
        self.headings = [label("Соединение"), label("Через туннель")]
        graph.addWidget(self.headings[0])
        graph.addSpacing(13)
        metrics = box(margins=0, gap=8, horizontal=True)
        self.metric_values, self.metric_notes = [], []
        for title in ("Отклик HTTPS", "Скорость"):
            inner = box(margins=0, gap=0)
            value = label("—")
            note = label(title)
            inner.addWidget(value)
            inner.addWidget(note)
            self.metric_values.append(value)
            self.metric_notes.append(note)
            metrics.addLayout(inner, 2 if len(self.metric_notes) == 1 else 3)
        graph.addLayout(metrics)
        graph.addSpacing(5)
        self.chart = LatencyChart()
        graph.addWidget(self.chart, 1)
        graph.addSpacing(12)
        self.details.addLayout(graph, 69)
        line = QFrame()
        line.setFixedWidth(1)
        line.setStyleSheet("background: #2e3743")
        self.details.addWidget(line)
        routes = box(margins=0, gap=3)
        heading = box(margins=0, horizontal=True)
        heading.addWidget(self.headings[1])
        heading.addStretch()
        self.edit_routes = button("Изменить ↗", lambda: self._navigate(1))
        self.edit_routes.setObjectName("editRoutes")
        heading.addWidget(self.edit_routes)
        routes.addLayout(heading)
        routes.addSpacing(7)
        self.route_rows = []
        for _ in range(3):
            row = box(margins=0, gap=20, horizontal=True)
            icon, name, check = QLabel(), QLabel(), QLabel()
            name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            row.addWidget(icon)
            row.addWidget(name, 1)
            row.addWidget(check)
            self.route_rows.append((icon, name, check))
            routes.addLayout(row, 1)
        routes.addSpacing(10)
        self.details.addLayout(routes, 62)

    def _routing(self, layout):
        layout.addWidget(label("Маршрутизация", "title"))
        tools = box(margins=0, horizontal=True)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Найти приложение или сервис…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter_routes)
        tools.addWidget(self.search, 1)
        self.list_button = button("Обновить IP-листы", self._update_lists)
        tools.addWidget(self.list_button)
        tools.addWidget(button("+  Приложение", self._add_application, True))
        layout.addLayout(tools)
        self.table = QTableWidget(len(CATALOG), 3)
        self.table.setHorizontalHeaderLabels(["Приложение / сервис", "Правило", "Туннель"])
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.setIconSize(QSize(28, 28))
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(2, 110)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setMinimumHeight(355)
        self.toggles = []
        for row, preset in enumerate(CATALOG):
            self.table.setRowHeight(row, 54)
            self.table.setItem(row, 0, QTableWidgetItem(service_icon(preset), "  " + preset.name))
            description = ("Процесс и домены" if preset.domains else "Процесс") if preset.processes else (
                "Домены" if preset.domains else preset.description)
            detail = QTableWidgetItem(description)
            detail.setForeground(QColor(MUTED))
            detail.setToolTip(preset.description + "  " + ", ".join(preset.processes))
            self.table.setItem(row, 1, detail)
            wrapper = QWidget()
            inner = box(wrapper, 0, horizontal=True)
            toggle = Toggle(self.settings.is_enabled(preset.id), self.settings.reduce_motion)
            toggle.setAccessibleName("Через туннель: " + preset.name)
            toggle.toggled.connect(lambda enabled, pid=preset.id: self._set_route(pid, enabled))
            inner.addWidget(toggle, 0, Qt.AlignmentFlag.AlignCenter)
            self.table.setCellWidget(row, 2, wrapper)
            self.toggles.append(toggle)
        layout.addWidget(self.table, 1)
        custom = card()
        inner = box(custom, 18, 10)
        inner.addWidget(label("Свои правила", "section"))
        self.custom_domains = QLineEdit(", ".join(self.settings.custom_domains))
        self.custom_domains.setPlaceholderText("Домены: example.com, example.org")
        self.custom_processes = QLineEdit(", ".join(self.settings.custom_processes))
        self.custom_processes.setPlaceholderText("Процессы: game.exe, browser.exe")
        fields = box(margins=0, horizontal=True)
        fields.addWidget(self.custom_domains)
        fields.addWidget(self.custom_processes)
        fields.addWidget(button("Сохранить правила", self._save_custom, True))
        inner.addLayout(fields)
        layout.addWidget(custom)
        layout.addWidget(label("Изменения маршрута применяются при следующем подключении. Локальная сеть остаётся напрямую.", "muted"))

    def _settings(self, layout):
        heading = box(margins=0, horizontal=True)
        heading.addWidget(label("Настройки", "title"))
        heading.addStretch()
        heading.addWidget(self.engine_status)
        layout.addLayout(heading)
        profile = card()
        inner = box(profile, 20, 13)
        inner.addWidget(label("Профиль подключения", "section"))
        inner.addWidget(label("AmneziaWG 3.1 · .conf или vpn:// с вложенным AWG-профилем", "muted"))
        row = box(margins=0, horizontal=True)
        self.profile_display = QLineEdit()
        self.profile_display.setReadOnly(True)
        self.profile_display.setPlaceholderText("Профиль ещё не добавлен")
        row.addWidget(self.profile_display, 1)
        row.addWidget(button("Импорт .conf", self._import_file, True))
        row.addWidget(button("Вставить", self._import_text))
        inner.addLayout(row)
        self.profile_info = label("Ключи скрыты. Для нового транспорта нужен профиль AWG 3.1.", "muted")
        self.profile_info.setWordWrap(True)
        inner.addWidget(self.profile_info)
        layout.addWidget(profile)
        behavior = card()
        inner = box(behavior, 20, 8)
        inner.addWidget(label("Поведение приложения", "section"))
        self.preference_toggles = []
        for field, title, note in (
            ("minimize_to_tray", "Сворачивать в системный трей", "При закрытии окна сохранять активное соединение"),
            ("reduce_motion", "Уменьшить анимации", "Мгновенные переключатели и статичный индикатор подключения"),
            ("route_processes", "Маршрутизация по приложениям", "Направлять весь трафик выбранных процессов через AWG"),
            ("route_domains", "Маршрутизация по доменам", "Применять доменные правила выбранных сервисов"),
            ("route_ips", "Маршрутизация по IP-листам", "Использовать загруженные списки IP выбранных сервисов"),
        ):
            row = box(margins=0, gap=15, horizontal=True)
            icon = QLabel()
            glyph = ("desktop", "sparkle", "squares-four", "globe", "stack")[len(self.preference_toggles)]
            icon.setPixmap(qta.icon("ph." + glyph, color="#e1e6ee").pixmap(24, 24))
            row.addWidget(icon)
            texts = box(margins=0, gap=4)
            texts.addWidget(label(title))
            texts.addWidget(label(note, "muted"))
            row.addLayout(texts, 1)
            toggle = Toggle(getattr(self.settings, field), self.settings.reduce_motion)
            toggle.setAccessibleName(title)
            toggle.toggled.connect(lambda value, name=field: self._preference(name, value))
            self.preference_toggles.append(toggle)
            row.addWidget(toggle)
            inner.addSpacing(4)
            inner.addLayout(row)
        layout.addWidget(behavior)
        network = card()
        inner = box(network, 20, 10)
        inner.addWidget(label("Сеть", "section"))
        self.network_info = label("MTU 1280  ·  UDP  ·  DNS выбранного трафика через туннель", "muted")
        inner.addWidget(self.network_info)
        inner.addWidget(label("Рабочие сервисы Microsoft и локальные адреса остаются напрямую.", "muted"))
        layout.addWidget(network)
        updates = box(margins=0, horizontal=True)
        self.update_status = label("VEIL " + __version__, "muted")
        updates.addWidget(self.update_status, 1)
        self.update_button = button("Проверить обновления", self._update_action)
        updates.addWidget(self.update_button)
        layout.addLayout(updates)
        layout.addWidget(label("Настройки сохраняются автоматически. Сетевые изменения — со следующего подключения.", "muted"))
        layout.addStretch()

    def _logs(self, layout):
        layout.addWidget(label("Журнал событий", "title"))
        tools = box(margins=0, horizontal=True)
        self.log_filter = QButtonGroup(self)
        for i, name in enumerate(("Все события", "Информация", "Предупреждения", "Ошибки")):
            choice = button(name, self._render_logs)
            choice.setCheckable(True)
            self.log_filter.addButton(choice)
            choice.setChecked(i == 0)
            tools.addWidget(choice)
        tools.addStretch()
        tools.addWidget(button("Экспорт .log", self._export_logs, True))
        layout.addLayout(tools)
        self.log_view = QTableWidget(0, 3)
        self.log_view.setHorizontalHeaderLabels(["Время", "Уровень", "Событие"])
        self.log_view.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.log_view.verticalHeader().hide()
        self.log_view.verticalHeader().setDefaultSectionSize(42)
        self.log_view.setColumnWidth(0, 115)
        self.log_view.setColumnWidth(1, 202)
        self.log_view.horizontalHeader().setStretchLastSection(True)
        self.log_view.setShowGrid(False)
        self.log_view.setWordWrap(False)
        self.log_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.log_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.log_view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        layout.addWidget(self.log_view, 1)
        self.log_count = label("0 событий  ·  Время локальное  ·  Последние 1000 записей", "muted")
        layout.addWidget(self.log_count)

    def _navigate(self, index):
        animate = self.isVisible() and not self.isMinimized() and not self.settings.reduce_motion
        self.stack.go(index, animate)
        self.dock.select(index, animate)

    def _work(self, work, done, failed=None):
        def run():
            try:
                result = work()
                self.results.put((done, result))
            except Exception as exc:
                log.error("%s", exc)
                self.results.put((failed or self._failure, str(exc)))
            finally:
                self.results.put((self.workers.discard, thread))
        thread = threading.Thread(target=run, name="veil-worker", daemon=True)
        self.workers.add(thread)
        thread.start()

    def _drain(self):
        for _ in range(40):
            try:
                self._record(*self.bridge.pending.popleft())
            except IndexError:
                break
        for _ in range(48):
            try:
                callback, result = self.results.get_nowait()
            except queue.Empty:
                break
            try:
                callback(result)
            except Exception:
                log.exception("UI callback failed")

    def _notify(self, text):
        self.notice.setText(text)
        self.notice.show()

    def _persist(self):
        try:
            save_settings(self.settings)
        except OSError as exc:
            self._notify("Не удалось сохранить настройки: " + str(exc))

    def _update_action(self):
        if not self._release:
            self._check_updates()
            return
        if self.busy or self.connected or self.manager.needs_cleanup:
            self._notify("Перед установкой обновления отключите VEIL.")
            return
        self._installing = True
        self.update_button.setEnabled(False)
        self.connect_button.setEnabled(False)
        self.update_status.setText("Загрузка и проверка сборки…")

        def failed(message):
            self._installing = False
            self.update_button.setEnabled(True)
            self.connect_button.setEnabled(True)
            self.update_status.setText("Установка не выполнена")
            self._notify(message)

        def install(work):
            try:
                veil_ota.launch_install(work)
            except Exception as exc:
                failed(str(exc))
                return
            self._quit()

        self._work(lambda: veil_ota.stage_release(self._release, self._ota_cancel), install, failed)

    def _check_updates(self):
        self.update_button.setEnabled(False)
        self.update_status.setText("Проверка обновлений…")

        def checked(release):
            self._release = release
            self.update_button.setEnabled(True)
            if release:
                self.update_status.setText("Доступна VEIL " + release.version)
                self.update_button.setText("Установить и перезапустить")
                self._notify("Доступна VEIL " + release.version + ". Откройте настройки для установки.")
            else:
                self.update_status.setText("VEIL " + __version__ + " · Обновлений нет")

        def failed(message):
            self.update_button.setEnabled(True)
            self.update_status.setText("Не удалось проверить обновления")
            self.update_status.setToolTip(message)

        self._work(veil_ota.check_release, checked, failed)

    def _initial_checks(self):
        if getattr(sys, "frozen", False):
            self._check_updates()
        def check():
            try:
                find_binary()
                ready = True
            except FileNotFoundError:
                ready = False
            if sys.platform == "win32":
                self.manager.cleanup_stale()
            lines = []
            if LOG_PATH.exists():
                with LOG_PATH.open("rb") as stream:
                    stream.seek(max(0, LOG_PATH.stat().st_size - 64_000))
                    lines = stream.read().decode("utf-8", errors="replace").splitlines()[-150:]
            return ready, lines
        def done(result):
            ready, lines = result
            self.engine_status.setText("●  ЯДРО ГОТОВО" if ready else "○  НУЖЕН RUNTIME")
            for line in lines:
                self._record("ERROR" if "[ERROR]" in line else "WARNING" if "[WARNING]" in line else "INFO", line)
            log.info("VEIL ready; cached native Qt screens initialized")
        self._work(check, done, self._notify)

    def _profile_menu(self):
        menu = QMenu(self.server_label)
        menu.addAction("Импортировать .conf", self._import_file)
        menu.addAction("Вставить профиль", self._import_text)
        menu.addSeparator()
        menu.addAction("Настройки подключения", lambda: self._navigate(2))
        menu.exec(self.server_label.mapToGlobal(QPoint(0, self.server_label.height())))
        menu.deleteLater()

    def _set_profile_title(self, name):
        self._server_name = name
        available = self.server_label.maximumWidth()-self.server_label.iconSize().width()-60
        self.server_label.setText(self.server_label.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, available) + " ")

    def _profile_summary(self):
        if not self.settings.awg_config:
            return
        try:
            profile = parse_awg_profile(self.settings.awg_config)
            self.profile_display.setText(profile.endpoint + "  ·  Ключ скрыт")
            current = self.manager.active_settings if self.connected else None
            if current and current.awg_config:
                profile = parse_awg_profile(current.awg_config)
            name = (current or self.settings).profile_name or profile.host
            self._set_profile_title(name)
            self.server_label.setToolTip(name + " · " + profile.host)
            self.profile_info.setText("Профиль AWG 3.1 проверен  ·  Header Protection  ·  Ключи скрыты")
            self.network_info.setText(f"MTU {profile.interface['mtu']}  ·  UDP  ·  DNS выбранного трафика через туннель")
        except ValueError as exc:
            self.profile_info.setText(str(exc))

    def _import_file(self):
        filename, _ = QFileDialog.getOpenFileName(self, "Импорт AmneziaWG 3.1", "", "AWG (*.conf);;Все файлы (*)")
        if not filename:
            return
        try:
            path = Path(filename)
            if path.stat().st_size > 2_000_000:
                raise ValueError("Профиль слишком большой")
            self._accept_profile(path.read_text(encoding="utf-8-sig"), path.stem)
        except (OSError, ValueError) as exc:
            self._notify(str(exc))

    def _import_text(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Импорт профиля AmneziaWG 3.1")
        dialog.resize(620, 420)
        inner = box(dialog, 22, 12)
        inner.addWidget(label("Вставьте .conf или vpn://", "section"))
        inner.addWidget(label("Профиль содержит приватный ключ. Он не попадёт в журнал.", "muted"))
        editor = QPlainTextEdit()
        editor.setPlaceholderText("[Interface]\nPrivateKey = …\nHeaderProtectionKey = …\n…\n[Peer]\n…")
        inner.addWidget(editor, 1)
        error = label("")
        error.setWordWrap(True)
        error.setStyleSheet("color: #ffadad")
        inner.addWidget(error)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        actions.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить профиль")
        actions.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        def accept():
            try:
                self._accept_profile(editor.toPlainText(), "Мой сервер")
                editor.clear()
                dialog.accept()
            except ValueError as exc:
                error.setText(str(exc))
        actions.accepted.connect(accept)
        actions.rejected.connect(dialog.reject)
        inner.addWidget(actions)
        dialog.exec()
        editor.clear()

    def _accept_profile(self, text, name):
        profile = parse_awg_profile(text)
        self.settings.awg_config = profile.service_config()
        self.settings.profile_name = name
        self._persist()
        self._profile_summary()
        log.info("Imported AWG 3.1 profile; keys hidden")
        self._notify("Профиль сохранён. Можно подключаться." if not self.connected else "Профиль сохранён. Переподключитесь для его применения.")

    def _preference(self, field, value):
        setattr(self.settings, field, value)
        if field == "reduce_motion":
            if value:
                self.stack.finish()
                self.dock.select(self.stack.currentIndex(), False)
                self.chart.plot.setAnimationOptions(QChart.AnimationOption.NoAnimation)
            for toggle in self.toggles + self.preference_toggles:
                toggle.reduce_motion = value
            self.hero.set_state(self.connected, self.busy, not value)
        self._persist()

    def _set_route(self, preset_id, value):
        self.settings.set_enabled(preset_id, value)
        self._persist()
        self._update_routes()
        if self.connected:
            self._notify("Правила сохранены. Переподключитесь, чтобы применить изменения.")

    def _update_routes(self):
        settings = self.manager.active_settings if self.connected else None
        if not settings:
            settings = self.settings
        selected = [p for p in CATALOG if settings.is_enabled(p.id)]
        order = {"discord": 0, "telegram": 1, "youtube": 2}
        selected.sort(key=lambda p: order.get(p.id, 3))
        size = round(40*self._scale)
        for i, (icon, name, check) in enumerate(self.route_rows):
            visible = i < len(selected)
            icon.setVisible(visible)
            check.setVisible(visible)
            if visible:
                item = selected[i]
                icon.setPixmap(service_icon(item).pixmap(size, size))
                name.setText(item.name)
            else:
                name.setText("Выберите сервисы" if i == 0 else "")
        self.edit_routes.setText((f"+{len(selected)-3}   " if len(selected) > 3 else "") + "Изменить ↗")
        self.edit_routes.setToolTip(", ".join(p.name for p in selected))

    def _filter_routes(self, text):
        text = text.casefold()
        for row, preset in enumerate(CATALOG):
            self.table.setRowHidden(row, text not in (preset.name + " " + preset.description + " " + " ".join(preset.processes)).casefold())

    def _save_custom(self):
        import re
        domains = [v.strip().lower().lstrip(".") for v in self.custom_domains.text().split(",") if v.strip()]
        processes = [v.strip() for v in self.custom_processes.text().split(",") if v.strip()]
        if any(not re.fullmatch(r"[a-z0-9][a-z0-9.\-]*\.[a-z]{2,}", value) for value in domains):
            self._notify("Укажите домены без https://, путей и пробелов.")
            return
        if any(not value.lower().endswith(".exe") or "/" in value or "\\" in value for value in processes):
            self._notify("Укажите имена процессов с .exe, без пути к файлу.")
            return
        self.settings.custom_domains = list(dict.fromkeys(domains))
        self.settings.custom_processes = list(dict.fromkeys(processes))
        self.settings.set_enabled("custom", bool(domains or processes))
        for row, preset in enumerate(CATALOG):
            if preset.id == "custom":
                self.toggles[row].setChecked(bool(domains or processes))
        self._persist()
        self._update_routes()
        self._notify("Свои правила сохранены. Применение — при следующем подключении.")

    def _add_application(self):
        filename, _ = QFileDialog.getOpenFileName(self, "Выбрать приложение", "", "Приложение Windows (*.exe)")
        if filename:
            names = [v.strip() for v in self.custom_processes.text().split(",") if v.strip()]
            names.append(Path(filename).name)
            self.custom_processes.setText(", ".join(dict.fromkeys(names)))
            self._save_custom()

    def _update_lists(self):
        self._list_cancel = threading.Event()
        self.list_button.setEnabled(False)
        self.list_button.setText("Обновление…")
        def done(result):
            self.list_button.setEnabled(True)
            self.list_button.setText("Обновить IP-листы")
            failures = [name for name, value in result.items() if "error" in value]
            self._notify("Не удалось обновить: " + ", ".join(failures) if failures else "Списки обновлены. Применение — при следующем подключении.")
        def failed(error):
            done({"списки": {"error": error}})
        self._work(lambda: update_all_remote(cancel_event=self._list_cancel), done, failed)

    def _set_busy(self, value):
        self.busy = value
        self._status_style()
        self.connect_button.setEnabled(not value)
        self.hero.set_state(self.connected, value, not self.settings.reduce_motion)

    def _connect(self):
        if self._installing:
            return
        if self.busy:
            if not self.connected:
                self.manager.cancel_event.set()
                self.connect_button.setEnabled(False)
                self.connect_button.setText("Отмена…")
            return
        if self.connected:
            self._disconnect()
            return
        try:
            parse_awg_profile(self.settings.awg_config)
        except ValueError as exc:
            self._navigate(2)
            self._notify(str(exc))
            return
        self.notice.hide()
        self._set_busy(True)
        self.connection_title.setText("Подключение…")
        snapshot = deepcopy(self.settings)
        self.manager.cancel_event.clear()
        self.connect_button.setEnabled(True)
        self.connect_button.setText("Отменить")
        self._work(lambda: self.manager.start(snapshot), self._connected)

    def _connected(self, result):
        self._session_id += 1
        self.connected = True
        self.started = time.monotonic()
        self._set_busy(False)
        self._update_routes()
        self.connection_title.setText("Соединение активно")
        self.connect_button.setText("  Отключить")
        self._health_notice = self.manager.health_warning
        if isinstance(self._health_notice, str) and self._health_notice:
            self.metric_notes[0].setText("Handshake AWG подтверждён")
            self._notify(self._health_notice)
        else:
            self.notice.hide()
        self.chart.reset()
        if result is not None:
            self.chart.add_sample(result)
            self.metric_values[0].setText(f"{result} мс")
        self._last_probe = time.monotonic()
        self._checking = False
        self._direct_errors = self._tunnel_errors = 0
        self._tick()
        if self._exit_requested or self.manager.cancel_event.is_set():
            self._disconnect(exiting=self._exit_requested)

    def _disconnect(self, exiting=False):
        if self.busy:
            return
        self.exiting = exiting
        self._set_busy(True)
        self.connection_title.setText("Отключение…")
        self.connect_button.setText("Отключение…")
        self._work(self.manager.stop, self._disconnected)

    def _disconnected(self, result):
        self._session_id += 1
        self.connected = False
        self.started = None
        self._last_transfer = None
        self._set_busy(False)
        self._update_routes()
        self._profile_summary()
        self.connection_title.setText("Готовы к подключению")
        self.connect_button.setText("  Подключить")
        self.session_label.setText("AmneziaWG 3.1   ·   00:00:00")
        for item in self.metric_values:
            item.setText("—")
        self.metric_notes[0].setText("Отклик HTTPS")
        self.metric_notes[1].setText("Скорость")
        self.metric_notes[1].setToolTip("")
        self.chart.reset()
        if self.exiting:
            self._quit()

    def _failure(self, error):
        self.exiting = False
        # A partial disconnect must remain retryable if service removal failed.
        self.connected = self.manager.needs_cleanup
        self._set_busy(False)
        self.hero.set_state(False, False, False)
        self.connection_title.setStyleSheet(f"font-size: {round(22*self._scale)}px; color: #ffac9e")
        self._session_id += 1
        self.started = None
        self.connection_title.setText("Не удалось отключиться" if self.connected else "Не удалось подключиться")
        self.connect_button.setText("Отключить" if self.connected else "Повторить  →")
        self._notify(error)
        if self._exit_requested and not self.connected:
            self._quit()

    def _tick(self):
        if not self.connected or self.busy or self.started is None:
            return
        elapsed = int(time.monotonic() - self.started) if self.started else 0
        self.session_label.setText(f"AmneziaWG 3.1   ·   {elapsed//3600:02}:{elapsed//60%60:02}:{elapsed%60:02}")
        if not self.manager.running:
            self._notify("Маршрутизатор завершился. Останавливаем туннель.")
            self._disconnect()
            return
        session_id = self._session_id
        if not self._checking and time.monotonic() - self._last_probe >= 10:
            self._checking = True
            self._last_probe = time.monotonic()
            port = self.manager.active_settings.socks_port
            def checked(result):
                if session_id != self._session_id:
                    return
                self._checking = False
                if self.connected and not self.busy:
                    self._health_result(*result)
            self._work(lambda: self.manager.check_paths(port), checked,
                       lambda error: checked((True, None, None)))

        if not self.isVisible() or self.isMinimized() or self._telemetry_pending:
            return
        if time.monotonic() - self._last_read < 1.8:
            return
        self._last_read = time.monotonic()
        self._telemetry_pending = True
        def done(stats):
            self._telemetry_pending = False
            if not self.connected or self.busy or session_id != self._session_id:
                return
            if not stats["alive"]:
                self._health_result(False, None, None)
                return
            if stats["rx"] is not None:
                now = time.monotonic()
                if self._last_transfer:
                    before, timestamp = self._last_transfer
                    rate = max(0, stats["rx"]-before)/(now-timestamp)/1_000_000
                    self.metric_values[1].setText(f"{rate:.1f} МБ/с".replace(".", ","))
                self._last_transfer = stats["rx"], now
                self.metric_notes[1].setToolTip(f"Получено {stats['rx']/1024/1024:.1f} МБ")
        def failed(error):
            self._telemetry_pending = False
            if self.connected and session_id == self._session_id:
                self.metric_notes[1].setToolTip("Нет данных от ядра")
        self._work(self.manager.telemetry, done, failed)

    def _health_result(self, alive, direct, latency, warning=None):
        self._direct_errors = self._direct_errors + 1 if direct is None else 0
        self._tunnel_errors = self._tunnel_errors + 1 if latency is None and not warning else 0
        self.chart.add_sample(latency)
        self.metric_values[0].setText(f"{latency} мс" if latency is not None else "—")
        self.metric_notes[0].setText("Отклик HTTPS" if latency is not None else "Проверка не прошла")
        if warning:
            self.metric_notes[0].setText("Handshake AWG подтверждён")
            self._health_notice = warning
            self._notify(warning)
        elif latency is not None and getattr(self, "_health_notice", None):
            if self.notice.text() == self._health_notice:
                self.notice.hide()
            self._health_notice = None
        if not alive or self._direct_errors >= 2 or self._tunnel_errors >= 3:
            reason = ("Служба AWG остановлена" if not alive else
                      "Нет прямого доступа" if self._direct_errors >= 2 else "Туннель не отвечает")
            message = reason + ". Отключаем VEIL для восстановления обычного доступа."
            log.warning(message)
            self._notify(message)
            if self.tray.isVisible() and (self.isMinimized() or not self.isVisible()):
                self.tray.showMessage("VEIL", message)
            self._disconnect()

    def _record(self, level, text):
        text = redact(text)
        self.records.append((level, text))
        self._append_log_row(level, text)
        self.log_count.setText(f"{len(self.records)} событий  ·  Время локальное  ·  Последние 1000 записей")

    def _append_log_row(self, level, text):
        if level in ("ERROR", "CRITICAL"):
            category, title, icon, color = "Ошибки", "Ошибка", "x-circle", "#ff7171"
        elif level == "WARNING":
            category, title, icon, color = "Предупреждения", "Предупреждение", "warning", "#ffca61"
        else:
            category, title, icon, color = "Информация", "Информация", "info", "#32baff"
        if self.log_filter.checkedButton().text() not in ("Все события", category):
            return
        table = self.log_view
        scrollbar = table.verticalScrollBar()
        bottom = scrollbar.value() >= scrollbar.maximum() - 4
        if table.rowCount() >= 1000:
            table.removeRow(0)
        row = table.rowCount()
        table.insertRow(row)
        match = re.match(r"(?:\d{4}-\d{2}-\d{2} )?(\d{2}:\d{2}:\d{2})(?:,\d+)? +\[?[A-Z]+\]? +", text)
        table.setItem(row, 0, QTableWidgetItem(match[1] if match else "—"))
        badge = QTableWidgetItem(qta.icon("ph." + icon, color=color), title)
        badge.setForeground(QColor(color))
        table.setItem(row, 1, badge)
        message = QTableWidgetItem(text[match.end():] if match else text)
        message.setToolTip(text)
        table.setItem(row, 2, message)
        if bottom:
            table.scrollToBottom()

    def _render_logs(self, *_):
        self.log_view.setRowCount(0)
        for level, text in self.records:
            self._append_log_row(level, text)

    def _export_logs(self):
        filename, _ = QFileDialog.getSaveFileName(self, "Экспорт журнала", "veil.log", "Журнал (*.log)")
        if filename:
            try:
                Path(filename).write_text("\n".join(text for _, text in self.records)+"\n", encoding="utf-8")
                self._notify("Журнал экспортирован: " + filename)
            except OSError as exc:
                self._notify(str(exc))

    def _tray(self):
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip("VEIL · Network Accelerator")
        menu = QMenu(self)
        menu.addAction("Открыть VEIL", self._restore)
        menu.addAction("Отключить", lambda: self._disconnect() if self.connected else None)
        menu.addSeparator()
        menu.addAction("Выход", self._request_quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda reason: self._restore() if reason in
                                   (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick) else None)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    def _restore(self):
        # Native restore preserves maximized state; no alpha, topmost or delayed resizing.
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.raise_()
        self.activateWindow()
        self.hero._sync()

    def changeEvent(self, event):
        super().changeEvent(event)
        if hasattr(self, "hero"):
            self.hero._sync()
        if hasattr(self, "handles") and event.type() == event.Type.WindowStateChange:
            self._fit_window()
            glyph = "squares-four" if self.isMaximized() else "square"
            self.titlebar.max_button.setIcon(qta.icon("ph." + glyph, color="#dce8f9"))
            text = "Восстановить" if self.isMaximized() else "Развернуть"
            self.titlebar.max_button.setAccessibleName(text)
            self.titlebar.max_button.setToolTip(text)

    def closeEvent(self, event):
        if self._quitting:
            event.accept()
            return
        event.ignore()
        if self.settings.minimize_to_tray and self.tray.isVisible():
            self.hide()
            self.hero.timer.stop()
        else:
            self._request_quit()

    def _request_quit(self):
        if self.busy:
            self._exit_requested = True
            self.exiting = True
            self.manager.cancel_event.set()
            self._notify("Завершаем сетевые операции и выходим…")
            return
        self._disconnect(exiting=True)

    def _quit(self):
        self._ota_cancel.set()
        self._quitting = True
        if hasattr(self, "_list_cancel"):
            self._list_cancel.set()
        self.tick.stop()
        self.poll.stop()
        self.hero.timer.stop()
        logging.getLogger().removeHandler(self.bridge)
        self.tray.hide()
        self.close()
        QApplication.instance().quit()


def run_app():
    app = QApplication(sys.argv)
    app.setApplicationName("VEIL")
    app.setOrganizationName("VEIL")
    app.setQuitOnLastWindowClosed(False)
    app.setFont(QFont("Segoe UI", 10))
    window = VeilWindow()
    window.show()
    app.exec()
