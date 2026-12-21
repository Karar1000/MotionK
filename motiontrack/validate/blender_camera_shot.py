"""Blender script (run by motiontrack.validate.camera_shot, not imported): build a textured room with
props, key the camera to a given path, and render it with Cycles (GPU by default).

    blender -b --factory-startup --python blender_camera_shot.py -- params.json

params.json: W, H, fps, frames, lens_mm, sensor_mm, cam (F x 4 x 4 camera->world, Blender Z-up,
column vectors), samples, motion_blur, shutter, rolling, out_dir, only (list of frames or null).
Everything is procedural, so the shot needs no downloaded assets."""
import json
import math
import os
import sys

import bpy
from mathutils import Matrix

P = json.load(open(sys.argv[sys.argv.index('--') + 1]))
bpy.ops.wm.read_factory_settings(use_empty=True)
sc = bpy.context.scene


# ------------------------------------------------------------------------------------ materials
def node_mat(name):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    for n in list(nt.nodes):
        nt.nodes.remove(n)
    out = nt.nodes.new('ShaderNodeOutputMaterial')
    bsdf = nt.nodes.new('ShaderNodeBsdfPrincipled')
    nt.links.new(bsdf.outputs['BSDF'], out.inputs['Surface'])
    tc = nt.nodes.new('ShaderNodeTexCoord')
    return m, nt, bsdf, tc


def ramp(nt, src, stops):
    r = nt.nodes.new('ShaderNodeValToRGB')
    cr = r.color_ramp
    while len(cr.elements) < len(stops):
        cr.elements.new(0.5)
    for el, (pos, col) in zip(cr.elements, stops):
        el.position = pos
        el.color = (*col, 1.0)
    nt.links.new(src, r.inputs['Fac'])
    return r


def bump(nt, bsdf, height_src, strength=0.3, distance=0.02):
    b = nt.nodes.new('ShaderNodeBump')
    b.inputs['Strength'].default_value = strength
    b.inputs['Distance'].default_value = distance
    nt.links.new(height_src, b.inputs['Height'])
    nt.links.new(b.outputs['Normal'], bsdf.inputs['Normal'])


def mix(nt, a, b, fac, mode='MULTIPLY'):
    m = nt.nodes.new('ShaderNodeMix')
    m.data_type = 'RGBA'
    m.blend_type = mode
    m.inputs['Factor'].default_value = fac
    nt.links.new(a, m.inputs[6])
    nt.links.new(b, m.inputs[7])
    return m.outputs[2]


def mat_concrete():
    m, nt, bsdf, tc = node_mat('concrete')
    n = nt.nodes.new('ShaderNodeTexNoise')
    n.inputs['Scale'].default_value = 3.0
    n.inputs['Detail'].default_value = 12.0
    n.inputs['Roughness'].default_value = 0.62
    nt.links.new(tc.outputs['Object'], n.inputs['Vector'])
    v = nt.nodes.new('ShaderNodeTexVoronoi')
    v.inputs['Scale'].default_value = 14.0
    nt.links.new(tc.outputs['Object'], v.inputs['Vector'])
    base = ramp(nt, n.outputs['Fac'], [(0.3, (0.16, 0.15, 0.14)), (0.7, (0.55, 0.53, 0.5))])
    cells = ramp(nt, v.outputs['Distance'], [(0.0, (0.75, 0.75, 0.75)), (0.35, (1, 1, 1))])
    nt.links.new(mix(nt, base.outputs['Color'], cells.outputs['Color'], 0.8), bsdf.inputs['Base Color'])
    bsdf.inputs['Roughness'].default_value = 0.85
    bump(nt, bsdf, n.outputs['Fac'], 0.25)
    return m


