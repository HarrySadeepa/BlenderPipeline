bl_info = {
    "name": "World Pipeline (Blender to Unity)",
    "author": "Semi-AI Map Pipeline",
    "version": (1, 1, 0),
    "blender": (4, 1, 0),
    "location": "View3D > Sidebar (N-Panel) > World Pipeline",
    "description": "Auto-chunking, AI manifest sync, Atlas UV baking, collider proxies, and Unity FBX export",
    "category": "Import-Export",
}

import bpy
import bmesh
import math
import os
import re
import sys
import subprocess
from mathutils import Matrix, Vector

# ==============================================================================
# 1. PATH CONFIGURATION (Update if your pipeline folder moves)
# ==============================================================================
DEFAULT_PIPELINE_DIR = r"D:/Dev/BlenderMapPipeline"

def get_pipeline_dir(context):
    return bpy.path.abspath(context.scene.wp_pipeline_dir)

def ensure_pipeline_in_path(pipeline_dir):
    if os.path.isdir(pipeline_dir) and pipeline_dir not in sys.path:
        sys.path.append(pipeline_dir)


# ==============================================================================
# 1B. ATLAS UV BAKING & COLLISION PROXY HELPERS
# ==============================================================================
def bake_atlas_subrects(obj=None):
    """
    Bake per-face UV bounds from UV_EditSource (UV3) into UV_SubRectMin (UV1)
    and UV_SubRectSize (UV2) with mipmap-safe inner padding.
    """
    if obj is None:
        obj = bpy.context.active_object

    if not obj or obj.type != 'MESH':
        raise RuntimeError("Select a Mesh object before running the Atlas SubRect bake.")

    me = obj.data
    is_edit = (obj.mode == 'EDIT')

    # Ensure 4 UV layers exist on the Mesh data-block in exact order:
    # [0] UV_Tiling, [1] UV_SubRectMin, [2] UV_SubRectSize, [3] UV_EditSource
    expected_names = ["UV_Tiling", "UV_SubRectMin", "UV_SubRectSize", "UV_EditSource"]
    if len(me.uv_layers) < 4:
        if is_edit:
            bpy.ops.object.mode_set(mode='OBJECT')
        while len(me.uv_layers) < 4:
            idx = len(me.uv_layers)
            me.uv_layers.new(name=expected_names[idx])
        if is_edit:
            bpy.ops.object.mode_set(mode='EDIT')

    bm = bmesh.from_edit_mesh(me) if is_edit else bmesh.new()
    if not is_edit:
        bm.from_mesh(me)

    uv_min = bm.loops.layers.uv[1]     # TEXCOORD1 -> Unity & Blender Shader
    uv_size = bm.loops.layers.uv[2]    # TEXCOORD2 -> Unity & Blender Shader
    uv_source = bm.loops.layers.uv[3]  # TEXCOORD3 -> Intact source rectangles

    uv_padding = 0.001
    face_count = len(bm.faces)
    source_name = me.uv_layers[3].name

    for face in bm.faces:
        us = [loop[uv_source].uv.x for loop in face.loops]
        vs = [loop[uv_source].uv.y for loop in face.loops]

        min_u, max_u = min(us), max(us)
        min_v, max_v = min(vs), max(vs)

        if (max_u - min_u) > uv_padding * 2 and (max_v - min_v) > uv_padding * 2:
            min_u += uv_padding
            max_u -= uv_padding
            min_v += uv_padding
            max_v -= uv_padding

        w = max_u - min_u
        h = max_v - min_v

        for loop in face.loops:
            loop[uv_min].uv = (min_u, min_v)
            loop[uv_size].uv = (w, h)

    if is_edit:
        bmesh.update_edit_mesh(me)
    else:
        bm.to_mesh(me)
        bm.free()

    print(f"[WorldPipeline] Baked {face_count} faces from '{source_name}' into UV1 & UV2.")
    return face_count


