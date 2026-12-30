bl_info = {
    "name": "Cine Cam (path + live mouse look)",
    "author": "Motion Up",
    "version": (2, 2, 0),
    "blender": (4, 2, 0),
    "location": "3D Viewport > Sidebar (N) > Cine Cam",
    "description": "Camera follows a curve while you record its angle live with the mouse",
    "category": "Camera",
}

import math
import time

import blf
import bpy
from mathutils import Matrix

RIG_NAME = "CineRig"
CAM_NAME = "CineCam"
TAKE_NAME = "CineTake"  # holds the recorded take; the camera on top stays free


# ---------- math ----------
def angles_to_matrix(yaw, pitch, roll):
    # roll is applied first, around the lens axis, so it is always a true roll
    return (Matrix.Rotation(yaw, 3, 'Z')
            @ Matrix.Rotation(math.pi / 2 + pitch, 3, 'X')
            @ Matrix.Rotation(roll, 3, 'Z'))


def matrix_to_angles(m):
    fx, fy, fz = -m.col[2]
    yaw = math.atan2(-fx, fy)
    pitch = math.asin(max(-1.0, min(1.0, fz)))
    roll = (angles_to_matrix(yaw, pitch, 0).inverted() @ m).to_euler('XYZ').z
    return [yaw, pitch, roll]


# ---------- take ----------
def smooth_values(v, sigma):
    if sigma < 0.5 or len(v) < 3:
        return v
    r = min(int(3 * sigma), len(v) - 1)
    w = [math.exp(-0.5 * (k / sigma) ** 2) for k in range(-r, r + 1)]
    total = sum(w)
    # mirrored padding keeps the first and last frame where you put them
    pad = ([2 * v[0] - v[k] for k in range(r, 0, -1)] + v
           + [2 * v[-1] - v[-1 - k] for k in range(1, r + 1)])
    return [sum(a * b for a, b in zip(w, pad[i:i + len(w)])) / total for i in range(len(v))]


def scene_fps(scene):
    return scene.render.fps / scene.render.fps_base


def write_take(scene):
    """Rebuild the take keys from the untouched raw recording."""
    take = bpy.data.objects.get(TAKE_NAME)
    if take is None or "cine_raw" not in take:
        return
    flat = list(take["cine_raw"])
    data = [flat[i:i + 4] for i in range(0, len(flat), 4)]
    fps = scene_fps(scene)
    ratio = take["cine_raw_fps"] / fps  # same timing if the FPS changed since
    rows = []
    for i in range(int((len(data) - 1) / ratio + 1e-6) + 1):
        x = i * ratio
        a = min(int(x), len(data) - 1)
        b = min(a + 1, len(data) - 1)
        rows.append([p + (q - p) * (x - a) for p, q in zip(data[a], data[b])])
    sigma = scene.cine_cam.post_smooth * fps
    channels = [smooth_values(list(c), sigma) for c in zip(*rows)]

    clear_animation(take)
    previous = take.rotation_euler.copy()
    for i, (yaw, pitch, roll, lens) in enumerate(zip(*channels)):
        frame = scene.frame_start + i
        previous = angles_to_matrix(yaw, pitch, roll).to_euler('XYZ', previous)
        take.rotation_euler = previous
        take["cine_lens"] = float(lens)
        take.keyframe_insert('rotation_euler', frame=frame)
        take.keyframe_insert('["cine_lens"]', frame=frame)
    scene.frame_set(scene.frame_current)


# ---------- animation helpers ----------
def action_fcurves(action):
    if hasattr(action, "layers"):  # Blender 4.4+
        return [fc for layer in action.layers for strip in layer.strips
                for bag in strip.channelbags for fc in bag.fcurves]
    return list(action.fcurves)


def clear_animation(ob):
    """Remove an object's animation and delete the action if nothing else uses it."""
    ad = ob.animation_data
    action = ad.action if ad else None
    ob.animation_data_clear()
    if action and action.users == 0:
        bpy.data.actions.remove(action)


def retime_keys(ob, start, ratio):
    ad = ob.animation_data if ob else None
    if not (ad and ad.action):
        return
    for fc in action_fcurves(ad.action):
        for key in fc.keyframe_points:
            for point in (key.co, key.handle_left, key.handle_right):
                point.x = start + (point.x - start) * ratio
        fc.update()


