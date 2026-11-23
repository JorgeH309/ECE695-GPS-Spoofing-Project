"""Implementation of Algorithm 1 (Attack algorithm) from location.pdf.

Given a road network G, a victim destination D, and the victim's actual
current location Loc_ac, the attack searches for ghost current locations
Loc_gc (within a drift bound) such that the ghost navigation route from
Loc_gc to D can be matched, segment-by-segment, by a real victim route
originating at Loc_ac under three practical constraints:

  (1) Ω_driftDis  - max instantaneous drift ||Loc_gc - Loc_ac||
  (2) Ω_maxDis    - max spoofed distance ||Sg_i - Sv_i|| per segment
  (3) Ω_speed     - speed scale factor on per-segment length match

Routes are represented as sequences of *longest continuous segments*
S = (S1, ..., Sm): consecutive road edges are aggregated into one segment
while the turn angle between them stays below ANGLE_THRESH (theta); a turn
larger than theta ends a segment.

All geometry is done in the projected (metric) CRS of the graph.
"""

import math
from dataclasses import dataclass
from typing import List, Optional

import osmnx as ox
import geopandas as gpd
import matplotlib
matplotlib.use("Agg")  # headless: write PNG without a display
import matplotlib.pyplot as plt
from shapely.geometry import Point

# --- Practical constraints Omega (defaults; tune per attack) ----------------
MAX_DRIFT = 250.0   # Omega_driftDis [m]  - ghost current location drift bound
MAX_DIST = 1000.0   # Omega_maxDis   [m]  - per-segment spoofed distance bound
MAX_SPEED = 0.6    # Omega_speed    [-]  - speed scale factor (fractional)

ANGLE_THRESH = 10.0  # theta [deg] - turn below which segments are "continuous"

PURDUE_BOX = (-86.921060, 40.423968, -86.909494, 40.433033)  # (W, S, E, N)


# ===========================================================================
# Geometry helpers (operate on the projected MultiDiGraph G)
# ===========================================================================
def _xy(G, n):
    d = G.nodes[n]
    return d["x"], d["y"]


def _bearing(G, a, b) -> float:
    """Heading (deg) of the directed edge a->b in projected coords."""
    (xa, ya), (xb, yb) = _xy(G, a), _xy(G, b)
    return math.degrees(math.atan2(yb - ya, xb - xa))


def _signed_turn(in_bearing: float, out_bearing: float) -> float:
    """Signed turn angle in (-180, 180]; positive = left (CCW), negative = right."""
    d = (out_bearing - in_bearing + 180.0) % 360.0 - 180.0
    return d if d != -180.0 else 180.0


def _edge_length(G, u, v) -> float:
    """Length [m] of edge u->v (min over parallel keys)."""
    return min(data.get("length", 0.0) for data in G[u][v].values())


def _maneuver_category(turn: float, theta: float = ANGLE_THRESH) -> str:
    """Map a signed turn angle to a maneuver instruction category."""
    a = turn
    if abs(a) <= theta:
        return "straight"
    if a > 0:
        return "u-turn-left" if a > 135.0 else "turn-left"
    return "u-turn-right" if a < -135.0 else "turn-right"


# ===========================================================================
# Longest-continuous-segment representation
# ===========================================================================
@dataclass
class Segment:
    """A longest continuous segment: an ordered list of >= 2 graph nodes."""
    nodes: List[int]
    length: float

    @property
    def start(self) -> int:
        return self.nodes[0]

    @property
    def end(self) -> int:
        return self.nodes[-1]

    def start_bearing(self, G) -> float:
        return _bearing(G, self.nodes[0], self.nodes[1])

    def end_bearing(self, G) -> float:
        return _bearing(G, self.nodes[-2], self.nodes[-1])


def _extend_segment(G, u, w, theta: float) -> Segment:
    """Build the longest continuous segment starting with edge u->w by greedily
    following the straightest continuation (turn <= theta) at each intersection."""
    nodes = [u, w]
    length = _edge_length(G, u, w)
    prev, cur = u, w
    while True:
        in_b = _bearing(G, prev, cur)
        best, best_turn = None, None
        for nxt in G.successors(cur):
            if nxt == prev or nxt in nodes:  # no U-turn / no self-intersection
                continue
            turn = _signed_turn(in_b, _bearing(G, cur, nxt))
            if abs(turn) <= theta and (best is None or abs(turn) < abs(best_turn)):
                best, best_turn = nxt, turn
        if best is None:
            break
        length += _edge_length(G, cur, best)
        nodes.append(best)
        prev, cur = cur, best
    return Segment(nodes, length)


