"""One short-lived Qt worker per operation. UI dispatch precedes worker startup."""
from concurrent.futures import CancelledError, Future
from threading import Event
from time import sleep

from PySide6.QtCore import QEventLoop, QThread, QTimer, Qt
from PySide6.QtWidgets import QDialog, QProgressDialog
from shiboken6 import isValid


class _Job(QThread):
    def __init__(self, work):
        super().__init__()
        self.setObjectName("replay-worker")
        self.work = work
        self.stop = Event()
        self.result = Future()
        self.calls = 0

    def check(self):
        self.calls += 1
        if self.calls % 4096 == 0:
            # Yield the interpreter without changing process-wide GC/switch settings.
            sleep(0.0001)
        if self.stop.is_set():
            raise CancelledError

    def run(self):
        try:
            if self.stop.is_set():
                raise CancelledError
            self.result.set_result(self.work(self.check))
        except BaseException as exc:
            self.result.set_exception(exc)
        finally:
            self.work = None


def run_job(parent, title, work, *, active=None):
    job = _Job(work)
    stop = job.stop
    if active is None:
        active = getattr(parent, "review_active", lambda: True)
    if not active():
        return None
    progress = QProgressDialog(title, "取消", 0, 0, parent)
    progress.setWindowTitle("录制回放")
    progress.setWindowModality(Qt.WindowModal if parent else Qt.ApplicationModal)
    progress.setMinimumDuration(0)
    progress.setAutoClose(False)
    progress.canceled.connect(stop.set)
    progress.destroyed.connect(stop.set)
    if isinstance(parent, QDialog):
        parent.finished.connect(stop.set)
    loop = QEventLoop()
    job.finished.connect(loop.quit, Qt.QueuedConnection)

    def validate():
        if stop.is_set() or not isValid(progress) or progress.wasCanceled() or not active():
            stop.set()

    poll = QTimer(interval=10)
    poll.timeout.connect(validate)
    launch = QTimer(singleShot=True)
    launch.timeout.connect(job.start)
    try:
        progress.show()
        poll.start()
        launch.start(0)
        loop.exec()
        validate()
        if stop.is_set() or not job.result.done():
            return None
        try:
            return job.result.result()
        except CancelledError:
            return None
        except (OSError, ValueError):
            raise
        except Exception as exc:
            raise ValueError("计算失败，请检查输入后重试。") from exc
    finally:
        poll.stop()
        launch.stop()
        stop.set()
        job.wait()
        if isinstance(parent, QDialog) and isValid(parent):
            parent.finished.disconnect(stop.set)
        if isValid(progress):
            progress.hide()
            progress.deleteLater()
