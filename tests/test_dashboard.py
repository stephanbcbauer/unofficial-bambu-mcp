"""The dashboard's web server, over HTTP as the page uses it. Slicing itself is not run here."""
import http.client
import json
import os
import subprocess
import sys
import threading

import numpy as np
import pytest

from unofficial_bambu_mcp import geometry, presets, printer, slicer, studio
from unofficial_bambu_mcp import server as s
from unofficial_bambu_mcp.dashboard import app as dash

pytestmark = pytest.mark.skipif(not studio.profile_roots(), reason="Bambu Studio profiles not installed")


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("UBMCP_DIR", str(tmp_path))
    monkeypatch.setenv("UBMCP_DEFAULT_PRINTER", "P2S")

    def no_printer(*a, **k):
        raise AssertionError("the dashboard talked to the printer")
    for name in ("status", "fetch_report", "discover", "address"):
        monkeypatch.setattr(printer, name, no_printer)
    a = dash.App()
    srv = dash.serve(a, 0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def call(method, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        c.request(method, path, json.dumps(body) if isinstance(body, dict) else body, headers)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, json.loads(data) if "json" in r.getheader("Content-Type") else data
    call.app, call.port, call.dir = a, port, tmp_path
    yield call
    srv.shutdown()
    srv.server_close()
    a.close()
    s.S.project = s.S.saved = s.S.sliced = s.S.watch = None


def _stl(tmp_path, *size):
    p = geometry.save_stl(str(tmp_path / "x.stl"), *geometry.box(*size))
    with open(p, "rb") as f:
        return f.read()


def test_model_to_saved_project(web):
    st, d = web("POST", "/api/upload?name=Halter.stl", _stl(web.dir, 20, 30, 10))
    assert st == 200 and d["name"] == "Halter" and "P2S" in d["printer"]
    o = d["plates"][0]["objects"][0]
    assert o["size_mm"] == [20, 30, 10]
    st, raw = web("GET", f"/api/mesh?object={o['id']}")
    n = int(np.frombuffer(raw[:4], "<u4")[0])
    v = np.frombuffer(raw[4:4 + n * 36], "<f4").reshape(-1, 3)
    assert n == 12 and len(raw) == 4 + n * 37
    assert np.allclose(v.min(0), [-10, -15, 0]) and np.allclose(v.max(0), [10, 15, 10])
    st, d = web("POST", "/api/object", {"id": o["id"], "action": "rotate", "axis": "x", "degrees": 90})
    assert d["plates"][0]["objects"][0]["size_mm"] == [20, 10, 30] and d["undo"] == 2
    st, d = web("POST", "/api/setting", {"key": "wall_loops", "value": "4"})
    assert d["quick"]["wall_loops"] == "4"
    st, d = web("POST", "/api/undo", {})
    assert "wall_loops" not in d["overrides"]
    st, d = web("POST", "/api/undo", {})
    assert d["plates"][0]["objects"][0]["size_mm"] == [20, 30, 10]
    st, d = web("POST", "/api/save", {"name": "a/b"})
    assert os.path.basename(d["result"]["saved"]) == "a_b.3mf" and not d["dirty"]
    assert [p["name"] for p in web("GET", "/api/projects")[1]["projects"]] == ["a_b.3mf"]
    assert web("POST", "/api/open", {"name": "a_b.3mf"})[0] == 200
    assert web("POST", "/api/open", {"name": "../a_b.3mf"})[0] == 400


def test_a_change_that_fails_leaves_the_project(web):
    d = web("POST", "/api/upload?name=a.stl", _stl(web.dir, 20, 20, 20))[1]
    st, e = web("POST", "/api/upload?name=big.stl", _stl(web.dir, 400, 20, 20))
    assert st == 400 and e["error"]
    after = web("GET", "/api/state")[1]
    assert after["revision"] == d["revision"] and after["undo"] == d["undo"] and len(after["plates"][0]["objects"]) == 1


def test_nothing_reaches_the_printer(web, monkeypatch):
    d = web("GET", "/api/status")[1]                              # the fixture fails any contact with the printer
    assert d["simulated"] and d["state"] == "printing" and d["ams_trays"][3]["empty"]
    web("POST", "/api/upload?name=a.stl", _stl(web.dir, 20, 20, 20))
    monkeypatch.setattr(slicer, "export_plate", lambda *a, **k: pytest.fail("made a print file"))
    for via in ("lan", "auto", "bambu_connect", ""):
        assert web("POST", "/api/handoff", {"plate": 1, "via": via})[0] == 400
    assert web("POST", "/api/setting", {"key": "post_process", "value": "/bin/sh"})[0] == 400


def test_main_turns_prepare_only_on():
    code = """if True:
        import http.server, sys
        import unofficial_bambu_mcp.dashboard as d
        def stop(self):
            raise KeyboardInterrupt
        http.server.ThreadingHTTPServer.serve_forever = stop
        sys.argv = ["x", "--no-browser", "--port", "0"]
        d.main()
        from unofficial_bambu_mcp import server
        print("prepare only:", server.PREPARE_ONLY)"""
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                       env={**os.environ, "UBMCP_MODE": "full"})
    assert "prepare only: True" in r.stdout, r.stderr


def test_other_websites_are_refused(web):
    assert web("GET", "/api/state", Host="evil.example")[0] == 403
    assert web("POST", "/api/new", {}, Origin="https://evil.example")[0] == 403
    assert web("POST", "/api/new", {}, Origin=f"http://127.0.0.1:{web.port}")[0] == 200


def test_layer_index_matches_layer_paths():
    g = "\n".join(["G1 X1 Y1", "; CHANGE_LAYER", "; Z_HEIGHT: 0.2", "; FEATURE: Outer wall", "G1 X5 Y1 E1", "M620 S1A",
                   "; CHANGE_LAYER", "; Z_HEIGHT: 0.4", "; FEATURE: Brim", "G1 X5 Y6 E1", "G2 X7 Y6 I1 J0 E1"])
    ix = dash.GcodeIndex(g)
    for n in (1, 2):
        segs, k, z, total = slicer.layer_paths(g, n)
        d = ix.layer(n)
        assert (d["layer"], d["layers"], d["z"]) == (k, total, z)
        flat = [x for vals in d["features"].values() for x in vals]
        assert flat == pytest.approx([v for q in segs for v in (*q[:4], q[4])], abs=0.006)


def test_search_skips_presets_without_their_parent():
    found = presets.search("filament", "", "P2S", 1000)
    assert any(f["name"].startswith("Bambu PLA Basic") for f in found)


def test_checks_name_the_problem_in_german(web):
    v, tris = geometry.box(10, 10, 60)
    geometry.save_stl(str(web.dir / "x.stl"), v, tris[:-1])
    with open(web.dir / "x.stl", "rb") as f:
        web("POST", "/api/upload?name=Stab.stl", f.read())
    found = web("GET", "/api/checks")[1]
    assert found[0]["level"] == "problem" and "nicht geschlossen" in found[0]["text"]
    risk = " ".join(c["text"] for c in found[1:])
    assert "60 mm hoch bei nur 10 mm Breite" in risk and "Rand auf Außen" in risk and "set_object" not in risk


def test_new_filament_slot_without_a_name(web):
    st, d = web("POST", "/api/filament", {"slot": 2})
    assert st == 200 and d["filaments"][1]["preset"] == "Bambu PLA Basic @BBL P2S"
