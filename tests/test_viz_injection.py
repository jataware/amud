"""Viewer XSS regression: trace-controlled strings must render inert.

Requires playwright + chromium; skipped when unavailable.
"""
import pytest

playwright_sync = pytest.importorskip("playwright.sync_api")


def test_malicious_trace_strings_render_inert(tmp_path):
    from warren.viz.html import export_html

    records = [
        {"kind": "header", "format": "warren-trace/1",
         "scenario": '</title><script>globalThis.PWNED=1</script>',
         "desc": '<img src=x onerror="globalThis.PWNED=2">', "seed": 0,
         "agents": ['<img src=x onerror="globalThis.PWNED=3">'], "npcs": [], "sight": 0,
         "theme": {"kind:agent": {"sprite": '<img src=x onerror="globalThis.PWNED=4">',
                                  "char": "a", "color": "#fff"}}},
        {"kind": "genesis", "world": {"entities": [
            {"id": '<img src=x onerror="globalThis.PWNED=5">', "kind": "agent",
             "template": "", "name": '<b>evil</b>', "desc": "", "tags": [],
             "components": {}, "state": {}},
            {"id": "room", "kind": "place", "template": "", "name": "room", "desc": "",
             "tags": [], "components": {}, "state": {}}],
          "relations": [{"src": '<img src=x onerror="globalThis.PWNED=5">',
                         "kind": "at", "dst": "room", "props": {}, "state": {}}]}},
        {"kind": "end", "t": 1000, "status": "completed", "score": 1.0, "telemetry": {}},
    ]
    out = export_html(records, tmp_path / "evil.html")
    with playwright_sync.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(out.as_uri())
        page.wait_for_timeout(900)
        page.evaluate("select(trace.header.agents[0]); syncPanels()")
        assert page.evaluate("globalThis.PWNED ?? null") is None
        assert errors == []
        browser.close()
