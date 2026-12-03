"""主窗口。"""

from __future__ import annotations

import collections
import html
import os
import time

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFont, QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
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

from . import APP_TITLE, VERSION, audio, config
from .engine import CommentEngine, Engine

MODELS = [
    "qwen3.8-livetranslate-flash-realtime",
    "qwen3.5-livetranslate-flash-realtime",
]
REGIONS = [("新加坡（国际）", "singapore"), ("北京（中国内地）", "beijing")]
STATE_COLORS = {
    "idle": "#888888",
    "connecting": "#d48806",
    "live": "#1a7f37",
    "reconnecting": "#d48806",
    "stopped": "#888888",
    "fatal": "#cf222e",
}
SYSTEM_DEFAULT = "（系统默认）"
NO_MONITOR = "（不监听）"


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_TITLE}  {VERSION}")
        self.resize(1180, 720)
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

        tabs = QTabWidget()
        tabs.addTab(self._build_live_tab(), "直播翻译")
        tabs.addTab(self._build_glossary_tab(), "术语表")
        tabs.addTab(self._build_voice_tab(), "音色")
        tabs.addTab(self._build_settings_tab(), "设置")
        self.tabs = tabs
        self.setCentralWidget(tabs)

        self._clock = QTimer(self)
        self._clock.timeout.connect(self._tick)
        self._clock.start(1000)
        QShortcut(QKeySequence("F9"), self, activated=self.passthrough_btn.toggle)

        self._refresh_devices(rescan=False)
        self._set_state("idle", "未开始")
        if not self.cfg["api_key"] or not self.cfg["workspace_id"]:
            tabs.setCurrentIndex(3)

    # ------------------------------------------------------------------ 直播翻译
    def _build_live_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)

        devices = QGroupBox("声音设备")
        grid = QGridLayout(devices)
        self.input_box = QComboBox()
        self.output_box = QComboBox()
        self.monitor_box = QComboBox()
        self.refresh_btn = QPushButton("刷新设备")
        self.refresh_btn.clicked.connect(lambda: self._refresh_devices(rescan=True))
        grid.addWidget(QLabel("麦克风"), 0, 0)
        grid.addWidget(self.input_box, 0, 1)
        grid.addWidget(self.refresh_btn, 0, 2)
        grid.addWidget(QLabel("英文输出到"), 1, 0)
        grid.addWidget(self.output_box, 1, 1)
        self.output_hint = QLabel("")
        self.output_hint.setStyleSheet("color:#d48806;")
        grid.addWidget(self.output_hint, 1, 2)
        grid.addWidget(QLabel("同时监听"), 2, 0)
        grid.addWidget(self.monitor_box, 2, 1)
        grid.addWidget(QLabel("选耳机可以自己听到英文"), 2, 2)
        grid.setColumnStretch(1, 1)
        self.output_box.currentTextChanged.connect(self._update_output_hint)
        root.addWidget(devices)

        controls = QHBoxLayout()
        self.start_btn = QPushButton("开始翻译")
        self.start_btn.setMinimumHeight(48)
        big = QFont()
        big.setPointSize(13)
        big.setBold(True)
        self.start_btn.setFont(big)
        self.start_btn.clicked.connect(self._toggle_run)
        self.passthrough_btn = QPushButton("原声直通（F9）")
        self.passthrough_btn.setCheckable(True)
        self.passthrough_btn.setMinimumHeight(48)
        self.passthrough_btn.setToolTip("按下后暂停翻译，观众听到的是你的原声；再按一次恢复翻译。")
        self.passthrough_btn.toggled.connect(self._on_passthrough)
        controls.addWidget(self.start_btn, 3)
        controls.addWidget(self.passthrough_btn, 1)
        root.addLayout(controls)

        status = QHBoxLayout()
        self.status_dot = QLabel("●")
        self.status_label = QLabel("未开始")
        self.status_label.setWordWrap(True)
        self.timer_label = QLabel("")
        self.level_bar = QProgressBar()
        self.level_bar.setRange(0, 100)
        self.level_bar.setTextVisible(False)
        self.level_bar.setFixedWidth(160)
        self.level_bar.setToolTip("麦克风音量")
        status.addWidget(self.status_dot)
        status.addWidget(self.status_label, 1)
        status.addWidget(self.timer_label)
        status.addWidget(QLabel("麦克风"))
        status.addWidget(self.level_bar)
        root.addLayout(status)

        subtitles = QSplitter(Qt.Vertical)
        self.src_view, self.src_partial, top = self._subtitle_pane("你说的中文")
        self.tgt_view, self.tgt_partial, below = self._subtitle_pane("观众听到的英文")
        subtitles.addWidget(top)
        subtitles.addWidget(below)
        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(subtitles)
        splitter.addWidget(self._build_comment_pane())
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter, 1)

        bottom = QHBoxLayout()
        clear_btn = QPushButton("清空字幕")
        clear_btn.clicked.connect(self._clear_subtitles)
        log_btn = QPushButton("打开日志文件夹")
        log_btn.clicked.connect(self._open_logs)
        bottom.addStretch(1)
        bottom.addWidget(clear_btn)
        bottom.addWidget(log_btn)
        root.addLayout(bottom)
        return page

    def _build_comment_pane(self) -> QWidget:
        box = QGroupBox("直播间弹幕（自动翻成中文）")
        layout = QVBoxLayout(box)

        row = QHBoxLayout()
        self.username_edit = QLineEdit(self.cfg["tiktok_username"])
        self.username_edit.setPlaceholderText("TikTok 用户名，不带 @")
        self.comment_btn = QPushButton("连接弹幕")
        self.comment_btn.clicked.connect(self._toggle_comments)
        row.addWidget(QLabel("直播间"))
        row.addWidget(self.username_edit, 1)
        row.addWidget(self.comment_btn)
        layout.addLayout(row)

        self.comment_status = QLabel("未连接。可以在开播前先点连接，开播后会自动连上。")
        self.comment_status.setWordWrap(True)
        self.comment_status.setStyleSheet("color:#666666;")
        layout.addWidget(self.comment_status)

        self.comment_view = QTextBrowser()
        self.comment_view.setOpenLinks(False)
        font = QFont()
        font.setPointSize(12)
        self.comment_view.setFont(font)
        layout.addWidget(self.comment_view, 1)

        options = QHBoxLayout()
        self.only_questions = QCheckBox("只看提问")
        self.only_questions.toggled.connect(self._render_comments)
        clear_btn = QPushButton("清空弹幕")
        clear_btn.clicked.connect(self._clear_comments)
        options.addWidget(self.only_questions)
        options.addStretch(1)
        options.addWidget(clear_btn)
        layout.addLayout(options)
        return box

    def _subtitle_pane(self, title: str):
        box = QGroupBox(title)
        layout = QVBoxLayout(box)
        view = QTextEdit()
        view.setReadOnly(True)
        font = QFont()
        font.setPointSize(12)
        view.setFont(font)
        partial = QLabel("")
        partial.setWordWrap(True)
        partial.setStyleSheet("color:#888888;")
        partial.setFont(font)
        partial.setMinimumHeight(44)
        layout.addWidget(view, 1)
        layout.addWidget(partial)
        return view, partial, box

    # ------------------------------------------------------------------ 术语表
    def _build_glossary_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        tip = QLabel(
            "把不能翻错的词写在这里：左边填你说的中文，右边填固定的英文译法（品牌名、产品名、规格等）。\n"
            "建议控制在 1000 条以内。修改后点「保存」，下一次点「开始翻译」时生效。"
        )
        tip.setWordWrap(True)
        root.addWidget(tip)

        self.glossary_table = QTableWidget(0, 2)
        self.glossary_table.setHorizontalHeaderLabels(["中文（你说的）", "English（固定译法）"])
        self.glossary_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.glossary_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        root.addWidget(self.glossary_table, 1)
        for src, dst in self.cfg["glossary"]:
            self._add_glossary_row(src, dst)

        buttons = QHBoxLayout()
        add_btn = QPushButton("添加一行")
        add_btn.clicked.connect(lambda: self._add_glossary_row("", "", edit=True))
        del_btn = QPushButton("删除选中行")
        del_btn.clicked.connect(self._delete_glossary_rows)
        save_btn = QPushButton("保存")
        save_btn.clicked.connect(self._save_glossary)
        self.glossary_status = QLabel("")
        buttons.addWidget(add_btn)
        buttons.addWidget(del_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.glossary_status)
        buttons.addWidget(save_btn)
        root.addLayout(buttons)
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

    def _read_glossary(self) -> list[list[str]]:
        rows = []
        for row in range(self.glossary_table.rowCount()):
            src = self.glossary_table.item(row, 0)
            dst = self.glossary_table.item(row, 1)
            rows.append([src.text() if src else "", dst.text() if dst else ""])
        return config.clean_glossary(rows)

    def _save_glossary(self) -> None:
        self.glossary_table.setCurrentCell(-1, -1)  # 结束正在编辑的格子
        self.cfg["glossary"] = self._read_glossary()
        self._save()
        self.glossary_status.setText(f"已保存 {len(self.cfg['glossary'])} 条，下次开始翻译时生效")

    # ------------------------------------------------------------------ 音色
    def _build_voice_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        self.voice_group = QButtonGroup(self)

        self.voice_clone = QRadioButton("实时克隆我的声音（最省事）")
        clone_tip = QLabel(
            "每次开始翻译时，模型用你开头说的话提取音色，之后的英文都用这个音色。\n"
            "开播前先在安静的环境里正常说几句话，效果更稳定。"
        )
        self.voice_saved = QRadioButton("使用已创建好的音色（最稳定）")
        saved_row = QHBoxLayout()
        self.voice_id_edit = QLineEdit(self.cfg["voice_id"])
        self.voice_id_edit.setPlaceholderText("粘贴音色 ID")
        saved_row.addWidget(QLabel("音色 ID"))
        saved_row.addWidget(self.voice_id_edit, 1)
        saved_tip = QLabel(
            "先在阿里云百炼用一段干净的录音创建音色，得到一个音色 ID 填到这里。\n"
            "每场直播的音色完全一致，不受现场噪音影响。创建方法见使用说明。"
        )
        self.voice_preset = QRadioButton("使用预设音色")
        preset_row = QHBoxLayout()
        self.voice_preset_edit = QLineEdit(self.cfg["voice_preset"])
        self.voice_preset_edit.setPlaceholderText("Tina")
        preset_row.addWidget(QLabel("音色名称"))
        preset_row.addWidget(self.voice_preset_edit, 1)
        preset_tip = QLabel("不用自己的声音时选这个。默认是 Tina，其他名称见阿里云的音色列表。")

        for button, mode in ((self.voice_clone, "clone_once"), (self.voice_saved, "voice_id"), (self.voice_preset, "preset")):
            self.voice_group.addButton(button)
            button.setChecked(self.cfg["voice_mode"] == mode)
        if self.voice_group.checkedButton() is None:
            self.voice_clone.setChecked(True)

        for tip in (clone_tip, saved_tip, preset_tip):
            tip.setWordWrap(True)
            tip.setStyleSheet("color:#666666; margin-left:22px;")

        root.addWidget(self.voice_clone)
        root.addWidget(clone_tip)
        root.addSpacing(10)
        root.addWidget(self.voice_saved)
        root.addLayout(saved_row)
        root.addWidget(saved_tip)
        root.addSpacing(10)
        root.addWidget(self.voice_preset)
        root.addLayout(preset_row)
        root.addWidget(preset_tip)
        root.addSpacing(10)

        gain_row = QHBoxLayout()
        self.gain_slider = QSlider(Qt.Horizontal)
        self.gain_slider.setRange(20, 300)
        self.gain_slider.setValue(int(round(float(self.cfg["output_gain"]) * 100)))
        self.gain_label = QLabel("")
        self.gain_slider.valueChanged.connect(lambda v: self.gain_label.setText(f"{v}%"))
        self.gain_label.setText(f"{self.gain_slider.value()}%")
        gain_row.addWidget(QLabel("英文音量"))
        gain_row.addWidget(self.gain_slider, 1)
        gain_row.addWidget(self.gain_label)
        root.addLayout(gain_row)

        note = QLabel("只能克隆你本人的声音。修改后下一次点「开始翻译」时生效。")
        note.setStyleSheet("color:#666666;")
        root.addWidget(note)
        root.addStretch(1)
        return page

    # ------------------------------------------------------------------ 设置
    def _build_settings_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        form = QFormLayout()

        self.key_edit = QLineEdit(self.cfg["api_key"])
        self.key_edit.setEchoMode(QLineEdit.Password)
        self.key_edit.setPlaceholderText("sk-…")
        show_btn = QPushButton("显示")
        show_btn.setCheckable(True)
        show_btn.toggled.connect(
            lambda on: self.key_edit.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password)
        )
        key_row = QHBoxLayout()
        key_row.addWidget(self.key_edit, 1)
        key_row.addWidget(show_btn)
        form.addRow("API Key", key_row)

        self.workspace_edit = QLineEdit(self.cfg["workspace_id"])
        self.workspace_edit.setPlaceholderText("业务空间 ID")
        form.addRow("Workspace ID", self.workspace_edit)

        self.region_box = QComboBox()
        for label, value in REGIONS:
            self.region_box.addItem(label, value)
        self.region_box.setCurrentIndex(max(0, self.region_box.findData(self.cfg["region"])))
        form.addRow("地域", self.region_box)

        self.model_box = QComboBox()
        self.model_box.setEditable(True)
        self.model_box.addItems(MODELS)
        self.model_box.setCurrentText(self.cfg["model"])
        form.addRow("模型", self.model_box)

        self.endpoint_edit = QLineEdit(self.cfg["endpoint_override"])
        self.endpoint_edit.setPlaceholderText("一般留空")
        form.addRow("自定义服务地址", self.endpoint_edit)

        self.text_model_edit = QLineEdit(self.cfg["text_model"])
        self.text_model_edit.setPlaceholderText("qwen3.5-flash")
        form.addRow("弹幕翻译模型", self.text_model_edit)

        self.euler_edit = QLineEdit(self.cfg["euler_api_key"])
        self.euler_edit.setEchoMode(QLineEdit.Password)
        self.euler_edit.setPlaceholderText("可选，一般留空")
        form.addRow("弹幕连接 Key", self.euler_edit)
        root.addLayout(form)

        tip = QLabel(
            "API Key 和 Workspace ID 在阿里云百炼控制台获取，两者必须属于上面选择的同一个地域。"
            "语音翻译和弹幕翻译共用这一个 Key。\n"
            "「弹幕连接 Key」是 EulerStream 的 Key，只有弹幕经常提示限流时才需要申请填写。\n"
            "这些信息只保存在这台电脑上，不会上传到别处。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#666666;")
        root.addWidget(tip)

        row = QHBoxLayout()
        self.settings_status = QLabel("")
        save_btn = QPushButton("保存设置")
        save_btn.clicked.connect(self._save_settings_clicked)
        row.addStretch(1)
        row.addWidget(self.settings_status)
        row.addWidget(save_btn)
        root.addLayout(row)
        root.addStretch(1)
        return page

    # ------------------------------------------------------------------ 逻辑
    def _refresh_devices(self, rescan: bool) -> None:
        inputs, outputs = audio.list_devices(rescan=rescan)
        chosen = {
            "input": self.input_box.currentData() if self.input_box.count() else self.cfg["input_device"],
            "output": self.output_box.currentData() if self.output_box.count() else self.cfg["output_device"],
            "monitor": self.monitor_box.currentData() if self.monitor_box.count() else self.cfg["monitor_device"],
        }

        def fill(box: QComboBox, devices: list[dict], first_label: str, wanted: str) -> None:
            box.blockSignals(True)
            box.clear()
            box.addItem(first_label, "")
            for dev in devices:
                box.addItem(dev["name"], dev["name"])
            index = box.findData(wanted or "")
            box.setCurrentIndex(index if index >= 0 else 0)
            box.blockSignals(False)

        fill(self.input_box, inputs, SYSTEM_DEFAULT, chosen["input"])
        fill(self.output_box, outputs, SYSTEM_DEFAULT, chosen["output"])
        fill(self.monitor_box, outputs, NO_MONITOR, chosen["monitor"])
        self._update_output_hint()
        if audio.sd is None:
            self._set_state("fatal", f"声卡组件加载失败：{audio.SD_ERROR}")

    def _update_output_hint(self) -> None:
        name = self.output_box.currentData() or ""
        if name and audio.looks_like_virtual_cable(name):
            self.output_hint.setText("")
        else:
            self.output_hint.setText("开播时请选虚拟声卡（CABLE Input）")

    def _collect(self) -> dict:
        cfg = self.cfg
        cfg["api_key"] = self.key_edit.text().strip()
        cfg["workspace_id"] = self.workspace_edit.text().strip()
        cfg["region"] = self.region_box.currentData()
        cfg["model"] = self.model_box.currentText().strip()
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

    def _save(self) -> None:
        try:
            config.save(self.cfg)
        except Exception as exc:
            QMessageBox.warning(self, APP_TITLE, f"设置保存失败：{exc}")

    def _save_settings_clicked(self) -> None:
        self._collect()
        self._save()
        self.settings_status.setText("已保存")

    def _toggle_run(self) -> None:
        if self.engine.is_running():
            self.start_btn.setEnabled(False)
            self.start_btn.setText("正在停止…")
            self.engine.stop()
            return
        cfg = self._collect()
        self._save()
        if not cfg["api_key"] or (not cfg["workspace_id"] and not cfg["endpoint_override"]):
            self.tabs.setCurrentIndex(3)
            QMessageBox.information(self, APP_TITLE, "请先填写 API Key 和 Workspace ID，然后点「保存设置」。")
            return
        if cfg["voice_mode"] == "voice_id" and not cfg["voice_id"]:
            self.tabs.setCurrentIndex(2)
            QMessageBox.information(self, APP_TITLE, "你选择了「使用已创建好的音色」，但还没有填音色 ID。")
            return
        self._started_at = time.monotonic()
        self.engine.set_passthrough(self.passthrough_btn.isChecked())
        self.engine.start(cfg)
        self._set_running_ui(True)

    def _set_running_ui(self, running: bool) -> None:
        self.start_btn.setEnabled(True)
        self.start_btn.setText("停止翻译" if running else "开始翻译")
        for widget in (self.input_box, self.output_box, self.monitor_box, self.refresh_btn):
            widget.setEnabled(not running)

    def _on_passthrough(self, on: bool) -> None:
        self.engine.set_passthrough(on)
        self.passthrough_btn.setText("原声直通中（F9 恢复翻译）" if on else "原声直通（F9）")
        self.passthrough_btn.setStyleSheet("background:#d48806; color:white;" if on else "")

    def _set_state(self, state: str, message: str) -> None:
        self._state = state
        self.status_dot.setStyleSheet(f"color:{STATE_COLORS.get(state, '#888888')}; font-size:18px;")
        self.status_label.setText(message)

    def _on_status(self, state: str, message: str) -> None:
        self._set_state(state, message)
        if state in ("stopped", "fatal"):
            self._set_running_ui(False)
            self.src_partial.setText("")
            self.tgt_partial.setText("")
            self.timer_label.setText("")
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

    def _open_logs(self) -> None:
        folder = config.log_dir()
        os.makedirs(folder, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # ------------------------------------------------------------------ 弹幕
    def _toggle_comments(self) -> None:
        if self.comment_engine.is_running():
            self.comment_btn.setEnabled(False)
            self.comment_btn.setText("正在断开…")
            self.comment_engine.stop()
            return
        cfg = self._collect()
        self._save()
        if not cfg["tiktok_username"]:
            QMessageBox.information(self, APP_TITLE, "请先填写你的 TikTok 用户名（不带 @）。")
            return
        self.comment_engine.start(cfg)
        self.comment_btn.setText("断开弹幕")
        self.username_edit.setEnabled(False)

    def _on_comment_status(self, state: str, message: str) -> None:
        color = {"live": "#1a7f37", "fatal": "#cf222e", "warning": "#d48806", "reconnecting": "#d48806"}.get(state, "#666666")
        self.comment_status.setStyleSheet(f"color:{color};")
        self.comment_status.setText(message)
        if state in ("stopped", "fatal"):
            self.comment_btn.setEnabled(True)
            self.comment_btn.setText("连接弹幕")
            self.username_edit.setEnabled(True)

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
        who = f"<b>{name_zh}</b> <span style='color:#888888;'>({name})</span>" if name_zh else f"<b>{name}</b>"
        if item["kind"] == "gift":
            return f"<div style='color:#8250df;'>🎁 {who} 送了 {html.escape(item['text'])}</div>"
        if item["kind"] == "follow":
            return f"<div style='color:#8250df;'>➕ {who} 关注了你</div>"
        original = html.escape(item["text"])
        if item["translated"] and item["text_zh"] != item["text"]:
            body = f"{html.escape(item['text_zh'])}<br><span style='color:#888888; font-size:10pt;'>{original}</span>"
        else:
            body = original
        if item["question"]:
            return (
                "<table width='100%' cellpadding='4' cellspacing='0' bgcolor='#fff3bf'><tr>"
                f"<td style='color:#000000;'>❓ {who}：<b>{body}</b></td></tr></table>"
            )
        return f"<div>{who}：{body}</div>"

    def _render_comments(self) -> None:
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
        self._collect()
        self._save()
        if self.engine.is_running():
            self.engine.stop()
        if self.comment_engine.is_running():
            self.comment_engine.stop()
        self.engine.wait(4.0)
        self.comment_engine.wait(4.0)
        event.accept()
