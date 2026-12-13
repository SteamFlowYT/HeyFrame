"""Local IPC into Hey Frame's *own* SteamVR dashboard recorder controller.

The single Hey Frame dashboard owns the engine. A separate SFRecorder tab
and sfrecorder.service are not needed. No shell commands or second recorder.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import socket


def recorder_socket() -> Path:
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}')
    return runtime / 'hey-frame' / 'vr-dashboard.sock'


def request(command: str, socket_path: Path | None = None, timeout: float = 1.5) -> str:
    if command not in ('start', 'stop', 'status'):
        raise ValueError('Unsupported recorder command')
    path = socket_path or recorder_socket()
    if not path.is_socket():
        return 'Hey Frame recorder is not connected. Open SteamVR and check the Hey Frame dashboard service.'
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(str(path))
            client.sendall(command.encode('ascii') + b'\n')
            data = client.recv(2048)
        reply = json.loads(data.decode('utf-8'))
        if not isinstance(reply, dict) or not isinstance(reply.get('message'), str):
            return 'Recorder did not return a valid status.'
        return reply['message'][:220]
    except (OSError, ValueError, UnicodeError, socket.timeout):
        return 'Hey Frame recorder dashboard is not responding. Restart hey-frame-dashboard.service.'
