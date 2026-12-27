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

Other files: `media_db/data.db` holds the project list (`project_draft_v2`, durations in 1/30000 s) and the export jobs (`composeList`, state 1 = running, 2 = done). `project_json.json` normally lists open projects in tab order. Studio 1.2.46 can omit restored tabs after a crash. When the counts differ, the server checks visible tab labels against unique project names before writing or closing a project.

DJI Studio deletes a new project that is still empty when its tab closes, so `dji_new_project` duplicates an existing project and empties the copy.

### Older projects

Projects made before this format have a single `<hash>.proj` JSON file in the project folder instead. The clips are in `video.tractor[].fragments[]`, with `in`, `out`, `framein` and `length` in 1/30000 s. The view is in the filter `mika.panorama`: `panorama_cus_viewing_mode` is the mode `m`, `panorama_cus_key_Frames_<m>` a JSON list of keyframes (`position` in source time, `params` in degrees, `transition` the easing) and `panorama_cus_preview_params_<m>` the view without keyframes. They can be read, not written. Whether their yaw starts at the same heading as in the current format has not been checked.

## View geometry

- Projection: `r = sin t / (cos t + d)`, where `d` is the distortion. The frame's half-height is `tan(fov / 2)`, in portrait too.
- Yaw 0 is where the camera pointed when the file started recording (the heading of its z axis at the first attitude sample, about a degree away from the aircraft's heading), and it stays locked to the world. Positive yaw turns left, positive pitch looks up.
- OSV and LRF files carry a `djmd` protobuf stream. Camera attitude quaternions (w, x, y, z) are at `/3/3/2/1/3/{1..4}`, the aircraft's at `/3/4/14/4/{1..4}`. Previews use them to level each frame. Position is in the same stream: latitude and longitude (degrees, 10 Hz) at `/3/4/4/1/{2,3}`, height above takeoff in millimetres at `/3/4/5/1`.
- An LRF is a 1920x960 side-by-side dual fisheye at 29.97 fps, and is used for previews when it sits next to the OSV.
- A single cached ffprobe result supplies both the recording details and the first stream's frame grid. The last usable pair of lens frames sets the OSV duration when stream timing is available. Container duration can include a longer audio track.
- Studio writing and draft rendering round each trimmed interval to the nearest output frame once, with a minimum of one frame. Use the rendered duration when checking a many-cut edit because rounding accumulates at the cuts.
- The frame shown at a given time is the last one that has begun, not the nearest. In a 60 fps export of a 30 fps recording the difference is half a frame, up to a degree in a fast turn.

## Lens calibration

The first `djmd` packet has the calibration of both lenses, `/2/5/4` for the front one (video stream 0) and `/2/5/3` for the back one (stream 1):

| Field | Meaning |
|---|---|
| 1, 2 | focal length x, y in pixels of the 3840 px picture |
| 3, 4 | centre x, y |
| 5, 6, 7, 8, 15 | radial distortion `k1`..`k5`: the radius is `f * t * (1 + k1 t^2 + k2 t^4 + k3 t^6 + k4 t^8 + k5 t^10)` for a direction `t` radians off the axis |
| 20 | two floats, tangential distortion |
| 26 | mounting quaternion, lens axes to camera body |
| 12 | angle about the vertical axis, updated by the camera for each recording |

It is OpenCV's fisheye model with one more radial term; without that term the seam is off by up to 4.5 degrees. The lens axes are the optical axis, right and down.

- The mounting quaternions stay the same in every recording. The back lens has to be turned by a further `(yaw_back - yaw_front - 180) - (the same angle from the quaternions)`, with the yaws from field 12. This was up to 0.36 degrees.
- The picture is read row by row in 16.4 ms from top to bottom, and the middle row 8.8 ms after the frame's first attitude sample. In a turn every row therefore gets its own direction.
- Attitude samples come 4000 times a second. A 30 fps proxy (LRF) of a 60 fps recording has two blocks of them per packet: `/3/3/2/1` for its own frame and `/3/3/2/2` for the one it leaves out. It holds either the even or the odd frames; the camera's clock at `/3/1/2` (microseconds) tells which.
- The way from a picture to the lenses is worked out on a grid of about 1.5 degrees and filled in linearly. That is within 0.02 degrees of working it out for every pixel, and 5 to 60 times faster.
- The two lenses are blended over 8 degrees around the seam. They are a few centimetres apart, so things within a few metres do not line up there. DJI Studio corrects this, the previews do not.

These numbers were found by comparing previews with 360° panoramas exported from DJI Studio, on 8 short clips, and checked on 13 others from recordings between April and December, at 30 and 60 fps, in normal color and D-Log M. The error in direction, measured with optical flow, was 0.02-0.35 degrees (median of the frame) and at most 1 degree at the 90th percentile. The lens model was fixed before the 13 clips were looked at; which frame is shown and the width of the blend were settled on them. Colors, on 8 of the 13, were typically within 2 of 255. Without a calibration in the file, both lenses are taken as perfect 200-degree fisheyes, which is off by 1-2 degrees. All clips are from one aircraft.

## Following a subject

The yaw at which a fixed subject appears is `heading at the start + c - bearing from the aircraft to the subject`. The attitude data's north is off from true north by a constant `c` that differs per flight, so `c` and the subject's position are solved for together, from three or more sightings. The direction of flight gives a weak first guess for `c`.

The remaining error at each sighting is interpolated over time, so the path passes exactly through every sighting. The path is then written as constant-speed keyframes (`e: 1`), as few as stay within 0.05 degrees.

On a 38-second flyby at 50-110 m, three sightings spread over the clip kept the subject within 2-4 degrees of the center. Sightings bunched together in the middle were off by up to 30 degrees at the ends.

## Tracking a subject

`track_subject` finds a marked subject again in the footage, so the agent does not have to read three sightings off panorama sheets.

- Frames are decoded roughly every 0.25 s straight from the dual fisheye (the low-resolution stream when the file has one). A single grid of frame indices spans both endpoints. Short batches select those indices by timestamp (`select` and `-copyts`) in either direction. Each frame is undistorted into a 256 px, 40-degree view aimed where the subject is expected, using the lens maps and the attitude at that frame's time, then turned to grey with CLAHE.
- A 48 px template around the subject is searched for with normalized cross-correlation. It is updated at every step and pulled back towards the first template so it does not drift. A match counts at a score of 0.6 or more and within 6 degrees of the prediction (constant speed from the last steps). Tracking runs from the mark forwards and backwards, and stops after a second without a match.
- The matches are then fitted with the same model as above (position, `c`), first near the mark and widening, keeping matches within `2.5 + atan(3 m / distance)` degrees of the fit. A second pass searches around the fitted direction only, the fit is redone on its matches, and the times with no match within 0.6 s are reported as lost; there the fitted direction stands in.
- Without flight data the visual matches are used as they are, with a warning.

On the lighthouse flyby (47 s, 52-119 m), a mark at a clear moment gave 145 matches within 2.3 degrees on average (5.3 at most) of the hand-read path, in about 12 s. A mark on the wrong thing (the lighthouse hidden behind a cliff) tracked the cliff and was flagged by the fit and the lost stretches.

On 26 fixed subjects in 9 recordings that were not used for choosing the tracker's settings, tracking 4 s forwards and backwards and then from each end back to the mark returned to the mark in 39 of 52 cases, 36 of them within a degree. In the other cases the subject was lost on the way. Other values for the template size, the score, the time step and the gate did no better on 26 further subjects.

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
- cruise: 8 s or more at over 3 m/s without a real turn, climb or dive, cut into takes of at most 32 s; at most a third of the moments returned, or two
- low fast: in the lowest 30% of the flight's heights and the fastest 30% of its speeds for 2 s or more
- hover: almost still for 3 s or more, away from takeoff and landing

The position sometimes jumps by up to tens of metres from one fix to the next and stays there, while the speed does not change: the aircraft corrects its idea of where it is. Such a step is replaced by the usual step at that point of the flight, and the times are reported.

Short gaps are bridged, overlapping candidates keep the higher score, and the best `count` are returned in time order.

## Rough cuts and export checks

`suggest_edit` keeps up to 64 flight summaries, keyed by the same OSV and LRF file stamps as the attitude cache. Each summary holds the usable length, up to 20 detected events and the GPS jump times. Large position and attitude arrays stay out of this cache.

Selection works in milliseconds. A selected interval splits the available range in its recording into two disjoint gaps. The next choice prefers a high event score, a new recording and a different maneuver. Nearby repeats of the same maneuver receive a penalty. A shot without an eligible event uses the center of a remaining gap. The final order follows the input paths and source times.

`flightview` unwraps aircraft headings before smoothing, then converts them to DJI yaw relative to the recording's initial heading. It limits the speed of the interpolated move, including the acceleration caused by easing at the ends. Each shot has 3–9 editable keys. A GPS-free recording can still provide heading and camera stabilization.

`verify_export` inspects the first video stream other than cover art. Full decoding maps that stream and all audio tracks to FFmpeg's null output. Passthrough timing prevents frame duplication or dropping. A missing completion marker, decoding error, changed file, or mismatch between declared and decoded frame counts fails the check.

## Driving the window

- DJI Studio is started through Explorer, like a double-click. MCP clients stop a server by killing everything it started (on Windows through a job object), and a DJI Studio started directly from the server went down with it. Its helper processes (`--type=quicklook` and the like, for the preview in Explorer) run the same exe without a window and are not counted as DJI Studio running.
- Screenshots come from `PrintWindow`, clicks from `PostMessage`, structure from UI Automation and text from Windows OCR. The mouse, the keyboard and the focused window are left alone.
- Qt drops the first click after a popup closes, and clicks on a control the real pointer is hovering over. Every click is therefore checked and repeated if it had no effect.
- The export form scrolls: for 全景视频 it has two more rows (媒体类型, 导出预设) and 码率 is below the fold. Its dropdowns show about five items and scroll too; 60fps is out of sight while 50fps is chosen. Rows and items are therefore searched for while scrolling, and a number has to match exactly, so a missing 60fps is an error rather than the nearest 50fps.
- While a dropdown is open, the main window has one more `WindowControl` child. The export dialog is open when a control with the id `globalExportConfirm` exists.
- Since 1.2, dialogs are drawn in a second top-level window named `AppOverlay`, which lies exactly over the main window and takes the clicks. At every mouse message DJI Studio looks where the real pointer is, and makes this window click-through (`WS_EX_TRANSPARENT`) while the pointer is not over the dialog, so that posted clicks are lost. When that happens, the pointer is moved over the dialog for the click, for about 0.3 s, and put back.
- The software update prompt is a plain Windows dialog (`#32770`) and blocks everything else. The server presses its "稍后提醒我" (remind me later) button. Any other dialog of this kind is reported by name and left alone.
- The editor also has a permanent `WindowControl` with the id `playerOverlay` that is not a dialog.
