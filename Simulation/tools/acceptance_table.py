"""One table of the acceptance worlds against 07 section 3. Called by the lab job acceptance-worlds.

    python -B Simulation/tools/acceptance_table.py --job <folder of the job> --seeds 101 102 103 --output <new folder>

Reads world-<seed>/, images-<seed>/clean/od/score.json (07: judged on clean images, every frame of the plan, two hours) and
ideal-<seed>-<noise seed>/score.json (08 section 4: ideal measurements with 10 arcsec). Limits and targets are those the scores were made with
and must be contracts/od-scoring-default.json. Writes acceptance.json (`met`: every world meets every row on clean images; `ideal_met`: the runs of
08 section 4, a diagnosis that blocks nothing) and acceptance.md. All scores must come from the version that runs. Exit code 0 means that the table is complete, not that it is met.
"""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder
from adapter.provenance import git_state  # noqa: E402

CONFIG, SCHEMA = ROOT / 'contracts/od-scoring-default.json', 'bastion.acceptance-table/1'
NOISE_SEEDS = (42, 43)
NAMES = dict(pos_err_m='位置', vel_err_m_s='速度', sma_err_m='半長軸', ecc_err='離心率', inc_err_deg='傾角', raan_err_deg='升交點赤經', arg_lat_err_deg='緯度幅角', pos_3h_err_m='3 小時後位置')


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def scored(path, config, commit):
    x = read(path); made = x['provenance']
    if made['commit'] != commit or made['dirty']:
        raise ValueError(f'{path} was scored with version {made["commit"][:7]}{" and uncommitted changes" if made["dirty"] else ""}, not with {commit[:7]}')
    if x['limits'] != config['limits'] or x['targets'] != config['targets']:
        raise ValueError(f'{path} was scored with other limits or targets than {CONFIG.name}')
    keep = {k: x[k] for k in ('eligible', 'found', 'found_rate', 'pair_precision', 'orbit_pass', 'parameter_pass', 'targets_met')}
    return dict(keep, missed_pairs=x['pairs']['eligible']['missed'], true_pairs=x['pairs']['eligible']['total'], median_position_error_m=x['error_median'].get('pos_err_m'), met=all(x['targets_met'].values()))


def collect(job, seeds, config):
    worlds, ideal, commit = {}, {}, git_state(ROOT.parent)['commit']
    for s in seeds:
        if read(job / f'world-{s}/scenario.json').get('seed') != s:
            raise ValueError(f'world-{s} is not the world of seed {s}')
        settings = read(job / f'images-{s}/chain.json')['settings']; plan = settings['frame_plan']
        if 'clean' not in settings['sensors'] or plan['every'] != 1 or plan['window_s'] != [0, 7200] or plan['observers'] or plan.get('objects'):
            raise ValueError(f'images-{s} does not hold clean images of every frame, every camera and both hours')
        worlds[str(s)] = scored(job / f'images-{s}/clean/od/score.json', config, commit)
        for n in NOISE_SEEDS:
            ideal[f'{s}-{n}'] = scored(job / f'ideal-{s}-{n}/score.json', config, commit)
    return worlds, ideal


def share(x):
    return '沒有' if x is None else f'{100 * x:.1f}%'


def markdown(columns, targets):
    """Rows of 07 section 3, one column for each scored run."""
    def row(name, need, cell, ok):
        return f'| {name} | {need} | ' + ' | '.join(cell(x) + ('' if ok(x) else ' **沒達標**') for x in columns.values()) + ' |'
    met = lambda key: lambda x: x['targets_met'][key]  # noqa: E731
    yield '| 項目 | 門檻 | ' + ' | '.join(columns) + ' |'
    yield '|---' * (len(columns) + 2) + '|'
    yield row('合格物體', f'≥ {targets["eligible"]}', lambda x: str(x['eligible']), met('eligible'))
    yield row('找到率', share(targets['found_rate']), lambda x: f'{x["found"]}/{x["eligible"]}（{share(x["found_rate"])}）', met('found_rate'))
    yield row('配對率', f'≥ {share(targets["pair_precision"])}', lambda x: share(x['pair_precision']), met('pair_precision'))
    yield row('漏配（合格物體）', '列出', lambda x: f'{x["missed_pairs"]}/{x["true_pairs"]}', lambda x: True)
    yield row('軌道合格率', f'≥ {share(targets["orbit_pass"])}', lambda x: share(x['orbit_pass']), met('orbit_pass'))
    for key, name in NAMES.items():
        yield row(f'參數：{name}', f'≥ {share(targets["parameter_pass"])}', lambda x: share(x['parameter_pass'][key]), lambda x: (x['parameter_pass'][key] or 0) >= targets['parameter_pass'])
    yield row('位置誤差中位數', '顯示', lambda x: '沒有' if x['median_position_error_m'] is None else f'{x["median_position_error_m"]:.1f} m', lambda x: True)
    yield row('全部', '每項', lambda x: '達標' if x['met'] else '', lambda x: x['met'])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--job', type=Path, required=True); ap.add_argument('--seeds', type=int, nargs='+', required=True); ap.add_argument('--output', type=Path, required=True, help='must not exist')
    a = ap.parse_args(argv)
    try:
        config = read(CONFIG); worlds, ideal = collect(a.job, a.seeds, config); met, ideal_met = (all(x['met'] for x in y.values()) for y in (worlds, ideal))
        a.output.mkdir(parents=True)
    except (OSError, ValueError, KeyError) as error:
        print(f'ERROR: {type(error).__name__}: {error}', file=sys.stderr)
        return 1
    lines = ['# 驗收世界的成績', '', f'乾淨影像（07 第 3 節的驗收）：**{"每個世界都達標" if met else "沒達標"}**', '', *markdown({f'世界 {k}': x for k, x in worlds.items()}, config['targets']), '',
             f'診斷，不影響是否通過：理想量測加 10″（08 第 4 節，雜訊種子 {"、".join(map(str, NOISE_SEEDS))}）：**{"每次都達標" if ideal_met else "沒達標"}**', '', *markdown(ideal, config['targets']), '',
             '07 第 3 節的「手機與筆電」「展示世界」「穩定」不在這份表，分別由手機測試、工作 `show-world` 與正式彩排驗收。']
    (a.output / 'acceptance.json').write_text(json.dumps(dict(schema=SCHEMA, provenance=git_state(ROOT.parent), met=met, ideal_met=ideal_met, targets=config['targets'], limits=config['limits'], worlds=worlds, ideal=ideal), ensure_ascii=False, indent=1) + '\n', encoding='utf-8', newline='\n')
    (a.output / 'acceptance.md').write_text('\n'.join(lines) + '\n', encoding='utf-8', newline='\n')
    print('\n'.join(lines))
    return 0


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(errors='replace')
    raise SystemExit(main())
