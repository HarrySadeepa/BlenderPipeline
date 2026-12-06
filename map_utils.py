"""
Seam-Free Modeling & Chunking Utilities (`map_utils.py`).

Provides reusable bpy/bmesh helpers for manual + semi-AI Blender world building:
- `auto_assign_to_chunks(chunk_size=250.0, source_collection=None, locked_collections=None)`
- `setup_reference_plane(image_path, width_meters)`
"""
import json
import math
import os
import bpy
import bmesh
from mathutils import Vector

PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(PIPELINE_DIR, "pipeline_config.json")


def _world_xy_center(obj):
    if obj.type == "MESH" and obj.data and len(obj.bound_box) == 8:
        mat = obj.matrix_world
        corners = [mat @ Vector(c) for c in obj.bound_box]
        cx = 0.5 * (min(c.x for c in corners) + max(c.x for c in corners))
        cy = 0.5 * (min(c.y for c in corners) + max(c.y for c in corners))
        return cx, cy
    loc = obj.matrix_world.to_translation()
    return loc.x, loc.y


def _load_pipeline_config():
    if os.path.isfile(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def _gather_unlocked_objects(col, locked):
    """Recursively collect MESH and EMPTY objects under `col`, skipping any locked sub-collections."""
    if col is None or col.name in locked:
        return []
    objs = [o for o in col.objects if o.type in ("MESH", "EMPTY")]
    for child in col.children:
        objs.extend(_gather_unlocked_objects(child, locked))
    return objs


def auto_assign_to_chunks(chunk_size=None, source_collection=None, locked_collections=None):
    """
    Recursively scan `chunk_parent_collections` (from pipeline_config.json, defaulting to
    ["Towns", "Unsorted_Props"]) or a specific `source_collection`, evaluate assembly roots
    only (`obj.parent is None` or parent outside the scanned set), and link each root plus
    all of its `children_recursive` into `Chunk_X_Y` based on the root's world (X, Y) origin.

    Preserves multi-collection organization for nested town collections (e.g. `Towns/City`),
    only unlinking from `Unsorted_Props` or stale `Chunk_*` collections.
    """
    cfg = _load_pipeline_config()
    if chunk_size is None:
        chunk_size = float(cfg.get("chunk_size", 250.0))
    else:
        chunk_size = float(chunk_size)

    locked = set(locked_collections if locked_collections is not None else cfg.get("locked_collections", []))
    parent_names = cfg.get("chunk_parent_collections", ["Towns", "Unsorted_Props"])
    scene_root = bpy.context.scene.collection

    candidates = []
    if isinstance(source_collection, str):
        source_col = bpy.data.collections.get(source_collection)
        if source_col is None:
            raise ValueError(f"Collection '{source_collection}' not found.")
        candidates.extend(_gather_unlocked_objects(source_col, locked))
    elif source_collection is not None:
        candidates.extend(_gather_unlocked_objects(source_collection, locked))
    else:
        for parent_name in parent_names:
            parent_col = bpy.data.collections.get(parent_name)
            if parent_col is not None:
                candidates.extend(_gather_unlocked_objects(parent_col, locked))

    candidate_set = set(candidates)
    unsorted_col = bpy.data.collections.get("Unsorted_Props")

    # Filter to assembly roots only so parent-child hierarchies stay together in one chunk.
    roots = []
    seen_roots = set()
    for obj in candidates:
        if obj.name in seen_roots:
            continue
        if obj.parent is None or obj.parent not in candidate_set:
            seen_roots.add(obj.name)
            roots.append(obj)

    assigned = {}
    for root in roots:
        family = [root] + list(root.children_recursive)
        if any(any(c.name in locked for c in member.users_collection) for member in family):
            continue

        root_pos = root.matrix_world.translation
        gx = math.floor(root_pos.x / chunk_size)
        gy = math.floor(root_pos.y / chunk_size)
        chunk_name = f"Chunk_{gx}_{gy}"

        chunk_col = bpy.data.collections.get(chunk_name)
        if chunk_col is None:
            chunk_col = bpy.data.collections.new(chunk_name)
            scene_root.children.link(chunk_col)
        elif chunk_col.name not in scene_root.children:
            scene_root.children.link(chunk_col)

        for member in family:
            # Unlink from stale Chunk_* collections and Unsorted_Props, but keep Towns/* and Hero_* links.
            for existing_col in list(member.users_collection):
                if existing_col == chunk_col:
                    continue
                if existing_col == unsorted_col or existing_col.name.startswith("Chunk_"):
                    existing_col.objects.unlink(member)

            if member.name not in chunk_col.objects:
                chunk_col.objects.link(member)

        assigned.setdefault(chunk_name, []).append(root.name)

    return assigned


def setup_reference_plane(image_path, width_meters, name="Reference_Layout_Plane", z=-0.1):
    """
    Import a 2D top-down layout image onto a flat plane at Z = -0.1 scaled to real-world meters.
    """
    abs_path = os.path.abspath(image_path)
    if not os.path.isfile(abs_path):
        raise FileNotFoundError(f"Reference image not found: {abs_path}")

    img = bpy.data.images.load(abs_path, check_existing=True)
    img_w, img_h = img.size[0], img.size[1]
    aspect = (img_h / float(img_w)) if img_w > 0 and img_h > 0 else 1.0
    height_meters = float(width_meters) * aspect
    hw = float(width_meters) * 0.5
    hh = height_meters * 0.5

    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    bm = bmesh.new()
    v0 = bm.verts.new((-hw, -hh, float(z)))
    v1 = bm.verts.new((hw, -hh, float(z)))
    v2 = bm.verts.new((hw, hh, float(z)))
    v3 = bm.verts.new((-hw, hh, float(z)))
    face = bm.faces.new((v0, v1, v2, v3))

    uv_layer = bm.loops.layers.uv.new("UVMap")
    uvs = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    for loop, uv in zip(face.loops, uvs):
        loop[uv_layer].uv = uv

    bm.to_mesh(mesh)
    bm.free()

    obj = bpy.data.objects.get(name)
    if obj is not None:
        obj.data = mesh
    else:
        obj = bpy.data.objects.new(name, mesh)
        bpy.context.scene.collection.objects.link(obj)

    mat_name = f"Mat_{name}"
    mat = bpy.data.materials.get(mat_name) or bpy.data.materials.new(mat_name)
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    nodes.clear()

    out_node = nodes.new("ShaderNodeOutputMaterial")
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Roughness"].default_value = 1.0
    tex_node = nodes.new("ShaderNodeTexImage")
    tex_node.image = img

    links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])
    links.new(bsdf.outputs["BSDF"], out_node.inputs["Surface"])

    obj.data.materials.clear()
    obj.data.materials.append(mat)
    obj["zone"] = "reference_layout"
    return obj
