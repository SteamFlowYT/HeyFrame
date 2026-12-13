#!/usr/bin/env bash
# Stage the GPL-3.0 SFRecorder *engine* for a single bundled Hey Frame install.
# No SFRecorder daemon or dashboard is installed. No recording is interrupted.
# Arguments: APP_DIR PYTHON_VENV_EXECUTABLE STAGING_DIR
set -Eeuo pipefail
APP="${1:?app directory required}"
PY="${2:?venv python required}"
STAGE="${3:?staging directory required}"
ARCH="$(uname -m)"
if [[ "$ARCH" != aarch64 ]]; then
  echo 'Integrated capture engine is aarch64-only; skipping engine on this development machine.'
  exit 0
fi
command -v curl >/dev/null
command -v tar >/dev/null
command -v sha256sum >/dev/null
command -v sudo >/dev/null || { echo 'sudo required to grant panel capture capability.' >&2; exit 1; }

# Never overwrite the capture helper while ANY recording is ongoing, including
# a recording started by the separate legacy SFRecorder dashboard.
if python3 - <<'PY'
from pathlib import Path
for entry in Path('/proc').iterdir():
    if not entry.name.isdigit():
        continue
    try:
        if (entry / 'comm').read_text().strip() == 'sfrecorder':
            raise SystemExit(0)
    except (OSError, UnicodeError):
        continue
raise SystemExit(1)
PY
then
  echo 'A video is recording right now. Stop and save it before updating Hey Frame.' >&2
  exit 1
fi

TAG=v0.1.4
BASE="https://github.com/SteamFlowYT/SFRecorder/releases/download/$TAG"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/hey-frame-recorder.XXXXXXXX")"
trap 'rm -rf -- "$TMP"' EXIT
download() {
  local asset="$1" digest="$2"
  curl -fsSL --retry 2 --connect-timeout 12 --max-time 180 \
    "$BASE/$asset" -o "$TMP/$asset"
  printf '%s  %s\n' "$digest" "$TMP/$asset" | sha256sum -c - >/dev/null
}
echo 'Downloading verified SteamFlow Recorder engine (GPL-3.0, pinned v0.1.4)...'
download sfrecorder-aarch64.tar.gz \
  362cd173aa497def9464d55d57e8250998b2413bc99585cb2cce2b248c26589f
download ffmpeg-libs-aarch64.tar.gz \
  26e37024f1ca4895f47629cdaef265f966e65e443ae3310c5c683d01daceac5b

# Release archives must contain only known root-level files. Never trust a
# tar archive to extract arbitrary paths, links or device nodes on the headset.
verify_members() {
  local archive="$1" pattern="$2" member
  while IFS= read -r member; do
    member="${member#./}"
    [[ "$member" == "." || -z "$member" ]] && continue
    [[ "$member" =~ $pattern ]] || {
      echo "Unexpected recorder archive entry: $member" >&2
      return 1
    }
  done < <(tar -tzf "$archive")
}
verify_members "$TMP/sfrecorder-aarch64.tar.gz" '^(sfrecorder|sfrecorder-grab)$'
verify_members "$TMP/ffmpeg-libs-aarch64.tar.gz" '^lib(avcodec|avformat|avutil|swresample)\.so\.[0-9.]+$'
mkdir -p "$TMP/engine" "$STAGE/recorder/bin" "$STAGE/recorder/lib/sfrecorder"
tar -xzf "$TMP/sfrecorder-aarch64.tar.gz" -C "$TMP/engine" --no-same-owner --no-same-permissions
test -s "$TMP/engine/sfrecorder"
test -s "$TMP/engine/sfrecorder-grab"
install -m 755 "$TMP/engine/sfrecorder" "$STAGE/recorder/bin/sfrecorder"
tar -xzf "$TMP/ffmpeg-libs-aarch64.tar.gz" -C "$STAGE/recorder/lib/sfrecorder" --no-same-owner --no-same-permissions

# The Rust engine's documented fixed helper/loader paths are under
# ~/.local/lib/sfrecorder. Only the engine itself is stored in Hey Frame.
HELPER="$HOME/.local/lib/sfrecorder/sfrecorder-grab"
NEW_VERSION="$("$TMP/engine/sfrecorder-grab" --version 2>/dev/null || true)"
CURRENT_VERSION=""
[[ -x "$HELPER" ]] && CURRENT_VERSION="$("$HELPER" --version 2>/dev/null || true)"
if [[ -n "$NEW_VERSION" && "$NEW_VERSION" == "$CURRENT_VERSION" ]] &&
   [[ -n "$(getcap "$HELPER" 2>/dev/null)" ]]; then
  echo 'Existing compatible capture helper is already unlocked; preserving it.'
else
  install -m 755 "$TMP/engine/sfrecorder-grab" "$STAGE/recorder-helper"
  if ! sudo -n setcap cap_sys_admin+ep "$STAGE/recorder-helper" 2>/dev/null; then
    # The supported curl | bash bootstrap reads stdin from a PIPE, even
    # inside Konsole. Prompt through the controlling terminal explicitly.
    if [[ -r /dev/tty && -t 1 ]]; then
      echo 'Steam Frame needs the same one-time panel capture permission as SFRecorder.'
      sudo setcap cap_sys_admin+ep "$STAGE/recorder-helper" </dev/tty
    else
      echo 'Cannot grant capture permission without terminal interaction. Install from Konsole.' >&2
      exit 1
    fi
  fi
  [[ -n "$(getcap "$STAGE/recorder-helper" 2>/dev/null)" ]] || {
    echo 'Recorder helper capability could not be verified.' >&2
    exit 1
  }
fi

# OpenVR needs Valve's ARM64 loader. Install this in the Hey Frame venv,
# eliminating the old dependency on the separate SFRecorder Python venv.
if "$PY" -c '
from importlib.metadata import version
assert version("openvr") == "2.12.1401"
parts = tuple(int(x) for x in version("Pillow").split(".")[:2])
assert (10, 1) <= parts < (12, 0)
' >/dev/null 2>&1; then
  echo 'Hey Frame OpenVR and Pillow packages are already installed.'
else
  "$PY" -m pip install --disable-pip-version-check --quiet \
     'openvr==2.12.1401' 'pillow>=10.1,<12'
fi
LOADER_URL='https://raw.githubusercontent.com/ValveSoftware/openvr/v2.12.14/bin/linuxarm64/libopenvr_api.so'
curl -fsSL --retry 2 --connect-timeout 12 --max-time 90 "$LOADER_URL" -o "$STAGE/libopenvr_api.so"
test -s "$STAGE/libopenvr_api.so"
# Add the ARM loader BEFORE attempting import; pyopenvr's stock loader targets
# desktop architectures, as documented by the SFRecorder fork.
PKG_DIR="$("$PY" -c 'import importlib.util, pathlib; print(pathlib.Path(importlib.util.find_spec("openvr").origin).parent)')"
test -d "$PKG_DIR"
install -m 644 "$STAGE/libopenvr_api.so" "$PKG_DIR/libopenvr_api_64.so"
"$PY" -c 'import openvr, PIL; print("Integrated SteamVR dashboard runtime: OK")'
"$STAGE/recorder/bin/sfrecorder" --version
echo 'Verified embedded recorder engine, native libraries and dashboard runtime.'
