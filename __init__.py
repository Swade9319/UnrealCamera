bl_info = {
    "name": "Unreal Camera",
    "author": "Swade",
    "version": (1, 4, 0),
    "blender": (3, 6, 0),
    "location": "3D Viewport > hold Right Mouse Button",
    "description": "Hold RMB to mouse-look and fly with WASD / Q E like Unreal Engine. "
                   "Scroll while holding RMB to change fly speed.",
    "category": "3D View",
}

import math
import time

import blf
import bpy
import gpu
from bpy.props import BoolProperty, FloatProperty
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix, Quaternion, Vector

ADDON_ID = __package__ or __name__

# key -> (axis, sign)   axis 0 = forward, 1 = right, 2 = world up
MOVE_KEYS = {
    'W': (0, 1), 'UP_ARROW': (0, 1),
    'S': (0, -1), 'DOWN_ARROW': (0, -1),
    'D': (1, 1), 'RIGHT_ARROW': (1, 1),
    'A': (1, -1), 'LEFT_ARROW': (1, -1),
    'E': (2, 1), 'PAGE_UP': (2, 1),
    'Q': (2, -1), 'PAGE_DOWN': (2, -1),
}
FAST_KEYS = {'LEFT_SHIFT', 'RIGHT_SHIFT'}
SLOW_KEYS = {'LEFT_CTRL', 'RIGHT_CTRL'}
ZOOM_KEYS = {'Z', 'C'}                     # hold to zoom in / out while flying
TOGGLE_KEYS = {'F', 'G', 'T', 'R'}         # fly to beacon, walk mode, auto speed, record
NUMBER_KEYS = {'ONE': 1, 'TWO': 2, 'THREE': 3, 'FOUR': 4, 'FIVE': 5,
               'SIX': 6, 'SEVEN': 7, 'EIGHT': 8, 'NINE': 9}
ZOOM_MIN, ZOOM_MAX = 0.35, 4.0
AUTO_MIN, AUTO_MAX = 0.1, 8.0
REC_MAX_FRAMES = 6000                      # ~4 min at 24 fps

# What a quick right-click (no fly) should open, per mode.
CONTEXT_MENUS = {
    'OBJECT': ('MENU', 'VIEW3D_MT_object_context_menu'),
    'EDIT_MESH': ('MENU', 'VIEW3D_MT_edit_mesh_context_menu'),
    'EDIT_CURVE': ('MENU', 'VIEW3D_MT_edit_curve_context_menu'),
    'EDIT_SURFACE': ('MENU', 'VIEW3D_MT_edit_curve_context_menu'),
    'EDIT_CURVES': ('MENU', 'VIEW3D_MT_edit_curves_context_menu'),
    'EDIT_ARMATURE': ('MENU', 'VIEW3D_MT_armature_context_menu'),
    'POSE': ('MENU', 'VIEW3D_MT_pose_context_menu'),
    'EDIT_LATTICE': ('MENU', 'VIEW3D_MT_edit_lattice_context_menu'),
    'EDIT_METABALL': ('MENU', 'VIEW3D_MT_edit_metaball_context_menu'),
    'EDIT_TEXT': ('MENU', 'VIEW3D_MT_edit_font_context_menu'),
    'PARTICLE': ('MENU', 'VIEW3D_MT_particle_context_menu'),
    'SCULPT': ('PANEL', 'VIEW3D_PT_sculpt_context_menu'),
    'PAINT_VERTEX': ('PANEL', 'VIEW3D_PT_paint_vertex_context_menu'),
    'PAINT_WEIGHT': ('PANEL', 'VIEW3D_PT_paint_weight_context_menu'),
    'PAINT_TEXTURE': ('PANEL', 'VIEW3D_PT_paint_texture_context_menu'),
}

# Mode keymaps are checked before "3D View", so we bind in each of them too,
# otherwise the default right-click context menu would win.
KEYMAPS = [
    ("3D View", 'VIEW_3D'),
    ("Object Mode", 'EMPTY'),
    ("Mesh", 'EMPTY'),
    ("Curve", 'EMPTY'),
    ("Curves", 'EMPTY'),
    ("Armature", 'EMPTY'),
    ("Pose", 'EMPTY'),
    ("Lattice", 'EMPTY'),
    ("Metaball", 'EMPTY'),
    ("Font", 'EMPTY'),
    ("Particle", 'EMPTY'),
    ("Sculpt", 'EMPTY'),
    ("Vertex Paint", 'EMPTY'),
    ("Weight Paint", 'EMPTY'),
    ("Image Paint", 'EMPTY'),
]

def _rmb_owned_by_paint(context):
    """True when a paint mode needs RMB itself (stencil texture / clone brush controls)."""
    ts = context.tool_settings
    paint = {'SCULPT': getattr(ts, "sculpt", None),
             'PAINT_VERTEX': getattr(ts, "vertex_paint", None),
             'PAINT_TEXTURE': getattr(ts, "image_paint", None)}.get(context.mode)
    brush = getattr(paint, "brush", None) if paint is not None else None
    if brush is None:
        return False
    try:
        if brush.texture_slot.map_mode == 'STENCIL':
            return True
    except AttributeError:
        pass
    try:
        if brush.mask_texture_slot.mask_map_mode == 'STENCIL':
            return True
    except AttributeError:
        pass
    if context.mode == 'PAINT_TEXTURE':
        for attr in ("image_brush_type", "image_tool"):
            if getattr(brush, attr, None) == 'CLONE':
                return True
    return False


CLICK_TIME = 0.3    # seconds: shorter RMB tap = context menu
CLICK_DRAG_PX = 3    # pixels of mouse movement before flying starts


def get_prefs(context=None):
    context = context or bpy.context
    return context.preferences.addons[ADDON_ID].preferences


# --------------------------------------------------------------------------
# HUD drawing
# --------------------------------------------------------------------------
COL_BG = (0.055, 0.065, 0.085, 0.78)
COL_BORDER = (1.0, 1.0, 1.0, 0.10)
COL_TEXT = (0.93, 0.95, 0.98, 1.0)
COL_DIM = (0.58, 0.64, 0.72, 1.0)
COL_ACCENT = (0.24, 0.72, 1.0, 1.0)
COL_BOOST = (1.0, 0.56, 0.16, 1.0)
COL_PRECISE = (0.50, 0.92, 0.55, 1.0)
COL_OFF = (1.0, 1.0, 1.0, 0.07)
COL_SHADOW = (0.0, 0.0, 0.0, 0.55)
COL_REC = (1.0, 0.27, 0.27, 1.0)

KEY_ALIAS = {'UP_ARROW': 'W', 'DOWN_ARROW': 'S', 'LEFT_ARROW': 'A',
             'RIGHT_ARROW': 'D', 'PAGE_UP': 'E', 'PAGE_DOWN': 'Q'}

_shader_cache = []


def _shader():
    if not _shader_cache:
        _shader_cache.append(gpu.shader.from_builtin('UNIFORM_COLOR'))
    return _shader_cache[0]


def _a(color, alpha):
    return (color[0], color[1], color[2], color[3] * alpha)


def _tris(verts, color):
    if not verts:
        return
    sh = _shader()
    batch = batch_for_shader(sh, 'TRIS', {"pos": verts})
    sh.bind()
    sh.uniform_float("color", color)
    batch.draw(sh)


def _round_outline(x, y, w, h, r, seg=6):
    r = max(0.0, min(r, w * 0.5, h * 0.5))
    pts = []
    for cx, cy, start in ((x + w - r, y + h - r, 0), (x + r, y + h - r, 90),
                          (x + r, y + r, 180), (x + w - r, y + r, 270)):
        for i in range(seg + 1):
            ang = math.radians(start + 90.0 * i / seg)
            pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return pts


def rect(x, y, w, h, color, r=0.0):
    if w <= 0 or h <= 0:
        return
    if r <= 0.5:
        _tris([(x, y), (x + w, y), (x + w, y + h), (x, y), (x + w, y + h), (x, y + h)], color)
        return
    pts = _round_outline(x, y, w, h, r)
    c = (x + w * 0.5, y + h * 0.5)
    verts = []
    for i in range(len(pts)):
        verts += [c, pts[i], pts[(i + 1) % len(pts)]]
    _tris(verts, color)


def rect_border(x, y, w, h, color, r=0.0, t=1.0):
    outer = _round_outline(x, y, w, h, r)
    inner = _round_outline(x + t, y + t, w - 2 * t, h - 2 * t, max(0.0, r - t))
    verts = []
    n = len(outer)
    for i in range(n):
        j = (i + 1) % n
        verts += [outer[i], outer[j], inner[j], outer[i], inner[j], inner[i]]
    _tris(verts, color)


def text(s, x, y, size, color, align='LEFT', shadow=True):
    fid = 0
    blf.size(fid, size)
    w = blf.dimensions(fid, s)[0]
    if align == 'CENTER':
        x -= w * 0.5
    elif align == 'RIGHT':
        x -= w
    if shadow:
        blf.enable(fid, blf.SHADOW)
        blf.shadow(fid, 3, 0.0, 0.0, 0.0, 0.7 * color[3])
        blf.shadow_offset(fid, 1, -1)
    blf.position(fid, x, y, 0)
    blf.color(fid, *color)
    blf.draw(fid, s)
    if shadow:
        blf.disable(fid, blf.SHADOW)
    return w


def _log_t(v, lo, hi):
    v = max(lo, min(hi, v))
    return (math.log10(v) - math.log10(lo)) / (math.log10(hi) - math.log10(lo))


def draw_hud(op):
    """POST_PIXEL draw callback while flying. Never raises into Blender."""
    try:
        if bpy.context.region != op.region or not op.active:
            return
        _draw_hud(op)
    except Exception as exc:  # keep the viewport alive no matter what
        if not getattr(op, "_hud_error", False):
            op._hud_error = True
            print("Unreal Camera HUD error:", exc)


