"""Recreating a website: the fit, the honest comparison, and what Studio makes of it. The page here is ours."""
import json
import os
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import pytest

from motiontrack.studio import server, site, store, tools
from motiontrack.web import recorder, replica

PAGE = '''<!doctype html><html><head><style>
body{margin:0;height:2400px;background:#fff;font:20px sans-serif}
#a{position:absolute;left:100px;top:80px;width:120px;height:60px;background:#c33}
.i{position:absolute;top:200px;width:60px;height:60px;background:#33c;opacity:0;transition:opacity .4s ease}
#fold{position:absolute;top:320px;left:100px;width:300px;display:grid;grid-template-rows:0fr;background:#3a3}
#fold>div{overflow:hidden}
#v{position:absolute;top:500px;left:100px;height:40px;background:#000;width:calc(100px + var(--w)*200px)}
</style></head><body><div id=a>box</div><div class=i style="left:100px"></div><div class=i style="left:200px"></div>
<div class=i style="left:300px"></div><div id=fold><div><div style="height:120px">fold</div></div></div>
<div id=v style="--w:0"></div><div id=gone style="position:fixed;inset:0;background:#222"></div><script>
const t0=performance.now(), out=p=>1-(1-p)**4, run=t=>{const s=(t-t0)/1000, k=a=>Math.min(1,Math.max(0,(s-a)/.8));
a.style.transform=`translate(${200*out(k(.2))}px,0px)`; fold.style.gridTemplateRows=out(k(.3))+'fr'; v.style.setProperty('--w',out(k(.4)));
document.querySelectorAll('.i').forEach((e,n)=>{if(s>.2+.1*n)e.style.opacity=1}); const g=document.getElementById('gone'); if(s>.15&&g)g.remove(); requestAnimationFrame(run)};
requestAnimationFrame(run)</script></body></html>'''


def test_named_easings_are_recovered():
    dt = 1000 / 30
    for ease in ('power3.out', 'expo.out', 'ease', 'power2.inOut'):
        t = np.arange(60) * dt
        v = 300 * replica.EASES[ease](np.clip((t - 210) / 900, 0, 1))
        c = replica.fit_channel('transform', [f'matrix(1, 0, 0, 1, {x:.4f}, 0)' for x in v], dt)
        assert c['kind'] == 'eased' and len(c['s']) == 1, ease
        t0, t1, a, b, e = c['s'][0]
        assert abs(t0 - 210) < 12 and abs(t1 - 1110) < 25 and abs(b[4] - 300) < .2, (ease, t0, t1)
        f = replica.EASES[e] if isinstance(e, str) else partial(replica.bezier, e)
        assert np.abs(300 * f(np.clip((t - t0) / (t1 - t0), 0, 1)) - v).max() < .2, (ease, e)


def test_a_change_reads_like_a_person_would_say_it():
    one = 'matrix(' + ', '.join(['\0'] * 6) + ')'
    assert site.change('transform', one, [1, 0, 0, 1, 0, 20], [1, 0, 0, 1, 0, -1e-9]) == 'y 20 → 0 px'
    assert site.change('transform', one, [.8, 0, 0, .8, 0, 0], [1, 0, 0, 1, 0, 0]) == 'scale 0.8 → 1'
    assert site.change('opacity', '\0', [0], [1]) == 'opacity 0 → 1'
    mv = [dict(id=n, p='opacity', t0=100 * n, t1=100 * n + 400, ease='ease', what='opacity 0 → 1') for n in range(4)]
    g = site.groups(mv, [['div', 'card', '', -1]] * 4, 33.3)
    assert len(g) == 1 and g[0]['n'] == 4 and g[0]['every'] == 100


def test_a_finished_job_is_not_mistaken_for_another_program():
    assert server.alive(os.getpid()) and server.alive(os.getpid(), time.time())
    if os.name == 'nt':
        assert not server.alive(os.getpid(), time.time() - 1e6)     # that number belonged to something older


def test_a_page_that_freezes_the_browser_is_given_up(tmp_path, monkeypatch):
    monkeypatch.setattr(recorder, 'STUCK_S', 2)
    (tmp_path / 'p.html').write_text('<body>hi<script>requestAnimationFrame(function f(t){ if (performance.now() > 300) for(;;); requestAnimationFrame(f) })</script>')
    began = time.time()
    with pytest.raises(RuntimeError, match=r'stopped answering at frame \d+ of 30'):
        recorder.record_page((tmp_path / 'p.html').as_uri(), str(tmp_path / 'out'), fps=30, frame_count=30, viewport=(400, 300), collect_hints=False)
    assert time.time() - began < 40


