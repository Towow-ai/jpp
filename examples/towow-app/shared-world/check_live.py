"""Connect Chromium first, start a new matching run, and compare rendered event IDs with its trace."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import threading
import time

from playwright.async_api import async_playwright
from serve import make_server


async def check(args):
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    frames = out / "live-frames.jsonl"
    if frames.exists():
        raise ValueError("Use a new --out so the browser starts before the matching run")
    server = make_server(args.html.resolve(), frames, 0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    producer = None
    observed = []
    start = time.monotonic()

    def record(event):
        observed.append(dict(event, elapsed_s=round(time.monotonic() - start, 3),
                             producer_running=producer is not None and producer.returncode is None))

    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            page = await browser.new_page(viewport={"width": 1280, "height": 800})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            await page.goto(f"http://127.0.0.1:{server.server_port}/?live=1", wait_until="domcontentloaded")
            selected = page.locator("#selected-event")
            await selected.wait_for(state="attached")
            await page.expose_function("observeMatchingFrame", record)
            await selected.evaluate("""el => {
              new MutationObserver(() => {
                if (!el.dataset.eventId) return;
                const objects = {};
                window.__sharedWorld.scene.traverse(node => {
                  if (node.userData.objectId) objects[node.userData.objectId] = node.userData.status;
                });
                window.observeMatchingFrame({event_id: el.dataset.eventId,
                  version: el.dataset.version, status: el.dataset.status, objects});
              }).observe(el, {attributes: true, attributeFilter: ['data-event-id','data-version']});
            }""")
            if await selected.get_attribute("data-event-id"):
                raise AssertionError("Live viewer already selected an event before producer start")
            driver = Path(__file__).resolve().with_name("run.py")
            with (out / "browser-producer.log").open("wb") as log:
                producer = await asyncio.create_subprocess_exec(
                    str(args.python), str(driver), "--jpp", str(args.jpp.resolve()), "--out", str(out),
                    "--step-delay", str(args.step_delay),
                    stdout=log, stderr=asyncio.subprocess.STDOUT)
                if await asyncio.wait_for(producer.wait(), timeout=300):
                    raise RuntimeError("Matching run failed; inspect browser-producer.log")
            expected = [json.loads(line) for line in frames.read_text().splitlines()]
            if not expected:
                raise AssertionError("Matching run emitted no frames")
            await page.wait_for_function(
                "id => document.querySelector('#selected-event').dataset.eventId === id",
                arg=expected[-1]["event_id"], timeout=15000)
            # Exposed-function messages complete asynchronously after the DOM mutation.
            until = time.monotonic() + 5
            while len(observed) < len(expected) and time.monotonic() < until:
                await asyncio.sleep(0.05)
            actual = [(f["event_id"], str(f["version"])) for f in observed]
            wanted = [(f["event_id"], str(f["version"])) for f in expected]
            if actual != wanted:
                raise AssertionError(f"Browser and matching run diverged: {actual} vs {wanted}")
            for frame, browser_frame in zip(expected, observed):
                objects = {o["id"]: o["status"] for o in frame["objects"]}
                if browser_frame["objects"] != objects:
                    raise AssertionError(f"Wrong Three.js objects at {frame['event_id']}: {browser_frame['objects']} vs {objects}")
            gl = await page.locator("canvas").first.evaluate("el => !!el.getContext('webgl2')")
            if errors or not gl or not any(f["producer_running"] for f in observed):
                raise AssertionError(f"Live rendering check failed: WebGL2={gl}, errors={errors}, observed={observed}")
            result = {"webgl2": gl, "page_errors": errors, "checked_frames": len(expected),
                      "presentation_delay_seconds_per_step": args.step_delay,
                      "observed_while_producing": sum(f["producer_running"] for f in observed),
                      "observed": observed}
            (out / "browser-live-check.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
            print(json.dumps({k: v for k, v in result.items() if k != "observed"}))
            await browser.close()
    finally:
        if producer is not None and producer.returncode is None:
            producer.terminate()
            await producer.wait()
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--html", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--jpp", required=True, type=Path)
    parser.add_argument("--python", default=sys.executable, help="Python for the matching host")
    parser.add_argument("--step-delay", type=float, default=0.4, help="seconds between visible steps")
    asyncio.run(check(parser.parse_args()))
