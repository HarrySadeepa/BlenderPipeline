"""
Headless Chunk Exporter (`headless_export.py`).

Exports every `Chunk_X_Y` and `Hero_*` collection to Unity-safe FBX files under
`<unity_project_root>/<unity_export_subpath>/FBX/` and updates `scene_manifest.json`.

Usage:
    blender -b my_map.blend --python headless_export.py
    blender -b --python headless_export.py -- --blend-file my_map.blend --only-chunks Chunk_0_0,Hero_Assets
"""
import argparse
import json
import os
import shutil
import sys
import bpy
import addon_utils

PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
if PIPELINE_DIR not in sys.path:
    sys.path.insert(0, PIPELINE_DIR)

import export_scene_manifest
import map_utils

# Ensure FBX exporter addon is enabled in headless mode
addon_utils.enable("io_scene_fbx", default_set=False, persistent=False)

# Guard against third-party user addons failing on headless shutdown
for _mod_name, _mod in list(sys.modules.items()):
    if "Sollumz" in _mod_name and hasattr(_mod, "unregister"):
        setattr(_mod, "unregister", lambda: None)


def parse_cli_args():
    argv = sys.argv
    script_args = argv[argv.index("--") + 1:] if "--" in argv else []
    parser = argparse.ArgumentParser(description="Headless Chunk & Hero FBX Exporter")
    parser.add_argument("--blend-file", type=str, default=None, help="Path to .blend file to open and export")
    parser.add_argument(
        "--only-chunks",
        type=str,
        default=None,
        help="Comma-separated list of Chunk_X_Y / Hero_* collection names to export",
    )
    parser.add_argument("--unity-project", type=str, default=None, help="Override unity_project_root")
    return parser.parse_args(script_args)


def is_exportable_collection(name):
    return name.startswith("Chunk_") or name.startswith("Hero_")


def _resolve_image_source(img):
    if img is None:
        return ""
    if img.filepath:
        abs_path = bpy.path.abspath(img.filepath, library=img.library)
        if os.path.isfile(abs_path):
            return abs_path
    return ""


def sync_textures_to_unity(unity_root, export_subpath, locked_collections):
    """
    Copy all external image textures referenced by exportable meshes into
    `<unity_root>/<export_subpath>/Textures/` so Unity never loses external files.
    """
    textures_dir = os.path.normpath(os.path.join(unity_root, export_subpath, "Textures"))
    os.makedirs(textures_dir, exist_ok=True)

    seen_images = set()
    copied = 0
    for col in bpy.data.collections:
        if not is_exportable_collection(col.name) or col.name in locked_collections:
            continue
        for obj in col.all_objects:
            if obj.type != "MESH":
                continue
            for slot in obj.material_slots:
                mat = slot.material
                if mat is None or not mat.use_nodes or mat.node_tree is None:
                    continue
                for node in mat.node_tree.nodes:
                    if node.bl_idname != "ShaderNodeTexImage" or node.image is None:
                        continue
                    img = node.image
                    if img.name in seen_images:
                        continue
                    seen_images.add(img.name)

                    src_path = _resolve_image_source(img)
                    if src_path:
                        dst_name = os.path.basename(src_path)
                        dst_path = os.path.join(textures_dir, dst_name)
                        if os.path.abspath(src_path) != os.path.abspath(dst_path):
                            needs_copy = (
                                not os.path.isfile(dst_path)
                                or os.path.getsize(src_path) != os.path.getsize(dst_path)
                                or os.path.getmtime(src_path) > os.path.getmtime(dst_path)
                            )
                            if needs_copy:
                                shutil.copy2(src_path, dst_path)
                                copied += 1
                    elif img.packed_file is not None:
                        dst_name = os.path.basename(img.filepath or f"{img.name}.png")
                        dst_path = os.path.join(textures_dir, dst_name)
                        with open(dst_path, "wb") as f:
                            f.write(img.packed_file.data)
                        copied += 1

    print(f"[HeadlessExport] Synced {copied} new/updated texture(s) -> {textures_dir} ({len(seen_images)} total referenced)")
    return textures_dir


