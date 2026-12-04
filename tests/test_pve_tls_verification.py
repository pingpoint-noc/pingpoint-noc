"""Verifying the hypervisor's certificate: a CA file turns it on, for the poller and for the consoles."""

import datetime
import http.server
import ipaddress
import json
import ssl
import tempfile
import threading
import unittest
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from api.console import ConsoleSettings
from collectors.proxmox.client import ProxmoxApiClient, ProxmoxUnreachableError
from collectors.proxmox.poller import resolve_proxmox_credentials
from tools import pve_ca


def make_ca(name):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    return key, cert


def make_leaf(ca_key, ca_cert):
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "pve-test")]))
            .issuer_name(ca_cert.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    return key, cert


def pem(cert):
    return cert.public_bytes(serialization.Encoding.PEM)


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"data": {"ok": True}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class TlsVerificationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        base = Path(cls.dir.name)
        ca_key, ca_cert = make_ca("pve-test-ca")
        _other_key, other_cert = make_ca("somebody-else")
        leaf_key, leaf_cert = make_leaf(ca_key, ca_cert)
        (base / "ca.pem").write_bytes(pem(ca_cert))
        (base / "other.pem").write_bytes(pem(other_cert))
        (base / "leaf.pem").write_bytes(pem(leaf_cert) + pem(ca_cert))
        (base / "leaf.key").write_bytes(leaf_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(base / "leaf.pem"), str(base / "leaf.key"))
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.ca = str(base / "ca.pem")
        cls.other = str(base / "other.pem")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.dir.cleanup()

    def client(self, **kwargs):
        return ProxmoxApiClient("127.0.0.1", port=self.port, token_id="u@pve!t", token_secret="s", timeout=3, **kwargs)

    def test_with_the_right_ca_the_client_talks_to_the_hypervisor(self):
        self.assertEqual(self.client(verify_ssl=True, ca_cert_path=self.ca).get("/version"), {"ok": True})

    def test_with_another_ca_the_client_refuses_before_sending_anything(self):
        with self.assertRaises(ProxmoxUnreachableError):
            self.client(verify_ssl=True, ca_cert_path=self.other).get("/version")

    def test_without_a_ca_nothing_is_checked_as_before(self):
        self.assertEqual(self.client().get("/version"), {"ok": True})

    def test_the_check_tool_says_whether_the_certificate_chains_to_the_ca(self):
        ok, name = pve_ca.check("127.0.0.1", self.port, self.ca)
        self.assertEqual((ok, name), (True, "pve-test"))
        refused, reason = pve_ca.check("127.0.0.1", self.port, self.other)
        self.assertFalse(refused)
        self.assertIn("does not chain", reason)

    def test_a_ca_in_the_environment_turns_verification_on_for_the_poller(self):
        device = {"id": "pve1", "poll_config_json": json.dumps({"token_id": "u@pve!t", "token_secret": "s"})}
        plain = resolve_proxmox_credentials(device, environ={})
        self.assertEqual((plain["verify_ssl"], plain["ca_file"]), (False, ""))
        per_device = resolve_proxmox_credentials(device, environ={"MININOC_PVE_PVE1_CA_FILE": "/x/ca.pem"})
        self.assertEqual((per_device["verify_ssl"], per_device["ca_file"]), (True, "/x/ca.pem"))
        generic = resolve_proxmox_credentials(device, environ={"MININOC_PVE_CA_FILE": "/y/ca.pem"})
        self.assertEqual(generic["ca_file"], "/y/ca.pem")

    def test_a_ca_file_turns_verification_on_for_the_consoles_too(self):
        off = ConsoleSettings({"MININOC_PVE_CONSOLE_TOKEN_ID": "a@pve!b", "MININOC_PVE_CONSOLE_SECRET": "x"})
        self.assertFalse(off.verify_tls)
        on = ConsoleSettings({"MININOC_PVE_CONSOLE_TOKEN_ID": "a@pve!b", "MININOC_PVE_CONSOLE_SECRET": "x",
                              "MININOC_PVE_CA_FILE": "/z/ca.pem"})
        self.assertTrue(on.verify_tls)
        self.assertEqual(on.ca_file, "/z/ca.pem")


if __name__ == "__main__":
    unittest.main()
