# Corridor Monitor

Construction progress for any highway project, from free satellite imagery and without training labels.
Upload an alignment and get, for every 100 m segment and every dry season since 2019, whether the land was
cleared, under earthwork or surfaced, when works began, how the control lines 1.5 km either side behaved, and
where reported progress runs ahead of what the satellite sees.

The method is **ALGEL-C** ("ALGEL for corridors") from the M.Tech thesis *Extending ALGEL to infrastructure
change detection* (Rupaz Bhadra, RCGSIDM, IIT Kharagpur; guide Prof. Bharath H Aithal).

![Architecture](docs/architecture.png)

## How it works

- **The site is static.** GitHub Pages serves the files. The browser does all the work and nothing you add is uploaded.
- **Projects.** Each project holds its alignment, options, satellite table and last result. Projects are kept in
  the browser (IndexedDB).
  - **Update** fetches only the months added since the last run, then re-runs the analysis.
- **Satellite data** are monthly Sentinel-2 medians per 100 m segment, for the corridor (±30 m) and a background
  ring (150-400 m). They come from one of three places:
  1. **Earth Engine, live.** Sign in with Google when the site asks. The browser runs the same recipe as the thesis
     exports, using your Earth Engine account and Cloud project.
  2. **Earth Engine script + Load export.** The app writes a Code Editor script for the alignment. Run it at
     code.earthengine.google.com and load the CSV it exports.
  3. **Tables published with the site** in `data/`, added with `tools/add_table.py`. They are used automatically
     when the same alignment and options are uploaded.
- **Analysis.** `worker.js` loads Python (Pyodide) and runs the thesis engine in `py/engine`, using numpy, pandas
  and scikit-learn. The steps are:
  - 100 m segments and control lines;
  - contrast and robust z against 2019-21;
  - FCM self-labels with the null anchor;
  - Gi* along the chainage;
  - a KNN + RF + SVM vote;
  - the report.

  The first visit downloads about 40 MB of Python, which the browser then caches. An analysis of 20 km takes
  under a minute.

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
4. Put the client ID in `config.js` (`eeClientId`). Optionally set `eeProject`, the default Cloud project ID.
5. Each user signs in with their own Google account. The site asks for this when it opens, and again when an analysis
   needs satellite data or the session (about an hour) runs out. One click on **Sign in with Google** opens Google's
   window; browsers block that window unless it comes from a click. The Cloud project ID entered there must be
   registered for Earth Engine, and the user must have access to it.

Without a client ID the sign-in is hidden, and the Earth Engine script + Load export route still works.

## Run it locally

Run `python -m http.server 8000` in this folder, then open http://localhost:8000.

## Folders

| Path | What |
|---|---|
| `index.html`, `assets/app.css`, `assets/app.js` | interface, projects, map and charts |
| `assets/ee.js`, `assets/ee/ee_api_js.js` | Earth Engine sign-in and the monthly table (Earth Engine JS client, Apache-2.0) |
| `worker.js`, `py/web_api.py`, `py/engine/` | the ALGEL-C engine in Pyodide |
| `config.js` | Earth Engine client ID and default project |
| `data/` | published satellite tables (`tables.json`) |
| `tools/add_table.py` | publishes a table for an alignment |
| `examples/` | sample alignments and a reported-progress template |

## Sources and licences

- **Sentinel-2:** Copernicus Sentinel data (ESA), via Google Earth Engine (`COPERNICUS/S2_SR_HARMONIZED`, Cloud Score+).
- **Sample alignments:** © OpenStreetMap contributors, ODbL.
- **Base maps:** Esri World Imagery and OpenStreetMap tiles.
- **Libraries:**
  - Leaflet (BSD-2-Clause);
  - Earth Engine JS client (Apache-2.0);
  - Pyodide (MPL-2.0).
- `examples/ganga_expressway/HYPOTHETICAL_reported_progress_km0-20.csv` is made up for demonstration.
- Results come from a research prototype. They show where to look first; they do not replace a site inspection.
