import { basicSetup } from "codemirror";
import { markdown, markdownLanguage } from "@codemirror/lang-markdown";
import { HighlightStyle, syntaxHighlighting } from "@codemirror/language";
import { EditorSelection, EditorState, Transaction } from "@codemirror/state";
import { EditorView, keymap } from "@codemirror/view";
import { indentWithTab, isolateHistory } from "@codemirror/commands";
import { tags } from "@lezer/highlight";
import { createLivePreview } from "./live_preview.js";
import { editableMarkdownSyntax } from "./editable_markdown.js";
import { commitTableCell } from "./editable_table.js";
import { commitSourceEditor } from "./source_editor.js";
import { textSelectionHighlight } from "./text_selection.js";
import "./style.css";

const saveIndicator = document.querySelector("#save-indicator");
const connectionError = document.querySelector("#connection-error");
const editorRoot = document.querySelector("#editor-root");
const query = new URLSearchParams(window.location.search);
const english = query.get("lang")?.toLowerCase().startsWith("en") ?? false;

const markdownHighlight = syntaxHighlighting(HighlightStyle.define([
  { tag: [tags.meta, tags.processingInstruction, tags.comment], color: "var(--note-secondary)" },
  { tag: [tags.heading, tags.strong], fontWeight: "bold" },
  { tag: tags.emphasis, fontStyle: "italic" },
  { tag: tags.strikethrough, textDecoration: "line-through" },
  { tag: [tags.link, tags.url], color: "var(--note-accent-ink)", textDecoration: "underline" },
  { tag: tags.monospace, color: "var(--note-accent-ink)" },
]));

const labels = {
  note: ["笔记", "Note"],
  editor: ["Markdown 笔记编辑器", "Markdown note editor"],
  waitingConnection: ["等待连接", "Waiting for host"],
  connectionError: ["无法连接笔记编辑器。", "Could not connect to the note editor."],
  image: ["图片", "Image"],
  mermaid: ["Mermaid 图表", "Mermaid diagram"],
  mermaidError: ["Mermaid 图表无法渲染，请检查源码", "Could not render the Mermaid diagram. Check its source."],
  task: ["待办", "Task"],
  properties: ["笔记属性", "Properties"],
  propertiesSource: ["编辑 YAML", "Edit YAML"],
  addProperty: ["添加笔记属性", "Add property"],
  propertyName: ["属性名称", "Property name"],
  duplicateProperty: ["属性已存在", "This property already exists"],
  addTag: ["添加标签", "Add tag"],
  removeTag: ["移除标签", "Remove tag"],
  editSource: ["编辑源码", "Edit source"],
  editCell: ["编辑单元格", "Edit cell"],
  invalidSource: ["内容格式有误，请检查后再保存。", "Check the source syntax before saving."],
  sourceConflict: ["笔记已变化，请退出后重新编辑。", "The note changed. Exit and edit again."],
  imageSaveFailed: ["图片保存失败", "Image could not be saved"],
  agentConflict: ["笔记已变化，Agent 修改未应用", "The note changed. Agent changes were not applied."],
  agentApplied: ["Agent 修改已应用", "Agent changes applied"],
  imageUnavailable: ["图片保存不可用", "Image saving is unavailable"],
  imageReadFailed: ["无法读取图片", "Could not read the image"],
  imageSaving: ["正在保存图片…", "Saving image…"],
  unsaved: ["未保存", "Unsaved"],
  changesSent: ["变更已发送", "Changes sent"],
  previousNoteImageSaved: ["图片已保存到之前打开的笔记", "Image saved to the previously opened note"],
  saved: ["已保存", "Saved"],
  saveFailed: ["保存失败", "Save failed"],
  bridgeUnavailable: ["宿主桥接对象不可用", "Note host bridge is unavailable"],
  webChannelUnavailable: ["QWebChannel 不可用", "QWebChannel is unavailable"],
};

function text(key) {
  const value = labels[key];
  return value ? value[english ? 1 : 0] : key;
}

