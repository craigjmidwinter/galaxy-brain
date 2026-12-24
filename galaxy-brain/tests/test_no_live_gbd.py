"""No test may reach a real gbd on this machine, by any address or any of its ports.

Found on a Windows runner, 2026-12-08: while the suite ran there, the LIVE gbd on 127.0.0.1:8787
logged an auth refusal for an unknown bearer from loopback. The dialler was a `bin/gbd --once`
child started as a runner whose scratch `conductor.json` said 127.0.0.1 with the default port, so
it tailed the operator's daemon with a scratch token. On a machine with no gbd that is a quiet
connection refused; on a fleet machine it is a request to the real daemon, carrying a bearer.

So unittest discovery imports this module (it imports every module before it runs any test),
and from then on two things are refused with `AssertionError`:

* a TCP `socket.socket.connect` / `connect_ex` to THIS MACHINE on a live gbd port, and
* starting a subprocess whose scratch conductor record (`GB_CONDUCTOR`/`FABRIC_CONDUCTOR`, else
  `conductor.json` under `GB_STATE`/`FABRIC_STATE`) names this machine on a live gbd port. A
  child does not inherit the socket patch, and the record is its only source for that dial.

"This machine" is every form that reaches a local listener: all of 127.0.0.0/8 and ::1, the
unspecified 0.0.0.0 and ::, IPv4-mapped forms of those, names (resolved before the check, so
`localhost` and the host's own name count), and every address of this host's interfaces,
enumerated once when this module loads (`transport.local_addresses`, `getaddrinfo` on the host
name, and the source address the kernel picks for a UDP socket aimed at RFC 5737/3849
documentation addresses, which sends nothing). No real address or host name is written here.
The live ports are gbd's default and the two loopback ports its SSH tunnels use.

`AssertionError`, not `OSError`: an `OSError` would be mapped to `Unreachable` and swallowed as
"peer offline", which is exactly how the dial went unnoticed. A test that needs a daemon binds
127.0.0.1:0 and uses the port it was given. A UDP connect is left alone: it sends nothing, and
`addresses.route_address` uses one to ask the kernel which interface reaches the conductor.
"""
from __future__ import annotations

import ipaddress
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.request

from galaxybrain import transport

#: gbd's default port, and the loopback ports its SSH tunnels forward.
LIVE_PORTS = frozenset((transport.DEFAULT_PORT, 18787, 18788))

_REAL_CONNECT = socket.socket.connect
_REAL_CONNECT_EX = socket.socket.connect_ex
_REAL_POPEN_INIT = subprocess.Popen.__init__


def _ip(text):
    """An `ipaddress` object (IPv4-mapped IPv6 unwrapped), or None for a name or junk."""
    try:
        ip = ipaddress.ip_address(str(text).strip("[]").split("%")[0])
    except ValueError:
        return None
    mapped = getattr(ip, "ipv4_mapped", None)
    return mapped or ip


def _route_source(family, probe):
    """The local address the kernel would send from toward `probe` (documentation space).

    A UDP connect only picks a route; no packet is sent.
    """
    sock = None
    try:
        sock = socket.socket(family, socket.SOCK_DGRAM)
        sock.connect((probe, 9))
        return sock.getsockname()[0]
    except OSError:
        return None
    finally:
        if sock is not None:
            sock.close()


def _own_addresses():
    found = []
    try:
        found.extend(transport.local_addresses() or [])
    except Exception:                                            # noqa: BLE001
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            found.append(info[4][0])
    except (OSError, UnicodeError):
        pass
    found.append(_route_source(socket.AF_INET, "192.0.2.1"))
    found.append(_route_source(socket.AF_INET6, "2001:db8::1"))
    out = set()
    for addr in found:
        ip = _ip(addr or "")
        if ip is not None:
            out.add(ip)
    return frozenset(out)


#: This host's own interface addresses, measured once at load (before any test replaces
#: `transport.local_addresses`).
OWN_ADDRESSES = _own_addresses()


def _is_this_machine_ip(ip):
    return ip.is_loopback or ip.is_unspecified or ip in OWN_ADDRESSES