def export_splatmap_material_config(unity_root, export_subpath):
    """
    Export Mat_Island_Splatmap_PBR layer textures and tiling scales to
    `<unity_root>/<export_subpath>/Data/splatmap_material.json` for Unity URP rebuild.
    """
    mat = bpy.data.materials.get("Mat_Island_Splatmap_PBR")
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return None

    nt = mat.node_tree
    tex_rel_prefix = f"{export_subpath.rstrip('/')}/Textures"

    def tex_asset_path(node_name):
        node = nt.nodes.get(node_name)
        if node is None or getattr(node, "image", None) is None:
            return ""
        src = _resolve_image_source(node.image)
        fname = os.path.basename(src) if src else os.path.basename(node.image.filepath or f"{node.image.name}.png")
        return f"{tex_rel_prefix}/{fname}"

    def mapping_scale(mapping_node_name, default_scale):
        node = nt.nodes.get(mapping_node_name)
        if node is None or "Scale" not in node.inputs:
            return list(default_scale)
        sv = node.inputs["Scale"].default_value
        return [round(float(sv[0]), 4), round(float(sv[1]), 4)]

    ramp = nt.nodes.get("Color Ramp")
    slope_min = 0.72
    slope_max = 0.86
    if ramp is not None and len(ramp.color_ramp.elements) >= 2:
        slope_min = round(float(ramp.color_ramp.elements[0].position), 4)
        slope_max = round(float(ramp.color_ramp.elements[1].position), 4)

    payload = {
        "materialName": "Mat_Island_Splatmap_PBR",
        "splatmap": tex_asset_path("Splatmap_Control"),
        "slopeMin": slope_min,
        "slopeMax": slope_max,
        "grass": {
            "albedo": tex_asset_path("Grass_Albedo"),
            "roughness": tex_asset_path("Grass_Roughness"),
            "normal": tex_asset_path("Grass_Normal"),
            "scale": mapping_scale("Mapping", (50.0, 50.0)),
        },
        "sand": {
            "albedo": tex_asset_path("Sand_Albedo"),
            "roughness": tex_asset_path("Sand_Roughness"),
            "normal": tex_asset_path("Sand_Normal"),
            "scale": mapping_scale("Mapping.001", (200.0, 200.0)),
        },
        "rock": {
            "albedo": tex_asset_path("Rock_Albedo"),
            "roughness": tex_asset_path("Rock_Roughness"),
            "normal": tex_asset_path("Rock_Normal"),
            "scale": mapping_scale("Mapping.002", (10.0, 10.0)),
        },
        "dirt": {
            "albedo": tex_asset_path("Dirt_Albedo"),
            "roughness": tex_asset_path("Dirt_Roughness"),
            "normal": tex_asset_path("Dirt_Normal"),
            "scale": mapping_scale("Mapping.003", (100.0, 100.0)),
        },
    }

    data_dir = os.path.normpath(os.path.join(unity_root, export_subpath, "Data"))
    os.makedirs(data_dir, exist_ok=True)
    out_path = os.path.join(data_dir, "splatmap_material.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    print(f"[HeadlessExport] Wrote splatmap material config -> {out_path}")
    return out_path


def realize_collection_instances(locked_collections):
    """
    Realize EMPTY collection instances (e.g. linked .blend cities/harbors) in memory
    before chunking and FBX export, preserving their original collection membership.
    """
    total_realized = 0
    for _pass in range(5):
        instances = [
            obj for obj in list(bpy.context.scene.objects)
            if obj.type == "EMPTY"
            and obj.instance_type == "COLLECTION"
            and obj.instance_collection is not None
            and not any(c.name in locked_collections for c in obj.users_collection)
        ]
        if not instances:
            break

        for inst in instances:
            target_cols = list(inst.users_collection)
            inst_name = inst.name
            inst_col_name = inst.instance_collection.name
            for o in bpy.context.selected_objects:
                o.select_set(False)

            inst.hide_set(False)
            inst.hide_select = False
            inst.select_set(True)
            bpy.context.view_layer.objects.active = inst

            before_names = {o.name for o in bpy.data.objects}
            bpy.ops.object.duplicates_make_real(use_base_parent=False, use_hierarchy=True)
            new_objs = [o for o in bpy.data.objects if o.name not in before_names]

            for new_obj in new_objs:
                for col in target_cols:
                    if new_obj.name not in col.objects:
                        col.objects.link(new_obj)
                for existing_col in list(new_obj.users_collection):
                    if existing_col not in target_cols:
                        existing_col.objects.unlink(new_obj)

            print(
                f"[HeadlessExport] Realized collection instance '{inst_name}' "
                f"({inst_col_name}) -> {len(new_objs)} object(s) "
                f"in {[c.name for c in target_cols]}"
            )
            bpy.data.objects.remove(inst, do_unlink=True)
            total_realized += len(new_objs)

    return total_realized


def apply_collection_prefixes(collection_prefixes, locked_collections):
    """Prefix mesh object names based on their collection before FBX export and manifest generation."""
    if not collection_prefixes:
        return 0

    renamed_count = 0
    for col_name, prefix in collection_prefixes.items():
        if col_name in locked_collections:
            continue
        col = bpy.data.collections.get(col_name)
        if col is None:
            continue
        for obj in col.all_objects:
            if obj.type != "MESH":
                continue
            if obj.name.lower().startswith(("prop_static_", "prop_dyn", "prop_")):
                continue
            if not obj.name.startswith(prefix):
                old_name = obj.name
                obj.name = f"{prefix}{old_name}"
                print(f"[HeadlessExport] Prefixed '{old_name}' -> '{obj.name}' (collection '{col_name}')")
                renamed_count += 1
    return renamed_count


def export_collection_fbx(col, fbx_path):
    for obj in bpy.context.selected_objects:
        obj.select_set(False)

    export_objs = [o for o in col.all_objects if o.type in ("MESH", "EMPTY")]
    mesh_objs = [o for o in export_objs if o.type == "MESH"]
    if not mesh_objs:
        print(f"[HeadlessExport] Skipping '{col.name}': no mesh objects.")
        return False

    for obj in export_objs:
        obj.hide_set(False)
        obj.hide_select = False
        obj.select_set(True)

    bpy.context.view_layer.objects.active = export_objs[0]

    bpy.ops.export_scene.fbx(
        filepath=fbx_path,
        use_selection=True,
        axis_forward="-Z",
        axis_up="Y",
        apply_scale_options="FBX_SCALE_ALL",
        bake_space_transform=True,
        object_types={"MESH", "EMPTY"},
        use_mesh_modifiers=True,
        mesh_smooth_type="OFF",
        path_mode="AUTO",
    )

    for obj in export_objs:
        obj.select_set(False)
    return True


def main():
    args = parse_cli_args()
    config_path = os.path.join(PIPELINE_DIR, "pipeline_config.json")
    if not os.path.isfile(config_path):
        raise FileNotFoundError(f"Missing pipeline_config.json at {config_path}")

    with open(config_path, "r", encoding="utf-8") as f:
        config = json.load(f)

    if args.blend_file:
        blend_path = os.path.abspath(args.blend_file)
        if not os.path.isfile(blend_path):
            raise FileNotFoundError(f"Blend file not found: {blend_path}")
        print(f"[HeadlessExport] Opening blend file: {blend_path}")
        bpy.ops.wm.open_mainfile(filepath=blend_path)

    unity_root = os.path.normpath(args.unity_project if args.unity_project else config["unity_project_root"])
    export_subpath = config.get("unity_export_subpath", "Assets/GeneratedWorld")
    chunk_size = float(config.get("chunk_size", 250.0))
    locked_collections = set(config.get("locked_collections", []))
    collection_prefixes = config.get("collection_prefixes", {})

    only_chunks = None
    if args.only_chunks:
        only_chunks = {c.strip() for c in args.only_chunks.split(",") if c.strip()}

    fbx_dir = os.path.normpath(os.path.join(unity_root, export_subpath, "FBX"))
    os.makedirs(fbx_dir, exist_ok=True)

    print("=================================================================")
    print(f"[HeadlessExport] Unity Root : {unity_root}")
    print(f"[HeadlessExport] FBX Output : {fbx_dir}")
    print("=================================================================")

    realize_collection_instances(locked_collections)
    apply_collection_prefixes(collection_prefixes, locked_collections)
    assigned_chunks = map_utils.auto_assign_to_chunks(chunk_size=chunk_size, locked_collections=locked_collections)
    if assigned_chunks:
        print(f"[HeadlessExport] Auto-assigned objects to {len(assigned_chunks)} chunk(s): {list(assigned_chunks.keys())}")

    exported = []
    for col in sorted(bpy.data.collections, key=lambda c: c.name):
        if not is_exportable_collection(col.name):
            continue
        if col.name in locked_collections:
            print(f"[HeadlessExport] Skipping locked collection: {col.name}")
            continue
        if only_chunks is not None and col.name not in only_chunks:
            continue

        fbx_path = os.path.join(fbx_dir, f"{col.name}.fbx")
        print(f"[HeadlessExport] Exporting '{col.name}' -> {fbx_path}")
        if export_collection_fbx(col, fbx_path):
            exported.append(fbx_path)

    sync_textures_to_unity(unity_root, export_subpath, locked_collections)
    export_splatmap_material_config(unity_root, export_subpath)

    export_scene_manifest.export_manifest()
    print(f"[HeadlessExport] Completed ({len(exported)} FBX chunks exported).")


if __name__ == "__main__":
    main()
