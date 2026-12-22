"""Regenerate the Blender-written USD fixtures (Blender 5.1, `blender -b -P` or the `bpy` module).

    python tests/assets/usd/make_blender_fixture.py

Writes `blender_scene.usda` (Blender's own USD exporter, default settings) and `blender_scene_truth.json`: every
object's world matrix straight from Blender's evaluated scene, not from USD. The scene is made up. It covers what
real files do: Euler rotation that wraps past 180 degrees, Z up, a parent chain, non-uniform scale, a moving camera
with an animated and shifted lens.
"""
import json
import math
import os

import bpy
from bpy_extras.object_utils import world_to_camera_view

HERE = os.path.dirname(os.path.abspath(__file__))
F0, F1 = 10, 34


def key(ob, frame, loc=None, rot=None, scale=None):
    for prop, val in (('location', loc), ('rotation_euler', rot), ('scale', scale)):
        if val is not None:
            setattr(ob, prop, val)
            ob.keyframe_insert(prop, frame=frame)


bpy.ops.wm.read_factory_settings(use_empty=True)
sc = bpy.context.scene
sc.frame_start, sc.frame_end = F0, F1
sc.render.fps = 24
sc.render.resolution_x, sc.render.resolution_y = 1920, 1080

rig = bpy.data.objects.new('rig', None)
sc.collection.objects.link(rig)
key(rig, F0, (0.2, -0.1, 0.3), (0.0, 0.0, 0.0))
key(rig, F1, (0.5, 0.4, 0.6), (0.3, -0.2, math.radians(200)))

bpy.ops.mesh.primitive_cube_add(size=0.2)
part = bpy.context.object
part.name = 'part'
part.parent = rig
key(part, F0, (0.3, 0.0, 0.1), (0.1, 0.2, 0.3), (1.0, 1.0, 1.0))
key(part, F1, (0.1, 0.2, -0.1), (1.4, -0.7, 2.9), (1.5, 0.8, 1.2))

bpy.ops.mesh.primitive_cube_add(size=0.1, location=(-0.4, 0.7, 0.05), rotation=(0.0, 0.5, 0.25))
bpy.context.object.name = 'still'

cam = bpy.data.objects.new('shot_cam', bpy.data.cameras.new('shot_cam'))
sc.collection.objects.link(cam)
sc.camera = cam
key(cam, F0, (2.0, -2.5, 1.2), (1.2, 0.0, 0.65))
key(cam, F1, (1.5, -2.8, 1.5), (1.1, 0.05, 0.5))
cam.data.shift_x = 0.05
for f, mm in ((F0, 35.0), (F1, 50.0)):
    cam.data.lens = mm
    cam.data.keyframe_insert('lens', frame=f)

names = ('rig', 'part', 'still', 'shot_cam')
truth = {'fps': 24, 'frames': list(range(F0, F1 + 1)), 'z_up_world': {n: [] for n in names}, 'lens_mm': [],
         'part_px': [],
         'sensor_mm': cam.data.sensor_width, 'shift_x': cam.data.shift_x, 'blender': bpy.app.version_string}
for f in truth['frames']:
    sc.frame_set(f)
    for n in names:
        truth['z_up_world'][n].append([round(v, 9) for row in bpy.data.objects[n].matrix_world for v in row])
    truth['lens_mm'].append(cam.data.lens)
    u, v, _ = world_to_camera_view(sc, cam, part.matrix_world.translation)      # where Blender sees the part, px
    truth['part_px'].append([u * 1920 - 0.5, (1 - v) * 1080 - 0.5])
with open(os.path.join(HERE, 'blender_scene_truth.json'), 'w', encoding='utf-8', newline='\n') as fh:
    json.dump(truth, fh)
bpy.ops.wm.usd_export(filepath=os.path.join(HERE, 'blender_scene.usda'), export_animation=True, export_materials=False)
