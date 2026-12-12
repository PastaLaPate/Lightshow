from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from lightshow.gui.components.badge import Badge
from lightshow.gui.theme import Theme, style


class CollapsibleSection(QWidget):
    toggled = Signal(bool)

    def __init__(
        self,
        title: str,
        level: int = 0,
        expanded: bool = True,
        parent=None,
        runtime: bool = False,
    ):
        super().__init__(parent)

        self._level = level

        self.header = QToolButton()
        style.mark(self.header, "section-header", level=level, depth=min(level, 3))
        self.header.setText(title)
        self.header.setCheckable(True)
        self.header.setChecked(expanded)
        self.header.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.header.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.header.setProperty("level", level)
        self.header.toggled.connect(self._on_toggled)
        self.runtime_badge: Badge | None = None
        if runtime:
            self.header.setProperty("runtime", True)
            header_layout = QHBoxLayout(self.header)
            header_layout.setContentsMargins(0, 0, 6, 0)
            header_layout.addStretch()
            self.runtime_badge = Badge("Runtime", QColor(85, 100, 130))
            self.runtime_badge.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents
            )
            header_layout.addWidget(self.runtime_badge)

        self.content = QFrame()
        style.mark(self.content, "section-content")

        body = QVBoxLayout(self.content)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self.form = QFormLayout()  # section's fields
        self.form.setContentsMargins(0, 0, 0, 0)
        self.form.setLabelAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.form.setFieldGrowthPolicy(
            QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
        )
        self._apply_metrics(style.theme)
        body.addLayout(self.form)

        self.children_layout = QVBoxLayout()
        self.children_layout.setContentsMargins(0, 0, 0, 0)
        self.children_layout.setSpacing(0)
        body.addLayout(self.children_layout)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self.header)
        root.addWidget(self.content)

        self._on_toggled(expanded)

    def _on_toggled(self, expanded: bool):
        self.header.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )
        self.content.setVisible(expanded)
        self.toggled.emit(expanded)

    def _apply_metrics(self, t: Theme):
        self.form.setHorizontalSpacing(min(t.form_h_spacing, 8))
        self.form.setVerticalSpacing(min(t.form_v_spacing, 3))
