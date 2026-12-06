"""
Procedural GTA-style open-world island generator (v2).

4 km x 4 km island with diverse biomes (beaches, sea cliffs, snow mountains, desert badlands,
jungle, forest, farmland, lakes, river + 79 m waterfall, offshore islets) and a full
infrastructure/urban layer (downtown skyscrapers, suburbs, port + harbor, airport, villages,
farms, gas stations, ring road, expressway + interchange, switchback highway, bridges, tunnel).

The 7 collection names are unchanged so headless_build.py / the Unity postprocessor keep working.
"""
import bpy
import bmesh
import math
import random
import time
from mathutils import Vector, noise as bl_noise

COLLECTION_NAMES = [
    "01_Island_Terrain_and_Sea",
    "02_Coastal_Road_Grid",
    "03_Hill_Highway_and_Bridges",
    "04_Waterfall_and_River",
    "05_Coastal_Town_and_Fuel",
    "06_Forests_and_Vegetation",
    "07_Mountain_Tunnel",
]

DEFAULT_WORLD_PARAMS = {
    "seed": 108,
    "map_size": 4000.0,
    "island_radius": 1550.0,
    "terrain_res": 401,
    "road_width": 12.0,
    "tree_density": 1.0,
}

TUNNEL_Y = 375.0
TUNNEL_Z = 52.0
TUNNEL_PORTAL_X = 180.0
RIVER_ZONE = 42.0
VIADUCT_CLEARANCE = 5.5  # road this far above terrain = elevated viaduct/bridge (no terrain fill)

# terrain material slots (order matters: index == material slot on terrain tiles)
TERRAIN_MATS = ["grass", "sand", "rock", "snow", "desert", "jungle", "wheat", "green_field", "plowed", "urban"]
M_GRASS, M_SAND, M_ROCK, M_SNOW, M_DESERT, M_JUNGLE, M_WHEAT, M_GREEN, M_PLOWED, M_URBAN = range(10)

S = {}


def log(msg):
    print(f"[IslandGenerator] {msg}", flush=True)


# ---------------------------------------------------------------------------
# Math / noise helpers
# ---------------------------------------------------------------------------
def clamp(v, a, b):
    return a if v < a else (b if v > b else v)


def lerp(a, b, t):
    return a + (b - a) * t


def smoothstep(e0, e1, x):
    if e1 == e0:
        return 0.0 if x < e0 else 1.0
    t = (x - e0) / (e1 - e0)
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return t * t * (3.0 - 2.0 * t)


_OFF = [0.0, 0.0]


def init_noise(seed):
    rng = random.Random(seed * 7919 + 13)
    _OFF[0] = rng.uniform(100.0, 900.0)
    _OFF[1] = rng.uniform(100.0, 900.0)


def n2(x, y, f, k=0.0):
    return bl_noise.noise(Vector((x * f + _OFF[0] + k * 7.31, y * f + _OFF[1] + k * 3.17, k * 0.53)))


def fbm(x, y, f, octaves=4, gain=0.5):
    amp = 1.0
    tot = 0.0
    norm = 0.0
    for i in range(octaves):
        tot += amp * n2(x, y, f, i * 1.7)
        norm += amp
        f *= 2.0
        amp *= gain
    return tot / norm


def ridged(x, y, f, octaves=3):
    amp = 1.0
    tot = 0.0
    norm = 0.0
    for i in range(octaves):
        v = 1.0 - abs(n2(x, y, f, 5.0 + i * 2.3))
        tot += amp * v * v
        norm += amp
        f *= 2.1
        amp *= 0.5
    return tot / norm


def hash2(i, j, seed=0):
    h = (i * 374761393 + j * 668265263 + seed * 2147483647) & 0xFFFFFFFF
    h = (h ^ (h >> 13)) * 1274126177 & 0xFFFFFFFF
    return (h ^ (h >> 16)) & 0xFFFFFFFF


# ---------------------------------------------------------------------------
# Coastline tables
# ---------------------------------------------------------------------------
COAST_N = 1440


def _coast_mod_raw(theta):
    ang = fbm(math.cos(theta) * 300.0, math.sin(theta) * 300.0, 0.005, 3)
    v = (1.0 + 0.17 * ang + 0.05 * math.sin(3.0 * theta + S["seed"] * 0.1)
         + 0.03 * math.cos(5.0 * theta - S["seed"] * 0.2))
    return clamp(v, 0.80, 1.18)


def _cliff_raw(theta):
    p = (0.5 + 0.55 * (0.7 * math.sin(theta) - 0.5 * math.cos(theta))
         + 0.30 * fbm(math.cos(theta) * 300.0 + 55.0, math.sin(theta) * 300.0 - 31.0, 0.005, 2))
    return smoothstep(0.38, 0.62, p)


def _build_coast_tables():
    S["cm"] = [_coast_mod_raw(2.0 * math.pi * i / COAST_N) for i in range(COAST_N + 1)]
    S["cw"] = [_cliff_raw(2.0 * math.pi * i / COAST_N) for i in range(COAST_N + 1)]


def _tab(tab, theta):
    t = (theta % (2.0 * math.pi)) / (2.0 * math.pi) * COAST_N
    i = int(t)
    f = t - i
    return tab[i] * (1.0 - f) + tab[i + 1] * f


def coast_radius(theta):
    return S["R"] * _tab(S["cm"], theta)


def cliff_weight(theta):
    return _tab(S["cw"], theta)


def coast_point(deg, frac):
    th = math.radians(deg)
    r = coast_radius(th) * frac
    return (r * math.cos(th), r * math.sin(th))


def norm_radius(x, y):
    th = math.atan2(y, x)
    return math.hypot(x, y) / coast_radius(th)


def clamp_inside(x, y, max_nr):
    nr = norm_radius(x, y)
    if nr > max_nr:
        s = max_nr / nr
        return x * s, y * s
    return x, y


# ---------------------------------------------------------------------------
# River & lakes
# ---------------------------------------------------------------------------
def river_x(y):
    return 160.0 * math.sin(y * 0.0028) + 60.0 * math.cos(y * 0.0065)


def river_dist(x, y):
    if y > 246.0 or y < -1860.0:
        return 1e9
    return abs(x - river_x(y))


def river_bed(y):
    if y >= 225.0:
        return 96.0
    if y >= 195.0:
        return 15.2 + 80.8 * smoothstep(195.0, 225.0, y)
    if y >= 150.0:
        return 15.2
    t = clamp((150.0 - y) / 1850.0, 0.0, 1.0)
    return -1.5 + 16.7 * (1.0 - t) ** 2.2


def carve_river(x, y, h, nr):
    if y > 246.0 or y < -1860.0:
        return h
    rcx = river_x(y)
    dx = abs(x - rcx)
    hw = lerp(24.0, 34.0, clamp((210.0 - y) / 1500.0, 0.0, 1.0))
    wall = hw * 2.3
    pool_t = 0.0
    if 140.0 <= y <= 222.0:
        pd = math.hypot((x - river_x(182.0)) / 42.0, (y - 182.0) / 38.0)
        if pd < 1.6:
            pool_t = 1.0 - smoothstep(0.6, 1.6, pd)
    if dx >= wall and pool_t <= 0.0:
        return h
    gt = 1.0 - smoothstep(hw * 0.55, wall, dx)
    gt = max(gt, pool_t)
    gt *= 1.0 - smoothstep(1.0, 1.10, nr)
    if gt <= 0.0:
        return h
    bed = river_bed(y)
    return h * (1.0 - gt) + bed * gt


def apply_lake(h, x, y, lake):
    cx, cy, rx, ry, wz = lake
    d = math.hypot((x - cx) / rx, (y - cy) / ry)
    if d > 1.7:
        return h
    shore = 1.0 - smoothstep(0.95, 1.7, d)
    h = lerp(h, wz + 3.0, shore * 0.9)
    basin = 1.0 - smoothstep(0.35, 1.0, d)
    return lerp(h, wz - 5.0, basin)


def in_lake(x, y, pad=1.0):
    for lk in S["lakes"]:
        if math.hypot((x - lk[0]) / (lk[2] * pad), (y - lk[1]) / (lk[3] * pad)) < 1.0:
            return True
    return False


# ---------------------------------------------------------------------------
# Biome masks
# ---------------------------------------------------------------------------
def desert_mask(x, y):
    cx, cy, rx, ry = S["desert"]
    return 1.0 - smoothstep(0.55, 1.0, math.hypot((x - cx) / rx, (y - cy) / ry))


def jungle_mask(x, y):
    cx, cy, rx, ry = S["jungle"]
    return 1.0 - smoothstep(0.5, 1.0, math.hypot((x - cx) / rx, (y - cy) / ry))


# ---------------------------------------------------------------------------
# Terrain height
# ---------------------------------------------------------------------------
def inland_base(x, y):
    h = 9.0 + 7.0 * fbm(x, y, 0.0016, 4) + 3.0 * fbm(x, y, 0.01, 3)

    for (cx, cy, rx, ry, hh, sharp, use_ridge) in S["peaks"]:
        d2 = ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2
        if d2 < 1.0:
            m = (1.0 - d2) ** sharp
            if use_ridge:
                m *= 0.78 + 0.44 * ridged(x, y, 0.006, 3)
            h += hh * m

    jm = jungle_mask(x, y)
    if jm > 0.0:
        h += jm * (26.0 * (0.5 + 0.5 * fbm(x, y, 0.005, 4)) + 12.0 * ridged(x, y, 0.012, 2))

    dm = desert_mask(x, y)
    if dm > 0.0:
        t = clamp(fbm(x, y, 0.0035, 3) * 0.9 + 0.5, 0.0, 1.0)
        v = t * 5.0
        i = math.floor(v)
        fr = v - i
        stair = (i + smoothstep(0.62, 1.0, fr)) / 5.0
        mesa = 12.0 + 62.0 * stair + 3.0 * fbm(x, y, 0.02, 2)
        h = lerp(h, mesa, dm)
    return h


def terrain_core(x, y):
    base = inland_base(x, y)
    th = math.atan2(y, x)
    cr = S["R"] * _tab(S["cm"], th)
    nr = math.hypot(x, y) / cr
    cw = _tab(S["cw"], th)

    a = lerp(0.80, 0.955, cw)
    b = lerp(1.0, 0.985, cw)
    uplift = cw * (30.0 + 14.0 * fbm(x, y, 0.006, 2))
    base2 = base + uplift * smoothstep(0.55, 0.93, nr)
    t = smoothstep(a, b, nr)
    h = base2 * (1.0 - t)
    h -= 14.0 * smoothstep(b, b + lerp(0.10, 0.045, cw), nr)

    for (ix, iy, sg, ih) in S["islets"]:
        d2 = ((x - ix) ** 2 + (y - iy) ** 2) / (2.0 * sg * sg)
        if d2 < 9.0:
            g = math.exp(-d2)
            h = max(h, -14.0 + (ih + 14.0) * g)

    for lk in S["lakes"]:
        h = apply_lake(h, x, y, lk)
    return h


# ---------------------------------------------------------------------------
# Flat zones (districts, pads, plazas)
# ---------------------------------------------------------------------------
def add_zone(kind, cx, cy, a, b, z, blend, name, ground=None, flat=True):
    if z is None and flat:
        z = terrain_core(cx, cy)
    zn = {
        "kind": kind, "cx": cx, "cy": cy, "a": a, "b": b, "z": z, "blend": blend,
        "name": name, "ground": ground, "flat": flat,
        "bbox": (cx - a - blend, cx + a + blend, cy - b - blend, cy + b + blend),
    }
    S["zones"].append(zn)
    return zn


def zone_mask(zn, x, y):
    if zn["kind"] == "rect":
        dx = max(abs(x - zn["cx"]) - zn["a"], 0.0)
        dy = max(abs(y - zn["cy"]) - zn["b"], 0.0)
        return 1.0 - smoothstep(0.0, zn["blend"], math.hypot(dx, dy))
    d = math.hypot((x - zn["cx"]) / zn["a"], (y - zn["cy"]) / zn["b"])
    return 1.0 - smoothstep(1.0, 1.0 + zn["blend"] / ((zn["a"] + zn["b"]) * 0.5), d)


def zone_max_mask(x, y):
    m = 0.0
    for zn in S["zones"]:
        bb = zn["bbox"]
        if x < bb[0] or x > bb[1] or y < bb[2] or y > bb[3]:
            continue
        v = zone_mask(zn, x, y)
        if v > m:
            m = v
    return m


