"""The open toolset for an agent that makes or studies motion: eyes, ears, ruler and hands. Few tools, each strong, none of them a gate."""
import json
import re
import threading
from pathlib import Path

GUIDE = ('For films, motion graphics and references: motion_study a link or file to get its whole story in pictures and numbers, motion_look at any moment or detail, '
         'motion_follow a thing to get its exact path and easing, then write your own scene (any web page, or our film engine: film_guide) and film_make it, motion_compare it with the reference. '
         'Take the tools in any order, skip what you do not need, go against any number. The person points at something and says what they want; the rest is yours: finish it, look at your own result and improve it before you show it. ')

WHAT = 'A link (YouTube, Vimeo, any page with a video), a video file, a picture or folder of frames, a web page or .html file, or a film scene (.js).'


def _t(name, description, required, **props):
    return dict(name=name, description=description, inputSchema={'type': 'object', 'properties': props, 'required': list(required)})


_N, _S, _B = {'type': 'number'}, {'type': 'string'}, {'type': 'boolean'}
_BOX = {'type': 'array', 'items': {'type': 'number'}, 'minItems': 4, 'maxItems': 4}

TOOLS = [
    _t('motion_study',
       'Watch a whole film, clip or page and get back what an editor would write down: every shot with its times, how it moves and how it hands over to the next, pace and rhythm, tempo and hits of the sound and '
       'how the changes sit on the beat, colours and loudness. Comes with labelled boards: the story (one or more moments of every shot), each change in seven pictures, and the sound (pitch over time, hits, level). The boards tell more than the numbers. Start here with any reference. '
       'A link is watched in a hidden browser at 1080p, nothing is saved but the notes; 30 s of film takes about 15-20 s, at most 180 s are read per call. `movement` is the average change of a pixel per 1/30 s (0-255): under .5 is calm, '
       '2 lively, over 10 a rush. The frame of most change marks a change, so the visual start lies a little earlier. Kinds of change are measured from the movement and can be wrong: trust the pictures. '
       'For the exact curve of one thing use motion_follow, for a closer look motion_look.',
       ['what'], what=dict(_S, description=WHAT), first=dict(_N, description='Start, s. Default 0.'), last=dict(_N, description='End, s.'),
       out=dict(_S, description='Folder for the boards and study.json (every number, also the movement of every frame). Default: motionk_studies/<name>.')),
    _t('motion_look',
       'See moments of anything that moves, sharp and as large as useful. One time gives the full picture; several give a labelled sheet; `crop` enlarges a detail from the full resolution. With two or more things in `what` their rows '
       'lie under each other at the same times, for a direct comparison. Give `times`, or `first`/`last` with `every` (seconds) or `count`. Use it to read small text, to see how something is built, to step frame by frame through a '
       'transition (every: 0.0333), and to judge your own work: a .js scene or .html page can be looked at directly without making a video first (a few seconds).',
       ['what'], what={'anyOf': [_S, {'type': 'array', 'items': _S}], 'description': WHAT + ' Or a list of them.'}, times={'type': 'array', 'items': _N, 'description': 'Moments in s.'},
       first=_N, last=_N, every=_N, count={'type': 'integer', 'description': 'How many moments. Default 12.'},
       crop=dict(_BOX, description='[x0, y0, x1, y1] in pixels of the source, or shares 0..1.'), columns={'type': 'integer'},
       width=dict(_N, description='Width of the whole sheet in px. Default and most 2000.'), out=dict(_S, description='Also save it here (.png).')),
    _t('motion_follow',
       'Measure exactly how something moves. Follows what is inside `box` at time `at` backwards and forwards, to a fraction of a pixel, also while it scales, turns, fades or smears, and returns each movement with start, length and easing '
       '(cubic-bezier or spring with stiffness and damping, ready to paste into CSS, GSAP or our engine) and how far that easing is off, plus the full path in a JSON file and a board with the outlines and curves. '
       'Without `box` everything that stands apart on an even ground at that moment is followed at once, which also shows staggers. Choose a moment when the thing is whole, sharp and alone, usually after it has arrived. '
       'It follows flat things seen as one piece; for things that bend, morph or turn in depth look at the frames instead. A few seconds for up to 4 s of film; at most 30 s.',
       ['what', 'at'], what=dict(_S, description=WHAT), at=dict(_N, description='The moment, s.'), box=dict(_BOX, description='[x0, y0, x1, y1] in pixels of the source, or shares 0..1. Leave out to follow everything.'),
       first=dict(_N, description='From, s. Default 2 s before.'), last=dict(_N, description='To, s. Default 2 s after.'), width=dict(_N, description='Working width, px. Default 960; more for small things.'),
       out=dict(_S, description='Path of the JSON file.')),
    _t('film_make',
       'Turn a scene you wrote into a finished video with sound: a .html page (CSS, GSAP, three.js, canvas, WebGL; any page at all) or a .js scene of our film engine. Read film_guide first if you have not. '
       '`draft` is quick (about as long as the film itself); without it full quality with motion blur (one to four times the length, most when much moves fast or with much glass). `first`/`last` make only a part, which is the fastest way to work on one scene. '
       '`sound_only` makes just the sound (seconds): put under the video that is at `out` already, or saved as .wav. '
       'Returns what came out, with a sheet of the film and a picture of the sound (pitch over time, hits, level, changes in the picture): still stretches, single-frame jumps, empty frames, text that is cut off, covered or runs into other text, loudness, octaves, sounds that drown, page errors. These are observations, not rules; keep what you meant to do.',
       ['scene', 'out'], scene=dict(_S, description='Path of the .js or .html file (or an address).'), out=dict(_S, description='Path of the .mp4.'), draft=_B, sound_only=_B, first=_N, last=_N,
       sound=dict(_S, description='Sound file to use. Default: <scene>.sound.py beside the scene, else the sounds and music listed in the scene.'),
       blur=dict(_N, description='Pages only: how long the shutter is open, 0-1 of a frame. Default .5.'), duration=dict(_N, description='Pages only, when the page does not say it: s.'),
       fps=dict(_N, description='Pages only.'), size={'type': 'array', 'items': {'type': 'integer'}, 'description': 'Pages only: [w, h].'}, scroll=dict(_N, description='Pages only: scroll this many px per second.')),
    _t('motion_compare',
       'Put two films next to each other, usually the reference and yours: pictures at the same share of their length, how much moves over time with the changes and hits, and a table of pace, shot lengths, movement, stillness, tempo, loudness and colour. '
       'Shows where yours is slower, emptier or calmer. Being different is not wrong; it is there so that you choose it. About 20 s for two films of half a minute.',
       ['reference', 'ours'], reference=dict(_S, description=WHAT), ours=dict(_S, description=WHAT), out=dict(_S, description='Save the board here (.png).')),
    _t('film_guide',
       'How to write a scene: both routes (any web page; our film engine with layers in 3D, glass, soap colours, own shaders), every call of the engine, sound and music, and what tends to go wrong. Read it once before the first film_make.',
       []),
]


