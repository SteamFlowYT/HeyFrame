"""Hey Frame's integrated Steam Frame recording controller.

Uses the separately licensed GPL-3.0 SFRecorder *engine* installed into the
Hey Frame runtime. No SFRecorder dashboard, second service, or network socket
is required. A single SteamVR Hey Frame tab owns the process and mediates
dashboard and voice commands. The Rust engine receives commands over stdin
and reports JSON status over stdout.
"""
from __future__ import annotations

import configparser
import json
import logging
import os
from pathlib import Path
import queue
import shutil
import subprocess
import threading
import time
import tempfile

LOG = logging.getLogger('heyframe.recorder')
MIN_START_FREE = 1024 ** 3
AUTO_STOP_FREE = 256 * 1024 ** 2

def engine_path() -> Path:
    return Path.home() / '.local/share/hey-frame-v3/recorder/bin/sfrecorder'

def helper_path() -> Path:
    # sfrecorder's Rust engine expects precisely this location.
    return Path.home() / '.local/lib/sfrecorder/sfrecorder-grab'

def output_directory() -> Path:
    # Keep all older recordings in their existing folder.
    return Path.home() / 'Videos/SFRecorder'

def log_path() -> Path:
    return Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'hey-frame/recording.log'

def config_path() -> Path:
    return Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'hey-frame/recorder.ini'

def legacy_config_path() -> Path:
    return Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'sfrecorder/config.ini'

def legacy_dashboard_running() -> bool:
    """Never start a competing capture pipeline alongside the old tab."""
    try:
        p = subprocess.run(
            ['systemctl', '--user', 'is-active', '--quiet', 'sfrecorder.service'],
            timeout=2, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return p.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False

def another_recorder_running() -> bool:
    """Conservatively prevent two capture processes on the same headset."""
    try:
        for folder in Path('/proc').iterdir():
            if not folder.name.isdigit():
                continue
            try:
                if folder.stat().st_uid != os.getuid():
                    continue
                if (folder / 'comm').read_text().strip() == 'sfrecorder':
                    return True
            except (OSError, UnicodeError):
                continue
    except OSError:
        pass
    return False


def helper_unlocked(path: Path | None = None) -> bool:
    try:
        return bool(os.getxattr(path or helper_path(), 'security.capability'))
    except (OSError, ValueError):
        return False

def recorder_settings(path: Path | None = None, fallback: Path | None = None) -> dict:
    """Use Hey Frame config or the existing SFRecorder settings read-only."""
    chosen = path or config_path()
    if not chosen.is_file():
        chosen = fallback or legacy_config_path()
    parser = configparser.ConfigParser()
    try:
        parser.read(chosen, encoding='utf-8')
    except (OSError, UnicodeError, configparser.Error):
        pass
    data = parser['recorder'] if parser.has_section('recorder') else {}
    shape = data.get('shape', '16:9')
    eye = data.get('eye', 'auto')
    hud = data.get('hud', '1')
    mic = data.get('mic', '0')
    try:
        height = int(data.get('height', '0'))
    except (TypeError, ValueError):
        height = 0
    return dict(shape=shape if shape in ('16:9', 'raw') else '16:9',
                eye=eye if eye in ('auto', 'left', 'right') else 'auto',
                hud=hud not in ('0', 'false', 'off'),
                mic=mic in ('1', 'true', 'on'),
                height=max(-30, min(30, height)))

def save_recorder_settings(settings: dict, path: Path | None = None) -> None:
    """Atomically save recorder-only settings. Never overwrite SFRecorder data."""
    target = path or config_path()
    if target.is_symlink():
        raise ValueError('Refusing to overwrite a symlinked recorder config')
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    cfg = configparser.ConfigParser()
    cfg['recorder'] = {
        'shape': settings['shape'], 'eye': settings['eye'],
        'mic': '1' if settings['mic'] else '0',
        'hud': '1' if settings['hud'] else '0',
        'height': str(settings['height']),
    }
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                         prefix='.recorder-', dir=target.parent,
                                         delete=False) as out:
            temp = Path(out.name)
            cfg.write(out)
        temp.chmod(0o600)
        temp.replace(target)
    finally:
        if temp is not None and temp.exists():
            temp.unlink()


