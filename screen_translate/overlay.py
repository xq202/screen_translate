"""Fullscreen transparent PyQt6 overlay for region selection and in-place translation rendering."""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass
from typing import Callable

from PIL import Image
from PyQt6.QtCore import QEvent, QPoint, QRect, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QRegion,
    QScreen,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolTip,
    QWidget,
)

from .capture import (
    capture_fullscreen,
    get_win32_monitor_rects,
    get_win32_virtual_screen_rect,
    match_win32_monitor_rect,
    slice_screen_image,
)
from .colors import BoxPalette, sample_box_palette
from .config import AppConfig
from .ocr import OcrBlock, recognize_blocks
from .translator import translate_blocks_for_config


@dataclass
class RenderedBlock:
    """A translated text block positioned in overlay logical coordinates."""

    block_id: int
    original_text: str
    translated_text: str
    source_rect: QRect
    render_rect: QRect
    font_size: int
    palette: BoxPalette


class TranslateWorker(QThread):
    """Background worker that runs OCR and Ollama translation off the UI thread."""

    finished_ok = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(
        self,
        crop_image: Image.Image,
        selection_rect: QRect,
        scale_x: float,
        scale_y: float,
        config: AppConfig,
    ) -> None:
        super().__init__()
        self._crop_image = crop_image
        self._selection_rect = selection_rect
        self._scale_x = scale_x
        self._scale_y = scale_y
        self._config = config

    def run(self) -> None:
        try:
            blocks: list[OcrBlock] = recognize_blocks(
                self._crop_image,
                languages=self._config.ocr_languages,
                tessdata_dir=self._config.tessdata_dir,
                upscale_factor=self._config.upscale_factor,
            )
            if not blocks:
                self.failed.emit("Không tìm thấy văn bản trong vùng đã chọn.")
                return

            translations = translate_blocks_for_config(blocks, self._config)

            results: list[tuple[OcrBlock, str, BoxPalette, QRect]] = []
            for blk in blocks:
                translated = translations.get(blk.id, "").strip()
                if not translated:
                    continue
                palette = sample_box_palette(self._crop_image, (blk.x, blk.y, blk.w, blk.h))
                lx = self._selection_rect.x() + int(round(blk.x / self._scale_x))
                ly = self._selection_rect.y() + int(round(blk.y / self._scale_y))
                lw = max(20, int(round(blk.w / self._scale_x)))
                lh = max(16, int(round(blk.h / self._scale_y)))
                results.append((blk, translated, palette, QRect(lx, ly, lw, lh)))

            if not results:
                self.failed.emit("Không nhận được bản dịch hợp lệ.")
                return

            self.finished_ok.emit(results)
        except Exception as exc:
            self.failed.emit(str(exc))


def _pil_to_qimage(image: Image.Image) -> QImage:
    rgb = image.convert("RGB")
    raw = rgb.tobytes()
    qimg = QImage(raw, rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888)
    return qimg.copy()


