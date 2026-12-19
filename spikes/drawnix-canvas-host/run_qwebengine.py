from __future__ import annotations

import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import sys
from pathlib import Path
from threading import Thread

from PyQt6.QtCore import QTimer, QUrl
from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
from PyQt6.QtWidgets import QApplication, QMainWindow
from PyQt6.QtWebEngineWidgets import QWebEngineView


class SmokePage(QWebEnginePage):
    def javaScriptConsoleMessage(self, level, message, line_number, source_id):
        print(
            f"console level={level} source={source_id}:{line_number} {message}",
            flush=True,
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--blank-page", action="store_true")
    parser.add_argument("--file-origin", action="store_true")
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--timeout-ms", type=int, default=0)
    parser.add_argument("--evaluate-after-ms", type=int, default=0)
    args = parser.parse_args()
    if args.smoke:
        args.timeout_ms = args.timeout_ms or 20000
        args.evaluate_after_ms = args.evaluate_after_ms or 12000

    app = QApplication(sys.argv)
    data_dir = args.data_dir.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    profile = QWebEngineProfile(f"DrawnixSpike-{data_dir.name}", app)
    profile.setPersistentStoragePath(str(data_dir / "storage"))
    profile.setCachePath(str(data_dir / "cache"))

    window = QMainWindow()
    window.setWindowTitle("Drawnix Qt WebEngine host spike")
    window.resize(1440, 900)
    view = QWebEngineView(window)
    view.loadFinished.connect(lambda ok: print(f"loadFinished {ok}", flush=True))
    page = SmokePage(profile, view)
    view.setPage(page)
    window.setCentralWidget(view)
    dist_dir = Path(__file__).with_name("drawnix-dist").resolve()
    local_server = None
    if args.blank_page:
        page_url = "about:blank"
    elif args.file_origin:
        page_url = (dist_dir / "index.html").as_uri()
    else:
        handler = partial(SimpleHTTPRequestHandler, directory=str(dist_dir))
        local_server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        Thread(target=local_server.serve_forever, daemon=True).start()
        page_url = f"http://127.0.0.1:{local_server.server_port}/index.html"
        print(f"static_origin {page_url}", flush=True)
    view.load(QUrl(page_url))

    if args.smoke:
        def inspect_page() -> None:
            view.page().runJavaScript(
                "JSON.stringify({title: document.title, root: !!document.querySelector('#root'), "
                "canvas: !!document.querySelector('.drawnix'), body: document.body.innerText.slice(0, 160)})",
                lambda result: print(f"smoke_result {result}", flush=True),
            )

        QTimer.singleShot(args.evaluate_after_ms, inspect_page)

    if args.timeout_ms:
        QTimer.singleShot(args.timeout_ms, app.quit)

    window.show()
    result = app.exec()
    print(f"QApplication.exec returned {result}", flush=True)
    if local_server is not None:
        local_server.shutdown()
        local_server.server_close()
    return result


if __name__ == "__main__":
    raise SystemExit(main())