def _segments_from_node(G, v, theta: float) -> List[Segment]:
    """Candidate continuous segments the victim can traverse starting at node v.

    For each outgoing road we follow the straightest continuation (turn <= theta),
    emitting a segment every time we reach an intersection that actually offers a
    turn (an outgoing edge with |turn| > theta) -- i.e. a node where the victim
    could leave this road -- plus the maximal run (dead end / geometric end).

    This mirrors how the ghost route is segmented (a segment ends where the route
    turns), so victim and ghost segment *lengths* are comparable; emitting only the
    single maximal run would make matches past the first segment nearly impossible.
    """
    out: List[Segment] = []
    for w in G.successors(v):
        nodes = [v, w]
        length = _edge_length(G, v, w)
        prev, cur = v, w
        while True:
            in_b = _bearing(G, prev, cur)
            # Does cur offer a genuine turn option? If so it is a valid segment end.
            offers_turn = any(
                n not in nodes and abs(_signed_turn(in_b, _bearing(G, cur, n))) > theta
                for n in G.successors(cur)
            )
            if offers_turn:
                out.append(Segment(list(nodes), length))
            # Straightest continuation along the same road.
            best, best_turn = None, None
            for n in G.successors(cur):
                if n == prev or n in nodes:
                    continue
                turn = _signed_turn(in_b, _bearing(G, cur, n))
                if abs(turn) <= theta and (best is None or abs(turn) < abs(best_turn)):
                    best, best_turn = n, turn
            if best is None:
                out.append(Segment(list(nodes), length))  # maximal / dead end
                break
            length += _edge_length(G, cur, best)
            nodes.append(best)
            prev, cur = cur, best
    return out


def _path_to_segments(G, path: List[int], theta: float) -> List[Segment]:
    """Aggregate a node path into longest continuous segments by splitting wherever
    the turn angle between consecutive edges exceeds theta."""
    if path is None or len(path) < 2:
        return []
    segs: List[Segment] = []
    seg_nodes = [path[0], path[1]]
    seg_len = _edge_length(G, path[0], path[1])
    for k in range(1, len(path) - 1):
        in_b = _bearing(G, path[k - 1], path[k])
        out_b = _bearing(G, path[k], path[k + 1])
        if abs(_signed_turn(in_b, out_b)) <= theta:
            seg_nodes.append(path[k + 1])
            seg_len += _edge_length(G, path[k], path[k + 1])
        else:
            segs.append(Segment(seg_nodes, seg_len))
            seg_nodes = [path[k], path[k + 1]]
            seg_len = _edge_length(G, path[k], path[k + 1])
    segs.append(Segment(seg_nodes, seg_len))
    return segs


# ===========================================================================
# Algorithm 1 building blocks
# ===========================================================================
def findGhostLocCand(edges: gpd.GeoDataFrame, loc_ac: Point,
                     drift: float = MAX_DRIFT) -> List[Point]:
    """Preprocessing (line 2): candidate ghost current locations = a representative
    point on every road segment within Omega_driftDis of Loc_ac."""
    cands = edges[edges.geometry.distance(loc_ac) <= drift]
    pts = cands.geometry.apply(lambda line: line.interpolate(line.project(loc_ac)))
    return list(pts)


def getNavigationRoute(G, src: Point, dest: Point) -> Optional[List[int]]:
    """API call (line 4): shortest-path node route from src to dest."""
    orig = ox.distance.nearest_nodes(G, src.x, src.y)
    dst = ox.distance.nearest_nodes(G, dest.x, dest.y)
    try:
        return ox.routing.shortest_path(G, orig, dst, weight="length")
    except Exception:
        return None


def _passes_criteria(G, victim_route: List[Segment], cand: Segment,
                     ghost: List[Segment], j: int,
                     speed: float, max_dist: float, theta: float) -> bool:
    """Search criteria (line 14) for appending `cand` as the j-th (1-indexed)
    victim segment, matched against ghost segment ghost[j-1]."""
    sg = ghost[j - 1]

    # (1) Segment length match within the speed scale factor.
    if not ((1.0 - speed) * sg.length <= cand.length <= (1.0 + speed) * sg.length):
        return False

    # (3) Maximum spoofed distance between corresponding segment endpoints.
    (gx, gy), (cx, cy) = _xy(G, sg.end), _xy(G, cand.end)
    if math.hypot(gx - cx, gy - cy) > max_dist:
        return False

    # (2) Maneuver instruction match at the junction into this segment (j >= 2).
    if j >= 2:
        prev = victim_route[-1]  # S_{j-1} on the victim side
        v_turn = _signed_turn(prev.end_bearing(G), cand.start_bearing(G))
        g_turn = _signed_turn(ghost[j - 2].end_bearing(G), sg.start_bearing(G))
        if _maneuver_category(v_turn, theta) != _maneuver_category(g_turn, theta):
            return False

    return True