# ---------------------------------------------------------------- open things stay open: a second look costs nothing
class Shelf:
    def __init__(self, keep=3):
        self.keep, self.items, self.lock = keep, {}, threading.RLock()

    @staticmethod
    def stamp(what):
        p = Path(str(what))
        if '://' in str(what) or not p.exists():
            return 0
        if p.suffix in ('.js', '.html', '.htm'):                       # a scene also changes with what lies beside it
            return max((f.stat().st_mtime for f in p.parent.iterdir() if f.suffix in ('.js', '.html', '.htm', '.css', '.png', '.jpg', '.svg', '.glsl', '.json')), default=0)
        return p.stat().st_mtime

    def get(self, what):
        from .source import Source
        with self.lock:
            key, now = str(what), self.stamp(what)
            if key in self.items:
                s, then = self.items.pop(key)
                if then == now:
                    self.items[key] = s, then
                    return s
                if hasattr(s, 'again'):                                    # the browser stays warm: a changed scene is there at once
                    try:
                        s.again()
                        self.items[key] = s, now
                        return s
                    except Exception:                                      # opened anew below, which also says what is wrong
                        pass
                s.close()
            while len(self.items) >= self.keep:
                self.items.pop(next(iter(self.items)))[0].close()
            s = Source(what)
            self.items[key] = s, now
            return s

    def close(self):
        with self.lock:
            for s, _ in self.items.values():
                try:
                    s.close()
                except Exception:
                    pass
            self.items.clear()


SHELF = Shelf()


def _real(what, resolve):
    s = str(what).strip()
    return s if re.match(r'https?://', s) else resolve(s)


def _errors(s):
    e = list(dict.fromkeys(getattr(s, 'errors', None) or []))[:4]
    return ('\nErrors in the page: ' + ' | '.join(e)) if e else ''


def _save(im, path, resolve):
    p = Path(resolve(path))
    p.parent.mkdir(parents=True, exist_ok=True)
    im.save(p)
    return f'\nSaved: {p}'


