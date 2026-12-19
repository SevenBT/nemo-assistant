# Drawnix Host Feasibility Spike Report

Date: 2026-12-17 (Asia/Shanghai)  
Status: partial; no host is approved for integration

## Environment and pinned source

- Windows 11 Home x64, build 22631, 14.88 GB physical memory.
- Python 3.12.13 and PyQt6 6.11.0 in an isolated temporary virtual environment.
- WebView2 Evergreen Runtime 149.0.4022.69 is installed.
- Nemo's `pyproject.toml` and `uv.lock` do not include Qt WebEngine or a WebView2 Qt binding.
- Drawnix `develop` resolved to `b138ff867943ddff6c4c79560e10ab6ee3b5600e`. The GitHub archive for that commit was used after `git clone` failed with a TLS connection reset.

## Static build

`npm ci` completed with 1,187 packages. `npm run build:web` completed successfully from the pinned source.

The copied production output in `drawnix-dist/` contains 60 files totaling 5,040,324 bytes (4.81 MiB) uncompressed. This is the raw static output size, not compressed and not a Nemo installer delta. The output includes HTML, CSS, JavaScript chunks and static metadata. It contains no source maps. The build reports large JavaScript chunks of 1,073.38 kB and 1,443.13 kB before gzip, with the latter reporting 447.01 kB gzip. The gzip column is per-file build output and is not a measured final archive size.

The app uses `localforage` with IndexedDB and localStorage for its own data. This spike has not replaced that persistence with Nemo-managed document storage.

## Host results

### QtWebView / WebView2

The current PyPI release `qtwebview2==0.5.0` depends on `pythonnet` and is the older CLR/WinForms backend. It is not the same implementation as the source release candidate tested here.

The upstream QtWebView source reports version `0.6.0rc10` and depends on `wryview==0.4.0`. It installed in the isolated PyQt6 6.11 environment. The `QtWebViewWidget` constructor returned and started WebView2 child processes with the explicitly supplied per-run user-data directory. The Windows WebView2 Runtime was therefore found by the binding. Its README examples use `QApplication`, construct the widget with its default lazy loading, add it to a layout, show the host, and then enter `app.exec()`. The source does not state additional mandatory QApplication attributes.

The first runner set `lazyload=False`, which started the WebView before the QMainWindow was shown. It also logged the page-load enum through `event.name`, although the `wryview.PageLoadEvent` value has no `name` attribute. A captured run emitted an `AttributeError` in the PyQt callback and the process exited with Windows status `-1073740791` (`0xC0000409`). This is not evidence of a native WebView crash. The callback was corrected and default lazy loading restored. The runner now offers bounded tests with `--timeout-ms` and `--evaluate-after-ms`, and the `--smoke` preset runs for 12 seconds with a JavaScript check at 8 seconds.

The default and `--eager` loopback smoke runs both completed with process exit code 0:

- The default loopback HTTP mode served the static output from a Python server bound only to `127.0.0.1`. `PageLoadEvent.Started` and `Finished` arrived. The 8-second JavaScript evaluation returned `root: true`, `canvas: true`, and the Drawnix toolbar/whiteboard text. The HTTP log showed status 200 for `/index.html`, the main JS bundle, the CSS bundle and a JS chunk.
- The `--file-origin` comparison also delivered `Started`, `Finished`, and a successful JavaScript evaluation, but returned `root: true`, `canvas: false`, and an empty body. The packaged Drawnix build therefore requires an HTTP-like local origin for this test. The loopback static server is a viable spike path and must be hardened before production use.

These tests prove static page loading and React canvas mounting. The bounded DOM interaction result is recorded below. Drawnix save/reopen, Drawnix JSON import/export, PNG export execution, clipboard behavior, keyboard handling, and visual quality remain unverified. No CUA window was inspected.

### Bounded DOM Interaction Smoke

`run_qtwebview.py --interaction-smoke` ran with a 26-second process timeout. The page-side script dispatched DOM `PointerEvent` sequences to the shape toolbar, rectangle option and board SVG, then opened the app menu. The WebView process exited normally with code 0.

- Drawnix canvas mounted: true.
- Shape toolbar and rectangle option found: true.
- Board SVG child count: 4 before and 4 after the dispatched drawing sequence. No shape was created, so programmatic drawing did not pass.
- App menu opened and exposed Open, Save As and Export Image entries: true.
- The Open or Save As actions and export submenus were not invoked. No native file picker or exported artifact was verified.
- IndexedDB/localStorage contents and persistence after reload were not tested.

The synthetic DOM events reached the toolbar state and menu, but did not produce a canvas element. This test does not establish why the board ignored the synthetic pointer sequence. It also does not substitute for trusted native pointer input. An additional reload/persistence path was not attempted after this bounded interaction check failed to create an element.

