"""Interfacing: Algorithm-1 attack route -> gps-sdr-sim dynamic motion CSV.

location_spoof.attack() returns AttackResult tuples whose victim_route and
ghost_route are lists of Segment objects in the graph's *projected* (UTM,
metric) CRS. full_tx_pipeline.py / gps-sdr-sim's ``-x`` flag want a headerless
10 Hz "LLH" motion file:

        time_s, latitude_deg, longitude_deg, altitude_m

(identical format to CoordinateFIles/moving_north.csv). This module bridges the
two: it walks a route's road-following polyline, resamples it to a constant
ground speed at a fixed sample rate, inverse-projects the points back to WGS84,
and writes the gps-sdr-sim file.

What to transmit: the GHOST route (Gamma_g). The spoofer must make the victim's
receiver *report* motion along the ghost route so the nav app emits the turn
instructions that, followed from Loc_ac, divert the victim. ``which="ghost"``
is therefore the default; ``which="victim"`` is provided only for plotting /
sanity checks.

Scope: this produces an offline motion file for bench verification (feed the IQ
to gnss-sdr and confirm it decodes the ghost track). It does NOT close the loop
against a live receiver's real-time speed -- that is out of scope here.

Depends only on networkx-level graph access + pyproj (a geopandas dependency,
so already present wherever location_spoof runs). It does not import
location_spoof, so it can run without osmnx/geopandas in the environment.
"""

from __future__ import annotations

import argparse
import math
import pickle
from pathlib import Path

import numpy as np
from pyproj import Transformer


# --- route -> projected polyline (pure networkx; mirrors location_spoof) -----
def _xy(G, n):
    d = G.nodes[n]
    return d["x"], d["y"]


def _route_nodes(route):
    """Flatten a list of Segments into one node path (segments share a node)."""
    nodes = list(route[0].nodes)
    for seg in route[1:]:
        nodes.extend(seg.nodes[1:])
    return nodes


def _route_xy(G, node_path):
    """Projected (x, y) polyline for a node path, following edge geometry when
    present (so curved roads are sampled, not chorded)."""
    xs, ys = [], []
    for a, b in zip(node_path[:-1], node_path[1:]):
        data = min(G[a][b].values(), key=lambda d: d.get("length", 0.0))
        geom = data.get("geometry")
        pts = list(geom.coords) if geom is not None else [_xy(G, a), _xy(G, b)]
        for x, y in pts[:-1]:          # drop last to avoid duplicating shared nodes
            xs.append(x)
            ys.append(y)
    xs.append(_xy(G, node_path[-1])[0])
    ys.append(_xy(G, node_path[-1])[1])
    return np.asarray(xs, float), np.asarray(ys, float)


def _graph_crs(G):
    crs = G.graph.get("crs")
    if crs is None:
        raise ValueError(
            "Graph has no 'crs' in G.graph; pass a projected graph "
            "(ox.project_graph) or give crs= explicitly."
        )
    return crs


# --- core: projected polyline -> resampled LLH samples -----------------------
def _resample_polyline(xs, ys, step_m):
    """Return points spaced ``step_m`` apart along the (x, y) polyline by arc
    length, including both endpoints. Consecutive duplicate vertices are dropped
    so cumulative distance is strictly increasing."""
    keep = np.concatenate(([True], (np.diff(xs) != 0) | (np.diff(ys) != 0)))
    xs, ys = xs[keep], ys[keep]
    if len(xs) == 1:                                  # degenerate: single point
        return xs.copy(), ys.copy(), 0.0

    seg = np.hypot(np.diff(xs), np.diff(ys))
    cum = np.concatenate(([0.0], np.cumsum(seg)))
    total = float(cum[-1])

    n = max(1, int(math.floor(total / step_m)))       # number of steps
    s = np.arange(n + 1) * step_m                      # sample arc lengths
    s[-1] = min(s[-1], total)                          # clamp last to the end
    rx = np.interp(s, cum, xs)
    ry = np.interp(s, cum, ys)
    return rx, ry, total


def route_to_llh_samples(G, route, speed_mps=12.0, rate_hz=10.0,
                         altitude_m=187.0, crs=None):
    """Resample a route (list of Segments) to a constant-speed LLH track.

    Returns (times_s, lats_deg, lons_deg, alts_m, total_len_m).
    """
    if speed_mps <= 0 or rate_hz <= 0:
        raise ValueError("speed_mps and rate_hz must be positive")

    xs, ys = _route_xy(G, _route_nodes(route))
    step_m = speed_mps / rate_hz
    rx, ry, total = _resample_polyline(xs, ys, step_m)

    transformer = Transformer.from_crs(crs or _graph_crs(G), "EPSG:4326",
                                       always_xy=True)
    lons, lats = transformer.transform(rx, ry)        # (easting,northing)->(lon,lat)

    t = np.arange(len(rx)) / rate_hz
    alts = np.full(len(rx), float(altitude_m))
    return t, np.asarray(lats), np.asarray(lons), alts, total


