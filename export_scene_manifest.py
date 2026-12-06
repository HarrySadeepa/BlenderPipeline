"""
AI Scene Manifest Inspector (`export_scene_manifest.py`).

Scans all collections and mesh objects in the active Blender scene and writes
`scene_manifest.json` next to this script (or to `--output`).

Usage:
    blender -b my_map.blend --python export_scene_manifest.py
"""
import argparse
import json
import os
import sys
import bpy
from mathutils import Vector

PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_MANIFEST_PATH = os.path.join(PIPELINE_DIR, "scene_manifest.json")
CONFIG_PATH = os.path.join(PIPELINE_DIR, "pipeline_config.json")


def _to_json_safe(value):
    """Convert Blender IDProperty values into JSON-serializable Python types."""
    if isinstance(value, (bool, int, float, str)) or value is None:
        return value
    if hasattr(value, "to_list"):
        return [_to_json_safe(v) for v in value.to_list()]
    if hasattr(value, "to_dict"):
        return {str(k): _to_json_safe(v) for k, v in value.to_dict().items()}
    if isinstance(value, (list, tuple)):
        return [_to_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _to_json_safe(v) for k, v in value.items()}
    return str(value)


def _extract_custom_properties(obj):
    props = {}
    for key in obj.keys():
        if key.startswith("_") or key in ("cycles", "cycles_visibility"):
            continue
        props[key] = _to_json_safe(obj[key])
    return props


def _world_bbox(obj):
    mat = obj.matrix_world
    corners = [mat @ Vector(corner) for corner in obj.bound_box]
    xs = [c.x for c in corners]
    ys = [c.y for c in corners]
    zs = [c.z for c in corners]
    bmin = [round(min(xs), 4), round(min(ys), 4), round(min(zs), 4)]
    bmax = [round(max(xs), 4), round(max(ys), 4), round(max(zs), 4)]
    dims = [
        round(bmax[0] - bmin[0], 4),
        round(bmax[1] - bmin[1], 4),
        round(bmax[2] - bmin[2], 4),
    ]
    return {"min": bmin, "max": bmax, "dimensions": dims}


def _scan_collections(root_col, locked_set):
    collections_data = []

    def walk(col, parent_name):
        collections_data.append({
            "name": col.name,
            "parent": parent_name,
            "children": [c.name for c in col.children],
            "mesh_objects": [o.name for o in col.objects if o.type == "MESH"],
            "locked": col.name in locked_set,
        })
        for child in col.children:
            walk(child, col.name)

    for top_col in root_col.children:
        walk(top_col, root_col.name)
    return collections_data


def build_manifest():
    locked_set = set()
    chunk_size = 250.0
    if os.path.isfile(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
            locked_set = set(cfg.get("locked_collections", []))
            chunk_size = float(cfg.get("chunk_size", 250.0))

    scene = bpy.context.scene
    bpy.context.view_layer.update()

    collections_data = _scan_collections(scene.collection, locked_set)

    mesh_objects = []
    for obj in sorted(scene.objects, key=lambda o: o.name):
        if obj.type != "MESH":
            continue
        loc = obj.matrix_world.to_translation()
        materials = [slot.material.name for slot in obj.material_slots if slot.material is not None]
        mesh_objects.append({
            "name": obj.name,
            "collections": [c.name for c in obj.users_collection],
            "world_location": {
                "x": round(loc.x, 4),
                "y": round(loc.y, 4),
                "z": round(loc.z, 4),
            },
            "world_bounding_box": _world_bbox(obj),
            "materials": materials,
            "custom_properties": _extract_custom_properties(obj),
        })

    return {
        "blend_file": bpy.data.filepath or "<unsaved>",
        "scene_name": scene.name,
        "chunk_size": chunk_size,
        "collection_count": len(collections_data),
        "mesh_object_count": len(mesh_objects),
        "collections": collections_data,
        "objects": mesh_objects,
    }


def export_manifest(output_path=None):
    target = output_path or DEFAULT_MANIFEST_PATH
    os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    manifest = build_manifest()
    with open(target, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    print(
        f"[SceneManifest] Exported {manifest['mesh_object_count']} mesh objects across "
        f"{manifest['collection_count']} collections -> {target}"
    )
    return target


def _parse_args():
    argv = sys.argv
    script_args = argv[argv.index("--") + 1:] if "--" in argv else []
    parser = argparse.ArgumentParser(description="Export Blender scene_manifest.json")
    parser.add_argument("--output", type=str, default=DEFAULT_MANIFEST_PATH, help="Output JSON path")
    return parser.parse_args(script_args)


if __name__ == "__main__":
    args = _parse_args()
    export_manifest(args.output)
