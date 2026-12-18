"""Memotong (clip) poligon grid gambut agar rapi mengikuti batas administrasi Kabupaten Pulang Pisau."""
import json
import shutil
from pathlib import Path
from shapely.geometry import shape, mapping
from shapely.ops import unary_union

DATA_DIR = Path(__file__).resolve().parent.parent / "DATA"
GRID_PATH = DATA_DIR / "Grid_Gambut_Pulang_Pisau.geojson"
GRID_BAK_PATH = DATA_DIR / "Grid_Gambut_Pulang_Pisau.geojson.bak"
BOUNDARY_PATH = DATA_DIR / "Pulang_Pisau_Boundary.geojson"


def clip_grid_to_boundary(
    grid_path: Path = GRID_PATH,
    boundary_path: Path = BOUNDARY_PATH,
    backup_path: Path = GRID_BAK_PATH,
) -> dict:
    # Gunakan file .bak sebagai sumber asli agar skrip bersifat idempoten
    if not backup_path.exists():
        shutil.copy2(grid_path, backup_path)
        print(f"Cadangan dibuat: {backup_path}")

    with open(backup_path, "r", encoding="utf-8") as f:
        grid_fc = json.load(f)
    with open(boundary_path, "r", encoding="utf-8") as f:
        boundary_fc = json.load(f)

    boundary_geom = unary_union(
        [shape(feat["geometry"]).buffer(0) for feat in boundary_fc.get("features", [])]
    ).buffer(0)

    clipped_features = []
    clipped_count = 0
    dropped_count = 0

    for feat in grid_fc.get("features", []):
        geom = shape(feat["geometry"]).buffer(0)
        inter = geom.intersection(boundary_geom)

        if inter.is_empty or inter.area <= 1e-10:
            dropped_count += 1
            continue

        # Buang fragmen titik/garis dari poligon jika ada GeometryCollection
        if inter.geom_type == "GeometryCollection":
            polys = [g for g in inter.geoms if g.geom_type in ("Polygon", "MultiPolygon") and g.area > 1e-10]
            if not polys:
                dropped_count += 1
                continue
            inter = unary_union(polys)

        if abs(inter.area - geom.area) / max(geom.area, 1e-12) > 1e-4:
            clipped_count += 1

        props = dict(feat.get("properties", {}))
        rep = inter.representative_point()
        props.setdefault("longitude", round(geom.centroid.x, 6))
        props.setdefault("latitude", round(geom.centroid.y, 6))
        props["clipped_lon"] = round(rep.x, 6)
        props["clipped_lat"] = round(rep.y, 6)

        clipped_features.append({
            "type": "Feature",
            "properties": props,
            "geometry": mapping(inter),
        })

    out_fc = {"type": "FeatureCollection", "features": clipped_features}
    with open(grid_path, "w", encoding="utf-8") as f:
        json.dump(out_fc, f, ensure_ascii=False)

    summary = {
        "original_count": len(grid_fc.get("features", [])),
        "kept_count": len(clipped_features),
        "clipped_count": clipped_count,
        "dropped_outside_count": dropped_count,
    }
    print("Ringkasan Clipping Grid:", summary)
    return summary


if __name__ == "__main__":
    clip_grid_to_boundary()
