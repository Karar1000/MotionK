"""The agent's side of Studio, served by motiontrack.mcp_server. Answers are short and say what to do next."""
import base64
import os
import subprocess
import sys
import time

import cv2
import numpy as np

from . import server
from .store import ROOT, Session, _write

GUIDE = ('MotionK turns footage and websites into motion data. You do the work; a person steers it on a local page. Loop: '
         'open_session -> give the person the url -> track_camera (for a website: recreate_site) -> wait -> tell (ask when something is unclear) -> '
         'wait -> run it again if they corrected something -> export_camera or export_site once they approve. '
         'wait returns as soon as the person acts or the job ends, so never poll. look shows you what they see.')

_S = {'type': 'string', 'description': 'Session id from open_session.'}


def _tool(name, description, required=(), **props):
    return dict(name=name, description=description,
                inputSchema=dict(type='object', properties=props, required=list(required), additionalProperties=False))


TOOLS = [
    _tool('open_session', 'Start here for footage or a website. Opens it in MotionK Studio, the page where a person watches and '
          'steers. Returns the session id and the url to give them.', ['footage'],
          footage={'type': 'string', 'description': 'Video file, folder of images, a pattern like shot_*.png, or a website (https://...).'},
          title={'type': 'string'}, first={'type': 'integer', 'description': 'First frame to use.'},
          last={'type': 'integer'}, fps={'type': 'number', 'description': 'For images. Default 24.'}),
    _tool('track_camera', 'Work out how the camera moved, in the background (about a minute). Uses everything the '
          'person has set so far: ignored areas and a known lens. Then call wait.', ['session'], session=_S,
          lens_mm={'type': 'number', 'description': 'Only if known: full-frame equivalent (36 mm wide sensor).'}),
    _tool('recreate_site', 'Record a website, work out how everything on it moves, rebuild it without its own scripts and '
          'compare the two, in the background (two to six minutes). Then call wait.', ['session'], session=_S,
          seconds={'type': 'number', 'description': 'How long to record. Default 6.'},
          scroll={'type': 'integer', 'description': 'How far to scroll, px. Default 1500; 0 for only the intro.'},
          start={'type': 'number', 'description': 'When to start scrolling, s. Default 1.6; later for a long intro.'},
          enter={'type': 'string', 'description': 'The words on a button the site waits behind. Usual ones (Enter) are found and pressed without this. For an age check, cookies or terms, ask the person first.'}),
    _tool('wait', 'Wait for the person or the running job, whichever comes first. Returns what is new, what the '
          'person has decided in total, and the next step.', ['session'], session=_S,
          seconds={'type': 'number', 'description': 'Longest wait. Default 45, at most 300.'}),
    _tool('tell', 'Write to the person. With options it is a question with buttons (they can also type); use [] for '
          'an open question. Ask one thing at a time, in plain words.', ['session', 'text'], session=_S,
          text={'type': 'string'}, options={'type': 'array', 'items': {'type': 'string'}, 'maxItems': 4},
          frame={'type': 'integer', 'description': 'Frame to show them with it.'}),
    _tool('look', 'See a frame as the person sees it: tracked points (orange = 1.5 to 3 px off), ignored areas, notes. '
          'For a website: original, ours, difference in red, and what is moving.',
          ['session', 'frame'], session=_S, frame={'type': 'integer'}),
    _tool('export_camera', 'Write the camera as a .usda file for Houdini, Blender, Maya or Unreal.',
          ['session', 'path'], session=_S, path={'type': 'string'},
          take={'type': 'integer', 'description': 'Default: the approved take, else the newest.'},
          overwrite={'type': 'boolean'}),
    _tool('export_site', 'Write a folder with motion.json (every move: what, when, how long, easing, stagger) and index.html '
          '(the page without its own scripts, playing our motion as recorded).', ['session', 'path'], session=_S,
          path={'type': 'string', 'description': 'Folder.'}, take={'type': 'integer'}, overwrite={'type': 'boolean'},
          dots={'type': 'boolean', 'description': 'Also write the path of every point of a WebGL canvas as a USD point cloud. Large; about a minute.'}),
]


def _slim(e):
    return {k: v for k, v in e.items() if k not in ('t',)}


def open_session(a, resolve):
    src = a['footage']
    s = Session.create(src if '*' in src or src.lower().startswith(('http://', 'https://')) else resolve(src), a.get('title'), a.get('first'), a.get('last'), a.get('fps'))
    m = s.meta
    if s.web:
        return dict(session=s.id, url=f'{server.ensure()}/#{s.id}', next='give the person the url, then recreate_site')
    return dict(session=s.id, url=f'{server.ensure()}/#{s.id}', frames=[m['frames'][0], m['frames'][-1]],
                size=[m['W'], m['H']], next='give the person the url, then track_camera')


