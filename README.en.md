# dji-avata360-mcp

[中文](README.md)

An MCP server that lets an AI agent edit DJI Avata 360 panoramic video.

The agent looks at the footage, plans the camera moves and builds the timeline. DJI Studio does the stitching, stabilization, color and export, so you can open the project and keep editing it yourself.

> Unofficial and not affiliated with DJI. It reads and writes DJI Studio project files, a format DJI does not document, so **a DJI Studio update may break it**.

## What it does

Ask your agent something like:

> Look at the footage in `D:\footage\coast` and cut a 30-second vertical video about the lighthouse and the rocks. Show me a preview, then export it with DJI Studio and apply the D-Log M LUT.

The agent will:

1. Unwrap each clip into a panorama with an angle grid, to find where the subjects are
2. Plan the shots and render a draft for you to check
3. Create a DJI Studio project with the clips, camera keyframes and D-Log M LUT
4. Export it by driving DJI Studio in the background, without taking over your mouse or keyboard

### Following a subject

When you fly past something that **stays put**, such as a lighthouse, a rock or a house, the agent only has to point it out once. `track_subject` follows it through the footage, checks the result against the flight data, and works out where it is for the whole shot, so the camera stays on it. Stretches where it was hidden or lost are reported, with a sheet to check by eye. Just ask the agent to keep the subject in frame.

This does not work for moving people or cars. If the drone was hovering or the footage has no GPS data, the camera only glides between the marked positions.

### Shot styles

When following a subject, pick how to frame it; angles and field of view come from the flight path:

| Style | What it does |
|---|---|
| `center` | Subject stays dead centre (default) |
| `flyby` | Subject off to one side on the approach, leaving room ahead; the view widens at the closest pass, then looks back |
| `reveal` | Starts looking down at the ground or water ahead, then turns up onto the subject |
| `orbit` | Subject held slightly off centre while circling it |

Add `bank` to lean the horizon into turns like an FPV drone. Horizontal and vertical frames have their own turning limits, and you get a warning when a shot turns faster than is comfortable.

### Finding moments

`find_moments` reads the flight data and finds stretches worth cutting: close passes of a subject, orbits, hard turns, dives, climbs, low fast runs, long steady runs and hovers. Each comes with in/out points, numbers and a suggested way to frame it, plus a top-down map of the flight. Tell it where the subject is to find the passes and orbits around it.

### Camera transitions

Between two clips, add a transition made only of camera movement. DJI Studio still makes a hard cut, but it reads as one move:

- `whip`: a fast pan across the cut
- `planet`: dive into a tiny planet, and out of one in the next clip
- `roll`: roll over to upside down, and on round to level in the next clip

## Requirements

- Windows with DJI Studio installed, **with its interface set to Simplified Chinese**
- Windows OCR for Chinese (included in Chinese Windows; elsewhere, add the Simplified Chinese language pack)
- [uv](https://docs.astral.sh/uv/getting-started/installation/), [Git](https://git-scm.com/downloads/win) and [ffmpeg](https://www.gyan.dev/ffmpeg/builds/), all available on the command line
- At least one DJI Studio project that contains a clip, because new projects are copied from it

## Install

```powershell
uv tool install git+https://github.com/Fuzawa-dev/dji-avata360-mcp
```

```powershell
uv tool update-shell
```

Open a new terminal and add it to Claude Code:

```powershell
claude mcp add --scope user dji-avata360 -- dji-avata360-mcp
```

For other MCP clients, add this to the configuration file:

```json
{
  "mcpServers": {
    "dji-avata360": { "command": "dji-avata360-mcp" }
  }
}
```

Update with `uv tool upgrade dji-avata360-mcp`, remove with `uv tool uninstall dji-avata360-mcp`.

## Tools

| Tool | Purpose |
|---|---|
| `list_footage` | List the OSV files in a folder; damaged files are listed separately |
| `panorama_sheet` | Panoramas with an angle grid, for finding subjects |
| `preview_views` | Preview the picture at given angles |
| `preview_path` | Preview a camera move or a shot that follows a subject |
| `find_moments` | Find moments worth cutting from the flight data |
| `track_subject` | Point out a subject once and find it through the rest of the footage |
| `render_draft` | Render a quick draft with ffmpeg |
| `dji_list_projects` | List DJI Studio projects |
| `dji_read_project` | Read a project's timeline and keyframes (projects from older DJI Studio versions can be read, not written) |
| `dji_new_project` | Create a project |
| `dji_write_timeline` | Write the timeline: clips, keyframes, subject following, shot styles, transitions, LUT, aspect ratio |
| `dji_open_project` / `dji_close_project` | Open or close a project |
| `dji_export` | Export a normal or 360° video |
| `dji_export_status` | Check export progress |
| `dji_screenshot` | Capture the DJI Studio window |

## Good to know

- **Keep the mouse pointer off the DJI Studio window while the agent works**, or background clicks may fail. The window can be covered or minimized.
- While export options are being set, DJI Studio's dialog sometimes only reacts to the real mouse. The pointer is then borrowed for less than half a second and put back.
- If DJI Studio shows its software update prompt, the server chooses "remind me later": nothing is installed or skipped. For any other pop-up it stops and leaves the answer to you.
- `dji_write_timeline` **replaces the project's main video track**. The old draft is first backed up to `%LOCALAPPDATA%\dji-avata360-mcp\backups`.
- Transitions are camera moves; the cut itself is still a hard cut. Add music, titles and DJI Studio's own transition effects in DJI Studio.
- Heights in found moments are relative to the takeoff point, not to the ground or water below.
- Previews and drafts are stitched with the lens calibration stored in the footage and use DJI Studio's own D-Log M LUT, so framing and color are close to the final video. Things within a few metres of the drone can look doubled or broken where the two lenses meet; the export is what counts.
- DJI Studio remembers the export settings the agent picks and uses them as the new defaults.

### Restoring a backup

Close the project in DJI Studio, then replace the whole folder `%LOCALAPPDATA%\DJI Studio\project\<project id>\nova\draft.proj` with the `draft.proj` folder from the backup.

## Tested on

One computer only: Windows 10, DJI Studio 1.0.0.30440 and 1.2.46.36626, a 4K screen at 250% scaling, and footage from a single Avata 360 (normal color and D-Log M, 30 and 60 fps). Horizontal, vertical and 360° panorama exports were tested, at several resolutions and frame rates.

The previews were measured against panoramas exported by DJI Studio. On 13 clips that were not used for calibrating the lens model, the median error in direction was 0.02-0.35 degrees (1.2-2.3 in version 0.4.0).

Not tested yet:

- Other screen scaling, window sizes and Windows versions
- So many projects that the home page has to scroll
- Footage from other Avata 360 units (the lens calibration is read from the footage, which was only verified with one unit)

Changes to the code can be checked with the automated tests, which need neither footage nor DJI Studio:

```powershell
uv run pytest
```

With the environment variable `DJI360_TEST_OSV` set to an .OSV file, a few more checks read real footage.

Please report problems in the [issues](https://github.com/Fuzawa-dev/dji-avata360-mcp/issues), with your DJI Studio version and the error message.

## Technical details

See [docs/INTERNALS.md](docs/INTERNALS.md) for the draft format, the projection and how the window is controlled.

## License

[MIT](LICENSE). DJI, Avata and DJI Studio are trademarks of their respective owners.
