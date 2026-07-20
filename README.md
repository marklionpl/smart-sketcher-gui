# smART sketcher GUI

An unofficial helper for parents who want to send their own pictures to a smART sketcher Projector 2.0 without fighting the official app.

You bought a drawing toy because your kid wants to draw. Then you discover that the app experience can feel limiting, especially when all you want is to use a simple dinosaur, football badge, birthday card, homework picture, or rainy-day coloring idea you already have. This project gives you a local, parent-friendly web page: pick a picture, connect the projector, send it, and let the child trace.

It runs on your own Windows PC. Your pictures are prepared locally and are not uploaded to this project, a cloud service, or an account.

## What it does

- Lets you choose your own PNG, JPEG, WEBP, GIF, or BMP image.
- Prepares the picture automatically for the projector.
- Sends the prepared picture to a nearby smART sketcher Projector 2.0.
- Gives you a simple browser page instead of a command line.
- Can be used from the PC, or from a phone/tablet on the same trusted home Wi-Fi while the PC does the projector connection.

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
| Craft table with one PC | Run it on the family laptop and control it from the laptop browser. |
| Sofa or kitchen table setup | Run it on the PC, open the page from a phone, and choose the picture from there. |

## How to use it on a Windows PC

1. Power on the projector and keep it close to the PC.
2. Start the app.
3. Open the page in your browser if it does not open automatically.
4. Select **Connect projector**.
5. Pick or drag in a picture.
6. Select **Send to projector**.
7. Put paper on the projector board and let the child trace.

If you received a ready-made `SmartSketcherGUI.exe`, double-click it and leave the window open while using the page.

If you are running from this repository, use:

```powershell
.\Start Smart Sketcher GUI.ps1
```

## How to use it from a phone or tablet

The PC still runs the app and talks to the projector. The phone or tablet is just a convenient remote control.

1. Connect the PC and phone/tablet to the same trusted home Wi-Fi.
2. Start the app in LAN mode:

```powershell
uv run smart-sketcher-gui --lan
```

3. The PC window prints a local network address.
4. Open that address on the phone/tablet.
5. Choose the picture from the phone/tablet and send it to the projector.

Use LAN mode only at home or on another network you trust. Do not use it on public Wi-Fi.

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

- Windows with Bluetooth LE support.
- Python 3.11 or newer when running from source.
- [uv](https://docs.astral.sh/uv/) for the easiest source setup.
- A powered-on smART sketcher Projector 2.0 nearby.

### Useful commands

| Use case | Command |
| --- | --- |
| Install/sync dependencies | `uv sync` |
| Start normally | `uv run smart-sketcher-gui` |
| Start without opening a browser | `uv run smart-sketcher-gui --no-browser` |
| Start for phone/tablet use on trusted LAN | `uv run smart-sketcher-gui --lan` |
| Auto-reload while editing `app\` files | `uv run smart-sketcher-gui --reload` |
| Build a compact Windows executable | `.\build_exe.ps1` |
| Check Python syntax | `python -m py_compile app\__init__.py app\main.py` |
| Check lockfile consistency | `uv lock --check` |

### Project shape

- Backend and local server: `app\main.py`
- Browser dashboard: `app\templates\index.html`
- Screenshot assets: `docs\screenshots`
- Default address: `127.0.0.1:8000`, which means local PC only.
- LAN mode: `uv run smart-sketcher-gui --lan`, for trusted home networks only.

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