function initializeLocalizedChrome() {
  document.documentElement.lang = english ? "en" : "zh-CN";
  document.title = text("note");
  editorRoot.setAttribute("aria-label", text("editor"));
  saveIndicator.textContent = text("waitingConnection");
  connectionError.textContent = text("connectionError");
}

initializeLocalizedChrome();

let bridge = null;
let editor = null;
let editorInitialized = false;
let revision = 0;
let activeAssetBase = "";
let activeTitle = "";
let saveTimer = 0;
let statusTimer = 0;
let isLoadingDocument = false;
let isApplyingAgentContent = false;
let documentGeneration = 0;
let documentPaintFrame = 0;
let imageSaveInFlight = null;
const pendingImageSaves = [];

const imageExtensions = new Set([".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"]);

function setSaveStatus(message, temporary = false) {
  saveIndicator.textContent = message;
  window.clearTimeout(statusTimer);
  if (temporary) {
    statusTimer = window.setTimeout(() => {
      saveIndicator.textContent = "";
    }, 1800);
  }
}

function applyPalette({ scheme, ...colors }) {
  const { style } = document.documentElement;
  style.colorScheme = scheme === "dark" ? "dark" : "light";
  for (const [role, value] of Object.entries(colors)) {
    style.setProperty("--note-" + role, value);
  }
}

function isImageFile(file) {
  if (file.type?.startsWith("image/")) {
    return true;
  }
  const extension = file.name?.match(/\.[^.]+$/)?.[0]?.toLowerCase();
  return imageExtensions.has(extension);
}

function imageFilesFromTransfer(transfer) {
  if (!transfer) {
    return [];
  }

  const files = Array.from(transfer.files || []).filter(isImageFile);
  if (files.length) {
    return files;
  }

  const itemFiles = Array.from(transfer.items || [])
    .filter((item) => item.kind === "file" && item.type.startsWith("image/"))
    .map((item) => item.getAsFile())
    .filter(Boolean)
    .filter(isImageFile);
  const seen = new Set();
  return itemFiles.filter((file) => {
    const key = `${file.name}:${file.type}:${file.size}:${file.lastModified}`;
    if (seen.has(key)) {
      return false;
    }
    seen.add(key);
    return true;
  });
}

function insertSavedImage(markdownReference) {
  if (!editor || typeof markdownReference !== "string" || !markdownReference) {
    setSaveStatus(text("imageSaveFailed"), true);
    return;
  }

  const selection = editor.state.selection.main;
  editor.dispatch({
    changes: {
      from: selection.from,
      to: selection.to,
      insert: markdownReference,
    },
    selection: { anchor: selection.from + markdownReference.length },
    scrollIntoView: true,
  });
  editor.focus();
}

function mapSelectionPosition(position, oldContent, newContent) {
  if (oldContent.length === 0) {
    return Math.min(position, newContent.length);
  }

  let prefixLength = 0;
  const sharedLength = Math.min(oldContent.length, newContent.length);
  while (prefixLength < sharedLength && oldContent[prefixLength] === newContent[prefixLength]) {
    prefixLength += 1;
  }

  let suffixLength = 0;
  const maxSuffixLength = Math.min(oldContent.length - prefixLength, newContent.length - prefixLength);
  while (
    suffixLength < maxSuffixLength
    && oldContent[oldContent.length - suffixLength - 1] === newContent[newContent.length - suffixLength - 1]
  ) {
    suffixLength += 1;
  }

  if (position <= prefixLength) {
    return position;
  }

  const oldSuffixStart = oldContent.length - suffixLength;
  const newSuffixStart = newContent.length - suffixLength;
  if (position >= oldSuffixStart) {
    return newSuffixStart + position - oldSuffixStart;
  }

  return Math.min(newSuffixStart, prefixLength + position - prefixLength);
}

