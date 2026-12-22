# Checks to do in a real browser

The engine and the interface are tested automatically (`tests/`), but two things can only be checked in your own
browser: Python (Pyodide) loading from cdn.jsdelivr.net, and Google / Earth Engine sign-in. Run `run_local.bat`, open
http://localhost:8000 in Chrome or Edge, and tick these off. About 15 minutes.

1. **Engine starts.** The sidebar shows *Engine · v2.2.0* and **READY** within a minute (first visit downloads
   about 40 MB).
2. **Example.** Press *Try the example: NH-130CD km 40-60*, then *Analyse*:
   - no sign-in window opens;
   - the results show about 95 % road segments changed, about 0.5 % control land flagged, about 91 % surfaced in 2025;
   - the panel *How sure is this?* says **solid**;
   - the report card is marked *made-up example report* and shows 1 not consistent and 2 to check.
3. **Export / import.** *Export* saves a `.cmproj.json` file. *Delete* the project (press twice). *Import project* with the
   file: the project comes back.
4. **Sign-in.** *Sign in with Google*, enter your Cloud project registered for Earth Engine. The sidebar shows
   *connected* with your account.
5. **Live fetch.** *New project* with `examples/ganga_expressway/ganga_expressway_km0-20.geojson`, *Analyse*:
   - months are fetched and saved as they arrive (the log says so);
   - the result appears;
   - afterwards *Export* the project, so the Ganga table can be published with the site (ask Claude to add it with
     `tools/add_table.py`).
6. **Interrupted fetch.** On a new project, close the tab halfway through the fetch, reopen and press *Analyse* again.
   It should fetch only the missing months.
7. **Excel report.** Load an `.xlsx` report (columns from_km, to_km, stage, report_date) under *Options*. It is read,
   or you get a clear message to save it as CSV.
8. **Old projects.** A project made before this version shows the yellow *earlier method* banner. *Update* re-runs it.
9. **Optional: read-only scope.** Set `eeReadOnlyScope: true` in `config.js`, reload, sign in again and repeat step 5.
   If it works, keep it: the consent screen is milder.

If anything fails, copy the message from the run log or the browser console (F12) and send it to Claude.
10. **Bridges and radar, live.** New project with an alignment that has a mapped viaduct (for example the Dwarka
    Expressway from OpenStreetMap), signed in. *Analyse*:
    - the log says "asking OpenStreetMap" and then how many segments are on a bridge or viaduct;
    - it then fetches Sentinel-1 radar;
    - the result shows "works seen by radar" in the legend;
    - if radar found works that optical missed, the "Bridges, tunnels" row of "How sure is this?" says on how many
      segments the stage comes from optical after radar, and those segments' map tooltips say so too.
11. **Top-of-atmosphere project, live.** Same alignment, *Options*, *Images: top-of-atmosphere*, baseline ends 2018,
    *Analyse*:
    - months from 2016 are fetched, plus the 2019 surface-reflectance months for the water screen;
    - the "How sure is this?" panel shows the result.
