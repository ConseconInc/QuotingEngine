"""
tube_laser_program.py

Reusable tube-laser quoting/nesting program.

Given a STEP file containing a welded tube frame (solids = individual tube
segments, axis-aligned rectangular/square hollow tube, straight square cuts),
this program:

  1. Reads every solid in the STEP file.
  2. Classifies each as a rectangular/square tube (or flags it as a solid
     bar if no hollow is detected).
  3. Extracts outer cross-section (W x H), wall thickness, and cut length
     (stock length consumed) for each solid.
  4. Groups solids into unique part definitions (same profile + length) and
     counts quantity-per-set.
  5. Computes pierce count and actual laser cutting distance per part
     (quoting basis: 2 pierces / 2 x perimeter per piece -- one cross-cut
     per end, priced in isolation).
  6. Nests each unique tube profile's parts onto raw stock bars (default
     20'-0" / 240"), honoring:
        - chuck loss (default 3.5" per bar, unusable)
        - gap between adjacent parts (default 1/16")
     using First-Fit-Decreasing bin packing, for arbitrary order quantities
     (e.g. 5 sets, 10 sets).
  7. Reports bars required, drop/scrap length, utilization %, and total
     nested pierce count / cut distance per profile and per bar.

NOTE ON UNITS: all output dimensions are in INCHES. STEP files are read in
whatever length unit they were exported in (typically mm) and converted.

Time-per-pierce and time-per-inch (by material/thickness) are intentionally
NOT included -- per the shop's request, those will be plugged in later from
their own cut-speed / pierce-time tables. This program outputs pierce COUNTS
and cut DISTANCES only, which the shop can multiply by their own rate table.

Usage (as a library):

    from tube_laser_program import analyze_step, nest_parts

    parts = analyze_step("myfile.step")           # -> list[TubePart]
    grouped = group_parts(parts)                   # -> list[PartGroup]
    nesting = nest_all(grouped, qty_multiplier=5, stock_len=240.0,
                        chuck_loss=3.5, gap=0.0625)

Or run directly:

    python3 tube_laser_program.py myfile.step --sets 5 10
"""

from __future__ import annotations

import argparse
import csv
import math
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

# ---------------------------------------------------------------------------
# STEP -> geometry extraction (requires cadquery-ocp / OCP)
# ---------------------------------------------------------------------------

MM_PER_IN = 25.4


@dataclass
class TubePart:
    solid_index: int
    axis: str                 # 'X', 'Y', or 'Z' (global axis the tube runs along)
    length_in: float          # stock length consumed (end to end along axis)
    width_in: float           # outer cross-section dim 1 (smaller)
    height_in: float          # outer cross-section dim 2 (larger, or equal)
    wall_in: float            # wall thickness (0.0 if solid bar)
    is_solid_bar: bool        # True if no hollow was detected
    end_square: bool          # True if both ends are 90 deg to axis (no miter)
    max_end_tilt_deg: float   # largest deviation from square on either end


def _face_planarity_axis_info(sol, axis_vec):
    """Return (num_wall_faces, end_tilt_angles_deg) for a solid, given the
    tube axis unit vector."""
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane

    fexp = TopExp_Explorer(sol, TopAbs_FACE)
    wall_count = 0
    end_tilts = []
    while fexp.More():
        f = TopoDS.Face_s(fexp.Current())
        ad = BRepAdaptor_Surface(f, True)
        if ad.GetType() == GeomAbs_Plane:
            pln = ad.Plane()
            n = pln.Axis().Direction()
            nv = np.array([n.X(), n.Y(), n.Z()])
            nv = nv / np.linalg.norm(nv)
            dotv = abs(float(np.dot(nv, axis_vec)))
            if dotv > 0.4:
                end_tilts.append(math.degrees(math.acos(min(1.0, dotv))))
            else:
                wall_count += 1
        fexp.Next()
    return wall_count, end_tilts


