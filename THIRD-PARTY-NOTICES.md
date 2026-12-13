# Third-party recorder and runtime notices

Hey Frame v0.7.0 integrates capture controls into its single SteamVR dashboard,
but the recording engine is an independent program with its own license.

## SFRecorder recording engine

- **Component:** `sfrecorder` and `sfrecorder-grab` Linux aarch64 binaries.
- **Author and upstream project:** MWGIH, [MWGIH/SFRecorder](https://github.com/MWGIH/SFRecorder).
- **Maintained SteamFlow fork:** [SteamFlowYT/SFRecorder](https://github.com/SteamFlowYT/SFRecorder).
- **Pinned source:** [v0.1.4 source tree](https://github.com/SteamFlowYT/SFRecorder/tree/v0.1.4), or [download source archive](https://github.com/SteamFlowYT/SFRecorder/archive/refs/tags/v0.1.4.tar.gz).
- **License:** GPL-3.0-only. See [full license text](third_party/SFRecorder-GPL-3.0.txt).
- **Recording engine archive:** `sfrecorder-aarch64.tar.gz`, SHA-256 `362cd173aa497def9464d55d57e8250998b2413bc99585cb2cce2b248c26589f`.
- **Installer behavior:** Downloaded as a verified, pinned standalone binary; controlled over stdin/stdout from the Hey Frame dashboard. **No upstream Python dashboard, voice socket, or standalone SFRecorder service is installed.** The helper must have a privileged Linux capability to access scanout frames; Hey Frame requests it when necessary.

The Rust engine requires its helper at `~/.local/lib/sfrecorder/sfrecorder-grab`, a fixed path inside the upstream engine. This is a private runtime component of the integrated install, not a separately managed recorder application.

## FFmpeg runtime libraries

- **Component:** FFmpeg 7.1.1 libraries built by the SFRecorder release workflow.
- **Source:** [FFmpeg 7.1.1](https://ffmpeg.org/releases/ffmpeg-7.1.1.tar.xz), licensed under the FFmpeg project's applicable LGPL terms; consult [FFmpeg legal information](https://ffmpeg.org/legal.html). The source is built with a minimal shared AAC/MP4 configuration.
- **Archive:** `ffmpeg-libs-aarch64.tar.gz`, SHA-256 `26e37024f1ca4895f47629cdaef265f966e65e443ae3310c5c683d01daceac5b`.
- **Installation:** The shared libraries live in Hey Frame's bundled recorder runtime, not the system directories.

## Valve OpenVR loader

The SteamVR interface uses the Linux ARM64 loader from the upstream
[ValveSoftware/openvr v2.12.14](https://github.com/ValveSoftware/openvr/tree/v2.12.14).
See Valve's repository for its own licensing and source code.

## User data and compatibility

Existing recordings remain under `~/Videos/SFRecorder`. Hey Frame reads the
older SFRecorder recording preferences when a new Hey Frame preferences file
does not yet exist. Legacy software is **not deleted**: the separate dashboard
service is disabled after the integrated installation succeeds, provided no
capture is running. Recording is never silently stopped during an upgrade.

Hey Frame's Python integration is independently written to the documented
command/status protocol; SFRecorder's Rust program is an independent binary.
