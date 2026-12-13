"""Opt-in local snapshots. Importing this provider never opens an endpoint."""

from vvpulse.core import Runtime


class Bridge:
    id = "bridge"
    title = "VVPhmi 本机只读快照"
    description = "手动读取同一账户的本机只读缓存，生成离线快照。"

    def open(self, parent: object) -> Runtime | None:
        from .preview import Preview

        dialog = Preview(parent)
        try:
            if dialog.exec() and dialog.session.frame:
                return dialog.session.frame.runtime()
            return None
        finally:
            dialog.shutdown()
            dialog.deleteLater()


provider = Bridge()