def analyze_step(path: str) -> list[TubePart]:
    """Read a STEP file and return one TubePart per solid found."""
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopExp import TopExp_Explorer, TopExp
    from OCP.TopAbs import TopAbs_SOLID, TopAbs_VERTEX
    from OCP.TopoDS import TopoDS
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.GProp import GProp_GProps
    from OCP.BRepGProp import BRepGProp
    from OCP.BRep import BRep_Tool
    from OCP.TopTools import TopTools_IndexedMapOfShape

    reader = STEPControl_Reader()
    status = reader.ReadFile(path)
    if str(status) not in ("IFSelect_ReturnStatus.IFSelect_RetDone",):
        raise RuntimeError(f"Failed to read STEP file {path!r}: status={status}")
    reader.TransferRoots()
    shape = reader.OneShape()

    exp = TopExp_Explorer(shape, TopAbs_SOLID)
    solids = []
    while exp.More():
        solids.append(TopoDS.Solid_s(exp.Current()))
        exp.Next()

    def get_vertices(sol):
        vmap = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(sol, TopAbs_VERTEX, vmap)
        pts = []
        for i in range(1, vmap.Size() + 1):
            v = TopoDS.Vertex_s(vmap.FindKey(i))
            p = BRep_Tool.Pnt_s(v)
            pts.append((p.X(), p.Y(), p.Z()))
        return np.array(pts)

    parts: list[TubePart] = []
    for idx, sol in enumerate(solids):
        bbox = Bnd_Box()
        BRepBndLib.Add_s(sol, bbox)
        xmin, ymin, zmin, xmax, ymax, zmax = bbox.Get()
        dims = [xmax - xmin, ymax - ymin, zmax - zmin]
        axis_i = int(np.argmax(dims))
        axis_name = ["X", "Y", "Z"][axis_i]
        axis_vec = np.zeros(3)
        axis_vec[axis_i] = 1.0

        pts = get_vertices(sol)
        proj = pts @ axis_vec
        length_mm = float(proj.max() - proj.min())

        cross_mm = sorted([dims[i] for i in range(3) if i != axis_i])
        W_mm, H_mm = cross_mm

        vprops = GProp_GProps()
        BRepGProp.VolumeProperties_s(sol, vprops)
        vol = vprops.Mass()
        cross_area = vol / length_mm if length_mm else 0.0

        outer_area = W_mm * H_mm
        inner_area = outer_area - cross_area
        is_solid_bar = inner_area < 5.0  # mm^2 tolerance -> essentially no bore

        if not is_solid_bar:
            a, b = 4.0, -2.0 * (W_mm + H_mm)
            c = outer_area - inner_area
            disc = b * b - 4 * a * c
            t_mm = (-b - math.sqrt(disc)) / (2 * a) if disc >= 0 else float("nan")
        else:
            t_mm = 0.0

        wall_count, end_tilts = _face_planarity_axis_info(sol, axis_vec)
        max_tilt = max(end_tilts) if end_tilts else 0.0

        parts.append(
            TubePart(
                solid_index=idx,
                axis=axis_name,
                length_in=length_mm / MM_PER_IN,
                width_in=W_mm / MM_PER_IN,
                height_in=H_mm / MM_PER_IN,
                wall_in=t_mm / MM_PER_IN,
                is_solid_bar=is_solid_bar,
                end_square=max_tilt < 0.5,
                max_end_tilt_deg=max_tilt,
            )
        )
    return parts


# ---------------------------------------------------------------------------
# Grouping into unique part definitions
# ---------------------------------------------------------------------------


@dataclass
class PartGroup:
    tag: str
    width_in: float
    height_in: float
    wall_in: float
    length_in: float
    is_solid_bar: bool
    end_square: bool
    qty_per_set: int
    solid_indices: list = field(default_factory=list)

    @property
    def perimeter_in(self) -> float:
        """Outer profile perimeter (flat-rectangle approximation, corner
        radius not subtracted -- negligible for tube-laser cross-cut length
        estimates on thin-wall structural tube)."""
        return 2.0 * (self.width_in + self.height_in)

    @property
    def pierces_per_piece(self) -> int:
        """Quoting basis: each piece needs one pierce+cut at each end when
        priced/programmed in isolation."""
        return 2

    @property
    def cut_len_per_piece_in(self) -> float:
        """Quoting basis: two full-perimeter cross-cuts per piece."""
        return 2.0 * self.perimeter_in

    @property
    def profile_key(self):
        return (round(self.width_in, 3), round(self.height_in, 3), round(self.wall_in, 4), self.is_solid_bar)


