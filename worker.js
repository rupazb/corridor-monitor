// Corridor Monitor: ALGEL-C engine in a web worker (Python via Pyodide). Nothing leaves the browser.
const PYODIDE_VERSIONS = ["314.0.7", "0.29.5"];
// (no file starting with "_" is fetched: GitHub Pages hides such files unless .nojekyll is present)
const ENGINE_FILES = ["engine/alignment.py", "engine/imagery.py", "engine/algelc.py", "engine/radar.py",
                      "engine/structures.py", "engine/report.py", "web_api.py"];
const DATA_FILES = ["engine/pooled_training.csv.gz"];   // binary: the fallback model's training labels (thesis sites)
const BASE = new URL("./", self.location);
let py = null, api = null, ver = null, stage2 = null;
const status = (stage, msg) => self.postMessage({ type: "status", stage, msg });

async function boot() {
  let mod = null;
  for (const v of PYODIDE_VERSIONS) {
    try { mod = await import(`https://cdn.jsdelivr.net/pyodide/v${v}/full/pyodide.mjs`); ver = v; break; }
    catch (e) { /* try the next version */ }
  }
  if (!mod) throw new Error("Python (Pyodide) could not be loaded from cdn.jsdelivr.net");
  status("loading", "Python");
  py = await mod.loadPyodide({ indexURL: `https://cdn.jsdelivr.net/pyodide/v${ver}/full/` });
  await py.loadPackage(["numpy", "pandas"]);
  py.FS.mkdirTree("/home/pyodide/cm/engine");
  py.FS.mkdirTree("/home/pyodide/in");
  py.FS.writeFile("/home/pyodide/cm/engine/__init__.py", "");
  for (const f of ENGINE_FILES) {
    const r = await fetch(new URL("py/" + f, BASE), { cache: "no-cache" });
    if (!r.ok) throw new Error("missing py/" + f);
    py.FS.writeFile("/home/pyodide/cm/" + f, await r.text());
  }
  for (const f of DATA_FILES) {
    const r = await fetch(new URL("py/" + f, BASE), { cache: "no-cache" });
    if (r.ok) py.FS.writeFile("/home/pyodide/cm/" + f, new Uint8Array(await r.arrayBuffer()));   // optional: no fallback without it
  }
  py.runPython("import sys; sys.path.insert(0, '/home/pyodide/cm')");
  api = py.pyimport("web_api");
  status("ready1", "scikit-learn");
  stage2 = py.loadPackage(["scikit-learn"]).then(() => {
    py.runPython("import sklearn, scipy, engine.algelc, engine.report");
    status("ready2", `Pyodide ${ver}`);
  });
  stage2.catch(e => status("error", e.message));
}
const stage1 = boot();
stage1.catch(e => status("error", e.message));

// Excel reader for reported-progress files, loaded only when an .xlsx file is used
let excel = null;
function loadExcelReader() {
  if (!excel) {
    excel = py.loadPackage(["openpyxl"]).catch(async () => {
      await py.loadPackage(["micropip"]);
      await py.runPythonAsync("import micropip\nawait micropip.install('openpyxl')");
    }).catch(() => { excel = null; throw new Error("the Excel reader could not be loaded; save the reported progress as CSV and load that"); });
  }
  return excel;
}

let n = 0;
function put(name, buf) {
  const p = `/home/pyodide/in/${++n}_${name.replace(/[^A-Za-z0-9._-]/g, "_")}`;
  py.FS.writeFile(p, new Uint8Array(buf));
  return p;
}
function cleanup() {
  for (const f of py.FS.readdir("/home/pyodide/in")) if (f !== "." && f !== "..") py.FS.unlink("/home/pyodide/in/" + f);
}
function cleanError(e) {
  const lines = String((e && e.message) || e).trim().split("\n").filter(Boolean);
  return (lines[lines.length - 1] || "error").replace(/^\w+(Error|Exception): /, "");
}

self.onmessage = async (ev) => {
  const m = ev.data, id = m.id;
  const reply = (value) => self.postMessage({ type: "done", id, ok: true, value });
  try {
    await stage1;
    if (m.cmd === "prepare") {
      reply(JSON.parse(api.prepare(put(m.filename, m.bytes), m.filename, JSON.stringify(m.opts || {}))));
    } else if (m.cmd === "info") {
      reply(JSON.parse(api.engine_info()));
    } else if (m.cmd === "script") {
      reply(api.gee_script(m.prepId, m.name || ""));
    } else if (m.cmd === "structures") {
      reply(JSON.parse(api.set_structures(m.prepId, m.text || "")));
    } else if (m.cmd === "months") {
      reply(JSON.parse(api.table_months(py.toPy(m.tables.map(t => put(t.name, t.bytes))))));
    } else if (m.cmd === "run") {
      await stage2;
      const tables = m.tables.map(t => put(t.name, t.bytes));
      if (m.reported && /\.xlsx?$/i.test(m.reported.name)) await loadExcelReader();
      const rep = m.reported ? put(m.reported.name, m.reported.bytes) : null;
      const out = api.run.callKwargs(m.prepId, JSON.stringify(m.opts || {}), py.toPy(tables), {
        reported_path: rep,
        log: (msg) => self.postMessage({ type: "log", id, msg: String(msg) }),
        progress: (f) => self.postMessage({ type: "log", id, progress: Number(f) }),
      });
      reply(JSON.parse(out));
    } else {
      throw new Error("unknown command " + m.cmd);
    }
  } catch (e) {
    self.postMessage({ type: "done", id, ok: false, error: cleanError(e) });
  } finally {
    try { if (py) cleanup(); } catch (e) { /* ignore */ }
  }
};
