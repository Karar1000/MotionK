"""Review renders: outline overlays, plain silhouettes, diff images, video encode."""
import os
import subprocess
import numpy as np
import cv2


def outline(mask, thickness=1):
    k = np.ones((2 * thickness + 1, 2 * thickness + 1), np.uint8)
    return cv2.subtract(mask, cv2.erode(mask, k))


def overlay_frame(bg_rgb, masks, colours=((255, 30, 40),), thickness=1):
    out = bg_rgb.copy()
    for i, m in enumerate(masks):
        e = outline(m, thickness) > 0
        out[e] = colours[i % len(colours)]
    return out


def silhouette_frame(masks, W, H, bg=(128, 128, 130), fg=((200, 150, 90), (180, 135, 80))):
    out = np.zeros((H, W, 3), np.uint8); out[:] = bg
    for i, m in enumerate(masks):
        out[m > 0] = fg[i % len(fg)]
    return out


def diff_frame(bg_rgb, ours, theirs):
    """their-only = green, ours-only = magenta, over a darkened frame."""
    out = (bg_rgb * 0.55).astype(np.uint8)
    o = ours > 0; t = theirs > 0
    out[t & ~o] = (40, 230, 60)
    out[o & ~t] = (230, 40, 200)
    return out


def encode(frames_dir, pattern, out_path, fps=24, crf=18, start=None):
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    if start is None:   # first frame number present on disk
        import re
        rx = re.compile('^' + re.sub(r'%0?(\d*)d', r'(\\d+)', re.escape(pattern)) + '$')
        nums = [int(m.group(1)) for m in (rx.match(n) for n in os.listdir(frames_dir)) if m]
        start = min(nums) if nums else 0
    cmd = ['ffmpeg', '-y', '-loglevel', 'error', '-framerate', str(fps), '-start_number', str(start),
           '-i', os.path.join(frames_dir, pattern),
           '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-crf', str(crf), out_path]
    subprocess.run(cmd, check=True)