@dataclass
class AttackResult:
    """One output tuple o_i = (Gamma_v, Gamma_g, Loc_gc)."""
    victim_route: List[Segment]   # Gamma_v = (Sv1, ..., Svm)
    ghost_route: List[Segment]    # Gamma_g = (Sg1, ..., Sgm)
    ghost_loc: Point              # Loc_gc


def attack(G, dest: Point, loc_ac: Point, edges: gpd.GeoDataFrame,
           drift: float = MAX_DRIFT, max_dist: float = MAX_DIST,
           speed: float = MAX_SPEED, theta: float = ANGLE_THRESH
           ) -> List[AttackResult]:
    """Algorithm 1: Attack algorithm.

    Returns O = {o1, ..., oK}, each o_i = (Gamma_v, Gamma_g, Loc_gc)_i.
    """
    O: List[AttackResult] = []
    seen = set()  # collapse identical (Loc_gc node, Gamma_g, Gamma_v) tuples

    # Line 2 - preprocessing: N candidate ghost current locations.
    ghost_locs = findGhostLocCand(edges, loc_ac, drift)

    # r_ac: the segment the victim is currently on (Loc_ac in r_ac). Use the run
    # that ends at the first downstream turn point so the search begins near Loc_ac.
    u_ac, v_ac, _ = ox.distance.nearest_edges(G, loc_ac.x, loc_ac.y)
    down = [s for s in _segments_from_node(G, u_ac, theta) if s.nodes[1] == v_ac]
    r_ac = min(down, key=lambda s: s.length) if down else _extend_segment(G, u_ac, v_ac, theta)

    # Line 3 - for each candidate ghost current location.
    for loc_gc in ghost_locs:
        # Line 4 - ghost navigation route Gamma_g, as continuous segments.
        g_path = getNavigationRoute(G, loc_gc, dest)
        ghost = _path_to_segments(G, g_path, theta)
        m = len(ghost)
        if m == 0:
            continue

        # Lines 5-6 - initialize BFS containers. U[0] = {[r_ac]}.
        U: List[List[List[Segment]]] = [[[r_ac]]] + [[] for _ in range(m)]

        # Lines 7-19 - m-depth breadth-first search of victim routes.
        for j in range(1, m + 1):
            if not U[j - 1]:          # lines 8-10: no candidates -> terminate
                break
            for u in U[j - 1]:        # line 11: each candidate victim route so far
                v = u[-1].end         # line 12: endpoint of the route
                for s in _segments_from_node(G, v, theta):   # line 13
                    if s.nodes[1] == u[-1].nodes[-2]:  # no immediate U-turn back
                        continue
                    if _passes_criteria(G, u, s, ghost, j, speed, max_dist, theta):
                        U[j].append(u + [s])   # line 15: append u.append(s) to U_j

        # Lines 20-22 - record a success if a full-depth victim route survived.
        if U[m]:
            g_key = tuple(n for s in ghost for n in s.nodes)
            gc_node = ox.distance.nearest_nodes(G, loc_gc.x, loc_gc.y)
            for u in U[m]:
                victim = u[1:]  # Gamma_v = m matched segments (r_ac lead-in dropped)
                key = (gc_node, g_key, tuple(n for s in victim for n in s.nodes))
                if key in seen:
                    continue
                seen.add(key)
                O.append(AttackResult(victim_route=victim, ghost_route=ghost,
                                      ghost_loc=loc_gc))

    return O  # line 24


# ===========================================================================
# Demo
# ===========================================================================
def _coords(G, route: List[Segment]):
    """Lat/lon-free quick view: node id endpoints and total length of a route."""
    total = sum(s.length for s in route)
    return f"{route[0].start}->{route[-1].end} ({len(route)} segs, {total:.0f} m)"


def _route_nodes(route: List[Segment]) -> List[int]:
    """Flatten a segment list into one node path (consecutive segments share a node)."""
    nodes = list(route[0].nodes)
    for seg in route[1:]:
        nodes.extend(seg.nodes[1:])
    return nodes


