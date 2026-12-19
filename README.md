# smART sketcher GUI

> **Moved to a zero-install browser web app!**
>
> This project has evolved into a 100% local **Web Bluetooth PWA** — no install, no `.exe` warnings, no accounts, and works offline right in Chrome or Edge (Android, Windows, macOS, Linux):
>
> - **Live web app (English):** **<https://sketcher.leotik.pl/>**
> - **Live web app (Polski):** **<https://sketcher.leotik.pl/pl/>**
> - **New public web source repository:** **<https://github.com/marklionpl/smart-sketcher-web>**
>
> This Python / Windows `.exe` repository is now in **legacy / maintenance mode** — recommended only if you need **iPhone/iPad (Safari)** or **Firefox** support (which lack Web Bluetooth) via a home Wi-Fi PC bridge.

An unofficial helper for parents who want to send their own pictures to a smART sketcher Projector 2.0 without fighting the official app.

You bought a drawing toy because your kid wants to draw. Then you discover that the app experience can feel limiting, especially when all you want is to use a simple dinosaur, football badge, birthday card, homework picture, or rainy-day coloring idea you already have. This project gives you a local, parent-friendly web page: pick a picture, connect the projector, send it, and let the child trace.

It runs on your own computer. The fastest start on Windows is the ready-made EXE, but the same app can also run from source anywhere you have Python 3.11+ and working Bluetooth support. Your pictures are prepared locally and are not uploaded to this project, a cloud service, or an account.

## Download and start

