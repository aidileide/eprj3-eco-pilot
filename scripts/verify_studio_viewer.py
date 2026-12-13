"""用真实 Chrome 复验本机工作台。仅访问回环地址，需另装 Playwright 和公开主板。"""

import argparse
import json
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ARCHIVE = "/api/project/archive.zip"
VIEWER = "/vendor/easyeda-viewer.html"


def verify(page, origin, name, drawings, footprints, retry):
    requests, errors = [], []

    def local_only(route):
        url = route.request.url
        if not url.startswith(origin + "/"):
            return route.abort()
        path = urlsplit(url).path
        requests.append(path)
        if retry and path == ARCHIVE and requests.count(ARCHIVE) == 1:
            return route.fulfill(status=503, body="测试首个归档请求失败")
        return route.continue_()

    page.route("**/*", local_only)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(120_000)
    page.goto(f"{origin}/?sample={name}&net=FAN1_TACH#3d", wait_until="domcontentloaded")
    expect(page.locator("#orbit-title")).to_contain_text(f"PCB {footprints} 个封装", timeout=120_000)
    expect(page.locator(".tap-trace").first).to_be_visible(timeout=30_000)
    page.wait_for_load_state("networkidle")
    assert ARCHIVE not in requests and VIEWER not in requests, "3D 首屏提前下载了图纸"

    page.locator("#view-viewer").click()
    if retry:
        button = page.locator("#btn-viewer-fit")
        expect(button).to_have_text("重试图纸", timeout=30_000)
        button.click()
    menu = page.locator("#doc-select")
    expect(menu.locator("option")).to_have_count(drawings, timeout=120_000)
    primary = menu.input_value()
    schematic = menu.locator("option").filter(has_text="SCH").first.get_attribute("value")
    assert primary and schematic and primary != schematic
    menu.select_option(value=schematic)
    page.wait_for_function("id => S.activeDocNodeId === id", arg=schematic)
    page.set_viewport_size({"width": 390, "height": 850})
    back = page.locator("#doc-primary")
    back.scroll_into_view_if_needed()
    for item in (menu, back):
        expect(item).to_be_visible()
        box = item.bounding_box()
        assert box and 0 <= box["x"] < box["x"] + box["width"] <= 391, box
    back.click()
    page.wait_for_function("id => S.activeDocNodeId === id", arg=primary)
    expect(menu).to_have_value(primary)
    page.locator("#view-3d").click()
    page.locator("#view-viewer").click()
    expect(menu).to_be_visible()
    page.wait_for_load_state("networkidle")
    assert requests.count(ARCHIVE) == 1 + int(retry) and requests.count(VIEWER) == 1
    assert not errors, errors[:2]
    return dict(sample=name, drawings=drawings, footprints=footprints, tested_retry=retry,
                archive_requests=requests.count(ARCHIVE), viewer_requests=requests.count(VIEWER))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True, args=["--enable-webgl"])
        try:
            for sample in [("x86", 37, 1066, False), ("h610", 35, 1060, True)]:
                tab = browser.new_page(viewport={"width": 1440, "height": 920}, service_workers="block")
                print(json.dumps(verify(tab, f"http://127.0.0.1:{args.port}", *sample)), flush=True)
                tab.close()
        finally:
            browser.close()
