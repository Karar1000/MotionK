"""MotionK Studio: the shared session, what the page may send, the agent's tools, and the exported camera."""
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from motiontrack.camtrack import align_world, solve_camera, synth
from motiontrack.studio import camera, server, site, store, tools
from motiontrack.web import replica


@pytest.fixture
def shot(tmp_path, monkeypatch):
    monkeypatch.setenv('MOTIONK_WORKSPACE', str(tmp_path))
    (tmp_path / 'in').mkdir()
    for f in range(101, 109):
        cv2.imwrite(str(tmp_path / 'in' / f'a_{f}.png'), np.full((90, 160, 3), f, np.uint8))
    return store.Session.create(str(tmp_path / 'in'), 'My shot', first=102)


def test_session_reads_the_footage_and_never_reuses_a_folder(shot, tmp_path):
    assert shot.meta['frames'] == list(range(102, 109)) and (shot.meta['W'], shot.meta['H']) == (160, 90)
    assert shot.image(105)[0, 0, 0] == 105
    assert store.Session.create(str(tmp_path / 'in'), 'My shot').id == 'my-shot-2'
    for bad in ('../x', 'A', '', 'a/b'):
        with pytest.raises(ValueError):
            store.Session(bad)


def test_events_from_many_writers_keep_their_order(shot):
    ts = [threading.Thread(target=lambda: [shot.add('human', 'say', text='x') for _ in range(15)]) for _ in range(4)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert [e['id'] for e in shot.events()] == list(range(1, 61))


def test_steering_adds_up(shot):
    h = lambda **d: server.human_event(shot, d)
    a = h(type='ignore', frame=103, box=[90, 80, 10, 20])
    h(type='ignore', frame=104, box=[0, 0, 50, 50])
    h(type='unignore', target=a['id'])
    h(type='lens', mm='40')
    assert a['box'] == [10, 20, 90, 80]
    s = shot.steer()
    assert [b['frame'] for b in s['ignore']] == [104] and s['lens_mm'] == 40.0
    for bad in (dict(type='result'), dict(type='note', frame=1, xy=[1, 1], text='x'), dict(type='lens', mm=1),
                dict(type='ignore', frame=103, box=[1, 1, 2, 2]), dict(type='say', text=' '), dict(type='approve', take=9)):
        with pytest.raises((ValueError, KeyError)):
            h(**bad)


def test_wait_returns_when_the_person_answers(shot):
    q = tools.tell(dict(session=shot.id, text='Which one?', options=['A', 'B']))
    assert shot.question()['id'] == q['asked']
    t0 = time.time()
    threading.Timer(0.5, lambda: server.human_event(shot, dict(type='answer', to=q['asked'], option='B'))).start()
    got = tools.wait(dict(session=shot.id, seconds=20))
    assert time.time() - t0 < 5 and [e['option'] for e in got['new']] == ['B'] and shot.question() is None
    assert tools.wait(dict(session=shot.id, seconds=0))['new'] == []


def test_page_only_talks_to_itself(shot):
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{srv.server_address[1]}'

    def call(path, body=None, **head):
        r = urllib.request.Request(base + path, None if body is None else json.dumps(body).encode(), head)
        try:
            return urllib.request.urlopen(r, timeout=5).status
        except urllib.error.HTTPError as e:
            return e.code
    try:
        js, ev = {'Content-Type': 'application/json'}, f'/api/s/{shot.id}/event'
        assert call('/') == call(f'/api/s/{shot.id}') == call(f'/api/s/{shot.id}/frame/103') == 200
        assert call(ev, dict(type='say', text='hi'), **js) == 200
        assert call('/', Host='evil.example') == 403
        assert call(ev, dict(type='say', text='hi'), Origin='http://evil.example', **js) == 403
        assert call(ev, dict(type='say', text='hi'), **{'Content-Type': 'text/plain'}) == 403
        assert call('/api/s/nope') == 404
        assert call('/api/sites', dict(url='a.example'), Origin='http://evil.example', **js) == 403
        assert call('/api/sites', dict(url='nonsense'), **js) == 400
    finally:
        srv.shutdown(), srv.server_close()


def test_a_person_can_add_a_website(tmp_path, monkeypatch):
    monkeypatch.setenv('MOTIONK_WORKSPACE', str(tmp_path))
    for typed, url in (('example.com', 'https://example.com'), (' http://a.example/b?c=1 ', 'http://a.example/b?c=1'),
                       ('localhost:3000/x', 'http://localhost:3000/x'), ('Example.com:8080', 'https://Example.com:8080'),
                       ('192.168.1.20:3000', 'http://192.168.1.20:3000'), ('[::1]:5173', 'http://[::1]:5173'), ('app.localhost', 'http://app.localhost'),
                       ('https://10.0.0.5', 'https://10.0.0.5'), ('http://devbox', 'http://devbox'), ('8.8.8.8', 'https://8.8.8.8')):
        assert server.web_address(typed) == url
    ran = []
    monkeypatch.setattr(tools, '_job', lambda s, *a: ran.append((s.id, *a)))
    for bad in (dict(), dict(url='hello'), dict(url='file:///c:/x'), dict(url='javascript:alert(1)'), dict(url='two words.com'), dict(url='https://.'),
                dict(url='http://me:secret@a.example'), dict(url='a.example', seconds=99), dict(url='a.example', start=5.5), dict(url='a.example', scroll='x')):
        with pytest.raises(ValueError):
            server.add_site(bad)
    assert not ran and not (tmp_path / 'studio').exists()                  # a refused one leaves nothing behind
    got = server.add_site(dict(url='www.a.example', seconds=8, scroll=0, start=2))
    assert ran == [(got['session'], 'recreate', '--seconds=8.0', '--scroll=0', '--start=2.0')]
    assert store.Session(got['session']).meta['source']['url'] == 'https://www.a.example'


@pytest.fixture
def rebuilt(tmp_path, monkeypatch):
    """A website with one finished take, made by hand: a box that moves, and a panel our copy gets wrong in frame 6."""
    monkeypatch.setenv('MOTIONK_WORKSPACE', str(tmp_path / 'ws'))
    s = store.Session.create('https://a.example')
    for which in ('original', 'ours'):
        os.makedirs(os.path.join(s.dir, 'site', 'x', which, 'frames'))
        for f in range(10):
            img = np.full((900, 1440, 3), 20, np.uint8)
            img[100:200, 100 + 20 * f:200 + 20 * f] = 200
            if which == 'ours' and f == 6:
                img[450:750, 600:1200] = 60                                  # dark on dark, as on a real page
            for name in (f'{f}.jpg', f'frames/{f:06d}.png'):
                cv2.imwrite(os.path.join(s.dir, 'site', 'x', which, name), img)
    with open(os.path.join(s.dir, 'site', 'x', 'page.html'), 'w', encoding='utf-8') as f:
        f.write("<body>our copy<script>try{parent.document;fetch('/api/sessions').then(()=>document.title='reached',()=>document.title='kept out')}catch(e){}</script>")
    folder = os.path.join(s.dir, 'site', 'x')
    wrong = replica.wrong_places(os.path.join(folder, 'original'), os.path.join(folder, 'ours'), [[]] * 10)
    move = dict(id=1, p='transform', t0=0, t1=300, ease='none', what='x 0 → 180 px')
    group = lambda i, n: dict(ids=[i], names=[n], n=1, at=0, last=0, ms=300, ease='none', every=0, what='x 0 → 180 px')
    s.add_take(dict(kind='web', url='https://a.example', fps=30, frames=list(range(10)), W=1440, H=900, off=[0.0] * 10, off_median=0.0, off_worst=0.0, worst_frame=0,
                    checked=100, wrong=wrong, scroll=[0] * 10, asked_scroll=0, travelled=0, moves=[move, dict(move, id=2)], groups=[group(1, 'Box'), group(2, 'Other')],
                    names={'1': 'Box', '2': 'Other'}, boxes={'1': [[f, 100 + 20 * f, 100, 100, 100] for f in range(10)], '2': [[f, 900, 100, 100, 100] for f in range(10)]},
                    clean=2, canvas=[], uncopied=[], astray=[], folder='site/x'))
    return s


def test_a_wrong_panel_is_found_and_a_blurred_edge_is_not(rebuilt, tmp_path):
    take = rebuilt.take()
    assert [w[0] > 0 for w in take['wrong']] == [f == 6 for f in range(10)] and take['wrong'][6][1] == [[600, 450, 600, 300]]
    assert site.wrong(take) == (13.9, 6, 1) and any('13.9% of the page' in t for t in site.verdict(take)['check'])
    assert site.wrong(dict(take, wrong=None)) is None and 'wrong_percent' not in site.verdict(dict(take, wrong=None))      # a take from before
    for d, shift in (('a', 0.0), ('b', 0.4)):                                # the same words, a fraction of a pixel lower
        os.makedirs(tmp_path / d / 'frames')
        img = np.full((300, 600, 3), 255, np.uint8)
        cv2.putText(img, 'Some words', (20, 150), cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 0, 0), 3, cv2.LINE_AA)
        cv2.imwrite(str(tmp_path / d / 'frames' / '000000.png'), cv2.warpAffine(img, np.float32([[1, 0, 0], [0, 1, shift]]), (600, 300), borderValue=(255, 255, 255)))
    assert replica.compare(str(tmp_path / 'a'), str(tmp_path / 'b'), [[]])[0][0] > 0.5
    assert replica.wrong_places(str(tmp_path / 'a'), str(tmp_path / 'b'), [[]]) == [[0.0, []]]


