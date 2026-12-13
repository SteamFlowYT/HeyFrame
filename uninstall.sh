#!/usr/bin/env bash
set -Eeuo pipefail
# An active recorder must finish writing its MP4 before uninstalling.
if python3 - <<'PY'
from pathlib import Path
for item in Path('/proc').iterdir():
    if not item.name.isdigit():
        continue
    try:
        if (item / 'comm').read_text().strip() == 'sfrecorder':
            raise SystemExit(0)
    except (OSError, UnicodeError):
        continue
raise SystemExit(1)
PY
then
  echo 'A recording is in progress. Stop and save it before uninstalling Hey Frame.' >&2
  exit 1
fi

SYSTEMCTL="$(command -v systemctl || true)"
if [[ -z "$SYSTEMCTL" && -x /usr/bin/systemctl ]]; then SYSTEMCTL=/usr/bin/systemctl; fi
if [[ -n "$SYSTEMCTL" ]]; then
  "$SYSTEMCTL" --user disable --now hey-frame.service >/dev/null 2>&1 || true
  "$SYSTEMCTL" --user disable --now hey-frame-dashboard.service >/dev/null 2>&1 || true
  if "$SYSTEMCTL" --user is-active --quiet hey-frame.service 2>/dev/null || "$SYSTEMCTL" --user is-active --quiet hey-frame-dashboard.service 2>/dev/null; then
    echo 'Hey Frame is still running. Nothing removed.' >&2
    exit 1
  fi
fi
rm -f -- "$HOME/.local/bin/hey-frame" "$HOME/.local/bin/hey-frame-dashboard" "$HOME/.config/systemd/user/hey-frame.service" "$HOME/.config/systemd/user/hey-frame-dashboard.service"
if [[ -n "$SYSTEMCTL" ]]; then "$SYSTEMCTL" --user daemon-reload || true; fi
rm -rf -- "$HOME/.local/share/hey-frame-v3"
# Rust engine requires a fixed legacy helper path. Delete this privileged
# binary only if no separate SFRecorder installation still needs it.
if [[ ! -x "$HOME/.local/bin/sfrecorder" &&
      ! -f "$HOME/.local/share/sfrecorder/sfrecorder_tab.py" ]]; then
  rm -f -- "$HOME/.local/lib/sfrecorder/sfrecorder-grab" "$HOME/.local/lib/sfrecorder/libopenvr_api.so"
  rmdir -- "$HOME/.local/lib/sfrecorder" 2>/dev/null || true
fi
# Personal files, recordings and unrelated legacy software are preserved.
echo 'Hey Frame and its bundled recorder removed. Recordings, quotes and notes are preserved.'