def _get_or_create_colliders_collection():
    col = bpy.data.collections.get("Colliders")
    if col is None:
        col = bpy.data.collections.new("Colliders")
        bpy.context.scene.collection.children.link(col)
    elif col.name not in bpy.context.scene.collection.children:
        bpy.context.scene.collection.children.link(col)
    return col


def _strip_non_collision_data(mesh):
    """Remove all UV layers, custom attributes, color attributes, and material slots."""
    while len(mesh.uv_layers) > 0:
        mesh.uv_layers.remove(mesh.uv_layers[0])

    if hasattr(mesh, "color_attributes"):
        while len(mesh.color_attributes) > 0:
            mesh.color_attributes.remove(mesh.color_attributes[0])

    for attr in list(mesh.attributes):
        if getattr(attr, "is_internal", False):
            continue
        if attr.name in ("position", "material_index", "sharp_face", "sharp_edge"):
            continue
        try:
            mesh.attributes.remove(attr)
        except Exception:
            pass

    mesh.materials.clear()


def _tri_count(mesh):
    return sum(max(1, len(p.vertices) - 2) for p in mesh.polygons)


def _delete_non_hull(bm, hull_keep):
    del_faces = [f for f in bm.faces if f.is_valid and f not in hull_keep]
    if del_faces:
        bmesh.ops.delete(bm, geom=del_faces, context='FACES')
    del_edges = [e for e in bm.edges if e.is_valid and e not in hull_keep]
    if del_edges:
        bmesh.ops.delete(bm, geom=del_edges, context='EDGES')
    del_verts = [v for v in bm.verts if v.is_valid and v not in hull_keep]
    if del_verts:
        bmesh.ops.delete(bm, geom=del_verts, context='VERTS')


def _decimate_mesh_to_limit(mesh, max_tris):
    """Collapse-decimate `mesh` in-place via evaluated modifier until tri count <= max_tris."""
    if max_tris <= 0 or _tri_count(mesh) <= max_tris:
        return mesh

    temp_obj = bpy.data.objects.new("_TempDecimateColl", mesh)
    bpy.context.scene.collection.objects.link(temp_obj)
    try:
        mod = temp_obj.modifiers.new(name="DecimateColl", type='DECIMATE')
        mod.decimate_type = 'COLLAPSE'
        mod.use_collapse_triangulate = True

        for _ in range(3):
            cur_tris = _tri_count(temp_obj.data)
            if cur_tris <= max_tris:
                break
            mod.ratio = max(0.005, min(0.99, (max_tris * 0.94) / float(cur_tris)))
            depsgraph = bpy.context.evaluated_depsgraph_get()
            eval_obj = temp_obj.evaluated_get(depsgraph)
            eval_mesh = eval_obj.to_mesh(preserve_all_data_layers=False, depsgraph=depsgraph)

            bm = bmesh.new()
            bm.from_mesh(eval_mesh)
            eval_obj.to_mesh_clear()
            if len(bm.faces) > 0:
                bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
            bm.to_mesh(temp_obj.data)
            bm.free()

        # Fallback to convex hull if disconnected islands prevent collapse below max_tris
        if _tri_count(temp_obj.data) > max_tris:
            bm = bmesh.new()
            bm.from_mesh(temp_obj.data)
            if len(bm.verts) >= 4:
                res = bmesh.ops.convex_hull(bm, input=bm.verts, use_existing_faces=False)
                _delete_non_hull(bm, set(res["geom"]))
                if len(bm.faces) > 0:
                    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
                bm.to_mesh(temp_obj.data)
            bm.free()

            if _tri_count(temp_obj.data) > max_tris:
                cur_tris = _tri_count(temp_obj.data)
                mod.ratio = max(0.005, min(0.99, (max_tris * 0.92) / float(cur_tris)))
                depsgraph = bpy.context.evaluated_depsgraph_get()
                eval_obj = temp_obj.evaluated_get(depsgraph)
                eval_mesh = eval_obj.to_mesh(preserve_all_data_layers=False, depsgraph=depsgraph)
                bm = bmesh.new()
                bm.from_mesh(eval_mesh)
                eval_obj.to_mesh_clear()
                bm.to_mesh(temp_obj.data)
                bm.free()
    finally:
        bpy.data.objects.remove(temp_obj, do_unlink=True)

    return mesh