```powershell
C:\Users\usirs\AppData\Local\Temp\drawnix-qtwebengine-venv\Scripts\python.exe `
  spikes\drawnix-canvas-host\run_qtwebview.py --smoke
```

The host emits a warning that PyQt6 cannot provide `QRhi`, so transparent hosting and resize-flicker suppression are unavailable. This is documented by the upstream library as a PySide6-only capability on Windows. The tested host must be treated as an unproven release candidate, not an approved option.

The successful loopback run's stdout included `QApplication.exec returned 0`; stderr contained the QRhi fallback warning and HTTP 200 access logs for the HTML and app assets. It did not emit a Python traceback or a Windows crash status. The failing earlier callback run's captured stdout ended after `QtWebViewWidget constructed`; stderr contained `AttributeError: 'builtins.PageLoadEvent' object has no attribute 'name'` and the Start-Process result was `EXIT=-1073740791`.

### Qt WebEngine

The project's existing PyQt6 binding does not include `PyQt6.QtWebEngineWidgets`. An earlier isolated `uv pip` installation failed twice while streaming/extracting the runtime wheel with `I/O operation failed during extraction`. A separate seeded Python 3.12 venv was then created under the OS temporary directory and installed with `python -m pip install --no-cache-dir PyQt6==6.11.0 PyQt6-WebEngine==6.11.0`. pip completed successfully in about three minutes with `PyQt6-Qt6==6.11.2` and `PyQt6-WebEngine-Qt6==6.11.2`. The configured Tsinghua index initially returned an SSL EOF while pip checked for a pip update, then installation continued successfully.

The Qt WebEngine runner uses a dedicated `QWebEngineProfile` beneath each `--data-dir` and a Python static HTTP server bound to `127.0.0.1`. A 20-second bounded smoke returned exit code 0. At 12 seconds `loadFinished True` had arrived, the console logged `board initialized`, and JavaScript returned `root: true`, `canvas: true` with the Drawnix toolbar text. All requested local page assets returned HTTP 200.

A 20-second host sample captured the dedicated process tree at 13 seconds. It contained the launcher, its console host, the Qt application process and one QtWebEngine process. `WorkingSetPrivate` summed to 133.6 MiB and `PrivateBytes` to 240.5 MiB. The runner exited with code 0 and all four process IDs were gone within two seconds. This is a one-sample blank-canvas host measurement, not a Nemo integrated package or repeated release benchmark.

An `about:blank` run with the same 20-second window, isolated profile method and 13-second sample produced the same four-process tree at 116.6 MiB private working set and 191.7 MiB Private Bytes. The process exited normally and all four PIDs were gone within two seconds. The observed loaded-Drawnix difference was 17.0 MiB private working set and 48.8 MiB Private Bytes. This is a matched one-sample comparison on the current machine, not a release budget.

## Measurements

| Item | Result | Classification |
| --- | --- | --- |
| Drawnix production static assets | 5,040,324 bytes, 60 files | Measured build output |
| Drawnix one-file installer size increase | Not measured | Pending PyInstaller integration |
| Drawnix host process tree, private working set | 204.3 MiB across 9 processes | One matched sample using `WorkingSetPrivate` |
| Drawnix host process tree, private bytes | 314.0 MiB across the same 9 processes | Same sample using `PrivateBytes` |
| `about:blank` host process tree, private working set | 165.4 MiB across 9 processes | One matched baseline sample |
| `about:blank` host process tree, private bytes | 241.5 MiB across the same 9 processes | Same baseline sample |
| Drawnix incremental delta over `about:blank` | 38.9 MiB private working set, 72.5 MiB private bytes | Difference of one matched sample per condition |
| Qt WebEngine Drawnix host process tree, private working set | 133.6 MiB across 4 processes | One loaded-canvas sample using `WorkingSetPrivate` |
| Qt WebEngine Drawnix host process tree, private bytes | 240.5 MiB across the same 4 processes | Same sample using `PrivateBytes` |
| Qt WebEngine post-close process return | All 4 sampled PIDs were gone within 2 seconds | One measured close check |
| Qt WebEngine `about:blank` baseline | 116.6 MiB private working set, 191.7 MiB private bytes across 4 processes | Matched one-sample baseline |
| Qt WebEngine loaded-Drawnix delta over `about:blank` | 17.0 MiB private working set, 48.8 MiB private bytes | Difference of the matched samples |
| Empty / 200-element / media-heavy document memory | Not measured | Pending working UI automation and fixtures |
| Post-close process return to baseline | All 9 sampled PIDs were gone within 2 seconds after each test | Two measured close checks |
| Qt WebEngine runtime wheel | 132,865,252 bytes for the Windows x64 6.11.1 QtWebEngine runtime wheel | PyPI metadata, not Nemo installer delta |
| WebView2 Fixed Version distribution | Not measured locally | Not required for this test because Evergreen runtime is installed |

### Process Memory Method

The machine already had unrelated WebView2 processes. No existing processes were terminated. Every run used a unique WebView user-data directory and a separate root process. The sample included only the root process and descendants found through `Win32_Process.ParentProcessId`; unrelated system WebView2 processes were not included. Memory counters came from `Win32_PerfRawData_PerfProc_Process` matched by `IDProcess`, with `WorkingSetPrivate` used for private working set and `PrivateBytes` reported separately. The ordinary `WorkingSetSize` sum from earlier trial runs was 494.6–497.5 MiB for Drawnix and 443.1 MiB for `about:blank`. That counter includes shareable pages and should not be compared directly with Task Manager's private working set. It is not the headline result.

The 204.3 MiB Drawnix private working set includes the Qt Python host (about 62 MiB), the WebView2 browser process (about 59 MiB), and renderer/GPU/network/storage/crashpad subprocesses. Task Manager displaying a single process does not automatically equal the total private working set of the full WebView2 process tree. The matched `about:blank` tree was 165.4 MiB private working set. These are short prototype samples on this machine, not Nemo integration measurements or release budgets.

Two 15-second Drawnix smoke runs also returned exit code 0. Their earlier per-tree `PrivateBytes` sums were 303.6 MiB and 300.7 MiB; ordinary working-set sums were 497.5 MiB and 494.6 MiB. The private-working-set sample and matched blank-page sample below use the Windows performance counter specifically to avoid attributing shared mapped pages as private memory.

| Process role | Drawnix private WS | Drawnix private bytes | `about:blank` private WS | `about:blank` private bytes |
| --- | ---: | ---: | ---: | ---: |
| Qt runner parent (`python.exe`) | 0.6 MiB | 0.9 MiB | 0.6 MiB | 0.9 MiB |
| Windows console host | 1.1 MiB | 1.5 MiB | 1.1 MiB | 1.5 MiB |
| Qt application process (`python.exe`) | 61.9 MiB | 73.9 MiB | 62.2 MiB | 74.6 MiB |
| WebView2 browser process | 58.9 MiB | 77.8 MiB | 58.3 MiB | 77.5 MiB |
| WebView2 crashpad | 1.5 MiB | 2.4 MiB | 1.5 MiB | 2.4 MiB |
| WebView2 GPU process | 36.6 MiB | 87.0 MiB | 15.4 MiB | 35.3 MiB |
| WebView2 network utility | 8.4 MiB | 15.3 MiB | 7.9 MiB | 14.6 MiB |
| WebView2 storage utility | 3.4 MiB | 9.6 MiB | 3.3 MiB | 9.6 MiB |
| WebView2 renderer | 31.9 MiB | 45.6 MiB | 15.1 MiB | 25.1 MiB |
| **Total** | **204.3 MiB** | **314.0 MiB** | **165.4 MiB** | **241.5 MiB** |

## Mermaid conversion scope

The pinned Drawnix UI source says only flowchart, sequence diagram and class diagram convert to editable Drawnix elements. Other Mermaid types are rendered as images. This is upstream behavior found in `packages/drawnix/src/i18n/translations/zh.ts` and `packages/drawnix/src/components/ttd-dialog/mermaid-to-drawnix.tsx`. Runtime conversion for those three types was not exercised in this host spike.

## Reproduction

1. Use Python 3.12, Node/npm, GitHub source access, and Windows with WebView2 Evergreen.
2. Retrieve Drawnix commit `b138ff867943ddff6c4c79560e10ab6ee3b5600e` and run `npm ci` then `npm run build:web`.
3. Copy `dist/apps/web/` to this directory as `drawnix-dist/`.
4. Create an isolated Python 3.12 environment and install PyQt6 plus the intended host package. The release candidate source used here is `https://github.com/xiaosuawa/QtWebView` at `0.6.0rc10`.
5. Run `python run_qtwebview.py --smoke` to serve through the loopback origin. Verify both `page_loaded` events and a smoke result with `canvas: true`.
6. Run `python run_qtwebview.py --smoke --file-origin` to reproduce the file-origin comparison, where the page shell loads but the Drawnix canvas does not mount.
7. Run `python run_qtwebview.py --smoke --blank-page` to load `about:blank` with the same WebView2 host. Use unique `--data-dir` paths for memory comparisons.
8. Run `python run_qtwebview.py --interaction-smoke` for the bounded DOM toolbar/menu probe. Compare the reported board child counts before and after drawing. An increased count is required to count shape creation as passed.
9. In a separate environment with PyQt6-WebEngine installed, run `python run_qwebengine.py --smoke --data-dir <unique-temp-path>` for the Qt WebEngine comparison.

This spike does not yet satisfy the Phase 0 gate. Drawing, persistence/import/export, keyboard/clipboard, visual interaction and packaging behavior still need verification before selecting a host.