# ---------- rig ----------
def get_object(scene, name, data_factory):
    ob = bpy.data.objects.get(name)
    created = ob is None
    if created:
        ob = bpy.data.objects.new(name, data_factory())
    if ob.name not in scene.collection.all_objects:
        scene.collection.objects.link(ob)
    return ob, created


def add_lens_driver(cam, take):
    # lens = recorded lens + your manual "extra zoom"
    cam.data.animation_data_clear()
    driver = cam.data.driver_add('lens').driver
    driver.type = 'SUM'
    for name, ob, path in (("take", take, '["cine_lens"]'), ("extra", cam, '["extra_zoom"]')):
        var = driver.variables.new()
        var.name = name
        var.targets[0].id = ob
        var.targets[0].data_path = path


def set_fps(scene, fps):
    old = scene_fps(scene)
    if abs(old - fps) < 0.01:
        return
    start, old_end = scene.frame_start, scene.frame_end
    frames = old_end - start + 1
    scene.render.fps, scene.render.fps_base = fps, 1.0
    scene.frame_end = scene.frame_start + round(frames * fps / old) - 1  # same seconds
    # manual keys move with the new frame rate; first and last frame stay matched
    ratio = (scene.frame_end - start) / (old_end - start) if old_end > start else fps / old
    for name in (RIG_NAME, CAM_NAME):
        retime_keys(bpy.data.objects.get(name), start, ratio)


def build_rig(context):
    scene = context.scene
    s = scene.cine_cam
    path = s.path
    if s.fps != 'KEEP':
        set_fps(scene, int(s.fps))

    def camera_data():
        source = scene.camera
        is_camera = source is not None and source.type == 'CAMERA'
        data = source.data.copy() if is_camera else bpy.data.cameras.new(CAM_NAME)
        data.animation_data_clear()
        return data

    rig, _ = get_object(scene, RIG_NAME, lambda: None)
    take, new_take = get_object(scene, TAKE_NAME, lambda: None)
    cam, new_cam = get_object(scene, CAM_NAME, camera_data)
    rig.empty_display_size = 0.3
    take.empty_display_size = 0.15

    if new_take:
        take.rotation_euler = (math.pi / 2, 0, 0)
        take["cine_lens"] = take["cine_base_lens"] = float(cam.data.lens)
        if not new_cam and cam.parent == rig:  # upgrade a version 1 rig, keeping its take
            flat, yaw = [], None
            animated = cam.animation_data and cam.animation_data.action
            for f in range(scene.frame_start, scene.frame_end + 1):
                scene.frame_set(f)
                y, p, r = matrix_to_angles(cam.rotation_euler.to_matrix())
                if yaw is not None:
                    y += math.tau * round((yaw - y) / math.tau)
                yaw = y
                flat += [y, p, r, cam.data.lens]
            take.rotation_euler = cam.rotation_euler
            if animated:
                take["cine_raw"] = flat
                take["cine_raw_fps"] = scene_fps(scene)
            cam.animation_data_clear()
        cam.rotation_mode = 'XYZ'
        cam.location = (0, 0, 0)
        cam.rotation_euler = (0, 0, 0)
    if "extra_zoom" not in cam:
        cam["extra_zoom"] = 0.0
        cam.id_properties_ui("extra_zoom").update(min=-150.0, max=250.0)

    take.parent = rig
    take.matrix_parent_inverse = Matrix.Identity(4)
    cam.parent = take
    cam.matrix_parent_inverse = Matrix.Identity(4)
    scene.camera = cam
    add_lens_driver(cam, take)

    path.data.use_path = True
    con = rig.constraints.get("Follow Path") or rig.constraints.new('FOLLOW_PATH')
    con.target = path
    con.use_fixed_location = True
    con.use_curve_follow = s.follow_direction
    con.forward_axis = 'FORWARD_Y'
    con.up_axis = 'UP_Z'

    start, end = scene.frame_start, scene.frame_end
    # in manual mode your own speed keys survive a rebuild
    if not (s.timing == 'MANUAL' and rig.get("cine_timing") == 'MANUAL'):
        clear_animation(rig)
        for f in (start, end):
            t = (f - start) / max(1, end - start)
            con.offset_factor = t
            con.keyframe_insert('offset_factor', frame=f)
        for fc in action_fcurves(rig.animation_data.action):
            for key in fc.keyframe_points:
                key.interpolation = 'LINEAR' if s.timing == 'LINEAR' else 'BEZIER'
                key.handle_left_type = key.handle_right_type = 'AUTO_CLAMPED'
            fc.update()
    rig["cine_timing"] = s.timing

    if "cine_raw" in take:
        write_take(scene)
    scene.frame_set(start)
    return cam