def _build_proxy_mesh(src_obj, mesh_name, simplify=True, angle_limit_deg=5.0, max_tris=255, convex_hull=False):
    """Evaluate source mesh (with modifiers), simplify/decimate to max_tris, and strip metadata."""
    depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_obj = src_obj.evaluated_get(depsgraph)
    eval_mesh = eval_obj.to_mesh(preserve_all_data_layers=False, depsgraph=depsgraph)

    bm = bmesh.new()
    bm.from_mesh(eval_mesh)
    eval_obj.to_mesh_clear()

    if convex_hull and len(bm.verts) >= 4:
        res = bmesh.ops.convex_hull(bm, input=bm.verts, use_existing_faces=False)
        _delete_non_hull(bm, set(res["geom"]))
    elif simplify and len(bm.faces) > 0:
        bmesh.ops.dissolve_limit(
            bm,
            angle_limit=math.radians(angle_limit_deg),
            use_dissolve_boundaries=False,
            verts=list(bm.verts),
            edges=list(bm.edges),
        )
        valid_edges = [e for e in bm.edges if e.is_valid]
        if valid_edges:
            bmesh.ops.dissolve_degenerate(bm, dist=0.0001, edges=valid_edges)

        loose_edges = [e for e in bm.edges if e.is_valid and not e.link_faces]
        if loose_edges:
            bmesh.ops.delete(bm, geom=loose_edges, context='EDGES')

        loose_verts = [v for v in bm.verts if v.is_valid and not v.link_faces and not v.link_edges]
        if loose_verts:
            bmesh.ops.delete(bm, geom=loose_verts, context='VERTS')

    if len(bm.faces) > 0:
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)

    proxy_mesh = bpy.data.meshes.new(mesh_name)
    bm.to_mesh(proxy_mesh)
    bm.free()

    _strip_non_collision_data(proxy_mesh)
    _decimate_mesh_to_limit(proxy_mesh, max_tris=max_tris)
    proxy_mesh.update()
    return proxy_mesh


def generate_colliders(objects=None, simplify=True, angle_limit_deg=5.0, max_tris=255, convex_hull=False):
    """
    Generate editable `<name>_coll` wireframe collision proxy meshes for selected MESH objects,
    enforcing Unity's `max_tris` (255-triangle) limit and organized inside `Colliders`.
    """
    if bpy.context.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')

    if objects is None:
        objects = list(bpy.context.selected_objects)

    source_meshes = [
        o for o in objects
        if o is not None and o.type == 'MESH' and not o.name.endswith("_coll")
    ]
    if not source_meshes:
        raise RuntimeError("Select at least one non-'_coll' MESH object.")

    colliders_col = _get_or_create_colliders_collection()
    generated = []

    for src_obj in source_meshes:
        coll_name = f"{src_obj.name}_coll"
        new_mesh = _build_proxy_mesh(
            src_obj,
            mesh_name=f"{coll_name}_Mesh",
            simplify=simplify,
            angle_limit_deg=angle_limit_deg,
            max_tris=max_tris,
            convex_hull=convex_hull,
        )

        coll_obj = bpy.data.objects.get(coll_name)
        if coll_obj is not None and coll_obj.type == 'MESH':
            old_mesh = coll_obj.data
            coll_obj.data = new_mesh
            if old_mesh is not None and old_mesh.users == 0:
                bpy.data.meshes.remove(old_mesh)
        else:
            if coll_obj is not None:
                bpy.data.objects.remove(coll_obj, do_unlink=True)
            coll_obj = bpy.data.objects.new(coll_name, new_mesh)

        for existing_col in list(coll_obj.users_collection):
            if existing_col != colliders_col:
                existing_col.objects.unlink(coll_obj)
        if coll_obj.name not in colliders_col.objects:
            colliders_col.objects.link(coll_obj)

        coll_obj.parent = src_obj.parent
        coll_obj.matrix_world = src_obj.matrix_world.copy()
        coll_obj.display_type = 'WIRE'
        coll_obj.color = (0.1, 0.9, 0.35, 0.65)
        coll_obj.visible_shadow = False

        generated.append(coll_obj)
        print(
            f"[WorldPipeline] Generated collider '{coll_obj.name}' "
            f"({_tri_count(new_mesh)} tris, {len(new_mesh.polygons)} faces)"
        )

    for o in list(bpy.context.selected_objects):
        o.select_set(False)
    for coll_obj in generated:
        coll_obj.hide_set(False)
        coll_obj.select_set(True)
    bpy.context.view_layer.objects.active = generated[-1]

    return generated