def test_a_person_uses_the_page(rebuilt, monkeypatch):
    sync = pytest.importorskip('playwright.sync_api')
    s, ran = rebuilt, []
    monkeypatch.setattr(tools, '_job', lambda s, *a: ran.append(a) or dict(started=True))
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with sync.sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page(viewport=dict(width=1440, height=900))
            pg.goto(f'http://127.0.0.1:{srv.server_address[1]}/#{s.id}')
            pg.wait_for_function('take && imgs.every(m => m.complete)')
            at = lambda x, y: pg.evaluate("([x, y]) => { const r = view.getBoundingClientRect(); return [r.left + box.x + x * box.k, r.top + box.y + y * box.k] }", [x, y])
            lit = lambda: pg.locator('#moves .on').all_inner_texts()
            pg.locator('#moves button').nth(1).click()
            assert len(lit()) == 1 and lit()[0].startswith('Other')
            pg.evaluate('seek(0)')
            pg.mouse.click(*at(150, 150))
            assert len(lit()) == 1 and lit()[0].startswith('Box')            # the list follows the picture
            pg.keyboard.type('it is 2 slow')                                 # and the keyboard is in the note box
            assert pg.evaluate("[mode, playing, $('#pop input').value]") == ['both', False, 'it is 2 slow']
            pg.keyboard.press('Enter')
            pg.wait_for_function("events.some(e => e.type == 'note')")
            note = s.events()[-1]
            assert (note['text'], note['element'], note['take']) == ('it is 2 slow', 'Box', 1)
            pg.get_by_role('button', name='14% of the page, show it').click()
            assert pg.evaluate('i') == 6
            with pg.expect_download() as d:
                pg.get_by_role('link', name='Save our copy').click()
            assert d.value.suggested_filename == 'a-example-take-1.zip'
            assert sorted(zipfile.ZipFile(d.value.path()).namelist()) == ['index.html', 'motion.json']
            with pg.context.expect_page() as other:
                pg.get_by_role('link', name='Open our copy').click()
            other.value.wait_for_function("document.title == 'kept out'")    # a page from elsewhere cannot use Studio
            pg.get_by_role('button', name='Record again').click()
            assert pg.locator('#secs').input_value() == '6' and not pg.locator('#url').is_visible()
            pg.locator('#secs').fill('8')
            pg.get_by_role('button', name='Record it').click()
            pg.wait_for_function("!$('#new').open")
            assert ran == [('recreate', '--seconds=8.0', '--scroll=1500', '--start=1.6')]
            b.close()
    finally:
        srv.shutdown(), srv.server_close()


