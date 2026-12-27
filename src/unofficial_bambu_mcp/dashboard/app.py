"""The dashboard's web server: standard library only, on 127.0.0.1, one project at a time."""
import copy
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import numpy as np

from .. import geometry, measure, presets, preview, printer, slicer
from .. import server as s

WEB = os.path.join(os.path.dirname(__file__), "web")
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}
MAX_UPLOAD = 500 * 1024 * 1024
UNDO_STEPS = 15
# the settings with their own control on the page; every other one is found with the search
QUICK = ("layer_height", "wall_loops", "top_shell_layers", "bottom_shell_layers", "sparse_infill_density",
         "sparse_infill_pattern", "enable_support", "support_type", "support_threshold_angle", "brim_type", "seam_position",
         "ironing_type", "curr_bed_type")


class App:
    def __init__(self, live=False):
        self.live = live
        self.lock = threading.RLock()       # the project is one shared object: one request at a time works on it
        self.tmp = tempfile.mkdtemp(prefix="ubmcp_dashboard_")
        self.undo = []                      # [(project, saved path, unsaved changes)] before each change
        self.revision = 0
        self.sliced = None                  # {"revision", "plates"} of the last slicing
        self.layers = {}                    # plate -> GcodeIndex of the last slicing
        self.started = time.time()
        self.untouched = True               # the empty project made at the start
        s.new_project("Neues Projekt")
        s.S.dirty = False

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------ project
    def _changed(self):
        self.revision += 1

    def change(self, fn):
        """Run fn() as one step that can be undone; nothing changes when it fails."""
        before = (copy.deepcopy(s.S.project), s.S.saved, s.S.dirty)
        try:
            res = fn()
        except Exception:
            s.S.project, s.S.saved, s.S.dirty = before
            raise
        self.undo = [*self.undo, before][-UNDO_STEPS:]
        self.untouched = False
        self._changed()
        return res

    def undo_last(self):
        if not self.undo:
            raise ValueError("Es gibt nichts rückgängig zu machen.")
        s.S.project, s.S.saved, _ = self.undo.pop()
        s.S.dirty = True
        self._changed()

    def _fresh(self):
        self.undo, self.sliced, self.layers = [], None, {}
        self._changed()

    def state(self):
        before = s.S.project
        pr = s.P()
        if pr is not before:                # saved in Bambu Studio meanwhile: read again
            self._fresh()
        d = s._with_note(pr.summary())
        cfg = pr.config()
        for pl, view in zip(pr.plates, d["plates"], strict=True):
            for o, entry in zip(pl.objects, view["objects"], strict=True):
                entry["mesh"] = _mesh_key(o)
        d.update(revision=self.revision, dirty=s.S.dirty, saved=s.S.saved, undo=len(self.undo),
                 max_height=pr.info["max_height"], exclude=pr.info["exclude"],
                 quick={k: cfg.get(k) for k in QUICK}, live=self.live, untouched=self.untouched)
        d["sliced"] = {**self.sliced, "stale": self.sliced["revision"] != self.revision} if self.sliced else None
        return d

    def mesh(self, uid):
        """Triangles of an object for the 3D view: count (uint32), corners (float32 x 9 each, around the center of
        the footprint, bottom at 0), filament slot of each triangle (uint8)."""
        _, o = s.P().find(int(uid))
        lo, hi = o.bbox()
        off = np.array([(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, lo[2]])
        tris, slots = [], []
        for p in preview._carved(o):
            tris.append(((p.verts - off)[p.tris]).astype("<f4"))
            slot = np.full(len(p.tris), min(p.filament, 255), np.uint8)
            for i, c in enumerate(p.tri_attrs.get("paint_color") or ()):
                painted = preview._paint_slot(c) if c else None
                if painted:
                    slot[i] = painted
            slots.append(slot)
        tris, slots = np.concatenate(tris), np.concatenate(slots)
        return np.uint32(len(tris)).tobytes() + tris.tobytes() + slots.tobytes()

    def new(self, name, printer_name=""):
        s.new_project(_name(name) or "Neues Projekt", printer_name)
        self._fresh()

    def upload(self, name, path, as_project):
        if as_project:
            s.open_project(path)
            s._watch(None)                  # a temporary copy: Bambu Studio never saves to it
            s.S.project.source_path = None
            self.untouched = False
            self._fresh()
            return
        first = self.untouched
        self.change(lambda: s.import_model(path))
        if first:
            s.S.project.name = _name(os.path.splitext(name)[0]) or s.S.project.name

    def projects(self):
        """Saved projects of the output folder, newest first; the sliced and print files are left out."""
        d = s.out_dir()
        out = []
        for e in os.scandir(d):
            n = e.name.lower()
            if (e.is_file() and n.endswith(".3mf") and not n.startswith(".") and not n.endswith(".gcode.3mf")
                    and not re.search(r"-sliced(-\d+)?\.3mf$", n)):
                out.append({"name": e.name, "mtime": e.stat().st_mtime})
        return {"folder": d, "projects": sorted(out, key=lambda x: -x["mtime"])[:60]}

    def open_saved(self, name):
        if name not in [p["name"] for p in self.projects()["projects"]]:
            raise ValueError(f"Projekt „{name}“ nicht gefunden.")
        path = os.path.join(s.out_dir(), name)
        s.open_project(path)
        s.S.saved = path
        self.untouched = False
        self._fresh()

    def save(self, name=""):
        if _name(name):
            s.P().name = _name(name)
        return s.save_project()

    # ------------------------------------------------------------ changes
    def object(self, uid, action, a):
        uid = str(int(uid))
        if action == "move":
            return s.move_object(uid, x=_num(a.get("x")), y=_num(a.get("y")), plate=int(a.get("plate") or 0))
        if action == "rotate":
            return s.transform_object(uid, **{f"rotate_{a['axis']}": _num(a["degrees"])}) if a.get("axis") in ("x", "y", "z") else None
        if action == "scale":
            f = _num(a.get("factor"))
            if not f or not 0.001 <= f <= 1000:
                raise ValueError("Die Skalierung muss größer als 0 sein.")
            return s.transform_object(uid, scale=f)
        if action == "filament":
            return s.set_object_filament(uid, int(a["slot"]))
        if action == "duplicate":
            return s.duplicate_object(uid, copies=max(1, min(50, int(a.get("copies") or 1))))
        if action == "orient":
            return s.orient_object(uid)
        if action == "delete":
            return s.delete_object(uid)
        raise ValueError(f"unknown action '{action}'")

    def process(self, name):
        pr = s.P(True)
        if name not in [p["name"] for p in presets.search("process", "", pr.machine, 1000)]:
            raise ValueError(f"Druckprofil „{name}“ passt nicht zu diesem Drucker.")
        pr.process = name

    def setting(self, key, value):
        return s.reset_setting(key) if value is None else s.set_setting(key, str(value))

    def find_settings(self, q):
        pr = s.P()
        words = q.lower().replace(" ", "_").split("_")
        cfg = pr.config()
        keys = [k for k in sorted(cfg) if all(w in k for w in words) and k not in presets.RUNS_PROGRAMS]
        keys = [k for k in keys if isinstance(cfg[k], (str, list)) and pr.key_kind(k) in ("process", "filament")]
        return [{"key": k, "value": pr.slot_values(k, cfg) if pr.key_kind(k) == "filament" else cfg[k],
                 "overridden": k in pr.overrides} for k in keys[:25]]

    def filament(self, slot, preset, color):
        return s.set_filament(int(slot), preset or "", color or "")

    @staticmethod
    def _thin(pr, o):
        """Walls thinner than a line, for each filament by itself: the slicer prints each color on its own."""
        w = s._line_width(pr)
        lo, hi = o.bbox()
        good = s._solids(pr, o, "")[0]
        out = []
        slots = sorted({p.filament for _, _, p in good})
        for slot in slots:
            names = [n for n, _, p in good if p.filament == slot]
            thin, spots = measure.scan_thin([measure.light(m) for _, m, p in good if p.filament == slot],
                                            float(lo[2]), float(hi[2]), w, 0.0, 0.0)
            if spots:
                what = f"Farbteil „{', '.join(names)}“ (Filament {slot}): " if len(slots) > 1 else ""
                where = "1 Stelle ist" if len(spots) == 1 else f"{len(spots)} Stellen sind"
                text = (f"{what}{where} schmaler als eine Druckbahn ({w:.2f} mm), die schmalste hat etwa {thin:.2f} mm. "
                        "Das kann im Druck fehlen oder brechen. In der Schichtansicht siehst du, was gedruckt wird.")
                out.append({"level": "risk", "object": o.name, "text": re.sub(r"(\d)\.(\d)", r"\1,\2", text)})
        return out

    def checks(self):
        """The steps of check_model, for every object as it lies on its plate: closed solid, size, thin walls, risks."""
        pr = s.P()
        out = []
        for i, o in pr.objects():
            for p in o.solid_parts():
                mesh = geometry.check(p.verts, p.tris)
                if mesh.get("manifold") is False:
                    out.append({"level": "problem", "object": o.name, "text": "Das Netz ist nicht geschlossen (Löcher oder sich "
                                "kreuzende Flächen). Bambu Studio repariert es eventuell, das Ergebnis kann abweichen."})
                    break
            if pr.out_of_bed(o):
                out.append({"level": "problem", "object": o.name, "text": f"Ragt auf Platte {i + 1} aus dem druckbaren Bereich."})
            out += self._thin(pr, o)
        for plate in s._print_risks(pr):
            for r in plate["risks"]:
                if isinstance(r, dict):
                    out.append({"level": "risk", "object": r.get("object"), "text": german(r)})
        return out

    # ------------------------------------------------------------ slicing
    def slice(self):
        res = s.slice_project()
        # slicing again and again must not fill the projects folder: keep the result with the page's own files
        dest = os.path.join(self.tmp, f"sliced-{self.revision}-{int(time.time())}.3mf")
        old = s.S.sliced
        shutil.move(old, dest)
        s.S.sliced = dest
        self.layers = {}
        self.sliced = {"revision": self.revision, "plates": res["plates"]}
        return self.sliced

    def layer(self, plate, number):
        if not self.sliced:
            raise ValueError("Bitte zuerst slicen.")
        if plate not in self.layers:
            g = slicer.gcode(s.S.sliced, s.S.sliced_plates.get(plate, plate))
            if not g:
                raise ValueError(f"Platte {plate} wurde nicht gesliced.")
            self.layers[plate] = GcodeIndex(g)
        return self.layers[plate].layer(number)

    def handoff(self, plate, via):
        """Make the print file; via bambu_studio opens it there, where the user presses Print. Nothing else is allowed."""
        if via not in ("bambu_studio", "file"):
            raise ValueError("via must be bambu_studio or file")
        return s.send_to_printer(plate, via=via)

    # ------------------------------------------------------------ printer
    def status(self):
        if self.live:
            return {**s.printer_status(), "simulated": False}
        rep = demo_report(time.time() - self.started)
        out = printer.summarize(rep)
        out["warnings"] = printer.advice(out)
        return {**out, "simulated": True}


# the risks of the MCP server in German; what is not listed is shown as it is
_RISKS = (
    (r"(\d+) mm high on a (\d+) mm side", r"\1 mm hoch bei nur \2 mm Breite"),
    (r"almost no flat face on the bed", "liegt kaum flach auf der Platte auf"),
    (r"stands on a ([\d.]+) mm wide footing for ([\d.]+) mm of height", r"steht auf einer \1 mm schmalen Fläche bei \2 mm Höhe"),
    (r"a piece holds on (\d+) mm² of the bed only", r"ein Teil haftet nur auf \1 mm² der Platte"),
    (r", no brim$", ", ohne Rand"), (r", brim left to auto$", ", Rand auf Automatisch"), (r", brim (\w+)$", r", Rand: \1"),
    (r"^pieces ([\d.]+) mm apart on the first layer .*", r"Bewegliche Teile liegen in der ersten Schicht nur \1 mm auseinander. "
                                                        "Der Rand kann sie verkleben"),
    (r"^brim type brim_ears .*", "Rand steht auf Bemalt, es sind aber keine Stellen bemalt"),
    (r"^(.*) has (\w+) = 0: not meant for the (.*)$", r"\1 ist für die Druckplatte \3 nicht vorgesehen"),
    (r"^(\d+) part\(s\) over 120 mm \((.*)\) share the plate with (\d+) others$",
     r"\1 Teil(e) über 120 mm (\2) teilen sich die Platte mit \3 weiteren"),
)
_ADVICE = (
    ("ears only", "Kein voller Rand: Er würde bewegliche Teile verkleben."),
    ("'no_brim'", "Rand auf Keiner stellen."),
    ("'outer_only'", "Rand auf Außen stellen oder das Teil hinlegen."),
    ("it has a brim", "Wenn möglich hinlegen und nicht im Sportmodus drucken."),
    ("add_brim_ears", "Anderen Rand wählen oder die Stellen in Bambu Studio bemalen."),
    ("another plate", "Andere Druckplatte oder anderes Filament wählen."),
    ("their own plate", "Hohe Teile auf eine eigene Platte legen."),
)


def german(r):
    text = r["risk"]
    for pattern, to in _RISKS:
        text = re.sub(pattern, to, text)
    return f"{text}. {next((to for key, to in _ADVICE if key in r['advice']), r['advice'])}"


def demo_report(age):
    """A made-up printer report, in the printer's own format so the page is fed as it will be by a real one."""
    total, done = 480, (190 + age / 60) % 480
    tray = {"tray_type": "PLA", "tray_info_idx": "GFA00", "tray_sub_brands": "PLA Basic"}
    return {
        "gcode_state": "RUNNING", "subtask_name": "Beispieldruck", "mc_percent": int(100 * done / total),
        "mc_remaining_time": int(total - done), "layer_num": int(300 * done / total), "total_layer_num": 300,
        "nozzle_temper": 219.8, "nozzle_target_temper": 220, "bed_temper": 55.1, "bed_target_temper": 55, "spd_lvl": 2,
        "ams": {"tray_now": "0", "tray_exist_bits": "7", "ams": [{"id": "0", "humidity_raw": "24", "temp": "23.5", "tray": [
            {"id": "0", **tray, "tray_color": "F2F2F2FF", "remain": 62},
            {"id": "1", **tray, "tray_color": "1F6FB2FF", "remain": 35},
            {"id": "2", "tray_type": "PETG", "tray_info_idx": "GFG99", "tray_sub_brands": "", "tray_color": "2B2B2BFF", "remain": -1},
            {"id": "3"}]}]},
    }


class GcodeIndex:
    """G-code cut into layers once, with the position and filament each layer starts from, so that any layer of a
    long print is read at once."""
    _xy = re.compile(r"([XY])(-?[\d.]+)")
    _tool = re.compile(r"M620 S(\d+)A")

    def __init__(self, text):
        self.lines = text.splitlines()
        self.starts = []                    # (line, x, y, tool)
        x = y = 0.0
        tool = 0
        for i, ln in enumerate(self.lines):
            if ln.startswith("; CHANGE_LAYER"):
                self.starts.append((i, x, y, tool))
            elif ln.startswith(("G0", "G1", "G2", "G3")):
                for axis, v in self._xy.findall(ln.split(";", 1)[0]):
                    if axis == "X":
                        x = float(v)
                    else:
                        y = float(v)
            elif ln.startswith("M620 S"):
                m = self._tool.match(ln)
                tool = int(m.group(1)) if m else tool

    def layer(self, number):
        n = len(self.starts)
        if not n:
            return {"layer": 0, "layers": 0, "z": 0, "features": {}}
        k = max(1, min(n, number))
        i, x, y, tool = self.starts[k - 1]
        end = self.starts[k][0] if k < n else len(self.lines)
        text = "\n".join([f"M620 S{tool}A", f"G0 X{x} Y{y}", *self.lines[i:end]])
        segs, _, z, _ = slicer.layer_paths(text, 1)
        features = {}
        for x0, y0, x1, y1, t, f in segs:
            features.setdefault(f or "Other", []).extend((round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2), t))
        return {"layer": k, "layers": n, "z": z, "features": features}


