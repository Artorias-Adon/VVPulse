"""Offline help, with no access to an external site or a user project."""

import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QDesktopServices, QImage, QKeySequence, QShortcut
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QLineEdit, QVBoxLayout

from vvpulse import sdk
from vvpulse.core import Node, Project, Runtime
from vvpulse.help_player import VideoBox
from vvpulse.help_ui import HelpDialog, Illustration, ImageViewer
from vvpulse.studio import MainWindow, _Plugins


def block(kind, text, path=None):
    return SimpleNamespace(kind=kind, text=text, path=path)


def guide(key, image=None, video=None):
    intro = SimpleNamespace(id="start", title="快速入门", keywords=("beginner",), blocks=(
        block("p", "查找主读数"), block("step", "点击设备"),
        block("note", "<b>原样显示</b> https://example.invalid/"),
        block("image", "设备图", image), block("video", "演示视频", video),
    ))
    next_page = SimpleNamespace(id="tips", title="多路采样", keywords=("时标",), blocks=(
        block("p", "时间戳和信号质量"),))
    return SimpleNamespace(id=key, title=key.title(), summary="本地指南", topics=(intro, next_page))


class HelpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.photo = Path(temp.name).resolve() / "still.png"
        image = QImage(320, 200, QImage.Format_RGB32)
        image.fill(Qt.blue)
        self.assertTrue(image.save(str(self.photo)))
        self.video = Path(temp.name).resolve() / "demo.mp4"
        self.video.write_bytes(b"\0\0\0\x10ftypisom0000")
        self.studio = guide("studio", self.photo, self.video)
        catalog = patch("vvpulse.help_ui._catalog", return_value=(self.studio, guide("teaching")))
        self.catalog = catalog.start()
        self.addCleanup(catalog.stop)
        self.addCleanup(QCoreApplication.sendPostedEvents, None, QEvent.DeferredDelete)

    def host(self, providers=(), **kwargs):
        window = MainWindow(providers=providers, **kwargs)
        window.resize(830, 500)
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        window.show()
        window.activateWindow()
        self.app.processEvents()
        return window

    def dialog(self):
        w = HelpDialog(None)
        w.resize(720, 440)
        w.show()
        self.addCleanup(w.deleteLater)
        self.addCleanup(w.reject)
        self.app.processEvents()
        return w

    def test_toolbar_f1_lifetime_and_private_workspace(self):
        project = Project("不应显示的私有名称", (Node("a", "另一私有名称", 100, 100),), (), ())
        host = self.host()
        QTest.keyClick(host, Qt.Key_F1)
        QTest.qWait(180)
        window = host.help_dialog
        self.assertEqual(window.current, ("studio", "start"))
        QTest.keyClick(window.search, Qt.Key_F1)
        self.assertIs(window, host.help_dialog)
        window.reject()
        self.assertIsNone(host.help_dialog)
        host.set_runtime(Runtime(project))
        host.help_button.click()
        self.app.processEvents()
        self.assertFalse(any("私有名称" in item.text() for item in host.help_dialog.findChildren(QLabel)))
        host.help_dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertIsNone(host.help_dialog)
        host.help_button.click()
        self.assertIsNotNone(host.help_dialog)
        host.help_dialog.reject()

    def test_permission_filtering_before_catalog_and_no_import(self):
        load = Mock(side_effect=AssertionError("must never import while reading help"))
        teaching = sdk.Plugin("teaching", "Teaching", load)
        unknown = sdk.Plugin("other", "Other", load)
        host = self.host([teaching, unknown])
        chooser = _Plugins(host)
        self.addCleanup(chooser.deleteLater)
        chooser.help_button.click()
        self.app.processEvents()
        self.assertEqual(host.help_dialog.current, ("teaching", "start"))
        self.catalog.assert_called_with((teaching, unknown))
        host.help_dialog.reject()
        with patch.object(sdk.Plugin, "matches_offline_package", lambda plugin: plugin is teaching):
            host.access.tighten("offline")
            host.help_button.click()
            self.catalog.assert_called_with((teaching,))
            host.help_dialog.reject()
        host.access.tighten("view")
        host.help_button.click()
        self.catalog.assert_called_with(())
        self.assertEqual(host.help_dialog.current, ("studio", "start"))
        host.help_dialog.reject()
        load.assert_not_called()

    def test_nested_f1_is_scoped_to_the_open_plugin(self):
        host = self.host()
        opened = []
        owned = []

        def run(parent):
            modal = QDialog(parent)
            field = QLineEdit()
            QVBoxLayout(modal).addWidget(field)
            local = QShortcut(QKeySequence("F1"), modal)
            local.activated.connect(lambda: owned.append(True))

            def exercise():
                try:
                    QTest.keyClick(field, Qt.Key_F1)
                    opened.append(host.help_dialog)
                    local.setEnabled(False)
                    QTest.keyClick(field, Qt.Key_F1)
                    if host.help_dialog:
                        opened.append(host.help_dialog.current)
                        host.help_dialog.reject()
                finally:
                    modal.reject()

            QTimer.singleShot(30, exercise)
            modal.exec()
            modal.deleteLater()

        host._open_provider(SimpleNamespace(id="teaching", title="教学", open=run))
        self.assertEqual(owned, [True])
        self.assertEqual(opened, [None, ("teaching", "start")])
        self.assertIsNone(host.help_dialog)

    def test_search_keyword_caption_body_and_plain_text(self):
        with patch.object(QDesktopServices, "openUrl") as external:
            window = self.dialog()
            self.assertTrue(all(w.textFormat() == Qt.PlainText for w in window.findChildren(QLabel)))
            for text, expected in (("BEGINNER", "start"), ("采样", "tips"), ("设备图", "start"),
                                   ("时标 信号质量", "tips"), ("主读数", "start")):
                window.search.setText(text)
                self.assertEqual(window.current[1], expected)
            window.search.setText("No matches anywhere")
            self.assertIsNone(window.current)
            window.search.clear()
            self.assertEqual(window.current, ("studio", "start"))
            external.assert_not_called()

    def test_image_click_zoom_fit_and_missing_media(self):
        window = self.dialog()
        photo = window.findChild(Illustration)
        self.assertFalse(photo.picture.isNull())
        photo.click()
        self.app.processEvents()
        viewer = window.findChild(ImageViewer)
        width = viewer.view.transform().m11()
        viewer.view.zoom(.8)
        self.assertLess(viewer.view.transform().m11(), width)
        viewer.view.fit()
        self.assertTrue(viewer.view.auto)
        viewer.reject()
        window.tree.setCurrentItem(window._entries["teaching", "start"][0])
        self.assertIsNone(window.findChild(Illustration))
        self.assertFalse(window.videos[0].start.isEnabled())
        self.assertFalse(window.grab().isNull())

    def test_video_backend_is_lazy_and_disabled_on_unsafe_inputs(self):
        with patch("vvpulse.help_player._backend", side_effect=ImportError()) as backend:
            window = self.dialog()
            video = window.videos[0]
            backend.assert_not_called()
            video.start.click()
            backend.assert_called_once()
            self.assertIn("播放组件", video.error.text())
            self.assertIsNone(video.device)
            backend.reset_mock()
            self.video.write_text("not a video", encoding="utf-8")
            video.start.click()
            self.assertIn("格式", video.error.text())
            for invalid in (None, Path("demo.mp4"), "https://example.invalid/a.mp4", self.photo):
                box = VideoBox(invalid, str(self.video))
                box.start.click()
                self.assertTrue(box.error.text())
                box.deleteLater()
            backend.assert_not_called()

    def test_switching_topic_stops_and_releases_video(self):
        window = self.dialog()
        video = window.videos[0]
        player, sink, audio = Mock(), Mock(), Mock()
        with patch("vvpulse.help_player._backend", return_value=(player, sink, audio)):
            video.start.click()
            self.app.processEvents()
            source, url = player.setSourceDevice.call_args.args
            self.assertTrue(url.isEmpty())
            self.assertTrue(source.isOpen())
            player.play.assert_called_once()
            player.playbackState.return_value = player.PlaybackState.PlayingState
            video.toggle_button.click()
            player.pause.assert_called_once()
            video.seek.setRange(0, 1000)
            video.seek.setValue(500)
            player.setPosition.assert_called_with(500)
            video.restart()
            player.setPosition.assert_called_with(0)
            video.mute.click()
            audio.setMuted.assert_called_once()
            window.search.setText("时标")
            self.assertIsNone(video.player)
            self.assertFalse(video.timeout.isActive())
            self.assertFalse(source.isOpen())
            player.stop.assert_called_once()
            player.deleteLater.assert_called_once()

    def test_audio_control_only_with_audio_track(self):
        class Player(QObject):
            hasAudioChanged = Signal(bool)

        window = self.dialog()
        video = window.videos[0]
        player = Player()
        video.player = player
        video.audio = Mock()
        video.audio.isMuted.return_value = True
        try:
            player.hasAudioChanged.connect(video._audio_tracks)
            player.hasAudioChanged.emit(False)
            self.assertTrue(video.mute.isHidden())
            self.assertFalse(video.silent.isHidden())
            player.hasAudioChanged.emit(True)
            self.assertFalse(video.mute.isHidden())
            self.assertTrue(video.silent.isHidden())
            video.mute.click()
            video.audio.setMuted.assert_called_once_with(False)
        finally:
            video.player = video.audio = None

    def test_expand_uses_one_player_and_topic_switch_closes_viewer(self):
        window = self.dialog()
        window.resize(780, 470)
        video = window.videos[0]
        player = Mock()
        with patch("vvpulse.help_player._backend", return_value=(player, Mock(), Mock())) as backend:
            video.start.click()
            self.app.processEvents()
            self.assertIsNone(video.viewer)
            video.enlarge.click()
            self.app.processEvents()
            self.assertIs(video.screen.window(), video.viewer)
            self.assertIs(video.controls.window(), video.viewer)
            QTest.keyClick(video.viewer, Qt.Key_Escape)
            self.app.processEvents()
            self.assertTrue(window.isVisible())
            self.assertIsNone(video.viewer)
            self.assertIs(video.screen.parentWidget(), video)
            self.assertIs(video.controls.parentWidget(), video)
            self.assertIs(video.player, player)
            video.enlarge.click()
            window.search.setText("时标")
            self.assertIsNone(video.viewer)
            self.assertIsNone(video.player)
            backend.assert_called_once()
            player.play.assert_called_once()
            player.stop.assert_called_once()
            player.setPosition.assert_not_called()

    def test_installed_video_decodes_when_backend_available(self):
        path = Path(__file__).resolve().parents[1] / "vvpulse" / "help" / "intro.mp4"
        if not path.is_file():
            self.skipTest("No packaged video in this checkout")
        box = VideoBox(path, "本地演示")
        self.addCleanup(box.deleteLater)
        self.addCleanup(box.close)
        box.show()
        box.start.click()
        deadline = time.monotonic() + 6
        while box.screen.image.isNull() and not box.error.text() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.015)
        if box.error.text():
            self.assertIsNone(box.player)
            self.skipTest("No local Qt media decoder")
        self.assertFalse(box.screen.image.isNull())
        self.assertTrue(box.audio.isMuted())
        self.assertFalse(box.mute.isVisible())
        self.assertTrue(box.silent.isVisible())
        player = box.player
        player.pause()
        position = player.position()
        box.enlarge.click()
        self.app.processEvents()
        QTest.keyClick(box.viewer, Qt.Key_Escape)
        self.assertTrue(box.isVisible())
        self.assertIs(player, box.player)
        self.assertEqual(player.position(), position)
        self.assertEqual(player.playbackState(), player.PlaybackState.PausedState)
        box.enlarge.click()
        box.close()
        self.assertIsNone(box.viewer)
        self.assertIsNone(box.player)
