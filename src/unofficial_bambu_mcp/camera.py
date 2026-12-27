"""One picture from the printer's camera. P1 and A1 printers send JPEG frames on port 6000 (TLS, then a login
packet with the LAN access code; each frame comes after a 16-byte header with its size). It works with the printer
in cloud mode and only reads. H2C and P2S send a video stream instead (RTSPS on port 322), with LAN Only Liveview on."""
import importlib.util
import ipaddress
import json
import select
import socket
import struct
import subprocess
import sys
import threading
from io import BytesIO
from urllib.parse import quote

from . import printer

RTSPS_MODELS = {"31B": "H2C", "22E": "P2S"}           # by the start of the serial number
RTSPS_PORT = 322


def _read(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise printer.PrinterError(f"the camera closed the connection after {len(buf)} of {n} bytes")
        buf += chunk
    return buf


def read_frame(sock):
    """One JPEG frame from a connected, logged-in camera socket."""
    size = struct.unpack("<I", _read(sock, 16)[:4])[0]
    if not 0 < size < 20_000_000:
        raise printer.PrinterError(f"unexpected frame size from the camera ({size} bytes)")
    img = _read(sock, size)
    if img[:2] != b"\xff\xd8":
        raise printer.PrinterError("the camera did not send a JPEG picture")
    return img


def login_packet(code):
    return struct.pack("<IIII", 0x40, 0x3000, 0, 0) + b"bblp".ljust(32, b"\0") + code.encode().ljust(32, b"\0")


def _relay(listener, video, timeout):
    # FFmpeg cannot reliably pass verifyhost through RTSP. Only the local
    # decoder sees plaintext, over a single ephemeral loopback connection.
    try:
        here = f"rtsp://127.0.0.1:{listener.getsockname()[1]}".encode()
        there = f"rtsps://{video.getpeername()[0]}:{RTSPS_PORT}".encode()
        with listener.accept()[0] as local:
            listener.close()
            local.settimeout(timeout)
            video.settimeout(0.25)
            requests = bytearray()
            while True:
                ready = [video] if video.pending() else select.select([video, local], [], [], timeout)[0]
                if not ready:
                    break
                for src in ready:
                    try:
                        data = src.recv(65536)
                    except socket.timeout:
                        continue
                    if not data:
                        return
                    if src is local:
                        # Handle fragmented request lines. Leave Digest authorization intact.
                        requests.extend(data)
                        if len(requests) > 65536:
                            return
                        while b"\r\n\r\n" in requests:
                            request, _, requests = requests.partition(b"\r\n\r\n")
                            video.sendall(request.replace(here, there, 1) + b"\r\n\r\n")
                    else:
                        local.sendall(data.replace(there, here) if data.startswith(b"RTSP/") else data)
    except OSError:
        return


def _connect(ip, serial, timeout):
    try:
        raw = socket.create_connection((ip, RTSPS_PORT), timeout)
    except OSError as e:
        raise printer.PrinterError(f"the camera does not answer on port {RTSPS_PORT} ({e}): is LAN Only Liveview "
                                   "turned on at the printer?") from e
    return printer.secure(raw, serial, timeout)


def _decode(ip, code, timeout, serial):
    with _connect(ip, serial, timeout) as video, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(timeout)
        port = listener.getsockname()[1]
        thread = threading.Thread(target=_relay, args=(listener, video, timeout), daemon=True)
        thread.start()
        return _frame(f"rtsp://bblp:{quote(code, safe='')}@127.0.0.1:{port}/streaming/live/1",
                      {"rtsp_transport": "tcp", "allowed_media_types": "video"}, timeout)


def _frame(url, options, timeout):
    import av

    with av.open(url, format="rtsp", options=options, timeout=timeout) as stream:
        frame = next(stream.decode(video=0))
        out = BytesIO()
        frame.to_image().save(out, "JPEG", quality=90)
        return out.getvalue()


def _rtsps(ip, code, timeout, serial):
    # Keep the URL out of argv, MCP errors and FFmpeg logs. Bound even stalled native reads.
    host = ipaddress.ip_address(ip)
    if not host.is_private or host.version != 4 or host.is_unspecified:
        raise printer.PrinterError("expected the local IPv4 address of the printer")
    try:
        proc = subprocess.run(
            [sys.executable, "-m", __name__], input=json.dumps([str(host), code, timeout, serial]).encode(),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout + 2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        raise printer.PrinterError("camera timed out waiting for a frame; check LAN Only Liveview") from None
    if proc.returncode == 2:                          # a PrinterError: its text never holds the access code
        raise printer.PrinterError(proc.stdout.decode(errors="replace"))
    if proc.returncode or not proc.stdout.startswith(b"\xff\xd8"):
        raise printer.PrinterError("no RTSPS frame; check LAN Only Liveview and the LAN access code")
    return proc.stdout


def snapshot(serial=None, timeout=10.0):
    """JPEG bytes of what the camera sees now."""
    s, code = printer.credentials(serial)
    model = RTSPS_MODELS.get(s[:3])
    if model:
        if importlib.util.find_spec("av") is None:
            raise printer.PrinterError(f"{model} snapshots require PyAV: install unofficial-bambu-mcp[camera]")
        return _rtsps(printer.address(s), code, timeout, s)
    ip = printer.address(s)
    try:
        raw = socket.create_connection((ip, 6000), timeout=timeout)
    except ConnectionRefusedError as e:
        raise printer.PrinterError("no JPEG camera on port 6000 (RTSPS supported for H2C and P2S only)") from e
    except OSError as e:
        raise printer.PrinterError(f"cannot reach the printer's camera: {e}") from e
    with printer.secure(raw, s, timeout, hostname=ip) as sock:
        sock.settimeout(timeout)
        sock.sendall(login_packet(code))
        try:
            return read_frame(sock)
        except socket.timeout as e:
            raise printer.PrinterError("no picture from the camera (is it turned off in the printer's settings?)") from e


if __name__ == "__main__":
    try:
        sys.stdout.buffer.write(_decode(*json.load(sys.stdin)))
    except printer.PrinterError as e:
        sys.stdout.write(str(e))
        sys.exit(2)
    except Exception:
        sys.exit(1)