def _study(a, resolve):
    from . import study as st
    what = _real(a['what'], resolve)
    s = SHELF.get(what)
    text, pics, _ = st.run(s, Path(resolve(a.get('out') or 'motionk_studies/' + st.name(what))), float(a.get('first') or 0), a.get('last'))
    return {'_text': text + _errors(s) + f'\nBoards: {", ".join(pics)}', '_images': pics}


def _look(a, resolve):
    from .look import look, when
    W = a['what'] if isinstance(a['what'], list) else [a['what']]
    SHELF.keep = max(3, len(W))
    S = [SHELF.get(_real(w, resolve)) for w in W]
    T = when(a.get('times'), a.get('first'), a.get('last'), a.get('every'), a.get('count'), min(s.dur for s in S))
    im = look(S, T[:60], a.get('crop'), int(min(2000, a.get('width') or 2000)), a.get('columns'))
    text = '; '.join(f'{chr(65 + i) + " = " if len(S) > 1 else ""}{s.what}: {s.w}x{s.h}, {s.fps:g} fps, {s.dur:.2f} s' for i, s in enumerate(S)) + ''.join(_errors(s) for s in S)
    return {'_text': text + (_save(im, a['out'], resolve) if a.get('out') else ''), '_images': [im]}


def _follow(a, resolve):
    from .follow import follow
    from .study import name
    what = _real(a['what'], resolve)
    text, im, data = follow(SHELF.get(what), float(a['at']), a.get('box'), a.get('first'), a.get('last'), int(a.get('width') or 960))
    p = Path(resolve(a.get('out') or f'motionk_studies/{name(what)}/follow_{float(a["at"]):.2f}.json'))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data), encoding='utf-8')
    return {'_text': text + f'\nThe whole path (t, x, y, scale, turn, opacity, agreement): {p}', '_images': [im]}


def _make(a, resolve):
    from motiontrack.film.make import make, only_sound
    from .look import look, when
    from .source import Source
    out = resolve(a['out'])
    k = {n: a[m] for n, m in (('dur', 'duration'), ('fps', 'fps'), ('size', 'size'), ('scroll', 'scroll')) if a.get(m)}
    scene, song = _real(a['scene'], resolve), a.get('sound') and resolve(a['sound'])
    opened = scene if k else SHELF.get(scene)
    if a.get('sound_only'):
        text, stems, info = only_sound(opened, out, song)
        return {'_text': text, '_images': [_heard(stems, info)] if stems else []}
    text, facts = make(opened, out, bool(a.get('draft')), song, float(a.get('first') or 0), a.get('last'), a.get('blur'), **k)
    with Source(out) as s:
        im = look([s], when(count=20 if s.dur > 6 else 12, dur=s.dur), width=1800)
    return {'_text': text, '_images': [im] + ([_heard(facts['stems'], facts['info'], float(a.get('first') or 0), a.get('last'), facts['cuts'])] if facts['stems'] else [])}


def _heard(stems, info, first=0., last=None, changes=()):
    from .ears import SR, board
    x, z = int(first * SR), int((last or info['dur']) * SR)
    return board(stems['mix'][x:z], [c + first for c in changes], first, {k: v[x:z] for k, v in stems.items() if k != 'mix' and getattr(v, 'ndim', 0) == 2})


def _compare(a, resolve):
    from .compare import compare
    text, ims, _ = compare(*(SHELF.get(_real(a[k], resolve)) for k in ('reference', 'ours')))
    return {'_text': text + (_save(ims[0], a['out'], resolve) if a.get('out') else ''), '_images': ims}


def _guide(a, resolve):
    p = Path(__file__).parent.parent / 'film'
    return {'_text': (p / 'GUIDE.md').read_text(encoding='utf-8') + f'\nThe engine itself: {p}'}


HANDLERS = {'motion_study': _study, 'motion_look': _look, 'motion_follow': _follow, 'film_make': _make, 'motion_compare': _compare, 'film_guide': _guide}


def content(payload):
    """What a tool gives back as MCP content: every picture, then the words."""
    import base64
    import io
    from PIL import Image
    out = []
    for p in payload.get('_images', []):
        im = (Image.open(p) if isinstance(p, (str, Path)) else p).convert('RGB')
        for q in (90, 75):
            b = io.BytesIO()
            im.save(b, 'JPEG', quality=q, subsampling=0 if q == 90 else 2)
            if b.tell() < 3_500_000:
                break
        out.append({'type': 'image', 'data': base64.b64encode(b.getvalue()).decode(), 'mimeType': 'image/jpeg'})
    return out + [{'type': 'text', 'text': payload['_text']}]
