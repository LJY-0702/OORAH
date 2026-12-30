"""THROW-AWAY prototype (#159): checks.   python -B test_prototype.py
The stop-and-go-on test needs a prepared set (pictures.py) in LIVE_PICTURES; without it, it is skipped (no pytest needed).
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
import numpy as np  # noqa: E402
import tempfile  # noqa: E402

import engine  # noqa: E402
import onboard  # noqa: E402
import pictures  # noqa: E402


def test_track_needs_one_object_in_more_than_half_of_all_samples():
    # 7 of 10 samples are near SOME object, 4 of them near object 3: the version before counted this as object 3
    assert engine.majority(np.array([3]*4 + [5]*3), 10, 130) == 130
    assert engine.majority(np.array([3]*6 + [5]), 10, 130) == 3


def test_state_is_swapped_in_and_the_one_before_is_used_if_it_is_broken(tmp_path):
    path = tmp_path/'kept.pkl'
    for until in (10, 20):
        engine.write_state(path, dict(until=until, catalogue=EMPTY))
    assert engine.load_state(path)['until'] == 20
    path.write_bytes(b'')
    assert engine.load_state(path)['until'] == 10
    path.unlink()
    assert engine.state_exists(path) and engine.load_state(path)['until'] == 10


class Empty:
    who = ()


EMPTY = Empty()


def test_pictures_are_stored_without_loss():
    image = np.random.default_rng(1).integers(0, 65535, (8, 12), np.uint16)
    assert np.array_equal(pictures.unpack(pictures.pack(image), image.shape), image)


def test_choice_of_satellites_is_by_passes_of_the_same_objects():
    # objects 0 and 1 are seen by cameras 1 and 2 in 3 passes together; camera 0 sees something else once
    rows = [[t, c, o] for o in (0, 1) for c, start in ((1, 0), (2, 100), (1, 200)) for t in range(start, start + 6)]
    rows += [[t, 0, 2] for t in range(6)]
    assert pictures.choose(np.array(rows), 2, 1000) == [1, 2]
    assert pictures.choose(np.array(rows), 3, 1000) == [1, 2, 0]


def test_old_spots_are_dropped_without_cutting_a_track():
    assert onboard.keep_from(1000, []) == 940
    assert onboard.keep_from(1000, [(800, 990), (700, 810), (100, 200)]) == 700
    assert onboard.keep_from(1000, [(100, 200)]) == 940


def test_a_wrong_join_made_after_a_new_orbit_is_shown_by_header_and_end_screen(tmp_path):
    from types import SimpleNamespace
    C = engine.Live(None, 24.); C.who = np.array([5, 5, 5, 7]); C.passes = [SimpleNamespace(t=0.)]*4; C.pool = [0, 1, 2, 3]

    def joins_the_first_orbit(self, i):                   # the filter itself is rolling-catalogue's; here it accepts pass 3 into orbit 0
        self.members[0].append(i); return True
    real, radius = engine.Catalogue.add, engine.radius95; engine.Catalogue.add, engine.radius95 = joins_the_first_orbit, lambda P: np.ones(len(P))
    try:
        rows = C.accept([([0, 1, 2], np.array([7e6, 0, 0, 0, 7500., 0]), np.eye(6))], 0., 0.)
    finally:
        engine.Catalogue.add, engine.radius95 = real, radius
    end = engine.Engine.totals(SimpleNamespace(C=C, sky={}, false_tracks=0, born_live=len(rows)))
    assert C.counts() == dict(updates=1, wrong=1)                                  # header: table.log
    assert (end['live_updates'], end['live_wrong'], end['live_new']) == (1, 1, 1)      # end screen; the three passes of the new orbit are no updates


def test_the_step_row_of_the_page_skips_a_late_join_but_not_a_wrong_one():
    node = shutil.which('node')
    if not node:
        print('  (no node: page check skipped)'); return
    page = (Path(__file__).resolve().parent/'page.html').read_text(encoding='utf-8'); function = next(x for x in page.splitlines() if x.startswith('function rowSteps('))
    script = function + """
