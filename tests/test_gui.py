"""The page's bridge to Python, in a real (hidden) pywebview window.

The static HTML tests can't see this: a Content Security Policy that blocks pywebview's
bridge leaves the window unable to refresh, silently. That shipped once; these catch it.
The window test needs a Mac GUI session, so it runs only with PIPELINE_MONITOR_GUI=1.
"""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from pipeline_monitor.view import CSP


def test_csp_allows_what_the_pywebview_bridge_needs():
    import webview

    bridge = (Path(webview.__file__).parent / "js" / "api.js").read_text()
    if "new Function" in bridge or "eval(" in bridge:
        assert "'unsafe-eval'" in CSP
    assert "default-src 'none'" in CSP  # still nothing loaded from anywhere


PROBE = textwrap.dedent(
    """
    import time, webview
    from pipeline_monitor.app import Api
    from pipeline_monitor.view import Snapshot, page, render_body

    api = Api(None, demo=True)
    window = webview.create_window(
        "smoke", html=page(render_body(Snapshot(None, None, None))), js_api=api, hidden=True
    )
    result = {}

    def probe():
        for _ in range(60):
            time.sleep(0.5)
            try:
                app = window.evaluate_js("document.getElementById('app').innerHTML")
                hidden = window.evaluate_js("document.getElementById('client-problem').hidden")
            except Exception:
                continue
            if app and "demo data" in app:
                result.update(painted=True, problem_hidden=hidden)
                break
        window.destroy()

    webview.start(probe, private_mode=True)
    print("RESULT", result)
    """
)


@pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("PIPELINE_MONITOR_GUI") != "1",
    reason="opens a hidden window; run with PIPELINE_MONITOR_GUI=1 on a Mac",
)
def test_window_refreshes_through_the_bridge():
    result = subprocess.run(
        [sys.executable, "-c", PROBE], capture_output=True, text=True, timeout=90
    )
    assert "'painted': True" in result.stdout, result.stdout + result.stderr
    assert "'problem_hidden': True" in result.stdout, result.stdout + result.stderr