# ==============================================================================
# 2. OPERATORS (Button Actions)
# ==============================================================================
class WP_OT_SetupCollections(bpy.types.Operator):
    bl_idname = "world_pipeline.setup_collections"
    bl_label = "Create Standard Collections"
    bl_description = "Creates Reference, Hero_Roads, Hero_Terrain, Hero_Buildings, and Unsorted_Props"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        col_names = [
            "Reference",
            "Hero_Roads",
            "Hero_Terrain",
            "Hero_Bridges",
            "Hero_Water",
            "Hero_Buildings",
            "Unsorted_Props",
        ]
        created = 0
        for name in col_names:
            if name not in bpy.data.collections:
                col = bpy.data.collections.new(name)
                context.scene.collection.children.link(col)
                created += 1
        self.report({'INFO'}, f"World Pipeline: {created} new collections created.")
        return {'FINISHED'}


class WP_OT_AutoChunkProps(bpy.types.Operator):
    bl_idname = "world_pipeline.auto_chunk_props"
    bl_label = "Sort Props into Chunk_X_Y"
    bl_description = "Sorts objects inside Unsorted_Props into 250m Chunk_X_Y collections"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        p_dir = get_pipeline_dir(context)
        ensure_pipeline_in_path(p_dir)
        try:
            import map_utils
            map_utils.auto_assign_to_chunks(chunk_size=context.scene.wp_chunk_size)
            self.report({'INFO'}, "Sorted props into Chunk_X_Y collections.")
            return {'FINISHED'}
        except Exception as e:
            self.report({'ERROR'}, f"Chunking error: {e}")
            return {'CANCELLED'}


class WP_OT_SyncManifestAndExport(bpy.types.Operator):
    bl_idname = "world_pipeline.sync_and_export"
    bl_label = "Save, Sync Manifest & Export to Unity"
    bl_description = "Saves current .blend file, updates scene_manifest.json for Antigravity, and exports FBX chunks to Unity"

    export_fbx: bpy.props.BoolProperty(default=True)

    def execute(self, context):
        if not bpy.data.filepath:
            self.report({'ERROR'}, "Please save your .blend file first (Ctrl + S)!")
            return {'CANCELLED'}

        # 1. Save latest manual edits to disk
        bpy.ops.wm.save_mainfile()

        p_dir = get_pipeline_dir(context)
        script_name = "headless_export.py" if self.export_fbx else "export_scene_manifest.py"
        script_path = os.path.join(p_dir, script_name)

        if not os.path.isfile(script_path):
            self.report({'ERROR'}, f"Script not found: {script_path}")
            return {'CANCELLED'}

        blender_exe = bpy.app.binary_path
        blend_path = bpy.data.filepath

        cmd = [blender_exe, "-b", blend_path, "--python", script_path]
        if self.export_fbx:
            cmd.extend(["--", "--blend-file", blend_path])

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, check=True)
            print(result.stdout)
            action_msg = "Manifest synced & FBX chunks exported to Unity!" if self.export_fbx else "scene_manifest.json updated for Antigravity!"
            self.report({'INFO'}, action_msg)
            return {'FINISHED'}
        except subprocess.CalledProcessError as e:
            print(e.stderr)
            self.report({'ERROR'}, "Export failed! Check Window > Toggle System Console for details.")
            return {'CANCELLED'}