function applyAgentContent(content, newRevision) {
  if (!editor || typeof content !== "string" || !Number.isInteger(newRevision) || newRevision !== revision + 1) {
    setSaveStatus(text("agentConflict"), true);
    return;
  }

  const oldContent = editor.state.doc.toString();
  const oldSelection = editor.state.selection;
  const mappedSelection = EditorSelection.create(
    oldSelection.ranges.map((range) => EditorSelection.range(
      mapSelectionPosition(range.anchor, oldContent, content),
      mapSelectionPosition(range.head, oldContent, content),
    )),
    oldSelection.mainIndex,
  );

  isApplyingAgentContent = true;
  revision = newRevision;
  try {
    editor.dispatch({
      changes: { from: 0, to: oldContent.length, insert: content },
      selection: mappedSelection,
      annotations: [
        Transaction.addToHistory.of(true),
        isolateHistory.of("full"),
      ],
      scrollIntoView: true,
    });
  } finally {
    isApplyingAgentContent = false;
  }

  if (bridge && typeof bridge.contentChanged === "function") {
    bridge.contentChanged(editor.state.doc.toString(), revision);
  }
  setSaveStatus(text("agentApplied"), true);
}

function saveNextImage() {
  if (imageSaveInFlight || pendingImageSaves.length === 0) {
    return;
  }

  const queuedImage = pendingImageSaves.shift();
  if (queuedImage.generation !== documentGeneration) {
    saveNextImage();
    return;
  }
  if (!bridge || typeof bridge.savePastedImage !== "function") {
    setSaveStatus(text("imageUnavailable"), true);
    return;
  }

  imageSaveInFlight = queuedImage;
  const reader = new FileReader();
  reader.onerror = () => {
    imageSaveInFlight = null;
    setSaveStatus(text("imageReadFailed"), true);
    saveNextImage();
  };
  reader.onload = () => {
    if (queuedImage.generation !== documentGeneration) {
      imageSaveInFlight = null;
      saveNextImage();
      return;
    }

    const dataUrl = typeof reader.result === "string" ? reader.result : "";
    const separator = dataUrl.indexOf(",");
    if (separator < 0) {
      imageSaveInFlight = null;
      setSaveStatus(text("imageReadFailed"), true);
      saveNextImage();
      return;
    }

    setSaveStatus(text("imageSaving"));
    bridge.savePastedImage(dataUrl.slice(separator + 1), queuedImage.filename, queuedImage.generation);
  };
  reader.readAsDataURL(queuedImage.file);
}

function queueImageFiles(files) {
  for (const file of files) {
    pendingImageSaves.push({
      file,
      filename: file.name || "pasted-image.png",
      generation: documentGeneration,
    });
  }
  saveNextImage();
}

function handleImageTransfer(event) {
  const files = imageFilesFromTransfer(event.clipboardData || event.dataTransfer);
  if (files.length === 0) {
    return false;
  }
  event.preventDefault();
  queueImageFiles(files);
  return true;
}