def group_parts(parts: list[TubePart]) -> list[PartGroup]:
    buckets: dict = defaultdict(list)
    for p in parts:
        key = (
            round(p.width_in, 3),
            round(p.height_in, 3),
            round(p.wall_in, 4),
            round(p.length_in, 3),
            p.is_solid_bar,
            p.end_square,
        )
        buckets[key].append(p)

    groups = []
    # sort: largest cross-section first, then longest length first, for stable/readable tags
    for key, members in sorted(
        buckets.items(), key=lambda kv: (-kv[0][0] * kv[0][1], -kv[0][3])
    ):
        W, H, t, L, is_bar, sq = key
        groups.append(
            PartGroup(
                tag="",  # assigned after sort
                width_in=W,
                height_in=H,
                wall_in=t,
                length_in=L,
                is_solid_bar=is_bar,
                end_square=sq,
                qty_per_set=len(members),
                solid_indices=[m.solid_index for m in members],
            )
        )

    for i, g in enumerate(groups):
        g.tag = f"P{i+1:02d}"
    return groups


# ---------------------------------------------------------------------------
# Nesting (First-Fit-Decreasing bin packing per tube profile)
# ---------------------------------------------------------------------------


@dataclass
class Bin:
    parts: list = field(default_factory=list)   # list of (tag, length_in)
    used_in: float = 0.0

    def n_parts(self):
        return len(self.parts)


@dataclass
class ProfileNestResult:
    profile: tuple            # (W, H, wall, is_solid_bar)
    stock_len_in: float
    usable_len_in: float
    bars: list                # list[Bin]
    total_qty: int

    @property
    def n_bars(self):
        return len(self.bars)

    @property
    def total_drop_in(self):
        return sum(self.usable_len_in - b.used_in for b in self.bars)

    @property
    def total_stock_purchased_in(self):
        return self.n_bars * self.stock_len_in

    @property
    def utilization_pct(self):
        useful = sum(length for b in self.bars for _, length in b.parts)
        purchased = self.total_stock_purchased_in
        return 100.0 * useful / purchased if purchased else 0.0


def nest_profile(
    items: list,             # list of (tag, length_in), one entry per required piece
    perimeter_in: float,
    stock_len_in: float = 240.0,
    chuck_loss_in: float = 3.5,
    gap_in: float = 0.0625,
) -> ProfileNestResult:
    usable = stock_len_in - chuck_loss_in
    # First-Fit-Decreasing
    items_sorted = sorted(items, key=lambda x: -x[1])
    bins: list[Bin] = []
    for tag, length in items_sorted:
        placed = False
        for b in bins:
            needed = length if b.n_parts() == 0 else length + gap_in
            if b.used_in + needed <= usable + 1e-9:
                b.parts.append((tag, length))
                b.used_in += needed
                placed = True
                break
        if not placed:
            nb = Bin()
            nb.parts.append((tag, length))
            nb.used_in = length
            bins.append(nb)
    return ProfileNestResult(
        profile=None, stock_len_in=stock_len_in, usable_len_in=usable,
        bars=bins, total_qty=len(items),
    )


def nest_all(
    groups: list[PartGroup],
    qty_multiplier: int,
    stock_len_in: float = 240.0,
    chuck_loss_in: float = 3.5,
    gap_in: float = 0.0625,
) -> dict:
    """Nest every profile group's required pieces for qty_multiplier sets.
    Returns {profile_key: ProfileNestResult}."""
    by_profile: dict = defaultdict(list)
    for g in groups:
        for _ in range(g.qty_per_set * qty_multiplier):
            by_profile[g.profile_key].append((g.tag, g.length_in))

    perim_by_profile = {g.profile_key: g.perimeter_in for g in groups}

    results = {}
    for prof, items in by_profile.items():
        res = nest_profile(
            items, perim_by_profile[prof], stock_len_in, chuck_loss_in, gap_in
        )
        res.profile = prof
        results[prof] = res
    return results


