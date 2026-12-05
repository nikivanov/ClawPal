"""Remix of HSW_m3Sorter (top + bottom) for M3 bolts up to 40 mm.

Rebuilds the bin and lid from profiles measured on the original STLs, stretched for 40 mm bolts:
  * scoop (front) and reservoir (behind the baffle) each 20 mm longer,
  * bin 5.8 mm taller, so the lip line keeps its original slope,
  * 12 compartments at the original 21.997 mm pitch (6..20, 25, 30, 35, 40 mm + nuts),
  * 5 HSW clips at the 40.88 mm grid pitch. The clips are the original clip triangles from
    HSW_m3Sorter_bottom.stl, only translated; they are never rebuilt or re-meshed.

Coordinates are the original bottom part's frame: X along the bin, Y front->back, Z up.
Needs: numpy, trimesh, manifold3d, matplotlib.  Run: python HSW_m3Sorter40.py
"""
from pathlib import Path

import numpy as np
import trimesh
from manifold3d import CrossSection, FillRule, JoinType, Manifold, OpType
from matplotlib.font_manager import FontProperties
from matplotlib.textpath import TextPath

HERE = Path(__file__).resolve().parent
ORIG_BOTTOM = HERE / "HSW_m3Sorter_bottom.stl"

# ---- parameters -------------------------------------------------------------------------------
SIZES = [40, 35, 30, 25, 20, 18, 16, 12, 10, 8, 6]      # left to right, then the nuts slot
LABELS = [f"{s}mm" for s in SIZES] + ["nuts"]
D_SCOOP = 20.0        # extra scoop length (front of baffle)
D_RES = 20.0          # extra reservoir length (behind baffle); 40 mm hole needs +20 over the 20 mm one
HSW_PITCH = 40.88     # same-row HSW pitch, measured between the original clips

# ---- measured from the original -----------------------------------------------------------------
PITCH, END_WALL, DIVIDER = 21.997, 0.917, 1.834
CELL = PITCH - DIVIDER                     # 20.163 compartment interior
N = len(LABELS)
W = N * PITCH                              # 263.964 outer width
XC = (-106.372 + 69.601) / 2               # original centre, kept so the middle clip stays put
X0 = XC - W / 2
LIP_SLOPE = (31.071 - 20.714) / (71.699 - 35.975)
H_EXTRA = LIP_SLOPE * D_SCOOP              # keeps the lip line at the original angle
ZTOP = 31.071 + H_EXTRA
DY = D_SCOOP + D_RES                       # how far the back wall (and clips) move back
Y_FRONT, Y_BACK = 35.975, 108.533 + DY


def ymap(y):
    """Original Y -> new Y: stretch the flat floor in front of and behind the baffle."""
    return y + (D_SCOOP if y > 60 else 0) + (D_RES if y > 78 else 0)


def extrude_yz(poly_yz, x0, x1):
    """Extrude a polygon given in (Y, Z) along X from x0 to x1."""
    m = CrossSection([poly_yz], FillRule.EvenOdd).extrude(x1 - x0)
    # (u=Y, v=Z, w=X) -> (X, Y, Z): cyclic permutation, a proper rotation
    return m.transform(np.array([[0, 0, 1, x0], [1, 0, 0, 0], [0, 1, 0, 0]], dtype=float))


# ---- bin -------------------------------------------------------------------------------------
def build_tray():
    outer = [(Y_FRONT, 0), (Y_BACK, 0), (Y_BACK, ZTOP), (ymap(71.699), ZTOP), (Y_FRONT, 20.714)]
    # scoop curve, front lip -> flat floor (original points, unchanged)
    scoop = [(39.078, 21.614), (39.482, 20.098), (39.825, 18.812), (39.996, 17.259), (40.142, 15.942),
             (40.649, 14.449), (41.08, 13.183), (41.904, 11.807), (42.602, 10.64), (43.711, 9.434),
             (44.652, 8.411), (46.003, 7.421), (47.149, 6.581), (48.691, 5.846), (49.998, 5.222),
             (51.671, 4.769), (53.09, 4.385), (54.829, 4.232), (56.305, 4.102)]
    back_inner = ymap(106.377)
    cavity = scoop + [(ymap(83.609), 4.102), (ymap(95.929), 12.062), (back_inner, 18.812),
                      (back_inner, ZTOP + 10), (39.078, ZTOP + 10)]
    tray = extrude_yz(outer, X0, X0 + W)
    cuts = [extrude_yz(cavity, X0 + END_WALL + k * PITCH, X0 + END_WALL + k * PITCH + CELL) for k in range(N)]
    tray = tray - Manifold.batch_boolean(cuts, OpType.Add)
    tray = tray + extrude_yz(BAFFLE, X0, X0 + W)
    return tray


