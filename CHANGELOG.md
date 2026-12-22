# Changelog

## 2.2.2 (22 Dec 2026): safer satellite files

The method does not change (engine 2.2.0).
- **Exports without a project key.** Files from older Earth Engine scripts have no project key, so the app can only match
  them by km number, and another road can have the same km numbers. Before, such a file was saved and used with only a
  line in the log. Now the app shows what is in the file and asks if it is for this road. It is saved only after a yes, and
  is marked "no project key, confirmed by the user". If no km number fits the project, the file is refused. Each file is
  checked, so a file with a key does not vouch for one without.
- **Deleting a project** offers to clear its saved satellite data too, when no other project uses it. Before, the data
  stayed in the browser and could not be removed from the app.
- A refused export is forgotten. Before, the next *Analyse* tried the same file again.
- After *New project*, the same alignment file can be picked again. Before, nothing happened.
- Tables published with the site work as before. The NH-130CD table has no key inside; it is found by the alignment.
- Tests: 47 engine tests and 42 interface checks (44 with the optional old-project file).

## 2.2.1 (22 Dec 2026): bridge stage rule

### Method (engine 2.2.0)
- **Stage on bridges that radar found.** On a bridge or viaduct segment that radar flags but optical does not, the
  stage (cleared, earthwork, surfaced) is now read from ALGEL-C's own optical flags from the season radar saw the change.
  Before, such segments showed "works seen by radar, stage not read". Works seen, false alarms, works start and flag
  stability do not change.
- Tested before adoption (thesis `results/bridge_stage_fix_dec2026`). On the benchmark, with radar simulated as perfect,
  the phase on such segments is right 56 % of the time, against 58 % where optical passes (difference -8 to +8 points,
  95 % range), and a "surfaced" call is right as often as before. On the thesis sites, Dwarka's surfaced share after
  opening goes from 24 % to 57 %, and "stage not read" from 34.5 % to 0.8 %.
- Segments where radar sees works but ALGEL-C has no flag from that season on still show "works seen by radar".

### App
- The map tooltip and the strip say when a bridge segment's stage comes from optical after radar. The "How sure is
  this?" panel counts those segments. New output columns: `stage_read_from` in `progress_by_chainage.csv` and
  `stage_from_optical_after_radar` in `segments_with_phase.geojson`.
- Tests: 46 engine tests and 30 interface checks (32 with the optional old-project file). The bridge fixture has a second bridge (km 41.2-41.4) where optical
  misses its cut-off.

## 2.2.0 (22 Dec 2026): bridges, tunnels, radar, older works, borrowed model, flag stability

### Method (engine 2.1.0)
- **Bridges, viaducts and tunnels from OpenStreetMap.** Before each run the app asks OpenStreetMap (overpass-api.de) for
  bridge and tunnel ways along the road. A way counts for a segment when it lies within 25 m and runs the same way, so
  a flyover across the road does not count. A segment on a tunnel for half its length or more is **not observable**
  and gets no phase. The answer is kept with the project; set `osmStructures: false` in `config.js` to switch this off.
- **Radar (Sentinel-1) on bridge and viaduct segments** (thesis variant C). There a segment counts as changed if optical
  OR radar flags it. Each sensor gets half the false-alarm budget (2.5 % of control segments). Radar shows that works
  happened, not their stage, so such segments are shown as "works seen by radar". Radar is fetched only when the road
  has bridges or viaducts; the Earth Engine script exports it as a second task (`_S1`). On the thesis sites the radar
  evidence equals the thesis values per segment, and variant C reproduces the thesis at all 12 comparable sites.
- **Top-of-atmosphere images from 2016** (Options, Images) for works that began before 2021. The water screen of such
  a project is decided on the 2019 surface-reflectance images of the same segments, because top-of-atmosphere images
  over-flag water. The script exports this as a third task (`_SR2019`). Surface-reflectance project keys are
  unchanged, so published tables still match.
- **Borrowed model** for sites that cannot train their own. The same three classifiers are trained on the automatic
  labels of the 15 thesis sites (`py/engine/pooled_training.csv.gz`). The model is used only with the site's own
  cut-off, and the result is labelled **weak evidence**. With no control line it is not used at all. Thesis checks are
  reproduced: GAIL pipeline 3.3 % (controls 5.0 %); Blue Line 5.5 % (controls 6.9-7.2 %).
- **Flag stability** per segment: the share of 200 cut-offs, each set on control lines resampled in 1 km blocks, under
  which the segment still counts as changed. It is shown in the map tooltip and in `progress_by_chainage.csv`.
