"""Main application daemon, system tray, and CLI entrypoint."""

from __future__ import annotations

import argparse
import sys
import threading
import time
from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QActionGroup, QColor, QFont, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from .capture import CaptureError
from .config import AppConfig
from .desktop import apply_global_shortcut, create_launchers
from .ipc import IpcServer, send_ipc_command
from .ocr import OcrBlock, list_available_languages
from .overlay import OverlayController
from .settings_dialog import SettingsDialog
from .translator import TranslationError, list_models, translate_blocks_for_config
from .win_hotkey import WindowsHotkeyManager


def _create_tray_icon() -> QIcon:
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setBrush(QColor(79, 70, 229))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(4, 4, 56, 56, 14, 14)

    painter.setPen(QColor(255, 255, 255))
    painter.setFont(QFont("Sans Serif", 22, QFont.Weight.Bold))
    painter.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, "文A")
    painter.end()
    return QIcon(pix)


class ScreenTranslateApp(QObject):
    """Coordinates system tray, IPC commands, overlays, and settings."""

    _ollama_models_loaded = pyqtSignal(str, list)

    def __init__(
        self,
        qt_app: QApplication,
        once: bool = False,
        notify_started: bool = False,
    ) -> None:
        super().__init__(qt_app)
        self._app = qt_app
        self._once = once
        self._config = AppConfig.load()
        self._settings_dialog: SettingsDialog | None = None
        self._act_capture: QAction | None = None
        self._cached_ocr_langs: tuple[str, list[str]] | None = None
        self._ollama_models_cache: tuple[str, float, list[str]] | None = None
        self._ollama_fetch_in_flight = False
        self._ollama_models_loaded.connect(self._on_ollama_models_loaded)

        self._overlay = OverlayController(on_open_settings=self.open_settings)
        if self._once:
            self._overlay.on_session_finished = self._app.quit

        self._ipc: IpcServer | None = None
        self._tray: QSystemTrayIcon | None = None
        self._win_hotkey: WindowsHotkeyManager | None = None

        if not self._once:
            self._ipc = IpcServer(self._app)
            self._ipc.command_received.connect(self._handle_ipc_command)
            self._ipc.start()
            self._setup_tray()
            if sys.platform == "win32":
                self._win_hotkey = WindowsHotkeyManager(self.trigger_capture)
                self._win_hotkey.register(self._config.shortcut)
            if notify_started:
                QTimer.singleShot(300, self._notify_daemon_started)

    def _setup_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(_create_tray_icon(), self._app)

        menu = QMenu()
        act_capture = QAction("Chụp && Dịch vùng màn hình", menu)
        act_capture.triggered.connect(self.trigger_capture)
        menu.addAction(act_capture)
        self._act_capture = act_capture
        menu.addSeparator()

        self._engine_menu = menu.addMenu("Engine dịch")
        self._lang_menu = menu.addMenu("Dịch sang")
        self._ocr_menu = menu.addMenu("Ngôn ngữ OCR")
        self._model_menu = menu.addMenu("Model Ollama")
        self._model_menu.aboutToShow.connect(self._on_model_menu_about_to_show)
        menu.aboutToShow.connect(self._rebuild_dynamic_menus)

        menu.addSeparator()
        act_settings = QAction("Cài đặt...", menu)
        act_settings.triggered.connect(self.open_settings)
        menu.addAction(act_settings)

        act_quit = QAction("Thoát", menu)
        act_quit.triggered.connect(self._quit)
        menu.addAction(act_quit)

        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self._tray = tray
        self._sync_shortcut_ui()

    def _sync_shortcut_ui(self) -> None:
        shortcut = self._config.shortcut.strip()
        if self._tray is not None:
            self._tray.setToolTip(
                f"Screen Translate ({shortcut})" if shortcut else "Screen Translate"
            )
        if self._act_capture is not None:
            self._act_capture.setText(
                f"Chụp && Dịch vùng màn hình ({shortcut})"
                if shortcut
                else "Chụp && Dịch vùng màn hình"
            )

    def _notify_daemon_started(self) -> None:
        if self._tray is None or not self._tray.isVisible():
            return
        shortcut = self._config.shortcut.strip()
        msg = (
            f"Đang chạy nền. Nhấn {shortcut} để chụp & dịch."
            if shortcut
            else "Đang chạy nền trên khay hệ thống. Nhấn icon khay để chụp & dịch."
        )
        self._tray.showMessage("Screen Translate", msg, QSystemTrayIcon.MessageIcon.Information, 3500)

    def _get_cached_ocr_languages(self, tessdata_dir: str) -> list[str]:
        if self._cached_ocr_langs is not None and self._cached_ocr_langs[0] == tessdata_dir:
            return self._cached_ocr_langs[1]
        langs = list_available_languages(tessdata_dir)
        self._cached_ocr_langs = (tessdata_dir, langs)
        return langs

    def _populate_model_menu(self, models: list[str] | None, placeholder: str) -> None:
        self._model_menu.clear()
        if not models:
            disabled = QAction(placeholder, self._model_menu)
            disabled.setEnabled(False)
            self._model_menu.addAction(disabled)
            return
        model_group = QActionGroup(self._model_menu)
        for model in models:
            act = QAction(model, self._model_menu, checkable=True)
            act.setChecked(self._config.ollama_model == model)
            act.triggered.connect(lambda _chk, m=model: self._set_model(m))
            model_group.addAction(act)
            self._model_menu.addAction(act)

    def _on_model_menu_about_to_show(self) -> None:
        url = self._config.ollama_url
        if (
            self._ollama_models_cache is not None
            and self._ollama_models_cache[0] == url
            and (time.monotonic() - self._ollama_models_cache[1]) < 10.0
        ):
            self._populate_model_menu(
                self._ollama_models_cache[2],
                "(Không kết nối được Ollama)",
            )
            return

        self._populate_model_menu(None, "(Đang tải danh sách Ollama...)")
        if self._ollama_fetch_in_flight:
            return
        self._ollama_fetch_in_flight = True

        def _worker() -> None:
            try:
                models = list_models(url, timeout=1.5)
            except TranslationError:
                models = []
            except Exception:
                models = []
            try:
                self._ollama_models_loaded.emit(url, models)
            except RuntimeError:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_ollama_models_loaded(self, url: str, models: list) -> None:
        self._ollama_fetch_in_flight = False
        model_list = [str(m) for m in models]
        self._ollama_models_cache = (url, time.monotonic(), model_list)
        if url == self._config.ollama_url and hasattr(self, "_model_menu"):
            self._populate_model_menu(model_list, "(Không kết nối được Ollama)")

    def _rebuild_dynamic_menus(self) -> None:
        self._config = AppConfig.load()
        self._sync_shortcut_ui()
        # Translation engines
        self._engine_menu.clear()
        engine_group = QActionGroup(self._engine_menu)
        for label, value in (
            ("Local tích hợp (Offline)", "local"),
            ("Online (Google Translate / API)", "online"),
            ("Ollama (Server cục bộ)", "ollama"),
        ):
            act = QAction(label, self._engine_menu, checkable=True)
            act.setChecked(self._config.translation_engine == value)
            act.triggered.connect(lambda _chk, v=value: self._set_translation_engine(v))
            engine_group.addAction(act)
            self._engine_menu.addAction(act)

        # Target languages
        self._lang_menu.clear()
        lang_group = QActionGroup(self._lang_menu)
        for lang in (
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
        ):
            act = QAction(lang, self._lang_menu, checkable=True)
            act.setChecked(self._config.target_language == lang)
            act.triggered.connect(lambda _chk, l=lang: self._set_target_language(l))
            lang_group.addAction(act)
            self._lang_menu.addAction(act)

        # OCR languages
        self._ocr_menu.clear()
        ocr_group = QActionGroup(self._ocr_menu)
        installed = self._get_cached_ocr_languages(self._config.tessdata_dir)
        mixed_presets = [
            f"{lang}+eng"
            for lang in ("chi_sim", "chi_tra", "jpn", "kor", "vie")
            if lang in installed and "eng" in installed
        ]
        choices = list(dict.fromkeys([*installed, *mixed_presets]))
        for ocr_lang in choices or ["eng"]:
            act = QAction(ocr_lang, self._ocr_menu, checkable=True)
            act.setChecked(self._config.ocr_languages == ocr_lang)
            act.triggered.connect(lambda _chk, o=ocr_lang: self._set_ocr_language(o))
            ocr_group.addAction(act)
            self._ocr_menu.addAction(act)

        # Ollama models (populated from cache immediately; loaded async on submenu hover/open)
        cached_models: list[str] | None = None
        if (
            self._ollama_models_cache is not None
            and self._ollama_models_cache[0] == self._config.ollama_url
        ):
            cached_models = self._ollama_models_cache[2]
        self._populate_model_menu(cached_models, "(Mở để tải danh sách Ollama)")

    def _set_translation_engine(self, engine: str) -> None:
        self._config.translation_engine = engine
        self._config.save()

    def _set_target_language(self, lang: str) -> None:
        self._config.target_language = lang
        self._config.save()

    def _set_ocr_language(self, ocr_lang: str) -> None:
        self._config.ocr_languages = ocr_lang
        self._config.save()

    def _set_model(self, model: str) -> None:
        self._config.ollama_model = model
        self._config.save()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.trigger_capture()

    def _handle_ipc_command(self, cmd: str) -> None:
        if cmd == "CAPTURE":
            self.trigger_capture()
        elif cmd == "SETTINGS":
            self.open_settings()
        elif cmd == "QUIT":
            self._quit()

    def trigger_capture(self) -> None:
        self._config = AppConfig.load()
        try:
            self._overlay.start_capture(self._config)
        except CaptureError as exc:
            QMessageBox.critical(None, "Lỗi chụp màn hình", str(exc))
            if self._once:
                self._app.quit()

    def open_settings(self) -> None:
        if self._settings_dialog is not None and self._settings_dialog.isVisible():
            self._settings_dialog.raise_()
            self._settings_dialog.activateWindow()
            return
        self._config = AppConfig.load()
        dlg = SettingsDialog(self._config)
        dlg.config_saved.connect(self._on_config_saved)
        self._settings_dialog = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _on_config_saved(self, cfg: AppConfig) -> None:
        old_url = self._config.ollama_url
        self._config = cfg
        self._cached_ocr_langs = None
        if cfg.ollama_url != old_url:
            self._ollama_models_cache = None
        self._sync_shortcut_ui()
        if self._win_hotkey is not None:
            self._win_hotkey.register(self._config.shortcut)

    def _quit(self) -> None:
        self._overlay.close_all()
        if self._win_hotkey is not None:
            self._win_hotkey.unregister()
        if self._ipc is not None:
            self._ipc.stop()
        if self._tray is not None:
            self._tray.hide()
        self._app.quit()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="screen-translate",
        description="Chụp vùng màn hình, OCR và dịch tại chỗ qua Ollama.",
    )
    parser.add_argument(
        "--trigger",
        action="store_true",
        help="Kích hoạt chụp vùng màn hình (gửi lệnh tới daemon nếu đang chạy).",
    )
    parser.add_argument(
        "--daemon",
        action="store_true",
        help="Chạy nền với icon trên system tray.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Chụp & dịch một lần rồi thoát khi đóng overlay.",
    )
    parser.add_argument(
        "--settings",
        action="store_true",
        help="Mở cửa sổ cài đặt.",
    )
    parser.add_argument(
        "--quit",
        action="store_true",
        help="Dừng daemon đang chạy.",
    )
    parser.add_argument(
        "--create-launcher",
        action="store_true",
        help="Tạo icon SVG và file khởi chạy trong Menu ứng dụng & Desktop.",
    )
    parser.add_argument(
        "--autostart",
        action="store_true",
        help="Dùng kèm --create-launcher để bật tự khởi động cùng hệ thống.",
    )
    parser.add_argument(
        "--apply-shortcut",
        nargs="?",
        const="",
        default=None,
        metavar="SHORTCUT",
        help="Áp dụng phím tắt toàn cục (mặc định dùng phím tắt đang lưu trong cấu hình).",
    )
    parser.add_argument(
        "--test-translate",
        metavar="TEXT",
        help="Dịch thử một đoạn văn bản với engine đang cấu hình rồi thoát.",
    )
    parser.add_argument(
        "--source",
        default=None,
        help="Ngôn ngữ nguồn dùng kèm --test-translate (VD: Auto, English, Chinese).",
    )
    parser.add_argument(
        "--target",
        default=None,
        help="Ngôn ngữ đích dùng kèm --test-translate (VD: Vietnamese, English).",
    )
    parser.add_argument(
        "--engine",
        choices=("online", "local", "ollama"),
        default=None,
        help="Chọn engine dịch dùng kèm --test-translate (online, local hoặc ollama).",
    )
    return parser.parse_args(argv)


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdio()
    args = parse_args(argv)

    if args.test_translate is not None:
        cfg = AppConfig.load()
        if args.engine is not None:
            cfg.translation_engine = args.engine
        if args.source is not None:
            cfg.source_language = args.source
        if args.target is not None:
            cfg.target_language = args.target
        blk = OcrBlock(
            id=0,
            text=args.test_translate,
            x=0,
            y=0,
            w=100,
            h=20,
            avg_line_height=16,
            confidence=95.0,
        )
        translated = translate_blocks_for_config([blk], cfg)
        print(translated.get(0, ""))
        return 0

    if args.create_launcher:
        created = create_launchers(
            create_menu=True,
            create_desktop=True,
            enable_autostart=True if args.autostart else None,
        )
        for path in created:
            print(path)
        if args.apply_shortcut is None:
            return 0

    if args.apply_shortcut is not None:
        cfg = AppConfig.load()
        target_shortcut = args.apply_shortcut if args.apply_shortcut else cfg.shortcut
        ok, msg = apply_global_shortcut(target_shortcut)
        if ok and args.apply_shortcut:
            cfg.shortcut = target_shortcut
            cfg.save()
        print(msg)
        return 0 if ok else 1

    qt_app = QApplication(sys.argv if argv is None else ["screen-translate", *argv])
    qt_app.setApplicationName("Screen Translate")
    qt_app.setDesktopFileName("screen-translate")
    qt_app.setWindowIcon(_create_tray_icon())

    if args.quit:
        send_ipc_command("QUIT")
        return 0

    if args.settings:
        if send_ipc_command("SETTINGS"):
            return 0
        cfg = AppConfig.load()
        dlg = SettingsDialog(cfg)
        dlg.exec()
        return 0

    if args.trigger:
        if send_ipc_command("CAPTURE"):
            return 0
        # Daemon not running yet: start daemon and trigger capture immediately
        qt_app.setQuitOnLastWindowClosed(False)
        controller = ScreenTranslateApp(qt_app, once=False)
        QTimer.singleShot(80, controller.trigger_capture)
        return qt_app.exec()

    if args.once:
        qt_app.setQuitOnLastWindowClosed(False)
        controller = ScreenTranslateApp(qt_app, once=True)
        QTimer.singleShot(40, controller.trigger_capture)
        return qt_app.exec()

    # Default or --daemon: start tray daemon; if an instance is already running, trigger capture!
    if not args.daemon and send_ipc_command("CAPTURE"):
        return 0

    qt_app.setQuitOnLastWindowClosed(False)
    _controller = ScreenTranslateApp(qt_app, once=False, notify_started=not args.daemon)
    return qt_app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
