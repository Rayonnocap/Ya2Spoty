"""Проверки мастера без подключения к сервисам и вне пользовательской папки."""

import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

try:
    from PySide6.QtCore import QLockFile, QSettings, QTimer
    from PySide6.QtWidgets import QApplication, QLabel, QListWidget, QPushButton
except ModuleNotFoundError as e:
    raise unittest.SkipTest("Для проверки интерфейса установите requirements-desktop.txt") from e

from desktop import Window, application, main
from desktop_jobs import authorize
from storage import load, save


class StartupTests(unittest.TestCase):
    def test_normal_launch_locks_until_window_closes_and_can_restart(self):
        app = QApplication.instance() or application(["test", "-platform", "offscreen"])
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())) / "data"
        self.enterContext(patch("desktop.application", return_value=app))
        self.enterContext(patch("desktop.data_directory", return_value=folder))
        self.enterContext(patch("sys.argv", ["desktop.py"]))
        warning = self.enterContext(patch("desktop.QMessageBox.warning"))
        path = folder / "desktop.lock"
        observations = []

        def inspect_window():
            try:
                visible = any(isinstance(w, Window) and w.isVisible() for w in app.topLevelWidgets())
                observations.append((visible, path.exists(), QLockFile(str(path)).tryLock(0)))
            finally:
                app.quit()

        for _ in range(2):
            QTimer.singleShot(0, inspect_window)
            self.assertEqual(main(), 0)
            self.assertFalse(path.exists())
        self.assertEqual(observations, [(True, True, False)] * 2)
        warning.assert_not_called()
        other = QLockFile(str(path))
        self.assertTrue(other.tryLock(0))
        try:
            self.assertEqual(main(), 1)
            warning.assert_called_once()
        finally:
            other.unlock()


class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or application(["test", "-platform", "offscreen"])

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = QSettings(str(self.folder / "test.ini"), QSettings.IniFormat)
        self.w = Window(self.folder, self.settings)
        self.w.open_url = Mock()
        self.w.show()
        self.addCleanup(self.w.close)

    def settle(self):
        deadline = time.monotonic() + 6
        while self.w.job is not None:
            self.app.processEvents()
            time.sleep(.005)
            if time.monotonic() > deadline:
                self.fail("Завис рабочий поток")
        for _ in range(6):
            self.app.processEvents()

    def click(self, text):
        self.settle()
        for b in self.w.scroll.findChildren(QPushButton):
            if b.isVisible() and b.text().strip() == text:
                b.click()
                return
        self.fail(f"Нет кнопки {text}")

    def test_sizes_and_theme(self):
        for size in [(680, 510), (920, 690)]:
            self.w.resize(*size)
            self.w.welcome()
            self.settle()
            self.assertEqual(self.w.scroll.verticalScrollBar().maximum(), 0)
            self.w.theme.click()
            self.assertEqual(self.w.night, self.settings.value("night", type=bool))
            self.w.client = SimpleNamespace(display_name="Listener")
            self.w.confirm()
            self.settle()
            image, heading, *_ = self.w.scroll.findChildren(QLabel)
            self.assertLess(image.geometry().bottom(), heading.geometry().top())

    def test_wizard_from_browser_code_to_skipped_songs(self):
        def fake_login(code_ready, cancelled):
            code_ready(SimpleNamespace(user_code="123abc", verification_url="https://example.org"))
            return Mock()

        tracks = [dict(title="Song", artists=["A"], yandex_id="1", duration_ms=120000),
                  dict(title="Second", artists=["B"], yandex_id="2", duration_ms=120000)]
        sp = Mock(account="test", display_name="Test")
        sp.saved_uris.return_value = set()
        sp.search.side_effect = [[dict(tracks[0], uri="spotify:track:"+"a"*22)], []]
        self.click("Начать")
        with patch("desktop_jobs.yandex_client", side_effect=fake_login), \
                patch("desktop_jobs.export_likes", return_value=tracks):
            self.click("Получить код")
            self.settle()
        self.w.open_url.assert_called_once_with("https://example.org")
        self.assertEqual(load(self.folder / "yandex.json"), tracks)
        self.click("Далее")
        self.w.edit.setText("bad")
        self.click("Войти в Spotify")
        self.assertTrue(self.w.validation.isVisible())
        self.w.edit.setText("a"*32)
        with patch("desktop_jobs.authorize"), patch("desktop_jobs.Spotify", return_value=sp):
            self.click("Войти в Spotify")
            self.settle()
        sp.save_batch.assert_not_called()
        self.click("Начать перенос")
        self.click("Посмотреть пропуски")
        sp.save_batch.assert_called_once_with(["spotify:track:"+"a"*22])
        self.assertEqual(self.w.scroll.findChild(QListWidget).count(), 1)
        self.click("Назад")
        self.click("Готово")
        self.click("Начать")
        self.click("Использовать сохранённый список")
        self.assertEqual(self.w.count, 2)

    def test_interrupted_write_counts_pending_and_can_resume(self):
        tracks = [dict(title=f"Song {i}", artists=["A"], yandex_id=str(i), duration_ms=123000)
                  for i in range(3)]
        save(self.folder / "yandex.json", tracks)
        sp = self.w.client = Mock(account="test", display_name="Test")
        sp.search.side_effect = [[dict(t, uri=f"spotify:track:{i:022d}")] for i, t in enumerate(tracks)]
        sp.saved_uris.return_value = set()
        sp.save_batch.side_effect = [RuntimeError("429"), None]
        self.w.transfer()
        self.settle()
        self.assertEqual(self.w.progress.completed, 0)
        self.assertEqual(self.w.progress.pending, 3)
        self.assertEqual(self.w.progress.position, 1)
        self.assertIn("Осталось 3", self.w.numbers.text())
        self.click("Продолжить")
        self.settle()
        self.assertEqual(sp.search.call_count, 3)
        self.assertEqual(len(load(self.folder / "sent.json")["test"]), 3)

    def test_client_id_stays_in_memory_and_correct_code_is_exchanged(self):
        auth = Mock(state="test-state")
        auth.get_authorize_url.return_value = "https://example.org"
        with patch("desktop_jobs.spotify_auth", return_value=auth), \
                patch("desktop_jobs.HTTPServer.handle_request",
                      lambda listener: setattr(listener, "result", "test-code")), \
                patch("desktop_jobs.HTTPServer.server_bind"), \
                patch("desktop_jobs.HTTPServer.server_activate"):
            opener = Mock()
            self.assertIs(authorize("client", opener, lambda: False), auth)
            opener.assert_called_once_with("https://example.org")
            auth.get_access_token.assert_called_once_with(code="test-code")
        self.assertFalse(any(self.folder.glob("*.json")))
