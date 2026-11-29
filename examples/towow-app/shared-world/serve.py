"""Serve the local world viewer and follow the matching run's flushed JSONL frames."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit


class ViewerServer(ThreadingHTTPServer):
    def server_close(self):
        self.stopping.set()
        super().server_close()


def make_server(html, frames, port):
    class Viewer(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/":
                if not html.is_file():
                    self.send_error(404, "Viewer has not been built")
                    return
                body = html.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif path == "/events":
                self.stream_frames()
            else:
                self.send_error(404)

        def stream_frames(self):
            try:
                last = max(0, int(self.headers.get("Last-Event-ID", "0")))
            except ValueError:
                self.send_error(400, "Invalid Last-Event-ID")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            source = None
            emitted = 0
            last_write = time.monotonic()
            try:
                while not self.server.stopping.is_set():
                    if source is None:
                        try:
                            source = frames.open("rb")
                        except FileNotFoundError:
                            pass  # The viewer may open before the first event is written.
                    if source is not None:
                        position = source.tell()
                        line = source.readline()
                        if line.endswith(b"\n"):
                            emitted += 1
                            if emitted > last:
                                self.wfile.write(f"id: {emitted}\ndata: ".encode() + line + b"\n")
                                self.wfile.flush()
                                last_write = time.monotonic()
                            continue
                        source.seek(position)
                    if time.monotonic() - last_write > 10:
                        self.wfile.write(b": heartbeat\n\n")
                        self.wfile.flush()
                        last_write = time.monotonic()
                    self.server.stopping.wait(0.1)
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                if source is not None:
                    source.close()

    server = ViewerServer(("127.0.0.1", port), Viewer)
    server.stopping = threading.Event()
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--html", type=Path, required=True)
    parser.add_argument("--frames", type=Path, required=True, help="live-frames.jsonl of one run")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    with make_server(args.html, args.frames, args.port) as server:
        print(f"http://127.0.0.1:{server.server_port}/?live=1", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