# ---------- HUD ----------
def draw_hud(op):
    if bpy.context.area != op.area:
        return
    if op.recording:
        title, color = f"REC  frame {op.frame}   {op.real_fps:.0f} fps", (1.0, 0.25, 0.2, 1.0)
    else:
        title, color = "AIM  -  Space / Left click to start recording", (1.0, 0.85, 0.2, 1.0)
    lines = [(title, color),
             ({'ROLL': "Mouse: pan + up/down   Q / E: tilt",
               'YAW': "Mouse: tilt + up/down   Q / E: pan",
               'PITCH': "Mouse: pan + tilt   Q / E: up/down"}[op.settings.qe_axis]
              + " (Shift fast, Ctrl slow)   R: level", (1, 1, 1, 1)),
             (f"Wheel: zoom   Shift+Wheel: Q/E speed {op.settings.roll_speed:.0f} deg/s", (1, 1, 1, 1)),
             ("Space / LMB: stop and keep    Esc / RMB: cancel", (1, 1, 1, 1))]
    for i, (text, col) in enumerate(lines):
        blf.position(0, 30, 118 - i * 28, 0)
        blf.size(0, 18)
        blf.color(0, *col)
        blf.draw(0, text)


# ---------- operators ----------
class CINECAM_OT_build(bpy.types.Operator):
    bl_idname = "cinecam.build"
    bl_label = "Build / Update Rig"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and context.scene.cine_cam.path is not None

    def execute(self, context):
        build_rig(context)
        return {'FINISHED'}


