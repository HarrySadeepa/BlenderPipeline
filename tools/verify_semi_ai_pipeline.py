"""Builds a small test .blend scene exercising map_utils.py for pipeline verification."""
import os
import sys
import bpy
import bmesh

PIPELINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PIPELINE_DIR not in sys.path:
    sys.path.insert(0, PIPELINE_DIR)

import map_utils

# Clear default scene
bpy.ops.wm.read_factory_settings(use_empty=True)

def make_plane(name, cx, cy, z, sx, sy, mat_name, props=None):
    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    bm = bmesh.new()
    hx, hy = sx * 0.5, sy * 0.5
    v0 = bm.verts.new((cx - hx, cy - hy, z))
    v1 = bm.verts.new((cx + hx, cy - hy, z))
    v2 = bm.verts.new((cx + hx, cy + hy, z))
    v3 = bm.verts.new((cx - hx, cy + hy, z))
    bm.faces.new((v0, v1, v2, v3))
    bm.to_mesh(mesh)
    bm.free()

    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    mat = bpy.data.materials.get(mat_name) or bpy.data.materials.new(mat_name)
    obj.data.materials.append(mat)
    if props:
        for k, v in props.items():
            obj[k] = v
    return obj

terrain = make_plane("District_Terrain", 100.0, 100.0, 0.0, 200.0, 200.0, "Mat_Grass", {"zone": "downtown", "surface_type": "terrain"})
road = make_plane("Main_Road", 100.0, 100.0, 0.2, 12.0, 180.0, "Mat_Asphalt", {"zone": "downtown", "surface_type": "road"})

water = make_plane("Harbor_Water", 320.0, 100.0, 0.0, 120.0, 120.0, "Mat_Water", {"surface_type": "water"})

# Hero asset in a Hero_Assets collection
hero_col = bpy.data.collections.new("Hero_Assets")
bpy.context.scene.collection.children.link(hero_col)
hero_tower = make_plane("Hero_Tower_Building", -120.0, 80.0, 0.0, 30.0, 30.0, "Mat_Glass", {"zone": "hero", "surface_type": "building"})
bpy.context.scene.collection.objects.unlink(hero_tower)
hero_col.objects.link(hero_tower)

# Reference plane if view_top.png exists
ref_img = os.path.join(PIPELINE_DIR, "view_top.png")
if os.path.isfile(ref_img):
    ref_plane = map_utils.setup_reference_plane(ref_img, width_meters=4000.0)
    print(f"[Verify] setup_reference_plane created: {ref_plane.name}")

assigned = map_utils.auto_assign_to_chunks(chunk_size=250.0)
print(f"[Verify] auto_assign_to_chunks: {assigned}")

out_blend = os.path.join(PIPELINE_DIR, "tools", "test_semi_ai.blend")
bpy.ops.wm.save_as_mainfile(filepath=out_blend)
print(f"[Verify] Saved test blend: {out_blend}")
