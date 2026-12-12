from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)

from lightshow.core.config import global_config
from lightshow.devices.device import Device
from lightshow.devices.events import device_events
from lightshow.devices.registry import DEVICE_CLASSES
from lightshow.devices.store import DeviceEntry
from lightshow.devices.types import DeviceStatus, DeviceTypeName
from lightshow.gui.components.badge import Badge
from lightshow.gui.components.editable_label import EditableLabel
from lightshow.gui.components.status_circle import StatusCircle
from lightshow.gui.theme import style
from lightshow.gui.utils import ui_signals
from lightshow.gui.utils.form_builder import ModelForm

from .base_panel import BasePanel


class DeviceHeader(QWidget):
    device_renamed = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)

        self._status = DeviceStatus.DISCONNECTED

        layout = QHBoxLayout()
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(8)
        style.mark(self, "device-header")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        self.status_circle = StatusCircle()
        self.status_circle.setFixedHeight(16)

        self.device_name = EditableLabel("")
        style.mark(self.device_name.label, "device-name")
        style.mark(self.device_name.line_edit, "device-name-editor")
        self.device_name.setToolTip("Double-click to edit the device name")
        self.device_name.label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.device_name.text_changed.connect(self.device_renamed)

        name_layout = QVBoxLayout()
        name_layout.setContentsMargins(0, 0, 0, 0)
        name_layout.setSpacing(0)
        name_layout.addWidget(self.device_name)
        name_hint = QLabel("Double-click to edit")
        style.mark(name_hint, "dim")
        name_layout.addWidget(name_hint)

        self.connect_btn = QPushButton()
        self.device_type = Badge("Moving Head", QColor(100, 100, 100))

        layout.addWidget(self.status_circle)
        layout.addLayout(name_layout)
        layout.addStretch()
        layout.addWidget(self.connect_btn)
        layout.addWidget(self.device_type)
        self.setLayout(layout)

    def get_status(self) -> DeviceStatus:
        return self._status

    def set_status(self, status: DeviceStatus):
        self._status = status
        match status:
            case DeviceStatus.DISCONNECTED:
                self.status_circle.color = Qt.GlobalColor.red
                self.status_circle.set_pulsing(False)
            case DeviceStatus.CONNECTING:
                self.status_circle.color = Qt.GlobalColor.blue
                self.status_circle.set_pulsing(True)
            case DeviceStatus.CONNECTED:
                self.status_circle.color = Qt.GlobalColor.green
                self.status_circle.set_pulsing(False)

    def get_device_name(self) -> str:
        return self.device_name.text()

    def set_device_name(self, device_name: str):
        self.device_name.setText(device_name)

    def set_badge_color(self, color: QColor) -> None:
        self.device_type.color = color

    def get_device_type(self) -> str:
        return self.device_type.text()

    def set_device_type(self, device_type: DeviceTypeName):
        self.device_type.for_device_type(device_type)


class DeviceProps(
    QWidget,
):
    field_changed = Signal(str, object)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)

        layout = QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)

        self.form = ModelForm()
        self.form.field_changed.connect(self.field_changed)

        layout.addWidget(self.form)

        self.setLayout(layout)

    def set_connected(self, connected: bool):
        self.form.set_connected(connected)

    def render_device(self, entry: DeviceEntry):
        device_class = DEVICE_CLASSES[entry.type_name]
        runtime = (
            entry.device.runtime
            if entry.status == DeviceStatus.CONNECTED and entry._device is not None
            else None
        )
        self.form.construct(
            device_class.CONFIG_SCHEMA,
            entry.config,
            device_class.RUNTIME_SCHEMA,
            runtime,
        )