def zone_ground(x, y):
    for zn in S["zones"]:
        if zn["ground"] is None:
            continue
        bb = zn["bbox"]
        if x < bb[0] or x > bb[1] or y < bb[2] or y > bb[3]:
            continue
        if zone_mask(zn, x, y) > 0.5:
            return zn["ground"]
    return None


def apply_zones(x, y, h):
    for zn in S["zones"]:
        if not zn["flat"]:
            continue
        bb = zn["bbox"]
        if x < bb[0] or x > bb[1] or y < bb[2] or y > bb[3]:
            continue
        m = zone_mask(zn, x, y)
        if m > 0.0:
            h += (zn["z"] - h) * m
    return h


def tunnel_terrain(x, y, h):
    dy = abs(y - TUNNEL_Y)
    if dy > 75.0:
        return h
    ax = abs(x)
    u = ax - TUNNEL_PORTAL_X
    mv = 1.0 - smoothstep(26.0, 70.0, dy)
    mu = min(smoothstep(-60.0, 10.0, u), 1.0 - smoothstep(150.0, 230.0, u))
    m = mu * mv
    if m > 0.0:
        h = lerp(h, TUNNEL_Z, m)
    if ax < TUNNEL_PORTAL_X:
        cover = 66.0 * (1.0 - smoothstep(24.0, 34.0, dy))
        if cover > h:
            h = cover
    return h


def raw_height(x, y):
    h = terrain_core(x, y)
    h = apply_zones(x, y, h)
    h = tunnel_terrain(x, y, h)
    nr = norm_radius(x, y)
    h = carve_river(x, y, h, nr)
    return h