def _fit_text_layout(
    text: str,
    source_rect: QRect,
    avg_line_h: int,
    bounds: QRect,
    min_font_size: int,
    max_font_size: int,
    max_width: int | None = None,
) -> tuple[QRect, int]:
    """Choose readable font size and box width/height so translated text fits cleanly."""
    pad_x = 6
    pad_y = 3
    start_size = max(min_font_size, min(max_font_size, int(round(avg_line_h * 0.85))))

    screen_room = max(40, bounds.right() - source_rect.x() - 8)
    if max_width is not None:
        avail_w = max(source_rect.width(), min(screen_room, max_width))
    else:
        avail_w = max(source_rect.width(), min(screen_room, source_rect.width() + 24))

    chosen_size = min_font_size
    text_rect = QRect(source_rect)
    flags = Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop

    for size in range(start_size, min_font_size - 1, -1):
        font = QFont("Sans Serif", size)
        fm = QFontMetrics(font)
        measured = fm.boundingRect(QRect(0, 0, max(40, avail_w - 2 * pad_x), 2000), flags, text)
        if measured.height() + 2 * pad_y <= source_rect.height() + 8:
            chosen_size = size
            needed_w = max(source_rect.width(), min(avail_w, measured.width() + 2 * pad_x))
            needed_h = max(source_rect.height(), measured.height() + 2 * pad_y)
            text_rect = QRect(source_rect.x(), source_rect.y(), needed_w, needed_h)
            break
    else:
        chosen_size = min_font_size
        font = QFont("Sans Serif", chosen_size)
        fm = QFontMetrics(font)
        fallback_w = max(avail_w, min(screen_room, int(source_rect.width() * 1.4) + 48))
        measured = fm.boundingRect(QRect(0, 0, max(60, fallback_w - 2 * pad_x), 2000), flags, text)
        needed_w = max(source_rect.width(), min(fallback_w, measured.width() + 2 * pad_x))
        needed_h = max(source_rect.height(), measured.height() + 2 * pad_y)
        text_rect = QRect(source_rect.x(), source_rect.y(), needed_w, needed_h)

    # Clamp inside screen bounds
    if text_rect.right() > bounds.right() - 6:
        text_rect.moveRight(bounds.right() - 6)
    if text_rect.bottom() > bounds.bottom() - 6:
        text_rect.moveBottom(bounds.bottom() - 6)
    if text_rect.left() < 6:
        text_rect.moveLeft(6)
    if text_rect.top() < 6:
        text_rect.moveTop(6)

    return text_rect, chosen_size


def _compute_available_widths(
    src_rects: list[QRect],
    selection_rect: QRect,
    bounds: QRect,
) -> list[int]:
    """Compute horizontal room for each block without colliding into right-side siblings."""
    widths: list[int] = []
    sel_right = selection_rect.right() if not selection_rect.isNull() else bounds.right() - 8
    for idx, rect in enumerate(src_rects):
        limit_right = max(rect.right(), sel_right)
        has_right_sibling = False
        for j, other in enumerate(src_rects):
            if j == idx:
                continue
            v_overlap = min(rect.bottom(), other.bottom()) - max(rect.top(), other.top())
            if v_overlap > 4 and other.left() >= rect.right() - 4:
                has_right_sibling = True
                limit_right = min(limit_right, other.left() - 6)
        if not has_right_sibling:
            # Allow slightly wider than selection_rect if needed for short sidebar labels
            limit_right = min(bounds.right() - 8, max(limit_right, rect.left() + 260))
        widths.append(max(rect.width(), limit_right - rect.left()))
    return widths


def _resolve_block_overlaps(
    blocks: list[RenderedBlock],
    bounds: QRect,
    gap: int = 4,
) -> list[RenderedBlock]:
    """Push vertically colliding translation boxes apart so none cover another."""
    ordered = sorted(blocks, key=lambda b: (b.render_rect.top(), b.render_rect.left()))
    placed: list[RenderedBlock] = []
    for blk in ordered:
        rect = QRect(blk.render_rect)
        for prev in placed:
            pr = prev.render_rect
            if rect.left() < pr.right() + 2 and rect.right() > pr.left() - 2:
                if rect.top() < pr.bottom() + gap:
                    rect.moveTop(pr.bottom() + gap)
        if rect.bottom() > bounds.bottom() - 6:
            rect.moveBottom(bounds.bottom() - 6)
        blk.render_rect = rect
        placed.append(blk)
    return placed