def is_this_machine(host):
    """True when `host` (an address or a name) reaches a listener on this machine."""
    host = str(host if host is not None else "").strip()
    if host == "":
        return True                     # connect(("", port)) is the local host
    ip = _ip(host)
    if ip is not None:
        return _is_this_machine_ip(ip)
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        return False                    # a name that does not resolve reaches nothing
    return any(_is_this_machine_ip(_ip(info[4][0])) for info in infos
               if _ip(info[4][0]) is not None)


def is_live_gbd(address):
    """True for an AF_INET/AF_INET6 address that is this machine on a live gbd port."""
    if not isinstance(address, tuple) or len(address) < 2:
        return False
    try:
        port = int(address[1])
    except (TypeError, ValueError):
        return False
    return port in LIVE_PORTS and is_this_machine(address[0])


def _refuse(address):
    msg = ("test would reach a live gbd at %s:%s; bind a scratch server on 127.0.0.1:0 "
           "instead (tests/test_no_live_gbd.py)" % (address[0], address[1]))
    sys.stderr.write("NO-LIVE-GBD: %s\n" % msg)
    raise AssertionError(msg)


def _guarded_connect(self, address):
    if self.type == socket.SOCK_STREAM and is_live_gbd(address):
        _refuse(address)
    return _REAL_CONNECT(self, address)


def _guarded_connect_ex(self, address):
    if self.type == socket.SOCK_STREAM and is_live_gbd(address):
        _refuse(address)
    return _REAL_CONNECT_EX(self, address)


def conductor_dial(env):
    """`(host, port)` a child with `env` would tail as its conductor, or None.

    Only for an env that names its own state (`GB_CONDUCTOR`/`FABRIC_CONDUCTOR`, else
    `GB_STATE`/`FABRIC_STATE`): a child on the developer's real home is not this guard's to read.
    """
    path = env.get("GB_CONDUCTOR") or env.get("FABRIC_CONDUCTOR")
    if not path:
        state = env.get("GB_STATE") or env.get("FABRIC_STATE")
        if not state:
            return None
        path = os.path.join(os.path.expanduser(state), transport.CONDUCTOR_FILE)
    try:
        with open(os.path.expanduser(path), "r", encoding="utf-8") as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(rec, dict) or not rec:
        return None
    url = str(rec.get("url") or "")
    if url:
        from urllib.parse import urlsplit
        try:
            parts = urlsplit(url)
            return (parts.hostname or "", parts.port or transport.DEFAULT_PORT)
        except ValueError:
            return None
    try:
        return (str(rec.get("host") or ""), int(rec.get("port") or transport.DEFAULT_PORT))
    except (TypeError, ValueError):
        return None


def _guarded_popen_init(self, *args, **kwargs):
    env = kwargs.get("env")
    target = conductor_dial(os.environ if env is None else env)
    if target and is_live_gbd(target):
        _refuse(target)
    return _REAL_POPEN_INIT(self, *args, **kwargs)


socket.socket.connect = _guarded_connect
socket.socket.connect_ex = _guarded_connect_ex
subprocess.Popen.__init__ = _guarded_popen_init


