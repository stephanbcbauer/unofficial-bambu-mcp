"""The access code goes only to the known printer: a fake printer on this computer, no real one is contacted."""
import datetime
import json
import socket
import ssl
import threading

import pytest

from unofficial_bambu_mcp import camera, lan, printer, sdcard, studio

x509 = pytest.importorskip("cryptography.x509")
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402

SERIAL, CODE = "01P00TEST000001", "secret-code"


def _cert(folder, name, issuer=None):
    """(certificate, key, PEM file with both). Self-signed without an issuer."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    ca = issuer is None
    signer = issuer[1] if issuer else key
    ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer[0].subject if issuer else subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
            .add_extension(ski, critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()), critical=False)
            .add_extension(x509.KeyUsage(True, False, False, False, False, ca, ca, False, False), critical=True)
            .sign(signer, hashes.SHA256()))
    path = folder / f"{name}-{cert.serial_number}.pem"
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return cert, key, str(path)


class FakePrinter:
    """Answers TLS on one local port with the given certificate and keeps every byte it gets."""

    def __init__(self, pem):
        self.got = b""
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(pem)
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                raw, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._talk, args=(raw,), daemon=True).start()

    def _talk(self, raw):
        raw.settimeout(2)
        try:
            with self.ctx.wrap_socket(raw, server_side=True) as s:
                self.got += s.recv(4096)
        except OSError:
            raw.close()


@pytest.fixture
def net(tmp_path, monkeypatch):
    """swap(pem): the device that answers from now on, on every port. Nothing outside this computer is reachable."""
    monkeypatch.setattr(printer, "CERTS", str(tmp_path / "conf" / "certificates.json"))
    monkeypatch.setattr(printer, "CACHE", str(tmp_path / "conf" / "printers.json"))
    monkeypatch.setattr(printer, "credentials", lambda serial=None: (SERIAL, CODE))
    monkeypatch.setattr(studio, "resources_dir", lambda: str(tmp_path))
    for module in (printer, lan):
        monkeypatch.setattr(module, "address", lambda serial: "127.0.0.1")
    (tmp_path / "cert").mkdir()
    real, now = socket.create_connection, {}
    monkeypatch.setattr(socket, "create_connection", lambda addr, timeout=None, *a, **k: real(("127.0.0.1", now["p"].port), timeout))
    printers = []

    def swap(pem):
        now["p"] = FakePrinter(pem)
        printers.append(now["p"])
        return now["p"]
    yield swap
    for p in printers:
        p.srv.close()


def _connect():
    printer.secure(socket.create_connection(("127.0.0.1", 1), 2), SERIAL, 2).close()


def _known():
    with open(printer.CERTS) as f:
        return json.load(f)[SERIAL]


def test_first_connection_and_match(net, tmp_path):
    net(_cert(tmp_path, SERIAL)[2])
    _connect()
    first = _known()
    _connect()
    assert _known() == first and len(first) == 64


@pytest.mark.parametrize("use", [
    lambda: printer.fetch_report("127.0.0.1", SERIAL, CODE, timeout=2),
    lambda: lan._Mqtt("127.0.0.1", SERIAL, CODE, timeout=2),
    lambda: camera.snapshot(timeout=2),
    lambda: sdcard.session().__enter__(),
], ids=["status", "commands", "camera", "sdcard"])
def test_another_device_never_gets_the_access_code(net, tmp_path, use):
    net(_cert(tmp_path, SERIAL)[2])
    _connect()
    known = _known()
    printer._remember(SERIAL, "127.0.0.1")
    other = net(_cert(tmp_path, SERIAL)[2])             # same name, another key
    with pytest.raises(printer.PrinterError, match="not show the certificate known"):
        use()
    assert CODE.encode() not in other.got
    assert _known() == known and SERIAL not in printer._cache()


def test_the_camera_login_reaches_the_known_printer(net, tmp_path):
    p = net(_cert(tmp_path, SERIAL)[2])
    _connect()
    with pytest.raises(printer.PrinterError):           # the fake sends no picture
        camera.snapshot(timeout=2)
    assert CODE.encode() in p.got


def test_new_certificate_signed_by_bambu(net, tmp_path):
    ca = _cert(tmp_path, "BBL Test CA")
    (tmp_path / "cert" / "printer.cer").write_bytes(ca[0].public_bytes(serialization.Encoding.PEM))
    net(_cert(tmp_path, SERIAL)[2])
    _connect()
    first = _known()
    net(_cert(tmp_path, "01P00TEST000002", ca)[2])      # signed, but for another printer
    with pytest.raises(printer.PrinterError):
        _connect()
    assert _known() == first
    net(_cert(tmp_path, SERIAL, ca)[2])
    _connect()
    assert _known() != first


def test_unreadable_list_is_not_an_empty_one(net, tmp_path):
    net(_cert(tmp_path, SERIAL)[2])
    _connect()
    with open(printer.CERTS, "w") as f:
        f.write("{broken")
    with pytest.raises(printer.PrinterError, match="cannot read the known printer certificates"):
        _connect()