def write_llh_csv(path, t, lats, lons, alts):
    """Write the headerless gps-sdr-sim ``-x`` file, matching the existing
    CoordinateFIles formatting exactly."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        for ti, la, lo, al in zip(t, lats, lons, alts):
            f.write(f"{ti:5.1f}, {la:.9f}, {lo:.9f}, {al:10.3f}\n")
    return path


def attack_result_to_csv(G, result, out_path, which="ghost", speed_mps=12.0,
                         rate_hz=10.0, altitude_m=187.0, max_duration_s=300.0,
                         fit_speed=True, crs=None):
    """Convert one AttackResult's ghost (default) or victim route to a
    gps-sdr-sim dynamic motion CSV.

    gps-sdr-sim caps dynamic scenarios at ~300 s. If the route is too long for
    the requested speed, ``fit_speed`` raises the speed to fit (with a warning);
    otherwise a ValueError is raised.

    Returns a dict of metadata (also what the CLI prints).
    """
    route = {"ghost": result.ghost_route, "victim": result.victim_route}[which]

    # Pre-measure length to decide whether speed must be bumped to fit the cap.
    xs, ys = _route_xy(G, _route_nodes(route))
    _, _, total = _resample_polyline(xs, ys, max(speed_mps / rate_hz, 1e-9))
    warning = None
    min_speed = total / max_duration_s if max_duration_s > 0 else 0.0
    if speed_mps < min_speed:
        if fit_speed:
            warning = (f"route is {total:.0f} m; {speed_mps:.1f} m/s would exceed "
                       f"the {max_duration_s:.0f} s gps-sdr-sim cap -> speed "
                       f"raised to {min_speed:.2f} m/s ({min_speed * 2.237:.1f} mph)")
            speed_mps = min_speed * 1.001
        else:
            raise ValueError(
                f"route length {total:.0f} m at {speed_mps:.1f} m/s needs "
                f"{total / speed_mps:.0f} s > {max_duration_s:.0f} s cap; "
                f"raise speed_mps to >= {min_speed:.2f} or set fit_speed=True"
            )

    t, lats, lons, alts, total = route_to_llh_samples(
        G, route, speed_mps=speed_mps, rate_hz=rate_hz,
        altitude_m=altitude_m, crs=crs)
    write_llh_csv(out_path, t, lats, lons, alts)

    return {
        "path": str(out_path),
        "which": which,
        "samples": int(len(t)),
        "duration_s": round(float(t[-1]), 1),
        "length_m": round(total, 1),
        "speed_mps": round(speed_mps, 3),
        "rate_hz": rate_hz,
        "start_latlon": (round(float(lats[0]), 6), round(float(lons[0]), 6)),
        "end_latlon": (round(float(lats[-1]), 6), round(float(lons[-1]), 6)),
        "gps_sdr_sim_duration_arg": max(1, min(math.floor(float(t[-1])), int(max_duration_s))),
        "warning": warning,
    }


# --- raw waypoint dump (inspection only) -------------------------------------
def write_waypoint_csv(G, route, out_path, crs=None):
    """Dump a route's raw graph-node waypoints (the intersection vertices,
    unresampled) to a CSV for eyeballing or hand-off.

    NOT a gps-sdr-sim motion file: it is sparse, has no timing, and follows the
    straight-line node sequence rather than edge geometry. Do not pass it to
    full_tx_pipeline.py. The leading ``#`` comment and the header row mark it as
    distinct from the headerless motion files in CoordinateFIles/.
    """
    node_path = _route_nodes(route)
    xs = np.array([_xy(G, n)[0] for n in node_path], float)
    ys = np.array([_xy(G, n)[1] for n in node_path], float)
    transformer = Transformer.from_crs(crs or _graph_crs(G), "EPSG:4326",
                                       always_xy=True)
    lons, lats = transformer.transform(xs, ys)

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as f:
        f.write("# raw route waypoints for inspection only -- "
                "NOT a gps-sdr-sim motion file (sparse, no timing)\n")
        f.write("point_index,node_id,latitude,longitude\n")
        for i, (n, la, lo) in enumerate(zip(node_path, lats, lons)):
            f.write(f"{i},{n},{la:.9f},{lo:.9f}\n")
    return out_path, node_path, lats, lons


def attack_result_to_waypoint_csv(G, result, out_path, which="ghost", crs=None):
    """Write the ghost (default) or victim route's raw waypoints for inspection.

    Returns metadata (also what the CLI prints).
    """
    route = {"ghost": result.ghost_route, "victim": result.victim_route}[which]
    _, node_path, lats, lons = write_waypoint_csv(G, route, out_path, crs=crs)
    return {
        "path": str(out_path),
        "which": which,
        "waypoints": int(len(node_path)),
        "segments": int(len(route)),
        "start_latlon": (round(float(lats[0]), 6), round(float(lons[0]), 6)),
        "end_latlon": (round(float(lats[-1]), 6), round(float(lons[-1]), 6)),
    }


# --- CLI ---------------------------------------------------------------------
def _run_live(args):
    """Run the attack live (needs osmnx/geopandas) and export option --index."""
    import geopandas as gpd            # noqa: local import, heavy deps
    import osmnx as ox                 # noqa
    from shapely.geometry import Point
    import location_spoof as ls

    G = ox.project_graph(
        ox.graph_from_point(tuple(args.center), dist=args.dist, network_type="drive"))
    _, edges = ox.graph_to_gdfs(G)
    to_proj = lambda lon, lat: gpd.GeoSeries(
        [Point(lon, lat)], crs="EPSG:4326").to_crs(edges.crs).iloc[0]
    loc_ac = to_proj(args.loc_ac[1], args.loc_ac[0])
    dest = to_proj(args.dest[1], args.dest[0])

    results = ls.attack(G, dest, loc_ac, edges)
    if not results:
        raise SystemExit(
            "attack() found no options for those inputs -- widen the search "
            "(raise MAX_DRIFT/MAX_DIST in location_spoof) or pick a farther dest."
        )
    if not -len(results) <= args.index < len(results):
        raise SystemExit(f"--index {args.index} out of range (0..{len(results) - 1})")
    print(f"attack() returned {len(results)} option(s); exporting index {args.index}")
    return G, results[args.index]


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--pickle", help="pickle of (G, AttackResult) to export")
    src.add_argument("--live", action="store_true",
                     help="run location_spoof.attack() live (needs osmnx/geopandas)")
    p.add_argument("--which", choices=("ghost", "victim"), default="ghost")
    p.add_argument("--raw", action="store_true",
                   help="dump raw route waypoints for inspection instead of a "
                        "motion file (NOT usable by full_tx_pipeline.py)")
    p.add_argument("--speed", type=float, default=12.0, help="m/s (default 12)")
    p.add_argument("--rate", type=float, default=10.0, help="Hz (default 10)")
    p.add_argument("--alt", type=float, default=187.0, help="altitude m")
    p.add_argument("-o", "--out", default=None,
                   help="output path (default: spoof_route.csv, or "
                        "<which>_waypoints.csv with --raw)")
    # live-only inputs
    p.add_argument("--center", type=float, nargs=2, default=[40.4259, -86.9081],
                   metavar=("LAT", "LON"))
    p.add_argument("--dist", type=int, default=1500)
    p.add_argument("--loc-ac", type=float, nargs=2, default=[40.4259, -86.9081],
                   metavar=("LAT", "LON"))
    p.add_argument("--dest", type=float, nargs=2, default=[40.4350, -86.9000],
                   metavar=("LAT", "LON"))
    p.add_argument("--index", type=int, default=0, help="which attack option")
    args = p.parse_args()

    if args.live:
        G, result = _run_live(args)
    else:
        with open(args.pickle, "rb") as f:
            G, result = pickle.load(f)

    if args.raw:
        out = args.out or f"CoordinateFIles/{args.which}_waypoints.csv"
        meta = attack_result_to_waypoint_csv(G, result, out, which=args.which)
        print(f"Wrote {meta['path']}  (INSPECTION ONLY -- not a motion file)")
        print(f"  {meta['which']} route: {meta['waypoints']} waypoints across "
              f"{meta['segments']} segment(s)")
        print(f"  start {meta['start_latlon']} -> end {meta['end_latlon']}")
        return

    out = args.out or "CoordinateFIles/spoof_route.csv"
    meta = attack_result_to_csv(
        G, result, out, which=args.which, speed_mps=args.speed,
        rate_hz=args.rate, altitude_m=args.alt)

    if meta["warning"]:
        print("WARNING:", meta["warning"])
    print(f"Wrote {meta['path']}")
    print(f"  {meta['which']} route: {meta['samples']} samples @ {meta['rate_hz']} Hz "
          f"= {meta['duration_s']} s, {meta['length_m']} m @ {meta['speed_mps']} m/s")
    print(f"  start {meta['start_latlon']} -> end {meta['end_latlon']}")
    print(f"  then: python3 full_tx_pipeline.py {meta['path']}   "
          f"(set gps-sdr-sim -d {meta['gps_sdr_sim_duration_arg']}, -x this file)")


if __name__ == "__main__":
    main()
