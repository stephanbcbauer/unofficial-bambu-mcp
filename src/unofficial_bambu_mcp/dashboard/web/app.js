import { Viewer } from "/viewer.js";

const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
const num = (v, d = 1) => Number(v).toLocaleString("de-DE", { maximumFractionDigits: d });
const time = (min) => { const m = Math.round(min); return m >= 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${m} min`; };
const clean = (n) => n.replace(/ @.*$/, "").replace(/^Bambu Lab /, "");

const SETTINGS = [
  ["layer_height", "Schichthöhe (mm)"],
  ["wall_loops", "Wände"],
  ["top_shell_layers", "Deckschichten"],
  ["bottom_shell_layers", "Bodenschichten"],
  ["sparse_infill_density", "Füllung"],
  ["sparse_infill_pattern", "Füllmuster", { grid: "Gitter", gyroid: "Gyroid", cubic: "Kubisch", honeycomb: "Waben", triangles: "Dreiecke", line: "Linien", crosshatch: "Kreuzschraffur", zigzag: "Zickzack" }],
  ["enable_support", "Stützen", "bool"],
  ["support_type", "Art der Stützen", { "tree(auto)": "Baum", "normal(auto)": "Normal", "tree(manual)": "Baum, nur bemalt", "normal(manual)": "Normal, nur bemalt" }],
  ["support_threshold_angle", "Stützen ab (Grad)"],
  ["brim_type", "Rand (Brim)", { auto_brim: "Automatisch", no_brim: "Keiner", outer_only: "Außen", inner_only: "Innen", outer_and_inner: "Beides", brim_ears: "Bemalt" }],
  ["seam_position", "Naht", { aligned: "Ausgerichtet", nearest: "Nächste", back: "Hinten", random: "Zufällig" }],
  ["ironing_type", "Glätten", { "no ironing": "Aus", top: "Oberseiten", topmost: "Oberste Fläche", solid: "Alle Flächen" }],
  ["curr_bed_type", "Druckplatte", { "Textured PEI Plate": "PEI, strukturiert", "High Temp Plate": "PEI, glatt", "Cool Plate": "Cool Plate", "Supertack Plate": "Cool Plate SuperTack", "Engineering Plate": "Engineering Plate" }],
];
const FEATURES = {
  "Outer wall": ["Außenwand", "#e2711d"], "Inner wall": ["Innenwand", "#d9a404"], "Overhang wall": ["Überhang", "#2f55d4"],
  "Sparse infill": ["Füllung", "#b0413e"], "Internal solid infill": ["Volle Füllung", "#8656c7"], "Top surface": ["Oberseite", "#d43d51"],
  "Bottom surface": ["Unterseite", "#4a7c9b"], "Bridge": ["Brücke", "#3d8bfd"], "Internal Bridge": ["Innere Brücke", "#6ea8dc"], "Gap infill": ["Lückenfüllung", "#7d8790"],
  "Support": ["Stütze", "#2e9e5b"], "Support interface": ["Stützfläche", "#1f7a63"], "Support transition": ["Stützübergang", "#4db380"], "Brim": ["Rand", "#5c8a3a"],
  "Skirt": ["Umrandung", "#5c8a3a"], "Prime tower": ["Reinigungsturm", "#9a8478"], "Ironing": ["Glätten", "#e58fb1"], "Custom": ["Start und Ende", "#98a2a9"],
};

let state = null, plate = 1, mode = "model", presets = {}, working = 0, layerData = null, layerAsked = 0;

const viewer = new Viewer($("view"), {
  select: () => renderObjects(),
  move: (id, at) => object({ id, action: "move", x: at[0].toFixed(2), y: at[1].toFixed(2) }),
});

async function api(path, body, raw) {
  const opt = raw ? { method: "POST", body: raw } : body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {};
  let r;
  try { r = await fetch(path, opt); } catch { throw new Error("Das Dashboard antwortet nicht. Läuft das Programm im Terminal noch?"); }
  if (path.startsWith("/api/mesh") && r.ok) return r.arrayBuffer();
  const d = await r.json();
  if (!r.ok) throw new Error(d.error);
  return d;
}

let toastTimer;
function toast(text) { $("toast").textContent = text; $("toast").hidden = false; clearTimeout(toastTimer); toastTimer = setTimeout(() => ($("toast").hidden = true), 9000); }

// one change at a time; the page always shows what the server answers
async function act(label, fn) {
  if (working) return null;
  working++;
  const t = setTimeout(() => { $("busy").textContent = label; $("busy").hidden = false; }, 250);
  document.querySelectorAll("header button, aside button, .float button").forEach((b) => (b.disabled = true));
  try { const s = await fn(); if (s?.plates) await show(s); return s; }
  catch (e) { toast(e.message); try { await show(await api("/api/state")); } catch { /* the message is already shown */ } return null; }
  finally { working--; clearTimeout(t); $("busy").hidden = true; document.querySelectorAll("header button, aside button, .float button").forEach((b) => (b.disabled = false)); buttons(); }
}
const call = (path, body = {}, label = "Einen Moment …") => act(label, () => api(path, body));
async function object(body) {
  const r = await call("/api/object", body);
  const res = Array.isArray(r?.result) ? r.result[0] : r?.result;
  if (res?.warning_overlap) toast(`Überschneidet sich mit: ${res.warning_overlap.join(", ")}`);
  return r;
}

async function show(s) {
  const machine = state?.printer;
  state = s;
  if (plate > s.plates.length) plate = s.plates.length;
  if (s.printer !== machine) {
    const [process, filament] = await Promise.all(["process", "filament"].map((k) => api(`/api/presets?kind=${k}`)));
    presets = { process, filament };
  }
  if (document.activeElement !== $("name")) $("name").value = s.name;
  document.title = `${s.name} – Druck vorbereiten`;
  $("dirty").textContent = s.dirty ? "nicht gespeichert" : s.saved ? "gespeichert" : "";
  viewer.setBed(s.bed_mm[0], s.bed_mm[1], s.max_height);
  const used = new Set(s.plates.flatMap((p) => p.objects.map((o) => o.mesh)));
  const missing = new Map(s.plates.flatMap((p) => p.objects).filter((o) => !viewer.meshes.has(o.mesh)).map((o) => [o.mesh, o.id]));
  for (const [key, id] of missing) viewer.setMesh(key, await api(`/api/mesh?object=${id}`));
  viewer.forget(used);
  render();
  if (s.note) toast("Das Projekt wurde neu geladen, weil es in Bambu Studio gespeichert wurde.");
  if (s.conflict) toast("Die Datei wurde auch in Bambu Studio geändert. Speichern legt hier eine neue Datei an.");
}

const current = () => state.plates[plate - 1];
const selected = () => current().objects.find((o) => o.id === viewer.selected);

function render() {
  $("plates").replaceChildren(...state.plates.map((p) => {
    const b = el("button", { textContent: `Platte ${p.plate}`, onclick: () => { plate = p.plate; viewer.selected = null; layerData = null; render(); } });
    b.setAttribute("aria-pressed", p.plate === plate); return b;
  }), el("button", { textContent: "+", title: "Platte hinzufügen", onclick: () => call("/api/plate") }),
  ...(state.plates.length > 1 && !current().objects.length ? [el("button", { textContent: "Leere Platte entfernen", onclick: () => call("/api/plate", { remove: plate }) })] : []));
  viewer.show(current().objects.map((o) => ({ id: o.id, mesh: o.mesh, at: [...o.center_xy], size: o.size_mm })), state.filaments.map((f) => f.color));
  $("empty").hidden = current().objects.length > 0;
  renderObjects(); renderFilaments(); renderSettings(); renderSliced(); buttons();
  if (mode === "layers") setMode(state.sliced ? "layers" : "model");
}

function renderObjects() {
  $("objects").replaceChildren(...current().objects.map((o) => {
    const dot = el("i", { className: "dot" }); dot.style.background = state.filaments[o.filaments[0] - 1]?.color;
    const b = el("button", { title: o.name, onclick: () => { viewer.selected = viewer.selected === o.id ? null : o.id; viewer.draw(); renderObjects(); } }, dot, el("span", { textContent: o.name }));
    b.setAttribute("aria-pressed", o.id === viewer.selected);
    return el("li", {}, b);
  }));
  const o = selected();
  $("selection").hidden = !o;
  $("focus").hidden = !o;
  if (!o) return;
  $("sel-name").textContent = o.name;
  $("sel-size").textContent = `${o.size_mm.map((v) => num(v)).join(" × ")} mm`;
  $("sel-x").value = o.center_xy[0]; $("sel-y").value = o.center_xy[1]; $("sel-scale").value = 100;
  $("sel-filament").replaceChildren(...(o.filaments.length > 1 ? [el("option", { value: "", textContent: "Mehrere" })] : []),
    ...state.filaments.map((f) => el("option", { value: f.slot, textContent: `${f.slot}: ${clean(f.preset)}`, selected: o.filaments.length === 1 && f.slot === o.filaments[0] })));
}

function options(list, value) {
  const user = list.filter((p) => p.source === "user"), sys = list.filter((p) => p.source !== "user");
  const opt = (p) => el("option", { value: p.name, textContent: p.source === "user" ? p.name : clean(p.name), selected: p.name === value });
  const out = [];
  if (!list.some((p) => p.name === value)) out.push(el("option", { value, textContent: clean(value), selected: true }));
  if (user.length) out.push(el("optgroup", { label: "Eigene" }, ...user.map(opt)));
  out.push(el("optgroup", { label: "Bambu Studio" }, ...sys.map(opt)));
  return out;
}

function renderFilaments() {
  $("filaments").replaceChildren(...state.filaments.map((f) => {
    const color = el("input", { type: "color", value: f.color.slice(0, 7), ariaLabel: `Farbe von Filament ${f.slot}`, onchange: (e) => call("/api/filament", { slot: f.slot, color: e.target.value }) });
    const sel = el("select", { ariaLabel: `Filament ${f.slot}`, onchange: (e) => call("/api/filament", { slot: f.slot, preset: e.target.value }) }, ...options(presets.filament, f.preset));
    return el("div", { className: "fil" }, color, sel);
  }));
}

function setting(key, label, kind, value, changed) {
  const send = (v) => call("/api/setting", { key, value: v }).then((r) => { if (r?.result?.warning) toast(r.result.warning); if ($("find").value) find(); });
  let input;
  if (kind === "bool") input = el("input", { type: "checkbox", checked: value === "1", onchange: (e) => send(e.target.checked ? "1" : "0") });
  else if (kind) input = el("select", { onchange: (e) => send(e.target.value) }, ...(value in kind ? [] : [el("option", { value, textContent: value })]),
    ...Object.entries(kind).map(([v, t]) => el("option", { value: v, textContent: t, selected: v === value })));
  else input = el("input", { value: Array.isArray(value) ? value[0] ?? "" : value ?? "", onchange: (e) => send(e.target.value.trim().replace(/^(\d+),(\d+)$/, "$1.$2")) });
  input.ariaLabel = label;
  return el("div", { className: changed ? "set changed" : "set" }, el("span", { textContent: label }), input,
    changed ? el("button", { textContent: "↺", title: "Auf den Wert des Profils zurücksetzen", ariaLabel: `${label} zurücksetzen`, onclick: () => send(null) }) : el("span"));
}

function renderSettings() {
  $("process").replaceChildren(...options(presets.process, state.process));
  $("settings").replaceChildren(...SETTINGS.filter(([k]) => state.quick[k] != null && (state.quick.enable_support === "1" || !["support_type", "support_threshold_angle"].includes(k)))
    .map(([k, label, kind]) => setting(k, label, kind, state.quick[k], k in state.overrides && k !== "curr_bed_type")));
}

async function find() {
  const q = $("find").value.trim();
  if (q.length < 2) return $("found").replaceChildren();
  try {
    const list = await api(`/api/settings?q=${encodeURIComponent(q)}`);
    if (q !== $("find").value.trim()) return;
    $("found").replaceChildren(...(list.length ? list.map((s) => setting(s.key, s.key, null, s.value, s.overridden)) : [el("p", { className: "muted", textContent: "Nichts gefunden. Die Namen sind englisch, zum Beispiel speed oder infill." })]));
  } catch (e) { toast(e.message); }
}

function renderSliced() {
  const s = state.sliced, p = s?.plates.find((x) => x.plate === plate), out = [];
  if (p) {
    const cost = p.cost ? [["Material", `${num(p.cost, 2)} (Profilpreis)`]] : [];
    out.push(el("dl", { className: "figures" }, ...[["Druckzeit", time(p.minutes)], ["Gewicht", `${num(p.grams)} g`], ["Schichten", num(p.layers, 0)],
      ...(p.filament_changes ? [["Filamentwechsel", num(p.filament_changes, 0)]] : []), ...cost].flatMap(([a, b]) => [el("dt", { textContent: a }), el("dd", { textContent: b })])));
    if (p.warnings.length) out.push(el("ul", { className: "checks" }, ...p.warnings.map((w) => el("li", { textContent: w }))));
  }
  if (s?.stale) out.unshift(el("p", { className: "notice", textContent: "Seit dem Slicen geändert. Bitte neu slicen." }));
  $("sliced").replaceChildren(...out);
  $("handoff").hidden = !p || s.stale;
}

function buttons() {
  if (!state) return;
  const any = state.plates.some((p) => p.objects.length);
  $("undo").disabled = !state.undo; $("slice").disabled = $("check").disabled = !any; $("save").disabled = !any;
  $("arrange").disabled = !current().objects.length; $("tab-layers").disabled = !state.sliced;
}

// ---------------------------------------------------------------- layers
function setMode(m) {
  mode = m;
  $("tab-model").setAttribute("aria-pressed", m === "model"); $("tab-layers").setAttribute("aria-pressed", m === "layers");
  $("model-view").hidden = m !== "model"; $("layer-view").hidden = m !== "layers";
  if (m === "layers") loadLayer(); else viewer.draw();
}

async function loadLayer() {
  const p = state.sliced?.plates.find((x) => x.plate === plate);
  if (!p) { layerData = null; $("layer-range").disabled = true; $("layer-out").textContent = "Nicht gesliced"; return drawLayer(); }
  $("layer-range").disabled = false; $("layer-range").max = p.layers;
  const ask = ++layerAsked;
  try {
    const d = await api(`/api/layer?plate=${plate}&layer=${$("layer-range").value}`);
    if (ask !== layerAsked) return;
    layerData = d; $("layer-out").textContent = `Schicht ${d.layer} von ${d.layers}, ${num(d.z, 2)} mm`; drawLayer();
  } catch (e) { toast(e.message); }
}

function drawLayer() {
  const cv = $("layer"), dpr = devicePixelRatio || 1, w = cv.clientWidth, h = cv.clientHeight, g = cv.getContext("2d"), css = getComputedStyle(document.body);
  if (!w) return;
  cv.width = w * dpr; cv.height = h * dpr; g.scale(dpr, dpr);
  const [bw, bd] = state.bed_mm, boxes = current().objects.map((o) => [o.center_xy, o.size_mm]);
  let x0 = 0, y0 = 0, x1 = bw, y1 = bd;                 // frame the objects, the same for every layer
  if (boxes.length) {
    x0 = Math.min(...boxes.map(([c, s]) => c[0] - s[0] / 2)) - 12; x1 = Math.max(...boxes.map(([c, s]) => c[0] + s[0] / 2)) + 12;
    y0 = Math.min(...boxes.map(([c, s]) => c[1] - s[1] / 2)) - 12; y1 = Math.max(...boxes.map(([c, s]) => c[1] + s[1] / 2)) + 12;
  }
  const k = Math.min(w / (x1 - x0), (h - 70) / (y1 - y0)), ox = w / 2 - (k * (x0 + x1)) / 2, oy = (h - 60) / 2 + (k * (y0 + y1)) / 2;
  g.fillStyle = css.getPropertyValue("--bed"); g.fillRect(ox, oy - k * bd, k * bw, k * bd);
  g.lineWidth = Math.max(0.7, 0.42 * k); g.lineCap = "round";
  const legend = [];
  for (const [f, a] of Object.entries(layerData?.features ?? {})) {
    const [name, color] = FEATURES[f] ?? [f, "#7d8790"];
    g.strokeStyle = color; g.beginPath();
    for (let i = 0; i < a.length; i += 5) { g.moveTo(ox + k * a[i], oy - k * a[i + 1]); g.lineTo(ox + k * a[i + 2], oy - k * a[i + 3]); }
    g.stroke();
    const mark = el("i"); mark.style.background = color; legend.push(el("li", {}, mark, name));
  }
  $("legend").replaceChildren(...legend); $("legend").hidden = !legend.length;
}

// ---------------------------------------------------------------- printer
const WORDS = { printing: "Druckt", idle: "Bereit", paused: "Pausiert", preparing: "Bereitet vor", finished: "Fertig", failed: "Abgebrochen", slicing: "Bereitet vor" };
async function printer() {
  if (document.hidden) return;
  let s;
  try { s = await api("/api/status"); } catch (e) { $("printer").replaceChildren(el("p", { className: "muted", textContent: `Kein Status: ${e.message}` })); return; }
  const out = [];
  if (s.simulated) out.push(el("p", { className: "notice", textContent: "Beispieldaten, nicht dein Drucker" }));
  out.push(el("p", {}, el("strong", { textContent: WORDS[s.state] ?? s.state ?? "Unbekannt" }), s.job ? ` ${s.job}` : ""));
  if (s.progress_percent != null) {
    out.push(el("progress", { max: 100, value: s.progress_percent, ariaLabel: "Fortschritt" }),
      el("p", { className: "muted num", textContent: `${s.progress_percent} %, Schicht ${s.layer?.[0] ?? "?"} von ${s.layer?.[1] ?? "?"}, noch ${time(s.remaining_minutes ?? 0)}` }));
  }
  const temp = (t) => `${t?.[0] == null ? "?" : num(t[0], 0)}${t?.[1] ? ` / ${num(t[1], 0)}` : ""} °C`;
  out.push(el("dl", { className: "figures" }, el("dt", { textContent: "Düse" }), el("dd", { textContent: temp(s.nozzle_c) }), el("dt", { textContent: "Druckbett" }), el("dd", { textContent: temp(s.bed_c) })));
  out.push(el("div", { className: "trays" }, ...(s.ams_trays ?? []).map((t) => {
    const dot = el("i", { className: "dot" }); if (t.color) dot.style.background = t.color;
    return el("div", {}, dot, `${t.slot}: ${t.empty ? "leer" : t.unknown ? "unbekannt" : t.name}${t.remain_percent != null ? `, ${t.remain_percent} %` : ""}`);
  })));
  const notes = [...(s.warnings ?? []), ...(s.errors ?? []).map((e) => `Fehler ${e.hms ?? e.print_error}`)];
  if (notes.length) out.push(el("ul", { className: "checks" }, ...notes.map((n) => el("li", { textContent: n }))));
  $("printer").replaceChildren(...out);
}

// ---------------------------------------------------------------- files
function ask(text, choices) {
  return new Promise((done) => {
    $("ask-text").textContent = text;
    $("ask-buttons").replaceChildren(...choices.map(([label, value, primary]) => el("button", { value, textContent: label, className: primary ? "primary" : "" })));
    $("ask").returnValue = ""; $("ask").onclose = () => done($("ask").returnValue); $("ask").showModal();
  });
}
const lossOk = async () => !state.dirty || !state.plates.some((p) => p.objects.length)
  || (await ask("Das aktuelle Projekt hat nicht gespeicherte Änderungen.", [["Verwerfen", "yes"], ["Abbrechen", "", true]])) === "yes";

async function take(files, asProject) {
  for (const f of files) {
    let as = asProject ? "project" : "model";
    if (!asProject && /\.3mf$/i.test(f.name)) {
      as = await ask(`„${f.name}“ kann als ganzes Projekt mit Einstellungen geöffnet oder nur als Modell hinzugefügt werden.`, [["Als Projekt öffnen", "project", true], ["Als Modell hinzufügen", "model"], ["Abbrechen", ""]]);
      if (!as) continue;
    }
    if (as === "project" && !(await lossOk())) continue;
    const s = await act(`${f.name} wird geladen …`, () => api(`/api/upload?as=${as}&name=${encodeURIComponent(f.name)}`, null, f));
    if (s?.warnings?.length && as === "project") toast(s.warnings.join("\n"));
    if (as === "project") { plate = 1; viewer.selected = null; if (s) render(); }
  }
}
function choose(accept, multiple, asProject) {
  const i = $("file"); i.accept = accept; i.multiple = multiple; i.value = ""; i.onchange = () => take([...i.files], asProject); i.click();
}

const on = (id, fn, type = "click") => $(id).addEventListener(type, fn);
on("add", () => choose(".stl,.obj,.3mf", true, false));
on("open-file", () => { $("projects").close(); choose(".3mf", false, true); });
on("undo", () => call("/api/undo"));
on("new", async () => { if (await lossOk()) { plate = 1; viewer.selected = null; call("/api/new"); } });
on("save", async () => { const r = await call("/api/save", { name: $("name").value }, "Wird gespeichert …"); if (r) toast(`Gespeichert: ${r.result.saved}`); });
on("name", (e) => { if (e.key === "Enter") e.target.blur(); }, "keydown");
on("open", async () => {
  try {
    const d = await api("/api/projects");
    $("project-folder").textContent = d.folder;
    $("project-list").replaceChildren(...(d.projects.length ? d.projects.map((p) => el("li", {}, el("button", { type: "button", onclick: async () => {
      $("projects").close(); if (await lossOk()) { plate = 1; viewer.selected = null; call("/api/open", { name: p.name }, "Projekt wird geöffnet …"); }
    } }, el("span", { textContent: p.name.replace(/\.3mf$/i, "") }), el("span", { className: "muted", textContent: new Date(p.mtime * 1000).toLocaleDateString("de-DE") })))) : [el("li", { className: "muted", textContent: "Noch keine gespeicherten Projekte." })]));
    $("projects").showModal();
  } catch (e) { toast(e.message); }
});
on("arrange", async () => { const r = await call("/api/arrange", { plate }, "Wird angeordnet …"); if (r?.result?.left_over?.length) toast("Nicht alles passt auf die Platte. Es wurde nichts verschoben."); });
on("home", () => viewer.home()); on("top", () => viewer.home("top")); on("bottom", () => viewer.home("bottom")); on("focus", () => { const o = viewer.objects.find((x) => x.id === viewer.selected); if (o) viewer.zoomTo(o); });
on("tab-model", () => setMode("model")); on("tab-layers", () => setMode("layers"));
on("layer-range", loadLayer, "input");
for (const k of ["x", "y"]) on(`sel-${k}`, (e) => object({ id: viewer.selected, action: "move", [k]: e.target.value }), "change");
on("sel-scale", (e) => object({ id: viewer.selected, action: "scale", factor: e.target.value / 100 }), "change");
on("sel-filament", (e) => e.target.value && object({ id: viewer.selected, action: "filament", slot: e.target.value }), "change");
document.querySelectorAll("[data-rot]").forEach((b) => b.addEventListener("click", () => object({ id: viewer.selected, action: "rotate", axis: b.dataset.rot, degrees: 90 })));
on("orient", () => object({ id: viewer.selected, action: "orient" })); on("duplicate", () => object({ id: viewer.selected, action: "duplicate" }));
on("delete", () => object({ id: viewer.selected, action: "delete" }));
on("add-filament", () => call("/api/filament", { slot: state.filaments.length + 1 }));
on("process", (e) => call("/api/process", { name: e.target.value }), "change");
let findTimer; on("find", () => { clearTimeout(findTimer); findTimer = setTimeout(find, 250); }, "input");
on("check", async () => {
  const list = await act("Modelle werden geprüft …", () => api("/api/checks"));
  if (list) $("checks").replaceChildren(...(list.length ? list.map((c) => el("li", { className: c.level }, el("strong", { textContent: c.object ?? "" }), c.text)) : [el("li", { className: "ok", textContent: "Keine Auffälligkeiten gefunden." })]));
});
on("slice", async () => { const r = await call("/api/slice", {}, "Bambu Studio slict im Hintergrund …"); if (r) { $("layer-range").value = 1; setMode("layers"); } });
on("to-studio", async () => { const r = await call("/api/handoff", { plate, via: "bambu_studio" }, "Druckdatei wird erstellt …"); if (r) toast("Bambu Studio öffnet die Druckdatei. Dort Drucker und AMS prüfen und auf „Druckplatte drucken“ klicken."); });
on("to-file", async () => { const r = await call("/api/handoff", { plate, via: "file" }, "Druckdatei wird erstellt …"); if (r) toast(`Druckdatei: ${r.result.print_file}`); });

document.addEventListener("dragover", (e) => { e.preventDefault(); $("stage").classList.add("drop"); });
document.addEventListener("dragleave", (e) => { if (!e.relatedTarget) $("stage").classList.remove("drop"); });
document.addEventListener("drop", (e) => { e.preventDefault(); $("stage").classList.remove("drop"); take([...e.dataTransfer.files], false); });
document.addEventListener("keydown", (e) => {
  if (e.target.closest("input, select, dialog")) return;
  if ((e.metaKey || e.ctrlKey) && e.key === "z") { e.preventDefault(); if (!$("undo").disabled) $("undo").click(); }
  if ((e.key === "Delete" || e.key === "Backspace") && selected()) { e.preventDefault(); $("delete").click(); }
});
window.addEventListener("beforeunload", (e) => { if (state?.dirty && state.plates.some((p) => p.objects.length)) e.preventDefault(); });
new ResizeObserver(() => mode === "layers" && drawLayer()).observe($("layer"));

act("Wird geladen …", () => api("/api/state"));
printer(); setInterval(printer, 60000);
document.addEventListener("visibilitychange", printer);