class CINECAM_OT_record(bpy.types.Operator):
    bl_idname = "cinecam.record"
    bl_label = "Record Camera Angle"
    bl_options = {'REGISTER', 'UNDO', 'BLOCKING'}

    @classmethod
    def poll(cls, context):
        return (context.area is not None and context.area.type == 'VIEW_3D'
                and TAKE_NAME in context.scene.objects and CAM_NAME in context.scene.objects)

    def invoke(self, context, event):
        scene = context.scene
        s = scene.cine_cam
        self.cam = bpy.data.objects[CAM_NAME]
        self.take = bpy.data.objects[TAKE_NAME]
        self.settings = s
        self.area = context.area
        self.region = next(r for r in context.area.regions if r.type == 'WINDOW')
        scene.camera = self.cam
        space = context.space_data
        space.region_3d.view_perspective = 'CAMERA'

        self.frame = scene.frame_start
        scene.frame_set(self.frame)
        self.start_rotation = self.take.rotation_euler.copy()
        self.start_lens = self.take["cine_lens"]
        self.target = matrix_to_angles(self.start_rotation.to_matrix())
        self.current = list(self.target)
        self.lens = self.lens_target = self.start_lens

        # set the old take aside, so that cancel can bring it back
        self.backup = None
        ad = self.take.animation_data
        if ad and ad.action:
            self.backup = (ad.action, getattr(ad, 'action_slot', None))
            ad.action = None

        # lighter viewport while recording
        self.saved = None
        if s.fast_preview:
            r = scene.render
            self.saved = (space.shading.type, space.overlay.show_overlays,
                          r.use_simplify, r.simplify_subdivision)
            space.shading.type, space.overlay.show_overlays = 'SOLID', False
            r.use_simplify, r.simplify_subdivision = True, 0

        self.recording = False
        self.samples = []
        self.roll_velocity = 0.0
        self.keys_down = set()
        self.center(event.mouse_x, event.mouse_y)
        context.window.cursor_modal_set('NONE')

        self.fps = scene_fps(scene)
        self.real_fps = self.fps * s.record_speed
        self.clock = time.perf_counter()
        self.timer = context.window_manager.event_timer_add(
            1.0 / (self.fps * s.record_speed), window=context.window)
        self.last_tick = 0.0
        self.hud = bpy.types.SpaceView3D.draw_handler_add(draw_hud, (self,), 'WINDOW', 'POST_PIXEL')
        context.window_manager.modal_handler_add(self)
        self.apply(context, smooth=False)
        return {'RUNNING_MODAL'}

    def center(self, x, y):
        """Ask for the cursor to go back to the middle; (x, y) is where it is now."""
        self.cx = self.region.x + self.region.width // 2
        self.cy = self.region.y + self.region.height // 2
        self.mx, self.my = x, y
        self.warping = 20  # mouse events to wait for the jump to show up
        bpy.context.window.cursor_warp(self.cx, self.cy)

    def mouse_delta(self, x, y):
        # events queued before the warp still carry old positions, so only
        # measure from the centre once the cursor has really arrived there
        if self.warping:
            self.warping -= 1
            if math.hypot(x - self.cx, y - self.cy) < math.hypot(x - self.mx, y - self.my):
                self.mx, self.my = self.cx, self.cy
                self.warping = 0
        dx, dy = x - self.mx, y - self.my
        self.mx, self.my = x, y
        if not self.warping and (abs(x - self.cx) > self.region.width * 0.2
                                 or abs(y - self.cy) > self.region.height * 0.2):
            self.center(x, y)
        return dx, dy

    def look(self, s, dx, dy):
        k = s.sensitivity * 0.002 * (self.cam.data.sensor_width / max(10.0, self.lens)) ** 0.5
        yaw, pitch, roll = self.target
        if s.qe_axis == 'ROLL':
            # keep "mouse right" = "view right" even when the camera is tilted
            c, n = math.cos(self.current[2]), math.sin(self.current[2])
            dx, dy = dx * c - dy * n, dx * n + dy * c
            yaw -= dx * k
            pitch += dy * k
        elif s.qe_axis == 'YAW':
            roll -= dx * k
            pitch += dy * k
        else:  # PITCH
            yaw -= dx * k
            roll += dy * k
        self.target = [yaw, max(-1.55, min(1.55, pitch)), roll]

    def modal(self, context, event):
        try:
            return self.handle_event(context, event)
        except Exception:
            self.cancel(context)  # give back the cursor, viewport and old take
            raise

    def handle_event(self, context, event):
        s = context.scene.cine_cam
        kind, pressed = event.type, event.value == 'PRESS'

        if kind == 'MOUSEMOVE':
            self.look(s, *self.mouse_delta(event.mouse_x, event.mouse_y))

        elif kind in {'Q', 'E'}:
            if event.value == 'PRESS':
                self.keys_down.add(kind)
            elif event.value == 'RELEASE':
                self.keys_down.discard(kind)

        elif kind == 'R' and pressed:
            self.target[2] = 0.0

        elif kind in {'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            step = 1.08 if kind == 'WHEELUPMOUSE' else 1 / 1.08
            if event.shift:
                s.roll_speed *= step ** 2
            else:
                low, high = min(10.0, self.start_lens), max(200.0, self.start_lens)
                self.lens_target = max(low, min(high, self.lens_target * step))

        elif kind in {'SPACE', 'LEFTMOUSE', 'RET'} and pressed:
            if self.recording:
                return self.finish(context)
            self.recording = True
            self.sample()

        elif kind in {'ESC', 'RIGHTMOUSE'} and pressed:
            self.cancel(context)
            return {'CANCELLED'}

        elif kind == 'TIMER' and self.timer.time_duration != self.last_tick:
            self.last_tick = self.timer.time_duration
            now = time.perf_counter()
            self.real_fps += (1.0 / max(1e-4, now - self.clock) - self.real_fps) * 0.1
            self.clock = now
            speed = math.radians(s.roll_speed) * (3.0 if event.shift else 0.25 if event.ctrl else 1.0)
            wanted = speed * (('Q' in self.keys_down) - ('E' in self.keys_down))
            # tilt starts and stops gently instead of snapping
            self.roll_velocity += (wanted - self.roll_velocity) * (1.0 - s.tilt_ease)
            axis = {'YAW': 0, 'PITCH': 1, 'ROLL': 2}[s.qe_axis]
            self.target[axis] += self.roll_velocity / self.fps
            self.target[1] = max(-1.55, min(1.55, self.target[1]))
            if self.recording:
                if self.frame >= context.scene.frame_end:
                    return self.finish(context)
                self.frame += 1
                context.scene.frame_set(self.frame)
            self.apply(context)
            if self.recording:
                self.sample()

        return {'RUNNING_MODAL'}

    def apply(self, context, smooth=True):
        blend = 1.0 - context.scene.cine_cam.smoothing if smooth else 1.0
        self.current = [c + (t - c) * blend for c, t in zip(self.current, self.target)]
        self.lens += (self.lens_target - self.lens) * blend
        self.take.rotation_euler = angles_to_matrix(*self.current).to_euler(
            'XYZ', self.take.rotation_euler)
        self.take["cine_lens"] = self.lens
        self.take.update_tag()
        context.area.tag_redraw()

    def sample(self):
        # keys are written once, after recording: much lighter than keying live
        self.samples += [*self.current, self.lens]

    def cleanup(self, context):
        context.window_manager.event_timer_remove(self.timer)
        bpy.types.SpaceView3D.draw_handler_remove(self.hud, 'WINDOW')
        context.window.cursor_modal_restore()
        if self.saved:
            space, r = context.space_data, context.scene.render
            (space.shading.type, space.overlay.show_overlays,
             r.use_simplify, r.simplify_subdivision) = self.saved
        context.area.tag_redraw()

    def finish(self, context):
        self.cleanup(context)
        self.take["cine_raw"] = self.samples
        self.take["cine_raw_fps"] = self.fps
        if self.backup and self.backup[0].users == 0:
            bpy.data.actions.remove(self.backup[0])
        context.scene.frame_set(context.scene.frame_start)
        write_take(context.scene)
        self.report({'INFO'}, "Take saved. Press Space to play it.")
        return {'FINISHED'}

    def cancel(self, context):
        self.cleanup(context)
        self.take.rotation_euler = self.start_rotation
        self.take["cine_lens"] = self.start_lens
        if self.backup:
            ad = self.take.animation_data_create()
            ad.action = self.backup[0]
            if self.backup[1] is not None:
                ad.action_slot = self.backup[1]
        self.take.update_tag()
        context.scene.frame_set(context.scene.frame_start)


class CINECAM_OT_manual(bpy.types.Operator):
    bl_idname = "cinecam.manual"
    bl_label = "Manual Camera Key"
    bl_options = {'REGISTER', 'UNDO'}

    action: bpy.props.EnumProperty(items=[('KEY', "Key", ""), ('ZERO', "Zero", "")])

    @classmethod
    def poll(cls, context):
        return TAKE_NAME in context.scene.objects and CAM_NAME in context.scene.objects

    def execute(self, context):
        cam = bpy.data.objects[CAM_NAME]
        if self.action == 'ZERO':  # key "no offset" here, to start or end a move
            cam.location = (0, 0, 0)
            cam.rotation_euler = (0, 0, 0)
            cam["extra_zoom"] = 0.0
        for path in ('location', 'rotation_euler', '["extra_zoom"]'):
            cam.keyframe_insert(path)
        cam.update_tag()
        return {'FINISHED'}


class CINECAM_OT_clear(bpy.types.Operator):
    bl_idname = "cinecam.clear"
    bl_label = "Delete Recorded Take"
    bl_description = "Delete the recorded angle, tilt and zoom. Path keys stay"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        take = context.scene.objects.get(TAKE_NAME)
        return take is not None and "cine_raw" in take

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        take = context.scene.objects[TAKE_NAME]
        lens = take.get("cine_base_lens", take["cine_raw"][3])
        clear_animation(take)
        del take["cine_raw"]
        del take["cine_raw_fps"]
        take.rotation_euler = (math.pi / 2, 0, 0)
        take["cine_lens"] = float(lens)
        take.update_tag()
        context.scene.frame_set(context.scene.frame_start)
        return {'FINISHED'}


class CINECAM_OT_select_rig(bpy.types.Operator):
    bl_idname = "cinecam.select_rig"
    bl_label = "Show Path Keys in Timeline"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and RIG_NAME in context.view_layer.objects

    def execute(self, context):
        rig = context.view_layer.objects[RIG_NAME]
        for ob in context.selected_objects:
            ob.select_set(False)
        rig.select_set(True)
        context.view_layer.objects.active = rig
        return {'FINISHED'}


class CINECAM_OT_reset_keys(bpy.types.Operator):
    bl_idname = "cinecam.reset_keys"
    bl_label = "Reset Path Keys"
    bl_description = "Put the two path keys back on the first and last frame"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return (context.mode == 'OBJECT' and context.scene.cine_cam.path is not None
                and RIG_NAME in context.scene.objects)

    def execute(self, context):
        context.scene.objects[RIG_NAME].pop("cine_timing", None)
        build_rig(context)
        return {'FINISHED'}


# ---------- UI ----------
def path_chosen(settings, context):
    if settings.path and context.mode == 'OBJECT':
        build_rig(context)


class CineCamSettings(bpy.types.PropertyGroup):
    path: bpy.props.PointerProperty(
        name="Path", type=bpy.types.Object, poll=lambda self, o: o.type == 'CURVE', update=path_chosen)
    follow_direction: bpy.props.BoolProperty(
        name="Face travel direction", default=True)
    timing: bpy.props.EnumProperty(name="Speed", default='MANUAL', items=[
        ('SMOOTH', "Ease in / out", ""), ('LINEAR', "Constant", ""), ('MANUAL', "Keep my keys", "Start and end keys that a rebuild does not overwrite")])
    fps: bpy.props.EnumProperty(name="FPS", default='KEEP', items=[
        ('KEEP', "Keep current", ""), ('24', "24", ""), ('30', "30", ""),
        ('60', "60", ""), ('120', "120", "")])
    tilt_ease: bpy.props.FloatProperty(
        name="Q/E ease", default=0.85, min=0.0, max=0.97, subtype='FACTOR')
    qe_axis: bpy.props.EnumProperty(name="Q / E controls", default='ROLL', items=[
        ('ROLL', "Tilt (mouse: pan + up/down)", ""),
        ('YAW', "Pan left/right (mouse: tilt + up/down)", ""),
        ('PITCH', "Up/down (mouse: pan + tilt)", "")])
    fast_preview: bpy.props.BoolProperty(name="Fast viewport while recording", default=True)
    post_smooth: bpy.props.FloatProperty(
        name="Smooth take (sec)", default=0.0, min=0.0, max=2.0,
        update=lambda self, context: write_take(context.scene))
    sensitivity: bpy.props.FloatProperty(name="Mouse sensitivity", default=1.0, min=0.1, max=5.0)
    smoothing: bpy.props.FloatProperty(
        name="Smoothing", default=0.6, min=0.0, max=0.97, subtype='FACTOR')
    roll_speed: bpy.props.FloatProperty(name="Q/E speed (deg/s)", default=25.0, min=1.0, max=360.0)
    record_speed: bpy.props.FloatProperty(
        name="Record speed", default=1.0, min=0.1, max=1.0, subtype='FACTOR')


class CINECAM_PT_panel(bpy.types.Panel):
    bl_label = "Cine Cam"
    bl_idname = "CINECAM_PT_panel"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Cine Cam"

    def draw(self, context):
        s = context.scene.cine_cam
        col = self.layout.column()
        col.label(text="1) Path")
        col.prop(s, "path", text="")
        col.prop(s, "follow_direction")
        col.prop(s, "timing")
        col.prop(s, "fps")
        col.operator("cinecam.build", icon='CON_FOLLOWPATH')
        rig = bpy.data.objects.get(RIG_NAME)
        if s.timing == 'MANUAL' and rig and "Follow Path" in rig.constraints:
            col.prop(rig.constraints["Follow Path"], "offset_factor", text="Position on path")
            col.label(text="Hover it and press I to key")
        col.operator("cinecam.select_rig", icon='KEYINGSET')
        col.operator("cinecam.reset_keys", icon='FILE_REFRESH')
        col.separator()
        col.label(text="2) Record angle")
        for name in ("qe_axis", "sensitivity", "smoothing", "roll_speed", "tilt_ease",
                     "record_speed", "fast_preview"):
            col.prop(s, name)
        col.operator("cinecam.record", icon='REC')
        col.operator("cinecam.clear", icon='TRASH')
        col.separator()
        col.label(text="3) Smooth the take")
        col.prop(s, "post_smooth")
        cam = bpy.data.objects.get(CAM_NAME)
        if cam and "extra_zoom" in cam:
            col.separator()
            col.label(text="4) Manual animation on top")
            col.prop(cam, '["extra_zoom"]', text="Extra zoom (mm)")
            col.operator("cinecam.manual", text="Key camera here", icon='KEY_HLT').action = 'KEY'
            col.operator("cinecam.manual", text="Reset offset + key", icon='LOOP_BACK').action = 'ZERO'


CLASSES = (CineCamSettings, CINECAM_OT_build, CINECAM_OT_record, CINECAM_OT_manual,
           CINECAM_OT_clear, CINECAM_OT_select_rig, CINECAM_OT_reset_keys,
           CINECAM_PT_panel)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.Scene.cine_cam = bpy.props.PointerProperty(type=CineCamSettings)


def unregister():
    del bpy.types.Scene.cine_cam
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)


if __name__ == "__main__":
    register()
