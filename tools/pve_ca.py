"""Check a Proxmox host's certificate against its certificate authority, so the NOC can verify the hypervisor it talks to.

Proxmox signs each node's certificate with its own CA (`/etc/pve/pve-root-ca.pem` on the host), which no system store knows.
With that file named in `MININOC_PVE_<DEVICE_ID>_CA_FILE` (the poller) and `MININOC_PVE_CONSOLE_CA_FILE` (the consoles), the NOC
checks that the machine it sends its API token to holds a certificate from that CA, instead of accepting anything. The CA
certificate is public, not a secret: copy it from the hypervisor to the NOC's machine (with scp, for example), then run

    python -m tools.pve_ca --host <hypervisor address> [--port 8006] --ca-file <path of the copied file>

which connects with that file and says whether the hypervisor's certificate chains to it.
"""

import argparse
import socket
import ssl
import sys


def check(host, port, ca_file, timeout=5.0):
    """(True, name) when the certificate of host:port chains to ca_file; (False, reason) otherwise."""
    context = ssl.create_default_context(cafile=ca_file)
    context.check_hostname = False  # reached by IP address; the chain is what is checked
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT  # Proxmox's CA has no key usage extension, which Python 3.13 refuses by default
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as raw:
            with context.wrap_socket(raw) as tls:
                subject = dict(item[0] for item in tls.getpeercert().get("subject", ()))
                return True, subject.get("commonName", "")
    except ssl.SSLCertVerificationError as exc:
        return False, "the certificate does not chain to that CA (%s)" % exc.verify_message
    except (OSError, ssl.SSLError) as exc:
        return False, "could not connect: %s" % exc


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check a Proxmox host's certificate against its CA file")
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=8006)
    parser.add_argument("--ca-file", required=True)
    args = parser.parse_args(argv)
    ok, detail = check(args.host, args.port, args.ca_file)
    print(("OK: the certificate of %s chains to the CA" % detail) if ok else ("FAILED: " + detail))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
