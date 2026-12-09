from functools import partial

from PySide6.QtCore import Qt, QTime, QTimer
from PySide6.QtWidgets import (
    QButtonGroup,
    QLabel,
    QProgressBar,
    QSizePolicy,
    QStatusBar,
    QToolBar,
    QToolButton,
    QWidget,
)

from lightshow.gui.types import WorkspaceTypes
from lightshow.gui.utils import ui_signals
from lightshow.gui.utils.async_tasks import TaskRunner


class ModeBar(QToolBar):
    def __init__(self, default: WorkspaceTypes = WorkspaceTypes.LIVE, parent=None):
        super().__init__("Mode", parent)
        self.setObjectName("modeBar")
        self.setMovable(False)
        self.setFloatable(False)

        self.current_mode: WorkspaceTypes = default

        spacer = QWidget(self)
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._spacer_action = self.addWidget(spacer)

        self.modes = QButtonGroup(self)
        self.modes.setExclusive(True)

        for name in WorkspaceTypes:
            button = QToolButton(self)
            button.setText(name.value)
            button.setObjectName(f"{name.lower()}ModeButton")
            button.setCheckable(True)
            button.clicked.connect(partial(self._button_clicked, name))

            self.modes.addButton(button)
            self.addWidget(button)

            if name == self.current_mode:
                button.setChecked(True)

    def _button_clicked(self, workspace_type: WorkspaceTypes, checked=False):
        ui_signals.selection.workspace.emit(workspace_type)


class ActivityBar(QStatusBar):
    def __init__(self, runner: TaskRunner, parent=None):
        super().__init__(parent)
        self.setObjectName("activityBar")
        self.setSizeGripEnabled(False)
        self._runner = runner

        self.clock = QLabel(self)
        self.clock.setObjectName("statusClock")
        self.addWidget(self.clock)
        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self._update_clock)
        self._clock_timer.start(1000)
        self._update_clock()

        self.jobs = QLabel(self)
        self.jobs.setObjectName("jobsLabel")
        self.progress = QProgressBar(self)
        self.progress.setObjectName("jobsProgress")
        self.progress.setFixedSize(100, 8)
        self.progress.setTextVisible(False)
        self.progress.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.addPermanentWidget(self.jobs)
        self.addPermanentWidget(self.progress)
        runner.jobs_changed.connect(self._jobs_changed)
        runner.job_progress.connect(self._job_progress)
        self._jobs_changed(runner.job_count)

    def _update_clock(self) -> None:
        self.clock.setText(QTime.currentTime().toString("HH:mm:ss"))

    def _jobs_changed(self, count: int) -> None:
        self.jobs.setText(
            f"{count} job{'s' if count != 1 else ''} running" if count else ""
        )
        self.progress.setVisible(count > 0)
        self.progress.setRange(0, 0)

    def _job_progress(self, message: str, fraction: float | None) -> None:
        if self._runner.job_count == 0:
            return
        if self._runner.job_count == 1:
            self.jobs.setText(message or "1 job running")
            if fraction is not None:
                self.progress.setRange(0, 100)
                self.progress.setValue(round(max(0.0, min(1.0, fraction)) * 100))
                return
        self.progress.setRange(0, 0)