def mat_brick():
    m, nt, bsdf, tc = node_mat('brick')
    b = nt.nodes.new('ShaderNodeTexBrick')
    b.inputs['Scale'].default_value = 3.0
    b.inputs['Mortar Size'].default_value = 0.015
    b.inputs['Color1'].default_value = (0.42, 0.13, 0.07, 1)
    b.inputs['Color2'].default_value = (0.25, 0.09, 0.05, 1)
    b.inputs['Mortar'].default_value = (0.62, 0.6, 0.56, 1)
    b.offset_frequency, b.squash_frequency = 2, 2
    nt.links.new(tc.outputs['Object'], b.inputs['Vector'])
    n = nt.nodes.new('ShaderNodeTexNoise')
    n.inputs['Scale'].default_value = 20.0
    n.inputs['Detail'].default_value = 8.0
    nt.links.new(tc.outputs['Object'], n.inputs['Vector'])
    grit = ramp(nt, n.outputs['Fac'], [(0.35, (0.7, 0.7, 0.7)), (0.65, (1, 1, 1))])
    nt.links.new(mix(nt, b.outputs['Color'], grit.outputs['Color'], 1.0), bsdf.inputs['Base Color'])
    bsdf.inputs['Roughness'].default_value = 0.9
    bump(nt, bsdf, b.outputs['Fac'], 0.4)
    return m


def mat_plaster():
    m, nt, bsdf, tc = node_mat('plaster')
    n = nt.nodes.new('ShaderNodeTexNoise')
    n.inputs['Scale'].default_value = 1.5
    n.inputs['Detail'].default_value = 15.0
    n.inputs['Roughness'].default_value = 0.7
    nt.links.new(tc.outputs['Object'], n.inputs['Vector'])
    base = ramp(nt, n.outputs['Fac'], [(0.35, (0.42, 0.45, 0.47)), (0.65, (0.72, 0.72, 0.68))])
    v = nt.nodes.new('ShaderNodeTexVoronoi')
    v.feature = 'DISTANCE_TO_EDGE'
    v.inputs['Scale'].default_value = 6.0
    nt.links.new(tc.outputs['Object'], v.inputs['Vector'])
    cracks = ramp(nt, v.outputs['Distance'], [(0.0, (0.35, 0.35, 0.35)), (0.04, (1, 1, 1))])
    nt.links.new(mix(nt, base.outputs['Color'], cracks.outputs['Color'], 1.0), bsdf.inputs['Base Color'])
    bsdf.inputs['Roughness'].default_value = 0.8
    bump(nt, bsdf, n.outputs['Fac'], 0.2)
    return m


def mat_wood():
    m, nt, bsdf, tc = node_mat('wood')
    w = nt.nodes.new('ShaderNodeTexWave')
    w.inputs['Scale'].default_value = 3.0
    w.inputs['Distortion'].default_value = 6.0
    w.inputs['Detail'].default_value = 6.0
    nt.links.new(tc.outputs['Object'], w.inputs['Vector'])
    col = ramp(nt, w.outputs['Fac'], [(0.2, (0.18, 0.09, 0.04)), (0.8, (0.5, 0.3, 0.15))])
    nt.links.new(col.outputs['Color'], bsdf.inputs['Base Color'])
    bsdf.inputs['Roughness'].default_value = 0.55
    bump(nt, bsdf, w.outputs['Fac'], 0.15)
    return m


def mat_painted(rgb, pattern):
    m, nt, bsdf, tc = node_mat('painted')
    if pattern == 'checker':
        t = nt.nodes.new('ShaderNodeTexChecker')
        t.inputs['Scale'].default_value = 6.0
        t.inputs['Color1'].default_value = (*rgb, 1)
        t.inputs['Color2'].default_value = (0.9, 0.88, 0.82, 1)
        nt.links.new(tc.outputs['Object'], t.inputs['Vector'])
        src = t.outputs['Color']
    else:
        t = nt.nodes.new('ShaderNodeTexMagic')
        t.inputs['Scale'].default_value = 4.0
        t.turbulence_depth = 3
        nt.links.new(tc.outputs['Object'], t.inputs['Vector'])
        r = ramp(nt, t.outputs['Fac'], [(0.2, tuple(0.35 * c for c in rgb)), (0.8, rgb)])
        src = r.outputs['Color']
    n = nt.nodes.new('ShaderNodeTexNoise')
    n.inputs['Scale'].default_value = 30.0
    nt.links.new(tc.outputs['Object'], n.inputs['Vector'])
    grit = ramp(nt, n.outputs['Fac'], [(0.4, (0.8, 0.8, 0.8)), (0.6, (1, 1, 1))])
    nt.links.new(mix(nt, src, grit.outputs['Color'], 1.0), bsdf.inputs['Base Color'])
    bsdf.inputs['Roughness'].default_value = 0.6
    return m