- **Ganga table not published.** The thesis export for the Ganga example cannot stand in for an app table: its road
  matches the app's segments within 1 m, but its control lines were drawn with a different offset routine (up to 350 m
  apart, 203 and 197 segments instead of 200). The app's own Earth Engine script for the example is needed (TESTING.md
  step 5).
- **Split exports no longer depend on file order.** Two files reporting the same segment at their join are averaged.
  Before, "the last row" was kept, and NH-130CD 125 km gave 89.4 % or 89.8 % depending on upload order.

### App
- Legend, strip, bars and packages show "works seen by radar". The strip marks bridges and tunnels. The "How sure is
  this?" panel gets a "Bridges, tunnels" row and says when the model is borrowed.
- Exports and imports carry the radar table and the OpenStreetMap answer.
- Tests: 45 engine tests and 30 interface checks. New ones cover OpenStreetMap shares, radar, the end-to-end path with
  radar and structures, top-of-atmosphere projects, the borrowed model and flag stability.

## 2.1.0 (14 Dec 2026): ALGEL-C v2 and a sturdier app

### Method (engine 2.0.0)
- **Water screen** on the control lines: segments that were permanent water or river sand in the baseline years are
  left out (thesis round-2 rule). Road segments over water are listed as likely bridges.
- **Site cut-off** from the control lines: per-index cut-offs so that at most 5 % of control segments stay flagged.
  The false-alarm rate is estimated on a control line that did not set them (2-fold). On the thesis Ganga export the
  result is the thesis value exactly: control land 18 % before the cut-off, 5.2 % after (held out).
- **Phase rule v2:** surfaced once the water index rises above the segment's own earthwork seasons by more than
  untouched land varies; phases never go backwards. NH-130CD km 40-60: 91.5 % surfaced in 2025 (old rule 83 %).
- **Too little clear data:** segments with fewer than 20 clear baseline months get no phase.
- **No model:** with too few examples to train, the app now says so ("this does not mean nothing was built") instead of
  reporting "no construction evidence".
- **Baseline checks:** impossible baselines are refused with a plain reason. A warning appears when the road already
  differs from its own baseline inside the baseline years (works began earlier).
- The slow per-segment step is vectorised: about 25 times faster, with identical output (checked step by step).
- Every result carries the engine version, the settings and a data-quality block (`method_and_quality.json`).

### Reported progress
- Stage words are read in the right order. "Earthwork completed", "GSB completed" and "BC pending" were read as
  *surfaced*; they are now earthwork, earthwork and earthwork. Partial work is read as the stage before. Approvals,
  land acquisition, structures and bare percentages are skipped and listed.
- Rows outside the monitored chainage, or dated before the first season after the baseline, are listed instead of
  silently dropped.
- "Red flags" are replaced by graded findings:
  - **not consistent (no works seen):** the report claims earthwork or more, but no works are seen;
  - **check (phase behind):** works are seen, but at an earlier phase than reported.

### Inputs
- Earth Engine exports carry a project key; an export made for another alignment is refused. Before this, any export
  with the same chainage was accepted (the published NH-130CD table matched the Ganga example's chainage when km 40
  was set as the start).
- Clear messages for polygons, points and swapped latitude/longitude. A warning appears when part of the file does not
  join the main line and is not analysed.
- Control lines must be 500-5000 m from the road.
- Excel progress reports load the Excel reader when needed.

### App
- **"How sure is this?"** panel: method, baseline, model, control lines, false alarms, phase rule, clear views,
  warnings and cautions.
- **Example button** (NH-130CD km 40-60, published table, made-up report clearly marked); it never asks for sign-in.
- **Export / Import** of a project as one file. The app asks the browser to keep its data and shows the storage used.
- **Earth Engine fetch saves months as they arrive;** a failure keeps what was fetched, and Update fetches the rest.
- A visible banner when the engine cannot start (for example, cdn.jsdelivr.net blocked on the network).
- Projects made with the earlier method open with a banner asking to re-run them (Update).
- No default Cloud project is pre-filled for visitors. Optional read-only Earth Engine scope (`eeReadOnlyScope`).
- Map drawn with a canvas renderer (faster on long corridors). Segments with no phase are shown as "not assessed".
- Tests: engine (pytest) and an end-to-end interface test; `run_local.bat`; `TESTING.md`.

## 2.0 (Nov 2026)
- Static GitHub Pages app with Pyodide engine, Earth Engine sign-in, projects in IndexedDB.
