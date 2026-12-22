"""Put a Fusion composition into DaVinci Resolve, render it, and check what came out (Resolve Studio, running).

    from motiontrack.export import fusion, resolve
    c = fusion.Comp(1920, 1080, 60, 600); ...
    r = resolve.make(c, 'My piece', 'out/my_piece.mp4')
    print(resolve.tell(r))

Two questions are asked of every piece, so that a fault is found here and not by the person who watches it:
  1. Did Resolve understand it? Every animated control is read back from Resolve and compared with the plan.
  2. Does it play well? The rendered video is searched for snaps (a jump in one frame), stillness and empty frames, and
     the layers that carry the piece have to stay in the picture.
Works in its own project and never opens or changes another one.
"""
import os
import subprocess
import sys
import time

import numpy as np

PROJECT = 'MotionK motion graphics'


def connect():
    """The running Resolve, or None."""
    if sys.platform == 'win32':
        lib = r'C:\Program Files\Blackmagic Design\DaVinci Resolve\fusionscript.dll'
        api = os.path.expandvars(r'%PROGRAMDATA%\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting\Modules')
    elif sys.platform == 'darwin':
        lib = '/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents/Libraries/Fusion/fusionscript.so'
        api = '/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules'
    else:
        lib, api = '/opt/resolve/libs/Fusion/fusionscript.so', '/opt/resolve/Developer/Scripting/Modules'
    os.environ.setdefault('RESOLVE_SCRIPT_LIB', lib)
    if api not in sys.path:
        sys.path.append(api)
    try:
        import DaVinciResolveScript as dvr
    except ImportError:
        return None
    return dvr.scriptapp('Resolve')


def load(comp, name, work, project=PROJECT):
    """Put `comp` on a new timeline called `name` in our own project. Returns (project, timeline, composition)."""
    app = connect()
    if app is None:
        raise RuntimeError('DaVinci Resolve Studio is not running, or its scripting is switched off (Preferences > System > General)')
    pm = app.GetProjectManager()
    pr = pm.GetCurrentProject()
    if pr is None or pr.GetName() != project:
        pr = pm.LoadProject(project) or pm.CreateProject(project)
    if pr is None:
        raise RuntimeError(f'could not open the project "{project}"')
    for k, v in (('timelineFrameRate', f'{comp.fps:g}'), ('timelineResolutionWidth', str(comp.w)), ('timelineResolutionHeight', str(comp.h))):
        pr.SetSetting(k, v)
    work = os.path.abspath(work)                            # Resolve does not know our working folder
    os.makedirs(work, exist_ok=True)
    # a clip carries the composition; a still would be cut at five seconds
    n = comp.frames
    clip = os.path.join(work, f'carrier_{comp.w}x{comp.h}_{comp.fps:g}_{n}.mp4')
    if not os.path.exists(clip):
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'lavfi', '-i', f'color=c=black:s={comp.w}x{comp.h}:r={comp.fps:g}:d={(n + 2) / comp.fps}',
                        '-c:v', 'libx264', '-qp', '30', '-pix_fmt', 'yuv420p', clip], check=True)
    mp = pr.GetMediaPool()
    old = [t for t in (pr.GetTimelineByIndex(i + 1) for i in range(pr.GetTimelineCount())) if t and t.GetName() == name]
    if old:
        mp.DeleteTimelines(old)
    item = next((m for m in mp.GetRootFolder().GetClipList() if m.GetName() == os.path.basename(clip)), None) or mp.ImportMedia([clip])[0]
    tl = mp.CreateEmptyTimeline(name)
    pr.SetCurrentTimeline(tl)
    it = mp.AppendToTimeline([{'mediaPoolItem': item, 'startFrame': 0, 'endFrame': n}])[0]
    path = comp.save(os.path.join(work, name.replace(' ', '_') + '.comp'))
    if not it.ImportFusionComp(path):
        raise RuntimeError(f'Resolve did not accept {path}')
    fc = it.GetFusionCompByIndex(it.GetFusionCompCount())
    if it.GetDuration() < n:
        raise RuntimeError(f'the clip is {it.GetDuration()} frames long, not {n}')
    pm.SaveProject()
    return pr, tl, fc