class WP_OT_BakeAtlasSubRects(bpy.types.Operator):
    bl_idname = "world_pipeline.bake_atlas_subrects"
    bl_label = "Bake Atlas SubRects"
    bl_description = "Bake per-face UV bounds from UV_EditSource (UV3) into UV_SubRectMin (UV1) & UV_SubRectSize (UV2)"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        try:
            count = bake_atlas_subrects(context.active_object)
            self.report({'INFO'}, f"Baked {count} faces into UV1 & UV2.")
            return {'FINISHED'}
        except Exception as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}


class WP_OT_GenerateColliders(bpy.types.Operator):
    bl_idname = "world_pipeline.generate_colliders"
    bl_label = "Generate Colliders ([name]_coll)"
    bl_description = "Create editable low-poly _coll wireframe proxy meshes in the Colliders collection"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        try:
            generated = generate_colliders(
                simplify=context.scene.wp_simplify_colliders,
                angle_limit_deg=context.scene.wp_dissolve_angle,
                max_tris=context.scene.wp_max_collider_tris,
                convex_hull=context.scene.wp_convex_hull_colliders,
            )
            self.report({'INFO'}, f"Generated {len(generated)} collider proxy mesh(es) in 'Colliders'.")
            return {'FINISHED'}
        except Exception as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}


class OBJECT_OT_create_unity_lod_hierarchy(bpy.types.Operator):
    bl_idname = "object.create_unity_lod_hierarchy"
    bl_label = "Create Unity LOD Hierarchy"
    bl_description = "Convert active mesh into a Unity-ready _LOD0/_LOD1/_LOD2 hierarchy under a bottom-center Empty"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != 'MESH':
            self.report({'ERROR'}, "Select a MESH object as the active object first.")
            return {'CANCELLED'}

        if context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')

        scene = context.scene
        lod1_ratio = scene.wp_lod1_ratio
        lod2_ratio = scene.wp_lod2_ratio
        apply_decimate = scene.wp_lod_apply_decimate

        base_name = re.sub(r"_LOD[012]$", "", obj.name)
        target_cols = list(obj.users_collection) or [context.scene.collection]

        # Compute bottom-center of world-space bounding box
        world_corners = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
        min_x = min(c.x for c in world_corners)
        max_x = max(c.x for c in world_corners)
        min_y = min(c.y for c in world_corners)
        max_y = max(c.y for c in world_corners)
        min_z = min(c.z for c in world_corners)
        bottom_center = Vector((0.5 * (min_x + max_x), 0.5 * (min_y + max_y), min_z))

        # Create parent Empty at bottom-center with zero rotation and unit scale
        empty_obj = bpy.data.objects.new(base_name, None)
        empty_obj.empty_display_type = 'PLAIN_AXES'
        for col in target_cols:
            if empty_obj.name not in col.objects:
                col.objects.link(empty_obj)
        empty_obj.location = bottom_center
        empty_obj.rotation_euler = (0.0, 0.0, 0.0)
        empty_obj.scale = (1.0, 1.0, 1.0)

        # Bake world transform relative to bottom_center into LOD0 mesh while preserving UVs & attributes
        bake_matrix = Matrix.Translation(-bottom_center) @ obj.matrix_world
        obj.data.transform(bake_matrix)
        if bake_matrix.determinant() < 0.0:
            bm = bmesh.new()
            bm.from_mesh(obj.data)
            bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
            bm.to_mesh(obj.data)
            bm.free()
        obj.data.update()

        obj.name = f"{base_name}_LOD0"
        obj.parent = empty_obj
        obj.matrix_parent_inverse = Matrix.Identity(4)
        obj.location = (0.0, 0.0, 0.0)
        obj.rotation_euler = (0.0, 0.0, 0.0)
        obj.scale = (1.0, 1.0, 1.0)

        # Create LOD1 and LOD2 duplicates
        lod_specs = [
            (f"{base_name}_LOD1", lod1_ratio),
            (f"{base_name}_LOD2", lod2_ratio),
        ]

        for lod_name, ratio in lod_specs:
            lod_mesh = obj.data.copy()
            lod_mesh.name = f"{lod_name}_Mesh"
            lod_obj = bpy.data.objects.new(lod_name, lod_mesh)
            for col in target_cols:
                if lod_obj.name not in col.objects:
                    col.objects.link(lod_obj)

            lod_obj.parent = empty_obj
            lod_obj.matrix_parent_inverse = Matrix.Identity(4)
            lod_obj.location = (0.0, 0.0, 0.0)
            lod_obj.rotation_euler = (0.0, 0.0, 0.0)
            lod_obj.scale = (1.0, 1.0, 1.0)

            if apply_decimate and len(lod_obj.data.polygons) > 12:
                mod = lod_obj.modifiers.new(name="LOD_Decimate", type='DECIMATE')
                mod.decimate_type = 'COLLAPSE'
                mod.use_collapse_triangulate = False
                mod.ratio = ratio

                for o in list(context.selected_objects):
                    o.select_set(False)
                lod_obj.hide_set(False)
                lod_obj.select_set(True)
                context.view_layer.objects.active = lod_obj
                bpy.ops.object.modifier_apply(modifier=mod.name)

            lod_obj.hide_render = False
            lod_obj.hide_set(True)

        # Select parent Empty and make it active
        for o in list(context.selected_objects):
            o.select_set(False)
        empty_obj.hide_set(False)
        empty_obj.select_set(True)
        context.view_layer.objects.active = empty_obj

        self.report({'INFO'}, f"Created Unity LOD hierarchy under '{empty_obj.name}'.")
        return {'FINISHED'}


