"""The only way out of a browser box: a small proxy outside of it that reaches public websites and nothing else.

The gateway, Hermes, other programs on this machine and devices in the home network stay unreachable, no matter
what the model or a web page asks for. This process looks up each name and connects to that exact address.
"""

from __future__ import annotations

import contextlib
import ipaddress
import select
import socket
import socketserver
import threading
from pathlib import Path
from urllib.parse import urlsplit

HEAD = 64 * 1024
IDLE = 300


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


def _pipe(a: socket.socket, b: socket.socket) -> None:
    ends = {a: b, b: a}
    while ready := select.select(list(ends), [], [], IDLE)[0]:
        for end in ready:
            data = end.recv(65536)
            if not data:
                return
            ends[end].sendall(data)


class _Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        self.request.settimeout(IDLE)
        with contextlib.suppress(OSError):
            head = b""
            while b"\r\n\r\n" not in head:
                data = self.request.recv(8192)
                if not data or len(head) > HEAD:
                    return
                head += data
            head, body = head.split(b"\r\n\r\n", 1)
            try:
                self._forward(head.decode("latin-1").split("\r\n"), body)
            except (Refused, ValueError) as exc:
                text = f"JARVIS: {exc}\n".encode()
                self.request.sendall(
                    b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain\r\nConnection: close\r\n"
                    + f"Content-Length: {len(text)}\r\n\r\n".encode()
                    + text
                )

    def _forward(self, lines: list[str], body: bytes) -> None:
        method, target, version = lines[0].split(" ")
        tunnel = method == "CONNECT"
        url = urlsplit(f"//{target}" if tunnel else target)
        if not url.hostname or (not tunnel and url.scheme != "http"):
            raise Refused("only websites can be opened")
        address = public_address(url.hostname, url.port or (443 if tunnel else 80))
        with socket.create_connection(address[:2], 20) as server:
            server.settimeout(IDLE)
            if tunnel:
                self.request.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            else:
                # One request per connection, so that the next one cannot go to an address that was not checked.
                kept = [line for line in lines[1:] if not line.lower().startswith(("proxy-", "connection:"))]
                path = (url.path or "/") + (f"?{url.query}" if url.query else "")
                head = [f"{method} {path} {version}", *kept, "Connection: close", "", ""]
                server.sendall("\r\n".join(head).encode("latin-1"))
            if body:
                server.sendall(body)
            _pipe(self.request, server)


class WebProxy(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, path: Path):
        super().__init__(str(path), _Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def handle_error(self, request, client_address) -> None:
        pass  # a website or the browser closed the connection

    def close(self) -> None:
        self.shutdown()
        self.server_close()