const born={step:{result:"born"}}, late={step:{result:"update",late:true}}, wrong={step:{result:"update",late:true,wrong:true}}, seen={step:{result:"update"}};
console.log(JSON.stringify([rowSteps([born,late],[]).map(x=>x.step.result), rowSteps([seen],[]).length, rowSteps([late],[]).length, rowSteps([born,wrong],[wrong]).length]))"""
    assert json.loads(subprocess.run([node, '-e', script], capture_output=True, text=True, check=True).stdout) == [['born'], 1, 0, 2]


def test_what_was_possible_counts_only_the_time_the_catalogue_had_data_from():
    from types import SimpleNamespace
    # object 0: a pass at 0 s, 9000 s and 15000 s; the pictures start at 9000 s, so from nothing only two of them could be used
    sight = np.array([[t, 0, 0] for a in (0, 9000, 15000) for t in range(a, a + 6)])
    C = SimpleNamespace(t=20000., X=[], members=[], born=[], who=np.empty(0, int), log={}, counts=dict)
    E = dict(sight=sight, C=C, satellites=[None], passes_said=[], false_tracks=0, images=0, sky={}, busy=0., first=9000,
             w=SimpleNamespace(N=1, meta={}, satellites=[0]), truth_at=lambda t: None, summary=dict)
    score = lambda history: engine.Engine.score(SimpleNamespace(history=history, **E))
    for history, possible in (([], 2), ([[9000, 12000, 'images']], 2), ([[0, 9000, 'ideal']], 3)):
        s = score(history)
        assert (s['objects'][0]['passes_possible'], s['three_possible']) == (possible, int(possible >= 3))


def test_rendering_goes_on_after_a_stop_and_takes_over_a_shorter_set(tmp_path):
    class Fake:
        made = []; stop_at = None

        def __init__(self, job, k):
            pass

        def record(self, frame):
            if frame == Fake.stop_at:
                raise KeyboardInterrupt
            Fake.made.append(frame); return dict(frame=frame)
    real = pictures.Renderer, pictures.NOTE_EVERY; pictures.Renderer, pictures.NOTE_EVERY = Fake, 4
    try:
        def job(out, seconds):
            out.mkdir(exist_ok=True)
            return dict(out=str(out), satellites=[7], windows=[[[0, seconds]]], every=10, settings=dict(hand_over_px=[1]))
        whole = tmp_path/'whole'; pictures.render_one(job(whole, 30), 0); want = (whole/'sat-07.pic').read_bytes()
        stopped = job(tmp_path/'stopped', 30); Fake.made.clear(); Fake.stop_at = 150
        try:
            pictures.render_one(stopped, 0)
        except KeyboardInterrupt:
            pass
        noted = len(Fake.made)//4*4; Fake.made.clear(); Fake.stop_at = None
        assert noted and pictures.render_one(stopped, 0)[1] == len(Fake.made) == len(pictures.frames_of([[0, 30]], 10)) - noted
        assert (tmp_path/'stopped/sat-07.pic').read_bytes() == want
        short = tmp_path/'short'; pictures.render_one(job(short, 10), 0); Fake.made.clear()
        meta = dict(complete=True, satellites=[7], t0=0, t1=10, every=10, scenario={}); (short/'meta.json').write_text(json.dumps(meta))
        longer = job(tmp_path/'longer', 30)
        assert pictures.take_over(short, tmp_path/'longer', [8], 0, 30, 10, {}) == 0
        assert pictures.take_over(short, tmp_path/'longer', [7], 0, 30, 10, {}) == 1
        pictures.render_one(longer, 0); assert min(Fake.made) == 100 and (tmp_path/'longer/sat-07.pic').read_bytes() == want
        assert (short/'sat-07.pic').read_bytes() == want[:(short/'sat-07.pic').stat().st_size]          # the old set is only read
    finally:
        pictures.Renderer, pictures.NOTE_EVERY = real


def run(world, state=None, stop_in_pass=False, after=1):
    def publish(e):
        if stop_in_pass and e['type'] == 'tick' and len(E.fed) >= after and any(c['tracks'] for c in e['cameras']):
            E.stop = True
    E = engine.Engine(world, publish, speed=0., show=8, state=state, sync=True); E.run()
    return E


def test_stopping_in_a_pass_and_going_on_counts_it_once(tmp_path):
    world = engine.load_world(os.environ['LIVE_PICTURES'])
    whole = run(world); print('  whole run:', len(whole.C.passes), 'passes,', len(whole.C.X), 'orbits,', whole.images, 'pictures', flush=True)
    after = max(1, min(6, len(whole.fed)//2)); first = run(world, tmp_path/'kept.pkl', stop_in_pass=True, after=after)
    assert first.stop and first.now < world.t1 - 1 and len(first.fed) >= after
    print('  stopped at', first.now, 's with', len(first.fed), 'passes', flush=True); second = run(world, tmp_path/'kept.pkl')
    assert len(second.fed) == len(second.C.passes) == len(whole.C.passes) > 0
    assert second.fed == whole.fed
    assert sorted(map(sorted, ([float(second.C.passes[i].t) for i in m] for m in second.C.members))) == sorted(map(sorted, ([float(whole.C.passes[i].t) for i in m] for m in whole.C.members)))


if __name__ == '__main__':
    failed = 0
    for name, test in list(globals().items()):
        if name.startswith('test_'):
            if 'stopping' in name and not os.environ.get('LIVE_PICTURES'):
                print('SKIP', name, flush=True); continue
            try:
                with tempfile.TemporaryDirectory() as folder:
                    test(*[Path(folder)]*test.__code__.co_argcount)
                print('ok  ', name, flush=True)
            except Exception:
                failed += 1; print('FAIL', name, flush=True); traceback.print_exc()
    sys.exit(failed)
