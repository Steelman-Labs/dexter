import datetime
import hashlib
import ssl
import threading

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from websockets.sync.client import connect
from websockets.sync.server import serve

from vla_client.session import ApiError, PinMismatch, SessionView, tls_connect_options

SESSION = {"id": "s1", "status": "open", "model": "m", "queue_position": None}
PIN = "a" * 64


def make_certificate(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_file.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    return cert_file, key_file, hashlib.sha256(certificate.public_bytes(serialization.Encoding.DER)).hexdigest()


@pytest.fixture
def tls_server(tmp_path):
    cert_file, key_file, pin = make_certificate(tmp_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)
    with serve(lambda ws: ws.send(b"hello"), "127.0.0.1", 0, ssl=context) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"wss://127.0.0.1:{server.socket.getsockname()[1]}", pin
        server.shutdown()


def test_the_right_pin_connects(tls_server):
    url, pin = tls_server
    with connect(url, **tls_connect_options(url, pin)) as ws:
        assert b"hello" == ws.recv()
        assert "TLSv1.2" == ws.socket.version()


def test_a_wrong_pin_is_refused_with_both_fingerprints(tls_server):
    url, pin = tls_server
    with pytest.raises(PinMismatch) as refused:
        connect(url, **tls_connect_options(url, PIN))
    assert f"expected SHA-256 {PIN}, received {pin}" in str(refused.value)


def test_a_pin_needs_a_wss_address():
    with pytest.raises(ValueError, match="needs a wss:// address"):
        tls_connect_options("ws://pod/ws", PIN)


def test_without_a_pin_the_certificate_is_checked_and_tls_stays_at_1_2():
    context = tls_connect_options("wss://pod/ws", None)["ssl"]
    assert (ssl.CERT_REQUIRED, True) == (context.verify_mode, context.check_hostname)
    assert ssl.TLSVersion.TLSv1_2 is context.maximum_version


def test_a_plain_address_gets_no_tls_options():
    assert {} == tls_connect_options("ws://pod/ws", None)


def test_the_session_view_reads_the_pin():
    view = SessionView.parse({**SESSION, "client_url": "wss://1.2.3.4:5/vla/0/ws", "client_cert_sha256": PIN})
    assert PIN == view.client_cert_sha256


def test_the_session_view_without_a_pin_has_none():
    assert None is SessionView.parse({**SESSION, "client_url": "wss://pod/ws"}).client_cert_sha256


def test_a_malformed_pin_is_an_unknown_session_view():
    with pytest.raises(ApiError):
        SessionView.parse({**SESSION, "client_url": "wss://pod/ws", "client_cert_sha256": "NOPE"})
