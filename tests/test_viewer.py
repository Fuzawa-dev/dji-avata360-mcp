"""Geometry used by both the interactive framing view and subject picker."""
import json
import math
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from dji360 import projection


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is only used to exercise browser geometry")
def test_browser_lens_matches_renderer_and_keeps_pointer_anchored():
    module = Path(__file__).parents[1] / "src" / "dji360" / "web" / "viewer.js"
    js = """
    const V=require(process.argv[1]);
    const rows=JSON.parse(process.argv[2]).map(({view,w,h,x,y})=>{
      const u=(x+.5)/w, v=(y+.5)/h, ratio=w/h, picked=V.point(view,ratio,u,v);
      const next={u:u+.03,v:v-.02};
      const moved=V.anchor({...view,fov:view.fov*.9},ratio,next,picked);
      return {picked,point:V.locate(view,ratio,picked),anchor:V.locate(moved,ratio,picked)};
    });
    console.log(JSON.stringify(rows));
    """
    rows = [
        dict(w=w, h=h, x=int(w*.63), y=int(h*.42),
             view=dict(yaw=yaw, pitch=pitch, roll=roll, fov=fov, distortion=lens))
        for w, h in [(540, 960), (960, 540), (600, 600), (800, 600)]
        for yaw, pitch, roll, fov, lens in [(179, -18, 20, 74, 1), (-178, 5, -13, 110, .5),
                                            (5, -25, 164, 43, 0), (15, 21, 90, 95, .2)]
    ]
    raw = subprocess.check_output(["node", "-e", js, str(module), json.dumps(rows)], timeout=10)
    for case, actual in zip(rows, json.loads(raw), strict=True):
        w, h, x, y = (case[k] for k in ("w", "h", "x", "y"))
        ray = projection.view_cam_dirs(projection.View(**case["view"]), w, h, np.array([x]), np.array([y]))[0, 0]
        expected = dict(yaw=-math.degrees(math.atan2(ray[0], ray[2])), pitch=math.degrees(math.asin(ray[1])))
        assert actual["picked"] == pytest.approx(expected, abs=.0001)
        u, v = (x+.5)/w, (y+.5)/h
        assert actual["point"] == pytest.approx({"u": u, "v": v}, abs=1e-7)
        assert actual["anchor"] == pytest.approx({"u": u+.03, "v": v-.02}, abs=1e-7)