def _mesh_key(o):
    h = hashlib.blake2b(digest_size=8)
    for p in o.parts:
        h.update(f"{p.subtype}{p.filament}{len(p.tris)}".encode())
        h.update(np.ascontiguousarray(p.verts))
        h.update(np.ascontiguousarray(p.tris))
        h.update("|".join(c or "" for c in p.tri_attrs.get("paint_color") or ()).encode())
    return h.hexdigest()


def _name(v):
    """A project name that is safe as a file name."""
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(v or "")).strip(" .")[:80]


def _num(v):
    if v is None or v == "":
        return None
    f = float(v)
    if not np.isfinite(f):
        raise ValueError("Bitte eine Zahl eingeben.")
    return f


def make_handler(app, port):
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def send(self, code, body, ctype="application/json; charset=utf-8"):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False, default=_plain).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(body)

        def allowed(self):
            """Only this page may talk to the server: another website open in the browser must not (Origin), nor one
            whose name was pointed at 127.0.0.1 (Host)."""
            origin = self.headers.get("Origin")
            return self.headers.get("Host") in hosts and (origin is None or origin in {f"http://{h}" for h in hosts})

        def handle_call(self, fn):
            if not self.allowed():
                self.close_connection = True
                return self.send(403, {"error": "forbidden"})
            try:
                res = fn()
            except (s.ToolError, ValueError, LookupError, TypeError, OSError, RuntimeError) as e:
                return self.send(400, {"error": str(e.args[0]) if isinstance(e, KeyError) and e.args else str(e) or type(e).__name__})
            if isinstance(res, tuple):
                return self.send(200, *res)
            return self.send(200, res)

        def do_GET(self):
            url = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            self.handle_call(lambda: self.get(url.path, q))

        def get(self, path, q):
            if path in ("/", "/index.html", "/app.js", "/viewer.js", "/style.css"):
                name = "index.html" if path == "/" else path[1:]
                with open(os.path.join(WEB, name), "rb") as f:
                    return f.read(), TYPES[os.path.splitext(name)[1]]
            if path == "/api/status":           # not under the lock: it must answer while slicing
                return app.status()
            with app.lock:
                if path == "/api/state":
                    return app.state()
                if path == "/api/mesh":
                    return app.mesh(q["object"]), "application/octet-stream"
                if path == "/api/presets":
                    return s.search_presets(q["kind"], q.get("q", ""), s.P().machine, 1000)
                if path == "/api/settings":
                    return app.find_settings(q.get("q", ""))
                if path == "/api/projects":
                    return app.projects()
                if path == "/api/layer":
                    return app.layer(int(q["plate"]), int(q["layer"]))
                if path == "/api/checks":
                    return app.checks()
            raise ValueError(f"unknown address {path}")

        def do_POST(self):
            url = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            size = int(self.headers.get("Content-Length") or 0)
            if not self.allowed() or size > MAX_UPLOAD:
                self.close_connection = True
                return self.send(403, {"error": "forbidden" if size <= MAX_UPLOAD else "Die Datei ist zu groß (über 500 MB)."})
            if url.path == "/api/upload":
                return self.handle_call(lambda: self.upload(q, size))
            body = self.rfile.read(size)
            self.handle_call(lambda: self.post(url.path, json.loads(body or b"{}")))

        def upload(self, q, size):
            name = os.path.basename(q.get("name", "modell.stl"))
            ext = os.path.splitext(name)[1].lower()
            folder = tempfile.mkdtemp(dir=app.tmp)
            path = os.path.join(folder, (_name(os.path.splitext(name)[0]) or "modell") + ext)
            with open(path, "wb") as f:
                left = size
                while left:
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        raise ValueError("Die Übertragung wurde abgebrochen.")
                    f.write(chunk)
                    left -= len(chunk)
            if ext not in (".stl", ".obj", ".3mf") or (q.get("as") == "project" and ext != ".3mf"):
                raise ValueError("Unterstützt werden STL, OBJ und 3MF.")
            try:
                with app.lock:
                    app.upload(name, path, q.get("as") == "project")
                    return app.state()
            finally:
                shutil.rmtree(folder, ignore_errors=True)

        def post(self, path, a):
            with app.lock:
                extra = None
                if path == "/api/new":
                    app.new(a.get("name"), a.get("printer") or "")
                elif path == "/api/open":
                    app.open_saved(a["name"])
                elif path == "/api/save":
                    extra = app.save(a.get("name"))
                elif path == "/api/undo":
                    app.undo_last()
                elif path == "/api/object":
                    extra = app.change(lambda: app.object(a["id"], a["action"], a))
                elif path == "/api/arrange":
                    extra = app.change(lambda: s.arrange(plate=int(a.get("plate") or 0)))
                elif path == "/api/plate":
                    app.change(lambda: s.remove_plate(int(a["remove"])) if a.get("remove") else s.add_plate())
                elif path == "/api/process":
                    app.change(lambda: app.process(a["name"]))
                elif path == "/api/setting":
                    extra = app.change(lambda: app.setting(a["key"], a.get("value")))
                elif path == "/api/filament":
                    app.change(lambda: app.filament(a["slot"], a.get("preset"), a.get("color")))
                elif path == "/api/slice":
                    app.slice()
                elif path == "/api/handoff":
                    extra = app.handoff(int(a["plate"]), a["via"])
                else:
                    raise ValueError(f"unknown address {path}")
                return {**app.state(), "result": extra}

    return Handler


def _plain(v):
    if isinstance(v, np.generic):
        return v.item()
    return str(v)


def serve(app, port):
    srv = ThreadingHTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)
    srv.daemon_threads = True
    srv.RequestHandlerClass = make_handler(app, srv.server_address[1])
    return srv


def run(port, live=False, browser=True):
    if not s.PREPARE_ONLY:
        raise SystemExit("the dashboard only runs in prepare-only mode")
    app = App(live)
    try:
        srv = serve(app, port)
    except OSError as e:
        app.close()
        raise SystemExit(f"port {port} cannot be used ({e.strerror}): is the dashboard already open at "
                         f"http://127.0.0.1:{port}/ ? Otherwise choose another one with --port") from None
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"Dashboard: {url}  (Ctrl+C to stop)", flush=True)
    if browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        app.close()