def render(pr, out, quality='Best'):
    """Render the current timeline to an .mp4 on the graphics card."""
    out = os.path.abspath(out)
    if os.path.exists(out):
        os.remove(out)
    codecs = pr.GetRenderCodecs('mp4')
    pr.SetCurrentRenderFormatAndCodec('mp4', next((v for v in codecs.values() if v == 'H264_NVIDIA'), 'H264'))
    pr.SetRenderSettings({'SelectAllFrames': True, 'TargetDir': os.path.dirname(out), 'CustomName': os.path.splitext(os.path.basename(out))[0],
                          'ExportVideo': True, 'ExportAudio': False, 'VideoQuality': quality})
    job = pr.AddRenderJob()
    pr.StartRendering([job])
    while True:
        s = pr.GetRenderJobStatus(job)
        if s.get('JobStatus') in ('Complete', 'Failed', 'Cancelled'):
            break
        time.sleep(.5)
    pr.DeleteRenderJob(job)
    if s['JobStatus'] != 'Complete':
        raise RuntimeError(f'the render ended as {s["JobStatus"]}: {s.get("Error", "")}')
    return out


def understood(comp, fc, each=9):
    """Read every animated control back from Resolve and compare with the plan. Returns the ones that differ."""
    bad = []
    tools = {}
    for (tool, cid), (v, _) in comp.plan.items():
        t = tools.setdefault(tool, fc.FindTool(tool))
        if t is None:
            bad.append((tool, cid, 'missing', 0, 0))
            continue
        if comp.at(tool, cid, 0) is None:
            continue
        if isinstance(v, (int, float)):
            times = [0.0]
        else:
            ks = [q[0] for q in v]
            times = sorted({round(a + (b - a) * u, 6) for a, b in zip(ks, ks[1:]) for u in np.linspace(0, 1, 5)})
            times = times[::max(1, len(times) // (each * 2))]
        size = max(abs(comp.at(tool, cid, q)) for q in times) or 1
        for q in times:
            f = q * comp.fps
            if not 0 <= f < comp.frames:
                continue
            got, want = t.GetInput(cid, f), comp.at(tool, cid, q)
            if got is None or abs(got - want) > max(.003 * size, 1e-3):
                bad.append((tool, cid, round(q, 3), want, got))
                break
    for name in comp.rides:                                  # a rider sits on the tip of its line
        a, b = comp.spans[name]
        for f in np.linspace(max(a, 0), min(b, comp.frames - 1), each):
            t = fc.FindTool(name)
            x, y = comp.tip(name, f / comp.fps)
            off = float(np.hypot(t.GetInput('MKX', float(f)) - x, t.GetInput('MKY', float(f)) - y))
            if off > 3:
                bad.append((name, 'on its line', round(f / comp.fps, 3), 0, off))
                break
    return bad


def frames(path, w=480):
    """The video as small grey frames."""
    import cv2
    v = cv2.VideoCapture(path)
    fps = v.get(cv2.CAP_PROP_FPS)
    out = []
    while True:
        ok, f = v.read()
        if not ok:
            break
        out.append(cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (w, int(w * f.shape[0] / f.shape[1])), interpolation=cv2.INTER_AREA))
    return np.stack(out).astype(np.float32), fps


def plays(path, allow=()):
    """What a viewer would trip over: [(kind, from s, to s, how much)]. `allow` = seconds where a hard cut is meant."""
    v, fps = frames(path)
    page = np.median(v.reshape(len(v), -1)[:, ::7])
    d = np.abs(np.diff(v, axis=0)).mean((1, 2))             # how much changes from frame n to n + 1
    out = []
    for n in range(2, len(d) - 2):
        near = max(d[n - 2], d[n - 1], d[n + 1], d[n + 2])
        if d[n] > .12 and d[n] > 3 * near + .02 and not any(abs((n + 1) / fps - a) < .05 for a in allow):
            out.append(('snap', round((n + 1) / fps, 3), round((n + 1) / fps, 3), round(float(d[n] / max(near, .01)), 1)))
    full = (np.abs(v - page) > 6).mean((1, 2))

    def runs(m, kind, least):
        n = 0
        while n < len(m):
            if m[n]:
                k = n
                while k < len(m) and m[k]:
                    k += 1
                if k - n >= least:
                    out.append((kind, round(n / fps, 3), round(k / fps, 3), k - n))
                n = k
            n += 1
    runs(d < .004, 'still', max(4, int(.12 * fps)))
    runs(full < .0006, 'empty', max(2, int(.05 * fps)))
    return sorted(out, key=lambda q: q[1])


def make(comp, name, out, work=None, allow=(), hero=(), draw=True):
    """Load, read back, render and look: {'video', 'controls', 'misread', 'faults', 'seconds'}. `hero` = layers that must stay in the
    picture; that is checked before anything is loaded."""
    t0 = time.time()
    lost = [('outside the frame: ' + h, a, b, f'{m} px') for h in hero for a, b, m in comp.outside(h)]
    pr, _, fc = load(comp, name, work or os.path.join(os.path.dirname(os.path.abspath(out)), 'work'))
    r = {'controls': len(comp.plan), 'misread': understood(comp, fc), 'faults': lost, 'video': None}
    if draw and not r['misread']:
        r['video'] = render(pr, out)
        r['faults'] = sorted(lost + plays(r['video'], allow), key=lambda q: q[1])
    r['seconds'] = round(time.time() - t0, 1)
    return r


def tell(r):
    s = [f'{r["controls"]} controls read back from Resolve, {len(r["misread"])} differ from the plan']
    s += [f'  {a}.{b} at {t} s: planned {w:.4g}, Resolve has {g if g is None else round(g, 4)}' if t != 'missing' else f'  {a} is missing' for a, b, t, w, g in r['misread'][:12]]
    if r['video']:
        s.append(f'rendered {r["video"]}')
        s.append('plays without snaps, stillness or empty frames' if not r['faults'] else f'{len(r["faults"])} places to look at')
        s += [f'  {k} at {a} s' + (f' to {b} s' if b != a else '') + f' ({m})' for k, a, b, m in r['faults']]
    return '\n'.join(s) + f'\n{r["seconds"]} s in all'


def film(video, sounds, marks, name, project=PROJECT, fps=60, size=(1920, 1080)):
    """A finished film on its own timeline: the picture on top, one track per sound, a marker per scene.

    sounds [(track name, file)], marks [(seconds, name)]. Everything is read back from Resolve; returns what is there.
    """
    app = connect()
    if app is None:
        raise RuntimeError('DaVinci Resolve Studio is not running, or its scripting is switched off (Preferences > System > General)')
    pm = app.GetProjectManager()
    pr = pm.GetCurrentProject()
    if pr is None or pr.GetName() != project:
        pr = pm.LoadProject(project) or pm.CreateProject(project)
    if pr is None:
        raise RuntimeError(f'could not open the project "{project}"')
    mp = pr.GetMediaPool()
    mp.SetCurrentFolder(mp.GetRootFolder())
    old = [t for t in (pr.GetTimelineByIndex(i + 1) for i in range(pr.GetTimelineCount())) if t and t.GetName() == name]
    if old:
        mp.DeleteTimelines(old)
    items = []
    for f in [video] + [s for _, s in sounds]:
        f = os.path.abspath(f)
        have = next((m for m in mp.GetRootFolder().GetClipList() if os.path.normcase(m.GetClipProperty('File Path') or '') == os.path.normcase(f)), None)
        items.append(have or mp.ImportMedia([f])[0])
    tl = mp.CreateEmptyTimeline(name)
    pr.SetCurrentTimeline(tl)
    tl.SetSetting('useCustomSettings', '1')
    for k, v in (('timelineFrameRate', f'{fps:g}'), ('timelineResolutionWidth', str(size[0])), ('timelineResolutionHeight', str(size[1]))):
        tl.SetSetting(k, v)
    while tl.GetTrackCount('audio') < len(sounds):
        tl.AddTrack('audio', 'stereo')
    start = tl.GetStartFrame()
    mp.AppendToTimeline([{'mediaPoolItem': items[0], 'mediaType': 1, 'trackIndex': 1, 'recordFrame': start}])
    for i, ((n, _), it) in enumerate(zip(sounds, items[1:]), 1):
        mp.AppendToTimeline([{'mediaPoolItem': it, 'mediaType': 2, 'trackIndex': i, 'recordFrame': start}])
        tl.SetTrackName('audio', i, n)
    tl.SetTrackName('video', 1, 'Film')
    for t, n in marks:
        tl.AddMarker(round(t * fps), 'Purple', n, '', 1)
    pm.SaveProject()
    got = {(k, i): [(c.GetStart() - start, c.GetDuration()) for c in tl.GetItemListInTrack(k, i) or []]
           for k in ('video', 'audio') for i in range(1, tl.GetTrackCount(k) + 1)}
    return {'timeline': tl.GetName(), 'fps': tl.GetSetting('timelineFrameRate'), 'size': (tl.GetSetting('timelineResolutionWidth'), tl.GetSetting('timelineResolutionHeight')),
            'tracks': got, 'marks': {k: v['name'] for k, v in (tl.GetMarkers() or {}).items()}}
