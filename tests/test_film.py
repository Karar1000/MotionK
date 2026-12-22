"""The film engine: every test is a fault that was seen once."""
import shutil

import numpy as np
import pytest

from motiontrack.film import check, sound

GLASS = """'use strict'; window.FILM={w:640,h:360,fps:60,dur:2,lens:900,vignette:0,grain:0,async load(){},draw(t,S){
 S.bg('#ffffff'); for(let i=-8;i<=8;i++) S.box({x:320+i*40,y:180,w:20,h:360,r:0,fill:'#000000'});
 if(t>=1) S.glass({shape:'knot',p:[2,3,.24,.13],q:[1,0,.62,0],rx:-25,ry:30,x:320,y:180,z:40,s:150,day:1,t:1.3,id:'knot'}); }};"""


@pytest.fixture(scope='module')
def film(tmp_path_factory):
    pytest.importorskip('playwright')
    from motiontrack.film.render import Film
    p = tmp_path_factory.mktemp('film') / 'glass.js'
    p.write_text(GLASS, encoding='utf-8')
    try:
        f = Film(str(p))
    except Exception as e:                                  # no browser or no graphics card on this machine
        pytest.skip(str(e).splitlines()[0])
    yield f
    f.close()


def test_glass_is_see_through_and_coloured(film):
    bare, seen = (film.pictures([f], 24)[0][..., :3].astype(float) for f in (10, 70))
    assert not film.errors
    on = np.abs(seen - bare).max(2) > 12                                    # where the glass is (a solid ball would magnify one stripe; a ribbon shows them)
    a, b = bare[on], seen[on]
    assert .05 < on.mean() < .5                                            # something is there
    assert b.mean(1).std() > .5 * a.mean(1).std()                          # and the stripes still show through it
    assert np.abs(bare.max(2) - bare.min(2)).max() < 6                      # nothing but the glass has colour
    assert (b.max(1) - b.min(1)).mean() > 3
    assert np.abs(seen - bare)[:, :120].mean() < 1.5                        # it changes nothing beside itself


def test_same_time_gives_the_same_picture(film):
    a, b = (film.pictures([70], 12)[0].astype(int) for _ in range(2))
    assert np.abs(a - b).max() <= 1


def test_a_card_over_the_edge_is_found():
    still = lambda x0, x1: [[i / 60, x0, 300, x1, 600, 1] for i in range(90)]
    assert not check.outside({'card': still(300, 900)}, ['card'])
    assert check.outside({'card': still(1500, 1960)}, ['card'])


def test_sound_is_loud_enough_and_never_clips():
    r = sound.make(8, 120, [[2, 'click'], [4, 'whoosh']], {'key': 62, 'home': 0, 'chords': [[59, 62, 66, 69]], 'parts': [[0, 'groove']]})
    m = np.asarray(r['mix'])
    assert m.shape[1] == 2 and abs(len(m) / 48000 - 8) < .02
    assert .3 < np.abs(m).max() <= 1
    assert np.asarray(r['effects'])[:48000].__abs__().max() < .02           # quiet before the first effect