def _job(s, kind, *args):
    if server.running(s):
        raise RuntimeError('a job is already running here: call wait')
    cmd = [sys.executable, '-m', 'motiontrack.studio', kind, s.id, *args]
    env = dict(os.environ, OMP_NUM_THREADS='6', OPENBLAS_NUM_THREADS='6')
    began = time.time()
    with open(os.path.join(s.dir, 'job.log'), 'w', encoding='utf-8') as log:
        p = subprocess.Popen(cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                             **(dict(creationflags=0x08000000) if os.name == 'nt' else dict(start_new_session=True)))
    _write(os.path.join(s.dir, 'job.json'), dict(pid=p.pid, kind=kind, started=began))
    return dict(started=True, next='wait')


def track_camera(a, resolve=None):
    s = Session(a['session'])
    if s.web:
        raise ValueError('this session is a website: use recreate_site')
    return _job(s, 'track', *(['--lens-mm', str(float(a['lens_mm']))] if a.get('lens_mm') else []))


def check_recording(seconds=None, scroll=None, start=None, usual=6.0):
    if seconds is not None and not 1 <= seconds <= 30 or scroll is not None and not 0 <= scroll <= 30000:
        raise ValueError('seconds is 1 to 30, scroll 0 to 30000')
    if start is not None and not 0 <= start < (seconds or usual) - 1:
        raise ValueError('start must leave at least a second to scroll in')


def recreate_site(a, resolve=None):
    s = Session(a['session'])
    if not s.web:
        raise ValueError('this session is footage: use track_camera')
    seconds, scroll, start, enter = (a.get(k) for k in ('seconds', 'scroll', 'start', 'enter'))
    check_recording(seconds, scroll, start, s.meta['source']['seconds'])
    return _job(s, 'recreate', *(f'--{k}={v}' for k, v in (('seconds', seconds), ('scroll', scroll), ('start', start), ('enter', enter)) if v is not None))


def _next(new, steer, busy, web=False):
    kinds = {e['type'] for e in new}
    if 'stop' in kinds:
        return 'they stopped it: ask what to change before you run it again'
    if busy and not kinds & {'result', 'failed'}:       # it writes its last word just before it ends
        return 'the job is still running: wait'
    if 'approve' in kinds:
        return f"take {steer['approved_take']} is approved: {'export_site' if web else 'export_camera'}"
    if kinds & {'ignore', 'unignore', 'lens'} or any(e.get('verdict') == 'slides' for e in new):
        return 'track_camera again: it applies their ignored areas and lens by itself'
    if 'failed' in kinds:
        return 'read the error, tell the person in plain words, and suggest what to change'
    if 'result' in kinds:
        return 'look at a frame or two, then tell the person what came out and ask about anything under check'
    if new:
        return 'act on what they said'
    return 'nothing new: wait again, or go on with other work'


def wait(a, resolve=None):
    s = Session(a['session'])
    end, mark = time.time() + min(max(float(a.get('seconds') or 45), 0), 300), os.path.join(s.dir, 'listening.json')
    had_job, beat = bool(server.running(s)), 0
    try:
        while True:
            new = s.unread()
            busy = bool(server.running(s))
            if had_job and not busy and not new:     # ended without a word: killed, or crashed hard
                time.sleep(0.3)
                new = s.unread() or [s.add('motionk', 'failed', text='the job stopped without a result')]
            if new or time.time() >= end:
                break
            if time.time() > beat:
                _write(mark, dict(until=time.time() + 4))
                beat = time.time() + 2
            time.sleep(0.2)
    finally:
        _write(mark, dict(until=0))
    if new:
        s.mark_read(new[-1]['id'])
    steer = {k: v for k, v in s.steer().items() if v}
    out = dict(new=[_slim(e) for e in new], next=_next(new, s.steer(), busy, s.web))
    if steer:
        out['decided'] = steer
    return out


def tell(a, resolve=None):
    s, extra = Session(a['session']), {}
    if a.get('frame') is not None:
        if a['frame'] not in s.meta['frames']:
            raise ValueError(f"no frame {a['frame']}; the footage has {s.meta['frames'][0]} to {s.meta['frames'][-1]}")
        extra['frame'] = a['frame']
    if 'options' in a:
        e = s.add('agent', 'ask', text=a['text'], options=[str(o) for o in a['options']][:4], **extra)
        return dict(asked=e['id'], next='wait')
    s.add('agent', 'say', text=a['text'], **extra)
    return dict(ok=True)


