"""The live page of live-two-satellites with 1 or 2 of its satellites on the phone. Nothing of that folder is changed.

    python -B live_phone.py --pictures <folder of pictures.py> --phone 8800 --phone-satellites 0        (all other options: those of server.py)
--phone-satellites: places in the prepared set (0 = 甲, 1 = 乙, ...), one or two. --phone-parallel: only with a phone that serves two
connections at once (today's app does not; sim_native.py --parallel does).
The phone's passes come later than the computer's. They enter the catalogue at the next tick of any satellite, are scored against the truth of
their own stretch, and at the last picture of the prepared world everybody waits for what the phone still owes.
The phone returns no spots per picture: on the page a satellite on the phone has no yellow circles and no star count, only passes and tracks.
"""
import argparse
import itertools
from pathlib import Path
import sys
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent/'live-two-satellites')]
import engine  # noqa: E402
import run  # noqa: E402
import server  # noqa: E402
from onboard import OnComputer  # noqa: E402
from onphone import OnPhone, who_is_there  # noqa: E402


class PhoneEngine(engine.Engine):
    on_phone, port, every_s, turns = {0}, 8800, 10.0, True

    def __init__(self, world, *args, **kwargs):
        places, self.phones = itertools.count(), {}          # the engine makes one board per satellite, in order
        if max(self.on_phone) >= len(world.satellites):
            raise SystemExit(f'the prepared set has {len(world.satellites)} satellites')

        def board(*optics_and_stars):
            k = next(places)
            if k not in self.on_phone:
                return OnComputer(*optics_and_stars)
            self.phones[k] = OnPhone(*optics_and_stars, port=self.port, every_s=self.every_s, turns=self.turns, hold=True)
            return self.phones[k]
        super().__init__(world, *args, board=board, **kwargs)
        # What the page says: runs_on[k] = 模擬手機 or 手機, and for a real one devices[k] = the model it reports.
        device = who_is_there(port=self.port); simulated = bool(device) and device.startswith('模擬手機')
        devices = [None]*len(world.satellites)
        for k, b in self.phones.items():
            b.place = '模擬手機' if simulated else '手機'; devices[k] = None if simulated else device or '型號不明：開始時連不上'
        out = self.publish
        self.publish = lambda e: out(dict(e, devices=devices) if e['type'] == 'start' else e)
        self.truths, self.last_t, self.told = {k: [] for k in self.phones}, None, False
        print('satellites on the phone:', ', '.join(f'{k} (sat {world.satellites[k]})' for k in sorted(self.phones)), flush=True)

    def end_search(self, t, wait=0.):
        """Called by the clock after every tick has been worked, before its passes are taken in: the place where the phone's passes join."""
        changed = super().end_search(t, wait)
        if self.last_t is None:
            end = self.w.t1 if self.limit is None else min(self.w.t1, self.limit)
            self.last_t = max(f for f in self.timeline() if f < end*engine.FPS)/engine.FPS
        over = t >= self.last_t - 1e-6 and not self.stop
        for c, board in self.phones.items():
            sat = self.satellites[c]
            if sat.truth and not any(x is sat.truth for x in self.truths[c]):
                self.truths[c].append(sat.truth)
            if over:                                          # no more pictures: send what is left and wait for it
                board.end_stretch(sat.states, engine.FPS/self.every); board.finish()
            for y, candidates, ms in board.take():
                truth = [e for part in self.truths[c] if part[0][0] <= y.t_end and part[-1][0] >= y.t_start for e in part]
                changed |= self.finish(y, candidates, ms, c, SimpleNamespace(truth=truth), 'phone', t)
        if over and not self.told:
            self.told = True
            for c, board in self.phones.items():
                if board.waiting():
                    self.say(t, f'衛星{engine.name(c)}：影像跑完時手機還欠 {board.waiting()} 段，沒有進星表', 'phone')
        return changed

    def take_said(self):
        for c, board in self.phones.items():
            for text in board.take_news():
                self.say(self.now or self.first, f'衛星{engine.name(c)}（手機）：{text}', 'phone')
        return super().take_said()


def main():
    q = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    q.add_argument('--phone', type=int, default=8800); q.add_argument('--every-s', type=float, default=10.); q.add_argument('--phone-satellites', default='0')
    q.add_argument('--phone-parallel', action='store_true')
    a, rest = q.parse_known_args()
    on_phone = {int(k) for k in a.phone_satellites.split(',')}
    if not 1 <= len(on_phone) <= 2 or min(on_phone) < 0:
        q.error('the phone runs 1 or 2 satellites')
    PhoneEngine.on_phone, PhoneEngine.port, PhoneEngine.every_s, PhoneEngine.turns = on_phone, a.phone, a.every_s, not a.phone_parallel
    run.Engine = PhoneEngine                                   # server.py builds its engine through run.build
    sys.argv = [sys.argv[0], *rest]; server.main()


if __name__ == '__main__':
    main()