def _draw_hud(op):
    p = op.prefs
    region = op.region
    s = bpy.context.preferences.system.ui_scale
    now = time.perf_counter()
    fade = min(1.0, (now - op.activate_time) / 0.18)
    fade = fade * fade * (3 - 2 * fade)
    W, H = region.width, region.height
    cx = W * 0.5

    metric = bpy.context.scene.unit_settings.system == 'METRIC'
    u_speed = "m/s" if metric else "u/s"

    lit = {KEY_ALIAS.get(k, k) for k in op.keys}
    fast = bool(op.keys & FAST_KEYS)
    slow = bool(op.keys & SLOW_KEYS)
    mult = (p.fast_mult if fast else 1.0) * (p.slow_mult if slow else 1.0)
    accent = COL_BOOST if fast and not slow else (COL_PRECISE if slow and not fast else COL_ACCENT)

    gpu.state.blend_set('ALPHA')

    # ---- crosshair --------------------------------------------------------
    cy = H * 0.5
    g, ln, th = 5 * s, 8 * s, max(1.0, 1.5 * s)
    for dx, dy, w, h in ((g, -th / 2, ln, th), (-g - ln, -th / 2, ln, th),
                         (-th / 2, g, th, ln), (-th / 2, -g - ln, th, ln)):
        rect(cx + dx - 1, cy + dy - 1, w + 2, h + 2, _a(COL_SHADOW, 0.6 * fade))
        rect(cx + dx, cy + dy, w, h, _a(COL_TEXT, 0.8 * fade))
    rect(cx - th, cy - th, th * 2, th * 2, _a(accent, fade))

    # ---- main panel (bottom) --------------------------------------------
    pw, ph = 490 * s, 80 * s
    px, py = cx - pw / 2, 48 * s
    slide = (1.0 - fade) * 14 * s
    py -= slide
    rect(px + 2 * s, py - 3 * s, pw, ph, _a(COL_SHADOW, 0.5 * fade), 12 * s)
    rect(px, py, pw, ph, _a(COL_BG, fade), 12 * s)
    rect_border(px, py, pw, ph, _a(COL_BORDER, fade), 12 * s)
    rect(px + 12 * s, py + ph - 2 * s, pw - 24 * s, 2 * s, _a(accent, 0.9 * fade), 1 * s)

    # keycaps
    k, gap = 24 * s, 4 * s
    kx0, ky0 = px + 14 * s, py + (ph - (2 * k + gap)) / 2
    for row, letters in ((1, "QWE"), (0, "ASD")):
        for i, ch in enumerate(letters):
            x = kx0 + i * (k + gap)
            y = ky0 + row * (k + gap)
            on = ch in lit
            rect(x, y, k, k, _a(accent if on else (1, 1, 1, 0.06), fade * (0.95 if on else 1.0)), 5 * s)
            if not on:
                rect_border(x, y, k, k, _a(COL_BORDER, fade), 5 * s)
            text(ch, x + k / 2, y + 7.5 * s, 12 * s,
                 _a((0.05, 0.06, 0.08, 1) if on else COL_DIM, fade), 'CENTER', shadow=False)
    # modifier pills
    mx = kx0 + 3 * k + 2 * gap + 8 * s
    for i, (label, on, col) in enumerate((("SHIFT", fast, COL_BOOST), ("CTRL", slow, COL_PRECISE))):
        y = ky0 + (1 - i) * (k + gap) + 3 * s
        rect(mx, y, 46 * s, k - 6 * s, _a(col if on else (1, 1, 1, 0.06), fade), 9 * s)
        text(label, mx + 23 * s, y + 5 * s, 9 * s,
             _a((0.05, 0.06, 0.08, 1) if on else COL_DIM, fade), 'CENTER', shadow=False)

    # divider
    dvx = mx + 58 * s
    rect(dvx, py + 12 * s, 1 * s, ph - 24 * s, _a(COL_BORDER, fade))

    # speed block
    sx0, sx1 = dvx + 14 * s, dvx + 14 * s + 190 * s
    text("SPEED", sx0, py + ph - 24 * s, 9 * s, _a(COL_DIM, fade))
    eff = p.speed * mult * getattr(op, "auto_factor", 1.0)
    vw = text(u_speed, sx1, py + ph - 26 * s, 10 * s, _a(COL_DIM, fade), 'RIGHT')
    text(f"{eff:.2f}", sx1 - vw - 5 * s, py + ph - 28 * s, 19 * s, _a(COL_TEXT, fade), 'RIGHT')
    segs = 24
    sg = 2 * s
    segw = ((sx1 - sx0) - sg * (segs - 1)) / segs
    t = _log_t(eff, 0.05, 2000.0)
    filled = t * segs
    for i in range(segs):
        x = sx0 + i * (segw + sg)
        h = (6 + 8 * (i / (segs - 1))) * s
        part = max(0.0, min(1.0, filled - i))
        rect(x, py + 22 * s, segw, h, _a(COL_OFF, fade), 1 * s)
        if part > 0:
            rect(x, py + 22 * s, segw, h, _a(accent, fade * (0.35 + 0.65 * part)), 1 * s)
    # live velocity bar
    cur = op.velocity.length
    vt = 0.0 if eff <= 0 else min(1.0, cur / eff)
    rect(sx0, py + 15 * s, sx1 - sx0, 3 * s, _a(COL_OFF, fade), 1.5 * s)
    rect(sx0, py + 15 * s, (sx1 - sx0) * vt, 3 * s, _a(COL_TEXT, 0.85 * fade), 1.5 * s)
    if fast or slow:
        tag = f"BOOST ×{p.fast_mult:g}" if fast and not slow else (
              f"PRECISE ×{p.slow_mult:g}" if slow and not fast else f"×{mult:g}")
        text(tag, sx0, py + 4 * s, 9 * s, _a(accent, fade), shadow=False)
    text(f"{cur:.2f} {u_speed} now", sx1, py + 4 * s, 9 * s, _a(COL_DIM, fade), 'RIGHT', shadow=False)

    # divider
    dv2 = sx1 + 14 * s
    rect(dv2, py + 12 * s, 1 * s, ph - 24 * s, _a(COL_BORDER, fade))

    # look + mode block
    lx0, lx1 = dv2 + 14 * s, px + pw - 14 * s
    text("LOOK", lx0, py + ph - 24 * s, 9 * s, _a(COL_DIM, fade))
    text(f"{p.sensitivity:.3f}°", lx1, py + ph - 26 * s, 13 * s, _a(COL_TEXT, fade), 'RIGHT')
    lt = _log_t(p.sensitivity, 0.01, 2.0)
    rect(lx0, py + 38 * s, lx1 - lx0, 5 * s, _a(COL_OFF, fade), 2.5 * s)
    rect(lx0, py + 38 * s, max(5 * s, (lx1 - lx0) * lt), 5 * s, _a(COL_ACCENT, fade), 2.5 * s)
    mode = "CAMERA" if op.camera is not None else "VIEW"
    mcol = COL_BOOST if op.camera is not None else COL_ACCENT
    rect(lx0, py + 10 * s, lx1 - lx0, 18 * s, _a(mcol, 0.18 * fade), 9 * s)
    rect_border(lx0, py + 10 * s, lx1 - lx0, 18 * s, _a(mcol, 0.7 * fade), 9 * s)
    text(mode, (lx0 + lx1) / 2, py + 15 * s, 9 * s, _a(mcol, fade), 'CENTER', shadow=False)

    # title + mode chips
    text("UNREAL CAMERA", px + 14 * s, py + ph + 8 * s, 10 * s, _a(COL_TEXT, 0.9 * fade))
    chips = []
    if getattr(op, "rec", None) is not None:
        secs = int(now - op.rec["t0"])
        blink = 1.0 if int(now * 2) % 2 == 0 else 0.35
        chips.append((f"● REC {secs // 60}:{secs % 60:02d}", COL_REC, blink))
    if p.walk_mode:
        chips.append((f"WALK {p.eye_height:.1f}", COL_PRECISE, 1.0))
    if p.auto_speed:
        chips.append((f"AUTO ×{getattr(op, 'auto_factor', 1.0):.2f}", COL_ACCENT, 1.0))
    if abs(getattr(op, "zoom", 1.0) - 1.0) > 0.02:
        chips.append((f"ZOOM ×{op.zoom:.1f}", COL_BOOST, 1.0))
    x = px + pw
    blf.size(0, 9 * s)
    for label, col, ca in chips:
        w = blf.dimensions(0, label)[0] + 14 * s
        x -= w
        rect(x, py + ph + 4 * s, w, 16 * s, _a(col, 0.18 * fade), 8 * s)
        rect_border(x, py + ph + 4 * s, w, 16 * s, _a(col, 0.7 * fade * ca), 8 * s)
        text(label, x + w / 2, py + ph + 8.5 * s, 9 * s, _a(col, fade * ca), 'CENTER', shadow=False)
        x -= 5 * s
    if p.show_hints:
        qe = "Q/E eye height" if p.walk_mode else "Q/E down/up"
        text(f"WASD move · {qe} · Wheel speed · Shift+Wheel look · Shift fast · Ctrl slow",
             cx, py - 16 * s, 9 * s, _a(COL_DIM, 0.85 * fade), 'CENTER')
        text("F fly to beacon · 1-9 bookmark (Ctrl save) · G walk · T auto speed · Z/C zoom · R record",
             cx, py - 29 * s, 9 * s, _a(COL_DIM, 0.85 * fade), 'CENTER')

    # ---- value popup -----------------------------------------------------
    if op.popup is not None:
        label, value, t0, col = op.popup
        age = now - t0
        if age < 1.1:
            a = 1.0 if age < 0.6 else max(0.0, 1.0 - (age - 0.6) / 0.5)
            rise = min(1.0, age / 0.12)
            y = cy - 70 * s - (1.0 - rise) * 8 * s
            text(label, cx, y + 26 * s, 10 * s, _a(COL_DIM, a * fade), 'CENTER')
            text(value, cx, y, 24 * s, _a(col, a * fade), 'CENTER')

    gpu.state.blend_set('NONE')