function loadDocument(
  content,
  title,
  documentRevision,
  assetBaseUrl = "",
  hostGeneration = null,
  preserveView = false,
) {
  if (typeof content !== "string") {
    return;
  }

  const previousSelection = preserveView && editor ? editor.state.selection : null;
  const previousScrollTop = preserveView && editor ? editor.scrollDOM.scrollTop : 0;
  const previousScrollLeft = preserveView && editor ? editor.scrollDOM.scrollLeft : 0;
  window.clearTimeout(saveTimer);
  isLoadingDocument = true;
  documentGeneration = hostGeneration !== null
    && hostGeneration !== undefined
    && Number.isFinite(Number(hostGeneration))
    ? Number(hostGeneration)
    : documentGeneration + 1;
  revision = Number.isFinite(Number(documentRevision)) ? Number(documentRevision) : 0;
  activeTitle = typeof title === "string" ? title : "";
  activeAssetBase = typeof assetBaseUrl === "string" ? assetBaseUrl : "";

  if (editor) {
    editor.destroy();
  }

  editor = new EditorView({
    state: EditorState.create({
      doc: content,
      ...(previousSelection ? { selection: previousSelection } : {}),
      extensions: [
        basicSetup,
        textSelectionHighlight,
        markdown({ base: markdownLanguage, extensions: editableMarkdownSyntax }),
        markdownHighlight,
        EditorView.lineWrapping,
        keymap.of([indentWithTab]),
        createLivePreview({
          assetBase: activeAssetBase,
          imagePlaceholder: text("image"),
          taskLabel: text("task"),
          propertiesLabel: text("properties"),
          propertiesSourceLabel: text("propertiesSource"),
          addPropertyLabel: text("addProperty"),
          propertyNameLabel: text("propertyName"),
          duplicatePropertyLabel: text("duplicateProperty"),
          addTagLabel: text("addTag"),
          removeTagLabel: text("removeTag"),
          mermaidLabel: text("mermaid"),
          mermaidErrorLabel: text("mermaidError"),
          sourceLabels: {
            edit: text("editSource"),
            cell: text("editCell"),
            invalid: text("invalidSource"),
            conflict: text("sourceConflict"),
          },
          openWikiLink: (target) => {
            if (bridge && typeof bridge.openWikiLink === "function") {
              bridge.openWikiLink(target);
            }
          },
          openExternalUrl: (url) => {
            if (bridge && typeof bridge.openExternalUrl === "function") {
              bridge.openExternalUrl(url);
            }
          },
        }),
        EditorView.updateListener.of((update) => {
          if (!update.docChanged || isLoadingDocument || isApplyingAgentContent) {
            return;
          }
          revision += 1;
          const changedRevision = revision;
          saveIndicator.textContent = text("unsaved");
          window.clearTimeout(saveTimer);
          const sendChanges = () => {
            if (bridge && typeof bridge.contentChanged === "function") {
              bridge.contentChanged(update.view.state.doc.toString(), changedRevision);
              setSaveStatus(text("changesSent"), true);
            }
          };
          if (update.transactions.some((transaction) => (
            transaction.isUserEvent("input.task") || transaction.isUserEvent("input.source")
          ))) {
            sendChanges();
          } else {
            saveTimer = window.setTimeout(sendChanges, 220);
          }
        }),
        EditorView.domEventHandlers({
          paste: (event) => handleImageTransfer(event),
          dragover: (event) => {
            const files = imageFilesFromTransfer(event.dataTransfer);
            if (files.length === 0) {
              return false;
            }
            event.preventDefault();
            return true;
          },
          drop: (event) => handleImageTransfer(event),
        }),
        EditorView.contentAttributes.of({ spellcheck: "false" }),
      ],
    }),
    parent: editorRoot,
  });
  editor.scrollDOM.scrollTop = previousScrollTop;
  editor.scrollDOM.scrollLeft = previousScrollLeft;

  isLoadingDocument = false;
  setSaveStatus("");
  scheduleDocumentRendered();
  if (!editorInitialized) {
    editorInitialized = true;
    bridge.editorInitialized();
  }
}

function scheduleDocumentRendered() {
  window.cancelAnimationFrame(documentPaintFrame);
  if (document.hidden || typeof bridge?.editorDocumentRendered !== "function") {
    return;
  }
  const generation = documentGeneration;
  // Give the visible editor a rendering opportunity before removing the Qt cover.
  documentPaintFrame = window.requestAnimationFrame(() => {
    documentPaintFrame = window.requestAnimationFrame(() => {
      if (!document.hidden) {
        bridge.editorDocumentRendered(generation);
      }
    });
  });
}

document.addEventListener("visibilitychange", () => {
  if (editor) {
    scheduleDocumentRendered();
  }
});

