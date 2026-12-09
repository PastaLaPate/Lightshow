import os
import threading
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QToolButton

from lightshow.gui.components.window_bars import ActivityBar, ModeBar
from lightshow.gui.utils.async_tasks import JobData, TaskRunner


class WindowBarsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_mode_selector(self):
        bar = ModeBar()
        live = bar.findChild(QToolButton, "liveModeButton")
        show = bar.findChild(QToolButton, "showModeButton")
        assert live is not None and show is not None
        self.assertTrue(live.isChecked())
        self.assertTrue(show.isEnabled())
        show.click()
        self.assertTrue(show.isChecked())
        self.assertFalse(live.isChecked())

    def test_job_progress_and_completion(self):
        runner = TaskRunner()
        bar = ActivityBar(runner)
        bar.show()
        release = threading.Event()

        def work(ctx):
            ctx.progress("Working", 0.5)
            release.wait(2)

        try:
            runner.submit(JobData(work))
            deadline = time.monotonic() + 2
            while bar.jobs.text() != "Working" and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.005)
            self.assertEqual(bar.progress.value(), 50)
            self.assertTrue(bar.progress.isVisible())
        finally:
            release.set()
            deadline = time.monotonic() + 2
            while runner.job_count and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.005)
        self.assertEqual(runner.job_count, 0)
        self.assertTrue(bar.progress.isHidden())
        bar.close()
