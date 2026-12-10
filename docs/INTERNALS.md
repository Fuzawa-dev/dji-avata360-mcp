# How it works

Findings from DJI Studio 1.0.0.30440 on Windows. None of this is documented by DJI and any update may change it.

## Draft format

A project lives in `%LOCALAPPDATA%\DJI Studio\project\<id>\nova\draft.proj\<generation>\draft.json`:

```json
{"signature": "<crc32>", "signature_method": "crc32", "data": {"nodes": []}}
```

- The signature is the CRC-32 (`%08x`) of `data` as compact UTF-8 JSON.
- Editing the highest generation in place is accepted while the project is closed. DJI Studio writes a new generation each time it saves.
- All times are microseconds. Track `clips` (`s`, `e`) and `time_range` are timeline time. `SourceRangeFilter.source_range` is `[in, out]` in source time. Fields equal to zero are left out.
- A free-view keyframe is `{"p": source time, "v": [pitch rad, yaw rad, roll rad, fov deg, distortion], "e": easing}`. Easing 3 is smoothstep; other codes are not mapped and previews treat them as linear.
- `PanoramaVideo` without `view_type` is 自由视角 (free view); `view_type: 2` is 拍摄视角 (camera view).
- The D-Log M LUT is an `Asset` of type 17, scheme 5, locator `LOG_Avata360_DLogM`, referenced by a `LutRecoveryFilter`.

Other files: `media_db/data.db` holds the project list (`project_draft_v2`, durations in 1/30000 s) and the export jobs (`composeList`, state 1 = running, 2 = done). `project_json.json` lists the open projects in tab order.

DJI Studio deletes a new project that is still empty when its tab closes, so `dji_new_project` duplicates an existing project and empties the copy.

## View geometry

- Projection: `r = sin t / (cos t + d)`, where `d` is the distortion. The frame's half-height is `tan(fov / 2)`, in portrait too.
- Yaw 0 is the aircraft's heading when the file started recording, and it stays locked to the world. Positive yaw turns left, positive pitch looks up.
- OSV and LRF files carry a `djmd` protobuf stream. Camera attitude quaternions (w, x, y, z) are at `/3/3/2/1/3/{1..4}`, the aircraft's at `/3/4/14/4/{1..4}`. Previews use them to level each frame.
- An LRF is a 1920x960 side-by-side dual fisheye at 29.97 fps, and is used for previews when it sits next to the OSV.

## Driving the window

- Screenshots come from `PrintWindow`, clicks from `PostMessage`, structure from UI Automation and text from Windows OCR. The mouse, the keyboard and the focused window are left alone.
- Qt drops the first click after a popup closes, and clicks on a control the real pointer is hovering over. Every click is therefore checked and repeated if it had no effect.
- While a dropdown is open, the main window has one more `WindowControl` child. The export dialog is open when a control with the id `globalExportConfirm` exists.