# --------------------------------------------------------------------------
# Preferences
# --------------------------------------------------------------------------
class UEFLY_Preferences(bpy.types.AddonPreferences):
    bl_idname = ADDON_ID

    speed: FloatProperty(
        name="Fly Speed", description="Movement speed in Blender units per second",
        default=5.0, min=0.01, max=10000.0, soft_max=200.0)
    wheel_step: FloatProperty(
        name="Wheel Step", description="Speed multiplier per mouse-wheel notch",
        default=1.25, min=1.01, max=3.0)
    sensitivity: FloatProperty(
        name="Look Sensitivity", description="Degrees of rotation per pixel of mouse movement",
        default=0.15, min=0.01, max=2.0)
    invert_y: BoolProperty(name="Invert Mouse Y", default=False)
    smoothing: FloatProperty(
        name="Movement Smoothing", description="0 = instant start/stop, 1 = very floaty",
        default=0.35, min=0.0, max=1.0, subtype='FACTOR')
    fast_mult: FloatProperty(name="Shift (Fast) Multiplier", default=4.0, min=1.0, max=50.0)
    slow_mult: FloatProperty(name="Ctrl (Slow) Multiplier", default=0.25, min=0.01, max=1.0)
    level_horizon: BoolProperty(
        name="Level Horizon On Start",
        description="Remove any camera roll when flying starts", default=True)
    click_context_menu: BoolProperty(
        name="Quick Tap Keeps Blender's Action",
        description="A short tap without moving does what Blender normally does: "
                    "RMB opens the context menu, Shift + RMB places the 3D cursor",
        default=True)
    show_hud: BoolProperty(
        name="Show HUD", description="Draw the flight HUD in the viewport while flying "
        "(off = plain text in the header)", default=True)
    show_hints: BoolProperty(name="Show Control Hints", default=True)
    walk_mode: BoolProperty(
        name="Walk Mode", default=False,
        description="Stay a set height above the ground while flying (G toggles it in flight)")
    eye_height: FloatProperty(name="Eye Height", default=1.8, min=0.1, max=500.0,
                              description="Height above the ground in walk mode (Q/E adjust it)")
    auto_speed: BoolProperty(
        name="Auto Speed", default=False,
        description="Scale speed with distance to the nearest surface (T toggles it in flight)")
    auto_ref: FloatProperty(
        name="Auto Speed Distance", default=10.0, min=0.1, max=10000.0,
        description="At this distance from surfaces you fly at your normal speed; "
                    "closer is slower, farther is faster")
    tab_first: BoolProperty(
        name="Put Tab at the Top",
        description="Place the Unreal Camera sidebar tab right after Blender's own tabs "
                    "(re-registers other add-ons' sidebar panels once; their data isn't touched)",
        default=True, update=lambda self, context: _move_tab_to_top() if self.tab_first else None)

    def draw(self, context):
        col = self.layout.column()
        col.prop(self, "speed")
        col.prop(self, "wheel_step")
        col.prop(self, "sensitivity")
        col.prop(self, "invert_y")
        col.prop(self, "smoothing")
        row = col.row(align=True)
        row.prop(self, "fast_mult")
        row.prop(self, "slow_mult")
        col.prop(self, "level_horizon")
        row = col.row(align=True)
        row.prop(self, "walk_mode")
        row.prop(self, "eye_height")
        row = col.row(align=True)
        row.prop(self, "auto_speed")
        row.prop(self, "auto_ref")
        col.prop(self, "click_context_menu")
        row = col.row(align=True)
        row.prop(self, "show_hud")
        sub = row.row()
        sub.active = self.show_hud
        sub.prop(self, "show_hints")
        col.prop(self, "tab_first")
        box = col.box()
        box.label(text="Hold RMB in the viewport: mouse = look, WASD = move, Q/E = down/up.", icon='INFO')
        box.label(text="Wheel = speed, Shift+Wheel = look sensitivity, Shift = fast, Ctrl = slow.")
        box.label(text="Shift + RMB: drag = orbit (uses Blender's orbit settings), tap = place 3D cursor.")
        box.label(text="In paint modes, RMB is left to Blender while a stencil texture or clone brush is active.")
        box.label(text="Camera view + 'Lock Camera to View' flies the scene camera.")
        box.label(text="Right-click-select users: rebind 'Unreal Camera' in Keymap preferences.")


