import { marked } from "marked";
import DOMPurify from "dompurify";
import { isolateHistory } from "@codemirror/commands";
import { StateField } from "@codemirror/state";
import { Decoration, EditorView, WidgetType } from "@codemirror/view";

const FENCE_OPEN = /^\s*(`{3,}|~{3,})\s*([\w.+-]*)\s*$/;
const TABLE_DIVIDER = /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/;
const WIKI_LINK = /\[\[([^\]]+)\]\]/g;
const LIST_ITEM = /^((\s*)([-+*]|\d+[.)])\s+)(.*)$/;
const TASK_ITEM = /^\[([ xX])\](?:[ \t]+(.*)|$)/;

const inlineAllowedTags = [
  "a", "b", "blockquote", "br", "code", "del", "em", "i", "img", "s", "strong", "sub", "sup",
];
const inlineAllowedAttributes = ["alt", "class", "href", "src", "title"];
const tableAllowedTags = [...inlineAllowedTags, "p", "table", "thead", "tbody", "tr", "th", "td"];
const blockAllowedAttributes = [...inlineAllowedAttributes, "align", "colspan", "rowspan"];

marked.setOptions({
  gfm: true,
  breaks: true,
  async: false,
});

function cleanMarkdownHtml(html, { table = false } = {}) {
  return DOMPurify.sanitize(html, {
    ALLOWED_TAGS: table ? tableAllowedTags : inlineAllowedTags,
    ALLOWED_ATTR: blockAllowedAttributes,
    ALLOW_DATA_ATTR: false,
    FORBID_TAGS: ["iframe", "script", "style", "svg", "math", "video", "audio"],
  });
}

function resolveVaultImage(source, assetBase) {
  if (!assetBase || !source || /^(?:[a-z][a-z0-9+.-]*:|\/\/)/i.test(source)) {
    return null;
  }

  try {
    const base = new URL(assetBase, window.location.href);
    const resolved = new URL(source.replaceAll("\\", "/"), base);
    if (resolved.origin !== window.location.origin || !resolved.pathname.startsWith("/vault/")) {
      return null;
    }
    return resolved.href;
  } catch {
    return null;
  }
}

function appendInlineContent(target, source, options) {
  const { assetBase, openWikiLink } = options;
  const wikiTargets = [];
  const maskedSource = source.replace(WIKI_LINK, (_match, rawTarget) => {
    const parts = rawTarget.split("|");
    const targetName = parts[0].trim();
    const alias = parts.length > 1 ? parts.slice(1).join("|").trim() : targetName;
    const token = `NEMOWIKILINK${wikiTargets.length}TOKEN`;
    wikiTargets.push({ token, target: targetName, alias });
    return token;
  });

  const html = cleanMarkdownHtml(marked.parseInline(maskedSource));
  const template = document.createElement("template");
  template.innerHTML = html;

  for (const image of template.content.querySelectorAll("img")) {
    const sourceUrl = image.getAttribute("src") || "";
    const safeUrl = resolveVaultImage(sourceUrl, assetBase);
    image.loading = "lazy";
    image.referrerPolicy = "no-referrer";
    if (!safeUrl) {
      const fallback = document.createElement("span");
      fallback.className = "md-image-placeholder";
      fallback.textContent = image.getAttribute("alt") || options.imagePlaceholder || "Image";
      image.replaceWith(fallback);
      continue;
    }
    image.src = safeUrl;
  }

  for (const anchor of template.content.querySelectorAll("a")) {
    const href = anchor.getAttribute("href") || "";
    if (!/^https?:/i.test(href)) {
      anchor.removeAttribute("href");
    }
    anchor.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      if (/^https?:/i.test(href)) {
        options.openExternalUrl(href);
      }
    });
  }

  const walker = document.createTreeWalker(template.content, NodeFilter.SHOW_TEXT);
  const textNodes = [];
  while (walker.nextNode()) {
    if (wikiTargets.some(({ token }) => walker.currentNode.nodeValue.includes(token))) {
      textNodes.push(walker.currentNode);
    }
  }

  for (const textNode of textNodes) {
    const value = textNode.nodeValue;
    const fragment = document.createDocumentFragment();
    let cursor = 0;
    while (cursor < value.length) {
      const next = wikiTargets
        .map((item) => ({ item, index: value.indexOf(item.token, cursor) }))
        .filter(({ index }) => index >= 0)
        .sort((left, right) => left.index - right.index)[0];
      if (!next) {
        fragment.append(document.createTextNode(value.slice(cursor)));
        break;
      }
      if (next.index > cursor) {
        fragment.append(document.createTextNode(value.slice(cursor, next.index)));
      }
      const link = document.createElement("a");
      link.className = "wiki-link";
      link.href = "#";
      link.textContent = next.item.alias;
      link.addEventListener("click", (event) => {
        event.preventDefault();
        event.stopPropagation();
        openWikiLink(next.item.target);
      });
      fragment.append(link);
      cursor = next.index + next.item.token.length;
    }
    textNode.replaceWith(fragment);
  }

  target.append(template.content);
}

function renderLine(line, options, toggleTask) {
  const container = document.createElement("div");
  container.className = "md-rendered-line";

  const heading = line.text.match(/^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$/);
  if (heading) {
    const level = heading[1].length;
    const element = document.createElement(`h${level}`);
    appendInlineContent(element, heading[2], options);
    container.classList.add("md-heading-line");
    container.append(element);
    return container;
  }

  if (/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line.text)) {
    container.classList.add("md-horizontal-rule-line");
    container.append(document.createElement("hr"));
    return container;
  }

  const quote = line.text.match(/^\s{0,3}>\s?(.*)$/);
  if (quote) {
    const blockquote = document.createElement("blockquote");
    appendInlineContent(blockquote, quote[1], options);
    container.classList.add("md-quote-line");
    container.append(blockquote);
    return container;
  }

  const list = line.text.match(LIST_ITEM);
  if (list) {
    const item = document.createElement("div");
    item.className = "md-list-item";
    const indent = list[2].replaceAll("\t", "    ").length;
    item.style.setProperty("--indent", String(Math.min(8, Math.floor(indent / 2))));
    const task = list[4].match(TASK_ITEM);
    const marker = document.createElement("span");
    marker.className = "md-list-marker";
    const text = document.createElement("span");
    text.className = "md-list-text";
    appendInlineContent(text, task ? task[2] ?? "" : list[4], options);
    if (task) {
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.className = "md-task-checkbox";
      checkbox.checked = task[1] !== " ";
      checkbox.setAttribute("aria-label", text.textContent.trim() || options.taskLabel);
      checkbox.addEventListener("change", () => toggleTask(list[1].length + 1, checkbox.checked));
      marker.append(checkbox);
      item.classList.toggle("md-task-completed", checkbox.checked);
    } else {
      marker.textContent = /^\d/.test(list[3]) ? list[3] : "•";
    }
    item.append(marker, text);
    container.classList.add("md-list-line");
    container.append(item);
    return container;
  }

  const paragraph = document.createElement("div");
  paragraph.className = "md-paragraph-line";
  const indent = line.text.match(/^(\s+)/)?.[1] || "";
  if (indent) {
    paragraph.style.paddingLeft = `${Math.min(indent.replaceAll("\t", "    ").length * 0.5, 8)}em`;
  }
  appendInlineContent(paragraph, line.text.trimStart(), options);
  container.append(paragraph);
  return container;
}

function documentLines(state) {
  const lines = [];
  for (let number = 1; number <= state.doc.lines; number += 1) {
    const line = state.doc.line(number);
    lines.push({ number, from: line.from, to: line.to, text: line.text });
  }
  return lines;
}

function findCodeBlocks(lines) {
  const blocks = [];
  const unavailableLines = new Set();

  for (let index = 0; index < lines.length; index += 1) {
    const opening = lines[index].text.match(FENCE_OPEN);
    if (!opening) {
      continue;
    }

    const marker = opening[1];
    let end = index + 1;
    const closePattern = new RegExp(`^\\s*${marker[0]}{${marker.length},}\\s*$`);
    while (end < lines.length && !closePattern.test(lines[end].text)) {
      end += 1;
    }
    const hasClosingFence = end < lines.length;
    if (!hasClosingFence) {
      end = lines.length - 1;
    }

    const block = {
      type: "code",
      start: index,
      end,
      language: opening[2] || "",
      hasClosingFence,
      lines: lines.slice(index + 1, hasClosingFence ? end : end + 1),
    };
    blocks.push(block);
    for (let line = index; line <= end; line += 1) {
      unavailableLines.add(line);
    }
    index = end;
  }

  return { blocks, unavailableLines };
}

function findTableBlocks(lines, unavailableLines) {
  const blocks = [];
  for (let index = 0; index + 1 < lines.length; index += 1) {
    if (unavailableLines.has(index) || unavailableLines.has(index + 1)) {
      continue;
    }
    if (!lines[index].text.includes("|") || !TABLE_DIVIDER.test(lines[index + 1].text)) {
      continue;
    }

    let end = index + 1;
    while (end + 1 < lines.length && !unavailableLines.has(end + 1) && lines[end + 1].text.includes("|")) {
      end += 1;
    }
    blocks.push({ type: "table", start: index, end, lines: lines.slice(index, end + 1) });
    for (let line = index; line <= end; line += 1) {
      unavailableLines.add(line);
    }
    index = end;
  }
  return blocks;
}

class RenderedBlockWidget extends WidgetType {
  constructor({ type, lines, language, markdown, startLine, options }) {
    super();
    this.type = type;
    this.lines = lines;
    this.language = language;
    this.markdown = markdown;
    this.startLine = startLine;
    this.options = options;
  }

  eq(other) {
    return other instanceof RenderedBlockWidget
      && other.type === this.type
      && other.markdown === this.markdown
      && other.language === this.language
      && other.startLine === this.startLine;
  }

  toDOM(view) {
    const wrapper = document.createElement("div");
    wrapper.className = `md-rendered-block md-rendered-${this.type}`;
    wrapper.setAttribute("contenteditable", "false");

    if (this.type === "code") {
      const pre = document.createElement("pre");
      const code = document.createElement("code");
      if (/^[\w.+-]+$/.test(this.language)) {
        code.className = `language-${this.language}`;
      }
      this.lines.forEach((line, index) => {
        const span = document.createElement("span");
        span.className = "md-code-line";
        span.dataset.sourceLine = String(this.startLine + index + 1);
        span.textContent = line.text;
        code.append(span);
        if (index < this.lines.length - 1) {
          code.append(document.createTextNode("\n"));
        }
      });
      pre.append(code);
      wrapper.append(pre);
    } else if (this.type === "table") {
      wrapper.innerHTML = cleanMarkdownHtml(marked.parse(this.markdown), { table: true });
      for (const row of wrapper.querySelectorAll("tr")) {
        const cells = [...row.children];
        const tableLines = this.markdown.split("\n");
        const rowText = cells.map((cell) => cell.textContent).join("|");
        const sourceOffset = Math.max(0, tableLines.findIndex((candidate) =>
          candidate.replaceAll("|", "").trim().startsWith(rowText.replaceAll("|", "").trim().slice(0, 12)),
        ));
        row.dataset.sourceLine = String(this.startLine + sourceOffset);
      }
    }

    wrapper.addEventListener("mousedown", (event) => {
      if (event.target.closest("a.wiki-link")) {
        return;
      }
      event.preventDefault();
      const row = event.target.closest("[data-source-line]");
      const lineNumber = row ? Number(row.dataset.sourceLine) : this.startLine;
      const line = view.state.doc.line(Math.min(view.state.doc.lines, Math.max(1, lineNumber + 1)));
      view.dispatch({ selection: { anchor: line.from }, scrollIntoView: true });
      view.focus();
    });
    return wrapper;
  }

  ignoreEvent(event) {
    return event.type !== "mousedown";
  }
}

function clickedLinePosition(line, dom, event) {
  const caret = document.caretRangeFromPoint(event.clientX, event.clientY);
  if (caret && dom.contains(caret.startContainer)) {
    const range = document.createRange();
    range.selectNodeContents(dom);
    const renderedLength = range.toString().length;
    range.setEnd(caret.startContainer, caret.startOffset);
    const renderedOffset = range.toString().length;
    if (renderedLength && renderedOffset === renderedLength) {
      return line.to;
    }
    if (renderedOffset === 0) {
      return line.from;
    }
    if (caret.startContainer.nodeType === Node.TEXT_NODE) {
      const text = caret.startContainer.data;
      const start = line.text.indexOf(text);
      if (start >= 0 && start === line.text.lastIndexOf(text)) {
        return line.from + start + caret.startOffset;
      }
    }
    return line.from + Math.round(renderedOffset / renderedLength * line.length);
  }

  const bounds = dom.getBoundingClientRect();
  const fraction = bounds.width > 0 ? (event.clientX - bounds.left) / bounds.width : 0;
  const offset = Math.max(0, Math.min(line.length, Math.round(fraction * line.length)));
  return line.from + offset;
}

class RenderedLineWidget extends WidgetType {
  constructor(line, options) {
    super();
    this.line = line;
    this.options = options;
  }

  eq(other) {
    return other instanceof RenderedLineWidget
      && other.line.number === this.line.number
      && other.line.text === this.line.text;
  }

  toDOM(view) {
    const dom = renderLine(this.line, this.options, (offset, checked) => {
      if (this.line.number > view.state.doc.lines) {
        return;
      }
      const line = view.state.doc.line(this.line.number);
      if (line.text !== this.line.text) {
        return;
      }
      const from = line.from + offset;
      view.dispatch({
        changes: { from, to: from + 1, insert: checked ? "x" : " " },
        annotations: isolateHistory.of("full"),
        userEvent: "input.task",
      });
    });
    dom.setAttribute("contenteditable", "false");
    dom.addEventListener("mousedown", (event) => {
      if (event.target.closest(".md-task-checkbox")) {
        event.preventDefault();
        return;
      }
      if (event.target.closest("a.wiki-link")) {
        return;
      }
      event.preventDefault();
      const line = view.state.doc.line(this.line.number);
      const anchor = clickedLinePosition(line, dom, event);
      view.dispatch({ selection: { anchor }, scrollIntoView: true });
      view.focus();
    });
    return dom;
  }

  ignoreEvent(event) {
    return event.type !== "mousedown" || Boolean(event.target.closest(".md-task-checkbox"));
  }
}

function buildDecorations(state, options) {
  const lines = documentLines(state);
  const currentLine = state.doc.lineAt(state.selection.main.head).number - 1;
  const { blocks: codeBlocks, unavailableLines } = findCodeBlocks(lines);
  const tableBlocks = findTableBlocks(lines, unavailableLines);
  const structuralBlocks = [...codeBlocks, ...tableBlocks];
  const activeBlock = structuralBlocks.find((block) => currentLine >= block.start && currentLine <= block.end);
  const decorations = [];
  const skippedLines = new Set();

  for (const block of structuralBlocks) {
    for (let index = block.start; index <= block.end; index += 1) {
      skippedLines.add(index);
    }
    if (activeBlock === block) {
      continue;
    }

    const first = lines[block.start];
    const last = lines[block.end];
    const markdownText = block.lines.map((line) => line.text).join("\n");
    const widget = new RenderedBlockWidget({
      type: block.type,
      lines: block.lines,
      language: block.language || "",
      markdown: markdownText,
      startLine: block.start,
      options,
    });
    decorations.push(Decoration.replace({ widget, block: true }).range(first.from, last.to));
  }

  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index];
    if (skippedLines.has(index) || index === currentLine || !line.text.trim()) {
      continue;
    }
    const widget = new RenderedLineWidget(line, options);
    decorations.push(Decoration.replace({ widget, block: true }).range(line.from, line.to));
  }

  decorations.sort((left, right) => left.from - right.from || left.to - right.to);
  return Decoration.set(decorations, true);
}

export function createLivePreview(options) {
  // CodeMirror needs block replacements before it calculates the viewport.
  const previewDecorations = StateField.define({
    create: (state) => buildDecorations(state, options),
    update: (decorations, transaction) => transaction.docChanged || transaction.selection
      ? buildDecorations(transaction.state, options)
      : decorations,
    provide: (field) => EditorView.decorations.from(field),
  });

  return [
    previewDecorations,
    EditorView.theme({
      ".cm-rendered-block": { margin: "0.1rem 0 0.7rem" },
    }),
  ];
}
