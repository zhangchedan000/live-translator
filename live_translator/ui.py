"""主窗口。

原则：窗口里每一个能改的东西都必须真的生效。
  - 任何修改都会自动保存到本机设置文件
  - 音量滑块、原声直通、只看提问：立即生效
  - 弹幕用到的 Key / 模型 / 术语表：立即生效，下一批弹幕就用新的
  - 语音翻译用到的术语表 / 音色 / 账号：翻译进行中修改时，顶部会出现提示条，
    点「立即应用」后用新设置重连（约一两秒）；没在翻译时，下次开始自动使用
  - 设备选择：翻译进行中锁定，停止后可改
"""

from __future__ import annotations

import collections
import html
import math
import os
import threading
import time

from PySide6.QtCore import QByteArray, QEvent, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSlider,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from . import APP_TITLE, VERSION, audio, comments, config, hotkeys, protocol, theme, updater, voice_enroll, voice_providers
from .engine import CommentEngine, Engine, MicTester, PhraseMaker, Preview, Recorder

MODELS = [
    "qwen3.8-livetranslate-flash-realtime",
    "qwen3.5-livetranslate-flash-realtime",
]
REGIONS = [("新加坡（国际）", "singapore"), ("北京（中国内地）", "beijing")]
SYSTEM_DEFAULT = "系统默认设备"
NO_MONITOR = "不监听"

# 这些设置变了，正在进行的语音翻译必须重连才能用上
VOICE_SESSION_KEYS = (
    "api_key", "workspace_id", "region", "model", "endpoint_override",
    "target_language", "glossary", "voice_mode", "voice_preset", "voice_id", "mic_sensitivity",
    "voice_provider", "azure_key", "azure_endpoint", "azure_voice", "azure_llm",
    "openai_key", "openai_url", "openai_model",
)


def session_signature(cfg: dict) -> tuple:
    return tuple(
        tuple(map(tuple, cfg[key])) if key == "glossary" else cfg[key] for key in VOICE_SESSION_KEYS
    )


class WheelGuard(QObject):
    """挡掉滚轮对下拉框和滑块的改动（滚轮继续交给页面去滚动）。要改值就点开选、或者拖动。"""

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Wheel:
            event.ignore()
            return True
        return False


