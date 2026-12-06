"""Ray-cast the tunnel bore through all terrain tiles to confirm vehicles can drive straight through."""
import bpy
from mathutils import Vector

tiles = [o for o in bpy.data.objects if o.name.startswith("Island_Terrain_Tile_")]
blocked = []
for z in (53.5, 56.0, 59.0):
    for y in (369.0, 375.0, 381.0):
        for direction in (Vector((1, 0, 0)), Vector((-1, 0, 0))):
            start = Vector((-215.0, y, z)) if direction.x > 0 else Vector((215.0, y, z))
            for o in tiles:
                hit, loc, nrm, idx = o.ray_cast(start, direction, distance=430.0)
                if hit:
                    blocked.append((o.name, round(loc.x, 1), y, z))
print("TUNNEL_TERRAIN_BLOCKERS:", len(blocked), blocked[:6])
road = bpy.data.objects.get("Mountain_Tunnel_Road")
vault = bpy.data.objects.get("Mountain_Tunnel_Vault_Wall")
print("TUNNEL_OBJECTS:", bool(road), bool(vault))


