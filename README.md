<h1 align="center">
  Syntax
  <a href="https://github.com/Astraliscute/Syntax/releases/latest"><img src="https://img.shields.io/github/v/release/Astraliscute/Syntax?label=Latest%20Release" alt="Latest Release"></a>
</h1>

<h3 align="center">A Windows FFlag Manager</h3>

<p align="center">Fast Flags, Locked In. Built for Speed & Stability.</p>

<p align="center">
  <img src="https://img.shields.io/github/downloads/Astraliscute/Syntax/total?label=Downloads&color=brightgreen" alt="Downloads">
  <img src="https://img.shields.io/github/license/Astraliscute/Syntax" alt="Syntax License">
</p>

<p align="center">
  <img src="https://img.shields.io/github/repo-size/Astraliscute/Syntax?label=Repository%20Size" alt="Repository Size">
  <img src="https://img.shields.io/github/languages/code-size/Astraliscute/Syntax?label=Code%20Size" alt="Code Size">
  <img src="https://img.shields.io/github/languages/top/Astraliscute/Syntax?label=Top%20Language" alt="Top Language">
  <img src="https://img.shields.io/github/commit-activity/m/Astraliscute/Syntax?label=Monthly%20Commits" alt="Monthly Commits">
  <img src="https://img.shields.io/github/issues/Astraliscute/Syntax?label=Issues" alt="Issues">
</p>

<p align="center">
  <sub>Enjoying Syntax? <strong><a href="https://github.com/Astraliscute/Syntax">Give it a star</a></strong> and join the <a href="https://discord.gg/98HWke3zMg">Discord Server</a>.</sub>
</p>

<p align="center">
  <a href="https://github.com/Astraliscute/Syntax/releases/latest">Download</a> ·
  <a href="https://github.com/Astraliscute/Syntax/issues">Report an Issue</a>
</p>

<p align="center">
  <strong>Server:</strong> <a href="https://discord.gg/98HWke3zMg">Syntax Discord Server</a>
</p>

---

## Discord Server and Support

For support, announcements, Server FFlag presets, and discussions, visit the [Syntax Discord Server](https://discord.gg/98HWke3zMg).

## Table Of Contents

- [Offsets and Built-In Offset Dumper](#offsets-and-built-in-offset-dumper)
- [Build and Verify](#build-and-verify)
- [Issues](#issues)
- [Credits](#credits)

## Features

* **Automatic Memory Locking** — Syntax locks FFlags from memory automatically.
* **FFlag Browser** — Browse and inspect available FFlags directly inside Syntax.
* **Debloat FFlags** — Remove FFlags that were deleted from the offsets (Roblox file).
* **Server FFlags** — Share or upload FFlag presets via the Syntax Discord Server.

#### How to Run

Open `syntax.exe` on 64-bit Windows 10/11

For source users (64-bit Python 3.10+):

```powershell
py -3 -m pip install -r requirements.txt
py -3 main.py

```

On Linux, `pre-main.sh` opens `ui.html` in the default browser (Firefox if it is
the default), skipping the native loading screen entirely. It works from any
current directory and respects `BROWSER` if set:

```bash
./pre-main.sh                       # Default browser
BROWSER=firefox ./pre-main.sh       # Force Firefox
```

You can also open `ui.html` directly. All pages and External controls are visible
in the browser, and appearance and External control values are saved locally.
Connecting to Roblox and applying changes still require the Windows application.

The navigation sits at the top with icons centered in the window. Hovering a tab
reveals its name and moves the following icons to the right. Discord and Credits
remain icons only. Syntax continues to display v2.1.

Light Grid is the default background for a fresh configuration. In Settings,
Customize, **Match menu color** starts enabled and colors the bundled backgrounds
and their thumbnails together. Turn it off to restore their original colors.
Uploaded photos retain their own colors, and saved background choices are kept.

Snowfall follows the display refresh without a timer delay. Transparency is
applied in the drawing colors to avoid an extra full-window compositing pass.
Snow accumulates above the connection status bar and follows changes to the
window and status bar size. Hidden windows pause the animation and retain the
accumulation.

Minimizing Syntax or closing it to the tray also releases the snow canvas, asks
WebView2 for its low memory level, and returns idle application memory to
Windows. Restoring the window switches everything back.

## Offsets and Built-In Offset Dumper

Syntax detects the running Roblox version, or the newest complete local
installation when Roblox is closed, and requests that version from VAC. If
VAC's latest file has no matching offsets, Syntax tells you to update Roblox and waits for that exact Roblox build to be
running and uses its read-only, in-app FFlag dumper. The dump is checked against
the live process's PE version, timestamp, and image size before it is used.
Other builds are never substituted. The automatic source appears in Settings;
the selected `VAC (automatic)` preference stays unchanged, and automatic dumps
do not show a toast, console entry, or manual dump status.

Offsets are cached in an isolated system temporary directory for the current
Syntax session and removed during normal shutdown. Manual `Local dump` selection
continues to use only a previously saved, exact-build dump.

## Build and Verify

From a Windows environment with the dependencies installed:

```powershell
py -3 main.py --build
```

Run the Python regression checks with:

```bash
python3 -m unittest discover -s tests
python3 main.py --test
```

The browser regression suite requires Playwright and Firefox. Point
`PLAYWRIGHT_MODULE` at the installed package when it is outside the project:

```bash
node tests/ui-browser.js --smoke
```

The browser suite checks frame pacing, accumulated snow visibility, resizing,
pause/resume behavior, and the existing controls. A headless comparison at
1920×1080 with 125% scaling measured snowfall at about 59–60 FPS in Chromium
and Firefox after this change. Firefox previously measured about 18–19 FPS at
that size. These measurements do not establish native Windows performance.

Measure warm offset refreshes and unchanged Explorer views with the isolated
fixtures below. These measurements do not include a live Roblox session:

```bash
python3 tests/benchmark_backend.py
```

## Issues

Found a bug or have a feature request?

* [Report a Bug](https://www.google.com/search?q=https://github.com/Astraliscute/Syntax/issues/new)
* [Request a Feature](https://www.google.com/search?q=https://github.com/Astraliscute/Syntax/issues/new)
* [View Existing Issues](https://www.google.com/url?sa=E&source=gmail&q=https://github.com/Astraliscute/Syntax/issues)

## Credits

* **Syscall** - Built-in local offset dumper.
* **Syntax** - Main app.
* **offp** -  UI, Protection, Anti-Crash, FFlag locking

 <p align="center">
<sub>Syntax by Astral - also offp helped much :)</sub>
 </p>
