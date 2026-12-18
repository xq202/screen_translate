"""PyQt6 settings dialog for Screen Translate."""

from __future__ import annotations

import sys

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QKeySequence
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QPushButton,
    QSlider,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .config import DEFAULT_SHORTCUT, AppConfig
from .desktop import (
    TRIGGER_DESKTOP_ID,
    DesktopPaths,
    KdeShortcutBlocker,
    apply_global_shortcut,
    create_launchers,
    find_shortcut_conflicts,
    get_launcher_status,
    open_system_shortcuts_settings,
    read_kde_live_shortcut,
    remove_desktop_launcher,
    validate_shortcut,
)
from .local_translator import is_local_engine_available
from .ocr import list_available_languages
from .translator import TranslationError, list_models


class ShortcutRecorderEdit(QKeySequenceEdit):
    """Single-combo key sequence recorder that pauses KDE global shortcuts while focused."""

    def __init__(self, blocker: KdeShortcutBlocker, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._blocker = blocker
        self.setMaximumSequenceLength(1)
        self.editingFinished.connect(self._blocker.unblock)

    def focusInEvent(self, event) -> None:
        self._blocker.block()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:
        self._blocker.unblock()
        super().focusOutEvent(event)

    def portable_text(self) -> str:
        return self.keySequence().toString(QKeySequence.SequenceFormat.PortableText).strip()


class SettingsDialog(QDialog):
    """Configuration dialog for Ollama, OCR, global shortcuts, and desktop launchers."""

    config_saved = pyqtSignal(object)

    def __init__(self, config: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._config = config
        self._initial_shortcut = config.shortcut
        self._shortcut_blocker = KdeShortcutBlocker()
        self.setWindowTitle("Cài đặt Screen Translate")
        self.setMinimumWidth(540)
        self._build_ui()
        self._populate_from_config()
        if self._config.translation_engine == "ollama":
            self._refresh_models(silent=True)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        self._tabs = QTabWidget(self)
        self._tabs.addTab(self._build_translation_tab(), "Dịch && OCR")
        self._tabs.addTab(self._build_shortcut_launcher_tab(), "Phím tắt && Icon")
        root.addWidget(self._tabs)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _build_translation_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self._engine_combo = QComboBox()
        self._engine_combo.addItem("Local tích hợp (Offline đa ngôn ngữ)", "local")
        self._engine_combo.addItem("Online (Google Translate / API)", "online")
        self._engine_combo.addItem("Ollama (Server cục bộ)", "ollama")
        self._engine_combo.currentIndexChanged.connect(self._update_engine_ui)
        form.addRow("Engine dịch:", self._engine_combo)

        self._local_engine_status = QLabel("")
        self._local_engine_status.setWordWrap(True)
        self._local_engine_status.setStyleSheet("color: #64748B; font-size: 11px;")
        form.addRow("", self._local_engine_status)

        self._online_group = QWidget(page)
        online_root = QVBoxLayout(self._online_group)
        online_root.setContentsMargins(0, 0, 0, 0)
        online_root.setSpacing(6)

        online_provider_form = QFormLayout()
        online_provider_form.setContentsMargins(0, 0, 0, 0)
        online_provider_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self._online_provider_combo = QComboBox()
        self._online_provider_combo.addItem("Google Translate (Miễn phí, không cần key)", "google")
        self._online_provider_combo.addItem(
            "OpenAI-compatible API (OpenAI / Gemini / DeepSeek...)",
            "openai_compat",
        )
        self._online_provider_combo.currentIndexChanged.connect(self._update_engine_ui)
        online_provider_form.addRow("Dịch vụ Online:", self._online_provider_combo)
        online_root.addLayout(online_provider_form)

        self._online_api_fields = QWidget(self._online_group)
        online_api_form = QFormLayout(self._online_api_fields)
        online_api_form.setContentsMargins(0, 0, 0, 0)
        online_api_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self._online_api_url = QLineEdit()
        self._online_api_url.setPlaceholderText("https://api.openai.com/v1")
        online_api_form.addRow("API URL:", self._online_api_url)

        self._online_api_key = QLineEdit()
        self._online_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self._online_api_key.setPlaceholderText("sk-...")
        self._online_api_key.textChanged.connect(self._update_engine_ui)
        online_api_form.addRow("API Key:", self._online_api_key)

        self._online_model = QLineEdit()
        self._online_model.setPlaceholderText("gpt-4o-mini")
        self._online_model.textChanged.connect(self._update_engine_ui)
        online_api_form.addRow("Model API:", self._online_model)
        online_root.addWidget(self._online_api_fields)
        form.addRow(self._online_group)

        self._ollama_group = QWidget(page)
        ollama_form = QFormLayout(self._ollama_group)
        ollama_form.setContentsMargins(0, 0, 0, 0)
        ollama_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self._ollama_url = QLineEdit()
        self._ollama_url.setPlaceholderText("http://localhost:11434")
        ollama_form.addRow("Ollama URL:", self._ollama_url)

        model_row = QHBoxLayout()
        self._model_combo = QComboBox()
        self._model_combo.setEditable(True)
        self._model_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._btn_refresh = QPushButton("Tải model")
        self._btn_refresh.clicked.connect(lambda: self._refresh_models(silent=False))
        model_row.addWidget(self._model_combo, 1)
        model_row.addWidget(self._btn_refresh)
        ollama_form.addRow("Ollama Model:", model_row)

        self._model_status = QLabel("")
        self._model_status.setStyleSheet("color: #64748B; font-size: 11px;")
        ollama_form.addRow("", self._model_status)
        form.addRow(self._ollama_group)

        self._source_lang = QComboBox()
        self._source_lang.setEditable(True)
        self._source_lang.addItems(
            [
                "Auto",
                "English",
                "Vietnamese",
                "Chinese (Simplified)",
                "Chinese (Traditional)",
                "Japanese",
                "Korean",
                "French",
                "German",
                "Spanish",
                "Russian",
                "Thai",
                "Indonesian",
                "Portuguese",
                "Italian",
            ]
        )
        form.addRow("Dịch từ ngôn ngữ:", self._source_lang)

        self._target_lang = QComboBox()
        self._target_lang.setEditable(True)
        self._target_lang.addItems(
            [
                "Vietnamese",
                "English",
                "Chinese (Simplified)",
                "Chinese (Traditional)",
                "Japanese",
                "Korean",
                "French",
                "German",
                "Spanish",
                "Russian",
                "Thai",
                "Indonesian",
                "Portuguese",
                "Italian",
            ]
        )
        form.addRow("Dịch sang ngôn ngữ:", self._target_lang)

        self._ocr_lang = QComboBox()
        self._ocr_lang.setEditable(True)
        installed = list_available_languages(self._config.tessdata_dir)
        mixed_presets = [
            f"{lang}+eng"
            for lang in ("chi_sim", "chi_tra", "jpn", "kor", "vie")
            if lang in installed and "eng" in installed
        ]
        presets = list(dict.fromkeys([*installed, *mixed_presets]))
        if presets:
            self._ocr_lang.addItems(presets)
        else:
            self._ocr_lang.addItems(["eng", "chi_sim", "chi_tra", "jpn", "kor", "vie"])
        form.addRow("Ngôn ngữ OCR:", self._ocr_lang)

        ocr_hint = QLabel(
            f"Đã cài tessdata: {', '.join(installed) if installed else 'chưa tìm thấy'}. "
            "Cài thêm trên Fedora: sudo dnf install tesseract-langpack-vie"
        )
        ocr_hint.setWordWrap(True)
        ocr_hint.setStyleSheet("color: #64748B; font-size: 11px;")
        form.addRow("", ocr_hint)

        self._backend_combo = QComboBox()
        backends = (
            ["auto", "win32", "qt"]
            if sys.platform == "win32"
            else ["auto", "spectacle", "grim", "gnome-screenshot", "qt"]
        )
        self._backend_combo.addItems(backends)
        form.addRow("Capture Backend:", self._backend_combo)

        opacity_row = QHBoxLayout()
        self._opacity_slider = QSlider(Qt.Orientation.Horizontal)
        self._opacity_slider.setRange(55, 100)
        self._opacity_val = QLabel("94%")
        self._opacity_slider.valueChanged.connect(
            lambda v: self._opacity_val.setText(f"{v}%")
        )
        opacity_row.addWidget(self._opacity_slider, 1)
        opacity_row.addWidget(self._opacity_val)
        form.addRow("Độ mờ nền bản dịch:", opacity_row)

        self._upscale_spin = QDoubleSpinBox()
        self._upscale_spin.setRange(1.0, 3.0)
        self._upscale_spin.setSingleStep(0.5)
        form.addRow("OCR Upscale:", self._upscale_spin)

        self._timeout_spin = QSpinBox()
        self._timeout_spin.setRange(10, 300)
        self._timeout_spin.setSuffix(" giây")
        form.addRow("Timeout mạng:", self._timeout_spin)

        self._custom_prompt = QLineEdit()
        self._custom_prompt.setPlaceholderText("VD: Dịch tự nhiên, giữ nguyên thuật ngữ IT")
        form.addRow("Ghi chú prompt:", self._custom_prompt)

        layout.addLayout(form)
        layout.addStretch(1)
        return page

    def _build_shortcut_launcher_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setSpacing(12)

        # --- Section 1: Global Shortcut ---
        shortcut_group = QGroupBox("Phím tắt toàn cục", page)
        sg_layout = QVBoxLayout(shortcut_group)

        rec_row = QHBoxLayout()
        self._shortcut_edit = ShortcutRecorderEdit(self._shortcut_blocker, shortcut_group)
        self._shortcut_edit.keySequenceChanged.connect(self._on_shortcut_edited)

        self._btn_record = QPushButton("Ghi phím", shortcut_group)
        self._btn_record.clicked.connect(self._focus_shortcut_recorder)

        self._btn_default_shortcut = QPushButton("Mặc định", shortcut_group)
        self._btn_default_shortcut.clicked.connect(
            lambda: self._shortcut_edit.setKeySequence(QKeySequence(DEFAULT_SHORTCUT))
        )

        self._btn_clear_shortcut = QPushButton("Xóa", shortcut_group)
        self._btn_clear_shortcut.clicked.connect(self._shortcut_edit.clear)

        rec_row.addWidget(self._shortcut_edit, 1)
        rec_row.addWidget(self._btn_record)
        rec_row.addWidget(self._btn_default_shortcut)
        rec_row.addWidget(self._btn_clear_shortcut)
        sg_layout.addLayout(rec_row)

        self._shortcut_info_label = QLabel("")
        self._shortcut_info_label.setWordWrap(True)
        self._shortcut_info_label.setStyleSheet("color: #64748B; font-size: 11px;")
        sg_layout.addWidget(self._shortcut_info_label)

        action_row = QHBoxLayout()
        self._btn_apply_shortcut = QPushButton("Áp dụng phím tắt ngay", shortcut_group)
        self._btn_apply_shortcut.clicked.connect(self._apply_shortcut_now)

        self._btn_open_sys_shortcuts = QPushButton("Mở phím tắt hệ thống", shortcut_group)
        self._btn_open_sys_shortcuts.clicked.connect(self._open_system_shortcuts)
        self._btn_open_sys_shortcuts.setVisible(sys.platform != "win32")

        action_row.addWidget(self._btn_apply_shortcut)
        action_row.addWidget(self._btn_open_sys_shortcuts)
        action_row.addStretch(1)
        sg_layout.addLayout(action_row)

        self._shortcut_status_label = QLabel("")
        self._shortcut_status_label.setWordWrap(True)
        self._shortcut_status_label.setStyleSheet("color: #64748B; font-size: 11px;")
        sg_layout.addWidget(self._shortcut_status_label)

        layout.addWidget(shortcut_group)

        # --- Section 2: Launcher & Autostart ---
        launcher_group = QGroupBox("Icon khởi chạy & Tự khởi động", page)
        lg_layout = QVBoxLayout(launcher_group)

        menu_label = (
            "Start Menu (Windows Programs)"
            if sys.platform == "win32"
            else "Menu ứng dụng (~/.local/share/applications)"
        )
        self._chk_menu = QCheckBox(menu_label, launcher_group)
        self._chk_menu.setChecked(True)
        self._badge_menu = QLabel("", launcher_group)

        self._chk_desktop = QCheckBox("Màn hình Desktop", launcher_group)
        self._chk_desktop.setChecked(True)
        self._badge_desktop = QLabel("", launcher_group)

        self._chk_autostart = QCheckBox("Tự khởi động nền khi đăng nhập (Autostart)", launcher_group)
        self._badge_autostart = QLabel("", launcher_group)

        for chk, badge in (
            (self._chk_menu, self._badge_menu),
            (self._chk_desktop, self._badge_desktop),
            (self._chk_autostart, self._badge_autostart),
        ):
            row = QHBoxLayout()
            row.addWidget(chk, 1)
            row.addWidget(badge)
            lg_layout.addLayout(row)

        btn_row = QHBoxLayout()
        self._btn_create_launchers = QPushButton("Tạo / Cập nhật icon khởi chạy", launcher_group)
        self._btn_create_launchers.clicked.connect(self._create_launchers_now)

        self._btn_remove_desktop = QPushButton("Xóa icon Desktop", launcher_group)
        self._btn_remove_desktop.clicked.connect(self._remove_desktop_icon_now)

        btn_row.addWidget(self._btn_create_launchers)
        btn_row.addWidget(self._btn_remove_desktop)
        btn_row.addStretch(1)
        lg_layout.addLayout(btn_row)

        self._launcher_status_label = QLabel("")
        self._launcher_status_label.setWordWrap(True)
        self._launcher_status_label.setStyleSheet("color: #64748B; font-size: 11px;")
        lg_layout.addWidget(self._launcher_status_label)

        layout.addWidget(launcher_group)
        layout.addStretch(1)
        return page

    def _focus_shortcut_recorder(self) -> None:
        self._shortcut_edit.setFocus(Qt.FocusReason.MouseFocusReason)
        self._shortcut_info_label.setText("Hãy nhấn tổ hợp phím mong muốn (ví dụ: Meta+Shift+T)...")
        self._shortcut_info_label.setStyleSheet("color: #4F46E5; font-size: 11px;")

    def _on_shortcut_edited(self, _seq: QKeySequence) -> None:
        text = self._shortcut_edit.portable_text()
        if not text:
            self._shortcut_info_label.setText("Phím tắt đang để trống (tắt phím tắt toàn cục).")
            self._shortcut_info_label.setStyleSheet("color: #64748B; font-size: 11px;")
            return

        valid, norm_or_err = validate_shortcut(text)
        if not valid:
            self._shortcut_info_label.setText(norm_or_err)
            self._shortcut_info_label.setStyleSheet("color: #DC2626; font-size: 11px;")
            return

        conflicts = find_shortcut_conflicts(norm_or_err)
        if conflicts:
            self._shortcut_info_label.setText(
                "Cảnh báo trùng phím tắt hệ thống: " + "; ".join(conflicts)
            )
            self._shortcut_info_label.setStyleSheet("color: #D97706; font-size: 11px;")
        else:
            self._shortcut_info_label.setText(f"Phím tắt hợp lệ: {norm_or_err} (chưa thấy xung đột).")
            self._shortcut_info_label.setStyleSheet("color: #16A34A; font-size: 11px;")

    def _apply_shortcut_now(self) -> None:
        raw = self._shortcut_edit.portable_text()
        valid, norm_or_err = validate_shortcut(raw)
        if not valid:
            self._shortcut_status_label.setText(norm_or_err)
            self._shortcut_status_label.setStyleSheet("color: #DC2626; font-size: 11px;")
            return

        self._config.shortcut = norm_or_err
        self._config.save()
        self._initial_shortcut = norm_or_err
        self._shortcut_edit.setKeySequence(QKeySequence(norm_or_err))

        ok, msg = apply_global_shortcut(norm_or_err)
        self._shortcut_status_label.setText(msg)
        self._shortcut_status_label.setStyleSheet(
            f"color: {'#16A34A' if ok else '#DC2626'}; font-size: 11px;"
        )
        if ok:
            self.config_saved.emit(self._config)

    def _open_system_shortcuts(self) -> None:
        ok, msg = open_system_shortcuts_settings()
        self._shortcut_status_label.setText(msg)
        self._shortcut_status_label.setStyleSheet(
            f"color: {'#16A34A' if ok else '#DC2626'}; font-size: 11px;"
        )

    def _set_badge(self, label: QLabel, exists: bool) -> None:
        if exists:
            label.setText("✓ Đã tạo")
            label.setStyleSheet("color: #16A34A; font-size: 11px; font-weight: 600;")
        else:
            label.setText("Chưa tạo")
            label.setStyleSheet("color: #64748B; font-size: 11px;")

    def _refresh_launcher_status(self) -> None:
        status = get_launcher_status()
        self._set_badge(self._badge_menu, status.menu_exists)
        self._set_badge(self._badge_desktop, status.desktop_exists)
        self._set_badge(self._badge_autostart, status.autostart_exists)
        self._chk_autostart.setChecked(status.autostart_exists)
        self._btn_remove_desktop.setEnabled(status.desktop_exists)

    def _create_launchers_now(self) -> None:
        created = create_launchers(
            create_menu=self._chk_menu.isChecked(),
            create_desktop=self._chk_desktop.isChecked(),
            enable_autostart=self._chk_autostart.isChecked(),
        )
        self._refresh_launcher_status()
        paths_text = "\n".join(f"• {p}" for p in created)
        self._launcher_status_label.setText(f"Đã tạo / cập nhật:\n{paths_text}")
        self._launcher_status_label.setStyleSheet("color: #16A34A; font-size: 11px;")

    def _remove_desktop_icon_now(self) -> None:
        removed = remove_desktop_launcher()
        self._refresh_launcher_status()
        if removed:
            self._launcher_status_label.setText("Đã xóa icon trên màn hình Desktop.")
            self._launcher_status_label.setStyleSheet("color: #64748B; font-size: 11px;")

    def _update_engine_ui(self) -> None:
        engine = str(self._engine_combo.currentData() or "local")
        is_ollama = engine == "ollama"
        is_online = engine == "online"
        provider = str(self._online_provider_combo.currentData() or "google")
        is_api = is_online and provider == "openai_compat"

        self._online_group.setVisible(is_online)
        self._online_api_fields.setVisible(is_api)
        self._ollama_group.setVisible(is_ollama)

        for widget in (self._ollama_url, self._model_combo, self._btn_refresh):
            widget.setEnabled(is_ollama)
        self._timeout_spin.setEnabled(is_ollama or is_online)
        self._custom_prompt.setEnabled(is_ollama or is_api)

        if is_online:
            if provider == "google":
                self._local_engine_status.setText(
                    "Sẵn sàng dịch Online qua Google Translate (miễn phí, cần có Internet)."
                )
                self._local_engine_status.setStyleSheet("color: #16A34A; font-size: 11px;")
            else:
                has_key = bool(self._online_api_key.text().strip())
                model_name = self._online_model.text().strip() or "gpt-4o-mini"
                if has_key:
                    self._local_engine_status.setText(
                        f"Sẵn sàng dịch qua OpenAI-compatible API (model: {model_name})."
                    )
                    self._local_engine_status.setStyleSheet("color: #16A34A; font-size: 11px;")
                else:
                    self._local_engine_status.setText(
                        "Nhập API Key bên dưới để dùng OpenAI-compatible API."
                    )
                    self._local_engine_status.setStyleSheet("color: #D97706; font-size: 11px;")
        elif is_ollama:
            self._local_engine_status.setText("Đang dùng server Ollama theo cấu hình bên dưới.")
            self._local_engine_status.setStyleSheet("color: #64748B; font-size: 11px;")
        else:
            ok_local, local_info = is_local_engine_available(self._config.local_model_dir)
            if ok_local:
                self._local_engine_status.setText(f"Sẵn sàng dịch offline (không cần Ollama): {local_info}")
                self._local_engine_status.setStyleSheet("color: #16A34A; font-size: 11px;")
            else:
                self._local_engine_status.setText(local_info)
                self._local_engine_status.setStyleSheet("color: #D97706; font-size: 11px;")

    def _populate_from_config(self) -> None:
        idx = self._engine_combo.findData(self._config.translation_engine)
        self._engine_combo.setCurrentIndex(idx if idx >= 0 else 0)
        p_idx = self._online_provider_combo.findData(self._config.online_provider)
        self._online_provider_combo.setCurrentIndex(p_idx if p_idx >= 0 else 0)
        self._online_api_url.setText(self._config.online_api_url)
        self._online_api_key.setText(self._config.online_api_key)
        self._online_model.setText(self._config.online_model)
        self._ollama_url.setText(self._config.ollama_url)
        self._model_combo.setCurrentText(self._config.ollama_model)
        self._source_lang.setCurrentText(self._config.source_language)
        self._target_lang.setCurrentText(self._config.target_language)
        self._ocr_lang.setCurrentText(self._config.ocr_languages)
        self._backend_combo.setCurrentText(self._config.capture_backend)
        self._opacity_slider.setValue(int(round(self._config.overlay_opacity * 100)))
        self._upscale_spin.setValue(self._config.upscale_factor)
        self._timeout_spin.setValue(self._config.timeout_seconds)
        self._custom_prompt.setText(self._config.custom_prompt)
        self._update_engine_ui()

        self._shortcut_edit.setKeySequence(QKeySequence(self._config.shortcut))
        self._on_shortcut_edited(self._shortcut_edit.keySequence())
        live = read_kde_live_shortcut()
        if live is not None:
            live_text = live if live else "chưa gán"
            self._shortcut_status_label.setText(f"Đang hoạt động trên KDE: {live_text}")
            self._shortcut_status_label.setStyleSheet("color: #64748B; font-size: 11px;")
        self._refresh_launcher_status()

    def _refresh_models(self, silent: bool = False) -> None:
        url = self._ollama_url.text().strip() or "http://localhost:11434"
        current = self._model_combo.currentText().strip()
        try:
            models = list_models(base_url=url, timeout=3.0)
            self._model_combo.clear()
            self._model_combo.addItems(models)
            if current:
                self._model_combo.setCurrentText(current)
            elif models:
                self._model_combo.setCurrentIndex(0)
            self._model_status.setText(f"Tìm thấy {len(models)} model trên Ollama.")
            self._model_status.setStyleSheet("color: #16A34A; font-size: 11px;")
        except TranslationError as exc:
            if not silent:
                self._model_status.setText(str(exc))
                self._model_status.setStyleSheet("color: #DC2626; font-size: 11px;")
            else:
                self._model_status.setText(
                    "Chưa kết nối được Ollama (để trống sẽ tự chọn khi chạy)."
                )

    def _on_save(self) -> None:
        raw_shortcut = self._shortcut_edit.portable_text()
        valid, norm_or_err = validate_shortcut(raw_shortcut)
        if not valid:
            self._tabs.setCurrentIndex(1)
            self._shortcut_status_label.setText(norm_or_err)
            self._shortcut_status_label.setStyleSheet("color: #DC2626; font-size: 11px;")
            return

        self._config.translation_engine = str(self._engine_combo.currentData() or "local")
        self._config.online_provider = str(self._online_provider_combo.currentData() or "google")
        self._config.online_api_url = self._online_api_url.text().strip() or "https://api.openai.com/v1"
        self._config.online_api_key = self._online_api_key.text().strip()
        self._config.online_model = self._online_model.text().strip() or "gpt-4o-mini"
        self._config.ollama_url = self._ollama_url.text().strip() or "http://localhost:11434"
        self._config.ollama_model = self._model_combo.currentText().strip()
        self._config.source_language = self._source_lang.currentText().strip() or "Auto"
        self._config.target_language = self._target_lang.currentText().strip() or "Vietnamese"
        self._config.ocr_languages = self._ocr_lang.currentText().strip() or "eng"
        self._config.capture_backend = self._backend_combo.currentText().strip() or "auto"
        self._config.overlay_opacity = self._opacity_slider.value() / 100.0
        self._config.upscale_factor = float(self._upscale_spin.value())
        self._config.timeout_seconds = int(self._timeout_spin.value())
        self._config.custom_prompt = self._custom_prompt.text().strip()
        self._config.shortcut = norm_or_err
        self._config.save()

        trigger_missing = not (DesktopPaths.default().apps_dir / TRIGGER_DESKTOP_ID).exists()
        if norm_or_err != self._initial_shortcut or trigger_missing:
            apply_global_shortcut(norm_or_err)
            self._initial_shortcut = norm_or_err

        self.config_saved.emit(self._config)
        self.accept()

    def hideEvent(self, event) -> None:
        self._shortcut_blocker.unblock()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self._shortcut_blocker.unblock()
        super().closeEvent(event)

    def done(self, result: int) -> None:
        self._shortcut_blocker.unblock()
        super().done(result)
