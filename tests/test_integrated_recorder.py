"""Hardware-free regression tests for Hey Frame's bundled recorder."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(SRC))
from embedded_recorder import IntegratedRecorder, recorder_settings, save_recorder_settings
from dashboard import DashboardSocket
from recording import request as recorder_request, recorder_socket


class FakeInput(io.StringIO):
    def close(self):
        # Keep test-visible writes readable after the controller closes stdin.
        pass


class FakeProcess:
    def __init__(self):
        self.stdin = FakeInput()
        self.stdout = io.StringIO()
        self.returncode = None
    def poll(self):
        return self.returncode
    def wait(self, timeout=None):
        return 0


class RecorderTests(unittest.TestCase):
    def make_recorder(self, root: Path, legacy=False, unlocked=True):
        binary = root / 'recorder'
        binary.write_bytes(b'fake recorder')
        binary.chmod(0o755)
        output = root / 'videos'
        process = FakeProcess()
        spawned = []
        def factory(args, **kwargs):
            spawned.append((args, kwargs))
            return process
        recorder = IntegratedRecorder(binary=binary, destination=output,
                    legacy_checker=lambda: legacy, helper_check=lambda: unlocked,
                    process_factory=factory,
                    settings={'shape':'16:9','eye':'auto','hud':True,'mic':False,'height':0})
        return recorder, process, spawned

    def test_one_engine_used_by_dashboard_and_voice(self):
        with tempfile.TemporaryDirectory() as td, patch(
                'embedded_recorder._free_space', return_value=2**31), patch(
                'embedded_recorder.log_path', return_value=Path(td) / 'rec.log'):
            recorder, proc, spawned = self.make_recorder(Path(td))
            self.assertIn('starting', recorder.start().lower())
            self.assertEqual(len(spawned), 1)
            self.assertEqual(spawned[0][0][:3],
                             [str(Path(td) / 'recorder'), '--shape', '16:9'])
            self.assertNotIn('--mic', spawned[0][0])
            self.assertEqual(recorder.start(), 'Recording is already active.')
            self.assertEqual(len(spawned), 1)
            recorder._queue.put((proc, {'state':'recording','seconds':42.9,
                                        'message':'','file':''}))
            self.assertEqual(recorder.status(), 'Recording active. 42 seconds captured.')
            self.assertIn('Stopping recording', recorder.stop())
            self.assertIn('stop\n', proc.stdin.getvalue())
            self.assertTrue(recorder.active)
            recorder._queue.put((proc, {'state':'finished','seconds':43,
                                        'message':'','file':'/home/abc/video.mp4'}))
            proc.returncode = 0
            recorder._queue.put((proc, None))  # Reader EOF after native final status
            recorder.poll()
            self.assertFalse(recorder.active)
            self.assertIn('Saved video.mp4', recorder.notice)

    def test_menu_visibility_pauses_and_resumes(self):
        with tempfile.TemporaryDirectory() as td, patch(
                'embedded_recorder._free_space', return_value=2**31), patch(
                'embedded_recorder.log_path', return_value=Path(td) / 'rec.log'):
            recorder, process, _ = self.make_recorder(Path(td))
            recorder.set_dashboard_visible(True)
            recorder.start()
            self.assertIn('pause\n', process.stdin.getvalue())
            recorder.set_dashboard_visible(False)
            self.assertIn('resume\n', process.stdin.getvalue())

    def test_refuses_duplicate_separate_dashboard(self):
        with tempfile.TemporaryDirectory() as td:
            recorder, _, spawned = self.make_recorder(Path(td), legacy=True)
            self.assertIn('old SFRecorder dashboard', recorder.start())
            self.assertEqual(spawned, [])

    def test_refuses_locked_helper(self):
        with tempfile.TemporaryDirectory() as td:
            recorder, _, spawned = self.make_recorder(Path(td), unlocked=False)
            self.assertIn('panels are locked', recorder.start())
            self.assertFalse(spawned)

    def test_refuses_low_storage_without_spawning(self):
        with tempfile.TemporaryDirectory() as td, patch(
                'embedded_recorder._free_space', return_value=1024):
            recorder, _, spawned = self.make_recorder(Path(td))
            self.assertIn('Less than one gigabyte', recorder.start())
            self.assertEqual(spawned, [])

    def test_low_disk_requests_clean_stop(self):
        clock=[0.]
        with tempfile.TemporaryDirectory() as td, patch(
                'embedded_recorder._free_space', side_effect=[2**31, 1000, 1000]), patch(
                'embedded_recorder.log_path', return_value=Path(td) / 'rec.log'):
            recorder, proc, _ = self.make_recorder(Path(td))
            recorder.clock=lambda:clock[0]
            recorder.start()
            clock[0]=6.0
            self.assertTrue(recorder.poll())
            self.assertIn('stop\n', proc.stdin.getvalue())
            self.assertIn('Low storage',recorder.notice)
            clock[0]=12.0
            recorder.poll()
            self.assertEqual(proc.stdin.getvalue().count('stop\n'),1)

    def test_closing_dashboard_requests_save_not_kill(self):
        with tempfile.TemporaryDirectory() as td, patch(
                'embedded_recorder._free_space', return_value=2**31), patch(
                'embedded_recorder.log_path', return_value=Path(td) / 'rec.log'):
            recorder, proc, _ = self.make_recorder(Path(td))
            recorder.start()
            recorder.close()
            self.assertEqual(proc.stdin.getvalue(), 'stop\n')
            self.assertFalse(recorder.active)

    def test_reads_existing_recorder_settings_without_rewriting(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            legacy=root/'legacy.ini'
            legacy.write_text('[recorder]\nshape = raw\neye = right\nmic = 1\nhud = 0\nheight = 8\n')
            new=root/'missing.ini'
            settings=recorder_settings(new, legacy)
            self.assertEqual(settings, dict(shape='raw',eye='right',
                    hud=False,mic=True,height=8))
            self.assertFalse(new.exists())
            self.assertIn('shape = raw',legacy.read_text())

    def test_broken_settings_fail_safe(self):
        with tempfile.TemporaryDirectory() as td:
            cfg=Path(td)/'settings.ini'
            cfg.write_text('[recorder]\nshape=../../\neye=top\nheight=9999\n')
            settings=recorder_settings(cfg)
            self.assertEqual(settings['shape'],'16:9')
            self.assertEqual(settings['eye'],'auto')
            self.assertEqual(settings['height'],30)

    def test_local_voice_and_dashboard_use_same_socket(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'dashboard.sock'
            server=DashboardSocket(path)
            calls=[]
            result=[]
            def handler(action):
                calls.append(action)
                return 'Recording active. 19 seconds captured.'
            def client():
                result.append(recorder_request('status',path))
            try:
                thread=threading.Thread(target=client)
                thread.start()
                thread.join(timeout=0.01)
                server.poll(handler)
                thread.join(timeout=2)
                self.assertEqual(calls,['status'])
                self.assertEqual(result,['Recording active. 19 seconds captured.'])
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            finally:
                server.close()
            self.assertFalse(path.exists())

    def test_dashboard_socket_rejects_competing_live_instance(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/'dashboard.sock'
            first = DashboardSocket(path)
            try:
                initial = path.stat().st_ino
                with self.assertRaisesRegex(RuntimeError,'already running'):
                    DashboardSocket(path)
                self.assertEqual(path.stat().st_ino, initial)
                response = []
                def client():
                    response.append(recorder_request('status',path))
                worker=threading.Thread(target=client)
                worker.start()
                worker.join(timeout=0.01)
                first.poll(lambda _: 'No recording in progress.')
                worker.join(timeout=2)
                self.assertEqual(response,['No recording in progress.'])
            finally:
                first.close()

    def test_saves_own_preferences_without_changing_old_recorder(self):
        with tempfile.TemporaryDirectory() as td:
            directory=Path(td)
            old=directory/'legacy.ini'
            old.write_text('[recorder]\\nshape=16:9\\nmic=0\\n')
            settings={'shape':'raw','eye':'right','mic':True,'hud':False,'height':5}
            new=directory/'hey-frame.ini'
            save_recorder_settings(settings,new)
            self.assertEqual(recorder_settings(new,old),settings)
            self.assertIn('mic=0',old.read_text())
            self.assertEqual(new.stat().st_mode & 0o777, 0o600)
            self.assertNotEqual(new.read_bytes(),old.read_bytes())

    def test_internal_socket_path_not_separate_sfrecorder(self):
        self.assertIn('hey-frame', str(recorder_socket()))
        self.assertNotIn('sfrecorder', str(recorder_socket()))

    def test_installer_no_sfrecorder_venv_dependency(self):
        text = (SRC.parent/'install.sh').read_text()
        self.assertNotIn('/sfrecorder/venv/',text)
        self.assertIn('prepare-embedded-recorder.sh',text)
        script = (SRC.parent/'scripts/prepare-embedded-recorder.sh').read_text()
        self.assertIn('362cd173aa497def9464d55d57e8250998b2413bc99585cb2cce2b248c26589f',script)


if __name__ == '__main__':
    unittest.main()
