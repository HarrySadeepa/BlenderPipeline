import os
import sys
import json
import argparse
import bpy
import addon_utils

# Ensure FBX exporter addon is enabled (even under --factory-startup)
addon_utils.enable("io_scene_fbx", default_set=False, persistent=False)

# Guard against third-party user addons (e.g. Sollumz) failing on headless shutdown
for mod_name, mod in list(sys.modules.items()):
    if "Sollumz" in mod_name and hasattr(mod, "unregister"):
        setattr(mod, "unregister", lambda: None)

# Ensure the directory containing this script is on sys.path so island_generator can be imported
PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
if PIPELINE_DIR not in sys.path:
    sys.path.insert(0, PIPELINE_DIR)

import island_generator


def parse_cli_args():
    argv = sys.argv
    if "--" in argv:
        script_args = argv[argv.index("--") + 1:]
    else:
        # Also allow flags if passed after script path
        script_args = []
        idx = 0
        while idx < len(argv):
            if argv[idx] in ("--unity-project", "--seed", "--only-collections"):
                script_args.extend(argv[idx:idx + 2])
                idx += 2
            else:
                idx += 1

    parser = argparse.ArgumentParser(description="Headless Blender-to-Unity Open-World Island Builder")
    parser.add_argument("--unity-project", type=str, default=None, help="Override unity_project_root path")
    parser.add_argument("--seed", type=int, default=None, help="Override procedural generation seed")
    parser.add_argument(
        "--only-collections",
        type=str,
        default=None,
        help="Comma-separated list of collection names to rebuild/export",
    )
    return parser.parse_args(script_args)


def blender_to_unity_vec3(pt):
    """
    Converts Blender right-handed Z-up (X, Y, Z) to Unity left-handed Y-up (X, Z, Y).
    Returns a dict compatible with UnityEngine.Vector3 and JsonUtility.
    """
    bx, by, bz = float(pt[0]), float(pt[1]), float(pt[2])
    return {
        "x": round(bx, 3),
        "y": round(bz, 3),
        "z": round(by, 3),
    }


def export_collection_to_fbx(col, fbx_filepath):
    # Deselect all objects first
    for obj in bpy.context.selected_objects:
        obj.select_set(False)

    mesh_objs = [obj for obj in col.all_objects if obj.type == 'MESH']
    if not mesh_objs:
        print(f"[HeadlessBuild] Warning: Collection '{col.name}' has no mesh objects to export.")
        return False

    for obj in mesh_objs:
        obj.hide_set(False)
        obj.hide_select = False
        obj.select_set(True)

    bpy.context.view_layer.objects.active = mesh_objs[0]

    bpy.ops.export_scene.fbx(
        filepath=fbx_filepath,
        use_selection=True,
        axis_forward='-Z',
        axis_up='Y',
        apply_scale_options='FBX_SCALE_ALL',
        bake_space_transform=True,
        object_types={'MESH'},
        use_mesh_modifiers=True,
        mesh_smooth_type='OFF',
        path_mode='AUTO',
    )

    for obj in mesh_objs:
        obj.select_set(False)

    return True


