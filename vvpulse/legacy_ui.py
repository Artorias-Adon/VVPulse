"""Explicit VVPhmi migration preview. No path in the definition is ever opened."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
    QSizePolicy, QVBoxLayout,
)

from .legacy import OMITTED, convert, read_legacy
from .project_ui import _confirm


def _label(text, style="note"):
    label = QLabel()
    label.setTextFormat(Qt.PlainText)
    label.setText(text)
    label.setWordWrap(True)
    label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    label.setObjectName(style)
    return label


class LegacyPreview(QDialog):
    def __init__(self, parent, source):
        super().__init__(parent)
        self.source = source
        self.setWindowTitle("导入 VVPhmi 工程")
        self.setObjectName("plugins")
        self.resize(690, 505)
        page = QVBoxLayout(self)
        page.setContentsMargins(18, 14, 18, 14)
        page.addWidget(_label("预览离线设备图", "title"))
        self.counts = _label("", "heading")
        self.dropped = _label("")
        page.addWidget(self.counts)
        page.addWidget(self.dropped)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setAccessibleName("转换结果预览")
        self.preview.setMinimumHeight(72)
        page.addWidget(self.preview, 1)
        options = QHBoxLayout()
        self.keep_names = QCheckBox("保留名称（可能含私密信息）")
        self.keep_units = QCheckBox("保留识别出的物理单位")
        self.keep_units.setChecked(True)
        for control in (self.keep_names, self.keep_units):
            options.addWidget(control)
            control.toggled.connect(self.refresh)
        options.addStretch()
        page.addLayout(options)
        page.addWidget(_label("不迁移" + "、".join(OMITTED) + "。", "warning"))
        self.backup = QCheckBox("另存一份完整原件备份（未经脱敏，请独立保管）")
        page.addWidget(self.backup)
        row = QHBoxLayout()
        row.addWidget(_label("原件保持不变。导入后请核对，再另存为新工程。"), 1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        cancel.setDefault(True)
        row.addWidget(cancel)
        self.submit = QPushButton("导入离线副本")
        self.submit.setObjectName("primary")
        self.submit.setAutoDefault(False)
        self.submit.clicked.connect(self.accept)
        row.addWidget(self.submit)
        page.addLayout(row)
        self.refresh()

    def refresh(self):
        try:
            self.migration = convert(self.source, keep_names=self.keep_names.isChecked(),
                                     keep_units=self.keep_units.isChecked())
        except ValueError as exc:
            self.migration = None
            self.submit.setEnabled(False)
            self.preview.clear()
            self.counts.setText("无法转换当前工程")
            self.dropped.setText(str(exc))
            return
        self.submit.setEnabled(True)
        counts = self.migration.statistics
        self.counts.setText("{devices} 台设备   ·   {signals} 个信号   ·   {links} 条连线   ·   "
                            "{placed} 台沿用位置".format(**counts))
        self.dropped.setText("重复设备名 {duplicate_device_names} 处，重复点号 {duplicate_point_ids} 处。"
                             "跳过 {skipped_symbols} 个图元、{skipped_links} 条连线、{skipped_points} 个非标量点位，"
                             "省略 {omitted_units} 个单位、{skipped_members} 个其他包成员。".format(**counts))
        project = self.migration.project
        nodes = {node.id: node.name for node in project.nodes}
        lines = [project.name]
        if counts["skipped_links"]:
            lines.append("未保留连线    端点无法确定 {unresolved_links} 条    "
                         "同一设备内 {same_device_links} 条    重复合并 {duplicate_links} 条".format(**counts))
        if counts["omitted_units"]:
            lines.append("仅保留可识别的物理单位，请核对空白单位。" if counts["keep_units"]
                         else "已取消保留单位，所有信号的单位将留空。")
        lines.extend(f"{node.id}    {node.name}" for node in project.nodes[:30])
        if len(nodes) > 30:
            lines.append("… 仅显示前 30 台设备")
        lines.extend(f"{signal.id}    {nodes[signal.node]}   /   {signal.name}    {signal.unit}"
                     for signal in project.signals[:80])
        if len(project.signals) > 80:
            lines.append("… 仅显示前 80 个点位")
        self.preview.setPlainText("\n".join(lines))


def import_legacy(files):
    window = files.window
    if not files.allowed("import"):
        return False
    path, _ = QFileDialog.getOpenFileName(
        window, "选择 VVPhmi 工程", "", "VVPhmi 工程 (project.json *.iprj)")
    if not path or not files.allowed("import"):
        return False
    try:
        source = read_legacy(path)
        dialog = LegacyPreview(window, source)
        try:
            if not dialog.exec() or not dialog.migration or not files.allowed("import"):
                return False
            project = dialog.migration.project
            backup = dialog.backup.isChecked()
        finally:
            dialog.deleteLater()
        if backup:
            if not _confirm(window, "完整原件备份", "原件备份可能含有凭据、设备地址、历史记录等敏感内容。"
                            "请选用受保护的独立位置，不要随新工程分享。是否继续？"):
                return False
            suffix = source.path.suffix
            target, _ = QFileDialog.getSaveFileName(
                window, "另存完整原件备份", "VVPhmi-original" + suffix, f"VVPhmi (*{suffix})",
                options=QFileDialog.DontConfirmOverwrite)
            if not target or not files.allowed("import") or not window.access.require("project_export"):
                return False
            source.backup(target)
        return files.import_project(project)
    except FileExistsError:
        return files._failure("备份未写入", "备份文件已存在，请选择新的文件名。")
    except (OSError, ValueError) as exc:
        return files._failure("无法导入 VVPhmi 工程", exc)