class NoLiveGbdGuardTest(unittest.TestCase):

    def setUp(self):
        self.state = tempfile.mkdtemp(prefix="gb-nolive-")
        self.addCleanup(shutil.rmtree, self.state, True)
        self.env = dict(os.environ, GB_STATE=self.state, FABRIC_STATE=self.state)
        self.env.pop("GB_CONDUCTOR", None)
        self.env.pop("FABRIC_CONDUCTOR", None)

    def _socket(self, host):
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        try:
            return socket.socket(family, socket.SOCK_STREAM)
        except OSError:
            self.skipTest("no IPv6 socket on this host")

    def _write_conductor(self, rec):
        with open(os.path.join(self.state, transport.CONDUCTOR_FILE), "w",
                  encoding="utf-8") as f:
            json.dump(rec, f)

    def assert_refused(self, host, ports=LIVE_PORTS):
        """A TCP dial AND a child whose conductor record names it are both refused."""
        for port in sorted(ports):
            with self.subTest(host=host, port=port):
                self.assertTrue(is_live_gbd((host, port)))
                sock = self._socket(host)
                try:
                    with self.assertRaises(AssertionError):
                        sock.connect((host, port))
                    with self.assertRaises(AssertionError):
                        sock.connect_ex((host, port))
                finally:
                    sock.close()
                self._write_conductor({"name": "c", "host": host, "port": port})
                with self.assertRaises(AssertionError):
                    subprocess.run([sys.executable, "-c", "pass"], env=self.env)

    # ----- one test per address form ------------------------------------------------------

    def test_ipv4_loopback(self):
        self.assert_refused("127.0.0.1")

    def test_another_127_address(self):
        self.assert_refused("127.45.6.7")

    def test_ipv6_loopback(self):
        self.assert_refused("::1")

    def test_localhost_is_resolved_before_the_check(self):
        self.assert_refused("localhost")

    def test_ipv4_unspecified(self):
        self.assert_refused("0.0.0.0")

    def test_ipv6_unspecified(self):
        self.assert_refused("::")

    def test_ipv4_mapped_loopback(self):
        self.assertTrue(is_live_gbd(("::ffff:127.0.0.1", transport.DEFAULT_PORT)))

    def test_this_hosts_own_non_loopback_address(self):
        own = sorted(str(ip) for ip in OWN_ADDRESSES
                     if not ip.is_loopback and not ip.is_unspecified and not ip.is_link_local)
        if not own:
            self.skipTest("this host reports no non-loopback interface address")
        self.assert_refused(own[0])

    # ----- one test per port ----------------------------------------------------------------

    def test_port_8787(self):
        self.assertEqual(8787, transport.DEFAULT_PORT)
        self.assert_refused("127.0.0.1", ports=(8787,))

    def test_port_18787(self):
        self.assert_refused("127.0.0.1", ports=(18787,))

    def test_port_18788(self):
        self.assert_refused("127.0.0.1", ports=(18788,))

    # ----- the edges ------------------------------------------------------------------------

    def test_the_guard_is_installed(self):
        self.assertIs(socket.socket.connect, _guarded_connect)
        self.assertIs(socket.socket.connect_ex, _guarded_connect_ex)
        self.assertIs(subprocess.Popen.__init__, _guarded_popen_init)

    def test_an_http_dial_fails_loudly_rather_than_as_a_url_error(self):
        """urllib wraps an OSError into URLError, which transport maps to Unreachable."""
        with self.assertRaises(AssertionError):
            urllib.request.urlopen("http://localhost:%d/api/health" % transport.DEFAULT_PORT,
                                   timeout=2)

    def test_a_conductor_url_and_a_default_port_are_both_read(self):
        for rec in ({"name": "c", "host": "127.0.0.1"},
                    {"name": "c", "url": "http://localhost:18788"}):
            with self.subTest(rec=rec):
                self._write_conductor(rec)
                with self.assertRaises(AssertionError):
                    subprocess.run([sys.executable, "-c", "pass"], env=self.env)

    def test_a_scratch_port_and_a_foreign_address_are_untouched(self):
        self.assertFalse(is_live_gbd(("127.0.0.1", 0)))
        self.assertFalse(is_live_gbd(("127.0.0.1", transport.DEFAULT_PORT + 1)))
        self.assertFalse(is_live_gbd(("192.0.2.1", transport.DEFAULT_PORT)))
        self.assertFalse(is_live_gbd(("no-such-host.invalid", transport.DEFAULT_PORT)))
        self._write_conductor({"name": "c", "host": "127.0.0.1", "port": 1})
        self.assertEqual(0, subprocess.run([sys.executable, "-c", "pass"],
                                           env=self.env).returncode)

    def test_a_udp_route_lookup_sends_nothing_and_is_allowed(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("127.0.0.1", transport.DEFAULT_PORT))
        finally:
            sock.close()


if __name__ == "__main__":
    unittest.main()
