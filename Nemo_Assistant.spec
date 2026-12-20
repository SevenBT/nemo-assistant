# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

httpx_datas, httpx_binaries, httpx_hiddenimports = collect_all('httpx')
httpcore_datas, httpcore_binaries, httpcore_hiddenimports = collect_all('httpcore')
# tiktoken registers its encodings (cl100k_base, etc.) via the tiktoken_ext
# namespace plugin package, discovered dynamically at runtime — PyInstaller's
# static analysis misses it, causing "Unknown encoding cl100k_base / Plugins
# found: []". collect_all grabs the plugin submodules + tiktoken's data files.
tiktoken_datas, tiktoken_binaries, tiktoken_hiddenimports = collect_all('tiktoken')
tiktoken_ext_hiddenimports = collect_submodules('tiktoken_ext')
# WebRouter (optional keyless search) loads its providers with importlib and
# reads its data files with importlib.resources, so collect both.
webrouter_datas, webrouter_binaries, webrouter_hiddenimports = collect_all('web_router')

# RapidOCR opens its config, character dictionary and ONNX models by path.
# UI Automation loads its architecture-specific DLL from the package's bin/.
# Neither package's non-Python resources are found by import analysis alone.
ocr_datas = collect_data_files('rapidocr_onnxruntime')
uia_datas = collect_data_files('uiautomation')

# Built-in tools are discovered dynamically at runtime (pkgutil), so PyInstaller's
# static analysis won't see them. Force-collect every app.tools.* submodule.
tool_hiddenimports = collect_submodules('app.tools')

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=httpx_binaries + httpcore_binaries + tiktoken_binaries + webrouter_binaries,
    datas=[
        *httpx_datas,
        *httpcore_datas,
        *tiktoken_datas,
        *webrouter_datas,
        *ocr_datas,
        *uia_datas,
        # Bundle app assets. In onefile mode the bootloader unpacks these into
        # sys._MEIPASS at runtime; config.py resolves ASSETS_DIR against that
        # dir. Built-in tools live in the app.tools package (collected
        # automatically).
        ('assets', 'assets'),
        ('drawnix', 'drawnix'),
    ],
    hiddenimports=[
        *httpx_hiddenimports,
        *httpcore_hiddenimports,
        *tiktoken_hiddenimports,
        *tiktoken_ext_hiddenimports,
        *webrouter_hiddenimports,
        *tool_hiddenimports,
        'apscheduler',
        'apscheduler.schedulers.background',
        'apscheduler.executors.pool',
        'apscheduler.jobstores.memory',
        'apscheduler.triggers.cron',
        'apscheduler.triggers.date',
        'apscheduler.triggers.interval',
        'PyQt6',
        'PyQt6.QtCore',
        'PyQt6.QtGui',
        'PyQt6.QtWidgets',
        'PyQt6.QtWebEngineCore',
        'PyQt6.QtWebEngineWidgets',
        # Built-in app modules are collected above. User-added tools that need
        # extra third-party packages should install them into user tool runtime.
        'runpy',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['litellm', 'openai', 'anthropic', 'nemo_eval', 'app.eval', 'tkinter', '_tkinter', 'tk', 'tcl', 'gevent'],
    noarchive=False,
)

pyz = PYZ(a.pure)

# Onefile build: pack binaries + datas into a single self-extracting exe.
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='Nemo Assistant',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='assets/app_icon.ico',
)
