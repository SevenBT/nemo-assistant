from __future__ import annotations

import argparse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import sys
from pathlib import Path
from threading import Thread
from functools import partial

from qtpy.QtCore import QCoreApplication, QTimer
from qtpy.QtWidgets import QApplication, QMainWindow
from qtwebview2 import QtWebViewWidget


def main() -> int:
    print("qtwebview spike starting", flush=True)
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path(__file__).with_name("runtime-data"),
    )
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--eager", action="store_true")
    parser.add_argument("--timeout-ms", type=int, default=0)
    parser.add_argument("--evaluate-after-ms", type=int, default=0)
    parser.add_argument("--file-origin", action="store_true")
    parser.add_argument("--blank-page", action="store_true")
    parser.add_argument("--interaction-smoke", action="store_true")
    parser.add_argument("--probe-dom", action="store_true")
    args = parser.parse_args()
    if args.smoke:
        args.timeout_ms = args.timeout_ms or 12000
        args.evaluate_after_ms = args.evaluate_after_ms or 8000
    if args.interaction_smoke or args.probe_dom:
        args.timeout_ms = args.timeout_ms or 26000
        args.evaluate_after_ms = args.evaluate_after_ms or 10000
    data_dir = args.data_dir.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)

    QCoreApplication.setOrganizationName("NemoDrawnixSpike")
    QCoreApplication.setApplicationName("DrawnixHostSpike")
    app = QApplication(sys.argv)
    print("QApplication ready", flush=True)
    window = QMainWindow()
    window.setWindowTitle("Drawnix host feasibility spike")
    window.resize(1440, 900)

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
    webview = QtWebViewWidget(
        url=page_url,
        parent=window,
        user_data_folder=str(data_dir),
        lazyload=not args.eager,
        debug=True,
    )
    print("QtWebViewWidget constructed", flush=True)
    window.setCentralWidget(webview)
    webview.signals.initialization_done.connect(
        lambda: print("webview initialization_done", flush=True)
    )
    webview.signals.page_loaded.connect(
        lambda event, url: print(f"page_loaded {event!r} {url}", flush=True)
    )
    if args.evaluate_after_ms:
        def inspect_page() -> None:
            print("smoke timer fired", flush=True)
            if args.probe_dom:
                script = "JSON.stringify({title:document.title, buttons:[...document.querySelectorAll('button')].map(b=>({text:b.innerText, label:b.getAttribute('aria-label'), title:b.title, testid:b.dataset.testid, rect:(()=>{const r=b.getBoundingClientRect();return [r.x,r.y,r.width,r.height]})()})), board:[...document.querySelectorAll('svg,canvas,[class*=board],[class*=container]')].slice(0,30).map(e=>({tag:e.tagName,class:e.className.baseVal||e.className,rect:(()=>{const r=e.getBoundingClientRect();return [r.x,r.y,r.width,r.height]})()}))})"
            elif args.interaction_smoke:
                script = """(async () => {
                    try {
                    const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
                    const send = (element, type, x, y) => element.dispatchEvent(new PointerEvent(type, {
                        bubbles: true,
                        cancelable: true,
                        composed: true,
                        pointerId: 1,
                        pointerType: 'mouse',
                        isPrimary: true,
                        clientX: x,
                        clientY: y,
                        button: 0,
                        buttons: type === 'pointerup' ? 0 : 1
                    }));
                    const center = (element) => {
                        const bounds = element.getBoundingClientRect();
                        return { x: bounds.x + bounds.width / 2, y: bounds.y + bounds.height / 2 };
                    };
                    const board = document.querySelector('.board-host-svg');
                    const before = board?.childElementCount ?? -1;
                    const shapeTool = document.querySelector('button[aria-label="形状"]');
                    if (shapeTool) {
                        const point = center(shapeTool);
                        send(shapeTool, 'pointerdown', point.x, point.y);
                        send(shapeTool, 'pointerup', point.x, point.y);
                    }
                    await sleep(250);
                    const rectangle = [...document.querySelectorAll('button')]
                        .find((button) => button.getAttribute('aria-label')?.includes('长方形'));
                    if (rectangle) {
                        const point = center(rectangle);
                        send(rectangle, 'pointerdown', point.x, point.y);
                        send(rectangle, 'pointerup', point.x, point.y);
                    }
                    await sleep(250);
                    const canvas = document.querySelector('.board-active-svg');
                    if (canvas) {
                        const bounds = canvas.getBoundingClientRect();
                        const x = bounds.x + bounds.width / 2;
                        const y = bounds.y + bounds.height / 2;
                        send(canvas, 'pointerdown', x, y);
                        send(canvas, 'pointermove', x + 110, y + 80);
                        await sleep(50);
                        send(canvas, 'pointerup', x + 110, y + 80);
                    }
                    await sleep(700);
                    const after = board?.childElementCount ?? -1;
                    const menu = document.querySelector('button[aria-label="应用菜单"]');
                    if (menu) {
                        const point = center(menu);
                        send(menu, 'pointerdown', point.x, point.y);
                        send(menu, 'pointerup', point.x, point.y);
                    }
                    await sleep(250);
                    const menuItems = {
                        open: !!document.querySelector('[data-testid="open-button"]'),
                        saveAs: !!document.querySelector('[data-testid="save-as-button"]'),
                        imageExport: !!document.querySelector('[data-testid="image-export-button"]')
                    };
                    const result = JSON.stringify({
                        canvasMounted: !!document.querySelector('.drawnix'),
                        shapeTool: !!shapeTool,
                        rectangleOption: !!rectangle,
                        beforeChildren: before,
                        afterChildren: after,
                        canvasChanged: after > before,
                        menuButton: !!menu,
                        menuItems
                    });
                    document.title = `INTERACTION_RESULT:${result}`;
                    } catch (error) {
                        document.title = `INTERACTION_ERROR:${String(error)}`;
                    }
                })()"""
            else:
                script = "JSON.stringify({title: document.title, root: !!document.querySelector('#root'), canvas: !!document.querySelector('.drawnix'), body: document.body.innerText.slice(0, 160)})"
            if args.interaction_smoke:
                def read_interaction_result(_result: str) -> None:
                    def read_title(title: str) -> None:
                        print(f"interaction_result {title}", flush=True)

                    QTimer.singleShot(
                        4000,
                        lambda: webview.evaluate_js("document.title", read_title),
                    )

                webview.evaluate_js(script, read_interaction_result)
            else:
                webview.evaluate_js(
                    script,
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