Fastest on Windows: download **SmartSketcherGUI.exe** from the [latest GitHub release](https://github.com/marklionpl/smart-sketcher-gui/releases/latest), then double-click it.

Keep the black window open while using the app. The browser page opens on the computer, and the same window also shows phone/tablet links for devices on your home Wi-Fi.

If you are not on Windows, or you prefer running from source, install Python 3.11+ and use:

```shell
uv sync
uv run smart-sketcher-gui
```

Use it on a trusted home network. The app is visible to other devices on the same Wi-Fi while it is running, which is handy for a phone or tablet but not something to use on public Wi-Fi.

## Quick use

1. Power on the projector and keep it close to the computer.
2. Start **SmartSketcherGUI.exe** on Windows, or start the Python version from source.
3. Select **Connect projector**.
4. Pick or drag in a picture.
5. Select **Send to projector**.
6. Put paper on the projector board and let the child trace.

To use a phone or tablet, connect it to the same home Wi-Fi and open one of the phone/tablet links shown in the computer window. The computer still talks to the projector; the phone/tablet is just a convenient remote control.

## What it does

- Lets you choose your own PNG, JPEG, WEBP, GIF, or BMP image.
- Prepares the picture automatically for the projector.
- Sends the prepared picture to a nearby smART sketcher Projector 2.0.
- Gives you a simple browser page instead of a command line.
- Works from the computer, or from a phone/tablet on the same trusted home Wi-Fi.

## Screenshots

![Dashboard overview](docs/screenshots/dashboard-overview.png)

![Artwork selected and ready to send](docs/screenshots/artwork-ready.png)

Screenshot files live in [`docs\screenshots`](docs/screenshots).

## Why this exists

This started from the same feeling behind [megakode/smart-sketcher-tools](https://github.com/megakode/smart-sketcher-tools): the projector is a lovely little toy, but parents should have an easy way to use their own kid-safe pictures and ideas.

The original smart-sketcher-tools project showed that the projector could receive custom images. This GUI is inspired by that work and tries to make the same idea approachable for a busy parent: no protocol notes, no terminal commands during normal use, just a small local web page.

## Good everyday uses

| Situation | How this helps |
| --- | --- |
| Rainy afternoon | Turn a saved coloring picture into something your child can trace. |
| Football or hobby day | Use a simple ball, shirt number, trophy, pet, car, or mascot outline. |
| Birthday cards | Project a name, cake, balloon, or character-style outline for handmade cards. |
| School practice | Trace letters, shapes, maps, or simple diagrams from images you choose. |
| Craft table with one computer | Run it on the family laptop and control it from the laptop browser. |
| Sofa or kitchen table setup | Run it on the computer, open the page from a phone, and choose the picture from there. |

## Other ways to start

On Windows, you can also use the repository launcher:

```powershell
.\Start Smart Sketcher GUI.ps1
```

On any system with Python 3.11+ and `uv`, run the app directly:

```shell
uv sync
uv run smart-sketcher-gui
```

## Parent notes

- Keep the projector awake while connecting and sending.
- Stay near the PC during transfer; Bluetooth works best close by.
- Use clear, high-contrast pictures for the best tracing result.
- Very detailed photos may not trace well. Simple outlines usually look better.
- Use only pictures you are allowed to use, especially if you share the final artwork.

## Credits

Big thanks to [megakode/smart-sketcher-tools](https://github.com/megakode/smart-sketcher-tools). That project documented the projector behavior and inspired this more parent-facing web GUI.

This repository does not vendor or modify smart-sketcher-tools. If an optional `smart_sketcher_tools\` checkout is present beside this GUI, the app may detect it for diagnostics only.

## Legal and brand notes

This is an independent community project. It is not affiliated with, endorsed by, sponsored by, or connected to Flycatcher Inc., smART sketcher, the official smART sketcher app, or any related brand owner.

Names such as "smART sketcher" and "Projector 2.0" are used only to identify compatible hardware. All trademarks belong to their respective owners. This tool is provided as-is, with no warranty. Use it responsibly and supervise children as you normally would with the toy.

No open-source license file is included yet. Before reusing code from this repository or accepting outside contributions, add a license that matches the intended public release.

## Technical corner

Most users can ignore this section.

### Requirements

- Windows for the ready-made EXE.
- Python 3.11 or newer when running from source on Windows, macOS, or Linux.
- Bluetooth LE support on the computer running the app.
- [uv](https://docs.astral.sh/uv/) for the easiest source setup.
- A powered-on smART sketcher Projector 2.0 nearby.

### Useful commands

| Use case | Command |
| --- | --- |
| Install/sync dependencies | `uv sync` |
| Start normally | `uv run smart-sketcher-gui` |
| Start without opening a browser | `uv run smart-sketcher-gui --no-browser` |
| Keep the web page private to this PC | `uv run smart-sketcher-gui --local-only` |
| Auto-reload while editing `app\` files | `uv run smart-sketcher-gui --reload` |
| Build a compact Windows executable | `.\build_exe.ps1` |
| Check Python syntax | `python -m py_compile app\__init__.py app\main.py` |
| Check lockfile consistency | `uv lock --check` |

### Project shape

- Backend and local server: `app\main.py`
- Browser dashboard: `app\templates\index.html`
- Screenshot assets: `docs\screenshots`
- Default server binding: `0.0.0.0:8000`, so phone/tablet control works on trusted home Wi-Fi.
- PC-only binding: `uv run smart-sketcher-gui --local-only`

The app is intentionally local-first. Uploaded images are read into memory, prepared for the projector, and kept as local runtime state rather than written to disk.

### Local API

| Endpoint | Purpose |
| --- | --- |
| `GET /` | Opens the dashboard. |
| `GET /api/health` | Shows app, projector, transfer, and image status. |
| `POST /api/scan` | Looks for nearby projectors. |
| `POST /api/upload` | Prepares the chosen image. |
| `POST /api/projector/connect` | Connects to a selected projector. |
| `POST /api/projector/disconnect` | Disconnects from the projector. |
| `POST /api/projector/transfer` | Sends the prepared image. |
| `GET /api/projector/transfer` | Reads transfer progress. |
| `POST /api/projector/transfer/cancel` | Cancels an active transfer. |
| `POST /api/device/{next\|previous\|replay}` | Sends supported projector navigation commands. |
