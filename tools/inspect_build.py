import bpy, sys, os, math
out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "build_top.png")
sc = bpy.context.scene
print("=== OBJECT SUMMARY ===")
for col in sc.collection.children:
    nv = 0
    for o in col.all_objects:
        if o.type == 'MESH':
            nv += len(o.data.vertices)
    print(f"{col.name}: {len(col.all_objects)} objects, {nv} verts")
    if col.name.startswith(("02", "03", "05")):
        for o in col.all_objects:
            print(f"    {o.name}: {len(o.data.vertices)} v")

for o in bpy.data.objects:
    o.hide_render = False
def shoot(name, loc, rot, ortho=True, scale=4100):
    cd = bpy.data.cameras.new(name)
    cd.clip_start = 1.0
    cd.clip_end = 20000.0
    if ortho:
        cd.type = 'ORTHO'
        cd.ortho_scale = scale
    else:
        cd.lens = 28
    cam = bpy.data.objects.new(name, cd)
    sc.collection.objects.link(cam)
    cam.location = loc
    cam.rotation_euler = rot
    sc.camera = cam
    sc.render.filepath = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), name + ".png")
    bpy.ops.render.render(write_still=True)
    print("RENDER:", sc.render.filepath)

sc.render.engine = 'BLENDER_WORKBENCH'
sc.display.shading.light = 'STUDIO'
sc.display.shading.color_type = 'MATERIAL'
sc.render.resolution_x = 1800
sc.render.resolution_y = 1800
shoot("view_top", (0, 0, 3000), (0, 0, 0))
sc.render.resolution_x = 1800
sc.render.resolution_y = 1000
shoot("view_oblique_south", (0, -3600, 1500), (math.radians(68), 0, 0), ortho=False)
