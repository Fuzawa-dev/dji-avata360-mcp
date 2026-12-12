# How it works

Findings from DJI Studio 1.0.0.30440 and 1.2.46.36626 on Windows. None of this is documented by DJI and any update may change it.

## Draft format

A project lives in `%LOCALAPPDATA%\DJI Studio\project\<id>\nova\draft.proj\<generation>\draft.json`:

```json
{"signature": "<crc32>", "signature_method": "crc32", "data": {"nodes": []}}
```

- The signature is the CRC-32 (`%08x`) of `data` as compact UTF-8 JSON.
- Editing the highest generation in place is accepted while the project is closed. DJI Studio writes a new generation each time it saves.
- All times are microseconds. Track `clips` (`s`, `e`) and `time_range` are timeline time. `SourceRangeFilter.source_range` is `[in, out]` in source time. Fields equal to zero are left out.
- A free-view keyframe is `{"p": source time, "v": [pitch rad, yaw rad, roll rad, fov deg, distortion], "e": easing}`. `e` is the motion towards the next keyframe:

  | `e` | Motion |
  |---|---|
  | 0 or missing | none: holds, then jumps |
  | 1 | constant speed |
  | 2 | halfway between 1 and 3 |
  | 3 | smoothstep, the default in the app; stops at every keyframe |
  | 4 | accelerating (t squared) |

- `PanoramaVideo` without `view_type` is 自由视角 (free view); `view_type: 2` is 拍摄视角 (camera view).
- The D-Log M LUT is an `Asset` of type 17, scheme 5, locator `LOG_Avata360_DLogM`, referenced by a `LutRecoveryFilter`. The LUT itself is `<install folder>\<version>\filter\LUT\LOG_Avata360_DLogM\*.cube`, and previews use that file.
- Before writing, the server checks the signature and the structure of the draft and refuses anything it does not recognize.

Other files: `media_db/data.db` holds the project list (`project_draft_v2`, durations in 1/30000 s) and the export jobs (`composeList`, state 1 = running, 2 = done). `project_json.json` lists the open projects in tab order.

DJI Studio deletes a new project that is still empty when its tab closes, so `dji_new_project` duplicates an existing project and empties the copy.

## View geometry

- Projection: `r = sin t / (cos t + d)`, where `d` is the distortion. The frame's half-height is `tan(fov / 2)`, in portrait too.
- Yaw 0 is the aircraft's heading when the file started recording, and it stays locked to the world. Positive yaw turns left, positive pitch looks up.
- OSV and LRF files carry a `djmd` protobuf stream. Camera attitude quaternions (w, x, y, z) are at `/3/3/2/1/3/{1..4}`, the aircraft's at `/3/4/14/4/{1..4}`. Previews use them to level each frame. Position is in the same stream: latitude and longitude (degrees, 10 Hz) at `/3/4/4/1/{2,3}`, height above takeoff in millimetres at `/3/4/5/1`.
- An LRF is a 1920x960 side-by-side dual fisheye at 29.97 fps, and is used for previews when it sits next to the OSV.

## Following a subject

The yaw at which a fixed subject appears is `heading at the start + c - bearing from the aircraft to the subject`. The attitude data's north is off from true north by a constant `c` that differs per flight, so `c` and the subject's position are solved for together, from three or more sightings. The direction of flight gives a weak first guess for `c`.

The remaining error at each sighting is interpolated over time, so the path passes exactly through every sighting. The path is then written as constant-speed keyframes (`e: 1`), as few as stay within 0.05 degrees.

On a 38-second flyby at 50-110 m, three sightings spread over the clip kept the subject within 2-4 degrees of the center. Sightings bunched together in the middle were off by up to 30 degrees at the ends.

## Driving the window

- Screenshots come from `PrintWindow`, clicks from `PostMessage`, structure from UI Automation and text from Windows OCR. The mouse, the keyboard and the focused window are left alone.
- Qt drops the first click after a popup closes, and clicks on a control the real pointer is hovering over. Every click is therefore checked and repeated if it had no effect.
- While a dropdown is open, the main window has one more `WindowControl` child. The export dialog is open when a control with the id `globalExportConfirm` exists.
- Since 1.2, dialogs are drawn in a second top-level window named `AppOverlay`, which lies exactly over the main window and takes the clicks. It is sometimes left click-through (`WS_EX_TRANSPARENT`); a click on the main window behind it fixes that. The editor also has a permanent `WindowControl` with the id `playerOverlay` that is not a dialog.
