# DisplayScale

A **real 4D component** wrapping a C++ CLI to read the effective display scaling
currently applied to each monitor on **Windows 10 1703+ / Windows 11 x64** and
**macOS 11+** (Apple Silicon and Intel).
Read-only, on demand, with no visible UI or changes to the 4D host's DPI awareness.
This is not a native 4D plug-in.

## Scope and API

Repository, project, component and release identity: `DisplayScale`.
Namespace: `DisplayScale` (independent; check for conflicts in your host).
Feature class: `Display`; executable: `display-scale`; language: C++17.
4D project compatibilityVersion: 2060; local compiler baseline: tool4d 20.7 LTS.
No untested older 4D compatibility is promised.

```4d
var $display : cs.DisplayScale.Display
var $result; $monitor : Object
$display:=cs.DisplayScale.Display.new(Is Windows ? "Windows-x64" : "macOS-universal")
$result:=$display.monitors()
If ($result.ok)
  For each ($monitor; $result.value.monitors)
    ALERT($monitor.device+": "+String($monitor.scalePercent)+"%")
  End for each
Else
  ALERT($result.error.code+": "+$result.error.message)
End if
```

See the complete [Display API contract](component/DisplayScale/Documentation/Classes/Display.md).
Successful queries preserve `{ok:true,stdout,stderr,exitCode:0,value}`.
Failures retain diagnostics/status and never return partial lists or silently
assume 100%. Calls are synchronous with a 30-second timeout and fresh helper
state. `version()` checks the bundled CLI version.

`value` is `{protocol:2,platform:"windows"|"macos",monitors:[...]}`. Monitor fields
differ by `platform`; `bounds` are **not comparable across platforms**.

Windows (`platform:"windows"`):

| Field | Meaning |
| --- | --- |
| `device` | `MONITORINFOEXW.szDevice` identity for the current session/topology, not a permanent hardware GUID |
| `primary` | Primary monitor flag |
| `bounds` | `left`, `top`, `right`, `bottom` in physical desktop pixels; negative coordinates are valid |
| `dpi` | Effective DPI applied to a helper-owned per-monitor-aware window |
| `scalePercent` | `dpi / 96.0 * 100.0`, without integer or predefined scale-enum rounding |

120 DPI gives 125%; 144 gives 150%; fractional results remain Real values.
Applied effective scaling may differ slightly from a custom percentage entered
in Settings due to Windows DPI granularity. This is **not** a registry query,
pending custom scaling, panel physical DPI or a resolution ratio.
Results are primary first, then device-sorted. Enumeration indices are **not**
Windows Settings display numbers or 4D screen numbers.

macOS (`platform:"macos"`), CoreGraphics only:

| Field | Meaning |
| --- | --- |
| `device` | `display-<CGDirectDisplayID>`; valid for the current session/topology, not a permanent hardware ID |
| `primary` | `CGMainDisplayID` display |
| `bounds` | `CGDisplayBounds` in global **points** (origin top-left of the main display, y down) |
| `backingPixels` | `width`/`height` in pixels of the current display mode |
| `nativePixels` | `width`/`height` of the panel's native mode (`kDisplayModeNativeFlag`) |
| `backingScalePercent` | `backingPixels.width / (right - left) * 100`: 200 for any Retina mode |
| `scalePercent` | `nativePixels.width / (right - left) * 100`: effective UI size relative to physical pixels |

A default Retina laptop (3024-px panel, 1512-pt mode) reports 200%; with "More
space" (1800 pt) it reports 168% while `backingScalePercent` stays 200. There is
no `dpi` on macOS. Mirror sets appear once (`CGGetActiveDisplayList`). If a display flags no native mode (virtual/CI displays), the largest available mode is used. If no display is active (headless/locked remote
session), the CLI fails with `MACOS_API_ERROR`/`NO_MONITORS`; it never assumes 100%.

No Windows ARM64 promise, settings writes, automatic
event subscription, caching or 4D-window mapping. Remote/headless sessions expose
their own desktop topology, not necessarily physical monitors attached to the
console. No monitors and detected topology churn are explicit errors.

## Native implementation and protocol

The Windows executable declares **PerMonitorV2** DPI awareness in its own
manifest and checks the active process/thread context before creating HWNDs.
It uses `EnumDisplayMonitors` / `GetMonitorInfoW`, creates hidden non-activating
top-level helper windows inside each monitor and checks placement/identity
before using `GetDpiForWindow`. Windows and window-class registrations are
cleaned up. Enumeration is checked again to detect changed topology; no
indefinite retry. The helper does not change the host process's awareness.

