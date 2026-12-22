# Corridor Monitor

Construction progress for any highway project, from free satellite imagery and without training labels.
Upload an alignment and get, for every 100 m segment and every dry season since 2019 (since 2016 with top-of-atmosphere
images):

- whether the land was cleared, under earthwork or surfaced;
- when works began;
- how often the control lines (land 1.5 km either side where nothing was built) are flagged;
- where a progress report claims more than the satellite sees.

Every result comes with a **"How sure is this?"** panel: the data coverage, the false-alarm rate measured on control
land, whether a model could be trained, and the method version.

The method is **ALGEL-C** ("ALGEL for corridors") from the M.Tech thesis *Extending ALGEL to infrastructure
change detection* (Rupaz Bhadra, RCGSIDM, IIT Kharagpur; guide Prof. Bharath H Aithal). This version runs
**ALGEL-C v2 (December 2026)**, engine 2.2.0; see `CHANGELOG.md`.

![Architecture](docs/architecture.png)

## Try it

- **Hosted:** open the GitHub Pages site and press **Try the example: NH-130CD km 40-60**. It uses the satellite table
  published with the site, so no sign-in is needed. The progress report attached to the example is made up, and the
  app says so.
- **On your computer:** double-click `run_local.bat` (Windows), or run `python -m http.server 8000` in this folder and
  open http://localhost:8000.

## How it works

- **The site is static.** GitHub Pages serves the files. The browser does all the work and nothing you add is uploaded.
  Three outside services are contacted, each for one job:
  - Google Earth Engine, with your sign-in, for satellite data;
  - OpenStreetMap (overpass-api.de) for bridges and tunnels: only the road's bounding box is sent, and
    `osmStructures: false` in `config.js` switches this off;
  - cdn.jsdelivr.net, for Python (Pyodide).
- **Projects** are kept in the browser (IndexedDB). Each holds its alignment, options, satellite table and last result.
  - **Update** fetches only the months added since the last run, then re-runs the analysis.
  - **Export** saves a project, its satellite table and results as one `.cmproj.json` file; **Import project** opens it
    in any browser. Browsers can clear site data, so export projects you want to keep.
  - **Delete** removes the project. If no other project uses its satellite table, the app asks whether to clear that too.
- **Satellite data** are monthly Sentinel-2 medians per 100 m segment, for the corridor (±30 m) and a background
  ring (150-400 m).
  - **Images:** surface reflectance from 2019 by default. Under *Options*, *Images* you can choose top-of-atmosphere
    images from 2016, for works that began before 2021. Such a project also needs the 2019 surface-reflectance
    months, and its water screen is decided on them.
  - **Radar:** where the road has bridges or viaducts, monthly Sentinel-1 radar (VV and VH) is added.

  The data come from one of three places:
  1. **Earth Engine, live.** Sign in with Google. The browser runs the same recipe as the thesis exports, using
     your own Earth Engine account and Cloud project. Months are saved as they arrive, so an interrupted fetch
     resumes where it stopped.
  2. **Earth Engine script + Load export.** The app writes a Code Editor script for the alignment. Run it at
     code.earthengine.google.com and load the CSV files it exports:
     - the main table;
     - `_S1`, the radar table, if the road has bridges;
     - `_SR2019`, for a top-of-atmosphere project.

     Each export carries a project key, and the app refuses an export made for a different alignment. Files from older
     scripts have no key. For those the app shows the km range and asks before it saves anything.
  3. **Tables published with the site** in `data/`, added with `tools/add_table.py`. They are used automatically
     when the same alignment and options are uploaded.
- **Analysis.** `worker.js` loads Python (Pyodide) and runs the engine in `py/engine` (numpy, pandas,
  scikit-learn):
  1. 100 m segments and control lines;
  2. **water screen:** control segments that were permanent water or river sand before works are left out;
  3. contrast with the background ring, and a robust z-score against each segment's own baseline years;
  4. automatic labels (FCM with the null anchor), Gi* along the chainage, and a KNN + RF + SVM vote;
  5. **site cut-off:** each index gets a cut-off from the control lines, so that at most 5 % of control segments stay
     flagged. The false-alarm rate is estimated on a control line that did not set the cut-off;
  6. **phase rule v2:** a segment counts as surfaced once its water index rises above its own earthwork seasons by more
     than untouched land varies, and phases never go backwards;
  7. segments with fewer than 20 clear baseline months get no phase;
  8. **bridges, viaducts and tunnels** (OpenStreetMap):
     - on bridge and viaduct segments, a segment counts as changed if optical OR radar flags it, each kept to half
       the false-alarm budget;
     - radar shows that works happened, not their stage. Where radar flags a segment and optical does not, the stage
       is read from ALGEL-C's own optical flags from the season radar saw the change (stage rule S2, engine 2.2.0);
     - tunnel segments are not observable and get no phase;
  9. **borrowed model:** a site that cannot train its own model gets one trained on the 15 thesis sites. It is used
     only with the site's own cut-off and labelled *weak evidence*;
  10. **flag stability:** for each segment, the share of 200 resampled cut-offs that still flag it.

  The first visit downloads about 40 MB of Python, which the browser then caches. 20 km takes a few seconds.
- **Reported progress** (CSV or Excel: `from_km, to_km, stage, report_date`; see `examples/reported_progress_TEMPLATE.csv`)
  is read conservatively. "Earthwork completed" is read as earthwork. "BC pending", "in progress" or "80 %" are read
  as the stage before. Approvals, land acquisition and structures are skipped. Two kinds of finding:
  - **Not consistent:** the report says earthwork or more, but the satellite sees no works at all.
  - **Check:** works are seen, but at an earlier phase than reported.

  Neither is proof on its own.

