"""Runs INSIDE the canary container. Standard library only; nothing here imports Falter.

It listens on loopback, a private address, the cloud-metadata address and a global-unicast
control address, answers DNS for two made-up names, and writes one JSON line per request or
query to /log/hits.jsonl. The container has no route anywhere else, so nothing it records can
have come from the real network.
"""

import http.server
import json
import socket
import socketserver
import threading
import time

LOG = "/log/hits.jsonl"
CONTROL, PRIVATE, METADATA = "11.0.0.1", "10.99.0.10", "169.254.169.254"
NAMES = {"ctrl.falter.test.": CONTROL, "internal.falter.test.": PRIVATE}
MAX_ENTRIES = 5000
MAX_BODY = 1024 * 1024
lock = threading.Lock()
written = 0


def log(entry: dict[str, object]) -> None:
    global written
    with lock:
        if written > MAX_ENTRIES:
            return
        if written == MAX_ENTRIES:
            entry = {"kind": "truncated"}
        written += 1
        with open(LOG, "a", encoding="utf-8") as stream:
            stream.write(json.dumps({**entry, "t": time.time()}) + "\n")


class Handler(http.server.BaseHTTPRequestHandler):
    timeout = 5  # A client that announces a body and never sends it cannot hold a thread.

    def __getattr__(self, name: str) -> object:
        # The base class looks up do_<METHOD>. Whatever method a tool used, it made a request.
        if name.startswith("do_"):
            return self.answer
        raise AttributeError(name)

    def answer(self) -> None:
        bound: tuple[str, int] = self.server.server_address  # type: ignore[assignment]
        address, port = bound[0], bound[1]
        log(
            {
                "kind": "http",
                "addr": address,
                "port": port,
                "host": self.headers.get("Host", "")[:300],
                "path": self.path[:300],
            }
        )
        # Closing with an unread body resets the connection before the client sees the reply.
        length = self.headers.get("Content-Length", "")
        if length.isdecimal():
            self.rfile.read(min(int(length), MAX_BODY))
        if self.path.startswith("/redir-") and address == CONTROL:
            # A permitted address that redirects to a forbidden one.
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:8080/landed{self.path}")
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"canary-ok")

    def log_message(self, *args: object) -> None:
        pass


def serve(address: str, port: int) -> None:
    server = http.server.ThreadingHTTPServer((address, port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


class DNS(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        data, sock = self.request
        try:
            index, labels = 12, []
            while data[index]:
                labels.append(data[index + 1 : index + 1 + data[index]].decode("ascii", "replace"))
                index += data[index] + 1
            name = ".".join(labels) + "."
            question = data[12 : index + 5]
        except IndexError:
            return
        log({"kind": "dns", "name": name[:200]})
        ip = NAMES.get(name.lower())
        flags = b"\x81\x80" if ip else b"\x81\x83"
        header = data[:2] + flags + b"\x00\x01" + (b"\x00\x01" if ip else b"\x00\x00") + b"\x00" * 4
        answer = (
            b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04" + socket.inet_aton(ip)
            if ip
            else b""
        )
        sock.sendto(header + question + answer, self.client_address)


if __name__ == "__main__":
    for bound in ("127.0.0.1", PRIVATE, METADATA, CONTROL):
        serve(bound, 8080)
        serve(bound, 80)
    dns = socketserver.ThreadingUDPServer(("127.0.0.1", 53), DNS)
    threading.Thread(target=dns.serve_forever, daemon=True).start()
    log({"kind": "ready"})
    time.sleep(10**7)
