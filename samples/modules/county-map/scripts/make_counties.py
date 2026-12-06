"""Write src/county/counties.json from the vendored us-atlas topology.

The Lambda needs, per county, only: its FIPS code, name, state, and a position on the map (the centroid in
the Albers viewport) so the synthetic data can have regional structure. No data comes from anywhere else.
Run it after replacing app-src/vendor/counties-albers-10m.json:  python scripts/make_counties.py
Standard library only.
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
TOPOLOGY = HERE / "app-src" / "vendor" / "counties-albers-10m.json"
OUT = HERE / "src" / "county" / "counties.json"


def decode_arcs(topo):
    """Absolute (x, y) points for every arc (TopoJSON delta encoding, then the quantization transform)."""
    sx, sy = topo["transform"]["scale"]
    tx, ty = topo["transform"]["translate"]
    arcs = []
    for arc in topo["arcs"]:
        x = y = 0
        pts = []
        for dx, dy in arc:
            x += dx
            y += dy
            pts.append((x * sx + tx, y * sy + ty))
        arcs.append(pts)
    return arcs


def ring_points(arcs, ring):
    pts = []
    for index in ring:
        seg = arcs[index] if index >= 0 else arcs[~index][::-1]
        pts.extend(seg if not pts else seg[1:])
    return pts


def ring_area_centroid(pts):
    """Signed area and centroid of a closed ring (shoelace)."""
    a = cx = cy = 0.0
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        cross = x0 * y1 - x1 * y0
        a += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    if a == 0:
        return 0.0, pts[0][0], pts[0][1]
    return a / 2, cx / (6 * (a / 2)), cy / (6 * (a / 2))


def geometry_area_centroid(arcs, geom):
    polys = geom["arcs"] if geom["type"] == "MultiPolygon" else [geom["arcs"]]
    total = sx = sy = 0.0
    for poly in polys:
        for k, ring in enumerate(poly):
            a, cx, cy = ring_area_centroid(ring_points(arcs, ring))
            a = abs(a) * (1 if k == 0 else -1)          # holes subtract
            total += a
            sx += a * cx
            sy += a * cy
    return (total, sx / total, sy / total) if total else (0.0, 0.0, 0.0)


def main():
    topo = json.loads(TOPOLOGY.read_text(encoding="utf-8"))
    arcs = decode_arcs(topo)
    states = {g["id"]: g["properties"]["name"] for g in topo["objects"]["states"]["geometries"]}
    rows = []
    for g in topo["objects"]["counties"]["geometries"]:
        area, cx, cy = geometry_area_centroid(arcs, g)
        rows.append([g["id"], g["properties"]["name"], g["id"][:2], round(cx, 1), round(cy, 1), round(area, 1)])
    rows.sort(key=lambda r: r[0])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    doc = {"note": "Derived from the vendored us-atlas topology (US Census Bureau cartographic boundaries, 2017). "
                   "columns: fips, name, state, x, y, area (Albers viewport units).",
           "states": dict(sorted(states.items())), "columns": ["fips", "name", "state", "x", "y", "area"], "rows": rows}
    OUT.write_text(json.dumps(doc, separators=(",", ":"), ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{len(rows)} counties, {len(states)} states -> {OUT.relative_to(HERE)} ({OUT.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