# tilted baffle between scoop and reservoir; its upright top part is lengthened by H_EXTRA
BAFFLE = [(y + D_SCOOP, z + (H_EXTRA if z > 27.25 else 0)) for y, z in [
    (70.882, 30.834), (71.699, 31.071), (73.337, 31.071), (73.337, 27.518), (74.227, 25.208),
    (76.625, 18.982), (75.652, 18.607), (73.031, 17.598), (72.142, 19.907), (69.744, 26.134),
    (69.542, 27.258), (68.997, 30.288)]]


def original_clips():
    m = trimesh.load(ORIG_BOTTOM)
    clips = sorted((b for b in m.split(only_watertight=False) if len(b.faces) < 2000), key=lambda b: b.bounds[0, 0])
    assert len(clips) == 3
    return clips


def place_clips(clips):
    """Originals moved back with the wall; the two new ones are copies of the outer originals, one pitch out."""
    placed = []
    for clip, dx in [(clips[0], -HSW_PITCH), (clips[0], 0), (clips[1], 0), (clips[2], 0), (clips[2], HSW_PITCH)]:
        c = clip.copy()
        c.apply_translation([dx, DY, 0])
        placed.append(c)
    return placed


# ---- lid -------------------------------------------------------------------------------------
LID_BACK = Y_BACK - 0.040                  # original lid back edge sits 0.04 inside the bin's back face
LID_DEPTH = 37.33 + D_RES
LID_FRONT = LID_BACK - LID_DEPTH
LID_X0, LID_X1 = X0 - 0.245, X0 + W + 0.245
T_FRONT_LEFT, T_FRONT_RIGHT = 1.3, 11.28   # lid thickness along the front edge (original 0.96 .. 11.28)
SLOPE_Y = 0.16044                          # rise towards the back, as original
SLOPE_X = (T_FRONT_RIGHT - T_FRONT_LEFT) / (LID_X1 - LID_X0)
HOLE_BACK = LID_BACK - 8.62                # back edge of every bolt hole
HOLE_W = 17.3
TAB_H = 5.38


def lid_top(x, y):
    """Lid top surface height above the lid's underside."""
    return T_FRONT_LEFT + SLOPE_X * (x - LID_X0) + SLOPE_Y * (y - LID_FRONT)


def on_top(m):
    """Shift a solid that spans z in [-depth, +big] so z=0 lies on the lid's top surface."""
    return m.warp(lambda v: (v[0], v[1], v[2] + lid_top(v[0], v[1])))


def box(x0, x1, y0, y1, z0, z1):
    return Manifold.cube([x1 - x0, y1 - y0, z1 - z0]).translate([x0, y0, z0])


def text_section(s, height, max_w):
    fp = FontProperties(family="DejaVu Sans", weight="bold")
    tp = TextPath((0, 0), s, size=10, prop=fp)
    polys = [p for p in tp.to_polygons() if len(p) >= 3]
    digits = TextPath((0, 0), "0", size=10, prop=fp).get_extents()
    ext = tp.get_extents()
    scale = height / digits.height
    sx = min(scale, max_w / ext.width)
    cs = CrossSection([[(x, y) for x, y in p] for p in polys], FillRule.EvenOdd)
    cs = cs.translate([-(ext.x0 + ext.width / 2), 0]).scale([sx, scale]).simplify(0.01)
    return cs


