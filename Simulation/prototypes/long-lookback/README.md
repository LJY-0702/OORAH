# Long lookback: finding new objects with few cameras (throw-away prototype)

Status: the method works and finds more objects than PR 157 where both were run: 1 camera (13 vs 11 at 24 h), 3 cameras (only to hour 23) and 5 cameras
(only to hour 14). PR 157 was not run with 2 cameras. **No full result on the final code**: the runs on the laptop were
stopped (AGENTS.md: this laptop takes short work only). The numbers below are partial. Next step: run `lab.py` on the lab PC.

PR 157 misses objects for two reasons (counted by `causes.py`): the search looks back too little (`lookback`), or three passes were close enough but no
search ran while they were inside the window (`schedule`). `method` means: three passes were in one search and no orbit came out.

## The function for the caller

```python
finder = Lookback(tracklets)          # od.data.Tracklet list; may grow at its end
found = finder.find(pool, now)        # pool: positions of the passes that fit no known orbit
# -> [Found(members, t, state, cov, score)]; the caller refits, adds the orbit and takes the members out of the pool
```
`run.LongCatalogue.discover` is the example. State is kept between calls: each pair is searched once, so it can be called whenever a new pass stays
unmatched (tested only partly: every 5 minutes, `--every 0.083333 --late 0.083333`).

## Method (`lookback.py`)

1. Pairs less than 4 h apart with the search of M4. The cloud is refined in doubling stages and searched in pieces of 2000 cells.
2. Each pair orbit, with its covariance, is moved to the other passes up to 24 h away; direction and rate must fit; then the joint fit and limits of M4, unchanged.
3. Groups that contradict each other must differ by M4's margin, otherwise they wait.

The second method (`--pair 24`) is M4's pair search over all 24 h with the same pieces.
Why 4 h: of the objects with 3+ passes, 13/15 (1 camera), 27/28 (2), 57/62 (3), 82/85 (5) have two passes less than 4 h apart (`gaps.py`, uses truth).

## Partial results (world 1, seed 42; same measurements and scoring as PR 157; PR 157 at the same hour)

| cameras, variant | hour reached | seen 3+ | in catalogue: this / PR 157 | within 100 m (A/B): this / PR 157 | mixed orbits |
|---|---|---|---|---|---|
| 1, pairs 4 h | 24 (end) | 15 | 13 / 11 | 11/12 / 10/11 | 0 |
| 1, pairs 4 h, every 5 min | 23 | 15 | 12 / 10 | 10/11 / 9/10 | 0 |
| 2 (observers 10 and 45), pairs 4 h | 24 (end) | 28 | 27 / not run | 23/24 / not run | 0 |
| 2, pairs 4 h, every 5 min | 11 | 15 | 15 / not run | 11/11 / not run | 0 |
| 3, pairs 4 h | 23 | 61 | 45 / 25 | 42/43 / 22/23 | 0 |
| 5, pairs 4 h | 14 | 51 | 43 / 30 | 39/39 / 26/26 | 0 |
| 1, pairs 24 h | 11 | 9 | 7 / 7 | 4/4 / 4/4 | 0 |

- Finished runs (1 and 2 cameras, 24 h): wrong updates 0. Misses: 1 camera 2 (PR 157: 4), 2 cameras 1; all `method`, none `lookback` or `schedule`.
  The two misses at 1 camera have passes about 9.5 h apart, so no pair of them is inside 4 h.
- PR 157 misses by cause, **at its full 24 h** (not the hours of the table above): 1 camera 4 lookback; 3 cameras 31 lookback + 2 schedule; 5 cameras 32 lookback + 7 schedule.
- The 24 h comparison of the two methods is **not done**.
- These runs used two earlier versions of the piece size (same cells; only memory and time differ).

## Memory and time

Peak of one process, first version: 1.9 GB (1 camera), 5.1 GB (2 cameras): above the 1 GB goal. The cause was one cloud refined in one step into
1.6 million cells. Refined in stages: 0.11 GB in a 6 h run with the same 5 orbits; up to 0.23 GB seen in the stopped runs. Full 24 h peaks of the final code: not measured.
Search time, 1 camera 24 h, first version, loaded laptop: 166 s (PR 157: 577 s). Stages make the pair search about 1.7 times slower at 500 cells.

## Lab command

From the root of a clean clone of this branch on the lab PC, after `Simulation\tools\Ensure-LabEnvironment.ps1` (03, section 3):

```powershell
Simulation\.setup-cache\python313-embed\python.exe -B Simulation\prototypes\long-lookback\lab.py
```

- Builds development world 1 (`build_designed_world.py --seed 1`, 3 workers) and the 24 h sightings (`world.py`, 4 workers), then 4 runs at a time,
  below-normal priority. Order: `pair4` for 10, 20, 5 and 2 observers chosen by viewing geometry (`cameras.py`: the pair rule of PR 161, extended one
  observer at a time) decides the demo and goes first; then `pair4` for the drawn sets (1, 3, 2, 5 cameras); then PR 157 (`base`), `pair24` (not for
  10 and 20) and `often4` (every 5 min). 30 runs.
- After every run its line is pushed to the branch `lab/long-lookback-<date>-<time>` as `lab-reports/<run id>/results.md`; the clone's branch and
  files are not touched (`--no-push` switches it off; needs `gh auth login` done, 03 section 3).
- Time limit per run: 4 h for 10 and 20 observers and `pair24`, 2 h for 2 observers, 3 h for the rest. A cut run leaves its log, no end state.
- Resumable: run the same command again. A finished run is skipped; a cut run starts again from its beginning.
- Output: `Simulation\outputs\lookback-lab\summary.txt` (bring back with the `*.log`, `cameras-*.json` and `*.state.pkl` below it).
- **Estimate, not measured: 4 to 16 hours** in all; the four demo runs start first, and how long 10 and 20 observers take is unknown.
- Check first: the 1-camera line should say 162 passes of 69 objects, as on the laptop. If not, the rebuilt world differs; say so with the results.
- State saving checked on a tiny case (10+18, 2.75 h, pairs within 2 h, pair4): the reloaded `.state.pkl` equals the catalogue in memory (t, states, covariances, members, born, unmatched, observers, tracklets; 1 orbit). `--plain` ran only in the 2 h lab test (no orbits).
- `lab.py` (before the run order and the pushing were added) with `--geometry 2`, 2 h, 1 camera: exit 0. **The push code has not been run.** The 10 and 20 observer selections and runs were **not run**.
- Tested on the laptop, before those changes: only `--world <laptop world.npz> --hours 2 --cameras 1` (8 s, all four variants and the summary). The world build step was **not** tested here.

## Not shown / assumed

Assumed as PR 157: 10" independent noise, no error common to a pass, M1 and M2 perfect, same forces in world and method. One world, one noise seed,
one camera choice per count. Not tested: a live stream, the demo, cameras with other specifications. The demo itself is defined at the top of issue #159
(several observing satellites over a prepared span of pictures); these runs only give orbit numbers for sets of observers.
A common pointing error of 15" per pass (PR 154) is not built. Inference: the noise used here would be far too small for it and the joint test would
reject true groups; it would need one unknown offset per pass (prior 15"), which makes pair orbits less certain, so more groups would wait.
