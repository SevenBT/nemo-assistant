# Note editor frontend

This folder contains the CodeMirror 6 editor source. The checked-in static bundle
is generated in `resources/note_editor/`.

Build from this directory with the pinned npm lockfile:

```powershell
npm ci
npm run build
```

The page expects Qt WebEngine's `qrc:///qtwebchannel/qwebchannel.js` and a
QWebChannel object named `noteBridge`. Add `lang=en` or `lang=zh` to the page URL
to localize the editor UI. It subscribes to `documentLoaded`, sends
full Markdown and its local revision through `contentChanged(content, revision)`,
and accepts `applyContent(content, new_revision)` to apply a versioned Agent edit
as one isolated undo step. It calls `openWikiLink` or
`openExternalUrl` for rendered links. Clipboard-pasted and dropped images are
read from browser `File` objects and sent to `savePastedImage(base64, filename)`.
After `imageSaved(markdown_reference)`, the reference is inserted at the current
editor selection. The host supplies the current note's same-origin
`/vault/.../` directory URL as the fourth
`documentLoaded(content, title, revision, assetBaseUrl)` signal argument for each
loaded note.

The host can call `window.nemoNotes.requestSnapshot()` through `runJavaScript` to
receive `{content, revision}` and also emit it through `contentChanged`.

Markdown HTML is sanitized before display. Images must resolve to the same host
under `/vault/`. Notes cannot load remote resources through the editor page.
