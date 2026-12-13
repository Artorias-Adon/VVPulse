"""A local, user-started video block. Qt Multimedia is optional and lazy."""

from pathlib import Path

from PySide6.QtCore import QFile, QIODevice, QRect, QSize, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSlider, QVBoxLayout, QWidget,
)


def _backend(parent):
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink

    player = QMediaPlayer(parent)
    if not player.isAvailable():
        player.deleteLater()
        raise RuntimeError("No media service")
    sink = QVideoSink(player)
    audio = QAudioOutput(player)
    audio.setMuted(True)
    player.setVideoSink(sink)
    player.setAudioOutput(audio)
    return player, sink, audio


def _time(ms):
    seconds = max(0, ms) // 1000
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _can_open(path):
    if not isinstance(path, Path):
        return False
    try:
        from .help_catalog import validate_media
        validate_media(path, "video")
    except (OSError, ValueError, ImportError):
        return False
    return True


def _button(text, action, name=""):
    button = QPushButton(text)
    button.setObjectName(name)
    button.setCursor(Qt.PointingHandCursor)
    button.setAutoDefault(False)
    button.clicked.connect(action)
    return button


class _Screen(QWidget):
    clicked = Signal()

    def __init__(self):
        super().__init__()
        self.image = QImage()
        self.setAccessibleName("视频画面，单击播放或暂停")
        self.setCursor(Qt.PointingHandCursor)
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setMinimumHeight(112)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        ratio = self.image.height() / self.image.width() if not self.image.isNull() else 9 / 16
        return max(112, min(440, round(width * ratio)))

    def sizeHint(self):
        return QSize(320, self.heightForWidth(self.width()))

    def set_frame(self, image):
        changed = image.size() != self.image.size()
        self.image = image
        if changed:
            self.updateGeometry()
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.fillRect(self.rect(), QColor("#10283e"))
            if self.image.isNull():
                p.setPen(QColor("#cbe3ee"))
                p.drawText(self.rect(), Qt.AlignCenter, "正在读取本地视频…")
                return
            size = self.image.size().scaled(self.size(), Qt.KeepAspectRatio)
            target = QRect(0, 0, size.width(), size.height())
            target.moveCenter(self.rect().center())
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawImage(target, self.image)


