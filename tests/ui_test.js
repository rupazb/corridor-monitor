// End-to-end UI test: real interface + real engine (natively, via tests/ui_server.py). Usage:
//   node tests/ui_test.js http://127.0.0.1:8766 OUTDIR [legacy_project.json]
const { chromium } = require("playwright");
const fs = require("fs"), path = require("path");
const [BASE, OUT, LEGACY] = process.argv.slice(2);
const results = []; const ok = (name, cond, extra = "") => { results.push([cond ? "PASS" : "FAIL", name, extra]); };
const idbTable = (p, key) => p.evaluate((key) => new Promise((ok) => {
  const r = indexedDB.open("corridor-monitor");
  r.onsuccess = () => { const q = r.result.transaction("tables").objectStore("tables").get(key);
    q.onsuccess = () => ok(q.result ? { parts: q.result.parts.length, radarParts: q.result.parts.filter((x) => x.radar).length, osm: !!q.result.osm } : null); };
}), key);
(async () => {
  const b = await chromium.launch();
  const ctx = await b.newContext({ viewport: { width: 1360, height: 900 }, acceptDownloads: true });
  const p = await ctx.newPage();
  const errors = [];
  p.on("pageerror", (e) => errors.push("pageerror: " + e.message));
  p.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource|ERR_|net::/.test(m.text())) errors.push("console: " + m.text()); });
  await p.route("**/worker.js", (r) => r.fulfill({ contentType: "application/javascript", body: fs.readFileSync(path.join(__dirname, "stub_worker.js")) }));
  await p.route(/^https:\/\/(?!127\.0\.0\.1)/, (r) => r.abort());       // no outside hosts in the test
  await p.goto(BASE + "/", { waitUntil: "load" });
  await p.waitForFunction(() => document.querySelector("#engState").textContent.includes("ready"), null, { timeout: 15000 });
  await p.waitForFunction(() => document.querySelector("#engVer").textContent.length > 0, null, { timeout: 10000 }).catch(() => {});
  ok("engine ready and version shown", /v2\.\d+\.\d+/.test(await p.textContent("#engVer")), await p.textContent("#engVer"));
  ok("no sign-in dialog when Google is unreachable", !(await p.evaluate(() => document.getElementById("eeDlg").open)));

  // 1. example run
  await p.click("#demoBtn");
  await p.waitForFunction(() => document.querySelector("#prepChips").textContent.includes("segments"), null, { timeout: 30000 });
  ok("example prepared with published table", (await p.textContent("#prepChips")).includes("published with the site"), await p.textContent("#prepChips"));
  ok("made-up report flagged as made up", (await p.textContent("#prepNotes")).includes("made-up"));
  await p.click("#runBtn");
  await p.waitForFunction(() => !document.querySelector("#results").classList.contains("hidden"), null, { timeout: 120000 });
  const tiles = await p.textContent("#tiles");
  ok("tiles show road change and control false alarms", /road segments changed/.test(tiles) && /control land flagged/.test(tiles), tiles.replace(/\s+/g, " ").slice(0, 200));
  ok("trust card shown with a level", /solid|use with care|weak/.test(await p.textContent("#trustPill")), await p.textContent("#trustPill"));
  ok("trust card names method v2", (await p.textContent("#trust")).includes("ALGEL-C v2"));
  const rep = await p.textContent("#repCard");
  ok("report card graded and marked as made-up", /made-up example report/.test(rep) && /(not consistent|to check)/.test(rep), (await p.textContent("#repPills")));
  ok("no legacy banner on a v2 result", await p.evaluate(() => document.getElementById("legacy").classList.contains("hidden")));
  const dl = await p.textContent("#dl");
  ok("downloads include method_and_quality.json", dl.includes("method_and_quality.json"), dl.replace(/\s+/g, " "));
  await p.screenshot({ path: path.join(OUT, "ui_result.png"), fullPage: true });

  // 2. export, delete, import
  const [down] = await Promise.all([p.waitForEvent("download"), p.click("#expBtn")]);
  const file = path.join(OUT, await down.suggestedFilename()); await down.saveAs(file);
  const exp = JSON.parse(fs.readFileSync(file, "utf8"));
  ok("export holds project and satellite table", exp.format === "corridor-monitor-project" && exp.project && exp.project.result && (exp.table === null || exp.table.parts !== undefined), `${(fs.statSync(file).size / 1e6).toFixed(1)} MB`);
  await p.click("#delBtn"); await p.click("#delBtn");
  await p.waitForFunction(() => document.querySelector("#title").textContent === "New project");
  ok("project deleted", (await p.textContent("#projList")).includes("None yet"));
  await p.setInputFiles("#impFile", file);
  await p.waitForFunction(() => document.querySelector("#title").textContent.includes("example"), null, { timeout: 20000 });
  ok("project imported and opened", (await p.textContent("#title")).includes("NH-130CD"));

  // 3. Update an imported project (re-run from the stored inputs)
  await p.click("#updBtn");
  await p.waitForTimeout(800);
  if (await p.evaluate(() => document.getElementById("eeDlg").open)) await p.click("#eeDlgSkip");
  await p.waitForFunction(() => document.querySelector("#runTitle").textContent === "Done" || document.querySelector("#runTitle").textContent === "Stopped", null, { timeout: 120000 });
  ok("Update re-runs the project", (await p.textContent("#runTitle")) === "Done", await p.textContent("#runLog").then((t) => t.slice(-160)));

  // 4. bad inputs
  const upload = async (name, obj) => { const f = path.join(OUT, name); fs.writeFileSync(f, JSON.stringify(obj)); await p.click("#newBtn"); await p.setInputFiles("#alnFile", f);
    await p.waitForFunction((n) => document.querySelector("#dropTitle").textContent === n && document.querySelector("#dropSub").textContent !== "…", name, { timeout: 20000 });
    return (await p.textContent("#prepNotes")).trim(); };
  const fc = (geoms) => ({ type: "FeatureCollection", features: geoms.map((g) => ({ type: "Feature", properties: {}, geometry: g })) });
  const line = (lon0, lat0, km) => Array.from({ length: 21 }, (_, i) => [lon0 + km * i / 20 / 108.6, lat0]);
  let t = await upload("poly.geojson", fc([{ type: "Polygon", coordinates: [[[77, 12], [77.1, 12], [77.1, 12.1], [77, 12]]] }]));
  ok("polygon explained", /polygons/.test(t), t.slice(0, 120));
  t = await upload("swapped.geojson", fc([{ type: "LineString", coordinates: line(77.5, 12.9, 10).map(([x, y]) => [y, x]) }]));
  ok("swapped coordinates caught", /wrong order/.test(t), t.slice(0, 120));
  t = await upload("parts.geojson", fc([{ type: "LineString", coordinates: line(77.5, 12.9, 10) }, { type: "LineString", coordinates: line(77.5 + 13 / 108.6, 12.9, 10) }]));
  ok("left-out part warned", /NOT analysed/.test(t), t.slice(0, 160));
  // baseline year too early
  await p.click("#demoBtn");
  await p.waitForFunction(() => document.querySelector("#prepChips").textContent.includes("segments"), null, { timeout: 30000 });
  await p.click("#setupCard details summary"); await p.fill("#baseEnd", "2019"); await p.click("#runBtn");
  await p.waitForFunction(() => document.querySelector("#runTitle").textContent.length > 0);
  ok("baseline 2019 refused with a reason", (await p.textContent("#runTitle")) === "Check the options" && /2020 or later/.test(await p.textContent("#runLog")), (await p.textContent("#runLog")).slice(0, 120));

  // 4b. top-of-atmosphere images: different project key, earlier baseline allowed, script exports the SR 2019 table too
  await p.click("#demoBtn");
  await p.waitForFunction(() => document.querySelector("#prepChips").textContent.includes("published with the site"), null, { timeout: 30000 });
  await p.evaluate(() => { document.querySelector("#setupCard details").open = true; });
  await p.selectOption("#imagery", "TOA");
  await p.waitForFunction(() => !document.querySelector("#prepChips").textContent.includes("published with the site"), null, { timeout: 20000 });
  ok("TOA images make a separate project (no published SR table)", true);
  const [sd] = await Promise.all([p.waitForEvent("download"), p.click("#scriptBtn")]);
  const js = fs.readFileSync(await sd.path(), "utf8");
  ok("TOA script uses top-of-atmosphere from 2016 and exports SR 2019", js.includes("COPERNICUS/S2_HARMONIZED") && js.includes("_SR2019") && js.includes("'2016-01-01'"));
  await p.fill("#baseEnd", "2018"); await p.click("#runBtn");
  await p.waitForFunction(() => document.querySelector("#runTitle").textContent.length > 0);
  await p.waitForTimeout(800);
  ok("baseline 2018 accepted with TOA images", (await p.textContent("#runTitle")) !== "Check the options", (await p.textContent("#runLog")).slice(0, 160));
  if (await p.evaluate(() => document.getElementById("eeDlg").open)) await p.click("#eeDlgSkip");
  await p.waitForFunction(() => ["Done", "Stopped", "No satellite data"].includes(document.querySelector("#runTitle").textContent), null, { timeout: 60000 });
  ok("TOA project without data asks for Earth Engine, then stops cleanly", (await p.textContent("#runTitle")) === "No satellite data", await p.textContent("#runTitle"));
  await p.selectOption("#imagery", "SR");

  // 5a. bridges and tunnels (OpenStreetMap answer mocked) and a radar export loaded with the optical table
  const fx = await (await fetch(BASE + "/api/fixture_bridges", { method: "POST", body: "{}" })).json();
  await p.route("https://overpass-api.de/**", (r) => r.fulfill({ contentType: "application/json", body: fx.value.osm }));
  await p.click("#demoBtn");
  await p.waitForFunction(() => document.querySelector("#prepChips").textContent.includes("segments"), null, { timeout: 30000 });
  await p.setInputFiles("#expFile", { name: "CM_example_S1.csv", mimeType: "text/csv", buffer: Buffer.from(fx.value.s1_csv) });
  await p.waitForTimeout(800);
  if (await p.evaluate(() => document.getElementById("eeDlg").open)) await p.click("#eeDlgSkip");
  await p.waitForFunction(() => ["Done", "Stopped"].includes(document.querySelector("#runTitle").textContent), null, { timeout: 120000 });
  const log5 = await p.textContent("#runLog");
  ok("OpenStreetMap bridges and tunnels marked", /OpenStreetMap: 2\d road segments on a bridge or viaduct, \d+ in a tunnel/.test(log5), log5.split("\n").filter((l) => /OpenStreetMap|radar|Stopped/.test(l)).join(" | ").slice(0, 220));
  await p.waitForFunction(() => !document.querySelector("#results").classList.contains("hidden"), null, { timeout: 30000 }).catch(() => {});
  const trust5 = await p.textContent("#trust");
  ok("trust panel reports bridges, tunnels and radar", /on a bridge or viaduct/.test(trust5) && /radar \(Sentinel-1\) used/.test(trust5), trust5.replace(/\s+/g, " ").match(/Bridges, tunnels.{0,200}/)?.[0] || "");
  ok("legend shows works seen by radar", (await p.textContent("#phaseLegend")).includes("Works seen by radar"));
  ok("strip marks bridges and tunnels", (await p.innerHTML("#strip")).includes("tunnel (not observable)") && (await p.innerHTML("#strip")).includes("bridge or viaduct (OpenStreetMap)"));
  ok("radar-found bridge gets its stage from optical (km 41.3)", (await p.innerHTML("#strip")).includes("radar found the works, stage read from optical flags") &&
     /on 1 segment, radar found the works and the stage comes from/.test(trust5), trust5.replace(/\s+/g, " ").match(/radar found.{0,80}/)?.[0] || "no trust text");
  const t5 = await idbTable(p, fx.value.key);
  ok("radar part and OpenStreetMap answer saved with the table", t5 && t5.radarParts >= 1 && t5.osm, JSON.stringify(t5));
  await p.screenshot({ path: path.join(OUT, "ui_bridges_radar.png"), fullPage: true });

  // 5b. exports without a project key: the file is the NH-130CD table, the project is another road
  const store = () => p.evaluate(() => new Promise((ok) => {
    const r = indexedDB.open("corridor-monitor");
    r.onsuccess = () => {
      const t = r.result.transaction(["tables", "projects"]), a = t.objectStore("tables").getAll(), c = t.objectStore("projects").getAll();
      t.oncomplete = () => { r.result.close(); ok({ tables: Object.fromEntries(a.result.map((x) => [x.key, x.parts.map((q) => q.source)])), projects: c.result.map((x) => ({ id: x.id, name: x.name, key: x.key })) }); };
    };
  }));
  const asked = () => p.evaluate(() => document.getElementById("askDlg").open);
  const settled = async () => {                                         // until the run has ended or the app asks something
    await p.waitForFunction(() => {
      if (document.getElementById("eeDlg").open) document.getElementById("eeDlgSkip").click();
      return document.getElementById("askDlg").open || (["Done", "Stopped"].includes(document.querySelector("#runTitle").textContent) && !document.getElementById("newBtn").disabled);
    }, null, { timeout: 120000 });
    return p.textContent("#runTitle");
  };
  const start = async (go) => { await p.evaluate(() => { document.querySelector("#runTitle").textContent = ""; }); await go(); return settled(); };
  const load = (file) => start(() => p.setInputFiles("#expFile", file));
  const otherRoad = async (ch0) => {
    await upload("other_road.geojson", fc([{ type: "LineString", coordinates: line(77.5, 12.9, 20) }]));
    await p.evaluate(() => { document.querySelector("#setupCard details").open = true; });
    await p.fill("#ch0", String(ch0)); await p.press("#ch0", "Tab");
    await p.waitForFunction((c) => document.querySelector("#prepChips").textContent.includes(`chainage ${c}-`), ch0, { timeout: 20000 });
  };
  const table = fs.readFileSync(path.join(__dirname, "..", "data", "2b5039aefcedc60a.csv.gz"));
  const rows = require("zlib").gunzipSync(table).toString().trim().split("\n");
  const noKey = { name: "nh130cd_old.csv.gz", mimeType: "application/gzip", buffer: table };
  const withKey = (k) => ({ name: "with_key.csv", mimeType: "text/csv", buffer: Buffer.from(rows.map((r, i) => r + (i ? "," + k : ",key")).join("\n")) });
  const before = JSON.stringify(await store()), unchanged = async () => JSON.stringify(await store()) === before;

  await otherRoad(0);
  let title = await load(noKey), logB = await p.textContent("#runLog");
  ok("no key and other km numbers: refused, nothing saved", title === "Stopped" && !(await asked()) && /do not fit this project \(km 0-20\)/.test(logB) && (await unchanged()), logB.slice(0, 180));
  await otherRoad(40);
  await load(noKey);
  const askB = (await p.textContent("#askDlg")).replace(/\s+/g, " ");
  ok("no key but the same km numbers: the app asks before saving", (await asked()) && /nh130cd_old\.csv\.gz: km 40-60\. It covers \d+ of the \d+ segments/.test(askB) && (await unchanged()), askB.slice(0, 260));
  await p.screenshot({ path: path.join(OUT, "ui_ask_no_key.png") });
  await p.click("#askNo"); title = await settled();
  ok("answer no: nothing saved", title === "Stopped" && (await unchanged()), (await p.textContent("#runLog")).slice(-70));
  await load(noKey); await p.keyboard.press("Escape"); title = await settled();
  ok("Escape means no", title === "Stopped" && (await unchanged()));
  await load([withKey("0000000000000000")]);
  ok("key of another project: refused", !(await asked()) && /different alignment/.test(await p.textContent("#runLog")) && (await unchanged()));
  await load(noKey); await p.click("#askYes"); title = await settled();
  const other = (await store()).projects.find((x) => x.name === "other road"), parts = async () => (await store()).tables[other.key];
  ok("answer yes: loaded and marked as confirmed by the user", title === "Done" && !!other && (await parts()).join() === "Earth Engine export (no project key, confirmed by the user)", other && (await parts()).join());
  await p.click("#editBtn"); await p.waitForFunction(() => document.querySelector("#prepChips").textContent.includes("chainage 40-"), null, { timeout: 20000 });
  title = await load(withKey(other.key));
  ok("this project's own key: loaded without a question", title === "Done" && !(await asked()) && (await parts()).length === 2, title);

  // 5c. deleting a project: clearing its satellite table is offered only when no other project uses it
  const del = async (id) => {
    await p.click(`#projList a[data-id="${id}"]`); await p.waitForSelector(`#projList a.on[data-id="${id}"]`);
    await p.click("#delBtn"); await p.click("#delBtn"); await p.waitForSelector(`#projList a[data-id="${id}"]`, { state: "detached" }); await p.waitForTimeout(400);
  };
  await p.evaluate((id) => new Promise((ok) => {                        // a second project on the same road
    const r = indexedDB.open("corridor-monitor");
    r.onsuccess = () => { const t = r.result.transaction("projects", "readwrite"), o = t.objectStore("projects"), g = o.get(id); g.onsuccess = () => o.put({ ...g.result, id: "twin", name: "Twin" }); t.oncomplete = () => { r.result.close(); ok(); }; };
  }), other.id);
  await del(other.id);
  ok("table used by another project: kept, no question", !(await asked()) && (await parts())?.length === 2);
  await del("twin");
  const askC = (await p.textContent("#askDlg")).replace(/\s+/g, " ");
  ok("last project on the road: clearing its table is offered", (await asked()) && /93 months, \d+\.\d MB/.test(askC) && (await parts())?.length === 2, askC.slice(0, 200));
  await p.screenshot({ path: path.join(OUT, "ui_ask_clear.png") });
  await p.click("#askNo"); await p.waitForTimeout(300);
  ok("Keep it: the table stays", (await parts())?.length === 2);
  await otherRoad(40); title = await start(() => p.click("#runBtn"));
  ok("a kept table is used again for the same road", title === "Done" && !(await asked()), title);
  await del((await store()).projects.find((x) => x.key === other.key).id); await p.click("#askYes"); await p.waitForTimeout(300);
  ok("Clear it: only that table is removed", (await parts()) === undefined && Object.keys((await store()).tables).length === Object.keys(JSON.parse(before).tables).length);

  // 5. a project saved by the old app still opens, with the re-run banner
  if (LEGACY) {
    const rec = JSON.parse(fs.readFileSync(LEGACY, "utf8"));
    await p.evaluate(async (rec) => {
      const unb = (o) => { const bin = atob(o.b64); const u = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i); return { name: o.name, bytes: u.buffer }; };
      rec.alignment = unb(rec.alignment); rec.reported = unb(rec.reported);
      await new Promise((ok, no) => { const r = indexedDB.open("corridor-monitor"); r.onsuccess = () => { const t = r.result.transaction("projects", "readwrite"); t.objectStore("projects").put(rec); t.oncomplete = ok; t.onerror = no; }; });
    }, rec);
    await p.reload(); await p.waitForFunction(() => document.querySelector("#engState").textContent.includes("ready"));
    await p.click('#projList a[data-id="legacy-1"]');
    await p.waitForFunction(() => document.querySelector("#title").textContent.includes("Old project"));
    ok("old project opens with the re-run banner", !(await p.evaluate(() => document.getElementById("legacy").classList.contains("hidden"))) && (await p.textContent("#legacy")).includes("earlier method"));
    ok("old project report card renders", (await p.textContent("#repCard")).includes("Old method"));
    await p.screenshot({ path: path.join(OUT, "ui_legacy.png"), fullPage: false });
  }
  // 6. phone width
  const m = await ctx.newPage(); await m.setViewportSize({ width: 390, height: 844 });
  await m.route("**/worker.js", (r) => r.fulfill({ contentType: "application/javascript", body: fs.readFileSync(path.join(__dirname, "stub_worker.js")) }));
  await m.route(/^https:\/\/(?!127\.0\.0\.1)/, (r) => r.abort());
  await m.goto(BASE + "/"); await m.waitForTimeout(1500);
  const overflow = await m.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
  ok("no sideways scrolling at phone width (start page)", !overflow);
  ok("no script errors", errors.length === 0, errors.slice(0, 5).join(" | "));
  await b.close();
  for (const r of results) console.log(r.join("  "));
  const failed = results.some((r) => r[0] === "FAIL");
  console.log(failed ? "SOME TESTS FAILED" : "ALL UI TESTS PASSED");
  if (failed) process.exitCode = 1;       // so that an automatic run is marked as failed
})().catch((e) => { console.error("UI test crashed:", e); for (const r of results) console.log(r.join("  ")); process.exit(1); });
