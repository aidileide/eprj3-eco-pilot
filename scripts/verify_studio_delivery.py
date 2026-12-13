"""在本机工作台复核随包的 3D、ADC、静态改版、导出与回滚。另需 Playwright 和 Chrome。"""
from __future__ import annotations

import argparse
import csv
import io
import json
import tempfile
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright


def _capture(page: Page, folder: Path, name: str) -> None:
    page.wait_for_timeout(450)
    page.screenshot(path=folder / (name + ".png"))


def _export(page: Page, folder: Path, kind: str) -> int:
    page.locator("#btn-export-menu").click()
    with page.expect_download(timeout=25000) as pending:
        page.locator(f'[data-export="{kind}"]').click()
    path = folder / (kind + (".html" if kind == "report" else ".csv"))
    pending.value.save_as(path)
    content = path.read_text(encoding="utf-8-sig")
    if kind == "report":
        assert "改版后待同步核对" in content
        return path.stat().st_size
    rows = list(csv.reader(io.StringIO(content)))
    idx = rows[0].index("Designator")
    if kind == "bom":
        row = next(r for r in rows[1:] if "R1" in r[idx].split(","))
        assert row[rows[0].index("LCSC Part #")] == "C23186"
    else:
        assert len({r[idx] for r in rows[1:]}) == 40
    return len(rows) - 1


def verify(port: int, out: Path) -> dict:
    if not __debug__:
        raise RuntimeError("请使用未关闭断言的 Python 运行")
    origin = f"http://127.0.0.1:{port}"
    out.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=out, prefix="studio-"))
    errors: list[str] = []
    result = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True, args=["--enable-webgl"])

        def new_page(url: str) -> Page:
            page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
            page.set_default_timeout(50000)
            page.on("pageerror", lambda e: errors.append(str(e)[:200]))
            page.on("response", lambda r: errors.append(f"HTTP {r.status}") if r.status >= 400 else None)
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
            page.goto(origin + url, wait_until="domcontentloaded")
            return page

        try:
            page = new_page("/?sample=loadtap-verified&check=adc#3d")
            expect(page.locator("#orbit-title")).to_contain_text("PCB 5 个封装", timeout=45000)
            expect(page.locator("#tap-load-note")).to_contain_text("R45")
            expect(page.get_by_text("0.527898 LSB", exact=True)).to_be_visible()
            _capture(page, folder, "adc500")
            page.get_by_role("button", name="对比 600 ns").click()
            expect(page.get_by_text("0.0880213 LSB", exact=True)).to_be_visible()
            _capture(page, folder, "adc600")
            result["residual_lsb"] = {"500_ns": 0.527898, "600_ns": 0.0880213}
            page.set_viewport_size(dict(width=390, height=850))
            _capture(page, folder, "mobile-adc")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth+1")
            page.close()

            page = new_page("/#3d")
            expect(page.locator("#orbit-title")).to_contain_text("PCB 40 个封装", timeout=45000)
            expect(page.locator("#picker-name")).to_contain_text("BREATH-555")
            expect(page.locator("#chk-live-eda")).not_to_be_checked()
            expect(page.locator("#engine-badge")).to_contain_text("规则")
            _capture(page, folder, "breath")
            page.locator("#btn-run").click()
            expect(page.locator("#review-host h3")).to_have_text("改版后待同步核对", timeout=120000)
            expect(page.locator("#top-status-text")).to_have_text("改版后待同步核对 · 预计省 ¥80")
            expect(page.locator("#cost-output")).to_contain_text("改版后仍可省 ¥0.00")
            _capture(page, folder, "changed")
            result["bom_rows"] = _export(page, folder, "bom")
            result["cpl_rows"] = _export(page, folder, "cpl")
            result["html_bytes"] = _export(page, folder, "report")
            page.locator("#btn-rev-base").click()
            expect(page.locator("#review-host .eyebrow")).to_contain_text("基线")
            expect(page.locator("#cost-output")).to_contain_text("预计节省 ¥80.00")
            page.locator("#btn-rev-healed").click()
            expect(page.locator("#cost-output")).to_contain_text("改版后仍可省 ¥0.00")

            page.locator("#picker-btn").click()
            page.locator('[data-case="case2-official-eprj3-rollback"]').click()
            expect(page.locator("#picker-name")).not_to_contain_text("BREATH")
            expect(page.locator("#chk-live-eda")).not_to_be_checked()
            expect(page.locator("#engine-badge")).to_contain_text("规则")
            page.locator("#btn-run").click()
            expect(page.locator("#review-host h3")).to_contain_text("已回滚", timeout=120000)
            _capture(page, folder, "rollback")
            result["rollback"] = page.locator("#review-host h3").inner_text()
            assert not errors, errors[:2]
        finally:
            browser.close()
    (folder / "web.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--out", type=Path, default=Path("output/playwright"))
    args = parser.parse_args()
    print(json.dumps(verify(args.port, args.out), ensure_ascii=False))
