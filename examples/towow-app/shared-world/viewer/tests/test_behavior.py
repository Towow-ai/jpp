"""行为测试。内嵌轨迹只用于验证渲染与交互，不是业务记录或交付数据。"""

from __future__ import annotations

import json
import subprocess
import unittest
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright


HERE = Path(__file__).resolve().parents[1]
BUILD = HERE / "build.mjs"

# Synthetic test fixture only. The delivery page is built from Terra's actual
# frames.json; this fixture checks the consumer contract without standing in for it.
SYNTHETIC_TEST_TRACE = {
    "schema_version": "shared-world/1",
    "fixture_label": "SYNTHETIC TEST DATA ONLY",
    "frames": [
        {
            "event_id": "fixture-event-001",
            "time": 1,
            "version": 1,
            "label": "测试帧 1",
            "members": [
                {
                    "id": "fixture-member-a",
                    "name": "成员 A",
                    "role": "测试角色",
                    "location": {"place_id": "fixture-place-a", "label": "测试港 A", "x": -10, "z": 2},
                    "present": True,
                }
            ],
            "proposals": [],
            "actions": [],
            "trace": {
                "host_event_id": "fixture-host-001",
                "jppx_event_id": "fixture-jppx-001",
                "resident_ledger_key": "fixture-ledger-001",
            },
        },
        {
            "event_id": "fixture-event-002",
            "time": 2,
            "version": 2,
            "label": "测试帧 2",
            "members": [
                {
                    "id": "fixture-member-a",
                    "name": "成员 A",
                    "role": "测试角色",
                    "location": {"place_id": "fixture-place-a", "label": "测试港 A", "x": -10, "z": 2},
                    "present": True,
                },
                {
                    "id": "fixture-member-b",
                    "name": "成员 B",
                    "role": "测试角色",
                    "location": {"place_id": "fixture-place-b", "label": "测试港 B", "x": 10, "z": -2},
                    "present": True,
                },
            ],
            "proposals": [
                {
                    "id": "fixture-proposal-1",
                    "version": 1,
                    "members": ["fixture-member-a", "fixture-member-b"],
                    "status": "needs_info",
                    "title": "测试方案",
                    "location": {"place_id": "fixture-site-1", "label": "测试工地", "x": 2, "z": 10},
                    "source_event_id": "fixture-event-002",
                }
            ],
            "actions": [
                {
                    "id": "fixture-action-1",
                    "type": "fixture_delivery",
                    "actors": ["fixture-member-a"],
                    "proposal_id": "fixture-proposal-1",
                    "location": {"place_id": "fixture-site-1", "label": "测试工地", "x": 2, "z": 10},
                    "source_event_id": "fixture-event-002",
                }
            ],
            "trace": {
                "host_event_id": "fixture-host-002",
                "jppx_event_id": "fixture-jppx-002",
                "resident_ledger_key": "fixture-ledger-002",
            },
        },
    ],
}


class ViewerBehaviorTest(unittest.TestCase):
    def test_file_url_viewer_consumes_frames_and_exposes_real_webgl(self) -> None:
        with tempfile.TemporaryDirectory(prefix="shared-world-viewer-") as temp_dir:
            tmp_path = Path(temp_dir)
            trace_path = tmp_path / "synthetic-test-only.json"
            html_path = tmp_path / "viewer-test-only.html"
            trace_path.write_text(json.dumps(SYNTHETIC_TEST_TRACE, ensure_ascii=False), encoding="utf-8")

            built = subprocess.run(
                ["node", str(BUILD), str(trace_path), str(html_path)],
                cwd=HERE,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            self.assertTrue(html_path.is_file())

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1600, "height": 1000}, device_scale_factor=1)
                page_errors: list[str] = []
                remote_requests: list[str] = []
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.on(
                    "request",
                    lambda request: remote_requests.append(request.url)
                    if request.url.startswith(("http://", "https://"))
                    else None,
                )
                page.goto(html_path.as_uri(), wait_until="load")
                page.wait_for_function("window.__sharedWorld && window.__sharedWorld.ready === true")

                selected = page.locator("#selected-event")
                self.assertEqual(selected.get_attribute("data-event-id"), "fixture-event-001")
                self.assertEqual(selected.get_attribute("data-version"), "1")
                self.assertEqual(page.locator("#event-id").inner_text(), "fixture-event-001")
                self.assertEqual(page.locator("#event-time").inner_text(), "1")
                self.assertIn("SYNTHETIC TEST DATA ONLY", page.locator("#source-note").inner_text())

                is_webgl2 = page.evaluate(
                    "window.__sharedWorld.renderer.getContext() instanceof WebGL2RenderingContext"
                )
                self.assertTrue(is_webgl2, "viewer must render through WebGL2")
                page.wait_for_function("window.__sharedWorld.renderer.info.render.calls > 0")

                page.get_by_role("button", name="下一条").click()
                page.wait_for_function(
                    "document.querySelector('#selected-event').dataset.eventId === 'fixture-event-002'"
                )
                self.assertEqual(selected.get_attribute("data-version"), "2")
                self.assertEqual(selected.get_attribute("data-status"), "needs_info")
                self.assertEqual(page.locator("#event-status").inner_text(), "needs_info")
                self.assertEqual(
                    page.locator("#proposal-list [data-proposal-id='fixture-proposal-1']").get_attribute(
                        "data-status"
                    ),
                    "needs_info",
                )
                self.assertEqual(page.locator("#action-list [data-action-id='fixture-action-1']").count(), 1)
                self.assertGreaterEqual(page.evaluate("window.__sharedWorld.metrics.actionObjects"), 1)

                page.screenshot(path=str(tmp_path / "synthetic-test-only.png"), full_page=True)
                page.get_by_role("button", name="上一条").click()
                page.wait_for_function(
                    "document.querySelector('#selected-event').dataset.eventId === 'fixture-event-001'"
                )
                self.assertEqual(page.locator("#event-time").inner_text(), "1")

                page.locator("#timeline").evaluate(
                    "el => { el.value = '1'; el.dispatchEvent(new Event('input', { bubbles: true })); }"
                )
                page.wait_for_function(
                    "document.querySelector('#selected-event').dataset.eventId === 'fixture-event-002'"
                )
                self.assertEqual(page_errors, [])
                self.assertEqual(remote_requests, [])
                browser.close()


if __name__ == "__main__":
    unittest.main()
