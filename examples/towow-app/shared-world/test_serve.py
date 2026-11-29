"""Exercise the same HTTP stream used by the local world viewer."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

from serve import make_server


class StreamTest(unittest.TestCase):
    def test_new_frames_after_connect_and_resume_at_last_complete_event(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            html = root / "world.html"
            trace = root / "live-frames.jsonl"
            html.write_text("<title>港城</title>", encoding="utf-8")
            server = make_server(html, trace, 0)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)

            def request(path, headers=None):
                conn = http.client.HTTPConnection(*server.server_address, timeout=5)
                self.addCleanup(conn.close)
                conn.request("GET", path, headers=headers or {})
                return conn.getresponse()

            self.assertEqual(request("/?live=1").read(), html.read_bytes())
            stream = request("/events")
            self.assertEqual(stream.status, 200)
            self.assertEqual(stream.readline().strip(), b": connected")
            stream.readline()
            first = json.dumps({"event_id": "入港"}, ensure_ascii=False).encode()
            with trace.open("wb") as output:
                output.write(first[:4])
                output.flush()
                output.write(first[4:] + b"\n")
            self.assertEqual(stream.readline().strip(), b"id: 1")
            self.assertEqual(stream.readline().strip(), b"data: " + first)
            stream.close()

            resumed = request("/events", {"Last-Event-ID": "1"})
            resumed.readline()
            resumed.readline()
            with trace.open("ab") as output:
                output.write(b'{"event_id":"withdraw"}\n')
            self.assertEqual(resumed.readline().strip(), b"id: 2")
            self.assertEqual(resumed.readline().strip(), b'data: {"event_id":"withdraw"}')
            resumed.close()


if __name__ == "__main__":
    unittest.main()
