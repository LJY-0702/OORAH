# Maintained catalogue with pass errors (throw-away prototype, #159)

Status: code written, code test on the laptop; **no result**. Next step: the lab queue runs stage 1 (`lab_grid.py`, command below).

## Question

A world is prepared beforehand (here 24 h). Several observing satellites run at the same time until it ends; how many is a setting. Targets seen now
and then are paired, get an orbit and are updated at every new sighting. Each new pass carries a common pointing error of 3, 8 or 15 arcsec and a drift of
0, 1 or 5 arcsec inside the pass (both per axis). Does the maintained catalogue stay correct to the end, with the update as it is (`--model none`) and
with the error as unknowns of each pass (`--model pass`)? Grid: 2, 5, 10 and 20 satellites.

**Main number: the chain in which the method does the pairing** (which pass belongs to which orbit, and which passes make a new object). The truth is
used only to score. It does not start from pictures: every pass is one correct tracklet (M1 and M2 perfect), as in PR 157 and 160.

## Written before any run: when the method is not good enough

At the end of the 24 h, method A (filter), compared with the run without error with the same number of satellites on the same world:

| rule | fails if |
|---|---|
| F1 fewer correct objects | objects within 100 m < 80 % of the run without error |
| F2 catalogue not correct | within 100 m < 80 % of the objects in the catalogue |
| F3 range too small | truth inside the 95 % range < 90 % of the orbits |
| F4 mixed or wrong | any orbit with passes of two objects, or wrong updates > 1 % of updates |
| F5 double orbits | second orbits of one object > 5 % of the orbits |

- `--model pass` is **not good enough** if any rule fails at any common error with drift 0 or 1.
- At drift 5, F1 and F2 are expected to fail (PR 154: the information is missing). F3 and F4 must still hold.
- Expected for `--model none`: fails at every error size.

## Method

- Prepared world: development world 1 (seed 1), 24 h, `rolling-catalogue/world.py`. One observer of the world = one satellite with one camera.
- Measurements and scoring of PR 157, new objects by `long-lookback/run.py` (PR 160), pairs up to 4 h apart, search every 2 h, then every 3 h.
- Error: one small rotation per pass plus its linear change from start to end. The same random numbers for every size. Noise seed 42.
- `--model pass`: 6 unknown angles per pass, prior = the **true** sizes, integrated out (PR 154). Applied to the match gate, the update, the 12 h refit,
  and the gate, pair search and joint fit of the lookback. Drift is a per-pass unknown; no process noise on the orbit (world and method have the same forces).

- **Pair screen (`m4._solve`), both versions:** it gets the true error sizes, else its fixed 2 arcsec direction tolerance meets 15 arcsec errors. `pass`: the
  cell and the rate covariance already hold the errors, so only the second pass's direction is widened. `none`: both passes' direction and the drift in the
  rate. So "as it is" means the update and the fits, not the screen. Without error nothing changes.

## Code test on the laptop (not a result)

- `bias.py ... --check` (2 satellites, 12 h, passes grouped by the truth): with the error modelled (8/1 and 15/5 arcsec) chi2 per degree of freedom at the
  true state is 0.96-0.99, the refit 0.95, and 12/12 updates with a later pass are accepted. With 8/1 arcsec ignored: 7.3, 4.2, 0/12.
- The full chain for 5 h (2 satellites, 8/1 arcsec, cut by the 3 min limit): both versions run and differ. Too short to say anything about the method.
- `screen_test.py <world.npz> --model none|pass [--drift 5] --pairs 150 --hours 24` (true pairs, 5 satellites, 15 arcsec common; screen, then joint fit):

  | version, drift | true pairs | screen keeps, before -> after | joint fit accepts, before -> after |
  |---|---|---|---|
  | `none`, 0 | 88 | 71 -> 87 | 62 -> 62 |
  | `none`, 5 | 40 | 30 -> 40 | 29 -> 29 |
  | `pass`, 0 | 88 | 88 -> 88 | 88 -> 88 |
  | `pass`, 5 | 40 | 40 -> 40 | 40 -> 40 |

  The old screen lost true pairs only in `none`, and the joint fit rejects those anyway. In `pass` none was lost: the first pass's cell is free by its own
  error, which also absorbs the second's. The script exits 0 only if the screen loses a pair before and keeps it after (`none`: 0, `pass`: 1).
- `lab_grid.py` with tiny limits, on the version before the screen change: stage 1 runs through, cut runs report their last hour, the fallback to the smaller
  count works (catalogues empty).
- `--check` groups by the truth and starts the refit from the true state: it shows the whitening matches the errors, not that pairing or fits converge.
- Not tested: a whole 24 h run, the push of the results, the world build step, run time and memory with 5 and 10 satellites.

## Lab command

Stage 1, from the root of a clean clone of this branch, after `Simulation\tools\Ensure-LabEnvironment.ps1` (03, section 3):

```powershell
Simulation\.setup-cache\python313-embed\python.exe -B Simulation\prototypes\maintained-bias\lab_grid.py
```

- **Stage 1, at most 6 h:** 10 satellites, 24 h, common 0, 8, 15 arcsec x drift 0, 1 x both models, one seed. Without any error the two models are the
  same computation, so the 12 results need 11 runs. The run without error goes first and alone; if it does not reach hour 24 within 1.5 h, 10 satellites
  are too slow: the script says so in the report and goes on with 5. Otherwise 5 satellites follow in the time that is left.
- **Stage 2** (only with `--stage2`, no overall limit, 8 h per run): all of 2, 5, 10, 20 satellites x 3, 8, 15 arcsec x drift 0, 1, 5, and drift alone.
- 4 runs at a time, one process each, below-normal priority. Resumable. Uses PR 160's lab world if it is there, else builds it.
- After every run its line is pushed to the branch `lab/maintained-bias-<date>-<time>` as `lab-reports/<run id>/results.md` (`--no-push`: not; needs
  `gh auth login`, 03 section 3). The same lines: `Simulation\outputs\maintained-bias\summary.txt`. A cut run reports the last hour it reached, without a verdict.
- A verdict compares with the run without error of the same satellite count. Run times of 5 and 10 satellites over 24 h are **not measured**.

## Not shown / assumed

No control run that only enlarges sigma, so a pass of `pass` does not show that per-pass unknowns are needed. A `none` run cut at its time limit has no
verdict: do not read it as "did not fail". The errors are generated exactly as `pass` models them (its best case). No pictures and no live display, no phone. One world, one noise seed, one choice of satellites per count, all cameras identical. The method is told the
true error sizes. No drag, no forces the method does not have. M1 and M2 perfect.
