import { marked } from "marked";
import DOMPurify from "dompurify";
import { ensureSyntaxTree, syntaxTree } from "@codemirror/language";
import { StateEffect, StateField } from "@codemirror/state";
import { Decoration, EditorView, keymap, ViewPlugin, WidgetType } from "@codemirror/view";
import { decorateEditableCode, decorateEditableMarkdown } from "./editable_markdown.js";
import { findFrontmatter, FrontmatterWidget } from "./frontmatter.js";
import { createTaskCheckbox, toggleTaskAt } from "./note_task.js";
import { bindSourceEditor, closeSourceEditor, prepareSourceSurface } from "./source_editor.js";
import { bindTableCells } from "./editable_table.js";
import { bindInlineObject, bindRenderedObjects } from "./rendered_source.js";
import { renderMath } from "./note_math.js";
import { renderMermaidImage } from "./note_mermaid.js";

const FENCE_OPEN = /^\s*(`{3,}(?!`)(?=[^`]*$)|~{3,}(?!~))[ \t]*(\S+)?/;
const TABLE_DIVIDER = /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/;
const SETEXT_UNDERLINE = /^\s*(=+|-+)\s*$/;
const MATH_BLOCK_OPEN = /^\s*(\$\$|\\\[)\s*$/;
const MATH_BLOCK_SINGLE = /^\s*(?:\$\$(.+?)\$\$|\\\[(.+?)\\\])\s*$/d;
const BLOCK_HTML_OPEN = /^\s*<(address|article|aside|blockquote|details|div|dl|fieldset|figure|figcaption|footer|form|h[1-6]|header|hr|main|nav|ol|p|pre|section|table|tbody|tfoot|thead|tr|ul)\b[^>]*>/i;
const REFERENCE_DEFINITION = /^\s{0,3}\[([^\]^]+)\]:\s*(?:<([^>\n]+)>|(\S+))(?:\s+(?:\"([^\"]*)\"|'([^']*)'|\(([^)]*)\)))?\s*$/;
const FOOTNOTE_DEFINITION = /^\s{0,3}\[\^([^\]]+)\]:\s*(.*)$/;
const FOOTNOTE_REFERENCE = /\[\^([^\]]+)\]/g;
const ALERT_OPEN = /^\s{0,3}>\s*\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]/i;
const ALERT_MARKER = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]$/i;
const WIKI_LINK = /\[\[([^\]]+)\]\]/g;
const LIST_ITEM = /^((\s*)([-+*]|\d+[.)])\s+)(.*)$/;
const TASK_ITEM = /^\[([ xX])\](?:[ \t]+(.*)|$)/;
const CODE_INDENT = /^(?: {4}|\t)/;
const HORIZONTAL_RULE = /^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/;
const editableBlockTypes = new Set(["setext", "markdown-paragraph", "markdown-quote", "markdown-list"]);
const localSourceBlocks = new Set(["table", "math", "mermaid", "html", "indented-code", "footnote"]);
const previewDragRanges = new WeakMap();
const previewDragRangesByDocument = new WeakMap();
const activePreviewDrags = new WeakSet();
const previewDragChanged = StateEffect.define();
const mermaidPreviews = new WeakMap();

function usesLocalSource(block) {
  return localSourceBlocks.has(block.type) || (block.type === "markdown-quote" && ALERT_OPEN.test(block.lines[0].text));
}

const inlineAllowedTags = [
  "a", "abbr", "b", "blockquote", "br", "cite", "code", "del", "dfn", "em", "i", "img", "kbd", "mark",
  "q", "rp", "rt", "ruby", "s", "samp", "small", "span", "strong", "sub", "sup", "time", "u", "var", "wbr",
];
const inlineAllowedAttributes = ["alt", "class", "cite", "datetime", "href", "src", "style", "title"];
const tableAllowedTags = [...inlineAllowedTags, "p", "table", "thead", "tbody", "tr", "th", "td"];
const blockAllowedTags = [...new Set([
  ...tableAllowedTags,
  "address", "article", "aside", "caption", "col", "colgroup", "dd", "details", "div", "dl", "dt",
  "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6",
  "header", "hr", "input", "kbd", "legend", "li", "main", "mark", "nav", "ol", "pre", "section", "summary", "tfoot", "ul",
])];
const blockAllowedAttributes = [...inlineAllowedAttributes, "align", "checked", "colspan", "disabled", "rowspan", "type"];

marked.setOptions({
  gfm: true,
  breaks: false,
  async: false,
});

function cleanMarkdownHtml(html, { table = false, block = false } = {}) {
  return DOMPurify.sanitize(html, {
    ALLOWED_TAGS: block ? blockAllowedTags : (table ? tableAllowedTags : inlineAllowedTags),
    ALLOWED_ATTR: blockAllowedAttributes,
    ALLOW_DATA_ATTR: false,
    FORBID_TAGS: ["iframe", "script", "style", "svg", "math", "video", "audio"],
  });
}

function normalizeReferenceLabel(label) {
  return label.trim().replace(/\s+/g, " ").toLowerCase();
}

function normalizeFootnoteLabel(label) {
  return label.trim().toLowerCase();
}

function splitHeadingId(source) {
  const match = source.match(/^(.*?)(?:\s+\{#([A-Za-z][\w:.-]*)\})\s*$/);
  return match ? { text: match[1].trimEnd(), id: match[2] } : { text: source, id: "" };
}

function enhanceGitHubAlert(wrapper) {
  const quote = wrapper.querySelector(":scope > blockquote");
  const paragraph = quote?.querySelector(":scope > p");
  if (!paragraph) {
    return;
  }
  const match = paragraph.textContent.match(/^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\](?:\s*|\n)/i);
  if (!match) {
    return;
  }

  const type = match[1].toLowerCase();
  let remaining = match[0].length;
  const walker = document.createTreeWalker(paragraph, NodeFilter.SHOW_TEXT);
  while (remaining > 0 && walker.nextNode()) {
    const node = walker.currentNode;
    const removed = Math.min(remaining, node.nodeValue.length);
    node.nodeValue = node.nodeValue.slice(removed);
    remaining -= removed;
  }
  paragraph.normalize();
  wrapper.classList.add("md-alert", "md-alert-" + type);
  wrapper.setAttribute("role", type === "note" || type === "tip" ? "note" : "alert");
  const title = document.createElement("div");
  title.className = "md-alert-title";
  title.textContent = type[0].toUpperCase() + type.slice(1);
  const body = document.createElement("div");
  body.className = "md-alert-body";
  body.append(...quote.childNodes);
  quote.append(title, body);
  return { title, body };
}

function collectMarkdownMetadata(lines, start) {
  const referenceDefinitions = new Map();
  const footnoteDefinitions = new Map();
  const footnoteContinuationLines = new Set();
  const footnoteBlocks = [];

  for (let index = start; index < lines.length; index += 1) {
    const line = lines[index];
    const footnote = line.text.match(FOOTNOTE_DEFINITION);
    if (footnote) {
      const label = normalizeFootnoteLabel(footnote[1]);
      const isNewDefinition = !footnoteDefinitions.has(label);
      if (isNewDefinition) {
        const index = footnoteDefinitions.size + 1;
        footnoteDefinitions.set(label, {
          index,
          anchorId: "md-footnote-" + index,
          text: footnote[2],
        });
      }
      const definition = footnoteDefinitions.get(label);
      const continuationText = [];
      let continuation = index + 1;
      while (continuation < lines.length && /^(?: {4,}|\t)/.test(lines[continuation].text)) {
        continuationText.push(lines[continuation].text.replace(/^(?: {4}|\t)/, ""));
        footnoteContinuationLines.add(continuation);
        continuation += 1;
      }
      if (isNewDefinition && continuationText.length) {
        definition.text += "\n" + continuationText.join("\n");
      }
      footnoteBlocks.push({ type: "footnote", start: index, end: continuation - 1,
        lines: lines.slice(index, continuation) });
      continue;
    }

    const reference = line.text.match(REFERENCE_DEFINITION);
    if (reference) {
      const label = normalizeReferenceLabel(reference[1]);
      if (!referenceDefinitions.has(label)) {
        referenceDefinitions.set(label, {
          href: reference[2] || reference[3],
          title: reference[4] || reference[5] || reference[6] || "",
        });
      }
    }
  }

  return { referenceDefinitions, footnoteDefinitions, footnoteContinuationLines, footnoteBlocks };
}

function wireExternalAnchor(anchor, options) {
  const href = anchor.getAttribute("href") || "";
  if (!/^(?:https?:|mailto:)/i.test(href)) {
    anchor.removeAttribute("href");
    return;
  }
  anchor.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    options.openExternalUrl(href);
  });
}

function addInlineToken(tokens, type, value) {
  const token = "NEMO" + type.toUpperCase() + tokens.length + "TOKEN";
  tokens.push({ token, type, value });
  return token;
}

function maskInlineSyntax(source, options) {
  const tokens = [];
  let maskedSource = source.replace(WIKI_LINK, (_match, rawTarget) => {
    const parts = rawTarget.split("|");
    const targetName = parts[0].trim();
    const alias = parts.length > 1 ? parts.slice(1).join("|").trim() : targetName;
    return addInlineToken(tokens, "wiki", { target: targetName, alias });
  });

  maskedSource = maskedSource.replace(/!\[([^\]\n]*)\]\[([^\]\n]*)\]/g, (match, alt, rawReference) => {
    const reference = options.referenceDefinitions.get(normalizeReferenceLabel(rawReference || alt));
    return reference ? addInlineToken(tokens, "reference-image", { alt, ...reference }) : match;
  });

  maskedSource = maskedSource.replace(FOOTNOTE_REFERENCE, (_match, rawLabel) => {
    const definition = options.footnoteDefinitions.get(normalizeFootnoteLabel(rawLabel));
    return definition ? addInlineToken(tokens, "footnote", definition) : _match;
  });

  maskedSource = maskedSource.replace(/(^|[^$\\])\$((?:\\[^\n]|[^$\\\n])+)\$(?!\$)/g, (_match, prefix, formula) => (
    prefix + addInlineToken(tokens, "math", formula)
  ));
  maskedSource = maskedSource.replace(/\\\((.+?)\\\)/g, (_match, formula) => (
    addInlineToken(tokens, "math", formula)
  ));

  maskedSource = maskedSource.replace(/(^|[^=])==([^=\n]+)==(?![=])/g, (_match, prefix, text) => (
    prefix + addInlineToken(tokens, "highlight", text)
  ));

  maskedSource = maskedSource.replace(/\[([^\]\n]+)\]\[([^\]\n]*)\]/g, (_match, label, rawReference) => {
    const reference = options.referenceDefinitions.get(normalizeReferenceLabel(rawReference || label));
    return reference ? addInlineToken(tokens, "reference", { label, ...reference }) : _match;
  });
  maskedSource = maskedSource.replace(/\[([^\]\n]+)\](?![\[(])/g, (match, label, offset, whole) => {
    const previous = offset > 0 ? whole[offset - 1] : "";
    if (previous === "!" || previous === "\\") {
      return match;
    }
    const reference = options.referenceDefinitions.get(normalizeReferenceLabel(label));
    return reference ? addInlineToken(tokens, "reference", { label, ...reference }) : match;
  });

  return { maskedSource, tokens };
}

function createInlineTokenElement(entry, options) {
  if (entry.type === "wiki") {
    const link = document.createElement("a");
    link.className = "wiki-link";
    link.href = "#";
    link.textContent = entry.value.alias;
    link.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      options.openWikiLink(entry.value.target);
    });
    return link;
  }

  if (entry.type === "reference") {
    const link = document.createElement("a");
    link.className = "md-reference-link";
    link.href = entry.value.href;
    link.textContent = entry.value.label;
    if (entry.value.title) {
      link.title = entry.value.title;
    }
    wireExternalAnchor(link, options);
    return link;
  }

  if (entry.type === "reference-image") {
    const safeUrl = resolveVaultImage(entry.value.href, options.assetBase);
    if (!safeUrl) {
      const fallback = document.createElement("span");
      fallback.className = "md-image-placeholder";
      fallback.textContent = entry.value.alt || options.imagePlaceholder || "Image";
      return fallback;
    }
    const image = document.createElement("img");
    image.src = safeUrl;
    image.alt = entry.value.alt;
    image.title = entry.value.title;
    image.loading = "lazy";
    image.referrerPolicy = "no-referrer";
    return image;
  }

  if (entry.type === "footnote") {
    const marker = document.createElement("sup");
    marker.className = "md-footnote-ref";
    const link = document.createElement("a");
    link.href = "#" + entry.value.anchorId;
    link.textContent = "[" + entry.value.index + "]";
    marker.append(link);
    return marker;
  }

  if (entry.type === "highlight") {
    const highlight = document.createElement("mark");
    highlight.className = "md-markdown-highlight";
    highlight.textContent = entry.value;
    return highlight;
  }

  const math = document.createElement("span");
  math.className = "md-math-inline";
  renderMath(math, entry.value);
  return math;
}

function replaceInlineTokens(root, tokens, options) {
  if (tokens.length === 0) {
    return;
  }
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const textNodes = [];
  while (walker.nextNode()) {
    const inCode = walker.currentNode.parentElement?.closest("code");
    if (inCode && !tokens.some(({ token, type }) => type === "math" && walker.currentNode.nodeValue.includes(token))) {
      continue;
    }
    if (tokens.some(({ token }) => walker.currentNode.nodeValue.includes(token))) {
      textNodes.push(walker.currentNode);
    }
  }

  for (const textNode of textNodes) {
    const value = textNode.nodeValue;
    const fragment = document.createDocumentFragment();
    let cursor = 0;
    while (cursor < value.length) {
      const next = tokens
        .map((entry) => ({ entry, index: value.indexOf(entry.token, cursor) }))
        .filter(({ index }) => index >= 0)
        .sort((left, right) => left.index - right.index)[0];
      if (!next) {
        fragment.append(document.createTextNode(value.slice(cursor)));
        break;
      }
      if (next.index > cursor) {
        fragment.append(document.createTextNode(value.slice(cursor, next.index)));
      }
      fragment.append(createInlineTokenElement(next.entry, options));
      cursor = next.index + next.entry.token.length;
    }
    textNode.replaceWith(fragment);
  }

  for (const code of root.querySelectorAll("code")) {
    const children = [...code.childNodes];
    if (children.length > 0 && children.every((child) => (
      child.nodeType === Node.ELEMENT_NODE && child.classList.contains("md-math-inline")
    ))) {
      for (const child of children) {
        code.parentNode.insertBefore(child, code);
      }
      code.remove();
    }
  }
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

function protectImages(root, options) {
  for (const image of root.querySelectorAll("img")) {
    const sourceUrl = image.getAttribute("src") || "";
    const safeUrl = resolveVaultImage(sourceUrl, options.assetBase);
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
}

function appendInlineContent(target, source, options) {
  const { maskedSource, tokens } = maskInlineSyntax(source, options);
  const template = document.createElement("template");
  template.innerHTML = cleanMarkdownHtml(marked.parseInline(maskedSource));
  protectImages(template.content, options);

  for (const anchor of template.content.querySelectorAll("a")) {
    wireExternalAnchor(anchor, options);
  }

  replaceInlineTokens(template.content, tokens, options);
  target.append(template.content);
}

function renderLine(line, options, toggleTask) {
  const container = document.createElement("div");
  container.className = "md-rendered-line";

  const footnoteDefinition = line.text.match(FOOTNOTE_DEFINITION);
  if (footnoteDefinition) {
    const definition = options.footnoteDefinitions.get(normalizeFootnoteLabel(footnoteDefinition[1]));
    if (definition) {
      const marker = document.createElement("sup");
      marker.id = definition.anchorId;
      marker.className = "md-footnote-definition";
      marker.textContent = "[" + definition.index + "]";
      const text = document.createElement("span");
      appendInlineContent(text, definition.text, options);
      container.classList.add("md-footnote-definition-line");
      container.append(marker, document.createTextNode(" "), text);
      return container;
    }
  }

  const reference = line.text.match(REFERENCE_DEFINITION);
  if (reference) {
    container.classList.add("md-reference-definition-line");
    const key = document.createElement("span");
    key.className = "md-reference-definition-key";
    key.textContent = reference[1];
    container.append(key, document.createTextNode(" " + (reference[2] || reference[3])));
    return container;
  }

  const heading = line.text.match(/^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$/);
  if (heading) {
    const level = heading[1].length;
    const parsedHeading = splitHeadingId(heading[2]);
    const element = document.createElement(`h${level}`);
    if (parsedHeading.id) {
      element.id = parsedHeading.id;
    }
    appendInlineContent(element, parsedHeading.text, options);
    container.classList.add("md-heading-line");
    container.append(element);
    return container;
  }

  if (HORIZONTAL_RULE.test(line.text)) {
    container.classList.add("md-horizontal-rule-line");
    container.append(document.createElement("hr"));
    return container;
  }

  const quote = line.text.match(/^\s{0,3}((?:>\s*)+)(.*)$/);
  if (quote) {
    const depth = (quote[1].match(/>/g) || []).length;
    const blockquote = document.createElement("blockquote");
    let content = blockquote;
    for (let level = 1; level < depth; level += 1) {
      const nested = document.createElement("blockquote");
      content.append(nested);
      content = nested;
    }
    appendInlineContent(content, quote[2].trimStart(), options);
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
      const checkbox = createTaskCheckbox(task[1] !== " ", text.textContent.trim() || options.taskLabel,
        (checked) => toggleTask(list[1].length + 1, checked));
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

function findCodeBlocks(lines, unavailableLines, start) {
  const blocks = [];

  for (let index = start; index < lines.length; index += 1) {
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

    const language = opening[2] || "";
    const block = {
      type: hasClosingFence && language.toLowerCase() === "mermaid" ? "mermaid" : "code",
      start: index,
      end,
      language,
      hasClosingFence,
      lines: lines.slice(index + 1, hasClosingFence ? end : end + 1),
    };
    blocks.push(block);
    for (let line = index; line <= end; line += 1) {
      unavailableLines.add(line);
    }
    index = end;
  }

  return blocks;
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

function findMathBlocks(lines, unavailableLines) {
  const blocks = [];
  for (let index = 0; index < lines.length; index += 1) {
    if (unavailableLines.has(index)) {
      continue;
    }
    const single = lines[index].text.match(MATH_BLOCK_SINGLE);
    if (single) {
      blocks.push({ type: "math", start: index, end: index, lines: [{
        ...lines[index], text: single[1] ?? single[2],
      }] });
      unavailableLines.add(index);
      continue;
    }
    const opening = lines[index].text.match(MATH_BLOCK_OPEN);
    if (!opening) {
      continue;
    }

    const marker = opening[1];
    const closePattern = marker === "$$" ? /^\s*\$\$\s*$/ : /^\s*\\\]\s*$/;
    let end = index + 1;
    while (end < lines.length && !closePattern.test(lines[end].text)) {
      end += 1;
    }
    const hasClosingDelimiter = end < lines.length;
    if (!hasClosingDelimiter) {
      end = lines.length - 1;
    }

    blocks.push({
      type: "math",
      start: index,
      end,
      lines: lines.slice(index + 1, hasClosingDelimiter ? end : end + 1),
    });
    for (let line = index; line <= end; line += 1) {
      unavailableLines.add(line);
    }
    index = end;
  }
  return blocks;
}

function findHtmlBlocks(lines, unavailableLines) {
  const blocks = [];
  for (let index = 0; index < lines.length; index += 1) {
    if (unavailableLines.has(index)) {
      continue;
    }
    const opening = lines[index].text.match(BLOCK_HTML_OPEN);
    if (!opening) {
      continue;
    }

    const tag = opening[1].toLowerCase();
    const openPattern = new RegExp("<" + tag + "\\b(?![^>]*\\/>)", "gi");
    const closePattern = new RegExp("</" + tag + "\\s*>", "gi");
    let depth = 0;
    let end = index;
    for (; end < lines.length; end += 1) {
      const text = lines[end].text;
      depth += (text.match(openPattern) || []).length;
      depth -= (text.match(closePattern) || []).length;
      if (depth <= 0) {
        break;
      }
    }

    if (depth > 0) {
      end = lines.length - 1;
    }
    blocks.push({ type: "html", start: index, end, lines: lines.slice(index, end + 1) });
    for (let line = index; line <= end; line += 1) {
      unavailableLines.add(line);
    }
    index = end;
  }
  return blocks;
}

function findSetextBlocks(lines, unavailableLines) {
  const blocks = [];
  for (let index = 0; index + 1 < lines.length; index += 1) {
    if (unavailableLines.has(index) || unavailableLines.has(index + 1)) {
      continue;
    }
    if (!lines[index].text.trim() || !SETEXT_UNDERLINE.test(lines[index + 1].text)) {
      continue;
    }
    blocks.push({
      type: "setext",
      level: lines[index + 1].text.trimStart().startsWith("=") ? 1 : 2,
      start: index,
      end: index + 1,
      lines: lines.slice(index, index + 2),
    });
    unavailableLines.add(index);
    unavailableLines.add(index + 1);
    index += 1;
  }
  return blocks;
}

function findMarkdownBlocks(lines, unavailableLines, footnoteContinuationLines) {
  const blocks = [];
  const addBlock = (type, start, end) => {
    blocks.push({ type, start, end, lines: lines.slice(start, end + 1) });
    for (let line = start; line <= end; line += 1) {
      unavailableLines.add(line);
    }
  };
  const isQuote = (line) => /^\s{0,3}>/.test(line);
  const isList = (line) => LIST_ITEM.test(line);
  const isIndented = (line) => CODE_INDENT.test(line);

  for (let index = 0; index < lines.length; index += 1) {
    if (unavailableLines.has(index) || footnoteContinuationLines.has(index)) {
      continue;
    }
    if (isQuote(lines[index].text)) {
      let end = index;
      while (end + 1 < lines.length && !unavailableLines.has(end + 1) && isQuote(lines[end + 1].text)) {
        end += 1;
      }
      addBlock("markdown-quote", index, end);
      index = end;
      continue;
    }
    if (isList(lines[index].text)) {
      let end = index;
      let hasNestedOrContinuation = false;
      while (end + 1 < lines.length && !unavailableLines.has(end + 1)) {
        const next = lines[end + 1].text;
        if (isList(next)) {
          hasNestedOrContinuation ||= Boolean(next.match(LIST_ITEM)?.[2]);
          end += 1;
          continue;
        }
        if (isIndented(next) || !next.trim()) {
          const after = lines[end + 2]?.text || "";
          if (isIndented(next) || isList(after)) {
            hasNestedOrContinuation ||= isIndented(next);
            end += 1;
            continue;
          }
        }
        break;
      }
      if (hasNestedOrContinuation) {
        addBlock("markdown-list", index, end);
        index = end;
        continue;
      }
    }
    if (isIndented(lines[index].text)) {
      let end = index;
      while (end + 1 < lines.length && !unavailableLines.has(end + 1)) {
        if (isIndented(lines[end + 1].text)) {
          end += 1;
        } else if (!lines[end + 1].text.trim() && isIndented(lines[end + 2]?.text || "")) {
          end += 1;
        } else {
          break;
        }
      }
      addBlock("indented-code", index, end);
      index = end;
      continue;
    }
    if (!lines[index].text.trim() || REFERENCE_DEFINITION.test(lines[index].text)
      || FOOTNOTE_DEFINITION.test(lines[index].text)
      || /^\s{0,3}#{1,6}(?:\s|$)/.test(lines[index].text)
      || BLOCK_HTML_OPEN.test(lines[index].text)
      || HORIZONTAL_RULE.test(lines[index].text)) {
      continue;
    }
    let end = index;
    while (end + 1 < lines.length && !unavailableLines.has(end + 1)
      && lines[end + 1].text.trim() && !isQuote(lines[end + 1].text)
      && !isList(lines[end + 1].text) && !isIndented(lines[end + 1].text)
      && !REFERENCE_DEFINITION.test(lines[end + 1].text)
      && !FOOTNOTE_DEFINITION.test(lines[end + 1].text)
      && !/^\s{0,3}#{1,6}(?:\s|$)/.test(lines[end + 1].text)
      && !BLOCK_HTML_OPEN.test(lines[end + 1].text)
      && !HORIZONTAL_RULE.test(lines[end + 1].text)) {
      end += 1;
    }
    if (end > index) {
      addBlock("markdown-paragraph", index, end);
      index = end;
    }
  }
  return blocks;
}

function renderParsedBlock(target, markdown, options) {
  const { maskedSource, tokens } = maskInlineSyntax(markdown, options);
  target.innerHTML = cleanMarkdownHtml(marked.parse(maskedSource), { block: true });
  protectImages(target, options);
  for (const anchor of target.querySelectorAll("a")) {
    wireExternalAnchor(anchor, options);
  }
  replaceInlineTokens(target, tokens, options);
}

function bindBlockSource(view, surface, range, labels, options) {
  prepareSourceSurface(surface);
  bindSourceEditor(view, surface, labels, () => ({ range, options }));
}

function bindMermaidPreview(view, wrapper, options) {
  const preview = prepareSourceSurface(wrapper);
  const state = { range: null, source: null, pending: null };
  const showPreview = () => {
    if (state.pending && !wrapper.querySelector(":scope > .md-source-field")) {
      preview.replaceChildren(state.pending);
      view.requestMeasure();
      state.pending = null;
    }
  };
  bindSourceEditor(view, wrapper, options.sourceLabels, () => ({
    range: state.range, options: { onClose: showPreview },
  }), true, "md-mermaid-source-trigger");
  mermaidPreviews.set(wrapper, (range, source) => {
    state.range = range;
    if (state.source === source) {
      return;
    }
    state.source = source;
    state.pending = null;
    const fallback = document.createElement("pre");
    fallback.textContent = source;
    state.fallback = fallback;
    if (!preview.firstChild || !source.trim()) {
      state.pending = fallback;
      showPreview();
    }
    if (source.trim()) {
      renderMermaidImage(source, preview, options.mermaidLabel).then((diagram) => {
        if (diagram && state.fallback === fallback && wrapper.isConnected) {
          state.pending = diagram;
          preview.removeAttribute("title");
          showPreview();
        }
      }).catch(() => {
        if (state.fallback === fallback && wrapper.isConnected) {
          state.pending = fallback;
          preview.title = options.mermaidErrorLabel;
          showPreview();
        }
      });
    }
  });
}

function bindAlertSource(view, alert, first, last, labels) {
  const header = first.text.match(ALERT_OPEN)[0];
  const markerStart = first.from + header.indexOf("[");
  const markerEnd = first.from + header.length;
  bindBlockSource(view, alert.title, { from: markerStart, to: markerEnd }, labels, {
    singleLine: true, validate: (value) => ALERT_MARKER.test(value),
  });
  if (first.number !== last.number || markerEnd < last.to) {
    const hasInlineBody = first.text.slice(header.length).trim();
    const bodyFrom = hasInlineBody ? markerEnd : Math.min(first.to + 1, last.to);
    bindBlockSource(view, alert.body, { from: bodyFrom, to: last.to }, labels);
  }
}

function bindIndentedCode(view, code, lines, range, labels) {
  const prefixes = lines.map(({ text }) => text.match(CODE_INDENT)?.[0] ?? "");
  const contents = lines.map(({ text }, index) => text.slice(prefixes[index].length));
  code.replaceChildren(...contents.map((text) => {
    const row = document.createElement("span");
    row.className = "md-code-line";
    if (text) {
      row.textContent = text;
    } else {
      row.append(document.createElement("br"));
    }
    return row;
  }));
  bindBlockSource(view, code, range, labels, {
    value: contents.join("\n"),
    encode(value) {
      return value.split("\n").map((text, index) => {
        const prefix = prefixes[index] || (text ? prefixes[0] : "");
        return prefix + text;
      }).join("\n");
    },
  });
}

class RenderedBlockWidget extends WidgetType {
  constructor({ type, lines, language, level, markdown, startLine, endLine, options }) {
    super();
    this.type = type;
    this.lines = lines;
    this.language = language;
    this.level = level;
    this.markdown = markdown;
    this.startLine = startLine;
    this.endLine = endLine;
    this.options = options;
  }

  eq(other) {
    return other instanceof RenderedBlockWidget
      && other.type === this.type
      && other.markdown === this.markdown
      && other.language === this.language
      && other.level === this.level
      && other.lines[0]?.from === this.lines[0]?.from
      && other.options.metadataKey === this.options.metadataKey
      && other.startLine === this.startLine
      && other.endLine === this.endLine;
  }

  updateDOM(wrapper, view, previous) {
    if (this.type !== "mermaid" || previous.type !== "mermaid" || this.startLine !== previous.startLine) {
      return false;
    }
    this.updateMermaidPreview(wrapper, view);
    return true;
  }

  updateMermaidPreview(wrapper, view) {
    wrapper.dataset.sourceEnd = String(this.endLine);
    mermaidPreviews.get(wrapper)({
      from: view.state.doc.line(this.startLine + 1).from,
      to: view.state.doc.line(this.endLine + 1).to,
    }, this.lines.map(({ text }) => text).join("\n"));
  }

  toDOM(view) {
    const wrapper = document.createElement("div");
    wrapper.className = `md-rendered-block md-rendered-${this.type}`;
    wrapper.setAttribute("contenteditable", "false");
    wrapper.dataset.sourceStart = String(this.startLine);
    wrapper.dataset.sourceEnd = String(this.endLine);
    const first = view.state.doc.line(this.startLine + 1);
    const last = view.state.doc.line(this.endLine + 1);
    const range = { from: first.from, to: last.to };
    const labels = this.options.sourceLabels;

    if (this.type === "mermaid") {
      bindMermaidPreview(view, wrapper, this.options);
      this.updateMermaidPreview(wrapper, view);
    } else if (this.type === "code") {
      const pre = document.createElement("pre");
      const code = document.createElement("code");
      if (/^[\w.+-]+$/.test(this.language)) {
        code.className = `language-${this.language}`;
      }
      this.lines.forEach((line, index) => {
        const span = document.createElement("span");
        span.className = "md-code-line";
        span.dataset.sourceLine = String(this.startLine + index + 1);
        if (line.text) {
          span.textContent = line.text;
        } else {
          span.append(document.createElement("br"));
        }
        code.append(span);
        if (index < this.lines.length - 1) {
          code.append(document.createTextNode("\n"));
        }
      });
      pre.append(code);
      wrapper.append(pre);
    } else if (this.type === "table") {
      wrapper.innerHTML = cleanMarkdownHtml(marked.parse(this.markdown), { table: true });
      protectImages(wrapper, this.options);
      for (const anchor of wrapper.querySelectorAll("a")) {
        wireExternalAnchor(anchor, this.options);
      }
      [...wrapper.querySelectorAll("tr")].forEach((row, index) => {
        // Table rows in the DOM omit the delimiter line after the header.
        row.dataset.sourceLine = String(this.startLine + index + (index > 0 ? 1 : 0));
      });
      bindTableCells(wrapper, view, range.from, range.to, labels.cell);
    } else if (this.type === "setext") {
      const heading = document.createElement("h" + this.level);
      const parsedHeading = splitHeadingId(this.lines[0].text.trim());
      if (parsedHeading.id) {
        heading.id = parsedHeading.id;
      }
      appendInlineContent(heading, parsedHeading.text, this.options);
      heading.dataset.sourceLine = String(this.startLine);
      const underline = document.createElement("div");
      underline.className = "md-setext-underline";
      underline.dataset.sourceLine = String(this.endLine);
      underline.setAttribute("aria-hidden", "true");
      wrapper.classList.add("md-rendered-setext");
      wrapper.append(heading, underline);
    } else if (this.type === "math") {
      const formula = document.createElement("div");
      formula.className = "md-math-block";
      renderMath(formula, this.lines.map((line) => line.text).join("\n").trim(), true);
      wrapper.append(formula);
      const single = first.text.match(MATH_BLOCK_SINGLE);
      const span = single?.indices[1] ?? single?.indices[2];
      const formulaRange = span ? { from: first.from + span[0], to: first.from + span[1] }
        : this.lines.length ? { from: this.lines[0].from, to: this.lines.at(-1).to } : range;
      bindBlockSource(view, formula, formulaRange, labels, { singleLine: Boolean(span) });
    } else if (this.type === "html") {
      wrapper.innerHTML = cleanMarkdownHtml(marked.parse(this.markdown), { block: true });
      protectImages(wrapper, this.options);
      for (const anchor of wrapper.querySelectorAll("a")) {
        wireExternalAnchor(anchor, this.options);
      }
      bindBlockSource(view, wrapper, range, labels);
    } else if (this.type === "footnote") {
      const definition = renderLine(this.lines[0], this.options);
      definition.classList.remove("md-rendered-line");
      wrapper.append(definition);
      bindBlockSource(view, definition, range, labels);
    } else if (this.type.startsWith("markdown-") || this.type === "indented-code") {
      const kind = this.type === "indented-code" ? "indented-code" : this.type.slice("markdown-".length);
      wrapper.classList.add("md-rendered-" + kind);
      renderParsedBlock(wrapper, this.markdown, this.options);
      if (kind === "quote") {
        const alert = enhanceGitHubAlert(wrapper);
        if (alert && ALERT_OPEN.test(first.text)) {
          bindAlertSource(view, alert, first, last, labels);
        }
      }
      if (kind === "indented-code") {
        const code = wrapper.querySelector("pre code");
        if (code) {
          bindIndentedCode(view, code, this.lines, range, labels);
        }
      }
      const taskLines = this.lines
        .map((line, index) => ({ line, index, list: line.text.match(LIST_ITEM) }))
        .filter(({ list }) => list && TASK_ITEM.test(list[4]));
      const sourceListItems = this.lines
        .map((line, index) => ({ line, index }))
        .filter(({ line }) => LIST_ITEM.test(line.text));
      [...wrapper.querySelectorAll("li")].forEach((item, index) => {
        if (sourceListItems[index]) {
          item.dataset.sourceLine = String(this.startLine + sourceListItems[index].index);
        }
      });
      [...wrapper.querySelectorAll('input[type="checkbox"]')].forEach((input, index) => {
        const task = taskLines[index];
        if (!task) {
          input.remove();
          return;
        }
        const checked = TASK_ITEM.exec(task.list[4])[1] !== " ";
        const label = task.list[4].replace(TASK_ITEM, "$2").trim() || this.options.taskLabel;
        const checkbox = createTaskCheckbox(checked, label, (nextChecked) => {
          const lineNumber = this.startLine + task.index + 1;
          if (lineNumber > view.state.doc.lines || view.state.doc.line(lineNumber).text !== task.line.text) {
            return;
          }
          const line = view.state.doc.line(lineNumber);
          const offset = task.list[1].length + 1;
          toggleTaskAt(view, line.from + offset, nextChecked);
        });
        input.replaceWith(checkbox);
      });
    }

    const alert = wrapper.classList.contains("md-alert");
    const hasLocalSource = localSourceBlocks.has(this.type) || alert;
    if (this.type !== "footnote" && this.type !== "html") {
      bindRenderedObjects(wrapper, view, range.from, range.to, labels);
    }
    wrapper.addEventListener("mousedown", (event) => {
      if (event.button !== 0) {
        return;
      }
      if (event.target.closest(".md-task-checkbox")) {
        return;
      }
      if (event.target.closest("a, .md-source-surface")) {
        return;
      }
      event.stopPropagation();
      beginPreviewDrag(view, event);
      if (hasLocalSource) {
        return;
      }
      activateOnMouseRelease(view, wrapper, event, (releaseEvent) => {
        if (this.type === "markdown-quote") {
          const position = clickedQuotePosition(view.state.doc, this.lines, wrapper, releaseEvent);
          if (position != null) {
            return position;
          }
          if (this.lines.length === 1) {
            return clickedLinePosition(view.state.doc.line(this.startLine + 1), wrapper, releaseEvent);
          }
        }
        const row = releaseEvent.target.closest("[data-source-line]");
        if (this.type === "setext" && row?.matches("h1, h2")) {
          return clickedLinePosition(view.state.doc.line(this.startLine + 1), row, releaseEvent);
        }
        if (this.type === "code") {
          const pre = wrapper.firstElementChild;
          const style = getComputedStyle(pre);
          const contentTop = pre.getBoundingClientRect().top
            + parseFloat(style.borderTopWidth) + parseFloat(style.paddingTop);
          const visualLine = Math.floor((releaseEvent.clientY - contentTop) / parseFloat(style.lineHeight));
          const lineIndex = row ? Number(row.dataset.sourceLine) : Math.max(
            this.startLine, Math.min(this.endLine, this.startLine + 1 + visualLine),
          );
          const line = view.state.doc.line(lineIndex + 1);
          const codeRow = row ?? pre.querySelector(`[data-source-line="${lineIndex}"]`);
          return codeRow ? clickedLinePosition(line, codeRow, releaseEvent) : line.from;
        }
        const bounds = wrapper.getBoundingClientRect();
        const visualLine = Math.max(0, Math.min(
          this.lines.length - 1,
          Math.floor((releaseEvent.clientY - bounds.top) / Math.max(1, bounds.height) * this.lines.length),
        ));
        const lineNumber = row ? Number(row.dataset.sourceLine) : this.startLine + visualLine;
        return view.state.doc.line(Math.min(view.state.doc.lines, Math.max(1, lineNumber + 1))).from;
      });
    });
    return wrapper;
  }

  ignoreEvent(event) {
    return true;
  }
}

function clickedQuotePosition(doc, lines, dom, event) {
  const caret = document.caretRangeFromPoint(event.clientX, event.clientY);
  const node = caret?.startContainer;
  if (node?.nodeType !== Node.TEXT_NODE || !dom.contains(node)) {
    return null;
  }
  const start = caret.startOffset > 0 ? node.data.lastIndexOf("\n", caret.startOffset - 1) + 1 : 0;
  const end = node.data.indexOf("\n", caret.startOffset);
  const text = node.data.slice(start, end < 0 ? undefined : end);
  if (!text.trim()) {
    return null;
  }
  const matches = lines.filter((line) => line.text.includes(text));
  if (matches.length === 1) {
    const line = matches[0];
    const offset = line.text.indexOf(text);
    if (offset === line.text.lastIndexOf(text)) {
      return doc.line(line.number).from + offset + caret.startOffset - start;
    }
  }
  return null;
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

function activateOnMouseRelease(view, dom, pressEvent, resolvePosition) {
  window.addEventListener("mouseup", (event) => {
    if (event.button !== 0) {
      return;
    }
    const moved = previewDragRanges.get(view)?.dragged
      || Math.hypot(event.clientX - pressEvent.clientX, event.clientY - pressEvent.clientY) > 4;
    if (moved || !dom.contains(event.target)) {
      return;
    }
    const selection = window.getSelection();
    const selectedInPreview = selection && !selection.isCollapsed && selection.rangeCount > 0
      && (dom.contains(selection.anchorNode) || dom.contains(selection.focusNode));
    if (selectedInPreview) {
      return;
    }
    const position = resolvePosition(event);
    if (position == null) {
      return;
    }
    previewDragRanges.delete(view);
    previewDragRangesByDocument.delete(view.state.doc);
    view.dispatch({ selection: { anchor: position } });
    view.contentDOM.focus({ preventScroll: true });
  }, { once: true });
}

function previewSourceLine(target, clientX, clientY, view) {
  const sourceElement = target?.closest?.("[data-source-line]");
  if (sourceElement) {
    const sourceLine = Number(sourceElement.dataset.sourceLine);
    if (Number.isFinite(sourceLine)) {
      return sourceLine;
    }
  }
  const block = target?.closest?.(".md-rendered-block[data-source-start]");
  if (block) {
    const start = Number(block.dataset.sourceStart);
    const end = Number(block.dataset.sourceEnd);
    const bounds = block.getBoundingClientRect();
    const fraction = bounds.height > 0 ? Math.max(0, Math.min(0.999, (clientY - bounds.top) / bounds.height)) : 0;
    return start + Math.floor(fraction * (end - start + 1));
  }
  const position = view.posAtCoords({ x: clientX, y: clientY });
  return position == null ? null : view.state.doc.lineAt(position).number - 1;
}

function previewCaret(view, event) {
  const caret = view.dom.ownerDocument.caretRangeFromPoint(event.clientX, event.clientY);
  if (caret && view.contentDOM.contains(caret.startContainer)) {
    return { node: caret.startContainer, offset: caret.startOffset };
  }
  const position = view.posAtCoords({ x: event.clientX, y: event.clientY }, false);
  return position == null ? null : view.domAtPos(position);
}

function beginPreviewDrag(view, pressEvent) {
  if (pressEvent.button !== 0) {
    return;
  }
  const startLine = previewSourceLine(pressEvent.target, pressEvent.clientX, pressEvent.clientY, view);
  if (startLine == null) {
    return;
  }
  const doc = view.state.doc;
  const anchor = previewCaret(view, pressEvent);
  const selection = view.dom.ownerDocument.getSelection();
  if (anchor && pressEvent.detail <= 1) {
    // Native dragging can stop at the boundary of a non-editable preview widget.
    pressEvent.preventDefault();
    selection.removeAllRanges();
  }
  const gesture = { dragged: false };
  previewDragRanges.set(view, gesture);
  previewDragRangesByDocument.set(doc, { start: startLine, end: startLine });
  activePreviewDrags.add(doc);
  view.dispatch({ effects: previewDragChanged.of(null) });

  const update = (event) => {
    if (Math.hypot(event.clientX - pressEvent.clientX, event.clientY - pressEvent.clientY) > 4) {
      gesture.dragged = true;
    }
    if (gesture.dragged && anchor && view.contentDOM.contains(anchor.node)) {
      const head = previewCaret(view, event);
      if (head && view.contentDOM.contains(head.node)) {
        event.preventDefault();
        selection.setBaseAndExtent(anchor.node, anchor.offset, head.node, head.offset);
      }
    }
    const target = document.elementFromPoint(event.clientX, event.clientY);
    const endLine = previewSourceLine(target, event.clientX, event.clientY, view);
    if (endLine == null) {
      return;
    }
    const nextRange = {
      start: Math.min(startLine, endLine),
      end: Math.max(startLine, endLine),
    };
    const previousRange = previewDragRangesByDocument.get(doc);
    if (!previousRange || previousRange.start !== nextRange.start || previousRange.end !== nextRange.end) {
      previewDragRangesByDocument.set(doc, nextRange);
      view.dispatch({ effects: previewDragChanged.of(null) });
    }
  };
  const finish = (event) => {
    if (event.button !== 0) {
      return;
    }
    update(event);
    window.removeEventListener("mousemove", update, true);
    window.removeEventListener("mouseup", finish, true);
    activePreviewDrags.delete(doc);
    view.dispatch({ effects: previewDragChanged.of(null) });
  };
  window.addEventListener("mousemove", update, true);
  window.addEventListener("mouseup", finish, true);
}

function copyPreviewSelection(event, view) {
  if (event.target.closest("input, textarea")) {
    return;
  }
  const selection = window.getSelection();
  if (!event.clipboardData || !selection || selection.isCollapsed || selection.rangeCount === 0) {
    return;
  }
  const startElement = selection.anchorNode?.nodeType === Node.ELEMENT_NODE
    ? selection.anchorNode : selection.anchorNode?.parentElement;
  const endElement = selection.focusNode?.nodeType === Node.ELEMENT_NODE
    ? selection.focusNode : selection.focusNode?.parentElement;
  const startWidget = startElement?.closest(".md-rendered-line");
  const endWidget = endElement?.closest(".md-rendered-line");
  const startLine = startWidget?.dataset.sourceLine;
  const endLine = endWidget?.dataset.sourceLine;
  if (startLine == null || endLine == null) {
    return;
  }

  const first = Math.min(Number(startLine), Number(endLine)) + 1;
  const last = Math.max(Number(startLine), Number(endLine)) + 1;
  const source = [];
  for (let lineNumber = first; lineNumber <= last; lineNumber += 1) {
    source.push(view.state.doc.line(lineNumber).text);
  }
  let copied = source.join("\n");
  if (first === last) {
    const display = startWidget.textContent;
    const selected = selection.toString();
    if (selected !== display) {
      const headingPrefix = source[0].match(/^(\s{0,3}#{1,6}\s+)/)?.[1] || "";
      copied = headingPrefix && display.startsWith(selected) && selected.length > 0
        ? headingPrefix + selected
        : selected;
    }
  }
  event.clipboardData.setData("text/plain", copied);
  event.preventDefault();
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
      && other.line.from === this.line.from
      && other.line.text === this.line.text
      && other.options.metadataKey === this.options.metadataKey;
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
      toggleTaskAt(view, line.from + offset, checked);
    });
    dom.setAttribute("contenteditable", "false");
    dom.dataset.sourceLine = String(this.line.number - 1);
    const reference = dom.classList.contains("md-reference-definition-line");
    const { sourceLabels } = this.options;
    if (reference) {
      bindBlockSource(view, dom, this.line, sourceLabels, {
        singleLine: true, validate: (value) => REFERENCE_DEFINITION.test(value),
      });
    } else {
      bindRenderedObjects(dom, view, this.line.from, this.line.to, sourceLabels);
    }
    dom.addEventListener("copy", (event) => copyPreviewSelection(event, view));
    dom.addEventListener("mousedown", (event) => {
      if (event.target.closest(".md-task-checkbox")) {
        event.preventDefault();
        return;
      }
      if (event.button !== 0) {
        return;
      }
      if (event.target.closest("a, .md-source-surface")) {
        return;
      }
      event.stopPropagation();
      beginPreviewDrag(view, event);
      activateOnMouseRelease(view, dom, event, (releaseEvent) => {
        const line = view.state.doc.line(this.line.number);
        return clickedLinePosition(line, dom, releaseEvent);
      });
    });
    return dom;
  }

  ignoreEvent() {
    return true;
  }
}

class InlineSourceWidget extends WidgetType {
  constructor(name, source, from, to, options) {
    super();
    this.name = name;
    this.source = source;
    this.from = from;
    this.to = to;
    this.options = options;
  }

  eq(other) {
    return this.from === other.from && this.source === other.source
      && this.options.metadataKey === other.options.metadataKey;
  }

  toDOM(view) {
    const root = document.createElement("span");
    root.className = "md-edit-inline-preview";
    appendInlineContent(root, this.source, this.options);
    const target = root.querySelector("img, .md-image-placeholder, .md-math-inline, .md-footnote-ref");
    if (target) {
      bindInlineObject(target, view, this, this.options.sourceLabels, this.name === "NoteFootnote");
      return root;
    }
    return bindInlineObject(root, view, this, this.options.sourceLabels);
  }
}

function buildDecorations(state, options, rawProperties) {
  const lines = documentLines(state);
  const currentLine = state.doc.lineAt(state.selection.main.head).number - 1;
  const dragRange = previewDragRangesByDocument.get(state.doc);
  const draggingAcrossActiveLine = activePreviewDrags.has(state.doc)
    || (dragRange && currentLine >= dragRange.start && currentLine <= dragRange.end);
  const frontmatter = findFrontmatter(lines);
  const showRawProperties = Boolean(rawProperties && frontmatter && currentLine <= frontmatter.end);
  const bodyStart = frontmatter ? frontmatter.end + 1 : 0;
  const metadata = collectMarkdownMetadata(lines, bodyStart);
  const metadataKey = JSON.stringify([[...metadata.referenceDefinitions], [...metadata.footnoteDefinitions]]);
  const renderOptions = { ...options, ...metadata, metadataKey };
  const unavailableLines = new Set();
  for (let index = 0; index < bodyStart; index += 1) {
    unavailableLines.add(index);
  }
  const codeBlocks = findCodeBlocks(lines, unavailableLines, bodyStart);
  const mathBlocks = findMathBlocks(lines, unavailableLines);
  const tableBlocks = findTableBlocks(lines, unavailableLines);
  const htmlBlocks = findHtmlBlocks(lines, unavailableLines);
  const setextBlocks = findSetextBlocks(lines, unavailableLines);
  const footnoteBlocks = metadata.footnoteBlocks.filter((block) => (
    block.lines.every((line) => !unavailableLines.has(line.number - 1))
  ));
  for (const block of footnoteBlocks) {
    unavailableLines.add(block.start);
  }
  for (const line of metadata.footnoteContinuationLines) {
    unavailableLines.add(line);
  }
  const markdownBlocks = findMarkdownBlocks(lines, unavailableLines, metadata.footnoteContinuationLines);
  const structuralBlocks = [
    ...(frontmatter ? [frontmatter] : []),
    ...codeBlocks, ...mathBlocks, ...tableBlocks, ...htmlBlocks, ...setextBlocks, ...footnoteBlocks, ...markdownBlocks,
  ];
  const activeBlock = draggingAcrossActiveLine
    ? null
    : structuralBlocks.find((block) => currentLine >= block.start && currentLine <= block.end
      && !usesLocalSource(block));
  const decorations = [];
  const sourceRanges = [];
  const skippedLines = new Set();

  for (const block of structuralBlocks) {
    for (let index = block.start; index <= block.end; index += 1) {
      skippedLines.add(index);
    }
    if (block === frontmatter) {
      if (!showRawProperties) {
        const widget = new FrontmatterWidget(frontmatter, options);
        decorations.push(Decoration.replace({ widget, block: true }).range(lines[0].from, lines[block.end].to));
      }
      continue;
    }
    if (activeBlock === block) {
      continue;
    }

    const first = lines[block.start];
    const last = lines[block.end];
    const markdownText = block.type === "math" || block.type === "mermaid" ? state.sliceDoc(first.from, last.to)
      : block.lines.map((line) => line.text).join("\n");
    const widget = new RenderedBlockWidget({
      type: block.type,
      lines: block.lines,
      language: block.language || "",
      level: block.level || 0,
      markdown: markdownText,
      startLine: block.start,
      endLine: block.end,
      options: renderOptions,
    });
    const replacement = Decoration.replace({ widget, block: true }).range(first.from, last.to);
    decorations.push(replacement);
    if (usesLocalSource(block)) {
      sourceRanges.push(replacement);
    }
  }

  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index];
    if (skippedLines.has(index) || metadata.footnoteContinuationLines.has(index) || !line.text.trim()
      || (index === currentLine && !draggingAcrossActiveLine && !REFERENCE_DEFINITION.test(line.text))) {
      continue;
    }
    const widget = new RenderedLineWidget(line, renderOptions);
    const replacement = Decoration.replace({ widget, block: true }).range(line.from, line.to);
    decorations.push(replacement);
    if (REFERENCE_DEFINITION.test(line.text)) {
      sourceRanges.push(replacement);
    }
  }

  if (activeBlock?.type === "code") {
    decorateEditableCode(state, lines[activeBlock.start], lines[activeBlock.end], activeBlock.hasClosingFence, decorations);
  } else if (!draggingAcrossActiveLine && (editableBlockTypes.has(activeBlock?.type)
    || (!skippedLines.has(currentLine) && !REFERENCE_DEFINITION.test(lines[currentLine].text)))) {
    if (!activeBlock && HORIZONTAL_RULE.test(lines[currentLine].text)) {
      decorations.push(Decoration.line({ class: "md-edit-horizontal-rule" }).range(lines[currentLine].from));
    }
    decorateEditableMarkdown(
      state,
      lines[activeBlock?.start ?? currentLine],
      lines[activeBlock?.end ?? currentLine],
      {
        hasReference: (label) => metadata.referenceDefinitions.has(normalizeReferenceLabel(label)),
        taskLabel: options.taskLabel,
        inlinePreview: (name, from, to) => {
          const source = state.sliceDoc(from, to);
          if (source.includes("\n") || (name === "NoteFootnote"
            && !metadata.footnoteDefinitions.has(normalizeFootnoteLabel(source.slice(2, -1))))) {
            return null;
          }
          sourceRanges.push(Decoration.replace({}).range(from, to));
          return new InlineSourceWidget(name, source, from, to, renderOptions);
        },
      },
      decorations,
    );
  }
  return {
    rawProperties: showRawProperties,
    decorations: Decoration.set(decorations, true),
    sourceRanges: Decoration.set(sourceRanges, true),
  };
}

export function createLivePreview(options) {
  const propertiesSource = StateEffect.define();
  const previewOptions = {
    ...options,
    openPropertiesSource(view, from) {
      view.dispatch({ effects: propertiesSource.of(true), selection: { anchor: from }, scrollIntoView: true });
      view.focus();
    },
  };
  // CodeMirror needs block replacements before it calculates the viewport.
  const previewDecorations = StateField.define({
    create: (state) => buildDecorations(state, previewOptions, false),
    update: (preview, transaction) => {
      const source = transaction.effects.find((effect) => effect.is(propertiesSource));
      const dragChanged = transaction.effects.some((effect) => effect.is(previewDragChanged));
      if (!transaction.docChanged && !transaction.selection && !source && !dragChanged
        && syntaxTree(transaction.startState) === syntaxTree(transaction.state)) {
        return preview;
      }
      return buildDecorations(transaction.state, previewOptions, source?.value ?? preview.rawProperties);
    },
    provide: (field) => EditorView.decorations.from(field, (preview) => preview.decorations),
  });

  return [
    previewDecorations,
    EditorView.atomicRanges.of((view) => view.state.field(previewDecorations).sourceRanges),
    ViewPlugin.define((view) => {
      const window = view.dom.ownerDocument.defaultView;
      let press = null;
      let interactionVersion = 0;
      let wheelVersion = 0;
      const trackMovement = (event) => {
        if (press && Math.hypot(event.clientX - press.x, event.clientY - press.y) > 4) {
          press.moved = true;
        }
      };
      const rememberScroll = (event) => {
        interactionVersion += 1;
        if (event.button !== 0 || event.target.closest?.("input, textarea, button")) {
          press = null;
          return;
        }
        const positions = [];
        for (let element = event.target; element instanceof window.Element; element = element.parentElement) {
          if (element.scrollHeight > element.clientHeight || element.scrollWidth > element.clientWidth) {
            positions.push([element, element.scrollTop, element.scrollLeft]);
          }
        }
        press = {
          x: event.clientX,
          y: event.clientY,
          positions,
          moved: false,
          wheelVersion,
          interactionVersion,
        };
      };
      const rememberWheel = () => {
        wheelVersion += 1;
        if (press) {
          press.moved = true;
        }
      };
      const restoreClickScroll = (event) => {
        if (!press || event.button !== 0) {
          return;
        }
        const current = press;
        press = null;
        if (current.moved || current.wheelVersion !== wheelVersion
          || Math.hypot(event.clientX - current.x, event.clientY - current.y) > 4) {
          return;
        }
        window.requestAnimationFrame(() => window.requestAnimationFrame(() => {
          if (interactionVersion !== current.interactionVersion || wheelVersion !== current.wheelVersion) {
            return;
          }
          for (const [element, top, left] of current.positions) {
            if (element.isConnected) {
              element.scrollTop = top;
              element.scrollLeft = left;
            }
          }
        }));
      };
      view.dom.addEventListener("mousedown", rememberScroll, true);
      window.addEventListener("mousemove", trackMovement, true);
      window.addEventListener("wheel", rememberWheel, true);
      window.addEventListener("mouseup", restoreClickScroll, true);
      return {
        destroy() {
          closeSourceEditor(view);
          view.dom.removeEventListener("mousedown", rememberScroll, true);
          window.removeEventListener("mousemove", trackMovement, true);
          window.removeEventListener("wheel", rememberWheel, true);
          window.removeEventListener("mouseup", restoreClickScroll, true);
        },
      };
    }),
    keymap.of([{
      key: "Escape",
      run(view) {
        if (!view.state.field(previewDecorations).rawProperties) {
          return false;
        }
        view.dispatch({ effects: propertiesSource.of(false) });
        return true;
      },
    }]),
    EditorView.theme({
      ".cm-rendered-block": { margin: "0.1rem 0 0.7rem" },
    }),
  ];
}
