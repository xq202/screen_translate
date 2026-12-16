"""Tests for multi-monitor overlay dismissal in OverlayController."""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PyQt6.QtGui import QImage, QKeyEvent, QMouseEvent
from PyQt6.QtWidgets import QApplication

from screen_translate.colors import BoxPalette
from screen_translate.config import AppConfig
from screen_translate.overlay import (
    OverlayController,
    RenderedBlock,
    ScreenOverlayWindow,
    _compute_available_widths,
    _resolve_block_overlaps,
)


class TestMultiMonitorOverlay(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def _make_controller_with_two_windows(self):
        controller = OverlayController()
        finished_calls = []
        controller.on_session_finished = lambda: finished_calls.append(True)

        screen = self._app.primaryScreen()
        img = Image.new("RGB", (400, 300), (255, 255, 255))
        cfg = AppConfig()

        windows = []
        for _ in range(2):
            win = ScreenOverlayWindow(screen=screen, pil_image=img, config=cfg)
            win.selection_started.connect(controller._on_selection_started)
            win.closed_signal.connect(lambda w=win: controller._on_window_closed(w))
            controller._windows.append(win)
            win.show()
            windows.append(win)

        return controller, windows[0], windows[1], finished_calls

    def test_escape_on_one_monitor_closes_all_monitors(self) -> None:
        controller, win1, win2, finished_calls = self._make_controller_with_two_windows()

        esc_event = QKeyEvent(
            QEvent.Type.KeyPress,
            Qt.Key.Key_Escape,
            Qt.KeyboardModifier.NoModifier,
        )
        win1.keyPressEvent(esc_event)

        self.assertFalse(controller.is_active())
        self.assertEqual(controller._windows, [])
        self.assertFalse(win1.isVisible())
        self.assertFalse(win2.isVisible())
        self.assertEqual(len(finished_calls), 1)

    def test_right_click_on_second_monitor_closes_all_monitors(self) -> None:
        controller, win1, win2, finished_calls = self._make_controller_with_two_windows()

        pos = QPointF(20.0, 20.0)
        right_click = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            pos,
            pos,
            Qt.MouseButton.RightButton,
            Qt.MouseButton.RightButton,
            Qt.KeyboardModifier.NoModifier,
        )
        win2.mousePressEvent(right_click)

        self.assertFalse(controller.is_active())
        self.assertEqual(controller._windows, [])
        self.assertFalse(win1.isVisible())
        self.assertFalse(win2.isVisible())
        self.assertEqual(len(finished_calls), 1)

    def test_selection_started_closes_only_other_monitor_until_active_closes(self) -> None:
        controller, win1, win2, finished_calls = self._make_controller_with_two_windows()

        win1.selection_started.emit(win1)

        self.assertTrue(win2._superseded)
        self.assertFalse(win2.isVisible())
        self.assertEqual(controller._windows, [win1])
        self.assertTrue(win1.isVisible())
        self.assertEqual(finished_calls, [])

        win1.close()
        self.assertEqual(controller._windows, [])
        self.assertEqual(len(finished_calls), 1)

    def test_resolve_block_overlaps_separates_stacked_boxes(self) -> None:
        pal = BoxPalette((240, 240, 240), (15, 23, 42), (200, 200, 200))
        bounds = QRect(0, 0, 800, 600)
        b1 = RenderedBlock(0, "Issues", "Các công việc cần thực hiện", QRect(40, 100, 60, 18), QRect(40, 100, 180, 40), 10, pal)
        b2 = RenderedBlock(1, "Merge requests", "Hợp nhất yêu cầu", QRect(40, 128, 100, 18), QRect(40, 128, 180, 36), 10, pal)
        b3 = RenderedBlock(2, "Milestones", "Các mốc quan trọng", QRect(40, 156, 80, 18), QRect(40, 156, 180, 30), 10, pal)

        resolved = _resolve_block_overlaps([b1, b2, b3], bounds, gap=4)
        self.assertGreaterEqual(resolved[1].render_rect.top(), resolved[0].render_rect.bottom() + 4)
        self.assertGreaterEqual(resolved[2].render_rect.top(), resolved[1].render_rect.bottom() + 4)

    def test_compute_available_widths_respects_right_sibling(self) -> None:
        bounds = QRect(0, 0, 1000, 600)
        selection = QRect(10, 10, 300, 300)
        left_col = QRect(30, 50, 60, 18)
        right_col = QRect(180, 50, 80, 18)
        solo_row = QRect(30, 90, 60, 18)

        widths = _compute_available_widths([left_col, right_col, solo_row], selection, bounds)
        # left_col stops 6px before right_col (180 - 6 - 30 = 144)
        self.assertEqual(widths[0], 144)
        # solo_row has full sidebar width available without colliding
        self.assertGreaterEqual(widths[2], 260)

    def test_result_outside_pixel_alpha_and_outside_click_dismissal(self) -> None:
        controller, win1, win2, finished_calls = self._make_controller_with_two_windows()
        win2._superseded = True
        win2.close()
        win1.setGeometry(0, 0, 400, 300)

        pal = BoxPalette((240, 240, 240), (15, 23, 42), (200, 200, 200))
        win1._selection_rect = QRect(20, 20, 120, 60)
        win1._rendered_blocks = [
            RenderedBlock(0, "Hello", "Xin chào", QRect(25, 25, 80, 20), QRect(25, 25, 90, 28), 11, pal)
        ]
        win1._mode = win1.MODE_RESULT
        outside_pt = QPoint(350, 250)

        # 1. Unpinned: pixel outside blocks has alpha > 0 so Win32 hit-testing reaches mousePressEvent
        unpinned_img = QImage(400, 300, QImage.Format.Format_ARGB32_Premultiplied)
        unpinned_img.fill(Qt.GlobalColor.transparent)
        win1.render(unpinned_img)
        self.assertGreater(unpinned_img.pixelColor(outside_pt).alpha(), 0)

        # 2. Pinned: pixel outside blocks has alpha == 0 (preserves click-through) and click does not close
        win1._pinned = True
        pinned_img = QImage(400, 300, QImage.Format.Format_ARGB32_Premultiplied)
        pinned_img.fill(Qt.GlobalColor.transparent)
        win1.render(pinned_img)
        self.assertEqual(pinned_img.pixelColor(outside_pt).alpha(), 0)

        outside_click = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(outside_pt),
            QPointF(outside_pt),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        win1.mousePressEvent(outside_click)
        self.assertTrue(win1.isVisible())
        self.assertEqual(finished_calls, [])

        # 3. Unpinned: clicking outside closes overlay
        win1._pinned = False
        win1.mousePressEvent(outside_click)
        self.assertFalse(win1.isVisible())
        self.assertEqual(len(finished_calls), 1)

    def test_win32_activation_change_dismisses_only_when_unpinned(self) -> None:
        controller, win1, win2, finished_calls = self._make_controller_with_two_windows()
        win2._superseded = True
        win2.close()
        win1._mode = win1.MODE_RESULT

        act_event = QEvent(QEvent.Type.ActivationChange)

        win1._pinned = True
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(win1, "isActiveWindow", return_value=False),
            patch("screen_translate.overlay.QApplication.activeWindow", return_value=None),
            patch("screen_translate.overlay.QApplication.activePopupWidget", return_value=None),
        ):
            win1.changeEvent(act_event)
        self.assertTrue(win1.isVisible())

        win1._pinned = False
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(win1, "isActiveWindow", return_value=False),
            patch("screen_translate.overlay.QApplication.activeWindow", return_value=None),
            patch("screen_translate.overlay.QApplication.activePopupWidget", return_value=None),
        ):
            win1.changeEvent(act_event)
        self.assertFalse(win1.isVisible())
        self.assertEqual(len(finished_calls), 1)

    def test_show_on_target_screen_win32_avoids_fullscreen_and_uses_phys_rect(self) -> None:
        screen = self._app.primaryScreen()
        img = Image.new("RGB", (400, 300), (255, 255, 255))
        win = ScreenOverlayWindow(
            screen=screen,
            pil_image=img,
            config=AppConfig(),
            win32_phys_rect=(1920, 0, 3840, 1080),
        )
        try:
            with (
                patch.object(sys, "platform", "win32"),
                patch("screen_translate.overlay._apply_win32_monitor_rect") as mock_apply,
                patch.object(win, "showFullScreen") as mock_fs,
                patch.object(win, "show") as mock_show,
                patch.object(win, "activateWindow") as mock_act,
            ):
                win.show_on_target_screen(activate=False)
                mock_fs.assert_not_called()
                mock_show.assert_called_once()
                mock_apply.assert_called_once_with(int(win.winId()), (1920, 0, 3840, 1080), activate=False)
                mock_act.assert_not_called()

                mock_apply.reset_mock()
                mock_show.reset_mock()
                win.show_on_target_screen(activate=True)
                mock_fs.assert_not_called()
                mock_show.assert_called_once()
                mock_apply.assert_called_once_with(int(win.winId()), (1920, 0, 3840, 1080), activate=True)
                mock_act.assert_called_once()
        finally:
            win.close()

    def test_start_capture_win32_creates_two_distinct_monitor_overlays(self) -> None:
        full = Image.new("RGB", (800, 300))
        full.paste(Image.new("RGB", (400, 300), (220, 30, 30)), (0, 0))
        full.paste(Image.new("RGB", (400, 300), (30, 30, 220)), (400, 0))

        s1 = SimpleNamespace(name=lambda: "DISPLAY1", geometry=lambda: QRect(0, 0, 320, 240))
        s2 = SimpleNamespace(name=lambda: "DISPLAY2", geometry=lambda: QRect(320, 0, 400, 300))
        win32_monitors = {
            r"\\.\DISPLAY1": (0, 0, 400, 300),
            r"\\.\DISPLAY2": (400, 0, 800, 300),
        }

        controller = OverlayController()
        activated_windows: list[ScreenOverlayWindow] = []
        orig_activate = ScreenOverlayWindow.activateWindow

        def fake_activate(self_win: ScreenOverlayWindow) -> None:
            activated_windows.append(self_win)
            orig_activate(self_win)

        try:
            with (
                patch.object(sys, "platform", "win32"),
                patch("screen_translate.overlay.QGuiApplication.screens", return_value=[s1, s2]),
                patch("screen_translate.overlay.QGuiApplication.screenAt", return_value=s1),
                patch("screen_translate.overlay.capture_fullscreen", return_value=full),
                patch("screen_translate.overlay.get_win32_monitor_rects", return_value=win32_monitors),
                patch("screen_translate.overlay.get_win32_virtual_screen_rect", return_value=(0, 0, 800, 300)),
                patch("screen_translate.overlay._apply_win32_monitor_rect") as mock_apply,
                patch.object(ScreenOverlayWindow, "windowHandle", return_value=None),
                patch.object(ScreenOverlayWindow, "activateWindow", new=fake_activate),
            ):
                controller.start_capture(AppConfig())

            self.assertEqual(len(controller._windows), 2)
            w1, w2 = controller._windows
            self.assertEqual(w1._win32_phys_rect, (0, 0, 400, 300))
            self.assertEqual(w2._win32_phys_rect, (400, 0, 800, 300))
            self.assertEqual(w1._pil_image.getpixel((50, 50)), (220, 30, 30))
            self.assertEqual(w2._pil_image.getpixel((50, 50)), (30, 30, 220))
            self.assertEqual(mock_apply.call_count, 2)
            self.assertTrue(activated_windows)
            self.assertTrue(all(win is w1 for win in activated_windows))
        finally:
            controller.close_all(notify_finished=False)
