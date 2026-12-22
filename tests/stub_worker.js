// Test stand-in for worker.js: same messages, but the engine runs natively behind tests/ui_server.py.
const b64 = (buf) => { const u = new Uint8Array(buf); let s = ""; for (let i = 0; i < u.length; i += 0x8000) s += String.fromCharCode.apply(null, u.subarray(i, i + 0x8000)); return btoa(s); };
const pack = (t) => (t ? { name: t.name || t.filename, bytes: b64(t.bytes) } : null);
self.postMessage({ type: "status", stage: "loading", msg: "Python" });
setTimeout(() => { self.postMessage({ type: "status", stage: "ready1", msg: "stub" }); self.postMessage({ type: "status", stage: "ready2", msg: "native engine (test)" }); }, 50);
self.onmessage = async (ev) => {
  const m = ev.data, id = m.id, body = Object.assign({}, m);
  if (m.bytes) body.bytes = b64(m.bytes);
  if (m.tables) body.tables = m.tables.map(pack);
  if (m.reported) body.reported = pack(m.reported);
  try {
    const r = await (await fetch("/api/" + m.cmd, { method: "POST", body: JSON.stringify(body) })).json();
    (r.logs || []).forEach((msg) => self.postMessage({ type: "log", id, msg }));
    self.postMessage(r.ok ? { type: "done", id, ok: true, value: r.value } : { type: "done", id, ok: false, error: r.error });
  } catch (e) { self.postMessage({ type: "done", id, ok: false, error: String(e) }); }
};
