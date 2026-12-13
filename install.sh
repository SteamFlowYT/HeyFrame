#!/usr/bin/env bash
# Safe install. Preserve the existing microphone opt-in preference.
set -Eeuo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
APP="$HOME/.local/share/hey-frame-v3"
PREVIOUS="$HOME/.local/share/hey-frame"
BIN="$HOME/.local/bin/hey-frame"
UNIT="$HOME/.config/systemd/user/hey-frame.service"

printf '\nHey Frame 0.7.0 | Voice assistant and integrated Steam Frame recorder\n'
printf 'Installer preserves your opt-in listening setting; it never enables listening on a fresh installation.\n\n'
case "$(uname -m)" in aarch64|x86_64) : ;; *) echo 'Unsupported CPU: need Linux ARM64 (x86_64 for dev)' >&2; exit 1;; esac
for tool in python3 pw-record pw-play; do
  command -v "$tool" >/dev/null 2>&1 || { echo "Missing $tool" >&2; exit 1; }
done
python3 -c 'import sys; assert (3,10) <= sys.version_info[:2] <= (3,14), "Python 3.10-3.14 required"'

# Remember whether this user opted in to persistent listening before updating.
WAS_ENABLED=0
if command -v systemctl >/dev/null 2>&1 && systemctl --user is-enabled --quiet hey-frame.service 2>/dev/null; then
  WAS_ENABLED=1
fi
# Do not stop the working listener before dependency, model and voice checks.
# A failed update must leave the previous installation functioning.
SYSTEMCTL="$(command -v systemctl || true)"
if [[ -z "$SYSTEMCTL" && -x /usr/bin/systemctl ]]; then SYSTEMCTL=/usr/bin/systemctl; fi
if [[ -z "$SYSTEMCTL" ]]; then
  echo 'WARNING: systemctl is unavailable. Make sure old Hey Frame is stopped.' >&2
fi

if [[ -n "$SYSTEMCTL" ]] && "$SYSTEMCTL" --user is-active --quiet frame-dictation.service 2>/dev/null; then
  echo 'WARNING: frame-dictation.service is running. It may have caused Volume Up interference.'
  echo "This installer will NOT stop another developer's service. New Hey Frame cannot start until it is stopped."
fi

