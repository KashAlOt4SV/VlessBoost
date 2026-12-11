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

from PySide6.QtCore import Qt, QTimer, QSize, QMargins, QVariantAnimation, QEasingCurve, QPointF
from PySide6.QtGui import QColor, QBrush, QLinearGradient, QPainter, QPen, QPainterPath, QFont, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QFrame, QLabel, QPushButton, QVBoxLayout,
    QHBoxLayout, QStackedWidget, QScrollArea, QLineEdit,
    QPlainTextEdit, QFileDialog, QDialog, QDialogButtonBox, QTableWidget,
    QTableWidgetItem, QHeaderView, QAbstractItemView, QSystemTrayIcon, QMenu,
    QToolButton, QButtonGroup, QGraphicsOpacityEffect, QGraphicsColorizeEffect,
)

from PySide6.QtCharts import QChart, QChartView, QSplineSeries, QValueAxis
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
    icon = ("house", "tree-structure", "gear", "clipboard-text")[kind]
    return qta.icon("ph." + icon, color="#e1e6ee", color_on="#1daaff")


def service_icon(preset):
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


class Hero(QFrame):
    def __init__(self):
        super().__init__()
        path = (IMAGES / "veil-wave.png").as_posix()
        self.setStyleSheet('QFrame#connection {border-image: url("' + path + '") 0 0 0 0 stretch stretch;'
                           'border: 1px solid #354050; border-radius: 13px}')
        self.setObjectName("connection")
        self.setMinimumHeight(210)
        # Native Qt effects illuminate the original texture. Only the background
        # participates, keeping text, controls and their hit targets stationary.
        self.light = QWidget(self)
        self.light.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.wave = QFrame(self.light)
        self.wave.setObjectName("connection")
        self.tint = QGraphicsColorizeEffect(self.wave)
        self.wave.setGraphicsEffect(self.tint)
        self.mask_effect = QGraphicsOpacityEffect(self.light)
        self.mask_effect.setOpacity(1)
        self.light.setGraphicsEffect(self.mask_effect)
        self.light.hide()
        self.indicator = QLabel(self)
        self.connected = self.busy = False
        self.motion = True
        self.success = False
        self.epoch = time.monotonic()
        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self._tick)
        self.set_state(False, False, True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.light.setGeometry(self.rect())
        self.wave.setGeometry(self.rect())

    def _tick(self):
        elapsed = time.monotonic() - self.epoch
        if self.busy:
            angle = int(elapsed * 30) % 30 * 12
            self.indicator.setPixmap(qta.icon("ph.spinner-gap-bold", color=BLUE,
                                              rotated=angle).pixmap(24, 24))
        if self.success:
            t = elapsed / 1.65
            if t >= 1:
                self.success = False
                self._sync()
                return
            # One broad teal crest, then a soft fade back to the idle blue.
            center = 0.18 + 1.05 * (1 - (1 - t) ** 2)
            spread = 0.55
            alpha = min(1., 6 * t, 3 * (1 - t))
        elif self.busy and not self.connected:
            center = 0.04 + 1.34 * ((elapsed / 2.45) % 1)
            spread, alpha = 0.36, 0.95
        else:
            return
        gradient = QLinearGradient((center - spread) * self.width(), self.height() * .65,
                                   (center + spread) * self.width(), self.height() * .35)
        for pos, intensity in ((0., 0.), (.25, .23), (.5, 1.), (.75, .23), (1., 0.)):
            gradient.setColorAt(pos, QColor(0, 0, 0, round(255 * alpha * intensity)))
        self.mask_effect.setOpacityMask(QBrush(gradient))

    def set_state(self, connected, busy, motion):
        self.success = bool(connected and not busy and not self.connected and self.busy and motion)
        self.connected, self.busy, self.motion = connected, busy, motion
        self.epoch = time.monotonic()
        self.tint.setColor(QColor("#008965" if self.success else "#00598a"))
        self.tint.setStrength(.82)
        if busy:
            self.indicator.setPixmap(qta.icon("ph.spinner-gap-bold", color=BLUE).pixmap(24, 24))
        else:
            self.indicator.setPixmap(qta.icon("ph.circle-fill", color="#1ee87b" if connected else MUTED).pixmap(20, 20))
        self._sync()

    def _sync(self):
        active = self.motion and self.isVisible() and not self.window().isMinimized()
        if not active:
            self.success = False
        self.light.setVisible(active and (self.success or (self.busy and not self.connected)))
        if active and (self.busy or self.success):
            self._tick()
            if self.busy or self.success:
                self.timer.start()
        else:
            self.timer.stop()

    def showEvent(self, event):
        self._sync()
        super().showEvent(event)

    def hideEvent(self, event):
        self.success = False
        self.timer.stop()
        super().hideEvent(event)


class LatencyChart(QStackedWidget):
    """Qt Charts owns interpolation and animation. Missing probes split the series."""
    def __init__(self):
        super().__init__()
        self.samples = deque(maxlen=30)
        self.setMinimumHeight(125)
        self.empty = label("График появится после первой успешной проверки", "muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.addWidget(self.empty)
        self.plot = QChart()
        self.plot.legend().hide()
        self.plot.setBackgroundVisible(False)
        self.plot.setMargins(QMargins(0, 0, 0, 0))
        self.plot.setAnimationDuration(390)
        self.plot.setAnimationEasingCurve(QEasingCurve.Type.OutCubic)
        self.x, self.y = QValueAxis(), QValueAxis()
        self.x.setRange(0, 29)
        self.x.setTickCount(10)
        self.x.setLabelsVisible(False)
        self.y.setLabelFormat("%.0f")
        self.y.setLabelsColor(QColor("#c1cbd9"))
        for axis, side in ((self.x, Qt.AlignmentFlag.AlignBottom), (self.y, Qt.AlignmentFlag.AlignLeft)):
            axis.setGridLineColor(QColor("#2b3541"))
            axis.setLineVisible(False)
            self.plot.addAxis(axis, side)
        view = QChartView(self.plot)
        view.setStyleSheet("background: transparent; border: none")
        view.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.addWidget(view)
        self.setToolTip("Отклик HTTPS через туннель, мс. Разрыв линии означает пропуск замера.")

    def reset(self):
        self.samples.clear()
        self.plot.removeAllSeries()
        self.setCurrentIndex(0)

    def add_sample(self, value):
        self.samples.append(value)
        groups = []
        current = []
        for i, sample in enumerate(self.samples):
            if sample is None:
                current = []
                continue
            if not current:
                groups.append(current)
            current.append(QPointF(i, sample))
        if not groups:
            self.setCurrentIndex(0)
            return
        self.setCurrentIndex(1)
        animate = self.isVisible() and not self.window().isMinimized() and not self.window().settings.reduce_motion
        self.plot.setAnimationOptions(QChart.AnimationOption.SeriesAnimations if animate else QChart.AnimationOption.NoAnimation)
        self.y.setRange(0, max(40, ((max(v or 0 for v in self.samples) * 1.15 // 20) + 1) * 20))
        if len(groups) != len(self.plot.series()):
            self.plot.removeAllSeries()
            for group in groups:
                series = QSplineSeries()
                series.setPen(QPen(QColor("#1cb7ff"), 2.5))
                self.plot.addSeries(series)
                series.attachAxis(self.x)
                series.attachAxis(self.y)
        for series, points in zip(self.plot.series(), groups):
            series.setPointsVisible(len(points) < 3)
            series.replace(points)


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
        self._last_probe = 0.
        self._checking = False
        self._direct_errors = self._tunnel_errors = 0
        self._last_transfer = None
        self._session_id = 0
        self._release = None
        self._ota_cancel = threading.Event()
        self._installing = False
        self.records = deque(maxlen=1000)
        self.setWindowTitle("VEIL · Network Accelerator")
        self.resize(1220, 840)
        self.setMinimumSize(980, 710)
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
        self.tick.setInterval(2000)
        self.tick.timeout.connect(self._tick)
        self.tick.start()
        self._update_routes()
        self._profile_summary()
        QTimer.singleShot(0, self._initial_checks)

    def _build(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = box(central, 0, 0, horizontal=True)
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(230)
        side = box(sidebar, 18, 9)
        brand = box(margins=12, gap=9, horizontal=True)
        mark = QLabel()
        mark.setPixmap(bolt_icon().pixmap(48, 48))
        brand.addWidget(mark)
        name = label("VEIL")
        name.setStyleSheet("font-size: 31px; font-weight: 800; letter-spacing: 3px")
        brand.addWidget(name)
        brand.addStretch()
        side.addLayout(brand)
        side.addSpacing(30)
        self.nav = []
        for index, text in enumerate(("Главная", "Маршрутизация", "Настройки", "Журнал событий")):
            item = button(text, lambda checked=False, i=index: self._navigate(i))
            item.setIcon(nav_icon(index))
            item.setIconSize(QSize(23, 23))
            item.setProperty("nav", True)
            item.setCheckable(True)
            side.addWidget(item)
            self.nav.append(item)
        self.nav[0].setChecked(True)
        side.addStretch()
        self.top_status = label("●  Не подключено")
        side.addWidget(self.top_status)
        self.engine_status = label("Проверка ядра", "muted")
        side.addWidget(self.engine_status)
        side.addWidget(label("VEIL " + __version__, "muted"))
        root.addWidget(sidebar)
        right = box(margins=0, gap=0)
        self.stack = QStackedWidget()
        right.addWidget(self.stack, 1)
        for build_page in (self._home, self._routing, self._settings, self._logs):
            page = QWidget()
            body = box(page, 26, 14)
            build_page(body)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            self.stack.addWidget(scroll)
        root.addLayout(right, 1)
        self.notice = label("")
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet("color: #9bc8ff; padding: 7px 20px; background: #111e2b")
        self.notice.hide()
        right.addWidget(self.notice)

    def _home(self, layout):
        layout.addWidget(label("Обзор подключения", "title"))
        self.hero = Hero()
        content = box(self.hero, 29, 10)
        status = box(margins=0, horizontal=True)
        status.addWidget(self.hero.indicator)
        self.connection_title = label("Готовы к подключению")
        self.connection_title.setStyleSheet("font-size: 30px; font-weight: 700")
        status.addWidget(self.connection_title, 1)
        content.addLayout(status)
        self.server_label = label("Добавьте профиль AmneziaWG", "section")
        self.session_label = label("UDP  ·  Раздельная маршрутизация", "muted")
        content.addWidget(self.server_label)
        content.addWidget(self.session_label)
        content.addStretch()
        self.connect_button = button("Подключить", self._connect, True)
        self.connect_button.setIcon(qta.icon("ph.power-bold", color="white"))
        self.connect_button.setIconSize(QSize(21, 21))
        self.connect_button.setMinimumSize(178, 45)
        content.addWidget(self.connect_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.hero, 4)
        graph = card()
        body = box(graph, 20, 6)
        metrics = box(margins=0, gap=12, horizontal=True)
        self.metric_values, self.metric_notes = [], []
        for title, note in (("Отклик HTTPS", "Через AWG"), ("Входящая скорость", "Счётчики сетевого ядра")):
            inner = box(margins=0, gap=2)
            inner.addWidget(label(title))
            value = label("—", "metric")
            inner.addWidget(value)
            info = label(note, "muted")
            inner.addWidget(info)
            self.metric_values.append(value)
            self.metric_notes.append(info)
            metrics.addLayout(inner, 1)
        body.addLayout(metrics)
        self.chart = LatencyChart()
        body.addWidget(self.chart, 1)
        header = box(margins=0, horizontal=True)
        header.addWidget(label("Стабильность соединения", "muted"), 1)
        period = label("30 проверок  ·  каждые 10 с", "muted")
        period.setWordWrap(False)
        header.addWidget(period)
        body.addLayout(header)
        layout.addWidget(graph, 5)
        routes = card()
        heading = box(routes, 15, 15, horizontal=True)
        heading.addWidget(label("Через туннель", "section"))
        self.home_icons = [QLabel() for _ in range(3)]
        for icon in self.home_icons:
            heading.addWidget(icon)
        self.home_routes = label("")
        self.home_routes.setWordWrap(True)
        heading.addWidget(self.home_routes, 1)
        heading.addWidget(button("Управление  ↗", lambda: self._navigate(1)))
        layout.addWidget(routes)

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
        layout.addWidget(label("Настройки", "title"))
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
        self.stack.setCurrentIndex(index)
        for i, item in enumerate(self.nav):
            item.setChecked(i == index)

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

    def _profile_summary(self):
        if not self.settings.awg_config:
            return
        try:
            profile = parse_awg_profile(self.settings.awg_config)
            self.profile_display.setText(profile.endpoint + "  ·  Ключ скрыт")
            self.server_label.setText(self.settings.profile_name + "  /  " + profile.host)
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
        selected = [p for p in CATALOG if self.settings.is_enabled(p.id)]
        for i, icon in enumerate(self.home_icons):
            icon.setVisible(i < len(selected))
            if i < len(selected):
                icon.setPixmap(service_icon(selected[i]).pixmap(26, 26))
                icon.setToolTip(selected[i].name)
        names = [p.name for p in selected[:3]]
        if len(selected) > 3:
            names.append(f"+{len(selected)-3}")
        self.home_routes.setToolTip(", ".join(p.name for p in selected))
        self.home_routes.setText("   ·   ".join(names) if names else "Пока ничего не выбрано. Добавьте приложения или сервисы.")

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
        self._set_busy(True)
        self.connection_title.setText("Подключение…")
        self.top_status.setText("◌  Подключение")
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
        self.connection_title.setText("Вы подключены")
        self.connect_button.setText("Отключить")
        self.top_status.setText("●  Туннель активен")
        self.top_status.setStyleSheet("color: #6ee7bd")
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
        self.connect_button.setText("Отключение…")
        self._work(self.manager.stop, self._disconnected)

    def _disconnected(self, result):
        self._session_id += 1
        self.connected = False
        self.started = None
        self._last_transfer = None
        self._set_busy(False)
        self.connection_title.setText("Готовы к подключению")
        self.connect_button.setText("Подключить")
        self.top_status.setText("●  Не подключено")
        self.top_status.setStyleSheet("")
        self.session_label.setText("UDP  ·  Раздельная маршрутизация")
        for item in self.metric_values:
            item.setText("—")
        self.metric_notes[0].setText("Через AWG")
        self.metric_notes[1].setText("Счётчики сетевого ядра")
        self.chart.reset()
        if self.exiting:
            self._quit()

    def _failure(self, error):
        self.exiting = False
        # A partial disconnect must remain retryable if service removal failed.
        self.connected = self.manager.needs_cleanup
        self.hero.set_state(self.connected, False, False)
        self._set_busy(False)
        self._session_id += 1
        self.started = None
        self.connection_title.setText("Не удалось отключиться" if self.connected else "Не удалось подключиться")
        self.connect_button.setText("Отключить" if self.connected else "Повторить  →")
        self.top_status.setText("●  Требуется внимание")
        self._notify(error)
        if self._exit_requested and not self.connected:
            self._quit()

    def _tick(self):
        if not self.connected or self.busy or self.started is None:
            return
        elapsed = int(time.monotonic() - self.started) if self.started else 0
        self.session_label.setText(f"AmneziaWG 3.1  ·  UDP  ·  {elapsed//3600:02}:{elapsed//60%60:02}:{elapsed%60:02}")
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
                    rate = max(0, stats["rx"]-before)*8/(now-timestamp)/1_000_000
                    self.metric_values[1].setText(f"{rate:.1f} Мбит/с")
                self._last_transfer = stats["rx"], now
                self.metric_notes[1].setText(f"Получено {stats['rx']/1024/1024:.1f} МБ")
        def failed(error):
            self._telemetry_pending = False
            if self.connected and session_id == self._session_id:
                self.metric_notes[1].setText("Нет данных от ядра")
        self._work(self.manager.telemetry, done, failed)

    def _health_result(self, alive, direct, latency, warning=None):
        self._direct_errors = self._direct_errors + 1 if direct is None else 0
        self._tunnel_errors = self._tunnel_errors + 1 if latency is None and not warning else 0
        self.chart.add_sample(latency)
        self.metric_values[0].setText(f"{latency} мс" if latency is not None else "—")
        self.metric_notes[0].setText("HTTPS через AWG" if latency is not None else "Проверка не прошла")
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
