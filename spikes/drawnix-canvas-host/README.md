# Drawnix Host Feasibility Spike

This isolated prototype loads a production Drawnix static build inside a Qt
window. It does not modify Nemo runtime dependencies or application code.

## Run

On Windows with Python 3.12, PyQt6 and WebView2 Evergreen installed:

```powershell
uv venv .venv --python 3.12
uv pip install --python .venv\Scripts\python.exe PyQt6==6.11.0
uv pip install --python .venv\Scripts\python.exe C:\path\to\QtWebView-source
python run_qtwebview.py
```

The upstream Drawnix bundle must be placed in `drawnix-dist/`. The committed
spike report records the upstream revision, build process and measured bundle
size. This runner uses a dedicated WebView user-data directory and can accept
another path with `--data-dir` to isolate repeatable runs.

`QtWebView-source` must be the upstream `xiaosuawa/QtWebView` checkout whose
`pyproject.toml` declares `0.6.0rc10`. The PyPI release `qtwebview2==0.5.0`
uses the older pythonnet/WinForms backend and does not match this runner.

For a short diagnostic run, add `--smoke`. A successful load must print both
`page_loaded` and a non-empty `smoke_result`.

## Qt WebEngine comparison

In a separate Python 3.12 environment, install the Qt WebEngine host and run
the bounded local Drawnix smoke:

```powershell
python -m pip install PyQt6==6.11.0 PyQt6-WebEngine==6.11.0
python run_qwebengine.py --smoke --data-dir C:\Temp\drawnix-qwebengine-profile
```

The runner uses a loopback-only static file server and a dedicated persistent
profile. The report records the measured process-tree memory sample.