def _apply_win32_monitor_rect(
    hwnd: int,
    phys_rect: tuple[int, int, int, int],
    activate: bool = False,
) -> None:
    """Place a Win32 overlay window onto exact physical monitor bounds across mixed DPI."""
    if sys.platform != "win32" or not hwnd:
        return
    left, top, right, bottom = phys_rect
    width = right - left
    height = bottom - top
    if width <= 0 or height <= 0:
        return
    try:
        user32 = ctypes.windll.user32
        user32.SetWindowPos.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        user32.SetWindowPos.restype = ctypes.c_int
        hwnd_topmost = ctypes.c_void_p(-1)
        swp_noactivate = 0x0010
        swp_showwindow = 0x0040
        first_flags = swp_showwindow if activate else (swp_showwindow | swp_noactivate)
        second_flags = swp_showwindow | swp_noactivate
        # Repeat once in case WM_DPICHANGED resizes the window on cross-DPI monitor move.
        for flags in (first_flags, second_flags):
            user32.SetWindowPos(
                ctypes.c_void_p(hwnd),
                hwnd_topmost,
                int(left),
                int(top),
                int(width),
                int(height),
                flags,
            )
    except Exception:
        pass


class ScreenOverlayWindow(QWidget):
    """Per-screen fullscreen window handling selection, loading HUD, and translation overlay."""

    selection_started = pyqtSignal(object)
    closed_signal = pyqtSignal()

    MODE_SELECT = "select"
    MODE_LOADING = "loading"
    MODE_RESULT = "result"
    MODE_ERROR = "error"

    def __init__(
        self,
        screen: QScreen,
        pil_image: Image.Image,
        config: AppConfig,
        on_open_settings: Callable[[], None] | None = None,
        win32_phys_rect: tuple[int, int, int, int] | None = None,
    ) -> None:
        super().__init__(None)
        self._target_screen = screen
        self._pil_image = pil_image
        self._bg_qimage = _pil_to_qimage(pil_image)
        self._config = config
        self._on_open_settings = on_open_settings
        self._win32_phys_rect = win32_phys_rect

        self._mode = self.MODE_SELECT
        self._superseded = False
        self._dragging = False
        self._drag_start = QPoint()
        self._drag_end = QPoint()
        self._selection_rect = QRect()

        self._rendered_blocks: list[RenderedBlock] = []
        self._show_original = False
        self._pinned = False
        self._error_message = ""
        self._toast_text = ""
        self._worker: TranslateWorker | None = None

        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._clear_toast)

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)

        self._build_toolbar()

    def _build_toolbar(self) -> None:
        self._toolbar = QFrame(self)
        self._toolbar.setObjectName("overlayToolbar")
        self._toolbar.setStyleSheet(
            """
            QFrame#overlayToolbar {
                background-color: rgba(15, 23, 42, 232);
                border: 1px solid rgba(148, 163, 184, 110);
                border-radius: 10px;
            }
            QPushButton {
                background-color: rgba(30, 41, 59, 220);
                color: #F8FAFC;
                border: 1px solid rgba(148, 163, 184, 70);
                border-radius: 6px;
                padding: 4px 10px;
                font-size: 12px;
                font-weight: 500;
            }
            QPushButton:hover {
                background-color: rgba(51, 65, 85, 240);
                border-color: rgba(99, 102, 241, 190);
            }
            QPushButton#closeBtn:hover {
                background-color: rgba(220, 38, 38, 220);
                border-color: rgba(248, 113, 113, 220);
            }
            QLabel {
                color: #CBD5E1;
                font-size: 12px;
                padding: 0 4px;
            }
            """
        )
        layout = QHBoxLayout(self._toolbar)
        layout.setContentsMargins(8, 5, 8, 5)
        layout.setSpacing(6)

        self._btn_copy = QPushButton("Copy", self._toolbar)
        self._btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_copy.setToolTip("Sao chép toàn bộ bản dịch")
        self._btn_copy.clicked.connect(self._copy_all)

        self._btn_toggle_orig = QPushButton("Gốc", self._toolbar)
        self._btn_toggle_orig.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_toggle_orig.setToolTip("Chuyển đổi giữa bản dịch và văn bản gốc")
        self._btn_toggle_orig.clicked.connect(self._toggle_original)

        self._btn_pin = QPushButton("Ghim", self._toolbar)
        self._btn_pin.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_pin.setToolTip("Ghim bản dịch và cho phép click xuyên qua vùng trống")
        self._btn_pin.clicked.connect(self._toggle_pin)

        self._btn_settings = QPushButton("Cài đặt", self._toolbar)
        self._btn_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_settings.clicked.connect(self._open_settings_and_close)

        self._btn_close = QPushButton("✕", self._toolbar)
        self._btn_close.setObjectName("closeBtn")
        self._btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_close.setToolTip("Đóng (Esc)")
        self._btn_close.clicked.connect(self.close)

        self._status_label = QLabel("", self._toolbar)

        layout.addWidget(self._status_label)
        layout.addWidget(self._btn_copy)
        layout.addWidget(self._btn_toggle_orig)
        layout.addWidget(self._btn_pin)
        layout.addWidget(self._btn_settings)
        layout.addWidget(self._btn_close)

        self._toolbar.hide()

    def show_on_target_screen(self, activate: bool = True) -> None:
        hwnd = int(self.winId())
        if self.windowHandle() is not None:
            self.windowHandle().setScreen(self._target_screen)
        self.setGeometry(self._target_screen.geometry())
        if sys.platform == "win32":
            self.show()
            if self._win32_phys_rect is not None:
                _apply_win32_monitor_rect(hwnd, self._win32_phys_rect, activate=activate)
            if activate:
                self.raise_()
                self.activateWindow()
        else:
            self.showFullScreen()
            self.raise_()
            if activate:
                self.activateWindow()

    def _current_drag_rect(self) -> QRect:
        return QRect(self._drag_start, self._drag_end).normalized()

    def _position_toolbar(self) -> None:
        self._toolbar.adjustSize()
        tw = self._toolbar.width()
        th = self._toolbar.height()
        anchor = self._selection_rect
        if anchor.isNull():
            anchor = QRect(self.width() // 2 - 100, 40, 200, 40)

        x = max(8, min(anchor.x(), self.width() - tw - 8))
        y = anchor.y() - th - 10
        if y < 8:
            y = min(self.height() - th - 8, anchor.bottom() + 10)
        self._toolbar.move(x, y)
        self._toolbar.show()
        self._toolbar.raise_()

    def _update_toolbar_for_mode(self) -> None:
        if self._mode == self.MODE_LOADING:
            self._status_label.setText(f"⏳ Đang OCR ({self._config.ocr_languages}) & dịch...")
            self._status_label.show()
            self._btn_copy.hide()
            self._btn_toggle_orig.hide()
            self._btn_pin.hide()
            self._btn_settings.hide()
            self._position_toolbar()
        elif self._mode == self.MODE_RESULT:
            self._status_label.hide()
            self._btn_copy.show()
            self._btn_toggle_orig.show()
            self._btn_pin.show()
            self._btn_settings.hide()
            self._position_toolbar()
        elif self._mode == self.MODE_ERROR:
            self._status_label.setText("⚠ Lỗi")
            self._status_label.show()
            self._btn_copy.hide()
            self._btn_toggle_orig.hide()
            self._btn_pin.hide()
            self._btn_settings.setVisible(self._on_open_settings is not None)
            self._position_toolbar()
        else:
            self._toolbar.hide()

    def _update_input_mask(self) -> None:
        if not self._pinned or self._mode != self.MODE_RESULT:
            self.clearMask()
            return

        region = QRegion()
        for rb in self._rendered_blocks:
            region = region.united(rb.render_rect.adjusted(-2, -2, 2, 2))
        if self._toolbar.isVisible():
            region = region.united(self._toolbar.geometry())
        self.setMask(region)

    def _show_toast(self, msg: str) -> None:
        self._toast_text = msg
        self._toast_timer.start(1600)
        self.update()

    def _clear_toast(self) -> None:
        self._toast_text = ""
        self.update()

    def _copy_all(self) -> None:
        if not self._rendered_blocks:
            return
        lines = [
            (rb.original_text if self._show_original else rb.translated_text)
            for rb in self._rendered_blocks
        ]
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText("\n\n".join(lines))
        self._show_toast("✓ Đã sao chép bản dịch")

    def _toggle_original(self) -> None:
        self._show_original = not self._show_original
        self._btn_toggle_orig.setText("Dịch" if self._show_original else "Gốc")
        self.update()

    def _toggle_pin(self) -> None:
        self._pinned = not self._pinned
        self._btn_pin.setText("📌 Đã ghim" if self._pinned else "Ghim")
        self._update_input_mask()
        self._show_toast("Đã ghim (click xuyên qua vùng trống)" if self._pinned else "Đã bỏ ghim")

    def _open_settings_and_close(self) -> None:
        cb = self._on_open_settings
        self.close()
        if cb is not None:
            QTimer.singleShot(50, cb)

    def _start_ocr_translation(self, rect: QRect) -> None:
        self._selection_rect = rect
        self._mode = self.MODE_LOADING
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._update_toolbar_for_mode()
        self.update()

        scale_x = self._pil_image.width / max(1, self.width())
        scale_y = self._pil_image.height / max(1, self.height())

        cx0 = max(0, int(round(rect.x() * scale_x)))
        cy0 = max(0, int(round(rect.y() * scale_y)))
        cx1 = min(self._pil_image.width, int(round((rect.x() + rect.width()) * scale_x)))
        cy1 = min(self._pil_image.height, int(round((rect.y() + rect.height()) * scale_y)))
        if cx1 <= cx0 or cy1 <= cy0:
            self._on_worker_failed("Vùng chọn quá nhỏ.")
            return

        crop = self._pil_image.crop((cx0, cy0, cx1, cy1))
        self._worker = TranslateWorker(crop, rect, scale_x, scale_y, self._config)
        self._worker.finished_ok.connect(self._on_worker_finished)
        self._worker.failed.connect(self._on_worker_failed)
        self._worker.start()

    def _on_worker_finished(self, items: list) -> None:
        bounds = QRect(0, 0, self.width(), self.height())
        src_rects = [item[3] for item in items]
        avail_widths = _compute_available_widths(src_rects, self._selection_rect, bounds)
        rendered: list[RenderedBlock] = []
        scale_y = max(1.0, self._pil_image.height / max(1, self.height()))
        for (blk, translated, palette, src_rect), max_w in zip(items, avail_widths):
            avg_lh = max(10, int(round(blk.avg_line_height / scale_y)))
            render_rect, font_size = _fit_text_layout(
                translated,
                src_rect,
                avg_lh,
                bounds,
                self._config.min_font_size,
                self._config.max_font_size,
                max_width=max_w,
            )
            rendered.append(
                RenderedBlock(
                    block_id=blk.id,
                    original_text=blk.text,
                    translated_text=translated,
                    source_rect=src_rect,
                    render_rect=render_rect,
                    font_size=font_size,
                    palette=palette,
                )
            )
        self._rendered_blocks = _resolve_block_overlaps(rendered, bounds, gap=4)
        self._mode = self.MODE_RESULT
        self._update_toolbar_for_mode()
        self._update_input_mask()
        self.update()

    def _on_worker_failed(self, msg: str) -> None:
        self._error_message = msg
        self._mode = self.MODE_ERROR
        self._update_toolbar_for_mode()
        self.update()

    def enterEvent(self, event) -> None:
        if self._mode == self.MODE_SELECT:
            self.activateWindow()
        super().enterEvent(event)

    def changeEvent(self, event: QEvent) -> None:
        if (
            sys.platform == "win32"
            and event.type() == QEvent.Type.ActivationChange
            and not self.isActiveWindow()
            and not self._pinned
            and not self._superseded
            and self._mode in (self.MODE_RESULT, self.MODE_ERROR)
            and QApplication.activeWindow() is None
            and QApplication.activePopupWidget() is None
        ):
            self.close()
            return
        super().changeEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        if event.key() == Qt.Key.Key_C and (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self._copy_all()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._mode == self.MODE_SELECT and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_start = event.position().toPoint()
            self._drag_end = self._drag_start
            self.selection_started.emit(self)
            self.update()
            return

        if event.button() == Qt.MouseButton.RightButton:
            self.close()
            return

        if self._mode == self.MODE_RESULT and event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            for rb in self._rendered_blocks:
                if rb.render_rect.contains(pos):
                    txt = rb.original_text if self._show_original else rb.translated_text
                    cb = QApplication.clipboard()
                    if cb is not None:
                        cb.setText(txt)
                    self._show_toast("✓ Đã sao chép đoạn này")
                    return
            if not self._pinned:
                self.close()
            return

        if self._mode == self.MODE_ERROR and event.button() == Qt.MouseButton.LeftButton:
            self.close()
            return

        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint()
        if self._mode == self.MODE_SELECT and self._dragging:
            self._drag_end = pos
            self.update()
            return

        if self._mode == self.MODE_RESULT:
            for rb in self._rendered_blocks:
                if rb.render_rect.contains(pos):
                    self.setCursor(Qt.CursorShape.PointingHandCursor)
                    QToolTip.showText(QCursor.pos(), f"Gốc: {rb.original_text}", self, rb.render_rect)
                    return
            self.setCursor(Qt.CursorShape.ArrowCursor)
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._mode == self.MODE_SELECT and self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self._drag_end = event.position().toPoint()
            rect = self._current_drag_rect()
            if rect.width() >= 12 and rect.height() >= 12:
                self._start_ocr_translation(rect)
            else:
                self.update()
            return
        super().mouseReleaseEvent(event)

    def closeEvent(self, event) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.requestInterruption()
            self._worker.quit()
            self._worker.wait(500)
        self.closed_signal.emit()
        super().closeEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        if self._mode == self.MODE_SELECT:
            painter.drawImage(self.rect(), self._bg_qimage)
            scrim = QColor(0, 0, 0, 115)
            sel = self._current_drag_rect() if self._dragging else QRect()
            if not sel.isNull() and sel.width() > 2 and sel.height() > 2:
                # Dim around the selection rectangle without dimming inside it
                painter.fillRect(0, 0, self.width(), sel.top(), scrim)
                painter.fillRect(0, sel.bottom() + 1, self.width(), self.height() - sel.bottom() - 1, scrim)
                painter.fillRect(0, sel.top(), sel.left(), sel.height(), scrim)
                painter.fillRect(sel.right() + 1, sel.top(), self.width() - sel.right() - 1, sel.height(), scrim)

                painter.setPen(QPen(QColor(99, 102, 241), 2))
                painter.drawRect(sel)

                dim_label = f"{sel.width()} × {sel.height()}"
                painter.setFont(QFont("Sans Serif", 10))
                fm = painter.fontMetrics()
                lw = fm.horizontalAdvance(dim_label) + 14
                lh = fm.height() + 8
                lx = sel.left()
                ly = sel.top() - lh - 4 if sel.top() - lh - 4 >= 4 else sel.bottom() + 4
                painter.fillRect(lx, ly, lw, lh, QColor(15, 23, 42, 220))
                painter.setPen(QColor(248, 250, 252))
                painter.drawText(QRect(lx, ly, lw, lh), Qt.AlignmentFlag.AlignCenter, dim_label)
            else:
                painter.fillRect(self.rect(), scrim)
                hint = f"Kéo chuột để chọn vùng cần dịch ({self._config.ocr_languages} → {self._config.target_language})  •  Esc để hủy"
                painter.setFont(QFont("Sans Serif", 12, QFont.Weight.Medium))
                fm = painter.fontMetrics()
                hw = fm.horizontalAdvance(hint) + 32
                hh = fm.height() + 18
                hx = (self.width() - hw) // 2
                hy = 24
                painter.setBrush(QColor(15, 23, 42, 225))
                painter.setPen(QPen(QColor(148, 163, 184, 120), 1))
                painter.drawRoundedRect(hx, hy, hw, hh, 10, 10)
                painter.setPen(QColor(248, 250, 252))
                painter.drawText(QRect(hx, hy, hw, hh), Qt.AlignmentFlag.AlignCenter, hint)
            return

        if not self._pinned and self._mode in (self.MODE_LOADING, self.MODE_ERROR, self.MODE_RESULT):
            # Windows DWM treats alpha=0 pixels on layered windows as click-through (HTTRANSPARENT).
            # Paint an imperceptible alpha=1 backdrop when unpinned so outside clicks reach Qt.
            painter.fillRect(self.rect(), QColor(0, 0, 0, 1))

        if self._mode == self.MODE_LOADING:
            painter.setPen(QPen(QColor(99, 102, 241, 210), 2, Qt.PenStyle.DashLine))
            painter.setBrush(QColor(15, 23, 42, 40))
            painter.drawRoundedRect(self._selection_rect, 6, 6)
            return

        if self._mode == self.MODE_ERROR:
            painter.setPen(QPen(QColor(239, 68, 68, 220), 2))
            painter.setBrush(QColor(15, 23, 42, 230))
            box = QRect(
                max(16, self._selection_rect.x()),
                max(16, self._selection_rect.y()),
                max(280, min(520, self._selection_rect.width())),
                max(84, min(200, self._selection_rect.height())),
            )
            painter.drawRoundedRect(box, 10, 10)
            painter.setPen(QColor(254, 202, 202))
            painter.setFont(QFont("Sans Serif", 11))
            painter.drawText(
                box.adjusted(14, 12, -14, -12),
                Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignVCenter,
                self._error_message + "\n\n(Nhấn Esc hoặc click để đóng)",
            )
            return

        if self._mode == self.MODE_RESULT:
            # Subtle dashed outline showing the translated region
            painter.setPen(QPen(QColor(99, 102, 241, 110), 1, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(self._selection_rect, 6, 6)

            alpha = max(120, min(255, int(round(self._config.overlay_opacity * 255))))
            for rb in self._rendered_blocks:
                bg = QColor(*rb.palette.bg_rgb, alpha)
                fg = QColor(*rb.palette.fg_rgb, 255)
                bd = QColor(*rb.palette.border_rgb, 200)

                painter.setBrush(bg)
                painter.setPen(QPen(bd, 1))
                painter.drawRoundedRect(rb.render_rect, 5, 5)

                painter.setPen(fg)
                painter.setFont(QFont("Sans Serif", rb.font_size))
                text = rb.original_text if self._show_original else rb.translated_text
                painter.drawText(
                    rb.render_rect.adjusted(6, 3, -6, -3),
                    Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                    text,
                )

            if self._toast_text:
                painter.setFont(QFont("Sans Serif", 11, QFont.Weight.Medium))
                fm = painter.fontMetrics()
                tw = fm.horizontalAdvance(self._toast_text) + 28
                th = fm.height() + 14
                tx = max(12, self._selection_rect.center().x() - tw // 2)
                ty = min(self.height() - th - 18, self._selection_rect.bottom() + 14)
                painter.setBrush(QColor(16, 185, 129, 235))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(tx, ty, tw, th, 8, 8)
                painter.setPen(QColor(255, 255, 255))
                painter.drawText(QRect(tx, ty, tw, th), Qt.AlignmentFlag.AlignCenter, self._toast_text)


class OverlayController:
    """Manages capture + multi-screen overlay lifecycle."""

    def __init__(self, on_open_settings: Callable[[], None] | None = None) -> None:
        self._windows: list[ScreenOverlayWindow] = []
        self._closing_all = False
        self._on_open_settings = on_open_settings
        self.on_session_finished: Callable[[], None] | None = None

    def is_active(self) -> bool:
        return bool(self._windows)

    def close_all(self, notify_finished: bool = True) -> None:
        if self._closing_all or not self._windows:
            return
        self._closing_all = True
        try:
            for win in list(self._windows):
                win.close()
            self._windows.clear()
        finally:
            self._closing_all = False
        if notify_finished and self.on_session_finished is not None:
            self.on_session_finished()

    def start_capture(self, config: AppConfig) -> None:
        if self._windows:
            self.close_all(notify_finished=False)

        screens = QGuiApplication.screens()
        if not screens:
            return

        full_img = capture_fullscreen(config.capture_backend)
        cursor_screen = QGuiApplication.screenAt(QCursor.pos()) or screens[0]

        min_x = min(s.geometry().x() for s in screens)
        min_y = min(s.geometry().y() for s in screens)
        max_r = max(s.geometry().x() + s.geometry().width() for s in screens)
        max_b = max(s.geometry().y() + s.geometry().height() for s in screens)
        virt_rect = (min_x, min_y, max_r - min_x, max_b - min_y)

        if sys.platform == "win32":
            win32_monitors = get_win32_monitor_rects()
            win32_virt = get_win32_virtual_screen_rect()
            if win32_monitors and win32_virt is None:
                vx0 = min(r[0] for r in win32_monitors.values())
                vy0 = min(r[1] for r in win32_monitors.values())
                vx1 = max(r[2] for r in win32_monitors.values())
                vy1 = max(r[3] for r in win32_monitors.values())
                win32_virt = (vx0, vy0, vx1 - vx0, vy1 - vy0)
        else:
            win32_monitors = {}
            win32_virt = None

        used_monitor_names: set[str] = set()
        active_win: ScreenOverlayWindow | None = None
        for screen in screens:
            g = screen.geometry()
            phys_rect: tuple[int, int, int, int] | None = None
            if sys.platform == "win32" and win32_monitors:
                _, phys_rect = match_win32_monitor_rect(
                    screen.name(),
                    (g.x(), g.y(), g.width(), g.height()),
                    win32_monitors,
                    used_monitor_names,
                )

            if phys_rect is not None and win32_virt is not None:
                screen_img = slice_screen_image(
                    full_img,
                    (phys_rect[0], phys_rect[1], phys_rect[2] - phys_rect[0], phys_rect[3] - phys_rect[1]),
                    win32_virt,
                )
            else:
                screen_img = slice_screen_image(
                    full_img,
                    (g.x(), g.y(), g.width(), g.height()),
                    virt_rect,
                )

            win = ScreenOverlayWindow(
                screen=screen,
                pil_image=screen_img,
                config=config,
                on_open_settings=self._on_open_settings,
                win32_phys_rect=phys_rect,
            )
            win.selection_started.connect(self._on_selection_started)
            win.closed_signal.connect(lambda w=win: self._on_window_closed(w))
            self._windows.append(win)
            is_cursor_screen = screen == cursor_screen
            win.show_on_target_screen(activate=is_cursor_screen)
            if is_cursor_screen:
                active_win = win

        if active_win is not None:
            active_win.raise_()
            active_win.activateWindow()

    def _on_selection_started(self, active_win: ScreenOverlayWindow) -> None:
        for win in list(self._windows):
            if win is not active_win:
                win._superseded = True
                win.close()

    def _on_window_closed(self, win: ScreenOverlayWindow) -> None:
        if win in self._windows:
            self._windows.remove(win)
        if self._closing_all:
            return
        if not win._superseded and self._windows:
            self.close_all(notify_finished=True)
            return
        if not self._windows and self.on_session_finished is not None:
            self.on_session_finished()
