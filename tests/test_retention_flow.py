"""Automatic retention integration, without recycling any real files."""
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch
import uuid
from PySide6.QtWidgets import QApplication
from dictation.app import DictationApp


class RetentionFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt=QApplication.instance() or QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)

    def setUp(self):
        folder=Path.home()/'agent-files/trash/project-reviews/tools-dictation/.work/retention-flow'/uuid.uuid4().hex
        self.patches=[patch('dictation.app.native.WindowsService'),
                      patch('dictation.app.native.credential_exists',return_value=True),
                      patch('dictation.app.native.make_noactivate'),
                      patch('dictation.app.QTimer.singleShot'),
                      patch.object(DictationApp,'show')]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.app=DictationApp(folder=folder)
        self.app.timer.stop()

    def tearDown(self):
        self.app.closed=True
        self.app.overlay.close()
        self.app.close()
        self.app.deleteLater()
        QApplication.processEvents()

    def test_recording_and_cancelled_active_jobs_defer_automatic_cleanup(self):
        with patch('dictation.app.threading.Thread') as thread:
            self.app.state='recording'
            self.app._schedule_retention()
            self.app.state='ready'
            self.app._active_jobs.add('still-saving')
            self.app._schedule_retention()
        thread.assert_not_called()
        self.assertTrue(self.app._retention_again)

    def test_worker_gets_protected_current_and_inflight_ids(self):
        self.app.current_record=self.app.recovery.create()
        protected_id=self.app.current_record.id
        calls=[]
        class DeferredThread:
            def __init__(self,target,**kwargs): calls.append(target)
            def start(self): pass
        with patch('dictation.app.threading.Thread',DeferredThread), \
             patch('dictation.app.prune_completed',return_value={'error':None,'recycled':0}) as prune:
            self.app._schedule_retention()
            calls[0]()
            self.app.poll()
        prune.assert_called_once_with(self.app.recovery,10,protect_ids={protected_id})
        self.assertFalse(self.app._retention_running)

    def test_reediting_a_completed_backup_makes_it_unfinished_before_pruning(self):
        record=self.app.recovery.create()
        record.save_text('raw','Original completed text')
        record.mark_completed('confirmed')
        self.app.current_record=record
        self.app._set_text('New unchecked edits')
        self.assertTrue(self.app._save_draft())
        self.assertFalse(self.app.recovery.load(record.id).completed)

    def test_quit_waits_for_own_cleanup_and_exits_after_result(self):
        self.app._retention_running=True
        self.app.quit()
        self.assertFalse(self.app.closed)
        self.assertTrue(self.app._quit_after_retention)
        self.app.events.put(('retention_finished',{'error':None,'recycled':0}))
        with patch.object(QApplication,'quit'):
            self.app.poll()
        self.assertTrue(self.app.closed)

    def test_disabled_retention_clears_a_deferred_request(self):
        self.app.settings.backup_count=0
        self.app._retention_again=True
        with patch('dictation.app.threading.Thread') as thread:
            self.app._schedule_retention()
        thread.assert_not_called()
        self.assertFalse(self.app._retention_again)