def make_card(title: str = "") -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName("card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(10)
    if title:
        label = QLabel(title)
        label.setObjectName("cardTitle")
        layout.addWidget(label)
    return frame, layout


def muted(text: str) -> QLabel:
    label = QLabel(text)
    label.setProperty("muted", True)
    label.setWordWrap(True)
    return label


def field(label_text: str, widget: QWidget) -> QVBoxLayout:
    box = QVBoxLayout()
    box.setSpacing(4)
    label = QLabel(label_text)
    label.setObjectName("fieldLabel")
    box.addWidget(label)
    box.addWidget(widget)
    return box


def scrollable(page: QWidget) -> QScrollArea:
    """内容比窗口高时可以滚动，窗口缩小也不会把控件挤没。"""
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    page.setObjectName("scrollPage")
    area.setWidget(page)
    return area


def level_percent(rms: float) -> int:
    """把音量换算成音量条的百分比。按分贝算（-60 分贝是 0，满幅是 100），小声音也能看得出来在动。"""
    if rms <= 0.0:
        return 0
    decibels = 20.0 * math.log10(max(rms, 1e-6))
    return max(0, min(100, int(round((decibels + 60.0) / 60.0 * 100.0))))


def clock(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


class _UpdateSignals(QObject):
    """检查更新和下载都要联网，放到后台线程做。"""

    checked = Signal(object, str, bool)  # (找到的版本或 None, 报错, 是不是用户手动点的)
    progress = Signal(int, int)  # (已下载字节, 总字节)
    downloaded = Signal(str)  # 安装包路径
    failed = Signal(str)


class _Tester(QObject):
    """「测试翻译」要联网，放到后台线程做。"""

    done = Signal(str, bool)  # (结果文字, 是否成功)


class _Enroller(QObject):
    """创建音色要联网，放到后台线程做，结果用信号送回界面。"""

    done = Signal(str)
    failed = Signal(str)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_TITLE}  {VERSION}")
        self.resize(1240, 800)
        self.setMinimumSize(980, 640)
        self._loading = True
        self.cfg = config.load()
        self.engine = Engine(self)
        self.engine.status.connect(self._on_status)
        self.engine.text.connect(self._on_text)
        self.engine.level.connect(self._on_level)
        self.engine.notice.connect(self._on_notice)
        self.engine.usage.connect(self._on_usage)
        self.engine.latency.connect(self._on_latency)
        self.engine.voice_confirmed.connect(self._on_voice_confirmed)
        self.recorder = Recorder(voice_enroll.MAX_SECONDS, self)
        self.recorder.progress.connect(self._on_record_progress)
        self.recorder.level.connect(self._on_record_level)
        self.recorder.finished.connect(self._on_record_finished)
        self.recorder.failed.connect(self._on_record_failed)
        self.preview = Preview()
        self.phrase_maker = PhraseMaker(self)
        self.phrase_maker.status.connect(self._on_phrase_status)
        self.phrase_maker.text.connect(self._on_phrase_text)
        self.phrase_maker.level.connect(lambda rms: self.phrase_level.setValue(level_percent(rms)))
        self.phrase_maker.finished.connect(self._on_phrase_finished)
        self.phrase_maker.failed.connect(lambda message: self._set_phrase_status(message, "fatal"))
        self._phrase_audio: dict[str, tuple] = {}
        self._alarms: dict[str, str] = {}
        self._alarm_count = 0
        self._comment_state = "idle"
        self.mic_tester = MicTester(self)
        self.mic_tester.level.connect(self._on_mic_test_level)
        self.mic_tester.failed.connect(self._on_mic_test_failed)
        self._mic_test_peak = 0.0
        self._mic_test_timer = QTimer(self)
        self._mic_test_timer.setSingleShot(True)
        self._mic_test_timer.timeout.connect(self._stop_mic_test)
        self._enroller = _Enroller(self)
        self._enroller.done.connect(self._on_voice_created)
        self._enroller.failed.connect(self._on_voice_failed)
        self._tester = _Tester(self)
        self._tester.done.connect(self._on_test_done)
        self._update = _UpdateSignals(self)
        self._update.checked.connect(self._on_update_checked)
        self._update.progress.connect(self._on_update_progress)
        self._update.downloaded.connect(self._on_update_downloaded)
        self._update.failed.connect(self._on_update_failed)
        self._release = None  # 查到的新版本
        self._updating = False
        self._recording = None  # (单声道数组, 采样率)
        self._usage = (0.0, 0.0)
        self.comment_engine = CommentEngine(self)
        self.comment_engine.status.connect(self._on_comment_status)
        self.comment_engine.item.connect(self._on_comment_item)
        self._comments: collections.deque[dict] = collections.deque(maxlen=400)
        self._started_at = 0.0
        self._state = "idle"
        self._applied_session = session_signature(self.cfg)
        self._applied_euler = self.cfg["euler_api_key"]
        self._restart_comments = False
        self._splits_applied = False

        root = QWidget()
        root.setObjectName("root")
        outer = QVBoxLayout(root)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(10)
        outer.addLayout(self._build_header())
        outer.addWidget(self._build_banner())
        outer.addWidget(self._build_alarm())

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self._build_live_tab(), "直播")
        self.tabs.addTab(self._build_glossary_tab(), "术语表")
        self.tabs.addTab(scrollable(self._build_phrases_tab()), "快捷话")
        self._voice_page = scrollable(self._build_voice_tab())
        self.tabs.addTab(self._voice_page, "音色")
        self._settings_page = scrollable(self._build_settings_tab())
        self.tabs.addTab(self._settings_page, "设置")
        self._rebuild_phrases()
        outer.addWidget(self.tabs, 1)
        self.setCentralWidget(root)
        # 鼠标滚轮经过下拉框、滑块时不改它们的值，免得滚动页面时把设置碰掉
        self._wheel_guard = WheelGuard(self)
        for control in self.findChildren(QComboBox) + self.findChildren(QSlider):
            control.setFocusPolicy(Qt.StrongFocus)
            control.installEventFilter(self._wheel_guard)
        self.tabs.currentChanged.connect(lambda index: QTimer.singleShot(0, self._apply_saved_splits))

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self._autosave)
        self._clock = QTimer(self)
        self._clock.timeout.connect(self._tick)
        self._clock.start(1000)
        # 快捷键：优先注册成全局的（切到 OBS 时也有效），注册不了就退回到只在本窗口内有效
        self._shortcut = QShortcut(QKeySequence(), self, activated=self.passthrough_btn.toggle)
        self.hotkey = hotkeys.GlobalHotkey(QApplication.instance(), self.passthrough_btn.toggle)
        self._apply_hotkey()
        self._update_usage()
        self._update_translate_status()

        self._restore_window()
        self._refresh_devices(rescan=False)
        self._set_state("idle", "未开始")
        self._set_pill(self.comment_pill, "弹幕", "idle", "未连接")
        self._on_voice_provider()
        self._loading = False
        if voice_providers.problem(self.cfg):
            self.tabs.setCurrentWidget(self._settings_page)
        # 启动后悄悄查一次更新（开发版没有版本号，不查）
        if self.cfg["auto_check_update"] and updater.parse_version(VERSION):
            QTimer.singleShot(2500, lambda: self._check_update(manual=False))

    # ------------------------------------------------------------------ 窗口大小和位置
    def _restore_window(self) -> None:
        """恢复上次关闭时的窗口大小、位置和分隔条位置。数据有问题就用默认的，不影响打开。"""
        try:
            geometry = self.cfg["window_geometry"]
            if geometry:
                self.restoreGeometry(QByteArray.fromBase64(geometry.encode("ascii")))
            if self.cfg["window_maximized"]:
                self.setWindowState(self.windowState() | Qt.WindowMaximized)
        except Exception:
            pass

    def _apply_saved_splits(self, attempt: int = 0) -> None:
        """恢复分隔条的位置。必须等「直播」页真正显示出来、排好版之后再做，否则位置会被算歪。"""
        if self._splits_applied or self.tabs.currentIndex() != 0:
            return
        laid_out = self.main_splitter.isVisible() and self.main_splitter.width() > self.width() * 0.6
        if not laid_out:
            if attempt < 40:  # 还没排好版：稍等再试，最多等一秒多
                QTimer.singleShot(30, lambda: self._apply_saved_splits(attempt + 1))
            return
        self._splits_applied = True
        for splitter, key in ((self.main_splitter, "split_main"), (self.subtitle_splitter, "split_subtitles")):
            sizes = [int(v) for v in self.cfg[key] if isinstance(v, (int, float)) and not isinstance(v, bool)]
            if len(sizes) == splitter.count() and all(v > 0 for v in sizes):
                splitter.setSizes(sizes)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self._apply_saved_splits)

    def _remember_splits(self, *args) -> None:
        """把分隔条当前的位置记到设置里。

        只在「直播」页显示着、并且上次的位置已经恢复之后才记：页面没显示时尺寸读出来是 0，
        还没恢复时读到的是默认位置，这两种情况都不能拿来覆盖之前记住的位置。
        """
        if not self._splits_applied or self.tabs.currentIndex() != 0:
            return
        for splitter, key in ((self.main_splitter, "split_main"), (self.subtitle_splitter, "split_subtitles")):
            sizes = splitter.sizes()
            if sizes and all(size > 0 for size in sizes):
                self.cfg[key] = sizes
        self._changed()

    def _window_state(self) -> dict:
        self._remember_splits()
        return {
            "window_geometry": bytes(self.saveGeometry().toBase64()).decode("ascii"),
            "window_maximized": self.isMaximized(),
        }

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if not getattr(self, "_loading", True):
            self._remember_splits()
        self._changed()

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        self._changed()

    # ------------------------------------------------------------------ 顶部
    def _build_header(self) -> QHBoxLayout:
        row = QHBoxLayout()
        title = QLabel(APP_TITLE)
        title.setObjectName("appTitle")
        version = QLabel(VERSION)
        version.setObjectName("appVersion")
        self.saved_label = QLabel("")
        self.saved_label.setProperty("muted", True)
        self.voice_pill = QLabel()
        self.voice_pill.setObjectName("pill")
        self.comment_pill = QLabel()
        self.comment_pill.setObjectName("pill")
        row.addWidget(title)
        row.addWidget(version, 0, Qt.AlignBottom)
        row.addStretch(1)
        self.update_btn = QPushButton("")
        self.update_btn.setObjectName("bannerButton")
        self.update_btn.setCursor(Qt.PointingHandCursor)
        self.update_btn.clicked.connect(self._start_update)
        self.update_btn.hide()
        row.addWidget(self.saved_label)
        row.addSpacing(8)
        row.addWidget(self.update_btn)
        row.addWidget(self.voice_pill)
        row.addWidget(self.comment_pill)
        return row

    def _build_banner(self) -> QFrame:
        self.banner = QFrame()
        self.banner.setObjectName("banner")
        row = QHBoxLayout(self.banner)
        row.setContentsMargins(14, 8, 8, 8)
        self.banner_label = QLabel("")
        self.banner_label.setWordWrap(True)
        self.apply_btn = QPushButton("立即应用")
        self.apply_btn.setObjectName("bannerButton")
        self.apply_btn.clicked.connect(self._apply_now)
        row.addWidget(self.banner_label, 1)
        row.addWidget(self.apply_btn)
        self.banner.hide()
        return self.banner

    def _build_alarm(self) -> QFrame:
        """直播中断线时的红色提醒条。"""
        self.alarm = QFrame()
        self.alarm.setObjectName("alarm")
        row = QHBoxLayout(self.alarm)
        row.setContentsMargins(14, 8, 8, 8)
        self.alarm_label = QLabel("")
        self.alarm_label.setWordWrap(True)
        dismiss = QPushButton("知道了")
        dismiss.clicked.connect(lambda: (self._alarms.clear(), self._show_alarms()))
        row.addWidget(self.alarm_label, 1)
        row.addWidget(dismiss)
        self.alarm.hide()
        return self.alarm

    def _show_alarms(self) -> None:
        self.alarm_label.setText("⚠ " + "　".join(self._alarms.values()))
        self.alarm.setVisible(bool(self._alarms))

    def _raise_alarm(self, source: str, text: str) -> None:
        """source: "voice" 或 "comment"。亮红条、任务栏闪烁，需要时响一声。"""
        self._alarms[source] = text
        self._alarm_count += 1
        self._show_alarms()
        QApplication.alert(self, 0)
        if self.alert_sound_box.isChecked():
            self._beep()

    def _clear_alarm(self, source: str) -> None:
        if self._alarms.pop(source, None) is not None:
            self._show_alarms()

    def _beep(self) -> None:
        try:
            import winsound

            winsound.MessageBeep(winsound.MB_ICONHAND)
        except Exception:
            QApplication.beep()

    def _set_pill(self, pill: QLabel, name: str, state: str, text: str) -> None:
        color = theme.STATE_COLORS.get(state, theme.MUTED)
        pill.setText(f"<span style='color:{color};'>●</span>&nbsp; {name}：{html.escape(text)}")

    # ------------------------------------------------------------------ 直播
    def _build_live_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setContentsMargins(0, 8, 0, 0)
        root.setSpacing(10)

        # 控制区
        control, control_layout = make_card()
        row = QHBoxLayout()
        row.setSpacing(12)
        self.start_btn = QPushButton("开始翻译")
        self.start_btn.setObjectName("primary")
        self.start_btn.setMinimumWidth(220)
        self.start_btn.setCursor(Qt.PointingHandCursor)
        self.start_btn.clicked.connect(self._toggle_run)
        self.passthrough_btn = QPushButton("原声直通")
        self.passthrough_btn.setObjectName("toggle")
        self.passthrough_btn.setCheckable(True)
        self.passthrough_btn.setCursor(Qt.PointingHandCursor)
        self.passthrough_btn.setToolTip("按下后暂停翻译，观众听到的是你的原声；再按一次恢复翻译。")
        self.passthrough_btn.toggled.connect(self._on_passthrough)

        status_box = QVBoxLayout()
        status_box.setSpacing(2)
        status_row = QHBoxLayout()
        self.status_dot = QLabel("●")
        self.status_label = QLabel("未开始")
        self.status_label.setObjectName("statusText")
        self.status_label.setWordWrap(True)
        self.timer_label = QLabel("")
        self.timer_label.setObjectName("timer")
        status_row.addWidget(self.status_dot)
        status_row.addWidget(self.status_label, 1)
        status_row.addWidget(self.timer_label)
        level_row = QHBoxLayout()
        level_caption = QLabel("麦克风音量")
        level_caption.setObjectName("fieldLabel")
        self.level_bar = QProgressBar()
        self.level_bar.setRange(0, 100)
        self.level_bar.setValue(0)
        self.level_bar.setTextVisible(False)
        level_row.addWidget(level_caption)
        level_row.addWidget(self.level_bar, 1)
        self.usage_label = muted("")
        self.voice_label = muted("")
        status_box.addLayout(status_row)
        status_box.addLayout(level_row)
        self.latency_label = muted("")
        self.latency_label.setToolTip(
            "从你开口，到英文声音出来隔了多久。按麦克风音量和英文到达的时间估算，环境吵或连着不停说时个别读数会不准。"
        )
        status_box.addWidget(self.latency_label)
        status_box.addWidget(self.usage_label)
        status_box.addWidget(self.voice_label)

        row.addWidget(self.start_btn)
        row.addWidget(self.passthrough_btn)
        row.addSpacing(8)
        row.addLayout(status_box, 1)
        control_layout.addLayout(row)

        # 设备
        devices = QHBoxLayout()
        devices.setSpacing(12)
        self.input_box = QComboBox()
        self.output_box = QComboBox()
        self.monitor_box = QComboBox()
        self.monitor_box.setToolTip("选你的耳机，可以自己听到英文。不要选音箱，否则英文会被麦克风再收进去。")
        self.refresh_btn = QPushButton("刷新设备")
        self.refresh_btn.clicked.connect(lambda: self._refresh_devices(rescan=True))
        self.mic_test_btn = QPushButton("测试麦克风")
        self.mic_test_btn.setCheckable(True)
        self.mic_test_btn.setToolTip("不用开始翻译，看看麦克风有没有收到声音。只看音量，不录音、不上传。")
        self.mic_test_btn.clicked.connect(self._toggle_mic_test)
        for box in (self.input_box, self.output_box, self.monitor_box):
            box.setMinimumWidth(160)
            box.currentIndexChanged.connect(self._changed)
        self.output_box.currentIndexChanged.connect(self._update_output_hint)
        devices.addLayout(field("麦克风", self.input_box), 1)
        devices.addLayout(field("英文输出到（开播选 CABLE Input）", self.output_box), 1)
        devices.addLayout(field("同时监听（选耳机）", self.monitor_box), 1)
        refresh_col = QVBoxLayout()
        refresh_col.addStretch(1)
        buttons_row = QHBoxLayout()
        buttons_row.addWidget(self.mic_test_btn)
        buttons_row.addWidget(self.refresh_btn)
        refresh_col.addLayout(buttons_row)
        devices.addLayout(refresh_col)
        control_layout.addLayout(devices)

        # 收音：放大倍数（本机立即生效）+ 说话检测灵敏度（服务器端）
        pickup = QHBoxLayout()
        pickup.setSpacing(12)
        self.boost_slider = QSlider(Qt.Horizontal)
        self.boost_slider.setRange(50, 400)
        self.boost_slider.setValue(int(round(float(self.cfg["mic_boost"]) * 100)))
        self.boost_slider.setToolTip("说了话却没翻译、或者音量条只有一小截时，往右拖。拖动后立即生效，看上面的「麦克风音量」条。")
        self.boost_label = QLabel(f"{self.boost_slider.value()}%")
        self.boost_label.setMinimumWidth(48)
        self.boost_slider.valueChanged.connect(self._on_boost)
        boost_row = QHBoxLayout()
        boost_row.addWidget(self.boost_slider, 1)
        boost_row.addWidget(self.boost_label)
        boost_holder = QWidget()
        boost_holder.setLayout(boost_row)
        boost_row.setContentsMargins(0, 0, 0, 0)
        self.sensitivity_box = QComboBox()
        for key, label in (("high", "高（小声也翻译）"), ("standard", "标准"), ("low", "低（环境吵时用）")):
            self.sensitivity_box.addItem(label, key)
        self.sensitivity_box.setCurrentIndex(max(0, self.sensitivity_box.findData(self.cfg["mic_sensitivity"])))
        self.sensitivity_box.setToolTip("服务器判断「有人在说话」的门槛。改了之后点上方的「立即应用」或重新开始翻译才生效。")
        self.sensitivity_box.currentIndexChanged.connect(self._changed)
        pickup.addLayout(field("麦克风声音放大", boost_holder), 2)
        pickup.addLayout(field("说话检测灵敏度", self.sensitivity_box), 1)
        control_layout.addLayout(pickup)
        self.output_hint = muted("")
        self.output_hint.setStyleSheet(f"color:{theme.WARNING};")
        control_layout.addWidget(self.output_hint)
        root.addWidget(control)

        # 快捷话：一排按钮，点一下就用你的音色说出存好的英文（没有延时）
        self.phrase_strip = QScrollArea()
        self.phrase_strip.setWidgetResizable(True)
        self.phrase_strip.setFrameShape(QFrame.NoFrame)
        self.phrase_strip.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.phrase_strip.setFixedHeight(52)
        holder = QWidget()
        holder.setObjectName("phraseHolder")
        self.phrase_strip.setObjectName("phraseStrip")
        self.phrase_strip_layout = QHBoxLayout(holder)
        self.phrase_strip_layout.setContentsMargins(0, 0, 0, 0)
        self.phrase_strip_layout.setSpacing(8)
        self.phrase_strip.setWidget(holder)
        root.addWidget(self.phrase_strip)

        # 字幕 + 弹幕
        subtitles = self.subtitle_splitter = QSplitter(Qt.Vertical)
        self.src_view, self.src_partial, top = self._subtitle_pane("你说的中文", "开始翻译后，你说的话会显示在这里")
        self.tgt_view, self.tgt_partial, below = self._subtitle_pane("观众听到的英文", "翻译出来的英文会显示在这里")
        subtitles.addWidget(top)
        subtitles.addWidget(below)
        subtitles.setChildrenCollapsible(False)
        splitter = self.main_splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(subtitles)
        splitter.addWidget(self._build_comment_pane())
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 6)
        splitter.setSizes([540, 660])  # 默认左右差不多各一半，弹幕略宽
        root.addWidget(splitter, 1)
        for bar in (splitter, subtitles):
            bar.splitterMoved.connect(self._remember_splits)  # 拖动分隔条后马上记住位置
        return page

    def _subtitle_pane(self, title: str, placeholder: str):
        frame, layout = make_card(title)
        view = QTextEdit()
        view.setReadOnly(True)
        view.setPlaceholderText(placeholder)
        partial = QLabel("")
        partial.setObjectName("partial")
        partial.setWordWrap(True)
        partial.setMinimumHeight(30)
        layout.addWidget(view, 1)
        layout.addWidget(partial)
        return view, partial, frame

    def _build_comment_pane(self) -> QWidget:
        frame, layout = make_card("直播间弹幕 · 自动翻成中文")
        row = QHBoxLayout()
        self.username_edit = QLineEdit(self.cfg["tiktok_username"])
        self.username_edit.setPlaceholderText("你的 TikTok 用户名，不带 @")
        self.username_edit.textChanged.connect(self._changed)
        self.username_edit.returnPressed.connect(self._toggle_comments)
        self.comment_btn = QPushButton("连接弹幕")
        self.comment_btn.setObjectName("accent")
        self.comment_btn.setCursor(Qt.PointingHandCursor)
        self.comment_btn.clicked.connect(self._toggle_comments)
        row.addWidget(self.username_edit, 1)
        row.addWidget(self.comment_btn)
        layout.addLayout(row)

        self.comment_status = muted("未连接。可以在开播前先点连接，开播后会自动连上。")
        layout.addWidget(self.comment_status)
        # 翻译状态单独一行，不会被"已连上"之类的连接状态盖掉
        self.translate_status = muted("")
        layout.addWidget(self.translate_status)

        self.pending_box = QWidget()
        pending_layout = QVBoxLayout(self.pending_box)
        pending_layout.setContentsMargins(0, 0, 0, 0)
        pending_layout.setSpacing(4)
        pending_head = QHBoxLayout()
        self.pending_title = QLabel("")
        self.pending_title.setObjectName("cardTitle")
        pending_clear = QPushButton("全部划掉")
        pending_clear.clicked.connect(self._clear_pending)
        pending_head.addWidget(self.pending_title, 1)
        pending_head.addWidget(pending_clear)
        self.pending_list = QListWidget()
        self.pending_list.setObjectName("pending")
        self.pending_list.setWordWrap(True)
        self.pending_list.setCursor(Qt.PointingHandCursor)
        self.pending_list.setToolTip("回复完点一下，这条就划掉")
        self.pending_list.itemClicked.connect(self._answer_pending)
        pending_layout.addLayout(pending_head)
        pending_layout.addWidget(self.pending_list)
        self.pending_box.hide()
        layout.addWidget(self.pending_box)

        self.comment_view = QTextBrowser()
        self.comment_view.setOpenLinks(False)
        self.comment_view.setPlaceholderText("观众的评论会显示在这里：名字和内容都翻成中文，提问会高亮")
        layout.addWidget(self.comment_view, 1)

        options = QHBoxLayout()
        self.only_questions = QCheckBox("只看提问")
        self.only_questions.toggled.connect(self._render_comments)
        # 翻译服务的快捷选择，和「设置」页里的是同一个选项，改哪边都一样
        self.quick_provider_box = QComboBox()
        for key, name in comments.PROVIDERS:
            self.quick_provider_box.addItem(name, key)
        self.quick_provider_box.setCurrentIndex(max(0, self.quick_provider_box.findData(self.cfg["comment_provider"])))
        self.quick_provider_box.setToolTip("弹幕用哪家服务翻译。各家要填的 Key 在「设置」页。")
        self.quick_provider_box.activated.connect(self._quick_provider_chosen)
        # 选项名字很长，不让它把弹幕区的最小宽度撑大，否则分隔条拖不动
        self.quick_provider_box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.quick_provider_box.setMinimumContentsLength(6)
        clear_subs = QPushButton("清空字幕")
        clear_subs.clicked.connect(self._clear_subtitles)
        clear_btn = QPushButton("清空弹幕")
        clear_btn.clicked.connect(self._clear_comments)
        options.addWidget(self.only_questions)
        options.addSpacing(12)
        options.addWidget(QLabel("翻译服务"))
        options.addWidget(self.quick_provider_box, 1)
        options.addSpacing(12)
        options.addWidget(clear_subs)
        options.addWidget(clear_btn)
        layout.addLayout(options)
        return frame

    # ------------------------------------------------------------------ 术语表
    # ------------------------------------------------------------------ 快捷话
    def _build_phrases_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setContentsMargins(0, 12, 0, 0)
        frame, layout = make_card("快捷话")
        layout.addWidget(muted(
            "把直播里反复要说的话（欢迎、引导下单、感谢关注……）提前做成英文。直播时在「直播」页点一下就播放，"
            "用的是你自己的音色，没有延时，也不再花翻译费用。\n"
            "做法：先停止翻译，点「录一句新的」，用中文把这句话说一遍，软件把翻译出来的英文存下来。每做一句大约花几分钱。"
        ))
        row = QHBoxLayout()
        self.phrase_record_btn = QPushButton("● 录一句新的")
        self.phrase_record_btn.setObjectName("primary")
        self.phrase_record_btn.clicked.connect(self._toggle_phrase_record)
        self.phrase_cancel_btn = QPushButton("取消")
        self.phrase_cancel_btn.setEnabled(False)
        self.phrase_cancel_btn.clicked.connect(self.phrase_maker.cancel)
        self.phrase_level = QProgressBar()
        self.phrase_level.setRange(0, 100)
        self.phrase_level.setTextVisible(False)
        row.addWidget(self.phrase_record_btn)
        row.addWidget(self.phrase_cancel_btn)
        row.addWidget(self.phrase_level, 1)
        layout.addLayout(row)
        self.phrase_status = muted("")
        self.phrase_heard = muted("")
        layout.addWidget(self.phrase_status)
        layout.addWidget(self.phrase_heard)
        root.addWidget(frame)

        frame, layout = make_card("已经做好的")
        self.phrase_empty = muted("还没有快捷话。")
        layout.addWidget(self.phrase_empty)
        self.phrase_list_layout = QVBoxLayout()
        self.phrase_list_layout.setSpacing(6)
        layout.addLayout(self.phrase_list_layout)
        layout.addWidget(muted("左边的文字是按钮上显示的名字，可以随便改。删除后不能恢复，需要的话重新录。"))
        root.addWidget(frame)
        root.addStretch(1)
        return page

    def _set_phrase_status(self, text: str, state: str = "idle") -> None:
        self.phrase_status.setStyleSheet(f"color:{theme.STATE_COLORS.get(state, theme.MUTED)};")
        self.phrase_status.setText(text)

    def _rebuild_phrases(self) -> None:
        """按设置里的快捷话，重画「直播」页的那排按钮和「快捷话」页的列表。"""
        for layout in (self.phrase_strip_layout, self.phrase_list_layout):
            while layout.count():
                item = layout.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.hide()
                    widget.setParent(None)
                    widget.deleteLater()
        phrases = self.cfg["phrases"]
        self.phrase_buttons: dict[str, QPushButton] = {}
        self.phrase_strip.setVisible(bool(phrases))
        self.phrase_empty.setVisible(not phrases)
        caption = QLabel("快捷话")
        caption.setObjectName("fieldLabel")
        self.phrase_strip_layout.addWidget(caption)
        for phrase in phrases:
            pid = phrase["id"]
            name = phrase["zh"] or phrase["en"] or "（未命名）"
            button = QPushButton(name if len(name) <= 14 else name[:13] + "…")
            button.setToolTip(f"{phrase['zh']}\n{phrase['en']}\n点一下就播放。")
            button.clicked.connect(lambda _=False, p=pid: self._play_phrase(p))
            self.phrase_strip_layout.addWidget(button)
            self.phrase_buttons[pid] = button

            line = QWidget()
            row = QHBoxLayout(line)
            row.setContentsMargins(0, 0, 0, 0)
            edit = QLineEdit(phrase["zh"])
            edit.setPlaceholderText("按钮上显示的名字")
            edit.editingFinished.connect(lambda e=edit, p=pid: self._rename_phrase(p, e.text()))
            english = muted(phrase["en"])
            play = QPushButton("▶ 播放")
            play.clicked.connect(lambda _=False, p=pid: self._play_phrase(p))
            remove = QPushButton("删除")
            remove.clicked.connect(lambda _=False, p=pid: self._delete_phrase(p))
            row.addWidget(edit, 2)
            row.addWidget(english, 3)
            row.addWidget(play)
            row.addWidget(remove)
            self.phrase_list_layout.addWidget(line)
        self.phrase_strip_layout.addStretch(1)

    def _toggle_phrase_record(self) -> None:
        if self.phrase_maker.is_running():
            self.phrase_maker.finish()
            self.phrase_record_btn.setEnabled(False)
            self.phrase_record_btn.setText("正在收尾…")
            return
        if self.engine.is_running():
            self._set_phrase_status("正在翻译中。请先到「直播」页停止翻译，再来录快捷话。", "fatal")
            return
        self._autosave()
        cfg = self.cfg
        missing = voice_providers.problem(cfg)
        if missing:
            self._set_phrase_status(missing, "fatal")
            return
        if self.mic_tester.is_running():
            self._toggle_mic_test()
        self.phrase_heard.setText("")
        self.phrase_record_btn.setText("■ 说完了")
        self.phrase_cancel_btn.setEnabled(True)
        self.phrase_maker.start(cfg)

    def _on_phrase_status(self, state: str, message: str) -> None:
        if state == "idle":
            self.phrase_record_btn.setEnabled(True)
            self.phrase_record_btn.setText("● 录一句新的")
            self.phrase_cancel_btn.setEnabled(False)
            self.phrase_level.setValue(0)
            if self.phrase_status.text().startswith(("正在连接", "已连上")):
                self._set_phrase_status("")
            return
        self._set_phrase_status(message, "live" if state == "listening" else "connecting")

    def _on_phrase_text(self, zh: str, en: str) -> None:
        self.phrase_heard.setText(f"听到：{zh}\n英文：{en}")

    def _on_phrase_finished(self, mono, zh: str, en: str) -> None:
        pid = f"p{int(time.time() * 1000)}"
        try:
            folder = config.phrases_dir()
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{pid}.wav").write_bytes(voice_enroll.build_wav(mono, protocol.OUTPUT_RATE))
        except OSError as exc:
            self._set_phrase_status(f"保存失败：{exc}", "fatal")
            return
        self._phrase_audio[pid] = (mono, protocol.OUTPUT_RATE)
        self.cfg["phrases"].append({"id": pid, "zh": zh, "en": en})
        self._autosave()
        self._rebuild_phrases()
        self._set_phrase_status(f"已保存（{mono.size / protocol.OUTPUT_RATE:.1f} 秒）：{en or zh}。点下面的「播放」听一下，不满意就删掉重录。", "live")

    def _rename_phrase(self, pid: str, name: str) -> None:
        for phrase in self.cfg["phrases"]:
            if phrase["id"] == pid and phrase["zh"] != name.strip():
                phrase["zh"] = name.strip()
                self._autosave()
                QTimer.singleShot(0, self._rebuild_phrases)

    def _delete_phrase(self, pid: str) -> None:
        self.cfg["phrases"] = [p for p in self.cfg["phrases"] if p["id"] != pid]
        self._phrase_audio.pop(pid, None)
        try:
            (config.phrases_dir() / f"{pid}.wav").unlink(missing_ok=True)
        except OSError:
            pass
        self._autosave()
        self._rebuild_phrases()

    def _play_phrase(self, pid: str) -> None:
        """翻译进行中：送到直播输出和监听耳机。没在翻译：只在本机放出来听。"""
        phrase = next((p for p in self.cfg["phrases"] if p["id"] == pid), None)
        if phrase is None:
            return
        try:
            if pid not in self._phrase_audio:
                self._phrase_audio[pid] = voice_enroll.read_wav((config.phrases_dir() / f"{pid}.wav").read_bytes())
            mono, rate = self._phrase_audio[pid]
            name = phrase["en"] or phrase["zh"]
            if self.engine.play_clip(mono, rate):
                self.status_label.setText(f"正在播放快捷话：{name}")
            else:
                self.preview.play(mono, rate, self.monitor_box.currentData() or "")
                self._set_note(f"翻译还没开始，只在本机试听：{name}", "idle")
        except (OSError, ValueError):
            self._set_note("这句快捷话的声音文件找不到了，请删掉重录。", "fatal")
        except audio.AudioError as exc:
            self._set_note(str(exc), "fatal")

    def _build_glossary_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setContentsMargins(0, 8, 0, 0)
        frame, layout = make_card("术语表")
        layout.addWidget(
            muted(
                "把不能翻错的词写在这里：左边填你说的中文，右边填固定的英文译法（品牌名、产品名、规格等），建议不超过 1000 条。\n"
                "语音翻译和弹幕翻译都会用到它。修改会自动保存。"
            )
        )
        self.glossary_table = QTableWidget(0, 2)
        self.glossary_table.setHorizontalHeaderLabels(["中文（你说的）", "English（固定译法）"])
        self.glossary_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.glossary_table.verticalHeader().setVisible(False)
        self.glossary_table.setAlternatingRowColors(True)
        self.glossary_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        for src, dst in self.cfg["glossary"]:
            self._add_glossary_row(src, dst)
        self.glossary_table.itemChanged.connect(self._changed)
        layout.addWidget(self.glossary_table, 1)

        buttons = QHBoxLayout()
        add_btn = QPushButton("＋ 添加一行")
        add_btn.setObjectName("accent")
        add_btn.clicked.connect(lambda: self._add_glossary_row("", "", edit=True))
        del_btn = QPushButton("删除选中行")
        del_btn.clicked.connect(self._delete_glossary_rows)
        self.glossary_count = muted("")
        buttons.addWidget(add_btn)
        buttons.addWidget(del_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.glossary_count)
        layout.addLayout(buttons)
        root.addWidget(frame, 1)
        self._update_glossary_count()
        return page

    def _add_glossary_row(self, src: str, dst: str, edit: bool = False) -> None:
        row = self.glossary_table.rowCount()
        self.glossary_table.insertRow(row)
        self.glossary_table.setItem(row, 0, QTableWidgetItem(src))
        self.glossary_table.setItem(row, 1, QTableWidgetItem(dst))
        if edit:
            self.glossary_table.setCurrentCell(row, 0)
            self.glossary_table.editItem(self.glossary_table.item(row, 0))

    def _delete_glossary_rows(self) -> None:
        rows = sorted({index.row() for index in self.glossary_table.selectedIndexes()}, reverse=True)
        for row in rows:
            self.glossary_table.removeRow(row)
        if rows:
            self._changed()

    def _read_glossary(self) -> list[list[str]]:
        rows = []
        for row in range(self.glossary_table.rowCount()):
            src = self.glossary_table.item(row, 0)
            dst = self.glossary_table.item(row, 1)
            rows.append([src.text() if src else "", dst.text() if dst else ""])
        return config.clean_glossary(rows)

    def _update_glossary_count(self) -> None:
        self.glossary_count.setText(f"共 {len(self._read_glossary())} 条有效术语（两边都填了才算）")

    # ------------------------------------------------------------------ 音色
    def _on_voice_provider(self, *args) -> None:
        """换了语音翻译服务：只显示这一家要填的东西，并说明各页哪些设置对它有效。"""
        provider = self.voice_provider_box.currentData() or "aliyun"
        self.cfg["voice_provider"] = provider
        self.azure_group.setVisible(provider == "azure")
        self.openai_group.setVisible(provider == "openai")
        self.voice_provider_hint.setText({
            "aliyun": "已在你的账号上实测可用。账号在下面的「阿里云百炼账号」里填；音色在「音色」页选。",
            "azure": "按微软官方文档接入，还没有在真实账号上验证过，第一次用请先不开播试一下。个人音色要先向微软申请开通；"
                     "「音色」页的三个选项、术语表、说话检测灵敏度只对阿里云有效。",
            "openai": "按 OpenAI 官方文档接入，还没有在真实账号上验证过，第一次用请先不开播试一下。它不能用你自己的音色；"
                      "「音色」页的选项、术语表、说话检测灵敏度只对阿里云有效。",
        }[provider])
        self.voice_provider_note.setVisible(provider != "aliyun")
        self.voice_provider_note.setText(
            f"现在语音翻译用的是「{voice_providers.NAMES[provider]}」，下面这三个选项只对阿里云有效。"
            "这家服务的音色请到「设置 → 语音翻译服务」里改。下方的英文音量仍然有效。"
        )
        self._update_usage()
        self._changed()

    def _build_voice_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setContentsMargins(0, 8, 0, 0)
        root.setSpacing(10)
        self.voice_provider_note = muted("")
        self.voice_provider_note.setStyleSheet(f"color:{theme.WARNING};")
        self.voice_provider_note.hide()
        root.addWidget(self.voice_provider_note)
        self.voice_group = QButtonGroup(self)

        def option(radio: QRadioButton, tip: str, extra: QWidget | None = None) -> QFrame:
            frame, layout = make_card()
            layout.addWidget(radio)
            layout.addWidget(muted(tip))
            if extra is not None:
                layout.addWidget(extra)
            self.voice_group.addButton(radio)
            return frame

        self.voice_clone = QRadioButton("实时克隆我的声音　·　最省事")
        self.voice_saved = QRadioButton("使用已创建好的音色　·　最稳定")
        self.voice_preset = QRadioButton("使用预设音色")
        self.voice_id_edit = QLineEdit(self.cfg["voice_id"])
        self.voice_id_edit.setPlaceholderText("粘贴音色 ID")
        self.voice_preset_edit = QLineEdit(self.cfg["voice_preset"])
        self.voice_preset_edit.setPlaceholderText("Tina")
        self.voice_preset_edit.setToolTip("一般不用手动填，从左边的列表里选就行。阿里云出了新音色、列表里还没有时，可以把名称填在这里。")
        self.voice_preset_box = QComboBox()
        self.voice_preset_box.setMinimumWidth(320)
        for value, name, about in protocol.PRESET_VOICES:
            self.voice_preset_box.addItem(f"{value} · {name} · {about}", value)
        self.voice_preset_box.addItem("其他（在右边手动填写名称）", "")
        self._sync_preset_box()
        self.voice_preset_box.activated.connect(self._pick_preset_voice)
        self.voice_preset_edit.textChanged.connect(self._sync_preset_box)
        # 在某个选项的输入框里打字，就自动选中那个选项
        self.voice_id_edit.textEdited.connect(lambda: self.voice_saved.setChecked(True))
        self.voice_preset_edit.textEdited.connect(lambda: self.voice_preset.setChecked(True))

        root.addWidget(option(
            self.voice_clone,
            "每次开始翻译时，模型用你开头说的话提取音色，之后的英文都用这个音色。开始后先在安静的环境里正常说几句，效果更稳定。",
        ))
        saved_extra = QWidget()
        saved_layout = QVBoxLayout(saved_extra)
        saved_layout.setContentsMargins(0, 0, 0, 0)
        saved_layout.setSpacing(8)
        record_row = QHBoxLayout()
        self.record_btn = QPushButton("● 录一段声音")
        self.record_btn.setObjectName("accent")
        self.record_btn.clicked.connect(self._toggle_record)
        self.preview_btn = QPushButton("▶ 试听")
        self.preview_btn.setEnabled(False)
        self.preview_btn.clicked.connect(self._preview_recording)
        self.create_voice_btn = QPushButton("用这段录音创建音色")
        self.create_voice_btn.setEnabled(False)
        self.create_voice_btn.clicked.connect(self._create_voice)
        self.record_level = QProgressBar()
        self.record_level.setRange(0, 100)
        self.record_level.setValue(0)
        self.record_level.setTextVisible(False)
        record_row.addWidget(self.record_btn)
        record_row.addWidget(self.preview_btn)
        record_row.addWidget(self.create_voice_btn)
        record_row.addWidget(self.record_level, 1)
        self.record_status = muted("")
        self._record_hint = (
            f"在安静的环境里点「录一段声音」，用平时直播的语气朗读下面这段话（10 到 20 秒，最长 {voice_enroll.MAX_SECONDS:.0f} 秒自动停）："
        )
        read_aloud = QLabel(voice_enroll.READ_ALOUD)
        read_aloud.setWordWrap(True)
        read_aloud.setObjectName("readAloud")
        saved_layout.addLayout(record_row)
        saved_layout.addWidget(self.record_status)
        saved_layout.addWidget(read_aloud)
        saved_layout.addLayout(field("音色 ID（创建成功后会自动填好，也可以手动粘贴）", self.voice_id_edit))
        root.addWidget(option(
            self.voice_saved,
            "用一段干净的录音创建固定音色。每场直播的声音完全一致，不受现场噪音影响。创建一次约 0.01 元。",
            saved_extra,
        ))
        preset_extra = QWidget()
        preset_row = QHBoxLayout(preset_extra)
        preset_row.setContentsMargins(0, 0, 0, 0)
        preset_row.addWidget(self.voice_preset_box, 3)
        preset_row.addWidget(self.voice_preset_edit, 1)
        root.addWidget(option(
            self.voice_preset,
            "不用自己的声音时选这个，从列表里挑一个。想先听听每个音色的效果，可以到阿里云百炼文档的「音色列表」页试听。",
            preset_extra,
        ))
        for radio, mode in ((self.voice_clone, "clone_once"), (self.voice_saved, "voice_id"), (self.voice_preset, "preset")):
            radio.setChecked(self.cfg["voice_mode"] == mode)
        if self.voice_group.checkedButton() is None:
            self.voice_clone.setChecked(True)
        for radio in (self.voice_clone, self.voice_saved, self.voice_preset):
            radio.toggled.connect(self._changed)
        self.voice_id_edit.textChanged.connect(self._changed)
        self.voice_preset_edit.textChanged.connect(self._changed)

        frame, layout = make_card("英文音量")
        gain_row = QHBoxLayout()
        self.gain_slider = QSlider(Qt.Horizontal)
        self.gain_slider.setRange(20, 300)
        self.gain_slider.setValue(int(round(float(self.cfg["output_gain"]) * 100)))
        self.gain_label = QLabel(f"{self.gain_slider.value()}%")
        self.gain_label.setMinimumWidth(48)
        self.gain_slider.valueChanged.connect(self._on_gain)
        gain_row.addWidget(self.gain_slider, 1)
        gain_row.addWidget(self.gain_label)
        layout.addLayout(gain_row)
        layout.addWidget(muted("拖动后立即生效，翻译进行中也可以调。只能克隆你本人的声音。"))
        root.addWidget(frame)
        root.addStretch(1)
        self._load_saved_recording()
        self._show_voice_state()
        return page

    def _sync_preset_box(self, *args) -> None:
        index = self.voice_preset_box.findData(self.voice_preset_edit.text().strip() or "Tina")
        self.voice_preset_box.setCurrentIndex(index if index >= 0 else self.voice_preset_box.count() - 1)

    def _pick_preset_voice(self, index: int) -> None:
        """从列表里选了一个预设音色：填进名称框，并切到「使用预设音色」。"""
        value = self.voice_preset_box.itemData(index)
        self.voice_preset.setChecked(True)
        if value:
            self.voice_preset_edit.setText(value)
        else:
            self.voice_preset_edit.setFocus()
        self._changed()

    def _load_saved_recording(self) -> None:
        """上次录的声音存在数据文件夹里，读回来，这样重启或更新之后还能试听。"""
        try:
            self._recording = voice_enroll.read_wav(config.voice_sample_path().read_bytes())
        except (OSError, ValueError):
            self._recording = None
        self.preview_btn.setEnabled(self._recording is not None)
        if self._recording is not None:
            self.record_btn.setText("● 重新录")

    def _save_recording(self) -> None:
        if not self._recording:
            return
        try:
            path = config.voice_sample_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(voice_enroll.build_wav(*self._recording))
        except OSError:
            pass  # 存不下来只影响以后试听，不影响创建和使用音色

    def _show_voice_state(self) -> None:
        """没在录音时这一行该显示什么：已经有音色就明确说可以直接用，免得以为要重新录。"""
        voice = self.voice_id_edit.text().strip()
        if voice:
            self._set_record_status(
                f"已有创建好的音色，可以直接使用，不用重新录：{voice}\n想换一个声音时，再点「重新录」并重新创建即可。", "live"
            )
        else:
            self._set_record_status(self._record_hint)

    # ------------------------------------------------------------------ 设置
    def _build_settings_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setContentsMargins(0, 8, 0, 0)
        root.setSpacing(10)

        frame, layout = make_card("语音翻译服务　·　用哪一家把你的中文翻成英文语音")
        self.voice_provider_box = QComboBox()
        for key, label in voice_providers.PROVIDERS:
            self.voice_provider_box.addItem(label, key)
        self.voice_provider_box.setCurrentIndex(max(0, self.voice_provider_box.findData(self.cfg["voice_provider"])))
        layout.addLayout(field("当前使用", self.voice_provider_box))
        self.voice_provider_hint = muted("")
        layout.addWidget(self.voice_provider_hint)

        self.azure_group = QWidget()
        azure_grid = QGridLayout(self.azure_group)
        azure_grid.setContentsMargins(0, 0, 0, 0)
        azure_grid.setHorizontalSpacing(12)
        azure_grid.setVerticalSpacing(10)
        self.azure_key_edit = QLineEdit(self.cfg["azure_key"])
        self.azure_key_edit.setEchoMode(QLineEdit.Password)
        self.azure_key_edit.setPlaceholderText("Azure 语音（Speech / AI Foundry）资源的密钥")
        self.azure_endpoint_edit = QLineEdit(self.cfg["azure_endpoint"])
        self.azure_endpoint_edit.setPlaceholderText("例如 https://你的资源名.cognitiveservices.azure.com/")
        self.azure_voice_edit = QLineEdit(self.cfg["azure_voice"])
        self.azure_voice_edit.setPlaceholderText("personal-voice")
        self.azure_voice_edit.setToolTip("personal-voice = 用你自己的声音说英文（需要先向微软申请开通个人音色）。没开通时可以填预置音色名，例如 en-US-AvaMultilingualNeural。")
        self.azure_llm_box = QCheckBox("使用带大模型的翻译（可选，不是所有区域都有）")
        self.azure_llm_box.setChecked(self.cfg["azure_llm"])
        azure_grid.addLayout(field("密钥 Key", self.azure_key_edit), 0, 0)
        azure_grid.addLayout(field("终结点 Endpoint（在 Azure 门户「密钥和终结点」里）", self.azure_endpoint_edit), 0, 1)
        azure_grid.addLayout(field("音色", self.azure_voice_edit), 1, 0)
        azure_grid.addWidget(self.azure_llm_box, 1, 1, Qt.AlignBottom)
        layout.addWidget(self.azure_group)

        self.openai_group = QWidget()
        openai_grid = QGridLayout(self.openai_group)
        openai_grid.setContentsMargins(0, 0, 0, 0)
        openai_grid.setHorizontalSpacing(12)
        openai_grid.setVerticalSpacing(10)
        self.openai_key_edit = QLineEdit(self.cfg["openai_key"])
        self.openai_key_edit.setEchoMode(QLineEdit.Password)
        self.openai_key_edit.setPlaceholderText("sk-…")
        self.openai_model_edit = QLineEdit(self.cfg["openai_model"])
        self.openai_model_edit.setPlaceholderText(voice_providers.OpenAIProtocol.DEFAULT_MODEL)
        self.openai_url_edit = QLineEdit(self.cfg["openai_url"])
        self.openai_url_edit.setPlaceholderText(voice_providers.OpenAIProtocol.DEFAULT_URL + "（一般留空）")
        openai_grid.addLayout(field("API Key", self.openai_key_edit), 0, 0)
        openai_grid.addLayout(field("模型（一般留空）", self.openai_model_edit), 0, 1)
        openai_grid.addLayout(field("接口地址（用中转服务时才填）", self.openai_url_edit), 1, 0, 1, 2)
        layout.addWidget(self.openai_group)
        for edit_box in (self.azure_key_edit, self.azure_endpoint_edit, self.azure_voice_edit,
                         self.openai_key_edit, self.openai_model_edit, self.openai_url_edit):
            edit_box.textChanged.connect(self._changed)
        self.azure_llm_box.toggled.connect(self._changed)
        self.voice_provider_box.currentIndexChanged.connect(self._on_voice_provider)
        root.addWidget(frame)

        frame, layout = make_card("阿里云百炼账号　·　语音翻译选阿里云时用；弹幕翻译选“阿里云千问”时也用它")
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        self.key_edit = QLineEdit(self.cfg["api_key"])
        self.key_edit.setEchoMode(QLineEdit.Password)
        self.key_edit.setPlaceholderText("sk-…")
        show_btn = QPushButton("显示")
        show_btn.setCheckable(True)
        show_btn.toggled.connect(
            lambda on: (
                self.key_edit.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password),
                show_btn.setText("隐藏" if on else "显示"),
            )
        )
        key_row = QHBoxLayout()
        key_row.addWidget(self.key_edit, 1)
        key_row.addWidget(show_btn)
        key_box = QWidget()
        key_box.setLayout(key_row)
        key_row.setContentsMargins(0, 0, 0, 0)
        self.workspace_edit = QLineEdit(self.cfg["workspace_id"])
        self.workspace_edit.setPlaceholderText("业务空间 ID")
        self.region_box = QComboBox()
        for label, value in REGIONS:
            self.region_box.addItem(label, value)
        self.region_box.setCurrentIndex(max(0, self.region_box.findData(self.cfg["region"])))
        self.model_box = QComboBox()
        self.model_box.setEditable(True)
        self.model_box.addItems(MODELS)
        self.model_box.setCurrentText(self.cfg["model"])
        self.endpoint_edit = QLineEdit(self.cfg["endpoint_override"])
        self.endpoint_edit.setPlaceholderText("一般留空")
        grid.addLayout(field("API Key", key_box), 0, 0)
        grid.addLayout(field("Workspace ID（业务空间 ID）", self.workspace_edit), 0, 1)
        grid.addLayout(field("地域", self.region_box), 1, 0)
        grid.addLayout(field("语音翻译模型", self.model_box), 1, 1)
        grid.addLayout(field("自定义语音服务地址", self.endpoint_edit), 2, 0)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        layout.addWidget(muted("API Key 和 Workspace ID 在阿里云百炼控制台获取，两者必须属于上面选择的同一个地域。"))
        root.addWidget(frame)

        root.addWidget(self._build_comment_service_card())

        frame, layout = make_card("弹幕连接")
        self.euler_edit = QLineEdit(self.cfg["euler_api_key"])
        self.euler_edit.setEchoMode(QLineEdit.Password)
        self.euler_edit.setPlaceholderText("可选，一般留空")
        layout.addLayout(field("EulerStream Key", self.euler_edit))
        layout.addWidget(muted("只有弹幕经常提示“限流”时才需要申请填写。"))
        root.addWidget(frame)

        frame, layout = make_card("快捷键")
        self.hotkey_box = QComboBox()
        self.hotkey_box.addItems(hotkeys.KEYS)
        self.hotkey_box.setCurrentText(self.cfg["passthrough_hotkey"] if self.cfg["passthrough_hotkey"] in hotkeys.KEYS else "F9")
        self.hotkey_box.currentTextChanged.connect(self._apply_hotkey)
        self.hotkey_box.currentTextChanged.connect(self._changed)
        self.hotkey_status = muted("")
        hotkey_row = QHBoxLayout()
        hotkey_row.addLayout(field("原声直通的快捷键", self.hotkey_box))
        hotkey_row.addWidget(self.hotkey_status, 1, Qt.AlignBottom)
        layout.addLayout(hotkey_row)
        alert_row = QHBoxLayout()
        self.alert_sound_box = QCheckBox("直播中翻译或弹幕断线时，响提示音提醒我")
        self.alert_sound_box.setChecked(self.cfg["alert_sound"])
        self.alert_sound_box.toggled.connect(self._changed)
        alert_test = QPushButton("试听提示音")
        alert_test.clicked.connect(self._beep)
        alert_row.addWidget(self.alert_sound_box, 1)
        alert_row.addWidget(alert_test)
        layout.addLayout(alert_row)
        layout.addWidget(muted("断线时窗口顶部还会出现红色提醒条、任务栏图标闪烁。提示音走电脑的默认播放设备，不会进直播。"))
        root.addWidget(frame)

        frame, layout = make_card("费用估算与创建音色（一般不用改）")
        advanced = QGridLayout()
        advanced.setHorizontalSpacing(12)
        self.price_in_edit = QLineEdit("" if not self.cfg["price_in"] else f"{self.cfg['price_in']:g}")
        self.price_in_edit.setPlaceholderText("自动")
        self.price_out_edit = QLineEdit("" if not self.cfg["price_out"] else f"{self.cfg['price_out']:g}")
        self.price_out_edit.setPlaceholderText("自动")
        self.voice_target_edit = QLineEdit(self.cfg["voice_target_model"])
        self.voice_target_edit.setPlaceholderText("留空 = 和语音翻译模型相同")
        advanced.addLayout(field("输入音频单价（元 / 百万 token）", self.price_in_edit), 0, 0)
        advanced.addLayout(field("输出音频单价（元 / 百万 token）", self.price_out_edit), 0, 1)
        advanced.addLayout(field("音色适用模型", self.voice_target_edit), 0, 2)
        layout.addLayout(advanced)
        self.price_hint = muted("")
        layout.addWidget(self.price_hint)
        root.addWidget(frame)
        for edit in (self.price_in_edit, self.price_out_edit, self.voice_target_edit):
            edit.textChanged.connect(self._changed)

        frame, layout = make_card("版本与更新")
        update_row = QHBoxLayout()
        self.version_label = QLabel(f"当前版本：{VERSION}")
        self.check_update_btn = QPushButton("检查更新")
        self.check_update_btn.clicked.connect(lambda: self._check_update(manual=True))
        self.install_update_btn = QPushButton("下载并安装")
        self.install_update_btn.setObjectName("accent")
        self.install_update_btn.clicked.connect(self._start_update)
        self.install_update_btn.hide()
        self.auto_update_box = QCheckBox("启动时自动检查更新")
        self.auto_update_box.setChecked(self.cfg["auto_check_update"])
        self.auto_update_box.toggled.connect(self._changed)
        update_row.addWidget(self.version_label)
        update_row.addWidget(self.check_update_btn)
        update_row.addWidget(self.install_update_btn)
        update_row.addStretch(1)
        update_row.addWidget(self.auto_update_box)
        layout.addLayout(update_row)
        self.update_progress = QProgressBar()
        self.update_progress.setRange(0, 100)
        self.update_progress.setTextVisible(False)
        self.update_progress.hide()
        layout.addWidget(self.update_progress)
        self.update_status = muted("更新时会下载安装包并覆盖安装，装完自动重新打开。设置、术语表和日志都会保留。")
        layout.addWidget(self.update_status)
        root.addWidget(frame)

        frame, layout = make_card("文件保存位置")
        self.data_dir_label = QLabel("")
        self.data_dir_label.setWordWrap(True)
        self.data_dir_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.data_dir_label)
        row = QHBoxLayout()
        change_btn = QPushButton("更改位置…")
        change_btn.setObjectName("accent")
        change_btn.clicked.connect(self._choose_data_dir)
        self.reset_dir_btn = QPushButton("恢复默认位置")
        self.reset_dir_btn.clicked.connect(lambda: self._move_data_dir(None))
        log_btn = QPushButton("打开日志文件夹")
        log_btn.clicked.connect(lambda: self._open_folder(config.log_dir()))
        cfg_btn = QPushButton("打开设置文件夹")
        cfg_btn.clicked.connect(lambda: self._open_folder(config.config_dir()))
        row.addWidget(change_btn)
        row.addWidget(self.reset_dir_btn)
        row.addWidget(log_btn)
        row.addWidget(cfg_btn)
        row.addStretch(1)
        layout.addLayout(row)
        self.data_dir_status = muted(
            "这里存的是设置、术语表、每场的中英文日志和下载的更新包。点「更改位置」可以搬到别的盘，已有的文件会一起搬过去。"
            "所有内容只保存在这台电脑上，不会上传。\n"
            "软件本身装在哪个盘是安装时选的：重新运行安装包，在选择安装位置那一步改成别的盘即可。"
        )
        layout.addWidget(self.data_dir_status)
        self._show_data_dir()
        root.addWidget(frame)
        root.addStretch(1)

        for edit in (self.key_edit, self.workspace_edit, self.endpoint_edit, self.euler_edit):
            edit.textChanged.connect(self._changed)
        self.region_box.currentIndexChanged.connect(self._changed)
        self.model_box.currentTextChanged.connect(self._changed)
        return page

    def _build_comment_service_card(self) -> QFrame:
        frame, layout = make_card("弹幕翻译用哪家服务")
        choose = QHBoxLayout()
        choose.setSpacing(12)
        self.provider_box = QComboBox()
        self.fallback_box = QComboBox()
        self.fallback_box.addItem("不使用备用", "")
        for key, name in comments.PROVIDERS:
            self.provider_box.addItem(name, key)
            self.fallback_box.addItem(name, key)
        self.provider_box.setCurrentIndex(max(0, self.provider_box.findData(self.cfg["comment_provider"])))
        self.fallback_box.setCurrentIndex(max(0, self.fallback_box.findData(self.cfg["comment_fallback"])))
        self.test_btn = QPushButton("测试翻译")
        self.test_btn.setObjectName("accent")
        self.test_btn.clicked.connect(self._test_translation)
        test_col = QVBoxLayout()
        test_col.addStretch(1)
        test_col.addWidget(self.test_btn)
        choose.addLayout(field("翻译服务", self.provider_box), 1)
        choose.addLayout(field("备用服务（主服务出错时自动切换）", self.fallback_box), 1)
        choose.addLayout(test_col)
        layout.addLayout(choose)
        self.test_status = muted("填好后点「测试翻译」，会用上面选的翻译服务翻一条示例评论，马上知道通不通。")
        layout.addWidget(self.test_status)
        self.name_mode_box = QComboBox()
        for key, label in comments.NAME_MODES:
            self.name_mode_box.addItem(label, key)
        self.name_mode_box.setCurrentIndex(max(0, self.name_mode_box.findData(self.cfg["name_mode"])))
        self.name_mode_box.currentIndexChanged.connect(self._changed)
        name_row = QHBoxLayout()
        name_row.addLayout(field("观众的名字", self.name_mode_box))
        name_row.addWidget(
            muted("机器翻译会把网名当成普通单词硬翻（比如 djob007 变成“工作”）。“智能”只翻 Mike、Brendan Jensen 这种像真人名的，其余保留原名。改完对之后新出现的名字生效。"),
            1, Qt.AlignBottom,
        )
        layout.addLayout(name_row)

        # 各家服务各自要填的内容：只显示当前选中的（主服务或备用）那几组
        self.provider_groups: dict[str, QWidget] = {}

        def group(key: str, title: str, tip: str) -> QGridLayout:
            box = QFrame()
            box.setObjectName("subcard")
            inner = QVBoxLayout(box)
            inner.setContentsMargins(12, 10, 12, 10)
            inner.setSpacing(8)
            head = QLabel(title)
            head.setObjectName("cardTitle")
            inner.addWidget(head)
            grid = QGridLayout()
            grid.setHorizontalSpacing(12)
            inner.addLayout(grid)
            inner.addWidget(muted(tip))
            layout.addWidget(box)
            self.provider_groups[key] = box
            return grid

        grid = group("aliyun", "阿里云千问", "使用上面“阿里云百炼账号”里的 API Key 和 Workspace ID。翻译自然，名字能转成中文，能判断提问。")
        self.text_model_edit = QLineEdit(self.cfg["text_model"])
        self.text_model_edit.setPlaceholderText("qwen3.5-flash")
        grid.addLayout(field("模型", self.text_model_edit), 0, 0)

        grid = group(
            "custom", "其他大模型",
            "任何兼容 OpenAI 接口的服务都可以。选一个预设会自动填好地址和推荐模型，你只需要填 Key（本地 Ollama 不用填）。效果和千问类似。",
        )
        self.preset_box = QComboBox()
        for key, (name, _, _) in comments.LLM_PRESETS.items():
            self.preset_box.addItem(name, key)
        self.preset_box.setCurrentIndex(max(0, self.preset_box.findData(self.cfg["llm_preset"])))
        self.preset_box.activated.connect(self._apply_preset)  # 只在用户亲手选的时候才覆盖地址和模型
        self.llm_url_edit = QLineEdit(self.cfg["llm_base_url"])
        self.llm_url_edit.setPlaceholderText("https://…/v1")
        self.llm_key_edit = QLineEdit(self.cfg["llm_api_key"])
        self.llm_key_edit.setEchoMode(QLineEdit.Password)
        self.llm_model_edit = QLineEdit(self.cfg["llm_model"])
        grid.addLayout(field("预设", self.preset_box), 0, 0)
        grid.addLayout(field("服务地址", self.llm_url_edit), 0, 1)
        grid.addLayout(field("API Key", self.llm_key_edit), 1, 0)
        grid.addLayout(field("模型", self.llm_model_edit), 1, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        grid = group(
            "tencent", "腾讯云机器翻译",
            "在腾讯云控制台开通“机器翻译”，再到“访问管理 → API 密钥”拿 SecretId 和 SecretKey。速度快，免费额度大；名字只能简单翻译，提问靠本地规则判断。",
        )
        self.tencent_id_edit = QLineEdit(self.cfg["tencent_secret_id"])
        self.tencent_key_edit = QLineEdit(self.cfg["tencent_secret_key"])
        self.tencent_key_edit.setEchoMode(QLineEdit.Password)
        self.tencent_region_box = QComboBox()
        self.tencent_region_box.setEditable(True)
        self.tencent_region_box.addItems(comments.TENCENT_REGIONS)
        self.tencent_region_box.setCurrentText(self.cfg["tencent_region"])
        grid.addLayout(field("SecretId", self.tencent_id_edit), 0, 0)
        grid.addLayout(field("SecretKey", self.tencent_key_edit), 0, 1)
        grid.addLayout(field("地域", self.tencent_region_box), 0, 2)

        grid = group(
            "baidu", "百度翻译",
            "在百度翻译开放平台开通“通用文本翻译”，拿到 APP ID 和密钥。免费档每秒只能请求 1 次，弹幕很多时会比其他服务慢。",
        )
        self.baidu_id_edit = QLineEdit(self.cfg["baidu_app_id"])
        self.baidu_secret_edit = QLineEdit(self.cfg["baidu_secret"])
        self.baidu_secret_edit.setEchoMode(QLineEdit.Password)
        grid.addLayout(field("APP ID", self.baidu_id_edit), 0, 0)
        grid.addLayout(field("密钥", self.baidu_secret_edit), 0, 1)

        group(
            "google_free", "谷歌翻译（免费接口）",
            "不用填任何东西。它是谷歌翻译网页版背后的接口，不是官方开放的，可能被限流或突然失效，建议只当备用。",
        )

        for edit in (self.text_model_edit, self.llm_url_edit, self.llm_key_edit, self.llm_model_edit,
                     self.tencent_id_edit, self.tencent_key_edit, self.baidu_id_edit, self.baidu_secret_edit):
            edit.textChanged.connect(self._changed)
        self.tencent_region_box.currentTextChanged.connect(self._changed)
        for box in (self.provider_box, self.fallback_box):
            box.currentIndexChanged.connect(self._show_provider_groups)
            box.currentIndexChanged.connect(self._changed)
        self._show_provider_groups()
        return frame

    def _quick_provider_chosen(self, *args) -> None:
        index = self.provider_box.findData(self.quick_provider_box.currentData())
        if index >= 0:
            self.provider_box.setCurrentIndex(index)  # 会触发保存，并立即对正在连接的弹幕生效
        self._autosave()

    def _show_provider_groups(self, *args) -> None:
        quick = self.quick_provider_box
        quick.blockSignals(True)
        quick.setCurrentIndex(max(0, quick.findData(self.provider_box.currentData())))
        quick.blockSignals(False)
        chosen = {self.provider_box.currentData(), self.fallback_box.currentData()}
        for key, box in self.provider_groups.items():
            box.setVisible(key in chosen)

    def _apply_preset(self, *args) -> None:
        _, url, model = comments.LLM_PRESETS[self.preset_box.currentData()]
        if url:
            self.llm_url_edit.setText(url)
            self.llm_model_edit.setText(model)
        self._changed()

    def _test_translation(self) -> None:
        self._autosave()
        provider = self.provider_box.currentData()
        cfg = dict(self.cfg)
        problem = comments.provider_problem(cfg, provider)
        if problem:
            self._set_test_status(f"{problem}，填好再测试。", False)
            return
        self.test_btn.setEnabled(False)
        self._set_test_status(f"正在用 {comments.PROVIDER_NAMES[provider]} 翻译示例评论 “Do you have it in blue?” …", None)

        def work() -> None:
            try:
                self._tester.done.emit("测试成功，翻译结果 → " + comments.test_translation(cfg, provider), True)
            except comments.TranslateError as exc:
                self._tester.done.emit(f"测试失败：{exc}", False)
            except Exception as exc:
                self._tester.done.emit(f"测试失败：{type(exc).__name__}: {exc}", False)

        threading.Thread(target=work, daemon=True).start()

    def _on_test_done(self, text: str, ok: bool) -> None:
        self.test_btn.setEnabled(True)
        self._set_test_status(text, ok)

    def _set_test_status(self, text: str, ok: bool | None) -> None:
        color = theme.MUTED if ok is None else (theme.SUCCESS if ok else theme.DANGER)
        self.test_status.setStyleSheet(f"color:{color};")
        self.test_status.setText(text)

    # ------------------------------------------------------------------ 文件保存位置
    def _show_data_dir(self) -> None:
        self.data_dir_label.setText("当前位置：" + config.data_dir_description())
        self.reset_dir_btn.setEnabled(config.custom_data_dir() is not None)

    def _choose_data_dir(self) -> None:
        start = str(config.custom_data_dir() or "")
        chosen = QFileDialog.getExistingDirectory(self, "选择保存设置和日志的文件夹", start)
        if chosen:
            self._move_data_dir(os.path.join(chosen, "LiveTranslator数据"))

    def _move_data_dir(self, target) -> None:
        if self.engine.is_running() or self.comment_engine.is_running() or self.recorder.is_recording():
            self.data_dir_status.setStyleSheet(f"color:{theme.WARNING};")
            self.data_dir_status.setText("请先停止翻译、断开弹幕，再更改保存位置。")
            return
        self._autosave()  # 先把当前的设置落盘，再搬
        try:
            config.move_data_dir(target)
        except config.DataDirError as exc:
            self.data_dir_status.setStyleSheet(f"color:{theme.DANGER};")
            self.data_dir_status.setText(str(exc))
            return
        self._autosave()  # 在新位置再存一次，确认能写
        self._show_data_dir()
        self.data_dir_status.setStyleSheet(f"color:{theme.SUCCESS};")
        self.data_dir_status.setText("已更改。设置和日志已经搬到新位置，以后都保存在这里。")

    # ------------------------------------------------------------------ 更新
    def _set_update_status(self, text: str, state: str = "idle") -> None:
        self.update_status.setStyleSheet(f"color:{theme.STATE_COLORS.get(state, theme.MUTED)};")
        self.update_status.setText(text)

    def _check_update(self, manual: bool) -> None:
        if self._updating:
            return
        if manual:
            self.check_update_btn.setEnabled(False)
            self._set_update_status("正在检查更新…", "connecting")

        def work() -> None:
            try:
                self._update.checked.emit(updater.fetch_latest(), "", manual)
            except updater.UpdateError as exc:
                self._update.checked.emit(None, str(exc), manual)
            except Exception as exc:
                self._update.checked.emit(None, f"检查更新失败：{type(exc).__name__}: {exc}", manual)

        threading.Thread(target=work, daemon=True).start()

    def _on_update_checked(self, release, error: str, manual: bool) -> None:
        self.check_update_btn.setEnabled(True)
        if release is None:
            if manual:  # 自动检查失败不打扰用户
                self._set_update_status(error, "fatal")
            return
        if updater.is_newer(release.version, VERSION):
            self._release = release
            size = f"（约 {release.size / 1048576:.0f} MB）" if release.size else ""
            self._set_update_status(f"发现新版本 {release.version}{size}，当前是 {VERSION}。", "warning")
            self.install_update_btn.setText(f"下载并安装 {release.version}")
            self.install_update_btn.show()
            self.update_btn.setText(f"有新版本 {release.version} · 点击更新")
            self.update_btn.show()
        else:
            self._release = None
            self.install_update_btn.hide()
            self.update_btn.hide()
            if manual:
                if updater.parse_version(VERSION) is None:
                    self._set_update_status(f"当前是开发版，没有版本号。最新发布的版本是 {release.version}。")
                else:
                    self._set_update_status(f"已经是最新版本（{VERSION}）。", "live")

    def _start_update(self) -> None:
        release = self._release
        if release is None or self._updating:
            return
        if self.engine.is_running() or self.comment_engine.is_running():
            answer = QMessageBox.question(
                self, APP_TITLE, "更新时软件会关闭并重新打开，正在进行的翻译和弹幕会中断。\n现在就更新吗？"
            )
            if answer != QMessageBox.Yes:
                return
        self._updating = True
        self.tabs.setCurrentWidget(self._settings_page)
        self.install_update_btn.setEnabled(False)
        self.check_update_btn.setEnabled(False)
        self.update_btn.setEnabled(False)
        self.update_progress.setValue(0)
        self.update_progress.show()
        self._set_update_status(f"正在下载 {release.version}…", "connecting")

        def work() -> None:
            try:
                path = updater.download(
                    release, progress=self._update.progress.emit, folder=config.cache_dir() / "update"
                )
                self._update.downloaded.emit(str(path))
            except updater.UpdateError as exc:
                self._update.failed.emit(str(exc))
            except Exception as exc:
                self._update.failed.emit(f"下载更新时出现意外错误：{type(exc).__name__}: {exc}")

        threading.Thread(target=work, daemon=True).start()

    def _on_update_progress(self, received: int, total: int) -> None:
        if total > 0:
            self.update_progress.setValue(min(100, int(received * 100 / total)))
            self._set_update_status(
                f"正在下载… {received / 1048576:.1f} / {total / 1048576:.1f} MB", "connecting"
            )

    def _on_update_failed(self, message: str) -> None:
        self._updating = False
        self.update_progress.hide()
        self.install_update_btn.setEnabled(True)
        self.check_update_btn.setEnabled(True)
        self.update_btn.setEnabled(True)
        self._set_update_status(message + f" 也可以到发布页手动下载：{updater.RELEASES_PAGE}", "fatal")

    def _on_update_downloaded(self, path: str) -> None:
        self.update_progress.setValue(100)
        self._set_update_status("下载完成，校验通过。正在启动安装，软件马上会关闭并自动重新打开…", "live")
        try:
            updater.launch_installer(path)
        except updater.UpdateError as exc:
            self._on_update_failed(str(exc))
            return
        self.close()
        QApplication.instance().quit()

    # ------------------------------------------------------------------ 保存与应用
    def _changed(self, *args) -> None:
        """任何输入变化都走这里：稍等片刻（等用户打完字）再自动保存。"""
        if getattr(self, "_loading", True):
            return
        self._save_timer.start(500)

    def _collect(self) -> dict:
        cfg = self.cfg
        cfg["api_key"] = self.key_edit.text().strip()
        cfg["workspace_id"] = self.workspace_edit.text().strip()
        cfg["region"] = self.region_box.currentData()
        cfg["model"] = self.model_box.currentText().strip() or MODELS[0]
        cfg["endpoint_override"] = self.endpoint_edit.text().strip()
        cfg["input_device"] = self.input_box.currentData() or ""
        cfg["output_device"] = self.output_box.currentData() or ""
        cfg["monitor_device"] = self.monitor_box.currentData() or ""
        cfg["glossary"] = self._read_glossary()
        cfg["voice_id"] = self.voice_id_edit.text().strip()
        cfg["voice_preset"] = self.voice_preset_edit.text().strip() or "Tina"
        if self.voice_saved.isChecked():
            cfg["voice_mode"] = "voice_id"
        elif self.voice_preset.isChecked():
            cfg["voice_mode"] = "preset"
        else:
            cfg["voice_mode"] = "clone_once"
        cfg["output_gain"] = self.gain_slider.value() / 100.0
        cfg["mic_boost"] = self.boost_slider.value() / 100.0
        cfg["alert_sound"] = self.alert_sound_box.isChecked()
        cfg["voice_provider"] = self.voice_provider_box.currentData() or "aliyun"
        cfg["azure_key"] = self.azure_key_edit.text().strip()
        cfg["azure_endpoint"] = self.azure_endpoint_edit.text().strip()
        cfg["azure_voice"] = self.azure_voice_edit.text().strip() or "personal-voice"
        cfg["azure_llm"] = self.azure_llm_box.isChecked()
        cfg["openai_key"] = self.openai_key_edit.text().strip()
        cfg["openai_url"] = self.openai_url_edit.text().strip()
        cfg["openai_model"] = self.openai_model_edit.text().strip()
        cfg["mic_sensitivity"] = self.sensitivity_box.currentData() or "standard"
        cfg["tiktok_username"] = self.username_edit.text().strip().lstrip("@")
        cfg["text_model"] = self.text_model_edit.text().strip() or "qwen3.5-flash"
        cfg["euler_api_key"] = self.euler_edit.text().strip()
        cfg["comment_provider"] = self.provider_box.currentData()
        cfg["comment_fallback"] = self.fallback_box.currentData()
        cfg["name_mode"] = self.name_mode_box.currentData()
        cfg["llm_preset"] = self.preset_box.currentData()
        cfg["llm_base_url"] = self.llm_url_edit.text().strip()
        cfg["llm_api_key"] = self.llm_key_edit.text().strip()
        cfg["llm_model"] = self.llm_model_edit.text().strip()
        cfg["tencent_secret_id"] = self.tencent_id_edit.text().strip()
        cfg["tencent_secret_key"] = self.tencent_key_edit.text().strip()
        cfg["tencent_region"] = self.tencent_region_box.currentText().strip() or "ap-guangzhou"
        cfg["baidu_app_id"] = self.baidu_id_edit.text().strip()
        cfg["baidu_secret"] = self.baidu_secret_edit.text().strip()
        cfg["auto_check_update"] = self.auto_update_box.isChecked()
        cfg.update(self._window_state())
        cfg["passthrough_hotkey"] = self.hotkey_box.currentText()
        cfg["voice_target_model"] = self.voice_target_edit.text().strip()
        cfg["price_in"] = self._number(self.price_in_edit.text())
        cfg["price_out"] = self._number(self.price_out_edit.text())
        return cfg

    @staticmethod
    def _number(text: str) -> float:
        try:
            value = float(text.strip().replace("，", ".").replace(",", "."))
        except ValueError:
            return 0.0
        return value if value > 0 else 0.0

    def _autosave(self) -> None:
        self._save_timer.stop()
        cfg = self._collect()
        try:
            config.save(cfg)
            self.saved_label.setText("✓ 已自动保存 " + time.strftime("%H:%M:%S"))
        except Exception as exc:
            self.saved_label.setText(f"保存失败：{exc}")
        self._update_glossary_count()
        self._update_usage()  # 单价或地域改了，费用估算马上跟着变
        self._update_translate_status()
        # 弹幕翻译：不用断开，直接换用新设置
        if self.comment_engine.is_running():
            self.comment_engine.update_cfg(cfg)
        self._update_banner()

    def _pending(self) -> tuple[bool, bool]:
        voice = self.engine.is_running() and session_signature(self.cfg) != self._applied_session
        comments = self.comment_engine.is_running() and self.cfg["euler_api_key"] != self._applied_euler
        return voice, comments

    def _update_banner(self) -> None:
        voice, comments = self._pending()
        if voice:
            self.banner_label.setText("你修改了术语表 / 音色 / 账号 / 翻译服务设置，但当前这场语音翻译还在用旧设置。应用时会重连，中断约一两秒。")
        elif comments:
            self.banner_label.setText("你修改了弹幕连接 Key，需要重新连接弹幕才能生效。")
        self.banner.setVisible(voice or comments)

    def _apply_now(self) -> None:
        self._autosave()
        voice, comments = self._pending()
        if voice and self.engine.reconfigure(self.cfg):
            self._applied_session = session_signature(self.cfg)
        if comments:
            self._restart_comments = True
            self.comment_engine.stop()
        self._update_banner()

    def _on_boost(self, value: int) -> None:
        self.boost_label.setText(f"{value}%")
        self.engine.set_mic_boost(value / 100.0)  # 立即生效
        self._changed()

    def _on_latency(self, last: float, average: float) -> None:
        self.latency_label.setText(f"延时：最近一句约 {last:.1f} 秒 · 平均 {average:.1f} 秒（从开口到出英文）")

    def _on_gain(self, value: int) -> None:
        self.gain_label.setText(f"{value}%")
        self.engine.set_gain(value / 100.0)  # 立即生效
        self._changed()

    # ------------------------------------------------------------------ 设备
    def _refresh_devices(self, rescan: bool) -> None:
        inputs, outputs = audio.list_devices(rescan=rescan)
        wanted = {
            "input": self.input_box.currentData() if self.input_box.count() else self.cfg["input_device"],
            "output": self.output_box.currentData() if self.output_box.count() else self.cfg["output_device"],
            "monitor": self.monitor_box.currentData() if self.monitor_box.count() else self.cfg["monitor_device"],
        }

        def fill(box: QComboBox, devices: list[dict], first_label: str, name: str) -> None:
            box.blockSignals(True)
            box.clear()
            box.addItem(first_label, "")
            for dev in devices:
                box.addItem(dev["name"], dev["name"])
            index = box.findData(name or "")
            if index < 0 and name:
                # 上次选的设备这会儿没接上（比如耳机还没插）：把它留在列表里，不能悄悄改回默认再存掉
                box.addItem(f"{name}（现在没接上）", name)
                index = box.count() - 1
            box.setCurrentIndex(index if index >= 0 else 0)
            box.blockSignals(False)

        fill(self.input_box, inputs, SYSTEM_DEFAULT, wanted["input"])
        fill(self.output_box, outputs, SYSTEM_DEFAULT, wanted["output"])
        fill(self.monitor_box, outputs, NO_MONITOR, wanted["monitor"])
        self._update_output_hint()
        if audio.sd is None:
            self._set_state("fatal", f"声卡组件加载失败：{audio.SD_ERROR}")

    def _update_output_hint(self, *args) -> None:
        name = self.output_box.currentData() or ""
        if name and audio.looks_like_virtual_cable(name):
            self.output_hint.hide()
        else:
            self.output_hint.setText("提示：现在英文会从上面选的设备直接播放，适合戴耳机测试。正式开播时请把「英文输出到」改成虚拟声卡 CABLE Input。")
            self.output_hint.show()

    # ------------------------------------------------------------------ 测试麦克风
    MIC_TEST_SECONDS = 30

    def _toggle_mic_test(self) -> None:
        if self.mic_tester.is_running():
            self._stop_mic_test()
            return
        if self.engine.is_running():
            self.mic_test_btn.setChecked(False)
            self._set_note("翻译进行中，音量条已经在显示麦克风的声音了。", self._state)
            return
        if self.recorder.is_recording():
            self.mic_test_btn.setChecked(False)
            return
        self._mic_test_peak = 0.0
        if not self.mic_tester.start(self.input_box.currentData() or ""):
            self.mic_test_btn.setChecked(False)
            return
        self.mic_test_btn.setChecked(True)
        self.mic_test_btn.setText("停止测试")
        self.input_box.setEnabled(False)
        self._mic_test_timer.start(self.MIC_TEST_SECONDS * 1000)
        self._set_note(f"正在测试麦克风：对着它说话，看音量条动不动（{self.MIC_TEST_SECONDS} 秒后自动停）", "connecting")

    def _stop_mic_test_quietly(self) -> None:
        """要开始翻译或录音了：停掉测试，不显示测试结论。"""
        if self.mic_tester.is_running():
            self._mic_test_timer.stop()
            self.mic_tester.stop()
            self.mic_test_btn.setChecked(False)
            self.mic_test_btn.setText("测试麦克风")

    def _stop_mic_test(self) -> None:
        if not self.mic_tester.is_running():
            return
        self._mic_test_timer.stop()
        self.mic_tester.stop()
        self.mic_test_btn.setChecked(False)
        self.mic_test_btn.setText("测试麦克风")
        self.input_box.setEnabled(not self.engine.is_running())
        blocks = self.mic_tester.blocks
        device = self.mic_tester.device or {}
        peak = self._mic_test_peak
        loudness = f"{20.0 * math.log10(peak):.0f} 分贝" if peak > 0 else "完全静音"
        # 这一行是给排查问题用的：遇到收不到声音时把它截图发出来，就能看出是哪一环的问题
        detail = (
            f"\n诊断信息：{device.get('name', '?')} · {device.get('rate', '?')}Hz · {device.get('channels', '?')} 声道 · "
            f"收到 {blocks} 块数据 · 最大音量 {loudness}"
        )
        self._mic_test_detail = detail
        if blocks == 0:
            self._set_note(
                "麦克风测试结束：设备打开了，但没有送来任何数据。可能被别的程序独占，或者设备已断开。"
                "请重新插拔麦克风，点「刷新设备」后再试。" + detail, "fatal",
            )
        elif self._mic_test_peak >= 0.02:
            self._set_note("麦克风测试结束：收音正常。" + detail, "live")
        elif self._mic_test_peak >= 0.002:
            self._set_note(
                "麦克风测试结束：收到了声音，但偏小。请离麦克风近一点，或到 Windows 声音设置里调大麦克风音量。" + detail, "warning"
            )
        else:
            self._set_note(
                "麦克风测试结束：设备在工作，但收到的是静音。请检查是否选对了麦克风、麦克风或发射器有没有开机和静音，"
                "以及 Windows 设置 → 隐私和安全性 → 麦克风 里是否允许桌面应用访问。" + detail, "fatal",
            )

    def _on_mic_test_level(self, rms: float) -> None:
        if self.mic_tester.is_running():
            rms = min(1.0, rms * self.boost_slider.value() / 100.0)  # 和翻译时一样算上放大倍数
            self._mic_test_peak = max(self._mic_test_peak, rms)
            self._on_level(rms)
        elif not self.engine.is_running():
            self._on_level(0.0)

    def _on_mic_test_failed(self, message: str) -> None:
        self._set_note(message, "fatal")

    # ------------------------------------------------------------------ 语音翻译
    def _toggle_run(self) -> None:
        if self.engine.is_running():
            self.start_btn.setEnabled(False)
            self.start_btn.setText("正在停止…")
            self.engine.stop()
            return
        self._autosave()
        cfg = self.cfg
        missing = voice_providers.problem(cfg)
        if missing:
            self.tabs.setCurrentWidget(self._settings_page)
            QMessageBox.information(self, APP_TITLE, missing)
            return
        if voice_providers.provider_of(cfg) == "aliyun" and cfg["voice_mode"] == "voice_id" and not cfg["voice_id"]:
            self.tabs.setCurrentWidget(self._voice_page)
            QMessageBox.information(self, APP_TITLE, "你选择了「使用已创建好的音色」，但还没有填音色 ID。")
            return
        self._stop_mic_test_quietly()  # 麦克风要让给翻译用
        self._started_at = time.monotonic()
        self.latency_label.setText("")
        self._applied_session = session_signature(cfg)
        self.engine.set_passthrough(self.passthrough_btn.isChecked())
        self.engine.start(cfg)
        self._set_running_ui(True)

    def _set_running_ui(self, running: bool) -> None:
        self.start_btn.setEnabled(True)
        self.start_btn.setText("停止翻译" if running else "开始翻译")
        self.start_btn.setProperty("running", running)
        self._repolish(self.start_btn)
        for widget in (self.input_box, self.output_box, self.monitor_box, self.refresh_btn, self.mic_test_btn):
            widget.setEnabled(not running)
            widget.setToolTip("翻译进行中不能换设备，停止后再改。" if running else "")
        if not running:
            self.monitor_box.setToolTip("选你的耳机，可以自己听到英文。不要选音箱，否则英文会被麦克风再收进去。")

    @staticmethod
    def _repolish(widget: QWidget) -> None:
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    def _on_passthrough(self, on: bool) -> None:
        self.engine.set_passthrough(on)
        self._update_passthrough_text()

    def _update_passthrough_text(self) -> None:
        key = self.hotkey_box.currentText()
        on = self.passthrough_btn.isChecked()
        self.passthrough_btn.setText(f"原声直通中 · 按 {key} 恢复" if on else f"原声直通  {key}")

    def _apply_hotkey(self, *args) -> None:
        """换快捷键立即生效：先试全局注册，不行就退回窗口内快捷键。"""
        key = self.hotkey_box.currentText()
        if self.hotkey.set_key(key):
            self._shortcut.setKey(QKeySequence())
            self.hotkey_status.setText(f"全局有效：切到 OBS 或其他窗口时按 {key} 也能切换。")
        else:
            self._shortcut.setKey(QKeySequence(key))
            reason = "这个键被其他程序占用了，" if hotkeys.SUPPORTED else ""
            self.hotkey_status.setText(f"{reason}目前只在本软件窗口处于最前面时按 {key} 才有效。可以换一个键试试。")
        self._update_passthrough_text()

    # ------------------------------------------------------------------ 服务器实际采用的音色
    def _on_voice_confirmed(self, requested: str, confirmed: str) -> None:
        """服务器回复了它实际采用的设置：把音色显示出来，和软件要求的对不上就明确提示。"""
        if voice_providers.provider_of(self.cfg) != "aliyun":
            self.voice_label.setText("")
            return
        if not confirmed:
            self.voice_label.setStyleSheet(f"color:{theme.MUTED};")
            self.voice_label.setText(f"音色：软件要求的是 {requested or '（未指定）'}，服务器的回复里没有写它采用了哪个。详情见日志。")
        elif requested and confirmed != requested:
            self.voice_label.setStyleSheet(f"color:{theme.WARNING};")
            self.voice_label.setText(f"音色不一致：软件要求的是 {requested}，但服务器实际采用的是 {confirmed}。")
        else:
            self.voice_label.setStyleSheet(f"color:{theme.MUTED};")
            self.voice_label.setText(f"音色：服务器已确认采用 {confirmed}")

    # ------------------------------------------------------------------ 用量
    def _on_usage(self, sent: float, received: float) -> None:
        self._usage = (sent, received)
        self._update_usage()

    def _update_usage(self) -> None:
        sent, received = self._usage
        price_in, price_out = protocol.prices(self.cfg)
        self.price_hint.setText(
            f"当前按 输入 {price_in:g} 元、输出 {price_out:g} 元 / 百万 token 估算。留空时按所选地域的 qwen3.5 公开价格自动取值，"
            "用其他模型时请填实际单价。估算只是参考，以阿里云账单为准。"
        )
        if sent <= 0 and received <= 0:
            self.usage_label.setText("")
            return
        if voice_providers.provider_of(self.cfg) != "aliyun":
            self.usage_label.setText(
                f"本场：已发送语音 {clock(sent)} · 译音 {clock(received)} · 费用请看 {voice_providers.NAMES[voice_providers.provider_of(self.cfg)].split(' · ')[0]} 的账单"
            )
            return
        cost = protocol.estimate_cost(self.cfg, sent, received)
        self.usage_label.setText(
            f"本场：已发送语音 {clock(sent)} · 译音 {clock(received)} · 估算费用 ¥{cost:.2f}（静音不计费，实际通常更低）"
        )

    # ------------------------------------------------------------------ 创建音色
    def _set_record_status(self, text: str, state: str = "idle") -> None:
        self.record_status.setStyleSheet(f"color:{theme.STATE_COLORS.get(state, theme.MUTED)};")
        self.record_status.setText(text)

    def _toggle_record(self) -> None:
        if self.recorder.is_recording():
            self.recorder.stop()
            return
        if self.engine.is_running():
            self._set_record_status("请先停止翻译，再录音。", "warning")
            return
        self.preview.stop()
        self._stop_mic_test_quietly()
        self.input_box.setEnabled(True)
        self._recording = None
        self.preview_btn.setEnabled(False)
        self.create_voice_btn.setEnabled(False)
        self.record_btn.setText("■ 停止录音")
        self._set_record_status("正在录音… 请朗读下面这段话", "live")
        self.recorder.start(self.input_box.currentData() or "")

    def _on_record_progress(self, seconds: float) -> None:
        if self.recorder.is_recording():
            self._set_record_status(f"正在录音 {seconds:.0f} / {voice_enroll.MAX_SECONDS:.0f} 秒… 请朗读下面这段话", "live")

    def _on_record_level(self, rms: float) -> None:
        self.record_level.setValue(level_percent(rms))

    def _on_record_failed(self, message: str) -> None:
        self.record_btn.setText("● 录一段声音")
        self._set_record_status(message, "fatal")

    def _on_record_finished(self, mono, rate: int) -> None:
        self.record_btn.setText("● 重新录")
        self._recording = (mono, rate)
        self.preview_btn.setEnabled(mono.size > 0)
        self._save_recording()
        problem = voice_enroll.check_recording(mono, rate)
        if problem:
            self.create_voice_btn.setEnabled(False)
            self._set_record_status(problem, "fatal")
            return
        self.create_voice_btn.setEnabled(True)
        seconds = mono.size / float(rate)
        self._set_record_status(f"录好了，共 {seconds:.1f} 秒。可以先点「试听」，满意后点「用这段录音创建音色」。", "live")

    def _preview_recording(self) -> None:
        if not self._recording:
            return
        mono, rate = self._recording
        try:
            self.preview.play(mono, rate, self.monitor_box.currentData() or "")
        except audio.AudioError as exc:
            self._set_record_status(str(exc), "fatal")

    def _create_voice(self) -> None:
        if not self._recording:
            return
        self._autosave()
        mono, rate = self._recording
        cfg = dict(self.cfg)
        wav = voice_enroll.build_wav(mono, rate)
        self.create_voice_btn.setEnabled(False)
        self.record_btn.setEnabled(False)
        self._set_record_status("正在上传并创建音色，大约需要十几秒…", "connecting")

        def work() -> None:
            try:
                self._enroller.done.emit(voice_enroll.create_voice(cfg, wav))
            except voice_enroll.EnrollError as exc:
                self._enroller.failed.emit(str(exc))
            except Exception as exc:
                self._enroller.failed.emit(f"创建音色时出现意外错误：{type(exc).__name__}: {exc}")

        threading.Thread(target=work, daemon=True).start()

    def _on_voice_created(self, voice: str) -> None:
        self.record_btn.setEnabled(True)
        self.voice_id_edit.setText(voice)
        self.voice_saved.setChecked(True)
        self._set_record_status(f"音色创建成功，已填好并选中：{voice}", "live")
        self._autosave()

    def _on_voice_failed(self, message: str) -> None:
        self.record_btn.setEnabled(True)
        self.create_voice_btn.setEnabled(self._recording is not None)
        self._set_record_status(message, "fatal")

    def _set_note(self, message: str, color_state: str = "idle") -> None:
        """只改状态那一行的文字和圆点颜色，不改语音翻译的状态（测试麦克风等用）。"""
        self.status_dot.setStyleSheet(f"color:{theme.STATE_COLORS.get(color_state, theme.MUTED)}; font-size:14pt;")
        self.status_label.setText(message)

    def _set_state(self, state: str, message: str) -> None:
        self._state = state
        self.status_dot.setStyleSheet(f"color:{theme.STATE_COLORS.get(state, theme.MUTED)}; font-size:14pt;")
        self.status_label.setText(message)
        short = {"idle": "未开始", "stopped": "已停止", "connecting": "连接中", "reconnecting": "重连中",
                 "live": "翻译中", "fatal": "出错"}.get(state, message)
        self._set_pill(self.voice_pill, "语音", state, short)

    def _on_status(self, state: str, message: str) -> None:
        previous = self._state
        self._set_state(state, message)
        if state == "reconnecting" and previous == "live":
            self._raise_alarm("voice", "语音翻译断开了，正在自动重连，这段时间观众听不到英文。")
        elif state == "fatal" and previous in ("live", "reconnecting"):
            self._raise_alarm("voice", "语音翻译已中断，需要处理后重新点「开始翻译」。")
        elif state in ("live", "stopped"):
            self._clear_alarm("voice")
        if state in ("stopped", "fatal"):
            self._set_running_ui(False)
            self.src_partial.setText("")
            self.tgt_partial.setText("")
            self.timer_label.setText("")
            self.voice_label.setText("")
            self._update_banner()
        if state == "fatal":
            QMessageBox.warning(self, APP_TITLE, message)

    def _on_notice(self, message: str) -> None:
        self.status_label.setText(message)

    def _on_text(self, side: str, text: str, final: bool) -> None:
        view, partial = (self.src_view, self.src_partial) if side == "src" else (self.tgt_view, self.tgt_partial)
        if not final:
            partial.setText(text[-200:])
            return
        partial.setText("")
        view.append(text)
        if view.document().blockCount() > 500:
            cursor = QTextCursor(view.document())
            cursor.movePosition(QTextCursor.Start)
            cursor.movePosition(QTextCursor.Down, QTextCursor.KeepAnchor, 100)
            cursor.removeSelectedText()
        view.moveCursor(QTextCursor.End)

    def _on_level(self, rms: float) -> None:
        self.level_bar.setValue(level_percent(rms))

    def _tick(self) -> None:
        if self.engine.is_running() and self._state in ("live", "reconnecting", "connecting"):
            elapsed = int(time.monotonic() - self._started_at)
            self.timer_label.setText(f"{elapsed // 3600:02d}:{elapsed % 3600 // 60:02d}:{elapsed % 60:02d}")

    def _clear_subtitles(self) -> None:
        self.src_view.clear()
        self.tgt_view.clear()

    def _open_folder(self, folder) -> None:
        os.makedirs(folder, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # ------------------------------------------------------------------ 弹幕
    def _toggle_comments(self) -> None:
        if self.comment_engine.is_running():
            self.comment_btn.setEnabled(False)
            self.comment_btn.setText("正在断开…")
            self.comment_engine.stop()
            return
        self._autosave()
        if not self.cfg["tiktok_username"]:
            self.username_edit.setFocus()
            QMessageBox.information(self, APP_TITLE, "请先填写你的 TikTok 用户名（不带 @）。")
            return
        self._start_comments()

    def _start_comments(self) -> None:
        self._applied_euler = self.cfg["euler_api_key"]
        self.comment_engine.start(self.cfg)
        self.comment_btn.setEnabled(True)
        self.comment_btn.setText("断开弹幕")
        self.comment_btn.setProperty("running", True)
        self._repolish(self.comment_btn)
        self.username_edit.setEnabled(False)
        self.username_edit.setToolTip("弹幕连接中不能改用户名，断开后再改。")

    def _update_translate_status(self, problem: str = "") -> None:
        """弹幕翻译这一行：说清楚现在有没有在翻译、用的哪家，没有的话是为什么。"""
        ready, text = comments.describe(self.cfg)
        if problem:
            ready, text = False, problem
        self.translate_status.setStyleSheet(f"color:{theme.MUTED if ready else theme.WARNING};")
        self.translate_status.setText(text)

    def _on_comment_status(self, state: str, message: str) -> None:
        if state == "warning":
            self._update_translate_status(message)
            return
        if state == "translating":
            self._update_translate_status()
            return
        was_live, self._comment_state = self._comment_state == "live", state
        if was_live and state in ("reconnecting", "fatal"):
            self._raise_alarm("comment", "弹幕断开了，暂时看不到新的弹幕。" + ("正在自动重连。" if state == "reconnecting" else ""))
        elif state in ("live", "stopped"):
            self._clear_alarm("comment")
        color = theme.STATE_COLORS.get(state, theme.MUTED)
        self.comment_status.setStyleSheet(f"color:{color};")
        self.comment_status.setText(message)
        short = {"connecting": "连接中", "reconnecting": "等待中", "live": "已连接",
                 "stopped": "未连接", "fatal": "出错"}.get(state, message)
        self._set_pill(self.comment_pill, "弹幕", state, short)
        if state in ("stopped", "fatal"):
            self.comment_btn.setEnabled(True)
            self.comment_btn.setText("连接弹幕")
            self.comment_btn.setProperty("running", False)
            self._repolish(self.comment_btn)
            self.username_edit.setEnabled(True)
            self.username_edit.setToolTip("")
            restart = self._restart_comments and state == "stopped"
            self._restart_comments = False
            if restart:
                QTimer.singleShot(300, self._restart_comments_now)
            self._update_banner()

    def _restart_comments_now(self) -> None:
        self.comment_engine.wait(3.0)
        if not self.comment_engine.is_running() and self.cfg["tiktok_username"]:
            self._start_comments()
            self._update_banner()

    def _add_pending(self, item: dict) -> None:
        who = f"{item['name_zh']} ({item['name']})" if item["name_zh"] else (item["name"] or "观众")
        text = item["text_zh"] if item["translated"] and item["text_zh"] else item["text"]
        self.pending_list.addItem(f"{who}：{text}")  # 列表项是纯文本，不会被当成 HTML
        while self.pending_list.count() > 50:
            self.pending_list.takeItem(0)
        self.pending_list.scrollToBottom()
        self._update_pending()

    def _answer_pending(self, item) -> None:
        self.pending_list.takeItem(self.pending_list.row(item))
        self._update_pending()

    def _clear_pending(self) -> None:
        self.pending_list.clear()
        self._update_pending()

    def _update_pending(self) -> None:
        count = self.pending_list.count()
        self.pending_title.setText(f"待回复的提问（{count}）· 回复完点一下划掉")
        self.pending_list.setFixedHeight(min(max(count, 1), 4) * 34 + 12)  # 最多露出 4 条，多了可以滚动
        self.pending_box.setVisible(count > 0)

    def _on_comment_item(self, item: dict) -> None:
        self._comments.append(item)
        if item["kind"] == "comment" and item["question"]:
            self._add_pending(item)
        if self.only_questions.isChecked() and not (item["kind"] == "comment" and item["question"]):
            return
        bar = self.comment_view.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 4
        self.comment_view.append(self._comment_html(item))
        if self.comment_view.document().blockCount() > 1200:
            self._render_comments()
        elif at_bottom:
            bar.setValue(bar.maximum())

    def _comment_html(self, item: dict) -> str:
        """评论内容来自陌生观众，全部转义后再显示。"""
        name = html.escape(item["name"] or "观众")
        name_zh = html.escape(item["name_zh"])
        if name_zh:
            who = f"<b style='color:{theme.ACCENT_HOVER};'>{name_zh}</b> <span style='color:{theme.MUTED};'>({name})</span>"
        else:
            who = f"<b style='color:{theme.ACCENT_HOVER};'>{name}</b>"
        if item["kind"] == "gift":
            return f"<div style='color:{theme.GIFT};'>🎁 {who} 送了 {html.escape(item['text'])}</div>"
        if item["kind"] == "follow":
            return f"<div style='color:{theme.GIFT};'>➕ {who} 关注了你</div>"
        original = html.escape(item["text"])
        if item["translated"] and item["text_zh"] != item["text"]:
            body = f"{html.escape(item['text_zh'])}<br><span style='color:{theme.MUTED}; font-size:10pt;'>{original}</span>"
        else:
            body = original
        if item["question"]:
            return (
                f"<table width='100%' cellpadding='6' cellspacing='0' bgcolor='{theme.QUESTION_BG}'><tr>"
                f"<td style='color:{theme.QUESTION_TEXT};'>❓ {who}：<b>{body}</b></td></tr></table>"
            )
        return f"<div>{who}：{body}</div>"

    def _render_comments(self, *args) -> None:
        only = self.only_questions.isChecked()
        rows = [
            self._comment_html(item)
            for item in self._comments
            if not only or (item["kind"] == "comment" and item["question"])
        ]
        self.comment_view.setHtml("".join(rows))
        bar = self.comment_view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _clear_comments(self) -> None:
        self._comments.clear()
        self.comment_view.clear()

    def closeEvent(self, event) -> None:
        self._autosave()
        self.hotkey.close()
        self.preview.stop()
        self.mic_tester.stop()
        self.phrase_maker.cancel()
        self.phrase_maker.wait(3.0)
        if self.recorder.is_recording():
            self.recorder.stop()
        if self.engine.is_running():
            self.engine.stop()
        if self.comment_engine.is_running():
            self.comment_engine.stop()
        self.engine.wait(4.0)
        self.comment_engine.wait(4.0)
        event.accept()
