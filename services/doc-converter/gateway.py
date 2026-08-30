from __future__ import annotations

import json
import os
import socket
import socketserver
import threading


LISTEN_PORT = 8080
UPSTREAM_SOCKET = "/run/doc-converter/converter.sock"
CONNECT_TIMEOUT_SECONDS = 5
MAX_CONNECTIONS = 8
BUFFER_BYTES = 64 * 1024


def _copy(source: socket.socket, destination: socket.socket) -> None:
    try:
        while data := source.recv(BUFFER_BYTES):
            destination.sendall(data)
    except OSError:
        pass
    finally:
        try:
            destination.shutdown(socket.SHUT_WR)
        except OSError:
            pass


class RelayHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        upstream.settimeout(CONNECT_TIMEOUT_SECONDS)
        try:
            upstream.connect(UPSTREAM_SOCKET)
        except OSError:
            upstream.close()
            return
        with upstream:
            upstream.settimeout(None)
            upload = threading.Thread(
                target=_copy,
                args=(self.request, upstream),
                daemon=True,
            )
            upload.start()
            _copy(upstream, self.request)
            upload.join(timeout=1)


class RelayServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True
    block_on_close = False
    request_queue_size = 16

    def __init__(self, server_address, handler_class) -> None:
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(server_address, handler_class)

    def process_request(self, request, client_address) -> None:
        if not self._slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def main() -> None:
    if os.getuid() == 0:
        raise RuntimeError("doc converter gateway must not run as root")
    with RelayServer(("0.0.0.0", LISTEN_PORT), RelayHandler) as server:
        print(
            json.dumps(
                {
                    "status": "started",
                    "listen_port": LISTEN_PORT,
                    "upstream": UPSTREAM_SOCKET,
                },
                separators=(",", ":"),
            ),
            flush=True,
        )
        server.serve_forever()


if __name__ == "__main__":
    main()