mkdir -p "$APP/models" "$HOME/.local/bin" "$HOME/.config/systemd/user"
STAGE="$(mktemp -d "$APP/.update-XXXXXXXX")"
BACKUP=""
SOURCE_REPLACED=0
RECORDER_REPLACED=0
HELPER_REPLACED=0
LOADER_REPLACED=0
SERVICE_STOPPED=0
cleanup_update() {
  result=$?
  trap - EXIT
  if [[ "$result" -ne 0 ]]; then
    if [[ "$SOURCE_REPLACED" = 1 ]]; then
      rm -rf -- "$APP/src"
      if [[ -n "$BACKUP" && -d "$BACKUP/src" ]]; then
        mv "$BACKUP/src" "$APP/src" || true
      fi
    fi
    if [[ "$RECORDER_REPLACED" = 1 ]]; then
      rm -rf -- "$APP/recorder"
      if [[ -n "$BACKUP" && -d "$BACKUP/recorder" ]]; then
        mv "$BACKUP/recorder" "$APP/recorder" || true
      fi
    fi
    if [[ "$HELPER_REPLACED" = 1 ]]; then
      rm -f -- "$HOME/.local/lib/sfrecorder/sfrecorder-grab"
      if [[ -f "$BACKUP/sfrecorder-grab" ]]; then
        cp -a -- "$BACKUP/sfrecorder-grab" "$HOME/.local/lib/sfrecorder/sfrecorder-grab" || true
      fi
    fi
    if [[ "$LOADER_REPLACED" = 1 ]]; then
      rm -f -- "$HOME/.local/lib/sfrecorder/libopenvr_api.so"
      if [[ -f "$BACKUP/libopenvr_api.so" ]]; then
        cp -a -- "$BACKUP/libopenvr_api.so" "$HOME/.local/lib/sfrecorder/libopenvr_api.so" || true
      fi
    fi
    if [[ "$SERVICE_STOPPED" = 1 && "$WAS_ENABLED" = 1 && -n "$SYSTEMCTL" ]]; then
      "$SYSTEMCTL" --user daemon-reload >/dev/null 2>&1 || true
      "$SYSTEMCTL" --user enable --now hey-frame.service >/dev/null 2>&1 || true
    fi
    echo 'Installation validation failed; previous listener preference restored where possible.' >&2
  fi
  rm -rf -- "$STAGE"
  if [[ -n "$BACKUP" && -d "$BACKUP" && "$result" -eq 0 ]]; then
    rm -rf -- "$BACKUP"
  fi
  exit "$result"
}
trap cleanup_update EXIT
mkdir -p "$STAGE/src"
cp "$HERE"/src/*.py "$STAGE/src/"
ln -s "$APP/models" "$STAGE/models"
if [[ ! -x "$APP/.venv/bin/python" ]]; then
  echo 'Creating isolated Python environment...'
  python3 -m venv "$APP/.venv" || {
    echo 'Python venv failed; nothing has been activated.' >&2
    exit 1
  }
fi
PY="$APP/.venv/bin/python"
"$PY" -m pip --version >/dev/null || {
  echo 'pip is missing inside the venv. Check the Steam Frame Python environment.' >&2
  exit 1
}
# Updating app Python does not require downloading/reinstalling native wheels
# when the pinned dependencies are already present and importable.
if "$PY" -c '
from importlib.metadata import version
import vosk, numpy, sherpa_onnx
n = tuple(int(x) for x in numpy.__version__.split(".")[:2])
assert version("vosk") == "0.3.45"
assert version("sherpa-onnx") == "1.13.8"
assert (1, 26) <= n < (3, 0)
' >/dev/null 2>&1; then
  echo 'Native speech dependencies are already installed; skipping pip reinstall.'
else
  printf '\nInstalling ARM64 native wheels and small Python packages...\n'
  "$PY" -m pip install --disable-pip-version-check \
      --only-binary=vosk,sherpa-onnx,numpy,cffi \
      'vosk==0.3.45' 'sherpa-onnx==1.13.8' 'numpy>=1.26,<3'
fi
"$PY" -m pip check
"$PY" -c 'import vosk, numpy, sherpa_onnx; print("Verified: vosk, numpy, sherpa_onnx", numpy.__version__)'

# Reuse downloaded models only if complete. Copies stay independent of old install.
if [[ -d "$PREVIOUS/models" ]]; then
  for name in vosk-model-small-en-us-0.15 vits-piper-en_US-glados; do
    if [[ ! -d "$APP/models/$name" && -d "$PREVIOUS/models/$name" ]]; then
      case "$name" in
        vosk*) [[ -s "$PREVIOUS/models/$name/am/final.mdl" ]] || continue;;
        *) [[ -s "$PREVIOUS/models/$name/en_US-glados.onnx" && -s "$PREVIOUS/models/$name/tokens.txt" && -d "$PREVIOUS/models/$name/espeak-ng-data" ]] || continue;;
      esac
      echo "Reusing local model: $name"
      cp -a --reflink=auto "$PREVIOUS/models/$name" "$APP/models/$name"
    fi
  done
fi
printf '\nDownloading any missing offline models...\n'
"$PY" "$STAGE/src/download_models.py" "$APP/models"
# Verify synth BEFORE installing service or exposing listener.
printf '\nTesting offline voice synthesis (no microphone)...\n'
"$PY" "$STAGE/src/assistant.py" doctor
"$PY" "$STAGE/src/assistant.py" check-asr
"$PY" "$STAGE/src/assistant.py" check-voice

# This package contains its own recorder engine and OpenVR/Pillow environment.
# Stage and validate before touching a working listener or helper. The pinned
# engine runs only on Steam Frame ARM64; x86_64 is for development/tests.
bash "$HERE/scripts/prepare-embedded-recorder.sh" "$APP" "$PY" "$STAGE"
# A recording may have started during model downloads: guard once more.
if [[ -d "$STAGE/recorder" ]] && python3 - <<'PY'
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
  echo 'A recorder process started while updating. Save that video before installing.' >&2
  exit 1
fi

# Only now stop the old service. This happens after all model and voice checks.
if [[ -n "$SYSTEMCTL" ]]; then
  "$SYSTEMCTL" --user disable --now hey-frame.service >/dev/null 2>&1 || true
  SERVICE_STOPPED=1
  if "$SYSTEMCTL" --user is-active --quiet hey-frame.service 2>/dev/null; then
    echo 'Old Hey Frame service did not stop. Abort, no files replaced.' >&2
    exit 1
  fi
fi
# Move the verified source into place in one directory rename. Keep the
# previous source for rollback if a later installer step fails.
BACKUP="$(mktemp -d "$APP/.previous-src-XXXXXXXX")"
SOURCE_REPLACED=1
if [[ -d "$APP/src" ]]; then
  mv "$APP/src" "$BACKUP/src"
fi
mv "$STAGE/src" "$APP/src"
# Preserve the old working recording engine until this update commits.
if [[ -d "$STAGE/recorder" ]]; then
  RECORDER_REPLACED=1
  if [[ -d "$APP/recorder" ]]; then
    mv "$APP/recorder" "$BACKUP/recorder"
  fi
  mv "$STAGE/recorder" "$APP/recorder"
  mkdir -p "$HOME/.local/lib/sfrecorder"
  if [[ -f "$STAGE/recorder-helper" ]]; then
    if [[ -e "$HOME/.local/lib/sfrecorder/sfrecorder-grab" ]]; then
      cp -a -- "$HOME/.local/lib/sfrecorder/sfrecorder-grab" "$BACKUP/sfrecorder-grab"
    fi
    mv "$STAGE/recorder-helper" "$HOME/.local/lib/sfrecorder/sfrecorder-grab"
    HELPER_REPLACED=1
  fi
  if [[ -f "$STAGE/libopenvr_api.so" ]]; then
    if [[ -e "$HOME/.local/lib/sfrecorder/libopenvr_api.so" ]]; then
      cp -a -- "$HOME/.local/lib/sfrecorder/libopenvr_api.so" "$BACKUP/libopenvr_api.so"
    fi
    install -m 644 "$STAGE/libopenvr_api.so" "$HOME/.local/lib/sfrecorder/libopenvr_api.so"
    LOADER_REPLACED=1
  fi
  if command -v getcap >/dev/null 2>&1 &&
      [[ -z "$(getcap "$HOME/.local/lib/sfrecorder/sfrecorder-grab" 2>/dev/null)" ]]; then
    echo 'Recorder capture permission was lost while installing; rolling back.' >&2
    exit 1
  fi
fi
cp "$HERE"/README.md "$APP/README.md"
cp "$HERE"/uninstall.sh "$APP/uninstall.sh"
chmod 755 "$APP/uninstall.sh"
if [[ -f "$HERE/THIRD-PARTY-NOTICES.md" ]]; then
  cp "$HERE/THIRD-PARTY-NOTICES.md" "$APP/THIRD-PARTY-NOTICES.md"
  mkdir -p "$APP/third_party"
  cp "$HERE/third_party/SFRecorder-GPL-3.0.txt" "$APP/third_party/SFRecorder-GPL-3.0.txt"
fi

# Only after validation and source replacement, replace launcher/user units.
cat > "$BIN" <<'EOF'
#!/usr/bin/env bash
exec "$HOME/.local/share/hey-frame-v3/.venv/bin/python" "$HOME/.local/share/hey-frame-v3/src/assistant.py" "$@"
EOF
chmod 755 "$BIN"
cat > "$UNIT" <<'EOF'
[Unit]
Description=Hey Frame (offline, hands-free Steam Frame voice utility)
After=pipewire.service wireplumber.service
StartLimitIntervalSec=60
StartLimitBurst=3

[Service]
Type=simple
ExecStart=%h/.local/bin/hey-frame run
Environment=PYTHONUNBUFFERED=1
Environment=HEY_FRAME_FAST_VOICE=1
EnvironmentFile=-%h/.config/hey-frame/settings.env
Restart=on-failure
RestartSec=6
Nice=12
NoNewPrivileges=true
TimeoutStopSec=8

[Install]
WantedBy=default.target
EOF
# One SteamVR dashboard owns both voice controls and embedded recording.
# It uses Hey Frame's own Python environment; no SFRecorder venv required.
DASH_BIN="$HOME/.local/bin/hey-frame-dashboard"
DASH_UNIT="$HOME/.config/systemd/user/hey-frame-dashboard.service"
cat > "$DASH_BIN" <<'DASH'
#!/usr/bin/env bash
set -euo pipefail
PY="$HOME/.local/share/hey-frame-v3/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
  echo "Hey Frame Python environment is missing." >&2
  exit 1
fi
exec "$PY" "$HOME/.local/share/hey-frame-v3/src/dashboard.py"
DASH
chmod 755 "$DASH_BIN"
cat > "$DASH_UNIT" <<'DASH'
[Unit]
Description=Hey Frame dedicated SteamVR dashboard
After=pipewire.service wireplumber.service
StartLimitIntervalSec=90
StartLimitBurst=3

[Service]
Type=simple
ExecStart=%h/.local/bin/hey-frame-dashboard
Restart=on-failure
RestartSec=8
Nice=13
# The separate native sfrecorder-grab executable needs file-capability
# elevation on exec. NoNewPrivileges=true would block CAP_SYS_ADMIN and
# silently break built-in recording. The MIC LISTENER remains restricted.
NoNewPrivileges=false
TimeoutStopSec=45

[Install]
WantedBy=default.target
DASH

# Do not overwrite any personal quotes on reinstall/update.
QUOTES="$HOME/.config/hey-frame/portal-quotes.txt"
if [[ ! -e "$QUOTES" ]]; then
  mkdir -p "$HOME/.config/hey-frame"
  printf '%s\n' '# Personal Portal quotes. One quote per line. This file stays on your headset.' > "$QUOTES"
  chmod 600 "$QUOTES"
fi

if [[ -n "$SYSTEMCTL" ]]; then
  "$SYSTEMCTL" --user daemon-reload || true
  # The dashboard uses Hey Frame's private venv. Unlike previous versions,
  # a separate SFRecorder installation is not necessary.
  if "$PY" -c 'import openvr, PIL' >/dev/null 2>&1; then
    echo 'Enabling one Hey Frame SteamVR dashboard with built-in recorder...'
    "$SYSTEMCTL" --user enable hey-frame-dashboard.service >/dev/null 2>&1 || true
    "$SYSTEMCTL" --user restart hey-frame-dashboard.service || true
  else
    echo 'Hey Frame dashboard cannot load OpenVR/Pillow. Check the installer log.' >&2
  fi
  # One recorder dashboard only. Keep the legacy binary, configuration and
  # recordings untouched, but disable its separate tab after the new one starts.
  if [[ -x "$APP/recorder/bin/sfrecorder" ]] &&
     { "$SYSTEMCTL" --user is-active --quiet sfrecorder.service 2>/dev/null ||
       "$SYSTEMCTL" --user is-enabled --quiet sfrecorder.service 2>/dev/null; }; then
    echo 'Disabling legacy SFRecorder dashboard tab (not deleting data)...'
    "$SYSTEMCTL" --user disable --now sfrecorder.service || true
  fi
  if [[ "$WAS_ENABLED" = 1 ]] && ! "$SYSTEMCTL" --user is-active --quiet frame-dictation.service 2>/dev/null; then
    echo 'Restoring your previously enabled Hey Frame background service...'
    "$SYSTEMCTL" --user enable --now hey-frame.service || true
  fi
fi
cat <<'EOF'

Install complete. Existing listening preference preserved when safe.

1) Test speakers: ~/.local/bin/hey-frame say "Frame voice system online"
2) Test microphone while speaking: ~/.local/bin/hey-frame mic-test
3) ONLY IF both work: ~/.local/bin/hey-frame start (enables future boot autostart)
4) Stop/disable at any time: ~/.local/bin/hey-frame stop

For GLaDOS mode: say "Hey Frame, is GLaDOS there?" or use dashboard toggle.
For normal mode: ~/.local/bin/hey-frame mode normal
For personal Portal quotes: ~/.local/bin/hey-frame add-quote "Your chosen quote"
For recording controls: use the Hey Frame tab; SFRecorder's separate tab is no longer needed.
Finished videos stay in ~/Videos/SFRecorder.
For diagnostic info: ~/.local/bin/hey-frame doctor
For testing without voice: ~/.local/bin/hey-frame test-command "battery"

No hardware button access or volume write capability is installed.
EOF
