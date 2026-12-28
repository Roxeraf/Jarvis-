"""A synthetic back office for the test machine: one page with orders and a form that files a report.

It listens on the machine's own loopback address, holds invented data, and writes one text file.
"""

from __future__ import annotations

import html
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

ORDERS = [
    ("A-1001", "Desk lamp", 3, "19.90"),
    ("A-1002", "Notebook", 12, "2.50"),
    ("A-1003", "Chair", 1, "89.00"),
]
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/home/agent/work")
PAGE = """<!doctype html><meta charset=utf-8><title>Test office</title>
<h1>Open orders</h1><table border=1><tr><th>Order<th>Item<th>Quantity<th>Price</tr>{rows}</table>
<h2>File a report</h2><form method=post action=/report>
<label>Report name <input name=name aria-label="Report name"></label><br>
<label>Text <textarea name=text rows=5 cols=60 aria-label="Report text"></textarea></label><br>
<button type=submit>Save report</button></form><p id=state>{state}</p>"""


class Desk(BaseHTTPRequestHandler):
    def page(self, state: str = "Nothing saved yet") -> None:
        rows = "".join(
            "<tr>" + "".join(f"<td>{html.escape(str(c))}" for c in row) + "</tr>" for row in ORDERS
        )
        body = PAGE.format(rows=rows, state=html.escape(state)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self.page()

    def do_POST(self) -> None:
        form = parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode())
        name = Path(form.get("name", ["report"])[0]).name or "report"
        text = form.get("text", [""])[0].replace("\r\n", "\n")
        OUT.mkdir(parents=True, exist_ok=True)
        with (OUT / "submissions.log").open("a") as log:  # shows whether a form was ever sent twice
            log.write(name + "\n")
        (OUT / f"{name}.txt").write_text(text + "\n", "utf-8")
        self.page(f"Saved {name}.txt")

    def log_message(self, *args) -> None:
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8080), Desk).serve_forever()