def build_lid():
    # body: underside at z=0, top warped onto the sloped plane
    body = box(LID_X0, LID_X1, LID_FRONT, LID_BACK, 0, 1).warp(
        lambda v: (v[0], v[1], v[2] * lid_top(v[0], v[1])))
    cuts = []
    for k, (label, size) in enumerate(zip(LABELS, SIZES + [None])):
        xc = X0 + END_WALL + k * PITCH + CELL / 2
        if size is None:   # nuts / hex key slot, as original
            cuts.append(box(xc - 10.76 / 2, xc + 10.76 / 2, LID_BACK - 22.33, LID_BACK - 16.83, -1, 40))
        else:
            cuts.append(box(xc - HOLE_W / 2, xc + HOLE_W / 2, HOLE_BACK - (size + 1.8), HOLE_BACK, -1, 40))
        txt = text_section(label, 4.7, 17.0).extrude(6).translate([xc, LID_FRONT + 0.81, -1.0])
        cuts.append(on_top(txt))
    # groove along the back rim (original: 2.8 wide, 3.2 deep, 0.82 web to the holes)
    cuts.append(on_top(box(LID_X0 - 1, LID_X1 + 1, LID_BACK - 7.80, LID_BACK - 5.00, -3.2, 5)))
    lid = body - Manifold.batch_boolean(cuts, OpType.Add)

    # U-shaped locating tabs that drop into the two end compartments
    # Built as a bar segment (full U profile) plus wedge legs that start inside the bar, all reaching
    # 0.5 up into the lid: nothing merely touches, which would leave non-manifold edges in the STL.
    f_out = LID_FRONT + 2.174
    b_out = LID_BACK - 2.699
    up, bar, leg = 0.5, 1.194, 19.807
    legs = [[(f_out, up), (f_out + 2.819, up), (f_out + 2.819, 0), (f_out + 0.964, -TAB_H), (f_out, -TAB_H)],
            [(b_out, up), (b_out, -TAB_H), (b_out - 0.963, -TAB_H), (b_out - 2.818, 0), (b_out - 2.818, up)]]
    bar_prof = [(f_out, up), (f_out, -TAB_H), (b_out, -TAB_H), (b_out, up)]

    def tab(x_end, inward):
        """U tab whose bar sits at x_end (the side next to the bin's end wall); legs run `inward` (+1/-1)."""
        def span(a, b):
            return (x_end + inward * a, x_end + inward * b) if inward > 0 else (x_end + inward * b, x_end + inward * a)
        t = extrude_yz(bar_prof, *span(0, bar))
        for p in legs:
            t = t + extrude_yz(p, *span(bar / 2, leg))
        return t
    lid = lid + tab(X0 + END_WALL + 0.176, +1) + tab(X0 + W - END_WALL - 0.176, -1)
    lid = lid.translate([0, 0, ZTOP])     # in place on the bin
    # The front legs hug the baffle's upright back face; where the baffle tilts back below it they
    # would dig in (the original's do, by 0.7 mm). Trim them with 0.15 mm clearance instead.
    baffle = CrossSection([BAFFLE], FillRule.EvenOdd).offset(0.15, JoinType.Miter)
    return lid - extrude_yz(baffle.to_polygons()[0], X0 - 1, X0 + W + 1)


def to_trimesh(m):
    mesh = m.to_mesh()
    return trimesh.Trimesh(np.asarray(mesh.vert_properties)[:, :3], np.asarray(mesh.tri_verts), process=False)


def main():
    tray = to_trimesh(build_tray())
    clips = place_clips(original_clips())
    bottom = trimesh.util.concatenate([tray] + clips)
    bottom.export(HERE / "HSW_m3Sorter40_bottom.stl")

    lid = to_trimesh(build_lid())
    lid.apply_translation([0, 0, -lid.bounds[0, 2]])   # print orientation as original: tabs down
    lid.export(HERE / "HSW_m3Sorter40_top.stl")
    print("bottom", bottom.extents.round(2), "lid", lid.extents.round(2))


if __name__ == "__main__":
    main()
