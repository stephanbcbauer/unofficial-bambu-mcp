"""printer_camera with a P2S that streams video: a small RTSPS server on this computer, no real printer."""
import hashlib
import re
import socket
import ssl
import struct
import threading
from fractions import Fraction
from io import BytesIO

import pytest
from PIL import Image
from test_certificate import CODE, _cert

from unofficial_bambu_mcp import camera, printer

av = pytest.importorskip("av")
SERIAL = "22E00TEST000001"


def _h264():
    """NAL units of six seconds of blue frames."""
    enc = av.CodecContext.create("libx264", "w")
    enc.width, enc.height, enc.pix_fmt = 320, 180, "yuv420p"
    enc.options = {"tune": "zerolatency", "x264-params": "keyint=1"}
    enc.time_base = Fraction(1, 10)
    frames = []
    for i in range(60):
        f = av.VideoFrame.from_image(Image.new("RGB", (320, 180), (0, 0, 255))).reformat(format="yuv420p")
        f.pts = i
        frames += [[n for n in re.split(rb"\x00\x00\x00?\x01", bytes(p)) if n] for p in enc.encode(f)]
    return frames


def _packets(frames):
    """RTP over the RTSP connection, long units split (FU-A)."""
    seq = 0
    for i, nals in enumerate(frames):
        parts = []
        for n in nals:
            if len(n) < 1200:
                parts.append(n)
                continue
            body = [n[1:][k:k + 1200] for k in range(0, len(n) - 1, 1200)]
            for k, b in enumerate(body):
                flag = 0x80 if k == 0 else 0x40 if k == len(body) - 1 else 0
                parts.append(bytes([(n[0] & 0xE0) | 28, flag | (n[0] & 0x1F)]) + b)
        for k, x in enumerate(parts):
            rtp = struct.pack("!BBHII", 0x80, 96 | (0x80 if k == len(parts) - 1 else 0), seq, i * 9000, 1) + x
            seq += 1
            yield b"$\0" + struct.pack("!H", len(rtp)) + rtp


class P2S:
    def __init__(self, pem):
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(pem)
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port, self.got, self.logins = self.srv.getsockname()[1], b"", 0
        self.frames = _h264()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                raw, _ = self.srv.accept()
                raw.settimeout(5)
                with self.ctx.wrap_socket(raw, server_side=True) as s:
                    self._serve(s)
            except OSError:
                if self.srv.fileno() < 0:
                    return

    def _allowed(self, req, method):
        a = dict(re.findall(r'(\w+)="([^"]*)"', req))
        def md5(x):
            return hashlib.md5(x.encode()).hexdigest()
        return a.get("response") == md5(f"{md5(f'bblp:cam:{CODE}')}:n1:{md5(f'{method}:' + a.get('uri', ''))}")

    def _serve(self, s):
        buf = b""
        while True:
            while b"\r\n\r\n" not in buf:
                d = s.recv(4096)
                if not d:
                    return
                self.got += d
                buf += d
            req, _, buf = buf.partition(b"\r\n\r\n")
            req = req.decode()
            method, cseq = req.split()[0], re.search(r"CSeq: (\d+)", req)[1]
            head, body = f"CSeq: {cseq}\r\nSession: 7\r\n", ""
            if method != "OPTIONS" and not self._allowed(req, method):
                s.sendall(f'RTSP/1.0 401 Unauthorized\r\n{head}WWW-Authenticate: Digest realm="cam", nonce="n1"\r\n\r\n'.encode())
                continue
            self.logins += method == "DESCRIBE"
            if method == "OPTIONS":
                head += "Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN\r\n"
            if method == "DESCRIBE":
                body = "v=0\r\no=- 1 1 IN IP4 0.0.0.0\r\ns=x\r\nt=0 0\r\nm=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\n" \
                       "a=fmtp:96 packetization-mode=1\r\na=control:track1\r\n"
                head += f"Content-Base: rtsps://127.0.0.1:{self.port}/streaming/live/1/\r\nContent-Type: application/sdp\r\n"
            if method == "SETUP":
                head += "Transport: RTP/AVP/TCP;unicast;interleaved=0-1\r\n"
            s.sendall(f"RTSP/1.0 200 OK\r\n{head}Content-Length: {len(body)}\r\n\r\n{body}".encode())
            if method == "PLAY":
                for p in _packets(self.frames):
                    s.sendall(p)


@pytest.fixture
def p2s(tmp_path, monkeypatch):
    monkeypatch.setattr(printer, "CERTS", str(tmp_path / "certificates.json"))
    monkeypatch.setattr(printer, "CACHE", str(tmp_path / "printers.json"))
    p = P2S(_cert(tmp_path, SERIAL)[2])
    monkeypatch.setattr(camera, "RTSPS_PORT", p.port)
    yield p
    p.srv.close()


def test_a_picture_from_the_stream(p2s):
    jpg = camera._decode("127.0.0.1", CODE, 5, SERIAL)
    img = Image.open(BytesIO(jpg)).convert("RGB")
    r, g, b = img.getpixel((160, 90))
    assert img.size == (320, 180) and b > 200 and r < 60 and g < 60
    assert p2s.logins == 1 and CODE.encode() not in p2s.got        # only the digest of the code is sent


def test_another_device_gets_no_login(p2s):
    printer._know_certificate(SERIAL, "0" * 64)
    with pytest.raises(printer.PrinterError, match="not show the certificate known"):
        camera._decode("127.0.0.1", CODE, 2, SERIAL)
    assert p2s.got == b""


def test_the_reason_reaches_the_user(monkeypatch):
    """Through the separate process: nothing listens on port 322 of this computer."""
    monkeypatch.setenv("BAMBU_PRINTER_IP", "127.0.0.1")
    monkeypatch.setattr(printer, "credentials", lambda serial=None: (SERIAL, CODE))
    with pytest.raises(printer.PrinterError, match="LAN Only Liveview") as e:
        camera.snapshot(timeout=3)
    assert "port 322" in str(e.value) and CODE not in str(e.value)
