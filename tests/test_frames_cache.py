"""The frame cache must be found again by later runs (separate processes) and by other spellings of the same path."""
import os
import subprocess
import sys

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _tag(pattern, cache):
    code = ('import sys; sys.path.insert(0, sys.argv[1]); from motiontrack.frames import FrameSource; '
            'print(FrameSource(range(1, 4), pattern=sys.argv[2], size=(16, 8), cache_dir=sys.argv[3]).cache_tag())')
    return subprocess.run([sys.executable, '-c', code, ROOT, pattern, cache], capture_output=True, text=True,
                          check=True).stdout.strip()


def test_cache_tag_is_stable_across_processes_and_paths(tmp_path):
    for f in range(1, 4):
        cv2.imwrite(str(tmp_path / f'f{f:03d}.png'), np.full((20, 40, 3), f * 40, np.uint8))
    absolute = str(tmp_path / 'f{f:03d}.png')
    relative = os.path.relpath(absolute, os.getcwd()) if os.path.splitdrive(absolute)[0] == os.path.splitdrive(os.getcwd())[0] else absolute
    tags = {_tag(absolute, str(tmp_path / 'c')), _tag(absolute, str(tmp_path / 'c')), _tag(relative, str(tmp_path / 'c'))}
    assert len(tags) == 1


def test_second_load_reads_the_cache(tmp_path):
    from motiontrack.frames import FrameSource
    for f in range(1, 4):
        cv2.imwrite(str(tmp_path / f'f{f:03d}.png'), np.full((20, 40, 3), f * 40, np.uint8))
    pat, cache = str(tmp_path / 'f{f:03d}.png'), str(tmp_path / 'c')
    a = FrameSource(range(1, 4), pattern=pat, size=(16, 8), cache_dir=cache).load_all()
    assert len(os.listdir(cache)) == 1
    os.remove(str(tmp_path / 'f002.png'))                        # a cache hit must not need the images
    b = FrameSource(range(1, 4), pattern=pat, size=(16, 8), cache_dir=cache).load_all()
    assert np.array_equal(a, b) and len(os.listdir(cache)) == 1