# --------------------------------------------------------------------------
# Operator
# --------------------------------------------------------------------------
class VIEW3D_OT_ue_fly(bpy.types.Operator):
    """Unreal-style fly navigation: hold RMB, look with mouse, move with WASD/QE"""
    bl_idname = "view3d.ue_fly"
    bl_label = "Unreal Camera"
    bl_options = {'BLOCKING'}

    @classmethod
    def poll(cls, context):
        return (context.area is not None and context.area.type == 'VIEW_3D'
                and context.region is not None and context.region.type == 'WINDOW'
                and context.region_data is not None)

    # ---- setup -----------------------------------------------------------
    def invoke(self, context, event):
        self.orbit = bool(event.shift)        # Shift + RMB = orbit / place 3D cursor
        if not self.orbit and _rmb_owned_by_paint(context):
            return {'PASS_THROUGH'}           # let Blender's stencil / clone control have RMB
        self.prefs = get_prefs(context)
        self.rv3d = context.region_data
        self.space = context.space_data
        self.area = context.area
        self.region = context.region
        self.window = context.window

        self.start_mouse = (event.mouse_x, event.mouse_y)
        self.center = (self.region.x + self.region.width // 2,
                       self.region.y + self.region.height // 2)
        self.start_time = self.last_time = time.perf_counter()

        self.active = False
        self.keys = set()
        self.pivot = None
        self.velocity = Vector((0.0, 0.0, 0.0))
        self.camera = None
        self.moved_camera = False
        self.activate_time = self.start_time
        self.popup = None
        self._hud = None
        self.glide = None            # smooth move to a bookmark / beacon
        self.rec = None              # camera path recording
        self.zoom = 1.0              # Z / C zoom multiplier
        self.base_lens = None
        self.auto_factor = 1.0       # auto speed multiplier
        self._near = None
        self._ray_t = 0.0
        self._ground = None
        self._ground_t = 0.0
        self._rec_redraw = 0.0

        wm = context.window_manager
        self.timer = wm.event_timer_add(1.0 / 120.0, window=self.window)
        wm.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _activate(self, context):
        if self.active:
            return
        if self.orbit:
            return self._activate_orbit(context)
        self.active = True
        _FLY["op"] = self
        rv3d = self.rv3d

        if rv3d.view_perspective == 'CAMERA':
            cam = context.scene.camera
            if cam is not None and self.space.lock_camera:
                self.camera = cam                      # fly the actual camera
            else:
                rv3d.view_perspective = 'PERSP'        # pop out, keep camera's spot
                if cam is not None:
                    mw = cam.matrix_world
                    self._set(mw.translation.copy(), mw.to_3x3().normalized().to_quaternion())
        elif rv3d.view_perspective == 'ORTHO':
            rv3d.view_perspective = 'PERSP'

        if self.prefs.level_horizon:
            eye, rot = self._get()
            fwd = rot @ Vector((0.0, 0.0, -1.0))
            if abs(fwd.z) < 0.98:
                self._set(eye, fwd.to_track_quat('-Z', 'Y'))

        self.window.cursor_modal_set('NONE')
        self.window.cursor_warp(*self.center)
        self.activate_time = time.perf_counter()
        self.base_lens = self._get_lens()
        if self.prefs.show_hud:
            self._hud = bpy.types.SpaceView3D.draw_handler_add(
                draw_hud, (self,), 'WINDOW', 'POST_PIXEL')
        self._update_header(context)

    def _activate_orbit(self, context):
        self.active = True
        rv3d = self.rv3d
        if rv3d.view_perspective == 'CAMERA':
            cam = context.scene.camera
            if cam is not None and self.space.lock_camera:
                self.camera = cam
            else:
                rv3d.view_perspective = 'PERSP'
                if cam is not None:
                    mw = cam.matrix_world
                    self._set(mw.translation.copy(), mw.to_3x3().normalized().to_quaternion())
        eye, rot = self._get()
        self.pivot = self._orbit_pivot(context, eye, rot)
        self.window.cursor_modal_set('NONE')
        self.window.cursor_warp(*self.center)

    def _orbit_pivot(self, context, eye, rot):
        # Respect Blender's "Orbit Around Selection" preference (object mode).
        if context.preferences.inputs.use_rotate_around_active and context.mode == 'OBJECT':
            sel = [o for o in context.selected_objects if o.visible_get()]
            if sel:
                c = Vector((0.0, 0.0, 0.0))
                for o in sel:
                    c += o.matrix_world.translation
                return c / len(sel)
        if self.camera is not None:
            return eye + (rot @ Vector((0.0, 0.0, -1.0))) * self.rv3d.view_distance
        return self.rv3d.view_location.copy()

    def _orbit_step(self, dx, dy):
        inputs = bpy.context.preferences.inputs
        s = getattr(inputs, "view_rotate_sensitivity_turntable", math.radians(0.4))
        eye, rot = self._get()
        new = Quaternion((0.0, 0.0, 1.0), -dx * s) @ rot
        cand = new @ Quaternion((1.0, 0.0, 0.0), dy * s)
        up_now = (new @ Vector((0.0, 1.0, 0.0))).z
        up_new = (cand @ Vector((0.0, 1.0, 0.0))).z
        if up_new > 0.01 or up_new > up_now:
            new = cand
        q_world = new @ rot.inverted()
        self._set(self.pivot + q_world @ (eye - self.pivot), new)

    # ---- view / camera access -------------------------------------------
    def _get(self):
        if self.camera is not None:
            mw = self.camera.matrix_world
            return mw.translation.copy(), mw.to_3x3().normalized().to_quaternion()
        rv3d = self.rv3d
        rot = rv3d.view_rotation.copy()
        eye = rv3d.view_location + rot @ Vector((0.0, 0.0, rv3d.view_distance))
        return eye, rot

    def _set(self, eye, rot):
        rot = rot.normalized()
        if self.camera is not None:
            scale = self.camera.matrix_world.to_scale()
            self.camera.matrix_world = Matrix.LocRotScale(eye, rot, scale)
            self.moved_camera = True
        else:
            rv3d = self.rv3d
            rv3d.view_rotation = rot
            rv3d.view_location = eye - rot @ Vector((0.0, 0.0, rv3d.view_distance))
        self.area.tag_redraw()

    # ---- behaviour -------------------------------------------------------
    def _look(self, dx, dy):
        p = self.prefs
        s = math.radians(p.sensitivity)
        if p.invert_y:
            dy = -dy
        eye, rot = self._get()
        new = Quaternion((0.0, 0.0, 1.0), -dx * s) @ rot          # yaw around world Z
        cand = new @ Quaternion((1.0, 0.0, 0.0), dy * s)          # pitch around local X
        up_now = (new @ Vector((0.0, 1.0, 0.0))).z
        up_new = (cand @ Vector((0.0, 1.0, 0.0))).z
        if up_new > 0.01 or up_new > up_now:                       # don't flip over the top
            new = cand
        self._set(eye, new)

    # ---- lens / scene queries ------------------------------------------
    def _get_lens(self):
        if self.camera is not None and self.camera.type == 'CAMERA':
            return self.camera.data.lens
        return self.space.lens

    def _set_lens(self, value):
        if self.camera is not None and self.camera.type == 'CAMERA':
            self.camera.data.lens = value
        else:
            self.space.lens = value

    def _ray(self, origin, direction, dist):
        try:
            depsgraph = bpy.context.evaluated_depsgraph_get()
            hit, loc, _n, _i, obj, _m = bpy.context.scene.ray_cast(
                depsgraph, origin, direction, distance=dist)
        except Exception:
            return None
        if not hit or (self.camera is not None and obj == self.camera):
            return None
        return loc

    def _nearest_surface(self, eye, fwd, right):
        down = Vector((0.0, 0.0, -1.0))
        dirs = (fwd, down, fwd + down, right, -right, fwd + right, fwd - right)
        best = None
        reach = self.prefs.auto_ref * 40.0
        for d in dirs:
            if d.length_squared < 1e-8:
                continue
            loc = self._ray(eye, d.normalized(), reach)
            if loc is not None:
                dist = (loc - eye).length
                best = dist if best is None else min(best, dist)
        return best

    # ---- glide (bookmarks, fly-to-beacon) --------------------------------
    def _start_glide(self, eye1, rot1):
        eye0, rot0 = self._get()
        dist = (eye1 - eye0).length
        self.glide = {"eye0": eye0, "rot0": rot0, "eye1": eye1, "rot1": rot1.normalized(),
                      "t0": time.perf_counter(), "dur": max(0.35, min(1.4, 0.35 + dist / 250.0))}
        self.velocity.zero()

    def _popup(self, label, value, col=None):
        self.popup = (label, value, time.perf_counter(), col or COL_TEXT)
        if self._hud is not None:
            self.area.tag_redraw()

    def _fly_to_beacon(self, context):
        st = getattr(context.scene, "unreal_cam", None)
        eye, rot = self._get()
        fwd = rot @ Vector((0.0, 0.0, -1.0))
        best = None
        for b in (st.beacons if st else ()):
            obj = b.target
            if not b.enabled or obj is None:
                continue
            corners = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
            center = sum(corners, Vector((0.0, 0.0, 0.0))) / 8.0
            to = center - eye
            if to.length < 1e-4:
                continue
            ang = fwd.angle(to)
            if best is None or ang < best[0]:
                radius = max((c - center).length for c in corners)
                best = (ang, b, center, radius)
        if best is None:
            self._popup("FLY TO BEACON", "no beacons", COL_DIM)
            return
        _ang, b, center, radius = best
        back = eye - center
        if back.length < 1e-4:
            back = -fwd
        # frame the object, but never end up farther away than you started
        stand = min(max(radius * 1.6, 2.0), max(back.length * 0.6, radius * 1.05, 2.0))
        goal_eye = center + back.normalized() * stand
        goal_rot = (center - goal_eye).normalized().to_track_quat('-Z', 'Y')
        self._start_glide(goal_eye, goal_rot)
        rgb = tuple(b.color)
        self._popup("FLYING TO", b.name or b.target.name, (rgb[0], rgb[1], rgb[2], 1.0))

    # ---- bookmarks ---------------------------------------------------------
    def _save_bookmark(self, context, slot):
        st = context.scene.unreal_cam
        eye, rot = self._get()
        bm = next((x for x in st.bookmarks if x.slot == slot), None)
        if bm is None:
            bm = st.bookmarks.add()
            bm.slot = slot
            bm.name = f"View {slot}"
        bm.eye = eye
        bm.rot = (rot.w, rot.x, rot.y, rot.z)
        self._popup("BOOKMARK SAVED", f"{slot} · {bm.name}", COL_PRECISE)

    def _goto_bookmark(self, context, slot):
        st = context.scene.unreal_cam
        bm = next((x for x in st.bookmarks if x.slot == slot), None)
        if bm is None:
            self._popup(f"BOOKMARK {slot}", "empty · Ctrl+" + str(slot) + " to save", COL_DIM)
            return
        self._start_glide(Vector(bm.eye), Quaternion(bm.rot))
        self._popup(f"BOOKMARK {slot}", bm.name, COL_PRECISE)

    # ---- camera path recording ---------------------------------------------
    def _toggle_record(self, context):
        if self.rec is None:
            r = context.scene.render
            self.rec = {"t0": time.perf_counter(), "fps": r.fps / r.fps_base, "samples": []}
            self._popup("RECORDING", "R to stop", COL_REC)
        else:
            self._stop_record(context)

    def _record(self, now):
        rec = self.rec
        if rec is None:
            return
        n = int((now - rec["t0"]) * rec["fps"]) + 1
        if n > REC_MAX_FRAMES:
            self._stop_record(bpy.context)
            return
        if len(rec["samples"]) < n:
            eye, rot = self._get()
            if self.camera is not None and self.camera.type == 'CAMERA':
                lens = self.camera.data.lens
            else:
                lens = self.space.lens / 2.0     # viewport lens -> 36 mm sensor camera lens
            while len(rec["samples"]) < n:
                rec["samples"].append((eye.copy(), rot.copy(), lens))

    def _stop_record(self, context):
        rec, self.rec = self.rec, None
        if rec is None or len(rec["samples"]) < 2:
            self._popup("RECORDING", "too short, nothing saved", COL_DIM)
            return
        try:
            obj, f0, f1 = build_flythrough_camera(context, rec["samples"], self.camera, self.space)
            self.recorded = getattr(self, "recorded", []) + [obj.name]
            self._popup("CAMERA PATH SAVED", f"{obj.name} · frames {f0}-{f1}", COL_PRECISE)
        except Exception as exc:
            print("Unreal Camera: couldn't build camera path:", exc)
            self._popup("RECORDING FAILED", str(exc)[:40], COL_REC)

    # ---- per-frame update --------------------------------------------------
    def _tick(self):
        now = time.perf_counter()
        dt = min(now - self.last_time, 0.1)
        self.last_time = now
        if not self.active or self.orbit:
            return
        p = self.prefs
        lens_changed = False

        # Z / C zoom, eases back when released
        zin, zout = 'Z' in self.keys, 'C' in self.keys
        if zin and not zout:
            self.zoom = min(ZOOM_MAX, self.zoom * math.exp(dt * 1.1))
        elif zout and not zin:
            self.zoom = max(ZOOM_MIN, self.zoom * math.exp(-dt * 1.1))
        elif abs(self.zoom - 1.0) > 1e-3:
            self.zoom += (1.0 - self.zoom) * min(1.0, dt * 10.0)
        else:
            self.zoom = 1.0
        if self.base_lens is not None:
            want = self.base_lens * self.zoom
            if abs(self._get_lens() - want) > 1e-4:
                self._set_lens(want)
                lens_changed = True

        eye, rot = self._get()

        if self.glide is not None:
            g = self.glide
            t = min(1.0, (now - g["t0"]) / g["dur"])
            e = 1.0 - (1.0 - t) ** 3
            self._set(g["eye0"].lerp(g["eye1"], e), g["rot0"].slerp(g["rot1"], e))
            if t >= 1.0:
                self.glide = None
            self._record(now)
            return

        axes = [0, 0, 0]
        for k in self.keys:
            if k in MOVE_KEYS:
                axis, sign = MOVE_KEYS[k]
                axes[axis] += sign

        fwd = rot @ Vector((0.0, 0.0, -1.0))
        right = rot @ Vector((1.0, 0.0, 0.0))
        if p.walk_mode:
            flat_f = Vector((fwd.x, fwd.y, 0.0))
            flat_r = Vector((right.x, right.y, 0.0))
            flat_f = flat_f.normalized() if flat_f.length > 1e-6 else Vector((0.0, 0.0, 0.0))
            flat_r = flat_r.normalized() if flat_r.length > 1e-6 else Vector((0.0, 0.0, 0.0))
            direction = flat_f * axes[0] + flat_r * axes[1]
            if axes[2]:
                p.eye_height = max(0.1, min(500.0, p.eye_height + axes[2] * max(0.5, p.speed * 0.25) * dt))
        else:
            direction = fwd * axes[0] + right * axes[1] + Vector((0.0, 0.0, 1.0)) * axes[2]
        if direction.length_squared > 1e-12:
            direction.normalize()

        speed = p.speed
        if self.keys & FAST_KEYS:
            speed *= p.fast_mult
        if self.keys & SLOW_KEYS:
            speed *= p.slow_mult
        if p.auto_speed:
            if now - self._ray_t > 0.1:
                self._ray_t = now
                self._near = self._nearest_surface(eye, fwd, right)
            d = self._near if self._near is not None else p.auto_ref * 8.0
            target_f = max(AUTO_MIN, min(AUTO_MAX, d / p.auto_ref))
            self.auto_factor += (target_f - self.auto_factor) * min(1.0, dt * 4.0)
            speed *= self.auto_factor
        else:
            self.auto_factor = 1.0
        target = direction * speed

        if p.smoothing <= 0.0:
            self.velocity = target
        else:
            k = 4.0 + (1.0 - p.smoothing) * 36.0
            self.velocity = self.velocity.lerp(target, 1.0 - math.exp(-k * dt))

        new_eye = eye + self.velocity * dt
        moved = self.velocity.length_squared > 1e-10
        if not moved:
            self.velocity.zero()

        if p.walk_mode:
            if now - self._ground_t > 1.0 / 30.0:
                self._ground_t = now
                hit = self._ray(new_eye + Vector((0.0, 0.0, 0.5)), Vector((0.0, 0.0, -1.0)), 5000.0)
                self._ground = hit.z if hit is not None else None
            if self._ground is not None:
                tz = self._ground + p.eye_height
                if abs(tz - new_eye.z) > 1e-4:
                    new_eye.z += (tz - new_eye.z) * min(1.0, dt * 12.0)
                    moved = True

        if moved:
            self._set(new_eye, rot)
        elif lens_changed:
            self.area.tag_redraw()
        elif self._hud is not None and (now - self.activate_time < 0.3 or (
                self.popup is not None and now - self.popup[2] < 1.2)):
            self.area.tag_redraw()       # keep HUD fade-in / popups animating
        elif self.rec is not None and now - self._rec_redraw > 0.1:
            self._rec_redraw = now       # recording timer
            self.area.tag_redraw()
        elif now - getattr(self, "_last_pulse", 0.0) > 1.0 / 30.0 and _beacons_visible():
            self._last_pulse = now       # keep beacon pulse alive while hovering in place
            self.area.tag_redraw()
        self._record(now)

    def _update_header(self, context):
        p = self.prefs
        if self._hud is not None:
            self.area.header_text_set(None)
            self.area.tag_redraw()
            return
        what = "Unreal Camera (piloting scene camera)" if self.camera else "Unreal Camera"
        self.area.header_text_set(
            f"{what}   Speed: {p.speed:.2f} u/s   Look: {p.sensitivity:.3f}°/px   "
            f"[WASD] move  [Q/E] down/up  [Wheel] speed  [Shift+Wheel] look sens  "
            f"[Shift] fast  [Ctrl] slow")

    # ---- modal loop -------------------------------------------------------
    def modal(self, context, event):
        t = event.type

        if (t == 'RIGHTMOUSE' and event.value == 'RELEASE') or t == 'ESC':
            return self._finish(context)

        if t == 'TIMER':
            self._tick()
            return {'RUNNING_MODAL'}

        if t in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
            step = self._orbit_step if self.orbit else self._look
            if not self.active:
                dx = event.mouse_x - self.start_mouse[0]
                dy = event.mouse_y - self.start_mouse[1]
                if abs(dx) + abs(dy) > CLICK_DRAG_PX:
                    self._activate(context)
                    step(dx, dy)
            else:
                dx = event.mouse_x - self.center[0]
                dy = event.mouse_y - self.center[1]
                if dx or dy:
                    if self.glide is None:
                        step(dx, dy)
                    self.window.cursor_warp(*self.center)
            return {'RUNNING_MODAL'}

        if self.orbit:                       # orbit only uses the mouse
            return {'RUNNING_MODAL'}

        if t in {'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            self._activate(context)
            p = self.prefs
            step = p.wheel_step if t == 'WHEELUPMOUSE' else 1.0 / p.wheel_step
            if self.keys & FAST_KEYS:
                p.sensitivity = max(0.01, min(2.0, p.sensitivity * step))
                self.popup = ("LOOK SENSITIVITY", f"{p.sensitivity:.3f}°",
                              time.perf_counter(), COL_ACCENT)
            else:
                p.speed = max(0.01, min(10000.0, p.speed * step))
                self.popup = ("FLY SPEED", f"{p.speed:.2f}", time.perf_counter(), COL_TEXT)
            self._update_header(context)
            return {'RUNNING_MODAL'}

        if t in NUMBER_KEYS and event.value == 'PRESS':
            self._activate(context)
            slot = NUMBER_KEYS[t]
            if event.ctrl:
                self._save_bookmark(context, slot)
            else:
                self._goto_bookmark(context, slot)
            return {'RUNNING_MODAL'}

        if t in TOGGLE_KEYS and event.value == 'PRESS' and not event.is_repeat:
            self._activate(context)
            p = self.prefs
            if t == 'F':
                self._fly_to_beacon(context)
            elif t == 'G':
                p.walk_mode = not p.walk_mode
                self._ground = None
                self._popup("WALK MODE", f"on · eye {p.eye_height:.1f}" if p.walk_mode else "off",
                            COL_PRECISE if p.walk_mode else COL_DIM)
            elif t == 'T':
                p.auto_speed = not p.auto_speed
                self._ray_t = 0.0
                self._popup("AUTO SPEED", "on" if p.auto_speed else "off",
                            COL_ACCENT if p.auto_speed else COL_DIM)
            elif t == 'R':
                self._toggle_record(context)
            return {'RUNNING_MODAL'}

        if t in MOVE_KEYS or t in FAST_KEYS or t in SLOW_KEYS or t in ZOOM_KEYS:
            if event.value == 'PRESS':
                self.keys.add(t)
                if t in MOVE_KEYS or t in ZOOM_KEYS:
                    self._activate(context)
            elif event.value == 'RELEASE':
                self.keys.discard(t)
            if self._hud is not None:
                self.area.tag_redraw()
            return {'RUNNING_MODAL'}

        return {'RUNNING_MODAL'}

    def _cleanup(self, context):
        if _FLY["op"] is self:
            _FLY["op"] = None
        if self.timer is not None:
            context.window_manager.event_timer_remove(self.timer)
            self.timer = None
        if self._hud is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self._hud, 'WINDOW')
            self._hud = None
            self.area.tag_redraw()
        if self.base_lens is not None and abs(self._get_lens() - self.base_lens) > 1e-4:
            self._set_lens(self.base_lens)
            self.base_lens = None
        if self.active:
            self.window.cursor_modal_restore()
            self.window.cursor_warp(*self.start_mouse)
            self.area.header_text_set(None)

    def _finish(self, context):
        if self.active and not self.orbit and self.rec is not None:
            self._stop_record(context)
        self._cleanup(context)
        if getattr(self, "recorded", None):
            try:
                bpy.ops.ed.undo_push(message="Record Camera Path")
            except RuntimeError:
                pass

        if self.orbit and not self.active and self.prefs.click_context_menu:
            # Shift + RMB without dragging: place the 3D cursor, as Blender normally does.
            try:
                bpy.ops.view3d.cursor3d('INVOKE_DEFAULT')
            except RuntimeError:
                pass
        elif (not self.active and self.prefs.click_context_menu
                and time.perf_counter() - self.start_time < CLICK_TIME):
            self._open_context_menu(context)
        elif self.moved_camera:
            try:
                bpy.ops.ed.undo_push(message="Fly Camera")
            except RuntimeError:
                pass
        return {'FINISHED'}

    def _open_context_menu(self, context):
        entry = CONTEXT_MENUS.get(context.mode)
        if entry is None:
            return
        kind, name = entry
        if not hasattr(bpy.types, name):
            return
        try:
            if kind == 'MENU':
                bpy.ops.wm.call_menu('INVOKE_DEFAULT', name=name)
            else:
                bpy.ops.wm.call_panel('INVOKE_DEFAULT', name=name)
        except RuntimeError:
            pass

    def cancel(self, context):
        self._cleanup(context)


# --------------------------------------------------------------------------
# Beacons: glowing viewport markers for chosen objects
# --------------------------------------------------------------------------
BEACON_SHAPES = (
    ('DIAMOND', "Diamond", "", 'KEYFRAME_HLT', 0),
    ('CIRCLE', "Circle", "", 'RADIOBUT_ON', 1),
    ('STAR', "Star", "", 'SOLO_ON', 2),
    ('PIN', "Pin", "", 'PINNED', 3),
    ('FLAG', "Flag", "", 'BOOKMARKS', 4),
    ('SQUARE', "Square", "", 'SNAP_FACE', 5),
    ('TRIANGLE', "Triangle", "", 'TRIA_DOWN', 6),
    ('CROSS', "Cross", "", 'ADD', 7),
)
SHAPE_ICONS = {item[0]: item[3] for item in BEACON_SHAPES}
BEACON_PALETTE = ((1.0, 0.55, 0.15), (0.25, 0.75, 1.0), (0.45, 0.95, 0.5),
                  (1.0, 0.42, 0.72), (1.0, 0.86, 0.25), (0.72, 0.52, 1.0))

_FLY = {"op": None}            # the active fly operator, so beacons know when you're flying
_beacon_state = {"handle": None, "rings": None, "error": False}


def _beacons_visible():
    st = getattr(bpy.context.scene, "unreal_cam", None)
    return st is not None and st.show_beacons and any(b.enabled for b in st.beacons)


def _redraw_update(self, context):
    _redraw_views()


def _redraw_views(*_args):
    wm = getattr(bpy.context, "window_manager", None)
    if wm is None:
        return
    for win in wm.windows:
        for area in win.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def _circle_pts(x, y, r, seg=20):
    return [(x + r * math.cos(2 * math.pi * i / seg), y + r * math.sin(2 * math.pi * i / seg))
            for i in range(seg)]


def _fan(pts, c):
    verts = []
    for i in range(len(pts)):
        verts += [c, pts[i], pts[(i + 1) % len(pts)]]
    return verts


def _quad(x, y, w, h):
    return [(x, y), (x + w, y), (x + w, y + h), (x, y), (x + w, y + h), (x, y + h)]


def _disc(x, y, r, color, seg=24):
    _tris(_fan(_circle_pts(x, y, r, seg), (x, y)), color)


def _shape_tris(shape, x, y, r):
    if shape == 'CIRCLE':
        return _fan(_circle_pts(x, y, r * 0.8), (x, y))
    if shape == 'SQUARE':
        q = r * 0.72
        return _quad(x - q, y - q, 2 * q, 2 * q)
    if shape == 'STAR':
        pts = []
        for i in range(10):
            ang = math.pi / 2 + i * math.pi / 5
            rr = r if i % 2 == 0 else r * 0.45
            pts.append((x + rr * math.cos(ang), y + rr * math.sin(ang)))
        return _fan(pts, (x, y))
    if shape == 'TRIANGLE':
        return [(x - r * 0.85, y + r * 0.6), (x + r * 0.85, y + r * 0.6), (x, y - r * 0.9)]
    if shape == 'CROSS':
        t = r * 0.3
        return _quad(x - r, y - t, 2 * r, 2 * t) + _quad(x - t, y - r, 2 * t, 2 * r)
    if shape == 'PIN':
        cy, rr = y + r * 0.3, r * 0.62
        return (_fan(_circle_pts(x, cy, rr, 18), (x, cy))
                + [(x - rr * 0.82, cy - rr * 0.55), (x + rr * 0.82, cy - rr * 0.55), (x, y - r)])
    if shape == 'FLAG':
        return (_quad(x - r * 0.62, y - r, r * 0.2, r * 2)
                + [(x - r * 0.42, y + r), (x + r * 0.85, y + r * 0.42), (x - r * 0.42, y - r * 0.15)])
    # DIAMOND
    return _fan([(x, y + r), (x + r * 0.72, y), (x, y - r), (x - r * 0.72, y)], (x, y))


def _draw_beacon_icon(shape, x, y, r, rgb, a):
    for k, ga in ((2.7, 0.045), (2.1, 0.075), (1.6, 0.12)):      # soft glow halo
        _disc(x, y, r * k, (rgb[0], rgb[1], rgb[2], ga * a))
    _tris(_shape_tris(shape, x, y, r * 1.12), (0.0, 0.0, 0.0, 0.35 * a))
    _tris(_shape_tris(shape, x, y, r), (rgb[0], rgb[1], rgb[2], a))
    hot = tuple(c + (1.0 - c) * 0.65 for c in rgb)              # bright "emissive" core
    _tris(_shape_tris(shape, x, y, r * 0.42), (hot[0], hot[1], hot[2], a))


def draw_beacons():
    """POST_PIXEL callback for every 3D viewport."""
    ctx = bpy.context
    try:
        allowed = _beacon_draw_allowed(ctx)
        if allowed is None:
            return
        st, flying = allowed
        _draw_beacons(ctx.region, ctx.region_data, st, st.beacons, flying, ctx.view_layer)
    except Exception as exc:
        if not _beacon_state["error"]:
            _beacon_state["error"] = True
            print("Unreal Camera beacon error:", exc)


def _draw_beacons(region, rv3d, st, beacons, flying, view_layer):
    s = bpy.context.preferences.system.ui_scale
    W, H = region.width, region.height
    cx, cy, half = W * 0.5, H * 0.5, min(W, H)
    pm = rv3d.perspective_matrix
    eye = rv3d.view_matrix.inverted().translation
    r = 7.0 * s * st.beacon_size
    pulse = 0.8 + 0.2 * math.sin(time.perf_counter() * 2.6) if flying else 1.0
    unit = "m" if bpy.context.scene.unit_settings.system == 'METRIC' else "u"

    gpu.state.blend_set('ALPHA')
    for b in beacons:
        obj = b.target
        if not b.enabled or obj is None:
            continue
        try:
            if not obj.visible_get(view_layer=view_layer):
                continue
        except (TypeError, RuntimeError):
            pass
        rgb = tuple(b.color)
        mw = obj.matrix_world
        corners = [mw @ Vector(c) for c in obj.bound_box]
        mid = sum(corners, Vector((0.0, 0.0, 0.0))) / 8.0
        anchor = Vector((mid.x, mid.y, max(c.z for c in corners)))
        dist = (anchor - eye).length
        size = max(max(obj.dimensions), 0.5)
        a = 1.0
        if dist < size * 3.0:                                  # fade out when you're right on it
            a = max(0.15, min(1.0, (dist - size * 0.5) / (size * 2.5)))

        v = pm @ Vector((anchor.x, anchor.y, anchor.z, 1.0))
        if v.w > 1e-6:
            sx = (v.x / v.w * 0.5 + 0.5) * W
            sy = (v.y / v.w * 0.5 + 0.5) * H
            if 0.0 <= sx <= W and 0.0 <= sy <= H:
                iy = sy + r * 1.9
                rect(sx - 0.5 * s, sy, 1.0 * s, iy - r - sy, (rgb[0], rgb[1], rgb[2], 0.35 * a))
                _disc(sx, sy, 1.6 * s, (rgb[0], rgb[1], rgb[2], 0.6 * a))
                _draw_beacon_icon(b.shape, sx, iy, r, rgb, a * pulse)
                dc = math.hypot(sx - cx, iy - cy) / half
                la = 1.0 if st.always_labels else max(0.0, min(1.0, (0.2 - dc) / 0.08))
                if la > 0.01:
                    tx = sx + r * 1.9
                    text(b.name or obj.name, tx, iy + 1 * s, 11 * s,
                         (COL_TEXT[0], COL_TEXT[1], COL_TEXT[2], la * a))
                    text(f"{dist:.1f} {unit}", tx, iy - 11 * s, 9 * s,
                         (rgb[0], rgb[1], rgb[2], 0.85 * la * a))
                continue
            ndx, ndy = v.x / v.w, v.y / v.w
        else:
            ndx, ndy = v.x, v.y                                   # behind you
        if not flying:
            continue
        # off-screen: small arrow on the screen edge pointing toward it
        dx, dy = ndx * W * 0.5, ndy * H * 0.5
        ln = math.hypot(dx, dy)
        if ln < 1e-6:
            dx, dy, ln = 0.0, -1.0, 1.0
        m = 36 * s
        t = min((W * 0.5 - m) / abs(dx) if abs(dx) > 1e-6 else 1e9,
                (H * 0.5 - m) / abs(dy) if abs(dy) > 1e-6 else 1e9)
        ex, ey = cx + dx * t, cy + dy * t
        ux, uy = dx / ln, dy / ln
        px, py = -uy, ux
        tip = (ex + ux * 13 * s, ey + uy * 13 * s)
        b1 = (ex + ux * 4 * s + px * 6 * s, ey + uy * 4 * s + py * 6 * s)
        b2 = (ex + ux * 4 * s - px * 6 * s, ey + uy * 4 * s - py * 6 * s)
        _tris([tip, b1, b2], (rgb[0], rgb[1], rgb[2], 0.8 * pulse))
        _draw_beacon_icon(b.shape, ex - ux * 7 * s, ey - uy * 7 * s, r * 0.75, rgb, 0.7 * pulse)
    gpu.state.blend_set('NONE')


def build_flythrough_camera(context, samples, src_cam, space):
    """Turn recorded (eye, rotation, lens) samples into a keyframed camera.
    One sample per scene frame, starting at the current frame."""
    scene = context.scene
    cam_data = bpy.data.cameras.new("UC_Flythrough")
    if src_cam is not None and src_cam.type == 'CAMERA':
        cam_data.sensor_width = src_cam.data.sensor_width
        cam_data.sensor_fit = src_cam.data.sensor_fit
        cam_data.clip_start, cam_data.clip_end = src_cam.data.clip_start, src_cam.data.clip_end
    else:
        cam_data.sensor_width = 36.0
        cam_data.clip_start, cam_data.clip_end = space.clip_start, space.clip_end
    obj = bpy.data.objects.new("UC_Flythrough", cam_data)
    coll = bpy.data.collections.get("Unreal Camera Paths")
    if coll is None:
        coll = bpy.data.collections.new("Unreal Camera Paths")
    if coll.name not in {c.name for c in scene.collection.children_recursive}:
        scene.collection.children.link(coll)
    coll.objects.link(obj)
    obj.rotation_mode = 'XYZ'
    lenses = [smp[2] for smp in samples]
    lens_varies = max(lenses) - min(lenses) > 0.01
    cam_data.lens = lenses[0]
    f0 = scene.frame_current
    prev = None
    for i, (eye, rot, lens) in enumerate(samples):
        f = f0 + i
        euler = rot.to_euler('XYZ', prev) if prev is not None else rot.to_euler('XYZ')
        prev = euler
        obj.location = eye
        obj.rotation_euler = euler
        obj.keyframe_insert("location", frame=f)
        obj.keyframe_insert("rotation_euler", frame=f)
        if lens_varies:
            cam_data.lens = lens
            cam_data.keyframe_insert("lens", frame=f)
    return obj, f0, f0 + len(samples) - 1


def _beacon_draw_allowed(ctx):
    """Shared visibility rules for beacon icons and rings. Returns (settings, flying) or None."""
    st = getattr(ctx.scene, "unreal_cam", None)
    if st is None or not st.show_beacons or len(st.beacons) == 0:
        return None
    space, region, rv3d = ctx.space_data, ctx.region, ctx.region_data
    if rv3d is None or space is None or not space.overlay.show_overlays:
        return None
    op = _FLY["op"]
    flying = op is not None and op.region == region
    if st.show_mode == 'FLYING' and not flying:
        return None
    return st, flying


def draw_beacon_rings():
    """POST_VIEW callback: faint distance rings around beacons that have a radius set."""
    ctx = bpy.context
    try:
        allowed = _beacon_draw_allowed(ctx)
        if allowed is None:
            return
        st, _flying = allowed
        rings = [b for b in st.beacons if b.enabled and b.target is not None and b.ring_radius > 0.0]
        if not rings:
            return
        eye = ctx.region_data.view_matrix.inverted().translation
        gpu.state.blend_set('ALPHA')
        gpu.state.depth_mask_set(False)
        for b in rings:
            obj = b.target
            try:
                if not obj.visible_get(view_layer=ctx.view_layer):
                    continue
            except (TypeError, RuntimeError):
                pass
            _draw_ring(obj.matrix_world.translation, b.ring_radius, tuple(b.color), eye)
        gpu.state.depth_test_set('NONE')
        gpu.state.depth_mask_set(True)
        gpu.state.blend_set('NONE')
    except Exception as exc:
        if not _beacon_state["error"]:
            _beacon_state["error"] = True
            print("Unreal Camera ring error:", exc)


def _draw_ring(c, r, rgb, eye, seg=128):
    width = max(r * 0.004, (eye - c).length * 0.0015)
    z = c.z + 0.02
    band, fill = [], []
    for i in range(seg):
        a0, a1 = 2 * math.pi * i / seg, 2 * math.pi * (i + 1) / seg
        o0 = (c.x + r * math.cos(a0), c.y + r * math.sin(a0), z)
        o1 = (c.x + r * math.cos(a1), c.y + r * math.sin(a1), z)
        ri = r - width
        i0 = (c.x + ri * math.cos(a0), c.y + ri * math.sin(a0), z)
        i1 = (c.x + ri * math.cos(a1), c.y + ri * math.sin(a1), z)
        band += [o0, o1, i1, o0, i1, i0]
        fill += [(c.x, c.y, z), i0, i1]
    gpu.state.depth_test_set('NONE')                    # faint "x-ray" pass through terrain
    _tris(band, (rgb[0], rgb[1], rgb[2], 0.14))
    gpu.state.depth_test_set('LESS_EQUAL')              # stronger where it's actually visible
    _tris(fill, (rgb[0], rgb[1], rgb[2], 0.035))
    _tris(band, (rgb[0], rgb[1], rgb[2], 0.6))


class UnrealCamBookmark(bpy.types.PropertyGroup):
    slot: bpy.props.IntProperty(name="Slot", min=1, max=9, default=1)
    eye: bpy.props.FloatVectorProperty(name="Position", size=3)
    rot: bpy.props.FloatVectorProperty(name="Rotation", size=4, default=(1.0, 0.0, 0.0, 0.0))


class UnrealCamBeacon(bpy.types.PropertyGroup):
    # built-in "name" is the beacon's display name
    target: bpy.props.PointerProperty(type=bpy.types.Object, name="Object", update=_redraw_update)
    shape: bpy.props.EnumProperty(name="Icon", items=BEACON_SHAPES, default='DIAMOND',
                                  update=_redraw_update)
    color: bpy.props.FloatVectorProperty(name="Color", subtype='COLOR', size=3, min=0.0, max=1.0,
                                         default=(1.0, 0.55, 0.15), update=_redraw_update)
    enabled: bpy.props.BoolProperty(name="Show", default=True, update=_redraw_update)
    ring_radius: bpy.props.FloatProperty(
        name="Ring Radius", default=0.0, min=0.0, soft_max=1000.0, subtype='DISTANCE',
        update=_redraw_update,
        description="Draw a distance ring around the object (0 = off). Handy for zones and spawn areas")


class UnrealCamSettings(bpy.types.PropertyGroup):
    beacons: bpy.props.CollectionProperty(type=UnrealCamBeacon)
    bookmarks: bpy.props.CollectionProperty(type=UnrealCamBookmark)
    active_index: bpy.props.IntProperty()
    show_beacons: bpy.props.BoolProperty(name="Show Beacons", default=True, update=_redraw_update)
    show_mode: bpy.props.EnumProperty(
        name="Show",
        items=(('ALWAYS', "Always", "Show beacons in the viewport all the time"),
               ('FLYING', "While Flying", "Only show beacons while flying")),
        default='ALWAYS', update=_redraw_update)
    always_labels: bpy.props.BoolProperty(
        name="Always Show Names", default=False, update=_redraw_update,
        description="Off: a beacon's name only fades in when it's near the centre of the view")
    beacon_size: bpy.props.FloatProperty(name="Size", default=1.0, min=0.4, max=3.0,
                                         update=_redraw_update)


class UNREALCAM_OT_beacon_add(bpy.types.Operator):
    """Add the selected objects as Unreal Camera beacons"""
    bl_idname = "unreal_cam.beacon_add"
    bl_label = "Add Beacon"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.scene is not None and (context.selected_objects or context.active_object)

    def execute(self, context):
        st = context.scene.unreal_cam
        objs = list(context.selected_objects) or [context.active_object]
        existing = {b.target for b in st.beacons if b.target is not None}
        added = 0
        for obj in objs:
            if obj is None or obj in existing:
                continue
            b = st.beacons.add()
            b.target = obj
            b.name = obj.name
            b.color = BEACON_PALETTE[(len(st.beacons) - 1) % len(BEACON_PALETTE)]
            added += 1
        if added:
            st.active_index = len(st.beacons) - 1
        else:
            self.report({'INFO'}, "Those objects already have beacons")
        _redraw_views()
        return {'FINISHED'}


class UNREALCAM_OT_beacon_remove(bpy.types.Operator):
    """Remove the selected beacon (the object itself isn't touched)"""
    bl_idname = "unreal_cam.beacon_remove"
    bl_label = "Remove Beacon"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        st = getattr(context.scene, "unreal_cam", None)
        return st is not None and 0 <= st.active_index < len(st.beacons)

    def execute(self, context):
        st = context.scene.unreal_cam
        st.beacons.remove(st.active_index)
        st.active_index = min(st.active_index, len(st.beacons) - 1)
        _redraw_views()
        return {'FINISHED'}


class UNREALCAM_OT_beacon_goto(bpy.types.Operator):
    """Glide the view to this beacon's object"""
    bl_idname = "unreal_cam.beacon_goto"
    bl_label = "Go to Beacon"
    index: bpy.props.IntProperty(default=-1, options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return context.space_data is not None and context.space_data.type == 'VIEW_3D'

    def invoke(self, context, event):
        st = context.scene.unreal_cam
        idx = self.index if self.index >= 0 else st.active_index
        if not 0 <= idx < len(st.beacons) or st.beacons[idx].target is None:
            return {'CANCELLED'}
        st.active_index = idx
        obj = st.beacons[idx].target
        rv3d = context.space_data.region_3d
        if rv3d.view_perspective == 'CAMERA':
            rv3d.view_perspective = 'PERSP'
        corners = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
        center = sum(corners, Vector((0.0, 0.0, 0.0))) / 8.0
        radius = max((c - center).length for c in corners)
        self.rv3d = rv3d
        self.area = context.area
        self.start = (rv3d.view_location.copy(), rv3d.view_distance)
        self.goal = (center, max(radius * 3.0, 1.0))
        self.t0 = time.perf_counter()
        wm = context.window_manager
        self.timer = wm.event_timer_add(1.0 / 120.0, window=context.window)
        wm.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type != 'TIMER':
            return {'PASS_THROUGH'}
        t = min(1.0, (time.perf_counter() - self.t0) / 0.35)
        e = 1.0 - (1.0 - t) ** 3
        self.rv3d.view_location = self.start[0].lerp(self.goal[0], e)
        self.rv3d.view_distance = self.start[1] + (self.goal[1] - self.start[1]) * e
        self.area.tag_redraw()
        if t >= 1.0:
            context.window_manager.event_timer_remove(self.timer)
            return {'FINISHED'}
        return {'RUNNING_MODAL'}


def _view_eye_rot(context):
    rv3d = context.space_data.region_3d
    if rv3d.view_perspective == 'CAMERA' and context.scene.camera is not None:
        mw = context.scene.camera.matrix_world
        return mw.translation.copy(), mw.to_3x3().normalized().to_quaternion()
    rot = rv3d.view_rotation.copy()
    return rv3d.view_location + rot @ Vector((0.0, 0.0, rv3d.view_distance)), rot


class UNREALCAM_OT_bookmark_save(bpy.types.Operator):
    """Save the current view as a bookmark (Ctrl+1-9 while flying does the same)"""
    bl_idname = "unreal_cam.bookmark_save"
    bl_label = "Save View Bookmark"
    bl_options = {'REGISTER', 'UNDO'}
    slot: bpy.props.IntProperty(default=0, min=0, max=9, options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return context.space_data is not None and context.space_data.type == 'VIEW_3D'

    def execute(self, context):
        st = context.scene.unreal_cam
        slot = self.slot
        if slot == 0:
            used = {b.slot for b in st.bookmarks}
            free = [n for n in range(1, 10) if n not in used]
            if not free:
                self.report({'WARNING'}, "All 9 bookmark slots are used")
                return {'CANCELLED'}
            slot = free[0]
        eye, rot = _view_eye_rot(context)
        bm = next((b for b in st.bookmarks if b.slot == slot), None)
        if bm is None:
            bm = st.bookmarks.add()
            bm.slot = slot
            bm.name = f"View {slot}"
        bm.eye = eye
        bm.rot = (rot.w, rot.x, rot.y, rot.z)
        self.report({'INFO'}, f"Saved bookmark {slot}")
        return {'FINISHED'}


class UNREALCAM_OT_bookmark_remove(bpy.types.Operator):
    """Delete this bookmark"""
    bl_idname = "unreal_cam.bookmark_remove"
    bl_label = "Remove Bookmark"
    bl_options = {'REGISTER', 'UNDO'}
    slot: bpy.props.IntProperty(default=1, min=1, max=9)

    def execute(self, context):
        st = context.scene.unreal_cam
        for i, b in enumerate(st.bookmarks):
            if b.slot == self.slot:
                st.bookmarks.remove(i)
                break
        return {'FINISHED'}


class UNREALCAM_OT_bookmark_goto(bpy.types.Operator):
    """Glide the view to this bookmark"""
    bl_idname = "unreal_cam.bookmark_goto"
    bl_label = "Go to Bookmark"
    slot: bpy.props.IntProperty(default=1, min=1, max=9)

    @classmethod
    def poll(cls, context):
        return context.space_data is not None and context.space_data.type == 'VIEW_3D'

    def invoke(self, context, event):
        st = context.scene.unreal_cam
        bm = next((b for b in st.bookmarks if b.slot == self.slot), None)
        if bm is None:
            return {'CANCELLED'}
        rv3d = context.space_data.region_3d
        if rv3d.view_perspective == 'CAMERA':
            rv3d.view_perspective = 'PERSP'
        elif rv3d.view_perspective == 'ORTHO':
            rv3d.view_perspective = 'PERSP'
        self.rv3d, self.area = rv3d, context.area
        rot0 = rv3d.view_rotation.copy()
        self.start = (rv3d.view_location + rot0 @ Vector((0.0, 0.0, rv3d.view_distance)), rot0)
        self.goal = (Vector(bm.eye), Quaternion(bm.rot).normalized())
        self.t0 = time.perf_counter()
        wm = context.window_manager
        self.timer = wm.event_timer_add(1.0 / 120.0, window=context.window)
        wm.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type != 'TIMER':
            return {'PASS_THROUGH'}
        t = min(1.0, (time.perf_counter() - self.t0) / 0.5)
        e = 1.0 - (1.0 - t) ** 3
        eye = self.start[0].lerp(self.goal[0], e)
        rot = self.start[1].slerp(self.goal[1], e).normalized()
        self.rv3d.view_rotation = rot
        self.rv3d.view_location = eye - rot @ Vector((0.0, 0.0, self.rv3d.view_distance))
        self.area.tag_redraw()
        if t >= 1.0:
            context.window_manager.event_timer_remove(self.timer)
            return {'FINISHED'}
        return {'RUNNING_MODAL'}


class UNREALCAM_UL_beacons(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        row.prop(item, "enabled", text="", emboss=False,
                 icon='HIDE_OFF' if item.enabled else 'HIDE_ON')
        sw = row.row(align=True)
        sw.scale_x = 0.35
        sw.prop(item, "color", text="")
        row.prop(item, "name", text="", emboss=False, icon=SHAPE_ICONS.get(item.shape, 'DOT'))
        if item.target is None:
            row.label(text="", icon='ERROR')
        op = row.operator("unreal_cam.beacon_goto", text="", icon='VIEWZOOM', emboss=False)
        op.index = index


# --------------------------------------------------------------------------
# Sidebar tab: "Unreal Camera"
# --------------------------------------------------------------------------
class VIEW3D_PT_unreal_camera(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Unreal Camera"
    bl_label = "Flight"

    def draw(self, context):
        p = get_prefs(context)
        layout = self.layout
        col = layout.column(align=True)
        col.prop(p, "speed")
        col.prop(p, "sensitivity")
        row = layout.row(align=True)
        row.prop(p, "walk_mode", toggle=True)
        sub = row.row(align=True)
        sub.active = p.walk_mode
        sub.prop(p, "eye_height", text="Eye")
        row = layout.row(align=True)
        row.prop(p, "auto_speed", toggle=True)
        sub = row.row(align=True)
        sub.active = p.auto_speed
        sub.prop(p, "auto_ref", text="At")
        layout.prop(p, "show_hud")


class VIEW3D_PT_unreal_camera_bookmarks(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Unreal Camera"
    bl_label = "View Bookmarks"

    def draw(self, context):
        st = context.scene.unreal_cam
        layout = self.layout
        col = layout.column(align=True)
        for bm in sorted(st.bookmarks, key=lambda b: b.slot):
            row = col.row(align=True)
            op = row.operator("unreal_cam.bookmark_goto", text=str(bm.slot))
            op.slot = bm.slot
            row.prop(bm, "name", text="")
            op = row.operator("unreal_cam.bookmark_save", text="", icon='FILE_REFRESH')
            op.slot = bm.slot
            op = row.operator("unreal_cam.bookmark_remove", text="", icon='X')
            op.slot = bm.slot
        layout.operator("unreal_cam.bookmark_save", text="Save Current View", icon='ADD')
        if not st.bookmarks:
            layout.label(text="While flying: Ctrl+1-9 save, 1-9 go", icon='INFO')


class VIEW3D_PT_unreal_camera_keys(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Unreal Camera"
    bl_label = "Controls"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        col = self.layout.column(align=True)
        for keys, what in (("Hold RMB", "fly"), ("WASD", "move"), ("Q / E", "down / up"),
                           ("Wheel", "speed"), ("Shift + Wheel", "look sensitivity"),
                           ("Shift / Ctrl", "fast / slow"), ("F", "fly to beacon"),
                           ("1-9", "go to bookmark"), ("Ctrl + 1-9", "save bookmark"),
                           ("G", "walk mode"), ("T", "auto speed"), ("Z / C", "zoom in / out"),
                           ("R", "record camera path"), ("Shift + RMB", "orbit / place cursor")):
            row = col.row()
            row.label(text=keys)
            row.label(text=what)


class VIEW3D_PT_unreal_camera_beacons(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Unreal Camera"
    bl_label = "Beacons"

    def draw_header(self, context):
        self.layout.prop(context.scene.unreal_cam, "show_beacons", text="")

    def draw(self, context):
        st = context.scene.unreal_cam
        layout = self.layout
        layout.active = st.show_beacons
        row = layout.row()
        row.template_list("UNREALCAM_UL_beacons", "", st, "beacons", st, "active_index", rows=3)
        col = row.column(align=True)
        col.operator("unreal_cam.beacon_add", text="", icon='ADD')
        col.operator("unreal_cam.beacon_remove", text="", icon='REMOVE')
        if 0 <= st.active_index < len(st.beacons):
            b = st.beacons[st.active_index]
            box = layout.box()
            box.prop(b, "target")
            box.prop(b, "name")
            box.row().prop(b, "shape", expand=True, icon_only=True)
            box.prop(b, "color")
            box.prop(b, "ring_radius")
        col = layout.column()
        col.prop(st, "show_mode")
        col.prop(st, "always_labels")
        col.prop(st, "beacon_size")


def draw_object_menu(self, context):
    self.layout.separator()
    self.layout.operator("unreal_cam.beacon_add", text="Add as Unreal Camera Beacon",
                         icon='OUTLINER_OB_LIGHT')


# --------------------------------------------------------------------------
# Put the "Unreal Camera" tab right after Blender's own sidebar tabs
# --------------------------------------------------------------------------
def _all_panel_classes():
    seen, stack, out = set(), list(bpy.types.Panel.__subclasses__()), []
    while stack:
        cls = stack.pop(0)
        if cls in seen:
            continue
        seen.add(cls)
        out.append(cls)
        stack.extend(cls.__subclasses__())
    return out


def _move_tab_to_top():
    """Blender lists sidebar tabs in registration order, and panel order can't go below 0.
    Re-registering the other add-ons' sidebar panels once places this tab before them.
    Only panel registration order changes; no add-on data or settings are touched."""
    try:
        if not get_prefs().tab_first:
            return None
    except (KeyError, AttributeError):
        return None
    movers = []
    for cls in _all_panel_classes():
        if cls in OUR_PANELS or not getattr(cls, "is_registered", False):
            continue
        if getattr(cls, "bl_space_type", None) != 'VIEW_3D' or getattr(cls, "bl_region_type", None) != 'UI':
            continue
        if (cls.__module__ or "").startswith(("bl_ui", "bpy", "bl_operators")):
            continue                     # Blender's own Item / Tool / View tabs stay first
        movers.append(cls)
    children = [c for c in movers if getattr(c, "bl_parent_id", "")]
    parents = [c for c in movers if not getattr(c, "bl_parent_id", "")]
    done = []
    for cls in reversed(children):
        try:
            bpy.utils.unregister_class(cls)
            done.append(cls)
        except RuntimeError:
            pass
    for cls in reversed(parents):
        try:
            bpy.utils.unregister_class(cls)
            done.append(cls)
        except RuntimeError:
            pass
    failed = []
    for cls in parents + children:
        if cls in done:
            try:
                bpy.utils.register_class(cls)
            except Exception as exc:
                failed.append((cls.__name__, str(exc)))
    if failed:
        print("Unreal Camera: couldn't re-register some panels:", failed)
    _redraw_views()
    return None


# --------------------------------------------------------------------------
# Registration
# --------------------------------------------------------------------------
OUR_PANELS = (VIEW3D_PT_unreal_camera, VIEW3D_PT_unreal_camera_beacons,
              VIEW3D_PT_unreal_camera_bookmarks, VIEW3D_PT_unreal_camera_keys)
classes = (UnrealCamBookmark, UnrealCamBeacon, UnrealCamSettings, UEFLY_Preferences,
           VIEW3D_OT_ue_fly, UNREALCAM_OT_beacon_add, UNREALCAM_OT_beacon_remove,
           UNREALCAM_OT_beacon_goto, UNREALCAM_OT_bookmark_save, UNREALCAM_OT_bookmark_remove,
           UNREALCAM_OT_bookmark_goto, UNREALCAM_UL_beacons) + OUR_PANELS
_keymap_items = []


def _unregister_keymaps():
    for km, kmi in _keymap_items:
        try:
            km.keymap_items.remove(kmi)
        except (ReferenceError, RuntimeError):
            pass
    _keymap_items.clear()


def _register_keymaps():
    _unregister_keymaps()
    kc = bpy.context.window_manager.keyconfigs.addon
    if not kc:
        return
    # Plain RMB = fly. Bound in each mode keymap too, since those are checked before "3D View".
    for name, space in KEYMAPS:
        km = kc.keymaps.new(name=name, space_type=space)
        kmi = km.keymap_items.new(VIEW3D_OT_ue_fly.bl_idname, 'RIGHTMOUSE', 'PRESS')
        _keymap_items.append((km, kmi))
    # Shift + RMB = drag to orbit / tap to place the 3D cursor. Only in "3D View", so modes
    # with their own Shift + RMB action (e.g. Sculpt's set pivot) keep it.
    km = kc.keymaps.new(name="3D View", space_type='VIEW_3D')
    kmi = km.keymap_items.new(VIEW3D_OT_ue_fly.bl_idname, 'RIGHTMOUSE', 'PRESS', shift=True)
    _keymap_items.append((km, kmi))


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.unreal_cam = bpy.props.PointerProperty(type=UnrealCamSettings)
    _register_keymaps()
    _beacon_state["handle"] = bpy.types.SpaceView3D.draw_handler_add(
        draw_beacons, (), 'WINDOW', 'POST_PIXEL')
    _beacon_state["rings"] = bpy.types.SpaceView3D.draw_handler_add(
        draw_beacon_rings, (), 'WINDOW', 'POST_VIEW')
    bpy.types.VIEW3D_MT_object_context_menu.append(draw_object_menu)
    # run once everything else has loaded
    bpy.app.timers.register(_move_tab_to_top, first_interval=0.5)


def unregister():
    try:
        bpy.types.VIEW3D_MT_object_context_menu.remove(draw_object_menu)
    except ValueError:
        pass
    for key in ("handle", "rings"):
        if _beacon_state[key] is not None:
            bpy.types.SpaceView3D.draw_handler_remove(_beacon_state[key], 'WINDOW')
            _beacon_state[key] = None
    _FLY["op"] = None
    _unregister_keymaps()
    del bpy.types.Scene.unreal_cam
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
