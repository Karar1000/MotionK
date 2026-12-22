"""What a page does under the mouse. The page here is ours, so every number that should come out is known."""
import pytest

from motiontrack.web import hover

PAGE = '''<!doctype html><html><head><style>
body{margin:0;height:900px;background:#fff;font:20px/24px sans-serif;color:#111}
nav{position:absolute;left:300px;top:20px}nav a,.b{color:inherit;text-decoration:none}
.m{display:inline-block;overflow:hidden;height:24px}.w{display:inline-block;height:24px;position:relative;transition:transform .6s cubic-bezier(0,0,.58,1)}
.w i{font-style:normal;position:absolute;left:0;top:100%}nav a:hover .w,.b:hover .w{transform:translateY(-100%)}
.b{position:absolute;left:300px;top:200px;width:200px;height:60px;border-radius:30px;overflow:hidden;background:#111;color:#fff;transition:scale .5s linear}.b:hover{scale:1.1 1}
.f{position:absolute;inset:0;background:#e42;border-radius:50% 50% 0 0;transform:translateY(100%);transition:transform .4s linear,border-radius .7s linear}.b:hover .f{transform:none;border-radius:0}.b .m{position:relative;margin:18px 60px}
#dot{position:fixed;left:0;top:0;width:40px;height:40px;margin:-20px;pointer-events:none;mix-blend-mode:difference}
#dot s{display:block}#dot b{display:block;width:40px;height:40px;border-radius:50%;background:#fff;transform:scale(.25);transition:transform .2s linear}#dot.over b{transform:scale(1)}
#loop{position:absolute;left:20px;top:500px;width:40px;height:40px;background:#33c;animation:l 1.7s linear infinite}@keyframes l{to{transform:translateX(300px)}}
</style></head><body><nav><a href="#"><span class=m><span class=w>Work<i>Work</i></span></span></a></nav>
<a class=b href="#"><span class=f></span><span class=m><span class=w>Start<i>Start</i></span></span></a><div id=loop></div><div id=dot><s><b></b></s></div><script>
const dot=document.getElementById('dot');let first=true,goal=[0,0];
const pull=()=>{const m=new DOMMatrix(getComputedStyle(dot).transform),x=goal[0]-m.e,y=goal[1]-m.f,s=Math.min(Math.hypot(x,y)*.002,.2);dot.firstChild.style.transform=`rotate(${Math.atan2(y,x)}rad) scale(${1+s}, ${1-s})`;requestAnimationFrame(pull)};pull();
addEventListener('mousemove',e=>{const to=`translate(${e.clientX}px, ${e.clientY}px)`;goal=[e.clientX,e.clientY];if(first){dot.style.transform=to;first=false;return}
dot.animate([{transform:getComputedStyle(dot).transform},{transform:to}],{duration:400,easing:'linear',fill:'forwards'})});
addEventListener('mouseover',e=>dot.classList.toggle('over',!!e.target.closest('a')))</script></body></html>'''


@pytest.fixture(scope='module')
def rules(tmp_path_factory):
    pytest.importorskip('playwright')
    from motiontrack.web.recorder import record_page
    d = tmp_path_factory.mktemp('hover')
    (d / 'page.html').write_text(PAGE, encoding='utf-8')
    record_page((d / 'page.html').as_uri(), str(d / 'first'), fps=30, frame_count=10, viewport=(900, 700), collect_hints=False, watch=True, inputs=[])
    a, b = hover.record(str(d / 'first'), str(d), below=700, page=str(d / 'page.html'), size=(900, 700), say=lambda *_: None)
    return hover.hover_rules(a, b, (900, 700)), hover.find_hover(a, b)[2]


def near(got, seconds, ease=None):
    assert abs(got['seconds'] - seconds) <= .04 and (ease is None or got['ease'] == ease), got


def test_what_links_and_buttons_do(rules):
    link, button = rules[0]['link'], rules[0]['button']
    assert link['label']['in']['shift'] == -100 and link['label']['out']['shift'] == 100 and 'fill' not in link
    near(link['label']['in'], .6, 'ease-out')
    assert abs(button['fill']['in']['y'] - 1) < .02 and button['fill']['in']['x'] == 0
    near(button['fill']['in'], .4, 'none')
    near(button['fill']['in']['edge'], .7, 'none')                     # the round edge has a clock of its own, and ends in 0px where it began in %
    near(button['fill']['out']['edge'], .7, 'none')
    assert button['self']['in']['scale'] == [1.1, 1.0] and button['self']['out']['scale'] == [1.1, 1.0]
    near(button['self']['in'], .5, 'none')


def test_the_dot_that_follows_the_mouse(rules):
    dot = rules[0]['cursor']
    near(dot, .4, 'none')
    assert dot['size'] == [10, 40] and dot['invert']
    near(dot['over'], .2)
    assert abs(dot['stretch']['per_px'] - .002) < 1e-4 and abs(dot['stretch']['most'] - .2) < .005


def test_a_loop_does_not_belong_to_the_mouse(rules):
    assert not any(m['id'] >= 0 and m['p'] == 'transform' and m['kin'] == 'elsewhere' and abs(float(m['b'][-3]) - 0) < 1e-6 and float(m['b'][-4]) > 1 for m in rules[1])


def test_rows_for_a_new_page(rules):
    rows = hover.hover_rows(rules[0], dict(links=['nav a'], buttons=['.go'], pictures=['img']))
    assert [r['name'] for r in rows] == ['links', 'buttons', 'cursor'] and rows[1]['what'] == '.go' and rows[2]['on'] == 'pointer'