class VideoBox(QFrame):
    """Own one local file handle and media pipeline only during playback."""

    starting = Signal()
    expanded = Signal()

    def __init__(self, path, caption):
        super().__init__()
        self.setObjectName("video")
        self.path = path
        self.viewer = None
        self._inline_height = 440
        self.player = self.device = self.sink = self.audio = None
        self._ended = False
        self._resume_after_seek = False
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self._failed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 11, 12, 11)
        layout.setSpacing(8)
        heading = QHBoxLayout()
        self.title = QLabel()
        self.title.setObjectName("caption")
        self.title.setTextFormat(Qt.PlainText)
        self.title.setWordWrap(True)
        self.title.setText(caption or "操作演示")
        heading.addWidget(self.title, 1)
        self.start = _button("播放视频", self.toggle, "action")
        heading.addWidget(self.start)
        self.enlarge = _button("放大观看", self.open_viewer, "action")
        self.enlarge.hide()
        heading.addWidget(self.enlarge)
        layout.addLayout(heading)
        self.screen = _Screen()
        self.screen.clicked.connect(self.toggle)
        layout.addWidget(self.screen)
        self.controls = QWidget()
        row = QHBoxLayout(self.controls)
        row.setContentsMargins(0, 0, 0, 0)
        self.toggle_button = _button("暂停", self.toggle)
        self.replay = _button("重播", self.restart)
        self.mute = _button("取消静音", self.toggle_audio)
        self.mute.hide()
        self.silent = QLabel()
        self.silent.setObjectName("time")
        self.silent.setTextFormat(Qt.PlainText)
        self.silent.setText("无声演示")
        self.silent.setToolTip("当前视频没有音轨，请查看画面中的说明。")
        self.silent.hide()
        self.seek = QSlider(Qt.Horizontal)
        self.seek.setRange(0, 0)
        self.seek.setAccessibleName("播放进度")
        self.seek.sliderPressed.connect(self._drag)
        self.seek.sliderReleased.connect(self._release)
        self.seek.valueChanged.connect(self._seek)
        self.time = QLabel("00:00 / 00:00")
        self.time.setTextFormat(Qt.PlainText)
        self.time.setObjectName("time")
        for widget in (self.toggle_button, self.replay, self.seek, self.time, self.mute, self.silent):
            row.addWidget(widget, 1 if widget is self.seek else 0)
        layout.addWidget(self.controls)
        self.error = QLabel()
        self.error.setObjectName("alert")
        self.error.setTextFormat(Qt.PlainText)
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        self.error.hide()
        self.controls.hide()
        self.screen.hide()
        if path is None:
            self.start.setEnabled(False)
            self._notice("未找到可用的本地视频。可继续阅读图文说明。")

    def _notice(self, message):
        self.error.setText(message)
        self.error.show()
        self.expanded.emit()

    def set_inline_height(self, height):
        self._inline_height = height
        if self.viewer is None:
            self.screen.setMaximumHeight(height)

    def open_viewer(self):
        """Move the existing controls and canvas, leaving playback untouched."""
        if self.viewer is not None or self.player is None:
            return
        dialog = QDialog(self)
        self.viewer = dialog
        dialog.setObjectName("helpCinema")
        dialog.setWindowTitle("VVPulse · 视频演示")
        dialog.setWindowFlags(dialog.windowFlags() | Qt.WindowMaximizeButtonHint)
        area = dialog.screen().availableGeometry()
        width = min(1308, max(430, area.width() - 40))
        image = self.screen.image
        ratio = image.height() / image.width() if not image.isNull() else 10 / 16
        height = min(908, round((width - 28) * ratio) + 108, area.height() - 76)
        dialog.resize(width, max(300, height))
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        header = QHBoxLayout()
        caption = QLabel()
        caption.setObjectName("caption")
        caption.setTextFormat(Qt.PlainText)
        caption.setWordWrap(True)
        caption.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        caption.setText(self.title.text())
        header.addWidget(caption, 1)
        header.addWidget(_button("返回原文   Esc", dialog.reject, "action"))
        layout.addLayout(header)
        self.setMinimumHeight(self.height())
        self.screen.setMaximumHeight(16_777_215)  # QWIDGETSIZE_MAX
        layout.addWidget(self.screen, 1)
        layout.addWidget(self.controls)
        dialog.finished.connect(self._back)
        dialog.open()

    def _back(self):
        dialog, self.viewer = self.viewer, None
        if dialog is None:
            return
        self.screen.setMaximumHeight(self._inline_height)
        self.layout().insertWidget(1, self.screen)
        self.layout().insertWidget(2, self.controls)
        self.setMinimumHeight(0)
        if self.player is not None:
            self.screen.show()
            self.controls.show()
            self.enlarge.setFocus()
            self.expanded.emit()
        dialog.deleteLater()

    def toggle(self):
        if self.player is not None:
            if self._ended:
                self.restart()
            elif self.player.playbackState() == self.player.PlaybackState.PlayingState:
                self.player.pause()
            else:
                self.player.play()
            return
        if not self.start.isEnabled():
            return
        self.starting.emit()
        self.error.hide()
        self._ended = False
        try:
            if not _can_open(self.path):
                self._notice("视频文件不可用，请检查文件格式或本地安装。")
                return
            self.device = QFile(str(self.path), self)
            if not self.device.open(QIODevice.ReadOnly):
                self.dispose()
                self._notice("视频文件不可读，请检查本地安装是否完整。")
                return
            header = bytes(self.device.peek(16))
            if not (header[4:8] == b"ftyp" if self.path.suffix == ".mp4"
                    else header.startswith(b"\x1aE\xdf\xa3")):
                self.dispose()
                self._notice("视频格式不正确，请检查本地文件。")
                return
            self.player, self.sink, self.audio = _backend(self)
            self.sink.videoFrameChanged.connect(self._frame)
            self.player.positionChanged.connect(self._position)
            self.player.durationChanged.connect(self._duration)
            self.player.playbackStateChanged.connect(self._state)
            self.player.mediaStatusChanged.connect(self._status)
            self.player.errorOccurred.connect(self._failed)
            self.player.seekableChanged.connect(self._seekable)
            self.player.hasAudioChanged.connect(self._audio_tracks)
            self.seek.setEnabled(False)
            self.start.hide()
            self.enlarge.show()
            self.screen.show()
            self.controls.show()
            self.expanded.emit()
            self.timeout.start(12000)
            # Feed only the validated local file. No URL or caption is parsed.
            self.player.setSourceDevice(self.device, QUrl())
            if self.player is not None:
                self.player.play()
        except (ImportError, RuntimeError, OSError, AttributeError):
            self.dispose()
            self._notice("当前环境没有可用的视频播放组件。可继续阅读图文说明。")

    def _frame(self, frame):
        if self.sink is None or self.sender() is not self.sink or not frame.isValid():
            return
        image = frame.toImage()
        if not image.isNull():
            self.timeout.stop()
            first = self.screen.image.isNull()
            self.screen.set_frame(image)
            if first:
                self.expanded.emit()

    def _failed(self, *_):
        if self.player is None or self.sender() not in (self.player, self.timeout):
            return
        self.dispose()
        self._notice("无法播放这段视频。请检查文件和本机解码支持，或继续阅读图文说明。")

    def _state(self, state):
        if self.player is not None and self.sender() is self.player:
            playing = state == self.player.PlaybackState.PlayingState
            self.toggle_button.setText("暂停" if playing else "播放")

    def _status(self, status):
        if self.player is None or self.sender() is not self.player:
            return
        if status in (self.player.MediaStatus.LoadedMedia, self.player.MediaStatus.BufferedMedia):
            self._audio_tracks(self.player.hasAudio())
        if status == self.player.MediaStatus.EndOfMedia:
            self._ended = True
            self.toggle_button.setText("播放")

    def _audio_tracks(self, available):
        if self.player is not None and self.sender() is self.player:
            self.mute.setVisible(available)
            self.silent.setVisible(not available)

    def _duration(self, ms):
        if self.player is not None and self.sender() is self.player:
            self.seek.setRange(0, max(0, min(ms, 2_147_483_647)))
            self._show_time(self.player.position())

    def _seekable(self, enabled):
        if self.player is not None and self.sender() is self.player:
            self.seek.setEnabled(enabled)

    def _position(self, ms):
        if self.player is not None and self.sender() is self.player and not self.seek.isSliderDown():
            self.seek.blockSignals(True)
            self.seek.setValue(min(ms, self.seek.maximum()))
            self.seek.blockSignals(False)
            self._show_time(ms)

    def _show_time(self, ms):
        self.time.setText(f"{_time(ms)} / {_time(self.seek.maximum())}")

    def _drag(self):
        if self.player is not None:
            self._resume_after_seek = self.player.playbackState() == self.player.PlaybackState.PlayingState
            self.player.pause()

    def _seek(self, value):
        self._show_time(value)
        if self.player is not None and not self.seek.isSliderDown():
            self._ended = False
            self.player.setPosition(value)

    def _release(self):
        if self.player is not None:
            self._seek(self.seek.value())
            if self._resume_after_seek:
                self.player.play()

    def restart(self):
        if self.player is not None:
            self._ended = False
            self.player.setPosition(0)
            self.player.play()

    def toggle_audio(self):
        if self.audio is not None:
            self.audio.setMuted(not self.audio.isMuted())
            self.mute.setText("取消静音" if self.audio.isMuted() else "静音")

    def dispose(self):
        self.timeout.stop()
        player, device = self.player, self.device
        self.player = self.sink = self.audio = self.device = None
        if self.viewer is not None:
            self.viewer.reject()
        if player is not None:
            player.stop()
            player.setVideoSink(None)
            player.setAudioOutput(None)
            player.setSource(QUrl())
            player.deleteLater()
        if device is not None:
            device.close()
            device.deleteLater()
        self.screen.set_frame(QImage())
        self.screen.hide()
        self.controls.hide()
        self.enlarge.hide()
        self.mute.hide()
        self.silent.hide()
        self.start.show()
        self.mute.setText("取消静音")
        self.seek.setRange(0, 0)
        self._show_time(0)

    def hideEvent(self, event):
        self.dispose()
        super().hideEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.player is not None and self.viewer is None and not self.visibleRegion().isEmpty():
            self.expanded.emit()