# ------------------------------------------------------------------------------------ geometry
def plane(size_x, size_y, loc, rot, mat):
    bpy.ops.mesh.primitive_plane_add(size=1.0, location=loc, rotation=rot)
    o = bpy.context.object
    o.scale = (size_x, size_y, 1)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    o.data.materials.append(mat)
    return o


def box(cx, cy, w, d, h, mat, rot_z=0.0):
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(cx, cy, h / 2), rotation=(0, 0, rot_z))
    o = bpy.context.object
    o.scale = (w, d, h)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    bev = o.modifiers.new('bevel', 'BEVEL')
    bev.width, bev.segments = 0.015, 2
    o.data.materials.append(mat)
    return o


concrete, brick, plaster, wood = mat_concrete(), mat_brick(), mat_plaster(), mat_wood()
# Room (Blender Z-up; MotionK's Y-up world maps x -> x, y -> z, z -> -y): floor x -3..3, y 1..9, walls 3 m
plane(6, 8, (0, 5, 0), (0, 0, 0), concrete)
plane(6, 3, (0, 9, 1.5), (math.pi / 2, 0, 0), brick)
plane(8, 3, (-3, 5, 1.5), (math.pi / 2, 0, math.pi / 2), plaster)
plane(8, 3, (3, 5, 1.5), (math.pi / 2, 0, -math.pi / 2), brick)
box(-1.0, 4.0, 0.8, 0.8, 0.8, mat_painted((0.7, 0.3, 0.08), 'magic'), 0.2)
box(1.2, 5.5, 0.8, 0.8, 1.4, mat_painted((0.1, 0.25, 0.55), 'checker'), -0.15)
box(0.2, 7.0, 1.2, 0.8, 0.5, wood, 0.05)
box(-2.2, 7.6, 0.6, 1.4, 2.0, wood, 0.0)
bpy.ops.mesh.primitive_cylinder_add(radius=0.25, depth=0.9, location=(1.9, 3.4, 0.45))
bpy.context.object.data.materials.append(mat_painted((0.55, 0.1, 0.1), 'checker'))
bpy.ops.mesh.primitive_uv_sphere_add(radius=0.3, location=(-0.4, 5.4, 0.3), segments=48, ring_count=24)
bpy.ops.object.shade_smooth()
bpy.context.object.data.materials.append(mat_painted((0.2, 0.5, 0.25), 'magic'))

# ------------------------------------------------------------------------------------ light, world
bpy.ops.object.light_add(type='SUN', rotation=(math.radians(50), math.radians(-20), math.radians(35)))
sun = bpy.context.object.data
sun.energy, sun.angle, sun.color = 3.5, math.radians(3), (1.0, 0.92, 0.8)
bpy.ops.object.light_add(type='AREA', location=(0, 2.0, 2.9), rotation=(0, 0, 0))
ar = bpy.context.object.data
ar.energy, ar.size = 250.0, 3.0
world = bpy.data.worlds.new('world')
sc.world = world
world.use_nodes = True
world.node_tree.nodes['Background'].inputs['Color'].default_value = (0.55, 0.62, 0.75, 1)
world.node_tree.nodes['Background'].inputs['Strength'].default_value = 0.6

