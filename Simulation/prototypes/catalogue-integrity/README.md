# Catalogue integrity: a maintained catalogue must not absorb wrong passes (throw-away prototype)

**Next step:** on the lab PC, from a clean clone of this branch after `Ensure-LabEnvironment.ps1`:
`Simulation\.setup-cache\python313-embed\python.exe -B Simulation\prototypes\catalogue-integrity\lab.py` (not run yet, 3 to 10 h estimated).

Status (stopped for quota): cause of the demo's wrong updates found (the score, not the catalogue); four variants written. Partial seeded case
(observers 10+45, orbits born from truth-grouped passes, loaded laptop): clean, `base`/`margin`/`hold` identical (79 updates, 0 wrong, 163 passes,
28 orbits, 24 within 100 m; `recheck` cut at 80 s); 15 arcsec `pass`, `base`: 79 updates, 0 wrong, 5 of 28 within 100 m; the other 15 arcsec
cases are not finished. So the protections are **not yet shown to help or to cost anything** beyond that.

## Cause in the first image-based run (PR 161): the score, not the catalogue

The recording counts 2 wrong of 6 updates (orbits 02 and 09 `mixed`). Both absorbed passes are the orbit's own object:

| orbit | object | absorbed pass | the object's window in that camera (visibility in `world.npz`) |
|---|---|---|---|
| 02 | 108 | camera 1, 95 s, ends 17079 s | 16983 to 17078 s; no other object in view |
| 09 | 91 | camera 0, 91 s, ends 19488 s | 19395 to 19487 s |

`Engine.who()` (PR 161) named both passes "no real object", which counts as wrong. Why it misses them is not determined (bastion-49 was told).
With ideal measurements PR 157 and PR 160 had 0 wrong updates. **No protection is motivated by that run.**

## Protections (`integrity.py`)

| variant | rule | reason for the limit |
|---|---|---|
| base | best fit inside 4.5 sigma, second orbit 8 worse | PR 157 |
| margin | odds of the orbit against an unrelated object, and against the second orbit, 99 : 1 | wanted error rate 1 %. Unrelated object: uniform in the camera field (17.29 x 13 deg) and in rate up to 1 deg/s; 100 such objects (assumed) |
| hold | margin, doubtful pass kept and tried again after later updates | a later pass sharpens the orbit; nothing is lost by waiting |
| recheck | hold, plus leave-one-out test of every pass of the updated orbit | same 4.5 sigma bound, on the change of chi2 |

`--common 15 --model none|pass`: one 15 arcsec offset per pass (PR 154), from `maintained-bias/bias.py`, not copied. `pass`: the method knows the
size and carries it as unknowns of each pass; `none`: as the software is today.
`--seeded` (small case only): no search for new objects; an orbit is born from an object's first three passes, grouped by truth.

## Lab command (from a clean clone, after `Ensure-LabEnvironment.ps1`)

```powershell
Simulation\.setup-cache\python313-embed\python.exe -B Simulation\prototypes\catalogue-integrity\lab.py
```
36 runs: 4 variants x (clean, 15 arcsec `none`, 15 arcsec `pass`) x 2, 5 and 10 observers chosen by viewing geometry, 24 h, full search for new
objects, 4 at a time, below-normal priority, resumable. Result: `Simulation\outputs\integrity-lab\summary.txt`.
**Estimate, not measured: 3 to 10 hours** (10 observers is the uncertain part). `lab.py` and the world build step have **not been run**.