def bar_pierces_and_cut(bar: Bin, perimeter_in: float, facing_cut: bool = True) -> tuple[int, float]:
    """Actual nested-run pierce count & cut distance for one bar, sharing
    cut lines between adjacent parts.
    Convention: 1 chop cut separates each part from the next; +1 additional
    facing cut at the very front of the bar (raw mill end faced off first).
    pierces = n_parts + (1 if facing_cut else 0)
    """
    n = bar.n_parts()
    pierces = n + (1 if facing_cut else 0)
    cut_len = pierces * perimeter_in
    return pierces, cut_len


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main():
    ap = argparse.ArgumentParser(description="Tube laser breakdown + nesting")
    ap.add_argument("step_file")
    ap.add_argument("--sets", type=int, nargs="+", default=[1], help="order quantities in sets")
    ap.add_argument("--stock-len", type=float, default=240.0, help="raw stock length, inches (default 240 = 20ft)")
    ap.add_argument("--chuck-loss", type=float, default=3.5, help="unusable chuck length, inches")
    ap.add_argument("--gap", type=float, default=0.0625, help="gap between nested parts, inches")
    args = ap.parse_args()

    parts = analyze_step(args.step_file)
    groups = group_parts(parts)

    print(f"\n{len(parts)} solids -> {len(groups)} unique part definitions per set\n")
    print(f"{'Tag':<5}{'Qty/Set':>8}  {'W in':>7}{'H in':>7}{'Wall in':>9}{'Length in':>11}  {'Type':<10}{'Ends'}")
    for g in groups:
        kind = "SOLID BAR" if g.is_solid_bar else "tube"
        ends = "square" if g.end_square else f"MITER {max(0,0):.1f}"
        print(f"{g.tag:<5}{g.qty_per_set:>8}  {g.width_in:>7.3f}{g.height_in:>7.3f}{g.wall_in:>9.4f}{g.length_in:>11.3f}  {kind:<10}{ends}")

    for sets in args.sets:
        print(f"\n=== NESTING for {sets} set(s) ===")
        nest = nest_all(groups, sets, args.stock_len, args.chuck_loss, args.gap)
        for prof, res in nest.items():
            W, H, t, is_bar = prof
            label = "SOLID BAR" if is_bar else f"{W}x{H} x {t:.4f} wall tube"
            print(f" Profile {label}: {res.total_qty} pcs -> {res.n_bars} bars of {args.stock_len:.1f}\", "
                  f"drop={res.total_drop_in:.2f}\", util={res.utilization_pct:.1f}%")


if __name__ == "__main__":
    main()


# ---------------------------------------------------------------------------
# Pricing (added per shop rules: independent cuts, trim cut, allocate full
# bar cost across nested parts)
# ---------------------------------------------------------------------------


@dataclass
class PriceBook:
    material_cost_per_bar: dict   # profile_key -> $ cost per 20' bar (no markup)
    markup_pct: float             # e.g. 0.15
    cut_cost_each: float          # flat $ per straight cut
    trim_cut_in: float = 0.125    # length removed by the start-of-tube trim cut


def price_nesting(groups: list, nest: dict, pb: PriceBook) -> dict:
    """Return {tag: {'qty':..., 'material_$':..., 'cut_$':..., 'total_$':...,
    'unit_$':...}} plus a '_TOTALS' key."""
    tag_result = {g.tag: {"qty": 0, "material_$": 0.0, "cut_$": 0.0} for g in groups}
    grand_material = 0.0
    grand_cut = 0.0
    grand_bars = 0

    for prof, res in nest.items():
        bar_cost = pb.material_cost_per_bar[prof] * (1.0 + pb.markup_pct)
        for b in res.bars:
            grand_bars += 1
            bar_part_len_sum = sum(length for _, length in b.parts)
            # trim cut, once per bar
            trim_cost = pb.cut_cost_each
            # each part gets its own 2 independent cuts (no shared lines)
            n_parts = b.n_parts()
            part_cuts_cost = 2 * pb.cut_cost_each * n_parts
            bar_cut_cost_total = trim_cost + part_cuts_cost

            grand_material += bar_cost
            grand_cut += bar_cut_cost_total

            for tag, length in b.parts:
                share = length / bar_part_len_sum if bar_part_len_sum else 0.0
                mat_alloc = bar_cost * share
                cut_alloc = 2 * pb.cut_cost_each + (trim_cost * share)
                tag_result[tag]["qty"] += 1
                tag_result[tag]["material_$"] += mat_alloc
                tag_result[tag]["cut_$"] += cut_alloc

    for tag, d in tag_result.items():
        d["total_$"] = d["material_$"] + d["cut_$"]
        d["unit_$"] = d["total_$"] / d["qty"] if d["qty"] else 0.0

    tag_result["_TOTALS"] = {
        "qty": sum(d["qty"] for t, d in tag_result.items() if t != "_TOTALS"),
        "material_$": grand_material,
        "cut_$": grand_cut,
        "total_$": grand_material + grand_cut,
        "bars": grand_bars,
    }
    return tag_result
