# Drawnix Static Resource Build

The application bundles the production static build of Drawnix at upstream
revision `b138ff867943ddff6c4c79560e10ab6ee3b5600e`. The bundle is stored in
the repository's `drawnix/` directory and mapped to `drawnix/` by
`Nemo_Assistant.spec`, which makes it available as `BUNDLE_DIR / "drawnix"` in
source and frozen builds.

To rebuild the adapter-enabled resource, check out the pinned upstream revision
and run the sync script from the Nemo repository root:

```powershell
git clone https://github.com/plait-board/drawnix.git drawnix-upstream
git -C drawnix-upstream checkout b138ff867943ddff6c4c79560e10ab6ee3b5600e
uv run --extra desktop --extra dev --frozen python scripts/sync_drawnix.py --source drawnix-upstream
```

The script verifies the exact upstream commit, archives that commit into a
temporary source tree, replaces the web entry with
`resources/drawnix-adapter/nemo-canvas.tsx`, applies
`resources/drawnix-adapter/desktop-menu.patch`, runs `npm ci` and
`npm run build:web`, then copies the production HTML, assets, and favicon into
`drawnix/`. It does not modify the supplied checkout. The adapter uses Drawnix's
public component callbacks and QWebChannel to persist snapshots in Nemo,
receive imports, and request PNG exports. The generated HTML loads Qt's
`qwebchannel.js` resource and removes the upstream Umami analytics script. The
sync omits website-only product showcase images and SEO metadata. The generated
`NEMO_DRAWNIX_RESOURCES.json` records the commit and copied-file manifest, and
`LICENSE.txt` carries the upstream MIT notice. The script refuses to replace an
existing directory without its generated manifest and removes stale files only
when they are listed in that manifest.

The desktop menu patch removes the Drawnix language picker and GitHub link
from the application's menu. Nemo passes its startup language to Drawnix
when loading the editor. The patch also lets the adapter register the
symbol renderer and place the library controls alongside the editor toolbar.

The sync script copies the offline library from
`resources/drawnix-adapter/catalog/` to `drawnix/assets/canvas-catalog/`.
The editor and its AI tools read the same manifest. The bundled vector
paths come from Tabler Icons 3.34.1, with its MIT notice copied alongside
the manifest. Templates use the same structured diagram format as AI
creation, including editable regions and bound connections.

The adapter uses the upstream locked `elkjs@0.9.3` package to lay out Plait
elements in a dedicated Web Worker. The build copies the corresponding worker
into the bundle and retains the EPL-2.0 license. The worker is loaded from the
same local origin as the editor, so the normal QWebEngine request boundary
continues to apply.

The bundle exposes `window.nemoConvertDiagram(kind, source)` in
`?mode=generate`. Chat uses this page to create editable elements from Markdown
or Mermaid and generate a bounded PNG in the same page. The editor uses the same
thumbnail renderer after saving a document. The canvas library displays cached
PNGs with native Qt widgets and starts WebEngine when the user opens the editor.

Use `--dist` only for a prebuilt output that already contains the Nemo bridge
symbols. This mode rejects an unmodified upstream web build.

The generated `NEMO_DRAWNIX_RESOURCES.json` records the exact number of
runtime files and their uncompressed size for each build. The ELK worker
contributes about 1.59 MB before compression.
The final installer size depends mostly on the Qt WebEngine runtime. Measure the
PyInstaller output after resource or dependency changes.