def _free_space(folder: Path) -> int | None:
    try:
        return shutil.disk_usage(folder).free
    except OSError:
        return None

class IntegratedRecorder:
    def __init__(self, binary: Path | None = None, destination: Path | None = None,
                 settings: dict | None = None, clock=time.monotonic,
                 process_factory=subprocess.Popen, legacy_checker=legacy_dashboard_running,
                 helper_check=helper_unlocked):
        self.binary = binary or engine_path()
        self.destination = destination or output_directory()
        self.settings = settings if settings is not None else recorder_settings()
        self.clock = clock
        self.process_factory = process_factory
        self.legacy_checker = legacy_checker
        self.helper_check = helper_check
        self.proc = None
        self._queue = queue.Queue()
        self._reported = {'state': 'idle', 'seconds': 0, 'file': '', 'message': ''}
        self._notice = 'Ready.'
        self._last_disk_check = 0.0
        self._last_disk_warning = False
        self._visible = False
        self._closing = False

    @property
    def active(self) -> bool:
        return self.proc is not None

    @property
    def state(self) -> str:
        if self.proc is None:
            return 'idle'
        return str(self._reported.get('state', 'starting'))

    @property
    def notice(self) -> str:
        return self._notice

    def _read_updates(self, proc):
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    try:
                        data = json.loads(line)
                        if (isinstance(data, dict) and
                                data.get('state') in ('starting', 'recording', 'paused',
                                                      'finishing', 'finished', 'error')):
                            self._queue.put((proc, data))
                    except (ValueError, UnicodeError):
                        continue
        except (OSError, ValueError):
            pass
        finally:
            self._queue.put((proc, None))

    def _send(self, action: str) -> bool:
        if not self.proc or not self.proc.stdin:
            return False
        try:
            self.proc.stdin.write(action + '\n')
            self.proc.stdin.flush()
            return True
        except (BrokenPipeError, OSError, ValueError):
            return False

    def toggle_option(self, option: str) -> str:
        """Change one explicitly supported option while the engine is idle."""
        if self.active:
            return 'Finish and save the current recording before changing settings.'
        values = dict(self.settings)
        if option == 'shape':
            values['shape'] = 'raw' if values['shape'] == '16:9' else '16:9'
        elif option == 'eye':
            values['eye'] = {'auto': 'left', 'left': 'right', 'right': 'auto'}[values['eye']]
        elif option in ('mic', 'hud'):
            values[option] = not values[option]
        else:
            return 'Unsupported recorder setting.'
        try:
            save_recorder_settings(values)
        except (OSError, ValueError):
            return 'Unable to save recorder settings.'
        self.settings = values
        self._notice = f'Recorder {option} setting updated.'
        return self._notice

    def start(self) -> str:
        self.poll()
        if self.active:
            return 'Recording is already active.'
        if self.legacy_checker():
            return ('The old SFRecorder dashboard is still running. Stop any recording '
                    'and disable sfrecorder.service before using the integrated recorder.')
        if another_recorder_running():
            return 'Another recorder engine is already running. Stop it before starting a new capture.'
        if not self.binary.is_file() or not os.access(self.binary, os.X_OK):
            return 'Built-in recorder is missing. Reinstall Hey Frame with recorder support.'
        if not self.helper_check():
            return 'Recorder panels are locked. Run the Hey Frame installer to unlock them.'
        try:
            self.destination.mkdir(parents=True, exist_ok=True)
        except OSError:
            return 'Recording directory is unavailable.'
        free = _free_space(self.destination)
        if free is None:
            return 'Recording storage is unavailable.'
        if free < MIN_START_FREE:
            return 'Less than one gigabyte free. Recording refused to protect your storage.'
        cfg = self.settings
        args = [str(self.binary), '--shape', cfg['shape'], '--eye', cfg['eye'],
                '--hud', 'show' if cfg['hud'] else 'hide',
                '--height', str(cfg['height'])]
        if cfg['mic']:
            args.append('--mic')
        log = log_path()
        try:
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open('wb') as err:
                proc = self.process_factory(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=err, text=True, bufsize=1)
        except OSError as exc:
            self._notice = 'Cannot launch recorder: ' + str(exc)[:75]
            return self._notice
        self.proc = proc
        self._reported = {'state': 'starting', 'seconds': 0, 'file': '', 'message': ''}
        self._notice = 'Recorder is starting.'
        self._last_disk_warning = False
        self._last_disk_check = self.clock()
        threading.Thread(target=self._read_updates, args=(proc,), daemon=True).start()
        if self._visible:
            self._send('pause')
        return 'Recorder is starting. Ask recording status to confirm.'

    def stop(self) -> str:
        self.poll()
        if not self.active:
            return 'There is no active recording.'
        if self.state in ('finishing', 'finished'):
            return 'Recorder is already finishing and saving video.'
        self._send('stop')
        self._notice = 'Saving recording...'
        return 'Stopping recording. Saving video.'

    def status(self) -> str:
        self.poll()
        if not self.active:
            return 'No recording in progress.'
        state = self.state
        if state == 'paused':
            return 'Recording paused while the Hey Frame dashboard is visible.'
        if state == 'recording':
            try:
                seconds = max(0, int(float(self._reported.get('seconds', 0))))
            except (TypeError, ValueError):
                seconds = 0
            return f'Recording active. {seconds} seconds captured.'
        if state in ('finished', 'finishing'):
            return 'Recorder is finishing and saving video.'
        if state == 'error':
            return 'Recorder reported an error. Check the Hey Frame recording log.'
        return 'Recorder is starting.'

    def set_dashboard_visible(self, visible: bool):
        if visible == self._visible:
            return
        self._visible = bool(visible)
        if self.proc is not None and self.state not in ('finishing', 'finished', 'error'):
            self._send('pause' if visible else 'resume')

    def poll(self):
        """Nonblocking state updates + disk protection, called by dashboard loop."""
        changed = False
        while True:
            try:
                proc, update = self._queue.get_nowait()
            except queue.Empty:
                break
            if proc is not self.proc:
                continue
            if update is None:
                if self.proc is not None and self.proc.poll() is not None:
                    final = self._reported
                    if final.get('state') == 'finished':
                        self._notice = 'Saved ' + Path(str(final.get('file') or '')).name[:75]
                    elif final.get('state') == 'error':
                        self._notice = 'Recording failed: ' + str(final.get('message') or '')[:100]
                    else:
                        self._notice = 'Recorder stopped. Check the recording log if unsaved.'
                    self.proc = None
                    changed = True
                continue
            self._reported = update
            changed = True
        # The end-of-output sentinel can arrive a tick later than process exit.
        if self.proc is not None and self.proc.poll() is not None and self._queue.empty():
            final = self._reported
            if final.get('state') == 'finished':
                self._notice = 'Saved ' + Path(str(final.get('file') or '')).name[:75]
            elif final.get('state') == 'error':
                self._notice = 'Recording failed: ' + str(final.get('message') or '')[:100]
            else:
                self._notice = 'Recorder stopped. Check the recording log if unsaved.'
            self.proc = None
            changed = True
        if self.proc is not None and self.clock() - self._last_disk_check >= 5:
            self._last_disk_check = self.clock()
            available = _free_space(self.destination)
            if available is not None and available < AUTO_STOP_FREE and not self._last_disk_warning:
                self._last_disk_warning = True
                self._notice = 'Low storage: stopping recording safely.'
                self._send('stop')
                changed = True
        return changed

    def close(self):
        """On SteamVR exit, request clean MP4 finalization, then close pipes."""
        if self._closing:
            return
        self._closing = True
        proc = self.proc
        if proc is None:
            return
        self._send('stop')
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        # Give the native encoder time to flush/finalize its MP4 before this
        # dashboard process exits. Never SIGKILL a recording in flight.
        try:
            proc.wait(timeout=25)
        except subprocess.TimeoutExpired:
            LOG.warning('Recorder is still finalizing after 25 seconds; leaving process alive.')
        except (OSError, ValueError):
            pass
        self.proc = None
