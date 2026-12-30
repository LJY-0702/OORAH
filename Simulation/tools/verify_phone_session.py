"""phone_session.py with a made-up phone: what it asks the user, what it counts, what it repeats. No adb, no phone, no images; seconds."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from stage import phone, phone_data  # noqa: E402
from tools import phone_session as session  # noqa: E402

FAILED = []
LOG = """版本：協定 3，8287553
狀態：等待筆電連線

phone-test：209 個光點，2 個事件；M2 0.00 秒，M3 0.03 秒，每個事件 0.015 秒
事件 2：18 張影像，M1 0.60 秒
事件 1：74 張影像，M1 4.00 秒
錯誤：java.lang.IllegalArgumentException: 收到的影像不對：長度
事件 1：74 張影像，M1 99.00 秒
phone-test：209 個光點，2 個事件；M2 0.00 秒，M3 0.05 秒，每個事件 0.025 秒
事件 2：18 張影像，M1 0.60 秒
事件 1：74 張影像，M1 8.60 秒
phone-test：6312 個光點，14 個事件；M2 0.01 秒，M3 0.10 秒，每個事件 0.008 秒
phone-test：209 個光點，2 個事件；M2 0.00 秒，M3 0.03 秒，每個事件 0.015 秒
事件 2：18 張影"""


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)
    if not ok:
        FAILED.append(name)


class Phone:
    """Answers as adb does. The user mends one thing each time the program sleeps."""
    program = 'C:\\platform-tools\\adb.exe'

    def __init__(self, model='SM-S926B', **state):
        self.state = dict(devices='x\tdevice', app='協定 3，8287553', level=80, awake=True, front=True, starts=True) | state
        self.model, self.mend, self.asked = model, [], []

    def __call__(self, *args):
        self.asked.append(args)
        s, text = self.state, ' '.join(args)
        if 'am start' in text:
            s['front'] = s['starts']
        return {'devices': f'List of devices attached\n{s["devices"]}\n', 'shell getprop ro.product.model': self.model + '\n', 'shell getprop ro.product.manufacturer': 'samsung\n',
                'shell getprop ro.build.version.release': '16\n', f'shell dumpsys package {session.APP}': f'  versionCode=1\n  versionName={s["app"]}\n' if s['app'] else 'Unable to find package\n',
                'shell dumpsys battery': f'  level: {s["level"]}\n  scale: 100\n', 'shell dumpsys power': f'  mWakefulness={"Awake" if s["awake"] else "Asleep"}\n',
                'shell dumpsys window': f'  mCurrentFocus=Window{{1 u0 {session.APP + "/x.MainActivity" if s["front"] else "com.other/x.Main"}}}\n',
                'exec-out uiautomator dump /dev/tty': f'<?xml version=\'1.0\' encoding=\'UTF-8\' ?><hierarchy><node package="com.other" text="版本：private" /><node package="{session.APP}" text="{LOG.replace(chr(10), "&#10;")}" /></hierarchy>UI hierchary dumped to: /dev/tty\n',
                }.get(text, '')

    def sleep(self, _):
        self.state.update(self.mend.pop(0))


def what_it_asks():
    same = lambda commit: False
    for name, state, words in (('no_phone', dict(devices=''), ['找不到手機']), ('two_phones', dict(devices='x\tdevice\ny\tdevice'), ['只留一支']), ('not_allowed', dict(devices='x\tunauthorized'), ['允許']),
                               ('no_app', dict(app=''), ['adb.exe" install', 'bastion-phone-protocol-3.apk']), ('old_app', dict(app='協定 2，1234567'), [f'uninstall {session.APP}', '" install']),
                               ('low_battery', dict(level=9), ['9%']), ('dark', dict(awake=False), ['解鎖']), ('other_app', dict(front=False, starts=False), ['打開 BASTION'])):
        _, todo = session.look_at(Phone(**state), same)
        check(f'asks_{name}', bool(todo) and all(w in todo for w in words), str(todo).replace('\n', ' '))
    p = Phone(front=False)
    check('starts_the_app_itself', session.look_at(p, same)[1] is None and any('start' in x for x in p.asked))
    p = Phone(devices='', app='')
    p.mend = [dict(devices='x\tunauthorized'), dict(devices='x\tdevice'), {}, dict(app='協定 3，8287553')]
    with mock.patch.object(session.time, 'sleep', p.sleep), contextlib.redirect_stdout(io.StringIO()) as said:
        about = session.wait_for_phone(p, 60)
    check('goes_on_by_itself_and_asks_once_for_each_thing', about['model'] == 'SM-S926B' and said.getvalue().count('>>>') == 3, f'{said.getvalue().count(">>>")} questions')
    check('never_changes_the_apps', not any(w in x for x in p.asked for w in ('install', 'uninstall')))
    check('needs_the_protocol_of_this_program', phone.PROTOCOL.endswith('/3'))      # the made-up phone has it


def times():
    p = Phone()
    text = session.screen_text(p)
    s = session.speed(text, 92, 80, 10)
    check('reads_only_our_app', text == LOG)
    check('times_of_whole_jobs_only', s['jobs'] == 2 and s['events'] == 2 and s['m1_ms_per_image'] == round(1000 * (4.6 + 9.2) / 2 / 92, 1) and s['m1_ms_per_searched_image'] == round(1000 * 6.9 / 80, 1), str(s))
    check('times_of_this_item_only', session.speed(text, 92, 80, 1)['jobs'] == 1)
    check('no_times_no_numbers', session.speed('', 92, 80, 9) is None and session.speed(text, 93, 80, 9) is None)
    p.state['front'] = False
    p.asked.clear()
    check('does_not_read_another_app', session.screen_text(p) == '' and not any('uiautomator' in x for x in p.asked))
    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp) / 'images.bin'
        file.write_bytes(b''.join(phone_data.image_message(phone_data.Image(0, t, 0.0, t > 2, True, np.eye(3), np.zeros((0, 4)), np.full((4, 6), 9, np.uint16)), 0)[0] for t in range(5)))
        check('counts_the_searched_images', session.count_images(file) == (5, 2), str(session.count_images(file)))


def whole(tmp):
    """Passed items are not repeated, a failed one is, and only the right phone counts."""
    calls, broken, version, hot, behind = [], {'junk'}, dict(commit='a' * 40, dirty=False), [33.3], [False]

    def tests(argv):
        name, place = argv[argv.index('--tests') + 1], Path(argv[argv.index('--output') + 1])
        calls.append(name)
        place.mkdir()
        if 'stop' in broken:
            raise KeyboardInterrupt
        good = dict(same=dict(tracklets=2, judged=2, largest=dict(direction_arcsec=0.25, candidate_missing=0.0)), junk=dict(lines=['x'] * 10), long=dict(runs=2, minutes=10.0, temperature_max=hot[0]), cable=dict(noticed_s=5.0, works_again=True))[name]
        result = dict(tests={name: dict(ok=False, problem='壞了') if name in broken else dict(good, ok=True)}, error=None)
        (place / 'result.json').write_text(json.dumps(result), encoding='utf-8')
        (place / 'temperature.csv').write_text('seconds,job,battery_c,thermal_status\n1,1,33.3,0\n2,2,33.0,2\n', encoding='utf-8')

    def run(p, *options, enter=True):
        calls.clear()
        with mock.patch.object(session, 'Adb', lambda program: p), mock.patch.object(session, 'app_behind', lambda c: behind[0]), mock.patch.object(session, 'git_state', lambda _: dict(version)), \
                mock.patch.object(session, 'prepare', lambda a, c: dict(spots=tmp, observer=3, images=92, searched=80, camera_hz=10)), mock.patch.object(session.run_phone_test, 'main', tests), \
                mock.patch('builtins.input', side_effect=None if enter else EOFError), contextlib.redirect_stdout(io.StringIO()):
            code = session.main([str(x) for x in options])
        return code, list(calls)
    a, galaxy = ('--output', tmp / 'a'), Phone()
    read = lambda folder: ((tmp / folder / 'summary.md').read_text(encoding='utf-8'), json.loads((tmp / folder / 'session.json').read_text(encoding='utf-8')))
    first = run(galaxy, *a, enter=False)
    text, data = read('a')
    check('the_cable_is_last_and_needs_a_person', first == (1, ['same', 'junk', 'long']) and '還沒測' in text and '壞了' in text and '還沒完成' in text, str(first))
    check('the_table_has_the_numbers', all(x in text for x in ('33.3 °C', '最高 2', '75.0 毫秒', '86.2 毫秒', '每 100 毫秒')), text)
    broken.clear()
    again = run(galaxy, *a)
    text, data = read('a')
    check('again_does_only_what_is_missing', again == (0, ['junk', 'cable']) and '全部通過' in text, str(again))
    check('the_s24_counts', data['counts_for_acceptance'] and '算 #36 的驗收' in text and '練習' not in text)
    check('nothing_left_nothing_done', run(galaxy, *a) == (0, []))
    check('one_item_alone', run(galaxy, *a, '--only', 'long') == (0, ['long']) and (tmp / 'a' / 'long-2').is_dir())
    check('a_short_run_does_not_pass', run(galaxy, *a, '--only', 'long', '--minutes', 1)[0] == 1 and '驗收要 10 分鐘' in read('a')[0])
    check('another_phone_needs_another_folder', run(Phone('SM-S921B'), *a) == (1, []))
    check('another_phone_is_practice', run(Phone('SM-S921B'), '--output', tmp / 'b')[0] == 0 and '練習' in read('b')[0] and not read('b')[1]['counts_for_acceptance'])
    code = run(galaxy, *a, '--only', 'long')[0]
    text, data = read('a')
    check('every_attempt_is_shown', code == 0 and '第 4 次' in text and '第 3 次沒通過：只跑了 1 分鐘' in text and '第 1 次沒通過：壞了' in text, text)
    check('every_attempt_is_kept', [x['folder'] for x in data['items']['long']['earlier']] == ['long-1', 'long-2', 'long-3'] and not any('earlier' in x for x in data['items']['long']['earlier']))
    check('differences_next_to_their_limits', '0.25' in text and '暫定' in text and '一台相機' in text)
    check('says_how_many_runs_the_times_cover', '最近 2 次' in text)
    version['commit'] = 'b' * 40
    code = run(galaxy, *a, '--only', 'long')[0]
    check('mixed_programs_are_not_all_passed', code == 1 and '不是用同一版' in read('a')[0] and '全部通過' not in read('a')[0])

    c = ('--output', tmp / 'c')
    hot[0] = None
    code = run(Phone(), *c)[0]
    text = read('c')[0]
    check('no_temperature_is_not_all_passed', code == 1 and '全部通過' not in text and '溫度沒有記錄' in text and 'None' not in text, text)
    hot[0] = 33.3
    check('and_it_is_measured_again', run(Phone(), *c) == (0, ['long']) and '全部通過' in read('c')[0])
    with mock.patch.object(session, 'screen_text', lambda adb: ''):
        code = run(Phone(), '--output', tmp / 'd')[0]
        text = read('d')[0]
        check('no_times_is_not_all_passed', code == 1 and '全部通過' not in text and '用時沒有讀到' in text, text)
    check('and_only_the_short_item_reads_them_again', run(Phone(), '--output', tmp / 'd') == (0, ['same']) and '全部通過' in read('d')[0])
    behind[0] = True
    code = run(Phone(), '--output', tmp / 'e')[0]
    check('an_old_app_is_not_all_passed', code == 1 and '全部通過' not in read('e')[0])
    behind[0] = None
    code = run(Phone(), '--output', tmp / 'g')[0]
    check('an_unknown_app_is_not_all_passed', code == 1 and '全部通過' not in read('g')[0] and '查不出' in read('g')[0])
    behind[0] = False
    broken.add('stop')
    run(Phone(), '--output', tmp / 'f')
    broken.clear()
    code = run(Phone(), '--output', tmp / 'f')[0]
    check('a_stopped_attempt_is_shown', code == 0 and '第 1 次沒通過：中斷' in read('f')[0], read('f')[0])


def main():
    what_it_asks()
    times()
    with tempfile.TemporaryDirectory(prefix='verify_phone_session_') as tmp:
        whole(Path(tmp))
    print(f'{len(FAILED)} failed' if FAILED else 'all passed', flush=True)
    return 1 if FAILED else 0


if __name__ == '__main__':
    raise SystemExit(main())