def picture(s, frame, width=960):
    """The frame with what the page draws on it, as a JPEG."""
    from .camera import project
    img = s.image(frame)
    k = min(1.0, width / img.shape[1])
    img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    pt = lambda p: tuple(int(round(v * k)) for v in p)
    if s.takes():
        take = s.take()
        i = take['frames'].index(frame)
        if take['R'][i][0] is not None:
            uv = project(take, i, [p['X'] for p in take['points']])
            for p, q in zip(take['points'], uv):
                if i in p['at']:
                    j = p['at'].index(i)
                    m = np.array(p['uv'][2 * j:2 * j + 2])
                    off = np.linalg.norm(m - q)
                    if off <= 3:                     # the solver leaves the others out
                        cv2.circle(img, pt(m), 2, (60, 140, 255) if off > 1.5 else (255, 255, 255), -1, cv2.LINE_AA)
    for b in s.steer()['ignore']:
        cv2.rectangle(img, pt(b['box'][:2]), pt(b['box'][2:]), (90, 90, 255), 2)
    for e in s.events():
        if e['type'] in ('note', 'check') and e['frame'] == frame:
            cv2.drawMarker(img, pt(e['xy']), (0, 200, 255), cv2.MARKER_CROSS, 18, 2)
            cv2.putText(img, f"#{e['id']}", (pt(e['xy'])[0] + 10, pt(e['xy'])[1] - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                        (0, 200, 255), 1, cv2.LINE_AA)
    return cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()


def look(a, resolve=None):
    s = Session(a['session'])
    if a['frame'] not in s.meta['frames']:
        raise ValueError(f"no frame {a['frame']}; the footage has {s.meta['frames'][0]} to {s.meta['frames'][-1]}")
    if s.web:
        from . import site
        take = s.take()
        t = a['frame'] * 1000 / take['fps']
        jpg = cv2.imencode('.jpg', site.picture(s, a['frame'], take), [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()
        return dict(frame=a['frame'], shows='original | ours | difference', off_percent=take['off'][a['frame']],
                    moving=[f"{g['n']} x {', '.join(g['names'])}: {g['what']}" for g in take['groups']
                            if g['at'] <= t <= g.get('last', g['at'] + g['every'] * (g['n'] - 1)) + g['ms']][:12],
                    notes=[_slim(e) for e in s.events() if e['type'] == 'note' and e['frame'] == a['frame']],
                    _jpeg=base64.b64encode(jpg).decode())
    marks = [_slim(e) for e in s.events() if e['type'] in ('note', 'check') and e['frame'] == a['frame']]
    return dict(frame=a['frame'], marks=marks, _jpeg=base64.b64encode(picture(s, a['frame'])).decode())


def export_camera(a, resolve):
    from .camera import write_usd
    s, path = Session(a['session']), resolve(a['path'])
    if s.web:
        raise ValueError('this session is a website: use export_site')
    if not path.lower().endswith('.usda'):
        path += '.usda'
    if os.path.exists(path) and not a.get('overwrite'):
        raise FileExistsError(f'{path} exists; pass overwrite: true to replace it')
    take = s.take(a.get('take') or s.steer()['approved_take'])
    write_usd(take, path)
    s.add('agent', 'export', path=path, take=take['take'])
    return dict(path=path, take=take['take'], lens_mm=take['lens_mm'], scale=take['scale'],
                approved=s.steer()['approved_take'] == take['take'])


def export_site(a, resolve):
    from . import site
    s, path = Session(a['session']), resolve(a['path'])
    if not s.web:
        raise ValueError('this session is footage: use export_camera')
    if os.path.isdir(path) and os.listdir(path) and not a.get('overwrite'):
        raise FileExistsError(f'{path} is not empty; pass overwrite: true to write into it')
    take = s.take(a.get('take') or s.steer()['approved_take'])
    dots = site.export(s, take, path, bool(a.get('dots')))
    s.add('agent', 'export', path=path, take=take['take'])
    return dict(path=path, files=['motion.json', 'index.html'] + [f for f in ('dots.usdc', 'dots.usda') if dots and os.path.isfile(os.path.join(path, f))],
                take=take['take'], **(dict(dots=dots) if dots else {}),
                approved=s.steer()['approved_take'] == take['take'],
                note='index.html still loads pictures and fonts from the original site')


HANDLERS = {f.__name__: f for f in (open_session, track_camera, recreate_site, wait, tell, look, export_camera, export_site)}
