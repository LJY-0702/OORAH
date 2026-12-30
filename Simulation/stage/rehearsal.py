"""An earlier run as the measure of this one (07 section 2): may the two be compared, and what did the earlier one reach."""
import json
from pathlib import Path

from od import data
from stage.compare import compare_runs


def _score(folder):
    return json.loads((Path(folder) / 'result' / 'score.json').read_text(encoding='utf-8'))


def check(folder, world, limits):
    """ValueError, with the text for the operator, when a run of this world with these limits cannot be compared with the run in `folder`."""
    try:
        before = _score(folder)['limits']
        made_from = data.read_tracks(Path(folder) / 'laptop' / 'tracks.bin')[2]['provenance']
        data.read_catalogue(Path(folder) / 'result' / 'catalogue.json')
    except (OSError, ValueError, KeyError):
        raise ValueError(f'彩排資料夾不存在，或那次執行沒有完成：{folder}。改用走到成績的執行資料夾，或拿掉 --rehearsal') from None
    if not world.same_input(made_from):
        raise ValueError(f'彩排用的輸入和這次不同，不能比對：{folder}')
    if before != limits:
        raise ValueError(f'彩排用的誤差門檻和這次不同，不能比對：{folder}')


def numbers(score):
    """The part of a score that the page puts side by side."""
    return dict({k: score[k] for k in ('found', 'eligible', 'orbit_pass', 'pair_precision', 'parameter_pass')}, pos_err_m=score['error_median'].get('pos_err_m'))


def compare(result, folder):
    """For stage.json: differences of the catalogues, and the scores of the earlier run. This run has none yet; the page adds them."""
    return dict(folder=Path(folder).name, **compare_runs(result, Path(folder) / 'result'), score=numbers(_score(folder)))