def test_a_job_that_dies_or_is_stopped_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv('MOTIONK_WORKSPACE', str(tmp_path))
    monkeypatch.setattr(tools, 'subprocess', SimpleNamespace(DEVNULL=subprocess.DEVNULL, STDOUT=subprocess.STDOUT, Popen=lambda cmd, **k: subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], **k)))
    s = store.Session.create('https://a.example')
    state = lambda: (bool(server.running(s)), server.ended(s, s.events()))
    tools.recreate_site(dict(session=s.id))
    assert server.running(s)
    server.stop(s)
    for _ in range(50):
        if not server.running(s):
            break
        time.sleep(0.1)
    assert state() == (False, False)                                       # stopped on purpose: nothing more to say
    got = tools.wait(dict(session=s.id, seconds=0))
    assert [e['type'] for e in got['new']] == ['stop'] and 'stopped' in got['next']
    with pytest.raises(ValueError):
        server.stop(s)
    tools.recreate_site(dict(session=s.id))
    os.kill(server.running(s)['pid'], signal.SIGTERM)                      # nobody meant this one
    for _ in range(50):
        if not server.running(s):
            break
        time.sleep(0.1)
    assert state() == (False, True)


def test_take_and_usd_give_back_the_same_picture(tmp_path):
    shot = synth.make_shot(move='dolly_pan')
    tr, F = shot['tracks'], shot['tracks'].shape[1]
    sol = align_world(solve_camera(tr, shot['W'], shot['H'], distortion=None, log=None), scene_depth=5.0)
    take = json.loads(json.dumps(camera.make_take(sol, tr, list(range(1001, 1001 + F)), 24.0)))
    assert len(take['points']) <= camera.SHOW
    assert take['follow_pct'] > 85 and not take['doubts']
    odd = dict(take, follow_pct=64, bend_pct=4.6, lens_mm=123.0)           # a real wrong answer that looked perfect
    assert len(camera.doubts(odd)) == 2 and camera.verdict(dict(take, doubts=camera.doubts(odd)))['check'][0].startswith('36%')
    i = F // 2
    seen = [p for p in take['points'] if i in p['at']]
    uv = np.array([p['uv'][2 * p['at'].index(i):][:2] for p in seen])
    X = np.array([p['X'] for p in seen])
    assert np.median(np.linalg.norm(camera.project(take, i, X) - uv, axis=1)) < 1.0

    text = open(camera.write_usd(take, str(tmp_path / 'c.usda')), encoding='utf-8').read()
    name, _, body = server.saved(SimpleNamespace(id='shot', web=False, take=lambda n: take), 3)            # what the page's button gives
    assert name == 'shot-take-3.usda' and body.decode().splitlines() == text.splitlines()
    row = next(l for l in text.splitlines() if l.strip().startswith(f'{1001 + i}:'))
    M = np.array(eval(row.split(':', 1)[1].strip().rstrip(',')))
    P = np.c_[X, np.ones(len(X))] @ np.linalg.inv(M)              # USD: row vectors, the camera looks down -Z
    f = float(text.split('focalLength = ')[1].split()[0]) / 0.36 * take['W']
    got = np.c_[take['cx'] + f * P[:, 0] / -P[:, 2], take['cy'] - f * P[:, 1] / -P[:, 2]]
    assert np.abs(got - camera.project(take, i, X)).max() < 0.01