## Limits

- 10 m pixels:
  - Works narrower than about 20 m (widening, service roads) are often missed.
  - So are works under an existing road (metro viaducts).
  - Optical images see little over water. Radar helps on mapped bridges, but it says that works happened, not their
    stage.
- The phase is a fair estimate, not a certificate (57 % right on the thesis benchmark; 69 % where the road has its own
  earthwork and surfaced looks).
- The baseline needs two years of images **before works began**:
  - surface-reflectance images start in 2019;
  - top-of-atmosphere images start in 2016, so the earliest possible baseline is 2016-2017.
- Bridges and tunnels are only as good as OpenStreetMap. An unmapped viaduct is judged by optical alone.
- One project covers up to 150 km. Split longer corridors.
- Results come from a research prototype. They show where to look first; they do not replace a site inspection.

## Publish on GitHub Pages

1. Put the contents of this folder at the root of a repository and push. `index.html` must be at the top level.
2. On GitHub, go to **Settings > Pages**:
   - set *Source* to **Deploy from a branch**;
   - set *Branch* to **main**, folder **/ (root)**;
   - click **Save**.
3. The site appears at `https://<user>.github.io/<repo>/`.

## Earth Engine sign-in (one-time setup by the site owner)

1. In Google Cloud Console, open a project that is registered for Earth Engine.
2. Set up the consent screen in **APIs & Services > OAuth consent screen**:
   - user type *External*;
   - add yourself, and anyone who will use the site, as test users.
3. Create the client in **APIs & Services > Credentials > Create credentials > OAuth client ID**:
   - application type *Web application*;
   - under *Authorised JavaScript origins*, add `https://<user>.github.io` and, for local tests, `http://localhost:8000`.
4. Put the client ID in `config.js` (`eeClientId`). Leave `eeProject` empty: each visitor uses their own Cloud project.
5. Each user signs in with their own Google account and their own Cloud project registered for Earth Engine.

Good to know:

- While the consent screen is in **Testing**, only the listed test users (up to 100) can sign in, and Google asks
  them again after 7 days.
- To open the site to everyone, the app must pass Google's verification for the Earth Engine scopes.
- `eeReadOnlyScope: true` in `config.js` asks only for read-only Earth Engine access, which gives a milder consent
  screen. Try it once with your own account before switching it on.
- Earth Engine is free for research, teaching and non-profit use. Commercial or operational government use needs a
  paid Earth Engine plan.

Without a client ID the sign-in is hidden, and the Earth Engine script + Load export route still works.

## Tests

- **Engine:** `pip install numpy pandas scikit-learn pytest openpyxl`, then `python -m pytest tests -q`.
  - Golden numbers on the published NH-130CD table.
  - The water screen, site cut-off, phase rule, baseline checks, report reading, alignment checks and project keys.
  - OpenStreetMap shares, radar, the bridges and radar path end to end, top-of-atmosphere projects, the borrowed model,
    flag stability, order-independent merging of split exports, and the bridge stage rule.
- **Interface:**
  1. `python tests/ui_server.py 8766` starts the site with the engine running natively.
  2. Then `node tests/ui_test.js http://127.0.0.1:8766 tests/out` (needs Playwright) clicks through the example,
     export and import, bad inputs, top-of-atmosphere options, bridges and radar (OpenStreetMap answer mocked), exports
     without a project key, deleting a project and its table, an old project, and a phone-width check.
- **In a real browser:** `TESTING.md` lists the checks that need Pyodide and a Google sign-in.
- **On GitHub:** `.github/workflows/tests.yml` runs the engine and interface tests on every push and pull request. The
  result is on the repository's *Actions* page. It only reports: GitHub Pages publishes `main` without waiting for it,
  so run the tests before a push too.

## Folders

| Path | What |
|---|---|
| `index.html`, `assets/app.css`, `assets/app.js` | interface, projects, map and charts |
| `assets/ee.js`, `assets/ee/ee_api_js.js` | Earth Engine sign-in and the monthly table (Earth Engine JS client, Apache-2.0) |
| `worker.js`, `py/web_api.py`, `py/engine/` | the ALGEL-C engine in Pyodide (`radar.py`, `structures.py`, `pooled_training.csv.gz` for radar, OpenStreetMap structures and the borrowed model) |
| `config.js` | Earth Engine client ID and sign-in options |
| `data/` | published satellite tables (`tables.json`) |
| `tools/add_table.py` | publishes a table for an alignment |
| `examples/` | sample alignments, a reported-progress template, made-up example reports |
| `tests/` | engine tests, interface test and its test server |
| `run_local.bat` | runs the site on this computer |

## Sources and licences

- **Sentinel-2 and Sentinel-1:** Copernicus Sentinel data (ESA), via Google Earth Engine
  (`COPERNICUS/S2_SR_HARMONIZED`, `COPERNICUS/S2_HARMONIZED`, Cloud Score+, `COPERNICUS/S1_GRD`).
- **Bridges and tunnels:** © OpenStreetMap contributors, ODbL, via the Overpass API.
- **Sample alignments:** © OpenStreetMap contributors, ODbL.
- **Base maps:** Esri World Imagery and OpenStreetMap tiles. Both are fine for a research prototype. A product needs a
  map provider whose terms cover it: OpenStreetMap's own tile servers have no guarantee, and Esri's free use needs a
  developer account and no revenue.
- **Libraries:**
  - Leaflet (BSD-2-Clause);
  - Earth Engine JS client (Apache-2.0);
  - Pyodide (MPL-2.0).
- `examples/*/HYPOTHETICAL_*.csv` are made up for demonstration.
- This repository has no licence file yet. Until one is added, all rights are reserved.