def main():
    args = parse_cli_args()
    config_path = os.path.join(PIPELINE_DIR, "pipeline_config.json")
    if not os.path.isfile(config_path):
        raise FileNotFoundError(f"Missing pipeline configuration file: {config_path}")

    with open(config_path, "r", encoding="utf-8") as f:
        config = json.load(f)

    unity_root = os.path.normpath(args.unity_project if args.unity_project else config["unity_project_root"])
    export_subpath = config.get("unity_export_subpath", "Assets/GeneratedWorld")
    world_params = dict(config.get("world_params", {}))
    if args.seed is not None:
        world_params["seed"] = args.seed

    locked_collections = list(config.get("locked_collections", []))
    only_collections = None
    if args.only_collections:
        only_collections = [c.strip() for c in args.only_collections.split(",") if c.strip()]

    fbx_dir = os.path.normpath(os.path.join(unity_root, export_subpath, "FBX"))
    data_dir = os.path.normpath(os.path.join(unity_root, export_subpath, "Data"))
    os.makedirs(fbx_dir, exist_ok=True)
    os.makedirs(data_dir, exist_ok=True)

    print("=================================================================")
    print("[HeadlessBuild] Starting Procedural Island Generation")
    print(f"[HeadlessBuild] Pipeline Dir : {PIPELINE_DIR}")
    print(f"[HeadlessBuild] Unity Root   : {unity_root}")
    print(f"[HeadlessBuild] FBX Output   : {fbx_dir}")
    print(f"[HeadlessBuild] Data Output  : {data_dir}")
    print(f"[HeadlessBuild] World Params : {world_params}")
    print("=================================================================")

    # 1. Run island_generator
    splines = island_generator.generate_island(
        world_params=world_params,
        locked_collections=locked_collections,
        only_collections=only_collections,
    )

    # 2. Export each collection in bpy.context.scene.collection.children to FBX
    exported_files = []
    for col in bpy.context.scene.collection.children:
        if col.name in locked_collections:
            print(f"[HeadlessBuild] Skipping locked collection FBX export: {col.name}")
            continue
        if only_collections and col.name not in only_collections:
            print(f"[HeadlessBuild] Skipping non-selected collection FBX export: {col.name}")
            continue

        chunk_name = f"IslandChunk_{col.name}.fbx"
        fbx_path = os.path.join(fbx_dir, chunk_name)
        print(f"[HeadlessBuild] Exporting collection '{col.name}' -> {fbx_path}")
        if export_collection_to_fbx(col, fbx_path):
            exported_files.append(fbx_path)

    # 3. Convert 3D road splines and coastal intersections from Blender (X, Y, Z) to Unity (X, Z, Y)
    road_network_payload = {
        "coordinateSystem": "Unity_LeftHanded_YUp_XZY",
        "seed": int(world_params.get("seed", 108)),
        "mapSize": float(world_params.get("map_size", 2000.0)),
        "roadWidth": float(world_params.get("road_width", 12.0)),
        "mountainHighway": [blender_to_unity_vec3(p) for p in splines["mountainHighway"]],
        "coastalRingRoad": [blender_to_unity_vec3(p) for p in splines["coastalRingRoad"]],
        "tunnelWestApproach": [blender_to_unity_vec3(p) for p in splines["tunnelWestApproach"]],
        "tunnelEastApproach": [blender_to_unity_vec3(p) for p in splines["tunnelEastApproach"]],
        "tunnelBore": [
            blender_to_unity_vec3([-180.0, 375.0, 52.0]),
            blender_to_unity_vec3([0.0, 375.0, 52.0]),
            blender_to_unity_vec3([180.0, 375.0, 52.0]),
        ],
        "coastalIntersections": [
            {
                "id": node["id"],
                "position": blender_to_unity_vec3(node["position"]),
            }
            for node in splines["coastalIntersections"]
        ],
        "extraRoads": [
            {
                "name": r["name"],
                "points": [blender_to_unity_vec3(p) for p in r["points"]],
            }
            for r in splines.get("extraRoads", [])
        ],
    }

    json_path = os.path.join(data_dir, "road_network.json")
    with open(json_path, "w", encoding="utf-8") as jf:
        json.dump(road_network_payload, jf, indent=2)
    print(f"[HeadlessBuild] Wrote converted road network JSON -> {json_path}")

    # 4. Save backup .blend file
    blend_backup_path = os.path.join(PIPELINE_DIR, "latest_island_build.blend")
    bpy.ops.wm.save_as_mainfile(filepath=blend_backup_path)
    print(f"[HeadlessBuild] Saved backup .blend file -> {blend_backup_path}")
    print(f"[HeadlessBuild] Completed successfully ({len(exported_files)} FBX chunks exported).")


if __name__ == "__main__":
    main()