function connectBridge(noteBridge) {
  bridge = noteBridge;
  connectionError.hidden = true;
  setSaveStatus("");

  if (bridge.paletteChanged && typeof bridge.paletteChanged.connect === "function") {
    bridge.paletteChanged.connect(applyPalette);
  }
  if (bridge.documentLoaded && typeof bridge.documentLoaded.connect === "function") {
    bridge.documentLoaded.connect(loadDocument);
  }
  if (bridge.assetBaseChanged && typeof bridge.assetBaseChanged.connect === "function") {
    bridge.assetBaseChanged.connect((assetBaseUrl) => {
      if (editor) {
        commitTableCell(editor);
        commitSourceEditor(editor);
        loadDocument(editor.state.doc.toString(), activeTitle, revision, assetBaseUrl, documentGeneration, true);
      }
    });
  }
  if (bridge.applyContent && typeof bridge.applyContent.connect === "function") {
    bridge.applyContent.connect(applyAgentContent);
  }
  if (bridge.imageSaved && typeof bridge.imageSaved.connect === "function") {
    bridge.imageSaved.connect((markdownReference) => {
      const request = imageSaveInFlight;
      imageSaveInFlight = null;
      if (request && request.generation === documentGeneration) {
        insertSavedImage(markdownReference);
      } else if (request) {
        setSaveStatus(text("previousNoteImageSaved"), true);
      }
      saveNextImage();
    });
  }
  if (bridge.imageSaveFailed && typeof bridge.imageSaveFailed.connect === "function") {
    bridge.imageSaveFailed.connect((message) => {
      imageSaveInFlight = null;
      setSaveStatus(typeof message === "string" ? message : text("imageSaveFailed"), true);
      saveNextImage();
    });
  }
  if (bridge.documentSaved && typeof bridge.documentSaved.connect === "function") {
    bridge.documentSaved.connect((savedRevision) => {
      if (Number(savedRevision) === revision) {
        setSaveStatus(text("saved"), true);
      }
    });
  }
  if (bridge.saveFailed && typeof bridge.saveFailed.connect === "function") {
    bridge.saveFailed.connect((message) => {
      setSaveStatus(typeof message === "string" ? message : text("saveFailed"));
    });
  }

  // Python emits documentLoaded after the WebChannel client connects.
  if (typeof bridge.editorReady === "function") {
    bridge.editorReady();
  }
}

if (typeof QWebChannel === "function" && window.qt?.webChannelTransport) {
  new QWebChannel(window.qt.webChannelTransport, (channel) => {
    if (channel.objects.noteBridge) {
      connectBridge(channel.objects.noteBridge);
      return;
    }
    connectionError.hidden = false;
    setSaveStatus(text("bridgeUnavailable"));
  });
} else {
  connectionError.hidden = false;
  setSaveStatus(text("webChannelUnavailable"));
}

window.nemoNotes = {
  requestSnapshot() {
    if (!editor) {
      return null;
    }
    commitTableCell(editor);
    commitSourceEditor(editor);
    const content = editor.state.doc.toString();
    if (bridge && typeof bridge.contentChanged === "function") {
      bridge.contentChanged(content, revision, documentGeneration);
    }
    return { content, revision, generation: documentGeneration };
  },
  scrollToHeading(title, occurrence = 0) {
    if (!editor || typeof title !== "string") {
      return false;
    }
    let seen = 0;
    for (let number = 1; number <= editor.state.doc.lines; number += 1) {
      const line = editor.state.doc.line(number);
      const match = line.text.match(/^#{1,6}\s+(.+?)(?:\s+#+\s*)?$/);
      if (!match || match[1].trim() !== title) {
        continue;
      }
      if (seen === occurrence) {
        editor.dispatch({
          selection: { anchor: line.from },
          effects: EditorView.scrollIntoView(line.from, { y: "start" }),
        });
        editor.focus();
        return true;
      }
      seen += 1;
    }
    return false;
  },
};

window.addEventListener("beforeunload", () => {
  window.clearTimeout(saveTimer);
  if (bridge && editor && typeof bridge.contentChanged === "function") {
    commitTableCell(editor);
    commitSourceEditor(editor);
    bridge.contentChanged(editor.state.doc.toString(), revision, documentGeneration);
  }
});