Microsoft references:
[GetDpiForWindow](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getdpiforwindow),
[DPI awareness contexts](https://learn.microsoft.com/en-us/windows/win32/hidpi/dpi-awareness-context),
[EnumDisplayMonitors](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-enumdisplaymonitors).
`GetScaleFactorForMonitor` returns a predefined enum, so it is not used to
promise arbitrary custom percentages.
[GetDpiForMonitor](https://learn.microsoft.com/en-us/windows/win32/api/shellscalingapi/nf-shellscalingapi-getdpiformonitor)
warns against calling it from a per-monitor-aware thread; it is not this backend.

Strict UTF-8, protocol 2, **one JSON object plus LF**, including on Windows:

| Command | Exit | Streams |
| --- | --- | --- |
| `display-scale monitors` | 0 | stdout `{"protocol":2,"platform":"windows"|"macos","monitors":[...]}`; empty stderr |
| `display-scale --version` | 0 | stdout `{"protocol":2,"version":"21.0.1"}`; empty stderr |
| Invalid arguments | 2 | empty stdout; versioned error JSON on stderr |
| Unsupported platform, API/awareness/topology/no-monitor failure | 3 | empty stdout; versioned error JSON on stderr |

Error form: `{"protocol":2,"error":{"code":"CODE","message":"diagnostic"}}`.
The 4D generic adapter reports nonzero status as `cli_error`, preserving that
JSON on stderr and in `error.message`. No shell, undocumented DisplayConfig DPI
packets, registry heuristics or fallback DPI. Generic process/quoting
infrastructure remains separate from feature validation.

## Build and acceptance

Read [AGENTS.md](AGENTS.md) before changing identity or acceptance tooling.
C++17/CMake; Windows uses MSVC and the static CRT. The scaffold is MIT;
retain [LICENSE](LICENSE) and component redistribution notices. No third-party
feature library is bundled; vendor tool4d is not redistributable in Resources.
Compiler/runtime redistribution terms still require review.

Icon artwork lives at `assets/logo.png` (square, 8-bit, non-interlaced PNG;
RGBA or opaque RGB); `scripts/generate_icons.py` embeds it in `assets/logo.svg`
and installs both in the component `Resources/`. After replacing the artwork,
run the generator and commit all four files.

```sh
python3 -m unittest discover -s tests -v
python3 scripts/generate_icons.py --check
python3 scripts/build_cli.py --root . --target windows-x64   # on Windows x64
python3 scripts/build_cli.py --root . --target macos-arm64   # or macos-x64, natively
```

Windows builds/tests must execute on native Windows x64. Hosted runner tests
check **only that runner's actual topology**, not mixed-scale/custom/RDP physical
scenarios. Platform-independent conversion/error/protocol tests use fake backends on both
platforms; the macOS CLI tests observe the real active displays of the runner.
Test-only argument echo
helpers are never packaged. Follow [manual Windows acceptance](tests/manual-windows.md)
for mixed 100/125/150%, custom scaling, session changes, reconnects, negative
coordinates and Remote Desktop, and [manual macOS acceptance](tests/manual-macos.md)
for built-in/external/mirrored displays and "More space".

The native Windows job additionally runs `python scripts/check_windows_runtime.py`.
It verifies the generated Release|x64 MSVC project selects retail static `/MT`,
checks the actual compiled objects' `LIBCMT` directives, and uses the configured
compiler's `dumpbin /DEPENDENTS` on the provenance-bound executable. Only the
explicit Windows system DLL allowlist is accepted; dynamic/debug CRT or unexpected
imports fail CI. Evidence (`runtime-status.json`, imports and object directives)
is uploaded with `cli-windows-x64`. This is **not** a clean-machine deployment
test or a legal certification of the publisher's Visual Studio license.
The scaling import may be `SHCORE.dll` or the verified exact OS API-set contract
`api-ms-win-shcore-scaling-l1-1-1.dll`, documented for
[GetProcessDpiAwareness](https://learn.microsoft.com/en-us/windows/win32/api/shellscalingapi/nf-shellscalingapi-getprocessdpiawareness).
[API sets identify Windows loader contracts, not redistributable files](https://learn.microsoft.com/en-us/windows/win32/apiindex/windows-apisets).
No blanket API-set prefix or VC runtime DLL allowlist is used.

Local macOS 4D checks exercise the real macOS backend on the observed display
topology; they say nothing about Windows monitor detection. Releases ship a
universal macOS CLI and a Windows x64 CLI in one Developer ID signed, notarized
compiled ZIP (plus DMG and signing evidence); see Publish below. Local full
acceptance needs the three same-revision native artifacts (C++ cannot be
cross-built), so it is normally exercised by CI.

Native Windows 4D acceptance uses the free fixed tool4d
`package.json.tool_windows` pin (20.7 build 101905, Windows x64, SHA256-verified
`win/tool4d_win.tar.xz`, a bzip2 TAR despite its name). The downloader requires a
**native** Windows x64 host (ARM64 emulation is rejected) and installs
`.tools/tool4d/tool4d.exe`. The macOS-compiled package (`x86_64_generic` + `arm64_macOS_lib`) is loaded on
native Windows with `scripts/accept_package.py`; a Windows-only configuration
(`resource_targets: ["windows-x64"]`) can still be compiled on Windows, where
only `x86_64_generic` links
([#2](https://github.com/miyako/DisplayScale/issues/2)).

```sh
python scripts/ci_config.py download-tool4d --root .
python scripts/accept_package.py --root . --repository miyako/DisplayScale \
  --zip dist/DisplayScale.zip --tool4d .tools/tool4d/tool4d.exe
```

For tool4d 20.8, the compiled-package host check stages an exact-byte runtime
view of the archived `.4DZ`, `Resources/`, and `Libraries/` adjacent in
`Components/`. The helper verifies file inventories and bytes; the release ZIP
and verification inventory remain strictly `Contents/`.

`accept_package.py` needs the same-revision `build/windows-x64` CLI (for the
test-only echo helper) and the macOS-built `dist/DisplayScale.zip`, and runs the
unpacked compiled-ZIP host test. `accept_hosted.py` (macOS) runs assembly, source
host tests, compilation, packaging and, for releases, signing. Physical mixed-scale/RDP topologies
([manual checks](tests/manual-windows.md)) and Dependency-manager installation
remain separate, `not_run` acceptance. No release/tag is created by build or
package commands.

### Running workflows from the Actions tab

Both workflows are started with **Actions → Run workflow**:

* **CI** (any branch): configuration and Python checks, native CLI
  builds/tests on macOS x64/arm64 and Windows x64 (plus the Windows runtime-import
  check) and universal resource assembly. With the repository variable
  `FOURD_ENABLED=true`, `macos-host` runs source host, both-target compile,
  packaging and the unpacked compiled-ZIP host test, and `windows-host` loads
  that ZIP on native Windows 4D; `compiled-component` is retained for 30 days
  without publication.
* **Publish** (`main` only): choose **patch**, **minor** or **major**. The
  next version is computed from the highest stable `X.Y.Z` tag, counting the
  legacy `v0.1.1` tag only as a migration baseline. New release tags equal the
  version with **no `v` prefix**, as the 4D Dependency manager expects. The
  workflow stages the version surfaces (`scripts/bump_release.py`), then
  validates before committing anything: `ci_config.py validate --release`
  requires `FOURD_ENABLED=true` and both tool4d pins, and Apple signing is always
  required. Publish commits the version bump to `main`, builds the three native
  CLIs from that exact SHA, and on `macos-15` host-tests the source, compiles
  both targets, packages, signs with Developer ID, notarizes the DMG, repacks
  the ZIP from it and host-tests the exact final ZIP. The Windows CLI is
  **Authenticode signed** in the same run: the unsigned `display-scale.exe` and
  its `build-manifest.json` are staged and uploaded as
  `windows-unsigned-<run_id>-<run_attempt>` to the central reusable service
  [miyako/4d-windows-signing](https://github.com/miyako/4d-windows-signing)
  (Azure Trusted Signing, pinned by full commit SHA), the returned signed bytes
  plus `display-scale.exe.signing-evidence.json` are verified against the run
  identity and the manifest's `binary_sha256`, and the shipped ZIP — carrying
  the signed exe and its evidence — is re-verified on native Windows 4D with
  `Get-AuthenticodeSignature` before `windows-host` loads it. `windows-host` then
  loads that ZIP on native Windows 4D. The tag and release are created only after final
  asset validation. Register the Apple signing secrets (see AGENTS.md) in the
  repository before the first run; without them Publish fails closed. The
  Developer ID identity is derived from the imported certificate, so
  `CODESIGN_APPLE_ID` is only needed as an explicit override. Windows
  Authenticode additionally requires this repository to be enrolled once in the
  central service's `policy/signing-policy.json` (maintained in
  `miyako/4d-windows-signing`); an unenrolled repository fails closed at the
  signing service.

## Installation after an accepted release

Releases up to 0.1.3 are **Windows x64 only** and contain no macOS CLI. macOS
support (protocol 2) ships from the first release published after the signed
pipeline, and every such release is Developer ID signed and notarized
(`DisplayScale.dmg` and `DisplayScale-signing.json` accompany the ZIP). An
accepted dependency asset must be exactly `DisplayScale.zip`, containing
`DisplayScale.4dbase/Contents/Info.plist`,
`DisplayScale.4dbase/Contents/DisplayScale.4DZ`, and Resources/Libraries under
`Contents/`, with 4D source stripped and compiler-generated completion metadata
retained.
Use a compatible host's Dependency manager GitHub dependency
`miyako/DisplayScale` and an actually published tag, or copy the unpacked
`DisplayScale.4dbase` to the host's `Components/`. Dependency-manager download/
installation is separate acceptance; do not treat a local copy as evidence.
