"""The only way out of a browser box: a small proxy outside of it that reaches public websites and nothing else.

The gateway, Hermes, other programs on this machine and devices in the home network stay unreachable, no matter
what the model or a web page asks for. This process looks up each name and connects to that exact address.

Reading is free, sending is not: a request that carries data only passes to a website to which the person agreed. To
see that also for https, the proxy ends the encryption and starts it again. Its key exists for one browser only, no
other program trusts it, and the real certificate of the website is checked here.
"""

from __future__ import annotations

import base64
import contextlib
import datetime
import hashlib
import inspect
import ipaddress
import re
import select
import socket
import socketserver
import ssl
import threading
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import certifi
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

HEAD = 64 * 1024
IDLE = 300
READING = ("GET", "HEAD", "OPTIONS")
HEADER = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+:[^\r\n\0]*")
# The proxy sets the first ones itself. The others turn a harmless request into another one on some servers.
DROPPED = ("host", "connection", "proxy-", "keep-alive", "x-http-method", "x-method-override")


class Refused(Exception):
    pass


def public_address(host: str, port: int) -> tuple:
    """An address of a public server. A name that also points into a private network is refused."""
    if port < 1024 and port not in (80, 443):
        raise Refused(f"port {port} is not a website")
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise Refused(f"{host} was not found") from exc
    for *_, address in found:
        ip = ipaddress.ip_address(address[0].split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global or ip.is_multicast:
            raise Refused(f"{host} is not a public website")
    return found[0][4]


def website() -> ssl.SSLContext:
    """How this proxy checks the real website. New for each connection: inside of Hermes one slow website would
    otherwise block the others."""
    context = ssl.create_default_context()
    context.load_verify_locations(certifi.where())
    return context


class Certificates:
    """One key for one browser. `ca.pem` in the box holds only the public part."""

    def __init__(self, folder: Path):
        self._folder, self._lock, self._known = folder, threading.Lock(), {}
        self._key = ec.generate_private_key(ec.SECP256R1())
        self._name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "JARVIS browser box")])
        use = dict.fromkeys(inspect.signature(x509.KeyUsage).parameters, False) | {"key_cert_sign": True}
        self._ca = self._sign(self._name, x509.BasicConstraints(ca=True, path_length=0), x509.KeyUsage(**use))
        public = self._key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        self.pin = base64.b64encode(hashlib.sha256(public).digest()).decode()
        self.pem = self._ca.public_bytes(serialization.Encoding.PEM)

    def _sign(self, subject: x509.Name, *extensions: x509.ExtensionType) -> x509.Certificate:
        now = datetime.datetime.now(datetime.UTC)
        key = self._key.public_key()
        made = x509.CertificateBuilder().subject_name(subject).issuer_name(self._name).public_key(key)
        made = made.serial_number(x509.random_serial_number())
        made = made.not_valid_before(now - datetime.timedelta(days=1))
        made = made.not_valid_after(now + datetime.timedelta(days=30))
        for extension in extensions:
            made = made.add_extension(extension, critical=True)
        made = made.add_extension(x509.SubjectKeyIdentifier.from_public_key(key), critical=False)
        made = made.add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key), critical=False)
        return made.sign(self._key, hashes.SHA256())

    def context(self, host: str) -> ssl.SSLContext:
        with self._lock:
            if host not in self._known:
                try:
                    name = x509.IPAddress(ipaddress.ip_address(host))
                except ValueError:
                    name = x509.DNSName(host.encode("idna").decode())
                leaf = self._sign(x509.Name([]), x509.SubjectAlternativeName([name]))
                file = self._folder / "leaf.pem"  # outside of the box
                file.touch(0o600)
                file.write_bytes(
                    self._key.private_bytes(
                        serialization.Encoding.PEM,
                        serialization.PrivateFormat.PKCS8,
                        serialization.NoEncryption(),
                    )
                    + leaf.public_bytes(serialization.Encoding.PEM)
                    + self.pem
                )
                # Hermes replaces this class with one of truststore, which asks also a browser for a certificate.
                original = next(kind for kind in ssl.SSLContext.__mro__ if kind.__module__ == "ssl")
                context = original(ssl.PROTOCOL_TLS_SERVER)
                try:
                    context.load_cert_chain(file)
                finally:
                    file.unlink()
                self._known[host] = context
            return self._known[host]


def _available(end: socket.socket) -> bytes | None:
    """What can be read right now. None means nothing yet, which happens with encrypted connections."""
    wait = end.gettimeout()
    end.setblocking(False)
    try:
        return end.recv(65536)
    except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError):
        return None
    finally:
        end.settimeout(wait)


