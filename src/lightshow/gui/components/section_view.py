from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from lightshow.gui.components.collapsible_section import CollapsibleSection
from lightshow.gui.theme import style


class SectionedView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        style.mark(self, "panel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        self._sections: dict[tuple[str, ...], CollapsibleSection] = {}
        self._expanded: dict[
            tuple[str, ...], bool
        ] = {}  # Save if the device gets re-selected

        self._content: QWidget | None = None
        self._root_layout: QVBoxLayout | None = None

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.viewport().setAutoFillBackground(False)

        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(2, 2, 2, 2)
        self._outer.addWidget(self._scroll)

        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def sizeHint(self) -> QSize:
        return QSize(240, 160)

    def minimumSizeHint(self) -> QSize:
        return QSize(120, 60)

    def _reset(self) -> None:
        self._sections.clear()

        if self._content is not None:
            self._content.setParent(None)
            self._content.deleteLater()

        self._content = QWidget()
        self._root_layout = QVBoxLayout(self._content)
        self._root_layout.setContentsMargins(0, 0, 4, 0)
        self._root_layout.setSpacing(2)

        self._scroll.setWidget(self._content)
        self._content.setAutoFillBackground(False)

    def _section(
        self, path: tuple[str, ...], runtime: bool = False
    ) -> CollapsibleSection:
        key = (("__runtime__",) + path) if runtime else path
        if key in self._sections:
            return self._sections[key]

        parent_layout = (
            self._section(path[:-1], runtime).children_layout
            if len(path) > 1
            else self._root_layout
        )  # Recursively find parent
        if parent_layout is None:
            raise RuntimeError("Wasnt initialized.")
        sec = CollapsibleSection(
            path[-1],
            level=len(path) - 1,
            expanded=self._expanded.get(key, True),
            runtime=runtime,
        )
        sec.toggled.connect(lambda e, p=key: self._expanded.__setitem__(p, e))
        parent_layout.addWidget(sec)
        self._sections[key] = sec
        return sec

    def _add_row(
        self, category: str, label: str, widget: QWidget, runtime: bool = False
    ) -> None:
        path = tuple(p.strip() for p in category.split("/"))
        if runtime:
            label_widget = QLabel(label)
            style.mark(label_widget, "dim")
            self._section(path, runtime).form.addRow(label_widget, widget)
        else:
            self._section(path).form.addRow(label, widget)

    def _finish(self) -> None:
        if self._root_layout is not None:
            self._root_layout.addStretch(1)