def test_a_site_is_rebuilt_without_its_scripts_and_matches(tmp_path, monkeypatch):
    pytest.importorskip('playwright')
    monkeypatch.setenv('MOTIONK_WORKSPACE', str(tmp_path / 'ws'))
    (tmp_path / 'www').mkdir()
    (tmp_path / 'www' / 'index.html').write_text(PAGE, encoding='utf-8')
    quiet = type('Q', (SimpleHTTPRequestHandler,), dict(log_message=lambda *a: None))
    srv = ThreadingHTTPServer(('127.0.0.1', 0), partial(quiet, directory=str(tmp_path / 'www')))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        s = store.Session.create(f'http://127.0.0.1:{srv.server_address[1]}/', 'Test page')
        s.meta['W'], s.meta['H'] = 800, 600
        take = site.run(s, seconds=2, scroll=300, start=1.0)
    finally:
        srv.shutdown()
    assert s.web and s.id == 'test-page' and take['off_worst'] < 0.2, take['off']
    page = open(os.path.join(s.dir, take['folder'], 'page.html'), encoding='utf-8').read()
    assert page.count('<script') == 1 and 'requestAnimationFrame(run)' not in page
    assert take['checked'] == 100 and max(take['scroll']) > 200
    what = ' '.join(m['what'] for m in take['moves'])
    assert 'x 0 → 200 px' in what and 'fr' in what and '--w' in what
    fade = [g for g in take['groups'] if g['what'] == 'opacity 0 → 1']
    assert fade and fade[0]['n'] == 3 and 90 <= fade[0]['every'] <= 110 and abs(fade[0]['ms'] - 400) < 25
    # what the person and the agent do with it
    el = take['moves'][0]['id']
    note = server.human_event(s, dict(type='note', frame=3, xy=[5, 5], text='too slow', el=el, take=1))
    assert note['element'] == take['names'][el]
    got = tools.wait(dict(session=s.id, seconds=1))
    assert [e['type'] for e in got['new']] == ['result', 'note']
    seen = tools.look(dict(session=s.id, frame=10))
    assert seen['_jpeg'] and seen['moving']
    server.human_event(s, dict(type='approve', take=1))
    assert 'export_site' in tools.wait(dict(session=s.id, seconds=1))['next']
    out = tools.export_site(dict(session=s.id, path=str(tmp_path / 'out')), lambda p: p)
    assert out['approved'] and json.load(open(tmp_path / 'out' / 'motion.json', encoding='utf-8'))['moves']
    with pytest.raises(FileExistsError):
        tools.export_site(dict(session=s.id, path=str(tmp_path / 'out')), lambda p: p)
    with pytest.raises(ValueError):
        tools.track_camera(dict(session=s.id))


@pytest.mark.parametrize('spelling', ['http://127.0.0.1:{}', 'http://127.0.0.1:{}/', 'HTTP://LocalHost:{}', 'http://127.0.0.1:{}/#top'])
def test_our_copy_is_shown_however_the_address_is_written(tmp_path, spelling):
    """https://example.com and https://example.com/ are one page. With the first, the original used to be compared with itself."""
    pytest.importorskip('playwright')
    from motiontrack.web.recorder import record_page, replay_bundle
    (tmp_path / 'www').mkdir()
    (tmp_path / 'www' / 'index.html').write_text('<body>the original</body>', encoding='utf-8')
    quiet = type('Q', (SimpleHTTPRequestHandler,), dict(log_message=lambda *a: None))
    srv = ThreadingHTTPServer(('127.0.0.1', 0), partial(quiet, directory=str(tmp_path / 'www')))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        record_page(spelling.format(srv.server_address[1]), str(tmp_path / 'a'), fps=30, frame_count=2, viewport=(300, 200), collect_hints=False, watch=True)
    finally:
        srv.shutdown()
    (tmp_path / 'ours.html').write_text('<body>our copy</body>', encoding='utf-8')
    replay_bundle(str(tmp_path / 'a'), str(tmp_path / 'b'), override=dict(kind='document', path=str(tmp_path / 'ours.html')), collect_hints=False, watch=True, inputs=[])
    assert 'our copy' in (tmp_path / 'b' / 'still.html').read_text(encoding='utf-8')


def test_no_score_when_almost_nothing_was_compared():
    take = dict(checked=3.0, off_median=0.0, off_worst=0.0, worst_frame=0, astray=[], travelled=900, asked_scroll=900, names={}, groups=[], moves=[], clean=0)
    v = site.verdict(take)
    assert v['off_percent'] is None and v['worst_percent'] is None and 'no score' in v['check'][0]
    v = site.verdict(dict(take, checked=80.0, off_median=.4))
    assert v['off_percent'] == .4 and not any('no score' in c for c in v['check'])
    v = site.verdict(dict(take, checked=80.0, uncopied=['more data than we keep (it fills up to 90% of the picture)']))
    assert 'missing in our copy' in v['check'][0] and '90%' in v['check'][0]                  # before anything else


def test_nothing_is_nothing_in_any_unit():
    from motiontrack.web.replica import _one_zero, fit_channel
    assert _one_zero(['50%', '20%', '0px']) == ['50%', '20%', '0%'] and _one_zero(['1px', '2%', '0px']) == ['1px', '2%', '0px']
    c = fit_channel('border-top-left-radius', [f'{50 - 5 * k}%' for k in range(10)] + ['0px'] * 5, 1 / 30)
    assert c['kind'] != 'steps' and len(c['s']) == 1, c


def test_a_move_at_constant_speed_stops_where_it_stops():
    """300 to 700 ms at 30 fps starts and ends exactly on a frame: the samples alone also fit a longer, cut off move."""
    t = np.arange(60) * 1000 / 30
    for start, ms in ((300, 400), (310, 400), (100, 200)):
        v = np.clip((t - start) / ms, 0, 1) * 100
        s = replica.fit_channel('--x', [f'{x:.4f}' for x in v], 1000 / 30)['s']
        assert len(s) == 1 and abs(s[0][0] - start) < 2 and abs(s[0][1] - start - ms) < 2 and s[0][3] == [100.0], s
    s = replica.fit_channel('--x', [f'{x:.4f}' for x in t[:12] / 10], 1000 / 30)['s']       # still running when the recording ends
    assert len(s) == 1 and s[0][3][0] >= t[11] / 10 - 1e-3