def _pipe(client: socket.socket, server: socket.socket, may_send: Callable[[], bool]) -> None:
    """A connection that carries data both ways. It ends with the first data after the permission is over."""
    ends = {client: server, server: client}
    while True:
        ready = [end for end in ends if isinstance(end, ssl.SSLSocket) and end.pending()]
        ready = ready or select.select(list(ends), [], [], IDLE)[0]
        if not ready:
            return
        for end in ready:
            data = _available(end)
            if data == b"" or (data and end is client and not may_send()):
                return
            if data:
                ends[end].sendall(data)


class _Handler(socketserver.BaseRequestHandler):
    server: WebProxy

    def handle(self) -> None:
        self.request.settimeout(IDLE)
        client = self.request
        with contextlib.suppress(OSError):
            try:
                lines, body = self._head(client)
                if lines[0].startswith("CONNECT "):
                    url = urlsplit(f"//{lines[0].split(' ')[1]}")
                    if not url.hostname or body:
                        raise Refused("only websites can be opened")
                    address = public_address(url.hostname, url.port or 443)
                    client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                    context = self.server.certificates.context(url.hostname)
                    client = context.wrap_socket(client, server_side=True)
                    lines, body = self._head(client)
                    self._forward(client, lines, body, "https", url.hostname, url.port or 443, address)
                else:
                    url = urlsplit(lines[0].split(" ")[1])
                    if not url.hostname or url.scheme != "http":
                        raise Refused("only websites can be opened")
                    address = public_address(url.hostname, url.port or 80)
                    self._forward(client, lines, body, "http", url.hostname, url.port or 80, address)
            except (Refused, ValueError, IndexError) as exc:
                text = f"JARVIS: {exc}\n".encode()
                client.sendall(
                    b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain; charset=utf-8\r\nConnection: close\r\n"
                    + f"Content-Length: {len(text)}\r\n\r\n".encode()
                    + text
                )
            # A client that is still sending would otherwise lose the answer.
            client.shutdown(socket.SHUT_WR)
            client.settimeout(2)
            for _ in range(100):
                if not client.recv(65536):
                    break
        with contextlib.suppress(OSError):
            if client is not self.request:
                client.close()

    @staticmethod
    def _head(client: socket.socket) -> tuple[list[str], bytes]:
        head = b""
        while b"\r\n\r\n" not in head:
            data = client.recv(8192)
            if not data or len(head) > HEAD:
                raise OSError("no request")
            head += data
        head, body = head.split(b"\r\n\r\n", 1)
        return head.decode("latin-1").split("\r\n"), body

    def _forward(self, client, lines, body, scheme, host, port, address) -> None:
        """Pass on one request per connection, so that the next one cannot go anywhere unchecked."""
        method, target, version = lines[0].split(" ")
        # A server may read a single line break as the end of a line, and so find a second request in a header.
        if re.search(r"[\r\n\0]", lines[0]) or not all(HEADER.fullmatch(line) for line in lines[1:]):
            raise Refused("this is not a valid request")
        names = {line.split(":")[0].lower() for line in lines[1:]}
        reading = method in READING and not names & {"upgrade", "transfer-encoding"}
        reading &= all(
            line.split(":")[1].strip() == "0"
            for line in lines[1:]
            if line.lower().startswith("content-length:")
        )
        if not reading and not self.server.may_send(host):
            self.server.not_sent[host] = None
            raise Refused(f"nothing was sent to {host}, because the person has not agreed to it")
        url = urlsplit(target)
        path = (url.path or "/") + (f"?{url.query}" if url.query else "")
        if not path.startswith("/"):
            raise Refused("this is not a valid request")
        kept = [line for line in lines[1:] if not line.lower().startswith(DROPPED)]
        shown = f"[{host}]" if ":" in host else host
        shown += "" if port == {"http": 80, "https": 443}[scheme] else f":{port}"
        connection = "Upgrade" if "upgrade" in names else "close"
        head = [f"{method} {path} {version}", f"Host: {shown}", *kept, f"Connection: {connection}", "", ""]
        try:
            server = socket.create_connection(address[:2], 20)
            if scheme == "https":
                server = website().wrap_socket(server, server_hostname=host)
        except OSError as exc:
            raise Refused(f"no safe connection to {host}: {exc}") from exc
        with server:
            server.settimeout(IDLE)
            server.sendall("\r\n".join(head).encode("latin-1"))
            if reading:
                while data := server.recv(65536):
                    client.sendall(data)
            else:
                server.sendall(body)
                _pipe(client, server, lambda: self.server.may_send(host))


class WebProxy(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, path: Path, keys: Path, may_send: Callable[[str], bool]):
        super().__init__(str(path), _Handler)
        self.certificates, self.may_send = Certificates(keys), may_send
        self.not_sent: dict[str, None] = {}
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def handle_error(self, request, client_address) -> None:
        pass  # a website or the browser closed the connection

    def close(self) -> None:
        self.shutdown()
        self.server_close()