# ---------------------------------------------------------------------------
# Road flattening index (cut & fill under road splines)
# ---------------------------------------------------------------------------
def build_road_index():
    cell = 48.0
    idx = {}
    for r in S["roads"]:
        if not r["flatten"]:
            continue
        pts = r["pts"]
        fl = r["flags"]
        n = len(pts)
        segs = n if r["closed"] else n - 1
        hb = r["width"] * 0.62
        mg = hb + r["width"] * 1.2
        for i in range(segs):
            j = (i + 1) % n
            if fl[i] or fl[j]:
                continue
            a = pts[i]
            b = pts[j]
            seg = (a[0], a[1], a[2], b[0], b[1], b[2], hb, mg)
            x0 = int((min(a[0], b[0]) - mg) // cell)
            x1 = int((max(a[0], b[0]) + mg) // cell)
            y0 = int((min(a[1], b[1]) - mg) // cell)
            y1 = int((max(a[1], b[1]) + mg) // cell)
            for cx in range(x0, x1 + 1):
                for cy in range(y0, y1 + 1):
                    idx.setdefault((cx, cy), []).append(seg)
    S["road_idx"] = idx


def _nearest_seg(x, y):
    segs = S["road_idx"].get((int(x // 48.0), int(y // 48.0)))
    if not segs:
        return None
    best = None
    best_d = 1e9
    for s in segs:
        abx = s[3] - s[0]
        aby = s[4] - s[1]
        l2 = abx * abx + aby * aby
        if l2 < 1e-9:
            t = 0.0
        else:
            t = clamp(((x - s[0]) * abx + (y - s[1]) * aby) / l2, 0.0, 1.0)
        d = math.hypot(x - (s[0] + t * abx), y - (s[1] + t * aby))
        if d < best_d:
            best_d = d
            best = (s, t)
    return best_d, best[0], best[1]


def road_flatten(x, y, h):
    if abs(x) < 178.0 and abs(y - TUNNEL_Y) < 48.0:
        return h
    if river_dist(x, y) < 34.0:
        return h
    res = _nearest_seg(x, y)
    if res is None:
        return h
    d, s, t = res
    if d >= s[7]:
        return h
    rz = s[2] + t * (s[5] - s[2]) - 0.18
    if d <= s[6]:
        return rz
    k = smoothstep(s[6], s[7], d)
    return rz * (1.0 - k) + h * k


def road_distance(x, y):
    res = _nearest_seg(x, y)
    if res is None:
        return 1e9
    return res[0]


def final_height(x, y):
    return road_flatten(x, y, raw_height(x, y))


def ground_height(x, y):
    """Terrain height WITHOUT river carving and WITHOUT road cut/fill (used to lay out road profiles)."""
    return tunnel_terrain(x, y, apply_zones(x, y, terrain_core(x, y)))


# ---------------------------------------------------------------------------
# World definition: peaks, lakes, islets, biome regions, districts
# ---------------------------------------------------------------------------
def fit_rect(cx, cy, a, b, limit):
    for _ in range(30):
        ok = True
        for sx, sy in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
            if norm_radius(cx + sx * a, cy + sy * b) > limit:
                ok = False
                break
        if ok:
            break
        cx *= 0.97
        cy *= 0.97
        a *= 0.96
        b *= 0.96
    return cx, cy, a, b


def zone_mean(cx, cy, a, b, n=3):
    s = 0.0
    c = 0
    for i in range(-n, n + 1):
        for j in range(-n, n + 1):
            s += terrain_core(cx + a * i / n, cy + b * j / n)
            c += 1
    return s / c


def define_world(params):
    S.clear()
    S["seed"] = int(params["seed"])
    S["R"] = float(params["island_radius"])
    S["map"] = float(params["map_size"])
    S["res"] = int(params["terrain_res"])
    S["road_w"] = float(params["road_width"])
    S["tree_density"] = float(params.get("tree_density", 1.0))
    init_noise(S["seed"])
    _build_coast_tables()

    S["peaks"] = [
        # cx, cy, rx, ry, height, sharpness, ridged
        (0.0, 420.0, 720.0, 540.0, 150.0, 1.4, True),     # northern massif (tunnel peak)
        (480.0, 880.0, 400.0, 320.0, 105.0, 1.3, True),   # north-east range
        (-720.0, 640.0, 420.0, 360.0, 100.0, 1.3, True),  # north-west range
        (250.0, -350.0, 280.0, 240.0, 26.0, 1.2, False),  # central rolling hills
        (-300.0, 120.0, 260.0, 220.0, 22.0, 1.2, False),
    ]
    rx = river_x(295.0)
    S["lakes"] = [
        (rx, 295.0, 72.0, 62.0, 96.0),     # highland lake feeding the waterfall
        (560.0, -120.0, 170.0, 130.0, 5.5),  # large farmland lake
    ]
    S["desert"] = (-820.0, 150.0, 330.0, 260.0)
    S["jungle"] = (720.0, -700.0, 260.0, 230.0)

    S["islets"] = []
    for deg, sg, ih in ((-100, 70.0, 22.0), (-18, 55.0, 15.0), (35, 80.0, 30.0), (95, 60.0, 18.0),
                        (150, 75.0, 26.0), (-155, 50.0, 14.0), (-60, 45.0, 12.0)):
        th = math.radians(deg)
        rc = coast_radius(th)
        r = min(rc * 1.27, 1850.0)
        if r < rc * 1.17:
            continue
        S["islets"].append((r * math.cos(th), r * math.sin(th), sg, ih))

    S["zones"] = []
    S["districts"] = {}
    S["roads"] = []
    S["nodes"] = []

    def district(key, cx, cy, a, b, limit, ground, zmin, blend=50.0):
        cx, cy, a, b = fit_rect(cx, cy, a, b, limit)
        z = max(zmin, zone_mean(cx, cy, a, b))
        zn = add_zone("rect", cx, cy, a, b, z, blend, key, ground, True)
        S["districts"][key] = zn
        return zn

    district("downtown", -600.0, -480.0, 230.0, 190.0, 0.78, M_URBAN, 8.0)
    district("suburb1", -960.0, -200.0, 120.0, 190.0, 0.80, M_GRASS, 8.0)
    district("suburb2", -480.0, -820.0, 160.0, 90.0, 0.80, M_GRASS, 6.0)
    district("suburb3", 330.0, -850.0, 150.0, 110.0, 0.82, M_GRASS, 6.0)
    pc = coast_point(-60.0, 0.82)
    district("port", pc[0], pc[1], 150.0, 110.0, 0.93, M_URBAN, 3.5, 40.0)
    ac = coast_point(10.0, 0.62)
    district("airport", ac[0], ac[1], 140.0, 500.0, 0.85, M_GRASS, 6.0, 60.0)
    district("village1", 700.0, 420.0, 80.0, 70.0, 0.80, M_GRASS, 10.0, 30.0)
    district("village2", -420.0, -60.0, 75.0, 65.0, 0.80, M_GRASS, 10.0, 30.0)


# ---------------------------------------------------------------------------
# Road construction
# ---------------------------------------------------------------------------
def catmull(pts, closed, per=6):
    n = len(pts)
    out = []
    segs = n if closed else n - 1
    for i in range(segs):
        p0 = pts[(i - 1) % n] if (closed or i > 0) else pts[0]
        p1 = pts[i]
        p2 = pts[(i + 1) % n]
        p3 = pts[(i + 2) % n] if (closed or i + 2 < n) else pts[-1]
        for k in range(per):
            t = k / float(per)
            t2 = t * t
            t3 = t2 * t
            out.append((
                0.5 * (2 * p1[0] + (-p0[0] + p2[0]) * t + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2
                       + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3),
                0.5 * (2 * p1[1] + (-p0[1] + p2[1]) * t + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2
                       + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3),
            ))
    if not closed:
        out.append((pts[-1][0], pts[-1][1]))
    return out


def resample(poly, spacing, closed):
    pl = list(poly)
    if closed:
        pl.append(pl[0])
    cum = [0.0]
    for i in range(1, len(pl)):
        cum.append(cum[-1] + math.hypot(pl[i][0] - pl[i - 1][0], pl[i][1] - pl[i - 1][1]))
    total = cum[-1]
    n = max(2, int(round(total / spacing)))
    step = total / n
    out = []
    j = 0
    count = n if closed else n + 1
    for i in range(count):
        d = i * step
        while j < len(cum) - 2 and cum[j + 1] < d:
            j += 1
        seg = cum[j + 1] - cum[j]
        t = (d - cum[j]) / seg if seg > 1e-9 else 0.0
        out.append((pl[j][0] + (pl[j + 1][0] - pl[j][0]) * t, pl[j][1] + (pl[j + 1][1] - pl[j][1]) * t))
    return out


def smooth_z(z, k, passes, closed):
    n = len(z)
    for _ in range(passes):
        nz = [0.0] * n
        for i in range(n):
            s = 0.0
            c = 0
            for d in range(-k, k + 1):
                j = i + d
                if closed:
                    j %= n
                elif j < 0 or j >= n:
                    continue
                s += z[j]
                c += 1
            nz[i] = s / c
        z = nz
    return z


def grade_limit(z, ds, g):
    m = g * ds
    for i in range(1, len(z)):
        z[i] = clamp(z[i], z[i - 1] - m, z[i - 1] + m)
    for i in range(len(z) - 2, -1, -1):
        z[i] = clamp(z[i], z[i + 1] - m, z[i + 1] + m)
    return z


def make_road(name, ctrl, width, closed=False, flatten=True, spacing=14.0, smooth=90.0, pins=(),
              zfunc=None, per=6, kind="road", min_z=None):
    poly = catmull(ctrl, closed, per)
    pts = resample(poly, spacing, closed)
    n = len(pts)
    if zfunc is not None:
        z = zfunc(n, pts)
    else:
        z = [ground_height(x, y) + 0.3 for x, y in pts]
        if min_z is not None:
            z = [max(v, min_z) for v in z]
        k = max(1, int(smooth / spacing))
        z = smooth_z(z, k, 3, closed)
        for (px, py, pz, fr, rr) in pins:
            for i, (x, y) in enumerate(pts):
                d = math.hypot(x - px, y - py)
                w = 1.0 - smoothstep(fr, rr, d)
                if w > 0.0:
                    z[i] = lerp(z[i], pz, w)
        if not closed:
            z = grade_limit(z, spacing, 0.10)
    flags = [(z[i] - ground_height(pts[i][0], pts[i][1])) > VIADUCT_CLEARANCE for i in range(n)]
    road = {
        "name": name, "pts": [(pts[i][0], pts[i][1], z[i]) for i in range(n)], "width": width,
        "closed": closed, "flatten": flatten, "flags": flags, "kind": kind, "spacing": spacing,
    }
    S["roads"].append(road)
    return road


def road_by_name(name):
    for r in S["roads"]:
        if r["name"] == name:
            return r
    return None


def ring_point(deg, frac=0.85):
    return coast_point(deg, frac)


def route(p0, p1, bend=0.0, mids=2):
    dx = p1[0] - p0[0]
    dy = p1[1] - p0[1]
    L = math.hypot(dx, dy) or 1.0
    px = -dy / L
    py = dx / L
    out = [p0]
    for i in range(1, mids + 1):
        t = i / float(mids + 1)
        off = bend * math.sin(math.pi * t) * (1.0 if i % 2 else 0.6)
        out.append((p0[0] + dx * t + px * off, p0[1] + dy * t + py * off))
    out.append(p1)
    return out


def define_roads():
    W = S["road_w"]
    D = S["districts"]
    dt, s1, s2, s3 = D["downtown"], D["suburb1"], D["suburb2"], D["suburb3"]
    port, air, v1, v2 = D["port"], D["airport"], D["village1"], D["village2"]

    # 1) 360-degree coastal ring road
    ring_ctrl = [ring_point(d) for d in range(0, 360, 3)]
    make_road("coastalRingRoad", ring_ctrl, W, closed=True, spacing=18.0, smooth=180.0, per=4, min_z=3.0)

    # 2) Expressway: port -> interchange -> river bridge -> downtown
    jx, jy = 230.0, -650.0
    zj = ground_height(jx, jy) + 0.3
    exp_ctrl = [(port["cx"] - 40.0, port["cy"] + 60.0), (500.0, -860.0), (420.0, -720.0), (330.0, -660.0),
                (jx, jy), (120.0, -660.0), (-20.0, -690.0), (-80.0, -680.0), (-163.0, -680.0),
                (-250.0, -690.0), (-330.0, -620.0), (dt["cx"] + dt["a"] - 20.0, dt["cy"] - dt["b"] + 40.0)]
    make_road("expressway", exp_ctrl, 16.0, spacing=14.0, smooth=140.0, pins=[(jx, jy, zj, 80.0, 220.0)],
              kind="expressway", min_z=3.0)

    # 3) Switchback mountain highway: suburb3 -> overpass at interchange -> hairpins -> river gorge bridge -> west portal
    hwy_ctrl = [(250.0, -800.0), (jx, jy), (255.0, -520.0), (215.0, -400.0), (270.0, -300.0), (230.0, -210.0),
                (310.0, -130.0), (330.0, -40.0), (230.0, 10.0), (190.0, 60.0), (170.0, 95.0), (87.0, 92.0),
                (0.0, 95.0), (-100.0, 125.0), (-200.0, 150.0), (-290.0, 205.0), (-330.0, 280.0),
                (-260.0, 350.0), (-180.0, TUNNEL_Y)]
    make_road("mountainHighway", hwy_ctrl, W, spacing=12.0, smooth=110.0,
              pins=[(jx, jy, zj + 8.5, 60.0, 200.0), (-180.0, TUNNEL_Y, TUNNEL_Z, 40.0, 260.0)],
              kind="highway", per=8)
    S["junction"] = (jx, jy, zj)

    # 4) Tunnel approaches (+ connections to desert and airport)
    make_road("tunnelWestApproach", [(-540.0, 290.0), (-450.0, 330.0), (-350.0, 360.0), (-250.0, 375.0),
                                     (-180.0, TUNNEL_Y)], W, spacing=12.0, smooth=80.0,
              pins=[(-180.0, TUNNEL_Y, TUNNEL_Z, 60.0, 260.0)], kind="tunnel_approach", per=8)
    make_road("tunnelEastApproach", [(180.0, TUNNEL_Y), (250.0, 375.0), (350.0, 355.0), (460.0, 315.0),
                                     (555.0, 265.0)], W, spacing=12.0, smooth=80.0,
              pins=[(180.0, TUNNEL_Y, TUNNEL_Z, 60.0, 260.0)], kind="tunnel_approach", per=8)

    arrival = (air["cx"] - air["a"] - 10.0, air["cy"] + 40.0)
    make_road("airportRoad", [(555.0, 265.0), (640.0, 290.0), (740.0, 270.0), (820.0, 230.0), arrival],
              W, spacing=12.0, smooth=80.0, kind="connector", per=8)
    make_road("desertRoad", [ring_point(172.0), (-1010.0, 200.0), (-820.0, 150.0), (-680.0, 230.0),
                             (-540.0, 290.0)], W, spacing=14.0, smooth=100.0, kind="connector", per=8)

    # 5) Radial connectors district -> ring, and inter-district links (10 m wide)
    def radial(name, start, bend, frac=0.85):
        deg = math.degrees(math.atan2(start[1], start[0]))
        end = ring_point(deg, frac)
        make_road(name, route(start, end, bend, 2), 10.0, spacing=14.0, smooth=90.0, kind="connector", per=8)

    radial("Road_Downtown_Ring", (dt["cx"] - 80.0, dt["cy"] - dt["b"]), 60.0)
    radial("Road_S1_Ring", (s1["cx"] - s1["a"], s1["cy"] - 40.0), -40.0)
    radial("Road_S2_Ring", (s2["cx"] - 60.0, s2["cy"] - s2["b"]), 50.0)
    radial("Road_S3_Ring", (s3["cx"] + 20.0, s3["cy"] - s3["b"]), -40.0)
    radial("Road_Airport_Ring", (air["cx"] + 30.0, air["cy"] - air["b"]), 50.0)
    make_road("Road_Downtown_Village2", route((dt["cx"] + 60.0, dt["cy"] + dt["b"]), (v2["cx"] - 10.0, v2["cy"] - v2["b"]), 30.0, 2),
              10.0, spacing=14.0, smooth=90.0, kind="connector", per=8)
    make_road("Road_Village2_Desert", route((v2["cx"] - v2["a"], v2["cy"]), (-780.0, 130.0), -25.0, 2),
              10.0, spacing=14.0, smooth=90.0, kind="connector", per=8)
    make_road("Road_Suburb1_Downtown", route((s1["cx"] + s1["a"], s1["cy"] - 80.0), (dt["cx"] - dt["a"], dt["cy"] + 60.0), 20.0, 2),
              10.0, spacing=14.0, smooth=90.0, kind="connector", per=8)
    make_road("Road_Downtown_Suburb2", route((dt["cx"] - 30.0, dt["cy"] - dt["b"]), (s2["cx"] + 30.0, s2["cy"] + s2["b"]), 15.0, 1),
              10.0, spacing=14.0, smooth=90.0, kind="connector", per=8)
    make_road("Road_Village1_Spur", route((v1["cx"], v1["cy"] - v1["b"]), (705.0, 280.0), 10.0, 1),
              10.0, spacing=14.0, smooth=90.0, kind="connector", per=8)

    # 6) Cloverleaf interchange at J: loops connecting the expressway (ground) to the highway (overpass)
    ex = road_by_name("expressway")
    hw = road_by_name("mountainHighway")

    def tangent_at(road, px, py):
        best, bi = 1e18, 0
        for i, p in enumerate(road["pts"][:-1]):
            d = (p[0] - px) ** 2 + (p[1] - py) ** 2
            if d < best:
                best, bi = d, i
        a = road["pts"][bi]
        b = road["pts"][bi + 1]
        L = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
        return ((b[0] - a[0]) / L, (b[1] - a[1]) / L)

    u = tangent_at(ex, jx, jy)
    v = tangent_at(hw, jx, jy)
    L1 = 46.0
    c = 62.0
    for qi, (su, sv) in enumerate(((1, 1), (1, -1), (-1, 1), (-1, -1))):
        p0 = (jx + su * u[0] * L1, jy + su * u[1] * L1)
        p3 = (jx + sv * v[0] * L1, jy + sv * v[1] * L1)
        p1 = (p0[0] + su * u[0] * c, p0[1] + su * u[1] * c)
        p2 = (p3[0] + sv * v[0] * c, p3[1] + sv * v[1] * c)
        ctrl = []
        for k in range(13):
            t = k / 12.0
            mt = 1.0 - t
            ctrl.append((mt ** 3 * p0[0] + 3 * mt * mt * t * p1[0] + 3 * mt * t * t * p2[0] + t ** 3 * p3[0],
                         mt ** 3 * p0[1] + 3 * mt * mt * t * p1[1] + 3 * mt * t * t * p2[1] + t ** 3 * p3[1]))

        def zf(n, pts, _zj=zj):
            return [_zj + 8.5 * smoothstep(0.0, 1.0, i / float(n - 1)) for i in range(n)]
        make_road(f"Interchange_Ramp_{qi + 1}", ctrl, 9.0, spacing=8.0, zfunc=zf, per=3, kind="ramp")
    S["interchange_axes"] = (u, v)


def add_fuel_pad_zones():
    """Pick 5 fuel station spots along roads, flatten a pad under each (after roads exist)."""
    S["stations"] = []
    specs = [("coastalRingRoad", 0.31, 1.0), ("expressway", 0.28, 1.0), ("mountainHighway", 0.07, -1.0),
             ("airportRoad", 0.5, 1.0), ("Road_Downtown_Ring", 0.55, 1.0)]
    for rname, frac, side in specs:
        r = road_by_name(rname)
        if r is None:
            continue
        pts = r["pts"]
        i = int(frac * (len(pts) - 1))
        i = max(1, min(len(pts) - 2, i))
        a, b = pts[i - 1], pts[i + 1]
        L = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
        tx, ty = (b[0] - a[0]) / L, (b[1] - a[1]) / L
        nx, ny = -ty * side, tx * side
        off = r["width"] * 0.5 + 24.0
        cx, cy = pts[i][0] + nx * off, pts[i][1] + ny * off
        z = pts[i][2] - 0.05
        yaw = math.atan2(ty, tx)
        if river_dist(cx, cy) < 80.0 or in_lake(cx, cy, 1.6) or norm_radius(cx, cy) > 0.97:
            continue
        add_zone("ellipse", cx, cy, 34.0, 34.0, z, 22.0, f"Fuel_{len(S['stations']) + 1}", M_URBAN, True)
        S["stations"].append({"cx": cx, "cy": cy, "z": z, "yaw": yaw, "tx": tx, "ty": ty, "nx": nx, "ny": ny,
                              "road_x": pts[i][0], "road_y": pts[i][1], "road": rname})


def add_field_zones():
    """Ground-only farmland patches (no terrain flattening) around the central lake."""
    rng = random.Random(S["seed"] + 5)
    S["fields"] = []
    kinds = [M_WHEAT, M_GREEN, M_PLOWED, M_WHEAT, M_GREEN]
    lake = S["lakes"][1]
    gx = 300.0
    while gx < 880.0:
        gy = -520.0
        while gy < 220.0:
            cx = gx + rng.uniform(-14.0, 14.0)
            cy = gy + rng.uniform(-14.0, 14.0)
            a = rng.uniform(62.0, 72.0)
            b = rng.uniform(46.0, 54.0)
            gy += 108.0
            if math.hypot((cx - lake[0]) / (lake[2] * 1.45), (cy - lake[1]) / (lake[3] * 1.45)) < 1.0:
                continue
            if norm_radius(cx, cy) > 0.74 or river_dist(cx, cy) < 90.0:
                continue
            if zone_max_mask(cx, cy) > 0.02 or jungle_mask(cx, cy) > 0.25 or desert_mask(cx, cy) > 0.1:
                continue
            if cy > 120.0 and cx > 780.0:
                continue
            rd = None
            for rname in ("mountainHighway", "airportRoad", "expressway"):
                r = road_by_name(rname)
                for p in r["pts"][::3]:
                    if math.hypot(p[0] - cx, p[1] - cy) < a + 20.0:
                        rd = True
                        break
                if rd:
                    break
            if rd:
                continue
            g = rng.choice(kinds)
            zn = add_zone("rect", cx, cy, a, b, None, 1.0, f"Field_{len(S['fields'])}", g, False)
            S["fields"].append(zn)
        gx += 150.0


# ---------------------------------------------------------------------------
# Materials (reused by name)
# ---------------------------------------------------------------------------
MAT_DEFS = {
    # key: (name, rgb, roughness, metallic, (emission rgb, strength) or None)
    "grass": ("Mat_Terrain_Grass", (0.20, 0.40, 0.14), 0.9, 0.0, None),
    "sand": ("Mat_Terrain_Sand", (0.82, 0.75, 0.55), 0.9, 0.0, None),
    "rock": ("Mat_Terrain_Rock", (0.36, 0.34, 0.32), 0.95, 0.0, None),
    "snow": ("Mat_Terrain_Snow", (0.93, 0.95, 0.98), 0.7, 0.0, None),
    "desert": ("Mat_Terrain_Desert", (0.72, 0.48, 0.28), 0.95, 0.0, None),
    "jungle": ("Mat_Terrain_Jungle", (0.06, 0.26, 0.08), 0.9, 0.0, None),
    "wheat": ("Mat_Terrain_Wheat", (0.78, 0.66, 0.25), 0.9, 0.0, None),
    "green_field": ("Mat_Terrain_GreenField", (0.30, 0.55, 0.18), 0.9, 0.0, None),
    "plowed": ("Mat_Terrain_Plowed", (0.33, 0.22, 0.13), 0.95, 0.0, None),
    "urban": ("Mat_Terrain_Urban", (0.40, 0.40, 0.41), 0.9, 0.0, None),
    "sea": ("Mat_Ocean_Water", (0.03, 0.26, 0.46), 0.12, 0.0, None),
    "river": ("Mat_River_Water", (0.08, 0.45, 0.62), 0.10, 0.0, None),
    "foam": ("Mat_Waterfall_Foam", (0.75, 0.9, 0.97), 0.2, 0.0, ((0.65, 0.85, 0.95), 0.35)),
    "asphalt": ("Mat_Road_Asphalt", (0.13, 0.13, 0.15), 0.8, 0.0, None),
    "concrete": ("Mat_Concrete", (0.62, 0.63, 0.61), 0.85, 0.0, None),
    "dark_concrete": ("Mat_Concrete_Dark", (0.36, 0.37, 0.38), 0.85, 0.0, None),
    "steel": ("Mat_Guardrail_Steel", (0.70, 0.73, 0.76), 0.35, 0.85, None),
    "line_yellow": ("Mat_Line_Yellow", (0.95, 0.78, 0.10), 0.6, 0.0, None),
    "line_white": ("Mat_Line_White", (0.92, 0.92, 0.90), 0.6, 0.0, None),
    "glass_blue": ("Mat_Glass_Blue", (0.16, 0.42, 0.66), 0.08, 0.5, None),
    "glass_dark": ("Mat_Glass_Dark", (0.07, 0.12, 0.18), 0.08, 0.6, None),
    "stucco_a": ("Mat_Stucco_Cream", (0.92, 0.85, 0.72), 0.8, 0.0, None),
    "stucco_b": ("Mat_Stucco_Peach", (0.88, 0.64, 0.52), 0.8, 0.0, None),
    "stucco_c": ("Mat_Stucco_White", (0.93, 0.93, 0.91), 0.8, 0.0, None),
    "roof_tile": ("Mat_Roof_Terracotta", (0.62, 0.24, 0.13), 0.8, 0.0, None),
    "roof_dark": ("Mat_Roof_Slate", (0.18, 0.19, 0.22), 0.8, 0.0, None),
    "barn_red": ("Mat_Barn_Red", (0.55, 0.10, 0.08), 0.85, 0.0, None),
    "canopy": ("Mat_Fuel_Canopy", (0.85, 0.16, 0.12), 0.4, 0.0, None),
    "metal": ("Mat_Hangar_Metal", (0.58, 0.60, 0.63), 0.45, 0.7, None),
    "crane": ("Mat_Port_Crane", (0.92, 0.70, 0.08), 0.5, 0.2, None),
    "cont_a": ("Mat_Container_Red", (0.60, 0.12, 0.10), 0.6, 0.2, None),
    "cont_b": ("Mat_Container_Blue", (0.10, 0.22, 0.55), 0.6, 0.2, None),
    "cont_c": ("Mat_Container_Green", (0.12, 0.40, 0.20), 0.6, 0.2, None),
    "cont_d": ("Mat_Container_Orange", (0.85, 0.42, 0.08), 0.6, 0.2, None),
    "cont_e": ("Mat_Container_Gray", (0.55, 0.56, 0.58), 0.6, 0.2, None),
    "trunk": ("Mat_Tree_Trunk", (0.30, 0.20, 0.11), 0.9, 0.0, None),
    "crown_broad": ("Mat_Tree_Crown_Broad", (0.16, 0.40, 0.14), 0.8, 0.0, None),
    "crown_pine": ("Mat_Tree_Crown_Pine", (0.07, 0.25, 0.14), 0.8, 0.0, None),
    "crown_jungle": ("Mat_Tree_Crown_Jungle", (0.05, 0.32, 0.08), 0.8, 0.0, None),
    "crown_palm": ("Mat_Tree_Crown_Palm", (0.22, 0.48, 0.12), 0.8, 0.0, None),
    "cactus": ("Mat_Cactus", (0.20, 0.42, 0.18), 0.8, 0.0, None),
    "vault": ("Mat_Tunnel_Vault", (0.38, 0.40, 0.42), 0.85, 0.0, None),
    "led": ("Mat_Tunnel_LED", (0.98, 0.95, 0.82), 0.1, 0.0, ((1.0, 0.96, 0.84), 8.0)),
}
TERRAIN_KEYS = ["grass", "sand", "rock", "snow", "desert", "jungle", "wheat", "green_field", "plowed", "urban"]
MATS = {}


def init_materials():
    for key, (name, col, rough, metal, emis) in MAT_DEFS.items():
        mat = bpy.data.materials.get(name)
        if mat is None:
            mat = bpy.data.materials.new(name=name)
            mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (col[0], col[1], col[2], 1.0)
            bsdf.inputs["Roughness"].default_value = rough
            bsdf.inputs["Metallic"].default_value = metal
            if emis is not None:
                ec, es = emis
                sock = "Emission Color" if "Emission Color" in bsdf.inputs else "Emission"
                bsdf.inputs[sock].default_value = (ec[0], ec[1], ec[2], 1.0)
                if "Emission Strength" in bsdf.inputs:
                    bsdf.inputs["Emission Strength"].default_value = es
        mat.diffuse_color = (col[0], col[1], col[2], 1.0)
        MATS[key] = mat
    return MATS


# ---------------------------------------------------------------------------
# Collections (non-destructive rebuild)
# ---------------------------------------------------------------------------
def _purge_collection_objects(col):
    for obj in list(col.objects):
        mesh_data = obj.data if obj.type == 'MESH' else None
        bpy.data.objects.remove(obj, do_unlink=True)
        if mesh_data is not None and mesh_data.users == 0:
            bpy.data.meshes.remove(mesh_data)


def setup_collections(locked_collections=None, only_collections=None):
    locked_collections = locked_collections or []
    scene_root = bpy.context.scene.collection
    for obj in list(scene_root.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for existing in list(scene_root.children):
        if existing.name not in COLLECTION_NAMES and existing.name not in locked_collections:
            _purge_collection_objects(existing)
            scene_root.children.unlink(existing)
            if existing.users == 0:
                bpy.data.collections.remove(existing)
    out = {}
    for name in COLLECTION_NAMES:
        col = bpy.data.collections.get(name)
        if col is None:
            col = bpy.data.collections.new(name)
        if name not in scene_root.children:
            scene_root.children.link(col)
        rebuild = name not in locked_collections
        if only_collections:
            rebuild = rebuild and (name in only_collections)
        if rebuild:
            _purge_collection_objects(col)
        out[name] = (col, rebuild)
    return out


# ---------------------------------------------------------------------------
# Geometry helpers (all write into bmesh accumulators)
# ---------------------------------------------------------------------------
def make_obj(name, bm, mat_key, col, smooth=False):
    if len(bm.verts) == 0:
        bm.free()
        return None
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    me = bpy.data.meshes.new(name + "_Mesh")
    bm.to_mesh(me)
    bm.free()
    if smooth:
        me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))
    obj = bpy.data.objects.new(name, me)
    if mat_key is not None:
        me.materials.append(MATS[mat_key])
    col.objects.link(obj)
    return obj


class Acc:
    def __init__(self, suffix=""):
        self.d = {}
        self.suffix = suffix

    def bm(self, prefix, mkey):
        k = (prefix, mkey)
        if k not in self.d:
            self.d[k] = bmesh.new()
        return self.d[k]

    def flush(self, col):
        for (prefix, mkey), bm in self.d.items():
            make_obj(f"{prefix}_{mkey}{self.suffix}", bm, mkey, col)
        self.d.clear()


def box(bm, cx, cy, z0, sx, sy, sz, yaw=0.0, bottom=False):
    c = math.cos(yaw)
    s = math.sin(yaw)
    hx = sx * 0.5
    hy = sy * 0.5
    vs = []
    for z in (z0, z0 + sz):
        for lx, ly in ((-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)):
            vs.append(bm.verts.new((cx + lx * c - ly * s, cy + lx * s + ly * c, z)))
    f = bm.faces.new
    f((vs[4], vs[5], vs[6], vs[7]))
    f((vs[0], vs[1], vs[5], vs[4]))
    f((vs[1], vs[2], vs[6], vs[5]))
    f((vs[2], vs[3], vs[7], vs[6]))
    f((vs[3], vs[0], vs[4], vs[7]))
    if bottom:
        f((vs[0], vs[3], vs[2], vs[1]))


def gable(bm, cx, cy, z0, sx, sy, rh, yaw=0.0):
    c = math.cos(yaw)
    s = math.sin(yaw)
    hx = sx * 0.5
    hy = sy * 0.5

    def w(lx, ly, z):
        return bm.verts.new((cx + lx * c - ly * s, cy + lx * s + ly * c, z))
    b0, b1, b2, b3 = w(-hx, -hy, z0), w(hx, -hy, z0), w(hx, hy, z0), w(-hx, hy, z0)
    r0, r1 = w(-hx, 0, z0 + rh), w(hx, 0, z0 + rh)
    f = bm.faces.new
    f((b0, b1, r1, r0))
    f((b2, b3, r0, r1))
    f((b1, b2, r1))
    f((b3, b0, r0))
    f((b0, b3, b2, b1))


def pyramid(bm, cx, cy, z0, r, h, sides=4, yaw=0.0):
    apex = bm.verts.new((cx, cy, z0 + h))
    ring = [bm.verts.new((cx + r * math.cos(yaw + 2 * math.pi * i / sides),
                          cy + r * math.sin(yaw + 2 * math.pi * i / sides), z0)) for i in range(sides)]
    for i in range(sides):
        bm.faces.new((ring[i], ring[(i + 1) % sides], apex))
    bm.faces.new(list(reversed(ring)))


def cyl(bm, cx, cy, z0, r, h, sides=8):
    lo = [bm.verts.new((cx + r * math.cos(2 * math.pi * i / sides), cy + r * math.sin(2 * math.pi * i / sides), z0))
          for i in range(sides)]
    hi = [bm.verts.new((cx + r * math.cos(2 * math.pi * i / sides), cy + r * math.sin(2 * math.pi * i / sides), z0 + h))
          for i in range(sides)]
    for i in range(sides):
        j = (i + 1) % sides
        bm.faces.new((lo[i], lo[j], hi[j], hi[i]))
    bm.faces.new(hi)


def strip(bm, x0, y0, x1, y1, w, z, z1=None):
    dx = x1 - x0
    dy = y1 - y0
    L = math.hypot(dx, dy)
    if L < 1e-6:
        return
    nx = -dy / L * w * 0.5
    ny = dx / L * w * 0.5
    if z1 is None:
        z1 = z
    bm.faces.new((bm.verts.new((x0 - nx, y0 - ny, z)), bm.verts.new((x1 - nx, y1 - ny, z1)),
                  bm.verts.new((x1 + nx, y1 + ny, z1)), bm.verts.new((x0 + nx, y0 + ny, z))))


def beam(bm, p, q, w, h, zoff=0.0):
    dx = q[0] - p[0]
    dy = q[1] - p[1]
    L = math.hypot(dx, dy)
    if L < 1e-6:
        return
    box(bm, (p[0] + q[0]) * 0.5, (p[1] + q[1]) * 0.5, (p[2] + q[2]) * 0.5 + zoff, L + 0.25, w, h,
        yaw=math.atan2(dy, dx))


def ribbon(bm, pts, width, thick, closed, zoff=0.0, widths=None):
    """Extruded road ribbon through (x,y,z) points. Returns nothing; closed loops wrap."""
    n = len(pts)
    TL, TR, BL, BR = [], [], [], []
    for i in range(n):
        p = pts[i]
        if closed:
            a = pts[(i - 1) % n]
            b = pts[(i + 1) % n]
        else:
            a = pts[max(0, i - 1)]
            b = pts[min(n - 1, i + 1)]
        tx = b[0] - a[0]
        ty = b[1] - a[1]
        L = math.hypot(tx, ty)
        if L < 1e-6:
            tx, ty, L = 1.0, 0.0, 1.0
        tx /= L
        ty /= L
        hw = (widths[i] if widths else width) * 0.5
        sx, sy = -ty * hw, tx * hw
        zt = p[2] + zoff
        zb = zt - thick
        TL.append(bm.verts.new((p[0] - sx, p[1] - sy, zt)))
        TR.append(bm.verts.new((p[0] + sx, p[1] + sy, zt)))
        BL.append(bm.verts.new((p[0] - sx, p[1] - sy, zb)))
        BR.append(bm.verts.new((p[0] + sx, p[1] + sy, zb)))
    segs = n if closed else n - 1
    for i in range(segs):
        j = (i + 1) % n
        try:
            bm.faces.new((TL[i], TR[i], TR[j], TL[j]))
            bm.faces.new((BR[i], BL[i], BL[j], BR[j]))
            bm.faces.new((BL[i], TL[i], TL[j], BL[j]))
            bm.faces.new((TR[i], BR[i], BR[j], TR[j]))
        except ValueError:
            pass
    if not closed and n >= 2:
        try:
            bm.faces.new((BL[0], BR[0], TR[0], TL[0]))
            bm.faces.new((TL[-1], TR[-1], BR[-1], BL[-1]))
        except ValueError:
            pass


def dashed_line(bm, pts, z_off, closed, w=0.3):
    n = len(pts)
    segs = n if closed else n - 1
    for i in range(0, segs, 2):
        a = pts[i]
        b = pts[(i + 1) % n]
        strip(bm, a[0], a[1], b[0], b[1], w, a[2] + z_off, b[2] + z_off)


def road_markings(road, col):
    bm = bmesh.new()
    dashed_line(bm, road["pts"], 0.16, road["closed"])
    make_obj(f"{road['name']}_Lane_Markings", bm, "line_yellow", col)


def ground_min(cx, cy, r):
    m = 1e9
    for dx, dy in ((0, 0), (r, 0), (-r, 0), (0, r), (0, -r), (r, r), (-r, -r)):
        m = min(m, final_height(cx + dx, cy + dy))
    return m


# ---------------------------------------------------------------------------
# 01  Terrain tiles (+ BMesh portal cutouts) and ocean
# ---------------------------------------------------------------------------
def pick_material(x, y, h, nz):
    g = zone_ground(x, y)
    if g is not None:
        return g
    th = math.atan2(y, x)
    nr = math.hypot(x, y) / coast_radius(th)
    cw = cliff_weight(th)
    if h < 0.3:
        return M_SAND
    if nz < 0.66:
        return M_ROCK
    if nr > 0.9 and cw > 0.45 and h > 0.5:
        return M_ROCK if (nz < 0.9 or h > 6.0) else M_SAND
    if desert_mask(x, y) > 0.35:
        return M_DESERT if nz > 0.8 else M_ROCK
    if h > 128.0 + 10.0 * n2(x, y, 0.02, 3.3):
        return M_SNOW if nz > 0.62 else M_ROCK
    if h < 3.4 and cw < 0.5:
        return M_SAND
    if jungle_mask(x, y) > 0.4:
        return M_JUNGLE
    if nz < 0.8 and h > 35.0:
        return M_ROCK
    return M_GRASS


def build_collection_01(col):
    res = S["res"]
    half = S["map"] * 0.5
    step = S["map"] / (res - 1)
    t0 = time.time()
    H = []
    for iy in range(res):
        y = -half + iy * step
        row = [final_height(-half + ix * step, y) for ix in range(res)]
        H.append(row)
        if iy % 80 == 0:
            log(f"  heightfield row {iy}/{res} ({time.time() - t0:.0f}s)")
    log(f"  heightfield done in {time.time() - t0:.0f}s")

    cells = res - 1
    T = 8
    per = int(math.ceil(cells / float(T)))
    skipped = 0
    tris = 0
    for ty in range(T):
        for tx in range(T):
            ix0, iy0 = tx * per, ty * per
            ix1, iy1 = min(cells, ix0 + per), min(cells, iy0 + per)
            if ix1 <= ix0 or iy1 <= iy0:
                continue
            w = ix1 - ix0 + 1
            verts = []
            normals = []
            for iy in range(iy0, iy1 + 1):
                for ix in range(ix0, ix1 + 1):
                    verts.append((-half + ix * step, -half + iy * step, H[iy][ix]))
                    xl = H[iy][max(ix - 1, 0)]
                    xr = H[iy][min(ix + 1, res - 1)]
                    yd = H[max(iy - 1, 0)][ix]
                    yu = H[min(iy + 1, res - 1)][ix]
                    nx = (xl - xr) / (2.0 * step)
                    ny = (yd - yu) / (2.0 * step)
                    inv = 1.0 / math.sqrt(nx * nx + ny * ny + 1.0)
                    normals.append((nx * inv, ny * inv, inv))
            faces = []
            mats = []
            for iy in range(iy0, iy1):
                for ix in range(ix0, ix1):
                    cx = -half + (ix + 0.5) * step
                    cy = -half + (iy + 0.5) * step
                    # BMesh-style face cutouts at both tunnel portals so vehicles can drive straight through
                    if abs(cy - TUNNEL_Y) <= 11.0 and abs(abs(cx) - TUNNEL_PORTAL_X) <= 11.0:
                        skipped += 1
                        continue
                    h00, h10 = H[iy][ix], H[iy][ix + 1]
                    h01, h11 = H[iy + 1][ix], H[iy + 1][ix + 1]
                    dzx = ((h10 + h11) - (h00 + h01)) / (2.0 * step)
                    dzy = ((h01 + h11) - (h00 + h10)) / (2.0 * step)
                    nz = 1.0 / math.sqrt(1.0 + dzx * dzx + dzy * dzy)
                    mats.append(pick_material(cx, cy, (h00 + h10 + h01 + h11) * 0.25, nz))
                    a = (iy - iy0) * w + (ix - ix0)
                    faces.append((a, a + 1, a + 1 + w, a + w))
            if not faces:
                continue
            me = bpy.data.meshes.new(f"Island_Terrain_Tile_{tx}_{ty}_Mesh")
            me.from_pydata(verts, [], faces)
            me.update()
            for k in TERRAIN_KEYS:
                me.materials.append(MATS[k])
            me.polygons.foreach_set("material_index", mats)
            me.polygons.foreach_set("use_smooth", [True] * len(faces))
            try:
                me.normals_split_custom_set_from_vertices(normals)
            except Exception as ex:
                if tx == 0 and ty == 0:
                    log(f"  custom normals unavailable ({ex}); using Blender smooth normals")
            obj = bpy.data.objects.new(f"Island_Terrain_Tile_{tx}_{ty}", me)
            col.objects.link(obj)
            tris += len(faces)
    log(f"  terrain: {T}x{T} tiles, {tris} quads, {skipped} portal cutout faces removed")

    bm = bmesh.new()
    sh = S["map"] * 0.75
    bm.faces.new((bm.verts.new((-sh, -sh, 0.0)), bm.verts.new((sh, -sh, 0.0)),
                  bm.verts.new((sh, sh, 0.0)), bm.verts.new((-sh, sh, 0.0))))
    make_obj("Ocean_Water_Sea", bm, "sea", col)


# ---------------------------------------------------------------------------
# Bridges, rails, road helper builders
# ---------------------------------------------------------------------------
def bridge_spans(road, thr=None):
    thr = VIADUCT_CLEARANCE if thr is None else thr
    pts = road["pts"]
    n = len(pts)
    clear = [p[2] - final_height(p[0], p[1]) for p in pts]
    spans = []
    i = 0
    while i < n:
        if clear[i] > thr:
            j = i
            while j + 1 < n and clear[j + 1] > thr:
                j += 1
            a = max(0, i - 1)
            b = min(n - 1, j + 1)
            if b - a >= 2:
                spans.append((a, b))
            i = j + 1
        else:
            i += 1
    return spans, clear


def build_road_bridges(road, col, bm_deck, bm_piers, bm_rail):
    spans, clear = bridge_spans(road)
    W = road["width"]
    count = 0
    for (a, b) in spans:
        seg = road["pts"][a:b + 1]
        ribbon(bm_deck, seg, W + 2.4, 1.5, False, zoff=-0.15)
        L_off = W * 0.5 + 0.9
        n = len(seg)
        for i in range(n - 1):
            p, q = seg[i], seg[i + 1]
            dx, dy = q[0] - p[0], q[1] - p[1]
            L = math.hypot(dx, dy) or 1.0
            nx, ny = -dy / L, dx / L
            for sgn in (-1.0, 1.0):
                beam(bm_rail, (p[0] + nx * L_off * sgn, p[1] + ny * L_off * sgn, p[2]),
                     (q[0] + nx * L_off * sgn, q[1] + ny * L_off * sgn, q[2]), 0.35, 1.1, zoff=0.1)
        step = max(1, int(round(28.0 / road["spacing"])))
        for i in range(1, n - 1, step):
            p = seg[i]
            idx = a + i
            if clear[idx] < 4.0:
                continue
            q = seg[min(n - 1, i + 1)]
            o = seg[max(0, i - 1)]
            yaw = math.atan2(q[1] - o[1], q[0] - o[0])
            nx, ny = -math.sin(yaw), math.cos(yaw)
            base = min(final_height(p[0] + nx * 3.4, p[1] + ny * 3.4), final_height(p[0] - nx * 3.4, p[1] - ny * 3.4),
                       final_height(p[0], p[1])) - 1.0
            height = p[2] - 1.2 - base
            if height < 1.5:
                continue
            for sgn in (-1.0, 1.0):
                box(bm_piers, p[0] + nx * 3.4 * sgn, p[1] + ny * 3.4 * sgn, base, 1.9, 1.9, height, yaw=yaw)
            box(bm_piers, p[0], p[1], p[2] - 2.4, 2.2, W + 2.2, 1.2, yaw=yaw)
        count += 1
    return count


def cliff_guardrails(road, bm_rail, offset_out=True):
    pts = road["pts"]
    n = len(pts)
    closed = road["closed"]
    W = road["width"]
    segs = n if closed else n - 1
    for i in range(segs):
        p, q = pts[i], pts[(i + 1) % n]
        dx, dy = q[0] - p[0], q[1] - p[1]
        L = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / L, dx / L
        for sgn in (-1.0, 1.0):
            ox = p[0] + nx * (W * 0.5 + 1.0) * sgn
            oy = p[1] + ny * (W * 0.5 + 1.0) * sgn
            drop = p[2] - final_height(p[0] + nx * (W * 0.5 + 7.0) * sgn, p[1] + ny * (W * 0.5 + 7.0) * sgn)
            if drop > 3.5 and (p[2] - final_height(p[0], p[1])) < VIADUCT_CLEARANCE:
                qx = q[0] + nx * (W * 0.5 + 1.0) * sgn
                qy = q[1] + ny * (W * 0.5 + 1.0) * sgn
                beam(bm_rail, (ox, oy, p[2]), (qx, qy, q[2]), 0.3, 0.55, zoff=0.45)
                if i % 3 == 0:
                    box(bm_rail, ox, oy, p[2] + 0.1, 0.22, 0.22, 0.95)


def ribbon_obj(road, col, mkey="asphalt", thick=0.5, zoff=0.12, name=None):
    bm = bmesh.new()
    ribbon(bm, road["pts"], road["width"], thick, road["closed"], zoff=zoff)
    make_obj(name or f"{road['name']}_Road", bm, mkey, col)


# ---------------------------------------------------------------------------
# District street grids / layouts
# ---------------------------------------------------------------------------
def district_layout(zn, block, street):
    pitch = block + street
    cols = max(1, int((2 * zn["a"] - street) // pitch))
    rows = max(1, int((2 * zn["b"] - street) // pitch))
    x0 = zn["cx"] - cols * pitch * 0.5
    y0 = zn["cy"] - rows * pitch * 0.5
    cells = [(x0 + (i + 0.5) * pitch, y0 + (j + 0.5) * pitch, i, j) for i in range(cols) for j in range(rows)]
    xs = [x0 + i * pitch for i in range(cols + 1)]
    ys = [y0 + j * pitch for j in range(rows + 1)]
    return cells, xs, ys


def build_streets(zn, name, block, street, col):
    cells, xs, ys = district_layout(zn, block, street)
    bm = bmesh.new()
    bml = bmesh.new()
    z = zn["z"] + 0.10
    for x in xs:
        strip(bm, x, ys[0] - street * 0.5, x, ys[-1] + street * 0.5, street, z)
        strip(bml, x, ys[0], x, ys[-1], 0.25, z + 0.03)
    for y in ys:
        strip(bm, xs[0] - street * 0.5, y, xs[-1] + street * 0.5, y, street, z)
        strip(bml, xs[0], y, xs[-1], y, 0.25, z + 0.03)
    make_obj(f"{name}_Street_Road", bm, "asphalt", col)
    make_obj(f"{name}_Lane_Markings", bml, "line_yellow", col)
    for x in xs:
        for y in ys:
            S["nodes"].append({"id": f"{name}_{len(S['nodes'])}", "position": [round(x, 2), round(y, 2), round(z, 2)]})
    return cells


# ---------------------------------------------------------------------------
# 02  Coastal ring road, district streets, connector roads
# ---------------------------------------------------------------------------
def build_collection_02(col):
    ring = road_by_name("coastalRingRoad")
    ribbon_obj(ring, col)
    road_markings(ring, col)
    bm_rail = bmesh.new()
    cliff_guardrails(ring, bm_rail)
    make_obj("Coastal_Cliff_Guardrail_Steel", bm_rail, "steel", col)

    S["cells"] = {}
    D = S["districts"]
    S["cells"]["downtown"] = build_streets(D["downtown"], "Downtown", 54.0, 16.0, col)
    S["cells"]["suburb1"] = build_streets(D["suburb1"], "Suburb1", 40.0, 12.0, col)
    S["cells"]["suburb2"] = build_streets(D["suburb2"], "Suburb2", 40.0, 12.0, col)
    S["cells"]["suburb3"] = build_streets(D["suburb3"], "Suburb3", 40.0, 12.0, col)
    for key, nm in (("village1", "Village1"), ("village2", "Village2")):
        zn = D[key]
        bm = bmesh.new()
        z = zn["z"] + 0.10
        strip(bm, zn["cx"] - zn["a"], zn["cy"], zn["cx"] + zn["a"], zn["cy"], 9.0, z)
        strip(bm, zn["cx"], zn["cy"] - zn["b"], zn["cx"], zn["cy"] + zn["b"], 8.0, z)
        make_obj(f"{nm}_Main_Road", bm, "asphalt", col)
        S["nodes"].append({"id": f"{nm}_center", "position": [round(zn["cx"], 2), round(zn["cy"], 2), round(z, 2)]})

    for r in S["roads"]:
        if r["kind"] == "connector":
            ribbon_obj(r, col)
            road_markings(r, col)
            bm_r = bmesh.new()
            cliff_guardrails(r, bm_r)
            make_obj(f"{r['name']}_Guardrail_Steel", bm_r, "steel", col)


# ---------------------------------------------------------------------------
# 03  Highway, expressway, interchange ramps, bridges over gorge/river
# ---------------------------------------------------------------------------
def build_collection_03(col):
    for r in S["roads"]:
        if r["kind"] in ("highway", "expressway", "ramp"):
            if r["kind"] == "ramp":
                nm = r["name"] + "_Road"
            else:
                nm = {"highway": "Mountain_Switchback_Hwy", "expressway": "Expressway_Road"}[r["kind"]]
            ribbon_obj(r, col, name=nm, thick=0.6 if r["kind"] != "ramp" else 1.2)
            if r["kind"] != "ramp":
                road_markings(r, col)
            bm_rail = bmesh.new()
            cliff_guardrails(r, bm_rail)
            make_obj(f"{r['name']}_Guardrail_Steel", bm_rail, "steel", col)

    bm_deck = bmesh.new()
    bm_piers = bmesh.new()
    bm_rail = bmesh.new()
    total = 0
    for r in S["roads"]:
        if r["kind"] in ("tunnel_approach",):
            continue
        k = build_road_bridges(r, col, bm_deck, bm_piers, bm_rail)
        if k:
            log(f"  {k} bridge span(s) generated on {r['name']}")
        total += k
    make_obj("Gorge_Bridge_Deck", bm_deck, "concrete", col)
    make_obj("Gorge_Bridge_Piers", bm_piers, "concrete", col)
    make_obj("Bridge_Parapet_Steel", bm_rail, "steel", col)
    log(f"  total bridge spans: {total}")


# ---------------------------------------------------------------------------
# 04  Highland lake, 79 m waterfall, plunge pool, river, farmland lake
# ---------------------------------------------------------------------------
def ellipse_fan(bm, cx, cy, rx, ry, z, segs=40):
    c = bm.verts.new((cx, cy, z))
    ring = [bm.verts.new((cx + rx * math.cos(2 * math.pi * i / segs), cy + ry * math.sin(2 * math.pi * i / segs), z))
            for i in range(segs)]
    for i in range(segs):
        bm.faces.new((c, ring[i], ring[(i + 1) % segs]))


def build_collection_04(col):
    lk = S["lakes"][0]
    bm = bmesh.new()
    ellipse_fan(bm, lk[0], lk[1], lk[2] * 1.0, lk[3] * 1.0, lk[4])
    make_obj("Highland_Lake_Water", bm, "river", col)

    # 79 m waterfall: lip at 96 m (y=225) down to the plunge pool at 17 m
    bm = bmesh.new()
    pts = []
    y = 232.0
    while y >= 186.0:
        z = river_bed(y) + 0.9
        pts.append((river_x(y), y, z))
        y -= 3.0
    pts[-1] = (pts[-1][0], pts[-1][1], 17.0)
    ribbon(bm, pts, 24.0, 0.5, False)
    make_obj("Waterfall_79m_Cascade_Water", bm, "foam", col)

    bm = bmesh.new()
    ellipse_fan(bm, river_x(182.0), 182.0, 40.0, 34.0, 17.0, 32)
    make_obj("Waterfall_Plunge_Pool_Water", bm, "river", col)

    # winding river from pool to the sea
    pts = []
    widths = []
    y = 150.0
    while y > -1860.0:
        x = river_x(y)
        if norm_radius(x, y) > 1.0:
            break
        hw = lerp(24.0, 34.0, clamp((210.0 - y) / 1500.0, 0.0, 1.0))
        pts.append((x, y, max(0.3, river_bed(y) + 1.8)))
        widths.append(hw * 1.1)
        y -= 20.0
    bm = bmesh.new()
    ribbon(bm, pts, 0.0, 0.5, False, widths=widths)
    make_obj("Winding_River_Gorge_Water", bm, "river", col)

    lk = S["lakes"][1]
    bm = bmesh.new()
    ellipse_fan(bm, lk[0], lk[1], lk[2] * 0.98, lk[3] * 0.98, lk[4], 48)
    make_obj("Farmland_Lake_Water", bm, "river", col)


# ---------------------------------------------------------------------------
# 05  Towns, resorts, villages, farms, port, airport, fuel stations
# ---------------------------------------------------------------------------
def rnd(i, j, salt=0):
    return (hash2(i, j, S["seed"] + salt) & 0xFFFF) / 65535.0


STUCCO = ["stucco_a", "stucco_b", "stucco_c"]


def build_skyscraper(acc, prefix, cx, cy, z0, block, height, r):
    pod_h = 7.0 + 6.0 * r
    box(acc.bm(prefix, "dark_concrete"), cx, cy, z0 - 0.5, block * 0.95, block * 0.95, pod_h + 0.5)
    shaft = block * (0.60 + 0.15 * rnd(int(cx), int(cy), 2))
    glass = "glass_blue" if rnd(int(cx), int(cy), 3) > 0.45 else "glass_dark"
    box(acc.bm(prefix, glass), cx, cy, z0 + pod_h, shaft, shaft, height * 0.62)
    top_z = z0 + pod_h + height * 0.62
    s2 = shaft * 0.78
    box(acc.bm(prefix, glass), cx, cy, top_z, s2, s2, height * 0.30)
    top_z += height * 0.30
    box(acc.bm(prefix, "concrete"), cx, cy, top_z, s2 * 0.9, s2 * 0.9, 2.2)
    if height > 90.0:
        box(acc.bm(prefix, "steel"), cx, cy, top_z + 2.2, 0.8, 0.8, 22.0 + 20.0 * r)


def build_house(acc, prefix, x, y, z0, yaw, i, j):
    sx = 11.0 + 3.0 * rnd(i, j, 4)
    sy = 8.0 + 3.0 * rnd(i, j, 5)
    wall = STUCCO[int(rnd(i, j, 6) * 3) % 3]
    roof = "roof_tile" if rnd(i, j, 7) > 0.4 else "roof_dark"
    hh = 3.2 + 3.0 * (rnd(i, j, 8) > 0.6)
    box(acc.bm(prefix, wall), x, y, z0 - 0.5, sx, sy, hh + 0.5, yaw=yaw)
    gable(acc.bm(prefix, roof), x, y, z0 + hh, sx + 0.8, sy + 0.8, 2.4 + 0.8 * rnd(i, j, 9), yaw=yaw)
    if rnd(i, j, 10) > 0.5:
        box(acc.bm(prefix, "stucco_c"), x + math.cos(yaw) * (sx * 0.5 + 2.2), y + math.sin(yaw) * (sx * 0.5 + 2.2),
            z0 - 0.2, 4.2, 5.0, 2.7, yaw=yaw)


def build_downtown(acc, col):
    zn = S["districts"]["downtown"]
    cells = S["cells"]["downtown"]
    S["park_cells"] = []
    for (cx, cy, i, j) in cells:
        d = math.hypot((cx - zn["cx"]) / zn["a"], (cy - zn["cy"]) / zn["b"])
        r = rnd(i, j, 1)
        if r < 0.10:
            S["park_cells"].append((cx, cy, 24.0, zn["z"]))
            continue
        core = max(0.0, 1.0 - d)
        height = 28.0 + 190.0 * (core ** 1.4) * (0.45 + 0.55 * rnd(i, j, 11))
        if height > 70.0 and (cx > zn["cx"] + zn["a"] * 0.75 or cx < zn["cx"] - zn["a"] * 0.75):
            height *= 0.5
        build_skyscraper(acc, "Downtown", cx, cy, zn["z"], 54.0, height, rnd(i, j, 12))


def build_suburb(acc, key, prefix, col):
    zn = S["districts"][key]
    cells = S["cells"][key]
    for (cx, cy, i, j) in cells:
        if rnd(i, j, 21) < 0.09:
            S["park_cells"].append((cx, cy, 18.0, zn["z"]))
            continue
        for a in (-1, 1):
            for b in (-1, 1):
                if rnd(i * 2 + a, j * 2 + b, 22) < 0.12:
                    continue
                x = cx + a * 10.5
                y = cy + b * 10.5
                build_house(acc, prefix, x, y, zn["z"], 0.0 if rnd(i, j, 23 + a + b) > 0.5 else math.pi * 0.5,
                            i * 7 + a, j * 7 + b)
    # a few mid-rise flats on the district edge
    for (cx, cy, i, j) in cells[:: max(1, len(cells) // 4)]:
        pass


def build_village(acc, key, prefix):
    zn = S["districts"][key]
    z = zn["z"]
    k = 0
    for sgn in (-1.0, 1.0):
        x = zn["cx"] - zn["a"] + 12.0
        while x < zn["cx"] + zn["a"] - 10.0:
            if abs(x - zn["cx"]) > 7.0:
                build_house(acc, prefix, x, zn["cy"] + sgn * 17.0, z, 0.0, k, int(sgn) + 3)
            x += 22.0 + 6.0 * rnd(k, 99, 31)
            k += 1
    for sgn in (-1.0, 1.0):
        y = zn["cy"] - zn["b"] + 14.0
        while y < zn["cy"] + zn["b"] - 10.0:
            if abs(y - zn["cy"]) > 18.0:
                build_house(acc, prefix, zn["cx"] + sgn * 16.0, y, z, math.pi * 0.5, k + 40, int(sgn) + 8)
            y += 24.0
            k += 1
    # small church in the village center
    box(acc.bm(prefix, "stucco_c"), zn["cx"] + 18.0, zn["cy"] + 18.0, z - 0.5, 9.0, 16.0, 7.5)
    gable(acc.bm(prefix, "roof_dark"), zn["cx"] + 18.0, zn["cy"] + 18.0, z + 7.0, 9.6, 16.8, 4.0, yaw=math.pi * 0.5)
    box(acc.bm(prefix, "stucco_c"), zn["cx"] + 18.0, zn["cy"] + 28.0, z - 0.5, 4.0, 4.0, 16.0)
    pyramid(acc.bm(prefix, "roof_dark"), zn["cx"] + 18.0, zn["cy"] + 28.0, z + 15.5, 3.2, 6.0, 4)


def build_resorts(acc):
    count = 0
    for deg in (-124, -117, -110, -103, -75, -68):
        x, y = coast_point(float(deg), 0.915)
        h = ground_min(x, y, 14.0)
        if h < 1.2 or river_dist(x, y) < 90.0 or road_distance(x, y) < 18.0:
            continue
        height = 55.0 + 45.0 * rnd(deg, 5, 41)
        yaw = math.atan2(y, x)
        z0 = h - 0.5
        box(acc.bm("Resort", "stucco_c"), x, y, z0, 30.0, 22.0, height, yaw=yaw)
        box(acc.bm("Resort", "glass_blue"), x - math.cos(yaw) * 0.0, y, z0 + 4.0, 31.0, 20.0, height - 8.0, yaw=yaw)
        box(acc.bm("Resort", "dark_concrete"), x, y, z0 + height, 31.0, 23.0, 1.6, yaw=yaw)
        count += 1
    log(f"  beachfront resort towers: {count}")


def build_fuel_stations(acc):
    for k, st in enumerate(S["stations"]):
        p = f"FuelStation_{k + 1}"
        tx, ty, nx, ny = st["tx"], st["ty"], st["nx"], st["ny"]
        yaw = st["yaw"]
        z = st["z"]

        def W(lx, ly):
            return st["cx"] + lx * tx + ly * nx, st["cy"] + lx * ty + ly * ny
        x, y = W(0, 0)
        box(acc.bm(p, "concrete"), x, y, z - 0.3, 38.0, 30.0, 0.35, yaw=yaw)  # drivable apron
        x, y = W(0, -2.0)
        box(acc.bm(p, "canopy"), x, y, z + 5.6, 24.0, 13.0, 1.0, yaw=yaw, bottom=True)
        for lx, ly in ((-10.0, -7.0), (10.0, -7.0), (-10.0, 3.0), (10.0, 3.0)):
            x, y = W(lx, ly)
            box(acc.bm(p, "concrete"), x, y, z, 0.7, 0.7, 5.6, yaw=yaw)
        for ly in (-5.0, 1.0):
            x, y = W(0, ly)
            box(acc.bm(p, "dark_concrete"), x, y, z + 0.05, 15.0, 1.6, 0.4, yaw=yaw)  # pump island
            for lx in (-4.5, 0.0, 4.5):
                x, y = W(lx, ly)
                box(acc.bm(p, "canopy"), x, y, z + 0.45, 1.0, 0.8, 1.7, yaw=yaw)
        x, y = W(0, 10.5)
        box(acc.bm(p, "stucco_c"), x, y, z, 17.0, 6.5, 4.4, yaw=yaw)
        box(acc.bm(p, "roof_dark"), x, y, z + 4.4, 18.0, 7.4, 0.5, yaw=yaw)
        x, y = W(-17.0, -12.0)
        box(acc.bm(p, "steel"), x, y, z, 0.5, 0.5, 9.0, yaw=yaw)
        box(acc.bm(p, "canopy"), x, y, z + 8.0, 0.6, 3.4, 2.2, yaw=yaw)


def build_airport(acc, col):
    zn = S["districts"]["airport"]
    cx, cy, a, b, z = zn["cx"], zn["cy"], zn["a"], zn["b"], zn["z"]
    L0, L1 = cy - b * 0.92, cy + b * 0.92
    rx, tx_ = cx + 30.0, cx - 38.0
    p = "Airport"
    bmrw = bmesh.new()
    strip(bmrw, rx, L0, rx, L1, 45.0, z + 0.12)
    make_obj("Airport_Runway_Road", bmrw, "asphalt", col)
    bmtw = bmesh.new()
    strip(bmtw, tx_, L0, tx_, L1, 20.0, z + 0.12)
    for k in range(6):
        yy = L0 + 60.0 + k * (L1 - L0 - 120.0) / 5.0
        strip(bmtw, tx_, yy, rx, yy, 18.0, z + 0.12)
    make_obj("Airport_Taxiway_Road", bmtw, "asphalt", col)
    bm = bmesh.new()
    yy = L0 + 25.0
    while yy < L1 - 40.0:
        strip(bm, rx, yy, rx, yy + 22.0, 1.2, z + 0.16)
        yy += 42.0
    for sgn in (-1, 1):
        for k in range(8):
            strip(bm, rx - 18.0 + k * 5.0, L0 + 6.0, rx - 18.0 + k * 5.0, L0 + 24.0, 1.8, z + 0.16)
            strip(bm, rx - 18.0 + k * 5.0, L1 - 24.0, rx - 18.0 + k * 5.0, L1 - 6.0, 1.8, z + 0.16)
        break
    make_obj("Airport_Runway_Markings", bm, "line_white", col)

    box(acc.bm(p, "concrete"), cx - 92.0, cy, z + 0.05, 62.0, 170.0, 0.2)  # apron slab
    box(acc.bm(p, "stucco_c"), cx - 112.0, cy, z, 34.0, 110.0, 12.0)
    box(acc.bm(p, "glass_blue"), cx - 94.0, cy, z + 1.0, 1.0, 104.0, 9.0)
    box(acc.bm(p, "roof_dark"), cx - 111.0, cy, z + 12.0, 38.0, 114.0, 1.2)
    box(acc.bm(p, "concrete"), cx - 100.0, cy - 110.0, z, 8.0, 8.0, 38.0)
    box(acc.bm(p, "glass_dark"), cx - 100.0, cy - 110.0, z + 38.0, 14.0, 14.0, 6.5)
    box(acc.bm(p, "roof_dark"), cx - 100.0, cy - 110.0, z + 44.5, 16.0, 16.0, 1.0)
    for k in range(3):
        hy = cy + 150.0 + k * 62.0
        if hy + 25.0 > cy + b - 15.0:
            break
        box(acc.bm(p, "metal"), cx - 100.0, hy, z, 42.0, 50.0, 13.0)
        box(acc.bm(p, "roof_dark"), cx - 100.0, hy, z + 13.0, 44.0, 52.0, 0.8)
    for k in range(4):
        py = cy - 70.0 + k * 45.0
        px = cx - 78.0
        box(acc.bm(p, "stucco_c"), px, py, z + 2.2, 4.0, 34.0, 4.0)
        box(acc.bm(p, "metal"), px, py, z + 2.8, 32.0, 6.0, 0.5)
        box(acc.bm(p, "stucco_c"), px, py - 14.0, z + 2.8, 5.0, 8.0, 5.5)


def build_port(acc, col):
    zn = S["districts"]["port"]
    cx, cy, a, b, z = zn["cx"], zn["cy"], zn["a"], zn["b"], zn["z"]
    th = math.atan2(cy, cx)
    ox, oy = math.cos(th), math.sin(th)
    px, py = -oy, ox
    d = 0.0
    while d < 600.0 and final_height(cx + ox * d, cy + oy * d) > 0.4:
        d += 5.0
    shore = d
    log(f"  port shoreline {shore:.0f} m seaward of port centre")
    p = "Port"
    yaw = th
    qlen = shore + 10.0
    box(acc.bm(p, "concrete"), cx + ox * qlen * 0.5, cy + oy * qlen * 0.5, z - 8.0, qlen, 90.0, 8.15, yaw=yaw)
    for k, off in enumerate((-95.0, 0.0, 95.0)):
        sx = cx + ox * (shore - 10.0) + px * off
        sy = cy + oy * (shore - 10.0) + py * off
        ln = 190.0
        box(acc.bm(p, "concrete"), sx + ox * ln * 0.5, sy + oy * ln * 0.5, -9.0, ln, 24.0, 12.3, yaw=yaw)
        # gantry cranes at the pier root
        for lat in (-9.0, 9.0):
            for lon in (20.0, 44.0):
                box(acc.bm(p, "crane"), sx + ox * lon + px * lat, sy + oy * lon + py * lat, 3.1, 1.6, 1.6, 34.0)
        cxr = sx + ox * 32.0
        cyr = sy + oy * 32.0
        box(acc.bm(p, "crane"), cxr, cyr, 36.0, 34.0, 4.0, 3.0, yaw=yaw + math.pi * 0.5)
        box(acc.bm(p, "crane"), cxr + ox * 28.0, cyr + oy * 28.0, 37.0, 70.0, 3.0, 2.2, yaw=yaw)
    for sgn in (-1.0, 1.0):
        sx = cx + ox * (shore - 20.0) + px * 215.0 * sgn
        sy = cy + oy * (shore - 20.0) + py * 215.0 * sgn
        box(acc.bm(p, "rock"), sx + ox * 110.0, sy + oy * 110.0, -9.0, 260.0, 13.0, 13.8, yaw=yaw)
    # container yard
    colors = ["cont_a", "cont_b", "cont_c", "cont_d", "cont_e"]
    k = 0
    yy = -b + 14.0
    while yy < b - 14.0:
        xx = -a + 14.0
        while xx < a * 0.2:
            if abs(yy) > 16.0 or abs(xx) > 22.0:
                stacks = 1 + int(rnd(k, 3, 51) * 3.6)
                gx, gy = cx + xx, cy + yy
                if final_height(gx, gy) > 1.0 and road_distance(gx, gy) > 12.0:
                    for s in range(stacks):
                        box(acc.bm(p, colors[int(rnd(k, s, 52) * 5) % 5]), gx, gy, z + 2.7 * s, 12.2, 2.6, 2.6)
            xx += 15.0
            k += 1
        yy += 6.2
    for wx, wy in ((a * 0.55, -b * 0.55), (a * 0.55, b * 0.2), (-a * 0.25, b * 0.8)):
        gx, gy = cx + wx, cy + wy
        box(acc.bm(p, "metal"), gx, gy, z, 60.0, 30.0, 11.0)
        box(acc.bm(p, "roof_dark"), gx, gy, z + 11.0, 62.0, 32.0, 0.7)


def build_farms(acc):
    fields = S.get("fields", [])
    k = 0
    for idx in range(0, len(fields), 3):
        f = fields[idx]
        x, y = f["cx"] + f["a"] + 12.0, f["cy"]
        if road_distance(x, y) < 25.0 or river_dist(x, y) < 70.0 or in_lake(x, y, 1.4):
            continue
        z0 = ground_min(x, y, 14.0) - 0.4
        p = f"Farm{k}"
        box(acc.bm(p, "stucco_a"), x, y, z0, 11.0, 9.0, 5.2 + 0.4)
        gable(acc.bm(p, "roof_tile"), x, y, z0 + 5.6, 12.0, 10.0, 2.8)
        box(acc.bm(p, "barn_red"), x + 20.0, y + 6.0, z0, 20.0, 12.0, 6.5 + 0.4)
        gable(acc.bm(p, "roof_dark"), x + 20.0, y + 6.0, z0 + 6.9, 21.0, 13.0, 4.2)
        cyl(acc.bm(p, "concrete"), x + 38.0, y - 4.0, z0, 3.4, 15.0, 10)
        pyramid(acc.bm(p, "roof_dark"), x + 38.0, y - 4.0, z0 + 15.0, 3.6, 2.6, 10)
        box(acc.bm(p, "metal"), x + 8.0, y - 14.0, z0, 14.0, 8.0, 3.6)
        k += 1
    log(f"  farm clusters: {k}")


def build_collection_05(col):
    acc = Acc("_Building")
    build_downtown(acc, col)
    build_suburb(acc, "suburb1", "Suburb1", col)
    build_suburb(acc, "suburb2", "Suburb2", col)
    build_suburb(acc, "suburb3", "Suburb3", col)
    build_village(acc, "village1", "Village1")
    build_village(acc, "village2", "Village2")
    build_resorts(acc)
    build_fuel_stations(acc)
    build_airport(acc, col)
    build_port(acc, col)
    build_farms(acc)
    acc.flush(col)

    bm = bmesh.new()
    for (cx, cy, size, z) in S.get("park_cells", []):
        box(bm, cx, cy, z + 0.02, size * 1.9, size * 1.9, 0.1, bottom=False)
    make_obj("Park_Terrain_Ground", bm, "green_field", col)
    log(f"  fuel stations: {len(S['stations'])}, parks: {len(S.get('park_cells', []))}")


# ---------------------------------------------------------------------------
# 06  Forests, jungle, desert cacti, beach palms, farmland tree lines, park trees
# ---------------------------------------------------------------------------
def tree_blocked(x, y, h):
    if h < 2.4:
        return True
    if river_dist(x, y) < 48.0 or in_lake(x, y, 1.12):
        return True
    if abs(y - TUNNEL_Y) < 58.0 and abs(x) < 260.0:
        return True
    if zone_max_mask(x, y) > 0.02:
        return True
    if road_distance(x, y) < 15.0:
        return True
    return False


def add_tree(bms, kind, x, y, z, s):
    tr = bms["trunk"]
    if kind == "pine":
        h = 7.0 * s
        box(tr, x, y, z - 0.3, 0.7 * s, 0.7 * s, h * 0.45)
        pyramid(bms["pine"], x, y, z + h * 0.18, 3.2 * s, h * 0.55, 5)
        pyramid(bms["pine"], x, y, z + h * 0.52, 2.3 * s, h * 0.6, 5)
    elif kind == "broad":
        h = 5.0 * s
        box(tr, x, y, z - 0.3, 0.8 * s, 0.8 * s, h)
        pyramid(bms["broad"], x, y, z + h * 0.75, 3.6 * s, 3.0 * s, 6)
        pyramid(bms["broad"], x, y, z + h * 0.75, 3.6 * s, -2.4 * s, 6)
    elif kind == "jungle":
        h = 9.0 * s
        box(tr, x, y, z - 0.3, 1.0 * s, 1.0 * s, h)
        pyramid(bms["jungle"], x, y, z + h * 0.8, 5.0 * s, 4.0 * s, 7)
        pyramid(bms["jungle"], x, y, z + h * 0.8, 5.0 * s, -3.0 * s, 7)
    elif kind == "palm":
        h = 8.0 * s
        box(tr, x, y, z - 0.3, 0.5 * s, 0.5 * s, h)
        for k in range(4):
            ang = k * math.pi * 0.5 + 0.4
            strip(bms["palm"], x, y, x + math.cos(ang) * 3.6 * s, y + math.sin(ang) * 3.6 * s, 1.1 * s,
                  z + h, z + h - 1.2 * s)
    elif kind == "cactus":
        h = 3.2 * s
        box(bms["cactus"], x, y, z - 0.2, 0.55 * s, 0.55 * s, h)
        box(bms["cactus"], x + 0.5 * s, y, z + h * 0.45, 0.9 * s, 0.35 * s, 0.35 * s)
        box(bms["cactus"], x + 0.9 * s, y, z + h * 0.45, 0.32 * s, 0.32 * s, h * 0.35)


def build_collection_06(col):
    seed = S["seed"]
    rng = random.Random(seed + 77)
    bms = {k: bmesh.new() for k in ("trunk", "pine", "broad", "jungle", "palm", "cactus")}
    target = int(9000 * S["tree_density"])
    counts = {}
    tries = 0
    placed = 0
    R = S["R"] * 1.15
    while placed < target and tries < target * 14:
        tries += 1
        x = rng.uniform(-R, R)
        y = rng.uniform(-R, R)
        nr = norm_radius(x, y)
        if nr > 0.99:
            continue
        h = final_height(x, y)
        if tree_blocked(x, y, h):
            continue
        dxn = final_height(x + 4.0, y) - h
        dyn = final_height(x, y + 4.0) - h
        if math.hypot(dxn, dyn) > 3.6:
            continue
        jm = jungle_mask(x, y)
        dm = desert_mask(x, y)
        cwv = cliff_weight(math.atan2(y, x))
        g = zone_ground(x, y)
        kind = None
        if dm > 0.4:
            if rng.random() < 0.05:
                kind = "cactus"
        elif jm > 0.4:
            if rng.random() < 0.9 * smoothstep(0.4, 0.95, jm):
                kind = "jungle"
        elif h < 4.5 and cwv < 0.5 and nr > 0.84:
            if rng.random() < 0.09:
                kind = "palm"
        elif h > 92.0:
            if h < 124.0 and rng.random() < 0.25:
                kind = "pine"
        else:
            dens = smoothstep(-0.1, 0.4, fbm(x, y, 0.004, 3))
            if g in (M_WHEAT, M_GREEN, M_PLOWED):
                continue
            if h > 38.0:
                p = 0.6 * dens
                kind = ("pine" if h > 62.0 else "broad") if rng.random() < p else None
            else:
                p = 0.38 * dens
                kind = "broad" if rng.random() < p else None
        if kind is None:
            continue
        add_tree(bms, kind, x, y, h, rng.uniform(0.8, 1.45))
        counts[kind] = counts.get(kind, 0) + 1
        placed += 1

    # farmland hedgerow tree lines
    for f in S.get("fields", []):
        for sgn in (-1.0, 1.0):
            yy = f["cy"] + sgn * (f["b"] + 3.0)
            xx = f["cx"] - f["a"]
            while xx < f["cx"] + f["a"]:
                hh = final_height(xx, yy)
                if not tree_blocked(xx, yy, hh):
                    add_tree(bms, "broad", xx, yy, hh, rng.uniform(0.7, 1.0))
                    counts["broad"] = counts.get("broad", 0) + 1
                xx += 16.0
    # trees in parks
    for (cx, cy, size, z) in S.get("park_cells", []):
        for _ in range(5):
            tx = cx + rng.uniform(-size * 0.8, size * 0.8)
            ty = cy + rng.uniform(-size * 0.8, size * 0.8)
            add_tree(bms, "broad", tx, ty, z + 0.05, rng.uniform(0.8, 1.2))
            counts["broad"] = counts.get("broad", 0) + 1
    log(f"  trees: {counts}")

    make_obj("Forest_Trunks", bms["trunk"], "trunk", col)
    make_obj("Pine_Crown_Foliage", bms["pine"], "crown_pine", col)
    make_obj("Broadleaf_Crown_Foliage", bms["broad"], "crown_broad", col)
    make_obj("Jungle_Crown_Foliage", bms["jungle"], "crown_jungle", col)
    make_obj("Palm_Crown_Foliage", bms["palm"], "crown_palm", col)
    make_obj("Desert_Cactus_Crown", bms["cactus"], "cactus", col)


# ---------------------------------------------------------------------------
# 07  Northern peak tunnel (Y = 375, X = -180..180, Z = 52) + approach roads
# ---------------------------------------------------------------------------
def build_collection_07(col):
    W = S["road_w"]
    ty, tz = TUNNEL_Y, TUNNEL_Z
    wx, ex = -TUNNEL_PORTAL_X, TUNNEL_PORTAL_X
    ln = ex - wx
    bm = bmesh.new()
    ribbon(bm, [(wx, ty, tz), (0.0, ty, tz), (ex, ty, tz)], W, 0.5, False, zoff=0.0)
    make_obj("Mountain_Tunnel_Road", bm, "asphalt", col)

    bm = bmesh.new()
    off = W * 0.5 + 0.75
    box(bm, 0.0, ty - off, tz, ln, 1.5, 0.45)
    box(bm, 0.0, ty + off, tz, ln, 1.5, 0.45)
    make_obj("Mountain_Tunnel_Curb", bm, "concrete", col)

    half_w = W * 0.65 + 1.2
    vh = 8.8
    th = 1.1
    xs_n = 18
    arc = 16
    bm = bmesh.new()
    inner, outer = [], []
    for ix in range(xs_n + 1):
        px = wx + ln * ix / float(xs_n)
        ri, ro = [], []
        for ia in range(arc + 1):
            ang = math.pi * ia / float(arc)
            ri.append(bm.verts.new((px, ty - math.cos(ang) * half_w, tz + math.sin(ang) * vh)))
            ro.append(bm.verts.new((px, ty - math.cos(ang) * (half_w + th), tz + math.sin(ang) * (vh + th))))
        inner.append(ri)
        outer.append(ro)
    for ix in range(xs_n):
        for ia in range(arc):
            bm.faces.new((inner[ix][ia], inner[ix][ia + 1], inner[ix + 1][ia + 1], inner[ix + 1][ia]))
            bm.faces.new((outer[ix][ia], outer[ix + 1][ia], outer[ix + 1][ia + 1], outer[ix][ia + 1]))
    for e in (0, xs_n):
        for ia in range(arc):
            bm.faces.new((inner[e][ia], outer[e][ia], outer[e][ia + 1], inner[e][ia + 1]))
    make_obj("Mountain_Tunnel_Vault_Wall", bm, "vault", col)

    bm = bmesh.new()
    for sx in (wx - 1.4, ex + 1.4):
        box(bm, sx, ty - 14.5, tz - 0.5, 3.2, 10.5, 14.5)
        box(bm, sx, ty + 14.5, tz - 0.5, 3.2, 10.5, 14.5)
        box(bm, sx, ty, tz + 9.6, 3.6, 40.0, 5.6)
    make_obj("Mountain_Tunnel_Portal_Headwall", bm, "concrete", col)

    bm = bmesh.new()
    for i in range(24):
        lx = wx + 12.0 + (ln - 24.0) * i / 23.0
        for yo in (-2.6, 2.6):
            ceil = vh * math.sqrt(max(0.0, 1.0 - (yo / half_w) ** 2))
            box(bm, lx, ty + yo, tz + ceil - 0.55, 6.5, 0.35, 0.18)
    make_obj("Mountain_Tunnel_Ceiling_LED_Strips", bm, "led", col)

    for nm in ("tunnelWestApproach", "tunnelEastApproach"):
        r = road_by_name(nm)
        ribbon_obj(r, col, name=("Tunnel_West_Approach_Road" if "West" in nm else "Tunnel_East_Approach_Road"))
        road_markings(r, col)
        bm_r = bmesh.new()
        cliff_guardrails(r, bm_r)
        make_obj(f"{nm}_Guardrail_Steel", bm_r, "steel", col)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def _pts(road):
    return [[round(p[0], 3), round(p[1], 3), round(p[2], 3)] for p in road["pts"]]


def generate_island(world_params=None, locked_collections=None, only_collections=None):
    params = dict(DEFAULT_WORLD_PARAMS)
    if world_params:
        params.update(world_params)
    t0 = time.time()
    log(f"World params: {params}")
    define_world(params)
    define_roads()
    add_fuel_pad_zones()
    add_field_zones()
    build_road_index()
    log(f"Layout ready: {len(S['roads'])} roads, {len(S['zones'])} zones, "
        f"{len(S['islets'])} islets ({time.time() - t0:.0f}s)")

    init_materials()
    collections = setup_collections(locked_collections, only_collections)
    builders = {
        "01_Island_Terrain_and_Sea": build_collection_01,
        "02_Coastal_Road_Grid": build_collection_02,
        "03_Hill_Highway_and_Bridges": build_collection_03,
        "04_Waterfall_and_River": build_collection_04,
        "05_Coastal_Town_and_Fuel": build_collection_05,
        "06_Forests_and_Vegetation": build_collection_06,
        "07_Mountain_Tunnel": build_collection_07,
    }
    # 02 must run before 05 (district cells) -> keep numeric order
    for name in COLLECTION_NAMES:
        col, rebuild = collections[name]
        if rebuild:
            if name in ("05_Coastal_Town_and_Fuel", "06_Forests_and_Vegetation") and "cells" not in S:
                S["cells"] = {}
                for key, blk, st in (("downtown", 54.0, 16.0), ("suburb1", 40.0, 12.0),
                                     ("suburb2", 40.0, 12.0), ("suburb3", 40.0, 12.0)):
                    S["cells"][key] = district_layout(S["districts"][key], blk, st)[0]
            t1 = time.time()
            log(f"Building collection: {name}")
            builders[name](col)
            log(f"  done in {time.time() - t1:.0f}s")
        else:
            log(f"Skipping locked/filtered collection: {name}")

    bpy.context.view_layer.update()
    extra = [{"name": r["name"], "points": _pts(r)} for r in S["roads"]
             if r["name"] not in ("coastalRingRoad", "mountainHighway", "tunnelWestApproach", "tunnelEastApproach")]
    log(f"Island generated in {time.time() - t0:.0f}s")
    return {
        "mountainHighway": _pts(road_by_name("mountainHighway")),
        "coastalRingRoad": _pts(road_by_name("coastalRingRoad")),
        "tunnelWestApproach": _pts(road_by_name("tunnelWestApproach")),
        "tunnelEastApproach": _pts(road_by_name("tunnelEastApproach")),
        "coastalIntersections": S["nodes"],
        "extraRoads": extra,
    }


if __name__ == "__main__":
    generate_island()