class DeviceDetailsPanel(BasePanel):
    """Panel for displaying and managing device configuration details."""

    _runtime_changed = Signal(str, str, object)

    def __init__(self, device_types: list[type[Device]]):
        super().__init__()

        self.device_types: list[type[Device]] = device_types
        self.stacked_layout: QStackedLayout | None = None
        self.current_device: str | None = None
        self.current_status: DeviceStatus = DeviceStatus.DISCONNECTED
        self._runtime_unsubscribers: list[Callable[[], None]] = []
        unsubs = self._runtime_unsubscribers
        self.destroyed.connect(lambda *_: [unsubscribe() for unsubscribe in unsubs])

        self._connect_button_messages_dict: dict[DeviceStatus, str] = {
            DeviceStatus.DISCONNECTED: "Connect",
            DeviceStatus.CONNECTING: "Connecting...",
            DeviceStatus.CONNECTED: "Disconnect",
        }

        ui_signals.selection.device.connect(self._on_device_selected)
        device_events.renamed.connect(self._on_device_renamed)
        device_events.status_changed.connect(self._on_device_status_changed)
        device_events.field_set.connect(self.set_field)

    def create_qt_ui(self, layout: QVBoxLayout):
        """Create the device details panel UI elements."""
        style.mark(self, "panel")
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        # Placeholder
        self.placeholder_label = QLabel("Select a device to see its details.")
        self.placeholder_label.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.placeholder_label.setContentsMargins(10, 10, 10, 10)

        props_widget = QWidget()
        props_widget.setContentsMargins(0, 0, 0, 0)
        props_layout = QVBoxLayout()
        props_layout.setContentsMargins(0, 0, 0, 0)
        props_layout.setSpacing(0)

        self.device_header = DeviceHeader()
        self.device_header.device_renamed.connect(self.rename_device)

        self.device_props = DeviceProps()
        self.device_props.field_changed.connect(self._on_field_changed)

        self._runtime_changed.connect(self._set_runtime_value)

        self.connect_btn = self.device_header.connect_btn
        self.connect_btn.clicked.connect(self.connect_device)

        props_layout.addWidget(self.device_header)
        props_layout.addWidget(self.device_props, 1)

        props_widget.setLayout(props_layout)

        self.stacked_layout = QStackedLayout()
        self.stacked_layout.addWidget(props_widget)
        self.stacked_layout.addWidget(self.placeholder_label)
        self.stacked_layout.setCurrentIndex(1)

        layout.addLayout(self.stacked_layout, 1)

    def update_status(self, new_status: DeviceStatus):
        self.current_status = new_status
        self.connect_btn.setText(self._connect_button_messages_dict[new_status])
        self.connect_btn.setEnabled(new_status != DeviceStatus.CONNECTING)
        self.device_props.set_connected(new_status != DeviceStatus.DISCONNECTED)

    def rename_device(self, new_name: str):
        if self.current_device is not None:
            ui_signals.devices_req.rename.emit(self.current_device, new_name)

    def connect_device(self):
        match self.current_status:
            case DeviceStatus.DISCONNECTED:
                ui_signals.devices_req.connect_.emit(self.current_device)
            case DeviceStatus.CONNECTED:
                ui_signals.devices_req.disconnect_.emit(self.current_device)

    def set_field(self, id: str, name: str, value: Any):
        if self.current_device != id:
            return
        if name == "name" or name == "id":  # Name and ID arent in the form
            return
        self.device_props.form.set_field(name, value)

    def _on_device_renamed(self, device_id: str, new_name: str):
        if device_id == self.current_device:
            self.device_header.set_device_name(new_name)

    def _on_device_status_changed(self, device_id: str, new_status: DeviceStatus):
        if device_id == self.current_device:
            self.device_header.set_status(new_status)
            self.update_status(new_status)
            self._track_runtime(device_id)

    def _track_runtime(self, device_id: str | None):
        for unsubscribe in self._runtime_unsubscribers:
            unsubscribe()
        self._runtime_unsubscribers.clear()
        self.device_props.form.set_runtime_connected(False)
        if device_id is None:
            return
        entry = global_config.device_store.get(device_id)
        if entry.status != DeviceStatus.CONNECTED or entry._device is None:
            return
        runtime = entry.device.runtime
        for name in self.device_props.form._runtime_labels:
            self.device_props.form.set_runtime_value(name, getattr(runtime, name))
        self.device_props.form.set_runtime_connected(True)
        self._runtime_unsubscribers.append(
            runtime.subscribe(
                lambda field, _old, new: self._runtime_changed.emit(
                    device_id, field, new
                )
            )
        )

    def _set_runtime_value(self, device_id: str, field: str, value: Any):
        if (
            device_id == self.current_device
            and self.current_status == DeviceStatus.CONNECTED
        ):
            self.device_props.form.set_runtime_value(field, value)

    def _on_field_changed(self, name: str, value: Any):
        if self.current_device is not None:
            ui_signals.devices_req.set_field.emit(self.current_device, name, value)

    def _on_device_selected(self, device_id: str | None):
        assert self.stacked_layout is not None
        self.current_device = device_id
        if device_id is not None:
            self.stacked_layout.setCurrentIndex(0)
            entry = global_config.device_store.get(device_id)
            self.device_header.set_device_name(entry.config.name)
            self.device_header.set_device_type(entry.type_name)
            self.device_header.set_status(entry.status)
            self.device_props.render_device(entry)
            self.update_status(entry.status)

            self._track_runtime(device_id)
        else:
            self._track_runtime(None)
            self.stacked_layout.setCurrentIndex(1)
