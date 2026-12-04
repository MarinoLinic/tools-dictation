"""Startup never shows another instance; shortcut QA stays in an isolated folder."""
import json
import os
from pathlib import Path
import subprocess
import unittest
import uuid
from unittest.mock import Mock, patch

import dictate
from dictation import native


class StartupInstance(unittest.TestCase):
    def test_duplicate_native_acquisition_does_not_signal_show(self):
        name = 'Marino.ToolsDictation.QA.'+uuid.uuid4().hex
        owner, duplicate = native.SingleInstance(name), native.SingleInstance(name)
        try:
            self.assertTrue(owner.acquire())
            self.assertFalse(owner.poll_show())
            self.assertFalse(duplicate.acquire())
            self.assertFalse(owner.poll_show())
            self.assertTrue(duplicate.signal_show())
            self.assertTrue(owner.poll_show())
        finally:
            duplicate.close()
            owner.close()

    def test_fresh_background_process_keeps_native_hotkey_and_dispatches_without_capture(self):
        root = Path(__file__).resolve().parents[1]
        review = (Path.home()/'agent-files/trash/project-reviews/tools-dictation')/'startup-tests'/uuid.uuid4().hex
        review.parent.mkdir(parents=True, exist_ok=True)
        result = subprocess.run([str(root/'.venv/Scripts/python.exe'), str(root/'scripts/verify_background.py'), str(review)],
                                cwd=review.parent, capture_output=True, text=True, timeout=25)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertTrue(data['passed'])
        self.assertTrue(data['hidden'])
        self.assertTrue(data['native_hotkey_registered'])
        self.assertTrue(data['native_thread_alive'])
        self.assertTrue(data['fresh_background_event_loop'])
        self.assertEqual(data['qt_hotkey_events'], 1)
        self.assertFalse(data['microphone_opened'])
        self.assertFalse(data['keystrokes_generated'])
        self.assertEqual(data['api_requests'], 0)

    def test_background_existing_instance_does_not_show_or_quit_it(self):
        instance = Mock()
        instance.acquire.return_value = False
        with patch.object(native, 'SingleInstance', return_value=instance):
            self.assertEqual(dictate.main(['--background']), 0)
        instance.signal_show.assert_not_called()
        instance.signal_quit.assert_not_called()
        instance.close.assert_called_once()

    def test_normal_open_still_shows_existing_controls(self):
        instance = Mock()
        instance.acquire.return_value = False
        with patch.object(native, 'SingleInstance', return_value=instance):
            self.assertEqual(dictate.main([]), 0)
        instance.signal_show.assert_called_once()
        instance.signal_quit.assert_not_called()
        instance.close.assert_called_once()

    def test_installer_creates_one_background_shortcut_and_is_idempotent(self):
        root = Path(__file__).resolve().parents[1]
        review = (Path.home()/'agent-files/trash/project-reviews/tools-dictation')/'startup-tests'/uuid.uuid4().hex
        review.mkdir(parents=True)
        script = r'''
& $env:DICTATION_STARTUP_INSTALLER -StartupDirectory $env:DICTATION_TEST_STARTUP
if (!$?) { exit 1 }
$linkPath = Join-Path $env:DICTATION_TEST_STARTUP 'Dictation.lnk'
$before = (Get-Item -LiteralPath $linkPath).LastWriteTimeUtc.Ticks
& $env:DICTATION_STARTUP_INSTALLER -StartupDirectory $env:DICTATION_TEST_STARTUP
if (!$?) { exit 1 }
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($linkPath)
@{Target=$link.TargetPath; Arguments=$link.Arguments; WorkingDirectory=$link.WorkingDirectory;
  Count=@(Get-ChildItem -LiteralPath $env:DICTATION_TEST_STARTUP).Count;
  Unchanged=($before -eq (Get-Item -LiteralPath $linkPath).LastWriteTimeUtc.Ticks)} | ConvertTo-Json -Compress
'''
        result = subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', script],
                                cwd=review, env=dict(os.environ, DICTATION_STARTUP_INSTALLER=str(root/'scripts/install_startup.ps1'),
                                                    DICTATION_TEST_STARTUP=str(review)),
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(Path(data['Target']), root/'Dictation.exe')
        self.assertEqual(data['Arguments'], '--background')
        self.assertEqual(Path(data['WorkingDirectory']), root)
        self.assertEqual(data['Count'], 1)
        self.assertTrue(data['Unchanged'])
