# Cadence

Cadence is a Windows video review and annotation application for animation. Its interface is available in French and English. The application combines Python and Qt with native C++ rendering components.

## Features

- Frame stepping, looping, audio scrubbing and drawing keys. Markers support frame ranges, formatted comments, checkboxes and CSV or OpenTimelineIO interchange.
- Reference sequences with side-by-side, stacked, overlay, difference and wipe comparison.
- Drawing, text, vector shapes, selections and onion skins.
- Non-destructive trimming, reverse playback and per-clip Time Warp with editable curves, hold, blend, optical flow, RIFE and optional NVIDIA interpolation.
- Up to five media tracks with animated reordering. Timeline markers and drawing keys follow edits across linked video tracks.
- Resizable playback controls in panel layout mode, independent library and media sorting, and optional Flow Production Tracking links for clips.
- Favorite folders in file dialogs, local support tickets and direct access to capture and playback settings.
- Configurable playback and editing workspaces, playback bars that can stay visible, and file drops to the media, reference and playlist panels.
- Review movies, audio and studio image sequence export.
- Screen capture, with optional system audio, microphone and input indicators.
- Optional timeline synchronisation and drawing transfer with Blender and Maya.
- Background updates for per-user and writable portable installations, with signed package verification and rollback after an unsuccessful start.
- Persistent playlists, watched folders and temporary edits for the current session.
- Independent video overlay with optional always-on-top and opacity.
- Multiple Maya instances with explicit target selection.

## Installation

Windows 10 or 11, 64-bit. Download the [latest Windows application release](https://github.com/BaoGM/cadence/releases/latest). The application and installer do not have an Authenticode signature. The in-app updater verifies the signed update descriptor. Check the published hashes before installing. Entries marked as build dependencies are for developers only.

The default installation is per user. Cadence 2.0 installs alongside Windows 1.x and stores its preferences, library and cache in `%LOCALAPPDATA%/CadenceStudio-2`. For a portable copy, extract the complete archive and run `Cadence.exe`.

[Cadence for Linux](https://github.com/BaoGM/cadence/releases/tag/v1.18.0) is maintained on [feature/linux-port](https://github.com/BaoGM/cadence/tree/feature/linux-port). The default branch tracks Windows 2.x.

## Use

Double-click the empty viewer to open media. Use Help > Quick guide for controls. Playback and Editing modes can each have their own panel layout and timeline style. Settings also allow keyboard and mouse bindings to be changed.

The [French guide](assets/guide_fr.txt) and [English guide](assets/guide_en.txt) are included in the application.

## Source map

| Looking for | Start here |
| --- | --- |
| Application startup and editing state | [app.py](app.py), [model.py](model.py) |
| Video decoding, playback and GPU drawing | [media.py](media.py), [engine.py](engine.py), [native/](native/) |
| Timeline and workspaces | [widgets.py](widgets.py), [timeline_skin.py](timeline_skin.py), [workspace_modes.py](workspace_modes.py) |
| Shortcuts, language and user guides | [shortcut_defaults.py](shortcut_defaults.py), [ui_text.py](ui_text.py), [assets/](assets/) |
| Blender and Maya connectors | [integrations/](integrations/), [sync3d.py](sync3d.py) |
| Tests, build and distribution | [tests/](tests/), [packaging/](packaging/), [docs/BUILD.md](docs/BUILD.md) |

## Development

See [BUILD.txt](BUILD.txt), [build and release verification](docs/BUILD.md), and [contribution guidelines](CONTRIBUTING.md). Automated tests use a synthetic video generated from source; personal media and the former demonstration video are excluded.

## License

Cadence's original source code and logo are licensed under GPL-3.0-only. See [LICENSE](LICENSE) and [LICENSING.txt](LICENSING.txt). Third-party components and fonts retain their own licenses; see [THIRD_PARTY.md](THIRD_PARTY.md). This includes the obligation to provide corresponding sources when distributing binaries.

Maintained by [BaoGM](https://github.com/BaoGM). Copyright (C) 2026 Cadence contributors.

[Privacy](PRIVACY.md) | [Security](SECURITY.md) | [Code signing](CODE_SIGNING_POLICY.md) | [Uninstallation](docs/UNINSTALL.md)
