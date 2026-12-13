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

## Tracking a subject

`track_subject` finds a marked subject again in the footage, so the agent does not have to read three sightings off panorama sheets.

- Frames are decoded every 0.25 s straight from the dual fisheye (the low-resolution stream when the file has one), with their exact times (`select` + `showinfo`, `-copyts`). Each one is undistorted into a 256 px, 40-degree view aimed where the subject is expected, using the lens maps and the attitude at that frame's time, then turned to grey with CLAHE.
- A 48 px template around the subject is searched for with normalized cross-correlation. It is updated at every step and pulled back towards the first template so it does not drift. A match counts at a score of 0.6 or more and within 6 degrees of the prediction (constant speed from the last steps). Tracking runs from the mark forwards and backwards, and stops after a second without a match.
- The matches are then fitted with the same model as above (position, `c`), first near the mark and widening, keeping matches within `2.5 + atan(3 m / distance)` degrees of the fit. A second pass searches around the fitted direction only, the fit is redone on its matches, and the times with no match within 0.6 s are reported as lost; there the fitted direction stands in.
- Without flight data the visual matches are used as they are, with a warning.

On the lighthouse flyby (47 s, 52-119 m), a mark at a clear moment gave 145 matches within 2.3 degrees on average (5.3 at most) of the hand-read path, in about 12 s. A mark on the wrong thing (the lighthouse hidden behind a cliff) tracked the cliff and was flagged by the fit and the lost stretches.

## Shot styles

A style moves the subject's place in the frame instead of the camera directly. A point `x` of the frame's half-width off centre is at `atan(r) + asin(d * r / sqrt(1 + r^2))` degrees from the view's centre, with `r = x * aspect * tan(fov / 2)` and `d` the distortion; that is the inverse of the projection above along the horizontal centre line.

- `flyby`: the closest pass `t0` and its time scale `T = miss distance / speed` come from the flight path. The subject sits 15% of the frame's width off centre (9% in portrait) on its own side, leaving room towards the flight path, drifting to 20% (13%) as the pass nears, then eases back to the centre by `t0 + 0.8 T` so the camera looks back. Without the look-back the turn coasts to a stop and the subject slides out.
- Field of view widens as the subject comes closer: `tan(fov / 2) = tan(fov0 / 2) * (d0 / d)^k` with `k = 0.4` for flyby and reveal, capped at 95 degrees (or the starting fov, if wider) and 150 at most.
- The framed path is then smoothed: the yaw is repeatedly blurred (0.5 s) and clamped to within 8% of the frame's width of where the subject should be, which keeps it in frame and removes most of the jitter.
- `reveal`: starts at pitch -55 along the direction of flight and blends into the flyby framing with a smoothstep, at 85% of the comfortable turning speed, finishing half a time scale before the closest pass.
- `orbit`: a constant small lead (6% / 4%), no zoom.
- `bank`: `roll = 0.75 * atan(speed * turn rate / g)`, capped at 25 degrees (15 in portrait), faded out below 3 m/s and smoothed over 0.35 s.

Comfortable turning speeds, in degrees per second for yaw / pitch / roll: 35 / 30 / 22 for a horizontal frame and 24 / 30 / 16 for a vertical one, which crosses its narrower width sooner. Faster shots get a warning.

## Transitions

Transitions only change the camera's path near the cut, sampled at 30 Hz and written as constant-speed keyframes:

- `whip` (0.4 s each side): extra yaw `sgn * 200 * d * (u^3 - u^4 / 2)` speeds the turn up to 200 deg/s at the cut, along the direction the camera already turns; the next clip starts at the same speed and slows down.
- `planet` (1 s): blends to pitch -90, fov 130, distortion 1 with a smoothstep and spins at up to 90 deg/s, then out of it in the next clip.
- `roll` (0.8 s): rolls to +-180 at the cut and on from -+180 to level, so both sides of the cut are upside down and turning the same way.

DJI Studio 1.2 renders fov up to 170 like the previews. At fov 180 it fills the frame with blue, and 200 behaves like a smaller planet, so fov is capped at 170 in the tools; automatic widening stops at 150.

## Finding moments

From the 10 Hz flight path: horizontal speed, vertical speed (smoothed 0.4 s), course and turn rate (0.5 s). Candidates:

- pass: a local minimum of distance to the subject (within 3 s either side), at over 3 m/s and under 300 m
- turn / orbit: turning over 0.15 rad/s for 2 s or more and through 60 degrees or more; an orbit when the turn's centre is near the subject
- dive / climb: sinking faster than 2 m/s for 1 s, or climbing faster than 2 m/s for 1.5 s
- low fast: in the lowest 30% of the flight's heights and the fastest 30% of its speeds for 2 s or more
- hover: almost still for 3 s or more, away from takeoff and landing

Short gaps are bridged, overlapping candidates keep the higher score, and the best `count` are returned in time order.

## Driving the window

- DJI Studio is started through Explorer, like a double-click. MCP clients stop a server by killing everything it started (on Windows through a job object), and a DJI Studio started directly from the server went down with it. Its helper processes (`--type=quicklook` and the like, for the preview in Explorer) run the same exe without a window and are not counted as DJI Studio running.
- Screenshots come from `PrintWindow`, clicks from `PostMessage`, structure from UI Automation and text from Windows OCR. The mouse, the keyboard and the focused window are left alone.
- Qt drops the first click after a popup closes, and clicks on a control the real pointer is hovering over. Every click is therefore checked and repeated if it had no effect.
- The export form scrolls: for 全景视频 it has two more rows (媒体类型, 导出预设) and 码率 is below the fold. Its dropdowns show about five items and scroll too; 60fps is out of sight while 50fps is chosen. Rows and items are therefore searched for while scrolling, and a number has to match exactly, so a missing 60fps is an error rather than the nearest 50fps.
- While a dropdown is open, the main window has one more `WindowControl` child. The export dialog is open when a control with the id `globalExportConfirm` exists.
- Since 1.2, dialogs are drawn in a second top-level window named `AppOverlay`, which lies exactly over the main window and takes the clicks. It is sometimes left click-through (`WS_EX_TRANSPARENT`); a click on the main window behind it fixes that. The editor also has a permanent `WindowControl` with the id `playerOverlay` that is not a dialog.
