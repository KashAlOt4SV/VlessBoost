import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import time
import unittest
from unittest.mock import MagicMock, patch

from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QFontDatabase
from app.settings import Settings
from app.ui.veil import VeilWindow


class NativeUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        for font in ("segoeui.ttf", "seguisb.ttf", "consola.ttf"):
            QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + font)

    def setUp(self):
        self.patch = patch.object(VeilWindow, "_initial_checks")
        self.patch.start()
        self.window = VeilWindow(settings=Settings(), manager=MagicMock())
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window._quit()
        self.window.deleteLater()
        self.app.processEvents()
        self.patch.stop()

    def test_navigation_reuses_all_four_pages(self):
        pages = [self.window.stack.widget(i) for i in range(4)]
        started = time.perf_counter()
        for i in range(80):
            self.window._navigate(i % 4)
            self.app.processEvents()
        duration = time.perf_counter()-started
        self.assertEqual(pages, [self.window.stack.widget(i) for i in range(4)])
        self.assertLess(duration, 3.0, f"80 navigations took {duration:.2f}s")

    def test_minimize_restore_stops_busy_animation(self):
        self.window.hero.set_state(False, True, True)
        self.app.processEvents()
        self.assertTrue(self.window.hero.timer.isActive())
        self.window.showMinimized()
        self.app.processEvents()
        self.assertFalse(self.window.hero.timer.isActive())
        self.window._restore()
        self.app.processEvents()
        self.assertFalse(self.window.isMinimized())
        self.assertTrue(self.window.hero.timer.isActive())

    def test_log_backlog_and_document_are_bounded(self):
        import logging
        for _ in range(3000):
            self.window.bridge.emit(logging.LogRecord("test", logging.INFO, "", 0, "hello", (), None))
        self.assertEqual(len(self.window.bridge.pending), 500)
        for _ in range(15):
            self.window._drain()
        self.assertEqual(len(self.window.bridge.pending), 0)
        self.assertLessEqual(self.window.log_view.rowCount(), 1000)

    def test_empty_profile_goes_to_import_without_starting_network(self):
        self.window._connect()
        self.assertEqual(self.window.stack.currentIndex(), 2)
        self.window.manager.start.assert_not_called()

    def test_keyboard_toggle_skips_animation(self):
        toggle = self.window.toggles[0]
        toggle.setChecked(not toggle.isChecked())
        self.assertFalse(toggle.animation.state().value == 2)

    def test_explicit_quit_accepts_native_close_instead_of_hiding_to_tray(self):
        from PySide6.QtGui import QCloseEvent
        self.window._quitting = True
        event = QCloseEvent()
        self.window.closeEvent(event)
        self.assertTrue(event.isAccepted())

    def test_health_checks_continue_hidden_and_drop_failed_paths(self):
        w = self.window
        w.connected = True
        w.started = time.monotonic()
        w.hide()
        w.manager.check_paths.return_value = (True, None, None)
        with patch.object(w, "_work", side_effect=lambda work, done, failed: done(work())), \
                patch.object(w, "_disconnect") as disconnect:
            w._tick()
            disconnect.assert_not_called()
            w._last_probe = 0
            w._tick()
            disconnect.assert_called_once()
        w.manager.telemetry.assert_not_called()

    def test_chart_gaps_and_window(self):
        w = self.window
        for sample in [31, 32, None, 45, 50]:
            w.chart.add_sample(sample)
            self.app.processEvents()
        self.assertEqual([w.chart.bars.at(i) for i in range(5)], [31, 32, 0, 45, 50])
        for i in range(50):
            w.chart.add_sample(i)
        self.assertEqual(len(w.chart.samples), 44)
        w.chart.reset()
        self.assertEqual(w.chart.currentIndex(), 0)
        self.assertFalse(any(w.chart.bars.at(i) for i in range(44)))

    def test_tunnel_tolerates_transient_loss(self):
        with patch.object(self.window, "_disconnect") as stop:
            for latency in [None, None, 42, None, None]:
                self.window._health_result(True, 40, latency)
            stop.assert_not_called()
            self.window._health_result(True, 40, None)
            stop.assert_called_once()

    def test_mountain_cycle_success_completion_and_reduced_motion(self):
        hero = self.window.hero
        hero.set_state(False, True, True)
        self.assertTrue(hero.light.isVisible())
        hero.epoch -= 5
        hero._tick()
        self.assertTrue(hero.timer.isActive())
        hero.set_state(True, False, True)
        self.assertTrue(hero.success)
        hero.epoch -= 2
        hero._tick()
        self.assertFalse(hero.timer.isActive())
        self.assertFalse(hero.light.isVisible())
        hero.set_state(False, True, False)
        self.assertFalse(hero.timer.isActive())
        self.assertFalse(hero.light.isVisible())

    def test_verified_awg_with_tls_warning_is_visible_and_has_no_fake_latency(self):
        manager = self.window.manager
        manager.health_warning = "Туннель подтверждён, ошибка сертификата HTTPS"
        manager.cancel_event.is_set.return_value = False
        manager.active_settings = Settings()
        manager.running = True
        self.window._tick = lambda: None
        self.window._connected(None)
        self.assertTrue(self.window.connected)
        self.assertEqual(self.window.metric_values[0].text(), "—")
        self.assertEqual(self.window.metric_notes[0].text(), "Handshake AWG подтверждён")
        self.assertEqual(self.window.notice.text(), manager.health_warning)

    def test_slide_and_dock_retarget_and_finish(self):
        from PySide6.QtTest import QTest
        w = self.window
        w.dock.buttons[1].click()
        QTest.qWait(80)
        self.assertTrue(w.stack.previous is not None)
        w.dock.buttons[3].click()
        QTest.qWait(400)
        self.assertEqual(w.stack.currentIndex(), 3)
        self.assertEqual(w.stack.currentWidget().x(), 0)
        self.assertIsNone(w.stack.previous)
        self.assertEqual(w.dock.highlight.geometry(), w.dock.buttons[3].geometry())
        self.assertEqual(sum(w.stack.widget(i).isVisible() for i in range(4)), 1)

    def test_reduced_motion_and_small_window(self):
        w = self.window
        w.settings.reduce_motion = True
        w.resize(820, 580)
        for i in (2, 1, 0):
            w._navigate(i)
            self.app.processEvents()
            self.assertIsNone(w.stack.previous)
            self.assertEqual(w.dock.highlight.geometry(), w.dock.buttons[i].geometry())
        self.assertLess(w.server_label.x(), 100)
        self.assertLess(w.connect_button.geometry().bottom(), w.hero.height())
