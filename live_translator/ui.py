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
import os
import time

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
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

from . import APP_TITLE, VERSION, audio, config, theme
from .engine import CommentEngine, Engine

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
    "target_language", "glossary", "voice_mode", "voice_preset", "voice_id",
)


def session_signature(cfg: dict) -> tuple:
    return tuple(
        tuple(map(tuple, cfg[key])) if key == "glossary" else cfg[key] for key in VOICE_SESSION_KEYS
    )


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
        self.comment_engine = CommentEngine(self)
        self.comment_engine.status.connect(self._on_comment_status)
        self.comment_engine.item.connect(self._on_comment_item)
        self._comments: collections.deque[dict] = collections.deque(maxlen=400)
        self._started_at = 0.0
        self._state = "idle"
        self._applied_session = session_signature(self.cfg)
        self._applied_euler = self.cfg["euler_api_key"]
        self._restart_comments = False

        root = QWidget()
        root.setObjectName("root")
        outer = QVBoxLayout(root)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(10)
        outer.addLayout(self._build_header())
        outer.addWidget(self._build_banner())

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self._build_live_tab(), "直播")
        self.tabs.addTab(self._build_glossary_tab(), "术语表")
        self.tabs.addTab(self._build_voice_tab(), "音色")
        self.tabs.addTab(self._build_settings_tab(), "设置")
        outer.addWidget(self.tabs, 1)
        self.setCentralWidget(root)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self._autosave)
        self._clock = QTimer(self)
        self._clock.timeout.connect(self._tick)
        self._clock.start(1000)
        QShortcut(QKeySequence("F9"), self, activated=self.passthrough_btn.toggle)

        self._refresh_devices(rescan=False)
        self._set_state("idle", "未开始")
        self._set_pill(self.comment_pill, "弹幕", "idle", "未连接")
        self._loading = False
        if not self.cfg["api_key"] or not self.cfg["workspace_id"]:
            self.tabs.setCurrentIndex(3)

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
        row.addWidget(self.saved_label)
        row.addSpacing(8)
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
        self.passthrough_btn = QPushButton("原声直通  F9")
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
        self.level_bar.setTextVisible(False)
        level_row.addWidget(level_caption)
        level_row.addWidget(self.level_bar, 1)
        status_box.addLayout(status_row)
        status_box.addLayout(level_row)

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
        for box in (self.input_box, self.output_box, self.monitor_box):
            box.setMinimumWidth(160)
            box.currentIndexChanged.connect(self._changed)
        self.output_box.currentIndexChanged.connect(self._update_output_hint)
        devices.addLayout(field("麦克风", self.input_box), 1)
        devices.addLayout(field("英文输出到（开播选 CABLE Input）", self.output_box), 1)
        devices.addLayout(field("同时监听（选耳机）", self.monitor_box), 1)
        refresh_col = QVBoxLayout()
        refresh_col.addStretch(1)
        refresh_col.addWidget(self.refresh_btn)
        devices.addLayout(refresh_col)
        control_layout.addLayout(devices)
        self.output_hint = muted("")
        self.output_hint.setStyleSheet(f"color:{theme.WARNING};")
        control_layout.addWidget(self.output_hint)
        root.addWidget(control)

        # 字幕 + 弹幕
        subtitles = QSplitter(Qt.Vertical)
        self.src_view, self.src_partial, top = self._subtitle_pane("你说的中文", "开始翻译后，你说的话会显示在这里")
        self.tgt_view, self.tgt_partial, below = self._subtitle_pane("观众听到的英文", "翻译出来的英文会显示在这里")
        subtitles.addWidget(top)
        subtitles.addWidget(below)
        subtitles.setChildrenCollapsible(False)
        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(subtitles)
        splitter.addWidget(self._build_comment_pane())
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 6)
        root.addWidget(splitter, 1)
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

        self.comment_view = QTextBrowser()
        self.comment_view.setOpenLinks(False)
        self.comment_view.setPlaceholderText("观众的评论会显示在这里：名字和内容都翻成中文，提问会高亮")
        layout.addWidget(self.comment_view, 1)

        options = QHBoxLayout()
        self.only_questions = QCheckBox("只看提问")
        self.only_questions.toggled.connect(self._render_comments)
        clear_subs = QPushButton("清空字幕")
        clear_subs.clicked.connect(self._clear_subtitles)
        clear_btn = QPushButton("清空弹幕")
        clear_btn.clicked.connect(self._clear_comments)
        options.addWidget(self.only_questions)
        options.addStretch(1)
        options.addWidget(clear_subs)
        options.addWidget(clear_btn)
        layout.addLayout(options)
        return frame

    # ------------------------------------------------------------------ 术语表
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
    def _build_voice_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setContentsMargins(0, 8, 0, 0)
        root.setSpacing(10)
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
        # 在某个选项的输入框里打字，就自动选中那个选项
        self.voice_id_edit.textEdited.connect(lambda: self.voice_saved.setChecked(True))
        self.voice_preset_edit.textEdited.connect(lambda: self.voice_preset.setChecked(True))

        root.addWidget(option(
            self.voice_clone,
            "每次开始翻译时，模型用你开头说的话提取音色，之后的英文都用这个音色。开始后先在安静的环境里正常说几句，效果更稳定。",
        ))
        root.addWidget(option(
            self.voice_saved,
            "先在阿里云百炼用一段干净的录音创建音色，把得到的音色 ID 填到下面。每场直播的声音完全一致，不受现场噪音影响。",
            self.voice_id_edit,
        ))
        root.addWidget(option(
            self.voice_preset,
            "不用自己的声音时选这个。默认是 Tina，其他名称见阿里云的音色列表。",
            self.voice_preset_edit,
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
        return page

    # ------------------------------------------------------------------ 设置
    def _build_settings_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setContentsMargins(0, 8, 0, 0)
        root.setSpacing(10)

        frame, layout = make_card("阿里云百炼账号　·　语音翻译和弹幕翻译共用")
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
        self.text_model_edit = QLineEdit(self.cfg["text_model"])
        self.text_model_edit.setPlaceholderText("qwen3.5-flash")
        self.endpoint_edit = QLineEdit(self.cfg["endpoint_override"])
        self.endpoint_edit.setPlaceholderText("一般留空")
        grid.addLayout(field("API Key", key_box), 0, 0)
        grid.addLayout(field("Workspace ID（业务空间 ID）", self.workspace_edit), 0, 1)
        grid.addLayout(field("地域", self.region_box), 1, 0)
        grid.addLayout(field("语音翻译模型", self.model_box), 1, 1)
        grid.addLayout(field("弹幕翻译模型", self.text_model_edit), 2, 0)
        grid.addLayout(field("自定义语音服务地址", self.endpoint_edit), 2, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        layout.addWidget(muted("API Key 和 Workspace ID 在阿里云百炼控制台获取，两者必须属于上面选择的同一个地域。"))
        root.addWidget(frame)

        frame, layout = make_card("弹幕连接")
        self.euler_edit = QLineEdit(self.cfg["euler_api_key"])
        self.euler_edit.setEchoMode(QLineEdit.Password)
        self.euler_edit.setPlaceholderText("可选，一般留空")
        layout.addLayout(field("EulerStream Key", self.euler_edit))
        layout.addWidget(muted("只有弹幕经常提示“限流”时才需要申请填写。"))
        root.addWidget(frame)

        frame, layout = make_card("文件")
        row = QHBoxLayout()
        log_btn = QPushButton("打开日志文件夹")
        log_btn.clicked.connect(lambda: self._open_folder(config.log_dir()))
        cfg_btn = QPushButton("打开设置文件夹")
        cfg_btn.clicked.connect(lambda: self._open_folder(config.config_dir()))
        row.addWidget(log_btn)
        row.addWidget(cfg_btn)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addWidget(muted("所有修改都会自动保存在这台电脑上，不会上传到别处。每场翻译的中英文记录保存在日志文件夹。"))
        root.addWidget(frame)
        root.addStretch(1)

        for edit in (self.key_edit, self.workspace_edit, self.text_model_edit, self.endpoint_edit, self.euler_edit):
            edit.textChanged.connect(self._changed)
        self.region_box.currentIndexChanged.connect(self._changed)
        self.model_box.currentTextChanged.connect(self._changed)
        return page

    # ------------------------------------------------------------------ 保存与应用
    def _changed(self, *args) -> None:
        """任何输入变化都走这里：稍等片刻（等用户打完字）再自动保存。"""
        if self._loading:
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
        cfg["tiktok_username"] = self.username_edit.text().strip().lstrip("@")
        cfg["text_model"] = self.text_model_edit.text().strip() or "qwen3.5-flash"
        cfg["euler_api_key"] = self.euler_edit.text().strip()
        return cfg

    def _autosave(self) -> None:
        self._save_timer.stop()
        cfg = self._collect()
        try:
            config.save(cfg)
            self.saved_label.setText("✓ 已自动保存 " + time.strftime("%H:%M:%S"))
        except Exception as exc:
            self.saved_label.setText(f"保存失败：{exc}")
        self._update_glossary_count()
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
            self.banner_label.setText("你修改了术语表 / 音色 / 账号设置，但当前这场语音翻译还在用旧设置。应用时会重连，中断约一两秒。")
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

    # ------------------------------------------------------------------ 语音翻译
    def _toggle_run(self) -> None:
        if self.engine.is_running():
            self.start_btn.setEnabled(False)
            self.start_btn.setText("正在停止…")
            self.engine.stop()
            return
        self._autosave()
        cfg = self.cfg
        if not cfg["api_key"] or (not cfg["workspace_id"] and not cfg["endpoint_override"]):
            self.tabs.setCurrentIndex(3)
            QMessageBox.information(self, APP_TITLE, "请先在「设置」里填写 API Key 和 Workspace ID。")
            return
        if cfg["voice_mode"] == "voice_id" and not cfg["voice_id"]:
            self.tabs.setCurrentIndex(2)
            QMessageBox.information(self, APP_TITLE, "你选择了「使用已创建好的音色」，但还没有填音色 ID。")
            return
        self._started_at = time.monotonic()
        self._applied_session = session_signature(cfg)
        self.engine.set_passthrough(self.passthrough_btn.isChecked())
        self.engine.start(cfg)
        self._set_running_ui(True)

    def _set_running_ui(self, running: bool) -> None:
        self.start_btn.setEnabled(True)
        self.start_btn.setText("停止翻译" if running else "开始翻译")
        self.start_btn.setProperty("running", running)
        self._repolish(self.start_btn)
        for widget in (self.input_box, self.output_box, self.monitor_box, self.refresh_btn):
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
        self.passthrough_btn.setText("原声直通中 · 按 F9 恢复" if on else "原声直通  F9")

    def _set_state(self, state: str, message: str) -> None:
        self._state = state
        self.status_dot.setStyleSheet(f"color:{theme.STATE_COLORS.get(state, theme.MUTED)}; font-size:14pt;")
        self.status_label.setText(message)
        short = {"idle": "未开始", "stopped": "已停止", "connecting": "连接中", "reconnecting": "重连中",
                 "live": "翻译中", "fatal": "出错"}.get(state, message)
        self._set_pill(self.voice_pill, "语音", state, short)

    def _on_status(self, state: str, message: str) -> None:
        self._set_state(state, message)
        if state in ("stopped", "fatal"):
            self._set_running_ui(False)
            self.src_partial.setText("")
            self.tgt_partial.setText("")
            self.timer_label.setText("")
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
        self.level_bar.setValue(max(0, min(100, int(rms * 400))))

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

    def _on_comment_status(self, state: str, message: str) -> None:
        color = theme.STATE_COLORS.get(state, theme.MUTED)
        self.comment_status.setStyleSheet(f"color:{color};")
        self.comment_status.setText(message)
        if state != "warning":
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

    def _on_comment_item(self, item: dict) -> None:
        self._comments.append(item)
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
        if self.engine.is_running():
            self.engine.stop()
        if self.comment_engine.is_running():
            self.comment_engine.stop()
        self.engine.wait(4.0)
        self.comment_engine.wait(4.0)
        event.accept()
