"""Motion as a live Fusion composition: what the file says is what was planned. Resolve itself is not needed here."""
import re

import numpy as np
import pytest

from motiontrack.export import resolve
from motiontrack.export.fusion import Comp, Expr, even, over, value
from motiontrack.spec.curves import cubic_bezier

OUT = (.16, 1, .3, 1)


def spline(text, name):
    """The keys of one spline as Fusion reads them: [(frame, value, LH, RH)]."""
    body = re.search(rf'\t\t{name} = BezierSpline \{{(.*?)\n\t\t\}}', text, re.S).group(1)
    out = []
    for t, row in re.findall(r'\[(-?[\d.]+)\] = \{ (.*?) \}(?:,\n|\n)', body):
        h = {k: tuple(float(q) for q in v.split(',')) for k, v in re.findall(r'(LH|RH) = \{ (.*?) \}', row + ' }')}
        out.append((float(t), float(row.split(',')[0]), h.get('LH'), h.get('RH')))
    return out


def fusion_value(keys, f):
    """How Fusion plays a spline: a bezier in (frame, value) between two keys."""
    if f <= keys[0][0]:
        return keys[0][1]
    for (t0, a, _, r), (t1, b, l, _) in zip(keys, keys[1:]):
        if f <= t1:
            u = np.linspace(0, 1, 4001)
            p = [(1 - u) ** 3 * p0 + 3 * (1 - u) ** 2 * u * p1 + 3 * (1 - u) * u * u * p2 + u ** 3 * p3
                 for p0, p1, p2, p3 in ((t0, r[0], l[0], t1), (a, r[1], l[1], b))]
            return float(np.interp(f, *p))
    return keys[-1][1]


def test_keys_are_the_same_curve_in_fusion():
    c = Comp(1920, 1080, 60, 120)
    ch = [(.2, 100, OUT), (.9, 700, 'hold'), (1.2, 700, (.7, 0, .84, 0)), (1.6, 50)]
    c.box('A', 10, 10, 5, '#ff0000', x=ch)
    k = spline(c.text_file(), 'A_MKX')
    for t in np.linspace(0, 1.9, 60):
        assert fusion_value(k, t * 60) == pytest.approx(value(ch, t), abs=.4)
    assert value(ch, .55) == pytest.approx(100 + 600 * float(cubic_bezier(OUT, .5)))
    assert value(ch, 1.1) == 700                          # it moved in smoothly and then held; it once held first and then jumped


def test_a_hold_to_another_value_steps_at_the_key():
    ch = [(0, 1, 'hold'), (1, 5)]
    assert value(ch, .99) == 1 and value(ch, 1) == 5
    c = Comp(100, 100, 10, 20)
    c.box('A', 1, 1, 0, '#000', x=ch)
    k = spline(c.text_file(), 'A_MKX')
    assert fusion_value(k, 9.9) == pytest.approx(1) and fusion_value(k, 10) == pytest.approx(5)


def test_a_see_through_colour_is_multiplied_by_its_alpha():
    assert over('#ff800080') == pytest.approx((.50196, .25196, 0, .50196), abs=1e-4)
    c = Comp(100, 100, 10, 20)
    c.box('A', 1, 1, 0, '#ffffff', shadow=[('#80402040', 4, 8, 0)])
    red = float(re.search(r'A_shade0 = Background \{.*?TopLeftRed = Input \{ Value = ([\d.]+)', c.text_file(), re.S).group(1))
    assert red == pytest.approx(128 / 255 * 64 / 255, abs=1e-5)


def test_a_rider_is_on_the_tip_of_its_line():
    c = Comp(1920, 1080, 60, 120)
    x = np.linspace(300, 1500, 40)
    y = 600 - 400 * np.sin(x / 150)                       # steep and flat parts
    c.trail('Path', list(zip(x, y)), 10, '#000', along=[(0, 0, 'linear'), (1, 1)], s=.5, pivot=(900, 600), x=40)
    c.box('Ball', 20, 20, 10, '#f00', x=(p := c.rider('Ball', 'Path'))[0], y=p[1])
    pts = np.array(even(list(zip(x, y))))
    step = np.hypot(*np.diff(pts, axis=0).T)
    assert step.std() < .06 * step.mean()                 # half of the length is half of the way
    a = c.tip('Ball', .5)
    m = pts[len(pts) // 2 - 1:len(pts) // 2 + 1].mean(0)
    assert a == pytest.approx((900 + (m[0] - 900) * .5 + 40, 600 + (m[1] - 600) * .5), abs=1)
    # Fusion measures a path in parts of the frame: both axes must be divided by the same number
    body = re.search(r'Ball_Path = PolyPath \{(.*?)\n\t\t\}', c.text_file(), re.S).group(1)
    X, Y = (np.array([float(v) for v in re.findall(rf'{k} = (-?[\d.]+)', body)]) for k in 'XY')
    s = np.hypot(np.diff(X), np.diff(Y)) * 1920
    assert s == pytest.approx(step, abs=.01)


def test_the_main_thing_must_stay_in_the_picture():
    c = Comp(1920, 1080, 60, 120)
    c.box('Ball', 100, 100, 50, '#f00', x=[(0, 960, 'linear'), (1, 2400), (1.9, 960)], y=540)
    (a, b, px), = c.outside('Ball')
    assert .5 < a < .75 and 1.2 < b < 1.5 and px > 400
    c.camera(x=[(0, 960, 'linear'), (1, 2400), (1.9, 960)])
    assert c.outside('Ball') == []


def test_layers_cannot_share_a_name():
    c = Comp(100, 100, 10, 20)
    c.box('A', 1, 1, 0, '#000')
    with pytest.raises(ValueError):
        c.box('A', 1, 1, 0, '#000')


def film(path, pos, fps=30):
    import cv2
    v = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), fps, (480, 270))
    if not v.isOpened():
        pytest.skip('this OpenCV cannot write MJPG')
    for p in pos:
        f = np.full((270, 480, 3), 245, np.uint8)
        if p is not None:
            cv2.circle(f, (int(p * 16), 135 * 16), 26 * 16, (40, 40, 220), -1, cv2.LINE_AA, 4)
        v.write(f)
    v.release()
    return str(path)


def test_the_viewer_check_finds_a_snap_stillness_and_an_empty_screen(tmp_path):
    smooth = [60 + 3 * n for n in range(90)]
    assert resolve.plays(film(tmp_path / 'ok.avi', smooth)) == []
    snap = smooth[:45] + [p + 60 for p in smooth[45:]]
    assert [q[0] for q in resolve.plays(film(tmp_path / 'snap.avi', snap))] == ['snap']
    assert resolve.plays(film(tmp_path / 'snap2.avi', snap), allow=(1.5,)) == []
    still = smooth[:40] + [smooth[40]] * 12 + smooth[40:80]
    assert 'still' in [q[0] for q in resolve.plays(film(tmp_path / 'still.avi', still))]
    gone = smooth[:40] + [None] * 10 + smooth[50:]
    assert 'empty' in [q[0] for q in resolve.plays(film(tmp_path / 'gone.avi', gone))]


def test_a_live_number_is_an_expression():
    c = Comp(100, 100, 10, 20)
    c.box('A', 1, 1, 0, '#000', x=[(0, 0, 'linear'), (1, 9)])
    c.text('N', Expr('Text(string.format("%.1f", A.MKX))'), 'Geist', 'Medium', 20, '#000')
    assert r'Expression = "Text(string.format(\"%.1f\", A.MKX))"' in c.text_file()