# ------------------------------------------------------------------------------------ camera
cam_data = bpy.data.cameras.new('cam')
cam_data.lens = P['lens_mm']
cam_data.sensor_fit = 'HORIZONTAL'
cam_data.sensor_width = P['sensor_mm']
cam_data.clip_start, cam_data.clip_end = 0.05, 100.0
cam = bpy.data.objects.new('cam', cam_data)
sc.collection.objects.link(cam)
sc.camera = cam
cam.rotation_mode = 'QUATERNION'
prev = None
for i, M in enumerate(P['cam']):
    cam.matrix_world = Matrix(M)
    q = cam.matrix_world.to_quaternion()
    if prev is not None and q.dot(prev) < 0:
        q.negate()
    prev = q
    cam.location = cam.matrix_world.to_translation()
    cam.rotation_quaternion = q
    cam.keyframe_insert('location', frame=i + 1)
    cam.keyframe_insert('rotation_quaternion', frame=i + 1)
ad = cam.animation_data
fcurves = []
if ad and ad.action:
    fcurves = list(getattr(ad.action, 'fcurves', []) or [])
    for layer in getattr(ad.action, 'layers', []) or []:
        for strip in layer.strips:
            for cb in strip.channelbags:
                fcurves.extend(cb.fcurves)
for fc in fcurves:
    for k in fc.keyframe_points:
        k.interpolation = 'LINEAR'

# ------------------------------------------------------------------------------------ render
sc.render.engine = 'CYCLES'
device = P.get('device', 'GPU').upper()
if device == 'GPU':
    prefs = bpy.context.preferences.addons['cycles'].preferences
    for kind in ('OPTIX', 'CUDA', 'HIP', 'METAL', 'ONEAPI'):
        try:
            prefs.compute_device_type = kind
        except TypeError:
            continue
        prefs.get_devices()
        gpus = [d for d in prefs.devices if d.type == kind]
        if gpus:
            for d in prefs.devices:
                d.use = d.type == kind
            print('GPU', kind, [d.name for d in gpus], flush=True)
            break
    else:
        raise RuntimeError('no GPU found for Cycles (use --device cpu only if you really mean it)')
    sc.cycles.denoising_use_gpu = True
sc.cycles.device = device
sc.render.threads_mode = 'FIXED'                 # keep the CPU light: the GPU does the rendering
sc.render.threads = int(P.get('cpu_threads', 4))
sc.cycles.samples = int(P['samples'])
sc.cycles.use_adaptive_sampling = True
sc.cycles.use_denoising = True
sc.cycles.denoiser = 'OPENIMAGEDENOISE'
sc.cycles.max_bounces = 4
sc.render.resolution_x, sc.render.resolution_y = int(P['W']), int(P['H'])
sc.render.resolution_percentage = 100
sc.render.fps = int(round(P['fps']))
sc.frame_start, sc.frame_end = 1, len(P['cam'])
sc.render.use_motion_blur = bool(P['motion_blur'])
sc.render.motion_blur_shutter = float(P['shutter'])
if P.get('rolling', 0) > 0:
    sc.cycles.rolling_shutter_type = 'TOP'
    sc.cycles.rolling_shutter_duration = float(P['rolling'])
sc.render.image_settings.file_format = 'PNG'
sc.render.image_settings.color_mode = 'RGB'
os.makedirs(P['out_dir'], exist_ok=True)

# the camera Blender actually used, read back per frame (checks the keying)
used = []
for i in range(len(P['cam'])):
    sc.frame_set(i + 1)
    used.append([list(r) for r in cam.matrix_world])
json.dump(dict(cam=used, lens_mm=cam_data.lens, sensor_mm=cam_data.sensor_width),
          open(os.path.join(P['out_dir'], 'blender_camera.json'), 'w'))

frames = P.get('only') or list(range(len(P['cam'])))
for i in frames:
    sc.frame_set(i + 1)
    sc.render.filepath = os.path.join(P['out_dir'], f'f_{i:04d}.png')
    bpy.ops.render.render(write_still=True)
    print(f'RENDERED {i}', flush=True)
print('DONE', flush=True)
