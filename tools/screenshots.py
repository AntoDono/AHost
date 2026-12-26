import argparse
import glob
import os
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(__file__).resolve().parent.parent / "docs/images"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:9911")
    ap.add_argument(
        "--chrome",
        default=next(
            iter(glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux*/chrome"))),
            None,
        ),
    )
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    base = args.base
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=args.chrome) if args.chrome else p.chromium.launch()

        def page(scheme="light", w=1440, h=900):
            ctx = b.new_context(
                viewport={"width": w, "height": h}, color_scheme=scheme, device_scale_factor=2
            )
            pg = ctx.new_page()
            return ctx, pg

        def login(pg):
            pg.goto(f"{base}/login")
            pg.fill("input[autocomplete=username]", "demo")
            pg.fill("input[type=password]", "demo-password-123")
            pg.click("button[type=submit]")
            pg.wait_for_url("**/rack")
            pg.wait_for_selector("article")
            pg.wait_for_timeout(1200)

        ctx, pg = page()
        pg.goto(base)
        pg.wait_for_timeout(1400)
        pg.screenshot(path=OUT / "landing.png")
        ctx.close()

        ctx, pg = page()
        login(pg)
        pg.locator("article", has_text="chat-ui").hover()
        pg.wait_for_timeout(300)
        pg.screenshot(path=OUT / "rack.png")
        pg.locator("article", has_text="chat-ui").locator("button[aria-label=Logs]").click()
        pg.wait_for_timeout(1500)
        pg.screenshot(path=OUT / "app-logs.png")
        pg.keyboard.press("Escape")
        pg.goto(f"{base}/system")
        pg.wait_for_selector("button[aria-label^='CPU']")
        pg.wait_for_timeout(1200)
        pg.locator("button[aria-label^='CPU 3:']").click()
        pg.wait_for_selector("text=Running on cpu3")
        pg.wait_for_timeout(1500)
        pg.screenshot(path=OUT / "system.png", full_page=True)
        pg.goto(f"{base}/router")
        pg.wait_for_selector("text=apps.example.com")
        pg.wait_for_timeout(900)
        pg.locator("li.branch", has_text="/asr/").hover()
        pg.wait_for_timeout(250)
        pg.screenshot(path=OUT / "router.png")
        pg.goto(f"{base}/new")
        pg.fill("input[placeholder='/home/…/my-project']", "/home/deploy/projects/notes")
        pg.wait_for_timeout(600)
        cmd = pg.locator("input[placeholder='python app.py --port $PORT']")
        cmd.fill("uvicorn app:app --host 127.0.0.1 --port $PORT")
        pg.fill("input[placeholder='app.example.com']", "notes.example.com")
        pg.locator("input[placeholder='app.example.com']").blur()
        pg.wait_for_timeout(1800)
        pg.evaluate("window.scrollTo(0, 0)")
        pg.wait_for_timeout(300)
        pg.screenshot(path=OUT / "new-hosting.png")
        ctx.close()

        ctx, pg = page("dark")
        login(pg)
        pg.screenshot(path=OUT / "rack-dark.png")
        ctx.close()

        for scheme, suffix in (("light", ""), ("dark", "-dark")):
            ctx, pg = page(scheme)
            login(pg)
            pg.goto(f"{base}/machines")
            pg.wait_for_selector("text=Free for jobs")
            pg.wait_for_timeout(900)
            pg.screenshot(path=OUT / f"machines{suffix}.png", full_page=True)
            pg.goto(f"{base}/queue")
            pg.wait_for_selector("article")
            pg.wait_for_timeout(900)
            pg.screenshot(path=OUT / f"queue{suffix}.png")
            pg.locator("article", has_text="train-lora-20261225-101500").click()
            pg.wait_for_selector("text=saved checkpoint")
            pg.wait_for_timeout(600)
            pg.screenshot(path=OUT / f"queue-logs{suffix}.png")
            pg.goto(f"{base}/metrics")
            pg.wait_for_selector("text=Job types")
            pg.wait_for_timeout(900)
            pg.screenshot(path=OUT / f"metrics{suffix}.png", full_page=True)
            ctx.close()

        ctx, pg = page("light", 390, 844)
        login(pg)
        pg.screenshot(path=OUT / "mobile.png")
        pg.goto(f"{base}/queue")
        pg.wait_for_selector("article")
        pg.wait_for_timeout(900)
        pg.screenshot(path=OUT / "queue-mobile.png", full_page=True)
        pg.goto(f"{base}/machines")
        pg.wait_for_selector("text=Free for jobs")
        pg.wait_for_timeout(900)
        pg.screenshot(path=OUT / "machines-mobile.png", full_page=True)
        pg.goto(f"{base}/metrics")
        pg.wait_for_selector("text=Job types")
        pg.wait_for_timeout(900)
        pg.screenshot(path=OUT / "metrics-mobile.png", full_page=True)
        ctx.close()
        b.close()
    for f in sorted(OUT.glob("*.png")):
        print(f"{f.name:18} {f.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
