# Corridor Monitor: guide for Claude Code

This repository is **public**. Never commit personal data, passwords, keys, laptop paths or unpublished thesis notes.

## What it is

A static website (GitHub Pages) that reads highway construction progress from free satellite images, without training
labels. The user uploads a road alignment; the browser does all the work. There is **no server and no build step**: what
is on `main` is what visitors get. `README.md` explains the method and the app, `CHANGELOG.md` the versions.

## Map of the code

| Path | What it does |
|---|---|
| `index.html`, `assets/app.css`, `assets/app.js` | the interface, storage (IndexedDB), map, strip, results |
| `assets/ee.js` | live Earth Engine fetch (Sentinel-2, Sentinel-1) with the visitor's own Google sign-in |
| `worker.js` | runs the Python engine in the browser (Pyodide). `ENGINE_FILES` / `DATA_FILES` list what it loads |
| `config.js` | site settings. The Google client ID is public by design; it is not a secret |
| `py/web_api.py` | the only entry points the browser calls: `prepare`, `gee_script`, `table_months`, `set_structures`, `run` |
| `py/engine/algelc.py` | the ALGEL-C method; `analyse` is the main function, `ENGINE_VERSION` is at the top |
| `py/engine/radar.py`, `structures.py` | radar evidence and OpenStreetMap bridges and tunnels |
| `py/engine/alignment.py`, `imagery.py`, `report.py` | road geometry; satellite tables and the Earth Engine script; results and files |
| `py/engine/pooled_training.csv.gz` | labels behind the borrowed model (15 thesis sites) |
| `data/` | satellite tables published with the site; add one with `tools/add_table.py` |
| `tests/` | engine tests, and interface tests that click through the app |

## Run and test

```
run_local.bat                                   # Windows; or: python -m http.server 8000, then http://localhost:8000
pip install numpy pandas scikit-learn pytest openpyxl
python -m pytest tests -q                       # engine: 46 tests
python tests/ui_server.py 8766                  # in one terminal
node tests/ui_test.js http://127.0.0.1:8766 tests/out   # in another; needs Playwright: 30 checks
```

- The interface tests run the engine **natively**, not in Pyodide. Google sign-in, live Earth Engine, the live
  OpenStreetMap request and Pyodide itself are only covered by the manual list in `TESTING.md`.
- The engine must work on pandas 2.x and 3.x with no `FutureWarning` (Pyodide's version can differ from yours).

## Rules for changes

1. **The method is thesis work.** Do not change a threshold, cut-off, rule or constant in `py/engine/` to make a result
   look better. A method change is stated first, tested on the thesis benchmark and sites, and approved by the owner.
2. **`test_golden_nh130cd` must not move** unless a method change was approved. If it moves by accident, that is a bug.
3. **Project keys** (`imagery.cache_key`) must stay stable: changing the geometry code or the key breaks published tables
   and saved projects.
4. **Version bumps go together:** `ENGINE_VERSION` in `algelc.py` for a method change, `APP_VERSION` in `assets/app.js` for
   any release, the engine version in `README.md` and `TESTING.md` step 1, and a `CHANGELOG.md` entry.
5. **A new engine file** must be added to `ENGINE_FILES` (or `DATA_FILES`) in `worker.js`, or the live site breaks while the
   tests still pass.
6. **Keep old projects opening.** Saved projects and exports from earlier versions must still load.
7. **Say what is known.** "Accuracy" only against known truth; "agreement" against references; "consistent with" against
   public dates. A weak result is labelled weak. Made-up example data stays labelled as made up.
8. **Plain words** in the interface and documents: short sentences, every term explained, no jargon.
9. No national outline maps of India.

## Before a push to `main`

`main` is the live site, so: run the engine tests; run the interface tests if anything outside `py/` changed; check
`git status` and `git diff --stat` for files that should not be there. Push only when the owner has asked for it. Never
force-push. To undo a bad release, use `git revert`, not a history rewrite.