# ==============================================================================
# 3. 3D VIEWPORT SIDEBAR PANEL (N-PANEL)
# ==============================================================================
class WP_PT_MainPanel(bpy.types.Panel):
    bl_label = "World Pipeline"
    bl_idname = "WP_PT_MainPanel"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "World Pipeline"

    def draw(self, context):
        layout = self.layout
        scene = context.scene

        # Pipeline Folder Path
        box = layout.box()
        box.label(text="Pipeline Directory", icon='FILE_FOLDER')
        box.prop(scene, "wp_pipeline_dir", text="")

        # Scene Organization
        box = layout.box()
        box.label(text="1. Scene Setup & Chunking", icon='OUTLINER_COLLECTION')
        box.operator("world_pipeline.setup_collections", icon='COLLECTION_NEW')
        row = box.row(align=True)
        row.prop(scene, "wp_chunk_size", text="Chunk (m)")
        box.operator("world_pipeline.auto_chunk_props", icon='GRID')

        # AI Sync & Unity Export
        box = layout.box()
        box.label(text="2. Antigravity & Unity Sync", icon='EXPORT')
        op_manifest = box.operator("world_pipeline.sync_and_export", text="Sync AI Manifest Only", icon='FILE_TEXT')
        op_manifest.export_fbx = False

        op_export = box.operator("world_pipeline.sync_and_export", text="Export Chunks to Unity", icon='PLAY')
        op_export.export_fbx = True

        # Atlas UV & Collision Proxies
        box = layout.box()
        box.label(text="3. Atlas UV & Colliders", icon='MOD_PHYSICS')
        box.operator("world_pipeline.bake_atlas_subrects", icon='TEXTURE')
        box.prop(scene, "wp_max_collider_tris", text="Max Tris (255)")
        box.prop(scene, "wp_convex_hull_colliders", text="Convex Hull")
        if not scene.wp_convex_hull_colliders:
            box.prop(scene, "wp_simplify_colliders", text="Simplify Coplanar Faces")
            if scene.wp_simplify_colliders:
                box.prop(scene, "wp_dissolve_angle", text="Angle Limit (deg)")
        box.operator("world_pipeline.generate_colliders", icon='MESH_CUBE')

        # Unity LOD Hierarchy
        box = layout.box()
        box.label(text="4. Unity LOD Hierarchy", icon='OUTLINER_OB_GROUP_INSTANCE')
        box.prop(scene, "wp_lod1_ratio", text="LOD1 Ratio")
        box.prop(scene, "wp_lod2_ratio", text="LOD2 Ratio")
        box.prop(scene, "wp_lod_apply_decimate", text="Auto-Decimate LOD1/LOD2")
        row = box.row()
        row.enabled = (context.active_object is not None and context.active_object.type == 'MESH')
        row.operator("object.create_unity_lod_hierarchy", text="Create LOD Hierarchy", icon='OUTLINER_OB_GROUP_INSTANCE')