def _route_xy(G, node_path: List[int]):
    """Projected (x, y) polyline for a node path, following edge geometry when present."""
    xs, ys = [], []
    for a, b in zip(node_path[:-1], node_path[1:]):
        data = min(G[a][b].values(), key=lambda d: d.get("length", 0.0))
        geom = data.get("geometry")
        pts = list(geom.coords) if geom is not None else [_xy(G, a), _xy(G, b)]
        for x, y in pts[:-1]:   # drop last to avoid duplicating shared nodes
            xs.append(x); ys.append(y)
    xs.append(_xy(G, node_path[-1])[0]); ys.append(_xy(G, node_path[-1])[1])
    return xs, ys


def plot_attack(G, loc_ac: Point, dest: Point, result: AttackResult,
                path: str = "attack_map.png"):
    """Render the legitimate route, the ghost route, and the driven (diverted) victim
    route on the road network and save to `path`."""
    orig_node = ox.distance.nearest_nodes(G, loc_ac.x, loc_ac.y)
    dest_node = ox.distance.nearest_nodes(G, dest.x, dest.y)
    legit = ox.routing.shortest_path(G, orig_node, dest_node, weight="length")

    fig, ax = ox.plot_graph(
        G, show=False, close=False, node_size=0,
        edge_color="#d9d9d9", edge_linewidth=0.7, bgcolor="white",
    )

    def draw(node_path, color, label, ls="-", lw=3.0):
        xs, ys = _route_xy(G, node_path)
        ax.plot(xs, ys, color=color, linewidth=lw, linestyle=ls,
                label=label, zorder=3, solid_capstyle="round")

    draw(legit, "#2ca02c", "Original route (Loc_ac → D)", lw=3.5)
    draw(_route_nodes(result.ghost_route), "#1f77b4",
         "Ghost route (shown to victim)", ls="--", lw=2.2)
    draw(_route_nodes(result.victim_route), "#d62728",
         "Victim route actually driven", lw=3.0)

    def mark(node_or_pt, color, label, marker="o", size=90):
        if isinstance(node_or_pt, Point):
            x, y = node_or_pt.x, node_or_pt.y
        else:
            x, y = _xy(G, node_or_pt)
        ax.scatter([x], [y], c=color, s=size, marker=marker, zorder=4,
                   edgecolors="black", linewidths=0.6, label=label)

    mark(loc_ac, "black", "Loc_ac (actual)", "o")
    mark(result.ghost_loc, "#ff7f0e", "Loc_gc (ghost)", "o")
    mark(dest_node, "#2ca02c", "D (intended dest.)", "*", size=260)
    victim_end = result.victim_route[-1].end
    if victim_end != dest_node:
        mark(victim_end, "#d62728", "Diverted destination", "X", size=140)

    ax.set_title("GPS spoofing: intended vs. diverted route", color="black")
    ax.legend(loc="best", fontsize=8, framealpha=0.9)
    fig.savefig(path, dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return path


def main():
    # A ~1.5 km radius around Purdue's campus (the tiny PURDUE_BOX has no road runs
    # long enough to match multi-segment ghost routes).
    G = ox.project_graph(
        ox.graph_from_point((40.4259, -86.9081), dist=1500, network_type="drive")
    )
    _, edges = ox.graph_to_gdfs(G)

    # Attack inputs in WGS84 -> projected CRS.
    loc_ac = gpd.GeoSeries([Point(-86.9081, 40.4259)], crs="EPSG:4326") \
        .to_crs(edges.crs).iloc[0]
    dest = gpd.GeoSeries([Point(-86.9000, 40.4350)], crs="EPSG:4326") \
        .to_crs(edges.crs).iloc[0]

    results = attack(G, dest, loc_ac, edges)
    dest_node = ox.distance.nearest_nodes(G, dest.x, dest.y)

    print(f"Loc_ac = ({loc_ac.x:.1f}, {loc_ac.y:.1f})  dest node {dest_node}  "
          f"(projected, {edges.crs})")
    print(f"Found {len(results)} attack option(s):")
    for i, o in enumerate(results):
        v_end = o.victim_route[-1].end
        diverted = " [DIVERTED]" if v_end != dest_node else ""
        print(f"  o{i}: Loc_gc=({o.ghost_loc.x:.1f},{o.ghost_loc.y:.1f})  "
              f"Gamma_g={_coords(G, o.ghost_route)}  "
              f"Gamma_v={_coords(G, o.victim_route)}{diverted}")

    # Plot the first diverted option (fall back to the first result otherwise).
    to_plot = next((o for o in results if o.victim_route[-1].end != dest_node), None)
    if to_plot is None and results:
        to_plot = results[0]
    if to_plot is not None:
        out = plot_attack(G, loc_ac, dest, to_plot)
        print(f"Saved map to {out}")
    else:
        print("No attack options found; nothing to plot.")


if __name__ == "__main__":
    main()