# ==============================================================================
# 4. REGISTRATION
# ==============================================================================
classes = (
    WP_OT_SetupCollections,
    WP_OT_AutoChunkProps,
    WP_OT_SyncManifestAndExport,
    WP_OT_BakeAtlasSubRects,
    WP_OT_GenerateColliders,
    OBJECT_OT_create_unity_lod_hierarchy,
    WP_PT_MainPanel,
)

def register():
    for cls in classes:
        bpy.utils.register_class(cls)

    bpy.types.Scene.wp_pipeline_dir = bpy.props.StringProperty(
        name="Pipeline Folder",
        subtype='DIR_PATH',
        default=DEFAULT_PIPELINE_DIR
    )
    bpy.types.Scene.wp_chunk_size = bpy.props.FloatProperty(
        name="Chunk Size",
        default=250.0,
        min=50.0,
        max=1000.0
    )
    bpy.types.Scene.wp_simplify_colliders = bpy.props.BoolProperty(
        name="Simplify Coplanar Faces",
        description="Run planar dissolve (~5 deg) and remove loose/degenerate geometry",
        default=True
    )
    bpy.types.Scene.wp_dissolve_angle = bpy.props.FloatProperty(
        name="Angle Limit",
        description="Maximum angle between coplanar faces to merge",
        default=5.0,
        min=0.1,
        max=45.0
    )
    bpy.types.Scene.wp_max_collider_tris = bpy.props.IntProperty(
        name="Max Collider Triangles",
        description="Maximum triangle count for generated colliders (255 = Unity convex MeshCollider limit; 0 = unlimited)",
        default=255,
        min=0,
        max=10000
    )
    bpy.types.Scene.wp_convex_hull_colliders = bpy.props.BoolProperty(
        name="Convex Hull",
        description="Generate a convex hull proxy instead of preserving concave geometry",
        default=False
    )
    bpy.types.Scene.wp_lod1_ratio = bpy.props.FloatProperty(
        name="LOD1 Ratio",
        description="Decimate collapse ratio for _LOD1",
        default=0.5,
        min=0.05,
        max=0.95
    )
    bpy.types.Scene.wp_lod2_ratio = bpy.props.FloatProperty(
        name="LOD2 Ratio",
        description="Decimate collapse ratio for _LOD2",
        default=0.2,
        min=0.05,
        max=0.95
    )
    bpy.types.Scene.wp_lod_apply_decimate = bpy.props.BoolProperty(
        name="Auto-Decimate LOD1/LOD2",
        description="Automatically decimate _LOD1 and _LOD2 when mesh has more than 12 faces",
        default=True
    )

def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)

    del bpy.types.Scene.wp_pipeline_dir
    del bpy.types.Scene.wp_chunk_size
    del bpy.types.Scene.wp_simplify_colliders
    del bpy.types.Scene.wp_dissolve_angle
    del bpy.types.Scene.wp_max_collider_tris
    del bpy.types.Scene.wp_convex_hull_colliders
    del bpy.types.Scene.wp_lod1_ratio
    del bpy.types.Scene.wp_lod2_ratio
    del bpy.types.Scene.wp_lod_apply_decimate

if __name__ == "__main__":
    register()