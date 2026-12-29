import { ensureSyntaxTree, syntaxTree } from "@codemirror/language";
import { Decoration, WidgetType } from "@codemirror/view";
import { collectListLines, decorateListLines } from "./editable_list.js";
import { isCodeWrappedMath } from "./note_math.js";

const highlightDelimiter = { resolve: "Highlight", mark: "HighlightMark" };

export const editableMarkdownSyntax = {
  defineNodes: ["Highlight", "HighlightMark", "WikiLink", "WikiLinkMark", "NoteMath", "NoteFootnote"],
  parseInline: [
    {
      name: "NoteMath",
      before: "Escape",
      parse(cx, next, pos) {
        if ((next !== 36 || cx.char(pos - 1) === 36) && (next !== 92 || cx.char(pos + 1) !== 40)) {
          return -1;
        }
        const source = cx.slice(pos, cx.end);
        const match = /^(?:\$(?:\\[^\n]|[^$\\\n])+\$(?!\$)|\\\(.+?\\\))/.exec(source);
        return match ? cx.addElement(cx.elt("NoteMath", pos, pos + match[0].length)) : -1;
      },
    },
    {
      name: "NoteFootnote",
      before: "Link",
      parse(cx, next, pos) {
        if (next !== 91 || cx.char(pos + 1) !== 94) {
          return -1;
        }
        const match = /^\[\^[^\]\n]+\](?!:)/.exec(cx.slice(pos, cx.end));
        return match ? cx.addElement(cx.elt("NoteFootnote", pos, pos + match[0].length)) : -1;
      },
    },
    {
      name: "Highlight",
      parse(cx, next, pos) {
        if (next !== 61 || cx.char(pos + 1) !== 61 || cx.char(pos - 1) === 61 || cx.char(pos + 2) === 61) {
          return -1;
        }
        return cx.addDelimiter(highlightDelimiter, pos, pos + 2, true, true);
      },
    },
    {
      name: "WikiLink",
      before: "Link",
      parse(cx, next, pos) {
        if (next !== 91 || cx.char(pos + 1) !== 91) {
          return -1;
        }
        const match = /^\[\[([^\]\n]+)\]\]/.exec(cx.slice(pos, cx.end));
        if (!match) {
          return -1;
        }
        const end = pos + match[0].length;
        const pipe = match[1].indexOf("|");
        const labelOffset = pipe < 0 ? 0 : pipe + 1;
        const label = match[1].slice(labelOffset);
        const visible = label.trim();
        const labelStart = pos + 2 + labelOffset + label.length - label.trimStart().length;
        const marks = [
          cx.elt("WikiLinkMark", pos, labelStart),
          cx.elt("WikiLinkMark", labelStart + visible.length, end),
        ];
        return cx.addElement(cx.elt("WikiLink", pos, end, marks));
      },
    },
  ],
};

const inlineStyles = new Map([
  ["StrongEmphasis", ["EmphasisMark", "md-edit-strong"]],
  ["Emphasis", ["EmphasisMark", "md-edit-emphasis"]],
  ["Strikethrough", ["StrikethroughMark", "md-edit-strike"]],
  ["InlineCode", ["CodeMark", "md-edit-inline-code"]],
  ["Highlight", ["HighlightMark", "md-markdown-highlight"]],
  ["Link", ["LinkMark", "md-edit-link"]],
  ["Autolink", ["LinkMark", "md-edit-link"]],
  ["URL", ["LinkMark", "md-edit-link"]],
  ["WikiLink", ["WikiLinkMark", "md-edit-link"]],
]);

const sourceMarker = Decoration.mark({ class: "md-edit-marker" });
const hiddenMarker = Decoration.replace({});

class QuoteSpace extends WidgetType {
  toDOM() {
    const space = document.createElement("span");
    space.textContent = " ";
    return space;
  }
}

const quoteSpace = Decoration.replace({ widget: new QuoteSpace() });

function addInlineStyle(node, state, from, to, position, hasReference, decorations) {
  const style = inlineStyles.get(node.name);
  if (!style || node.from < from || node.to > to) {
    return;
  }
  if (node.name === "URL" && ["Link", "Image", "Autolink", "LinkReference"].includes(node.parent?.name)) {
    return;
  }

  const [markerName, className] = style;
  const marks = node.getChildren(markerName);
  let contentFrom = marks[0]?.to ?? node.from;
  let contentTo = marks[1]?.from ?? node.to;
  if (node.name === "Link" && !node.getChild("URL") && !node.getChild("LinkTitle")) {
    const reference = node.getChild("LinkLabel");
    const label = (reference && state.sliceDoc(reference.from + 1, reference.to - 1))
      || state.sliceDoc(contentFrom, contentTo);
    if (!hasReference(label) && marks.length < 3) {
      return;
    }
  }
  if (node.name === "InlineCode") {
    const content = state.sliceDoc(contentFrom, contentTo);
    if (/^ .* $/s.test(content) && content.trim()) {
      contentFrom += 1;
      contentTo -= 1;
    }
  }
  if (contentFrom < contentTo) {
    decorations.push(Decoration.mark({ class: className }).range(contentFrom, contentTo));
  }
  const marker = position >= node.from && position <= node.to ? sourceMarker : hiddenMarker;
  if (node.from < contentFrom) {
    decorations.push(marker.range(node.from, contentFrom));
  }
  if (contentTo < node.to && contentFrom <= contentTo) {
    decorations.push(marker.range(contentTo, node.to));
  }
}

export function decorateEditableCode(state, first, last, hasClosingFence, decorations,
  openingFrom = first.from, closingFrom = last.from) {
  const activeLine = state.doc.lineAt(state.selection.main.head).number;
  for (let number = first.number; number <= last.number; number += 1) {
    const line = state.doc.line(number);
    const opening = number === first.number;
    const closing = hasClosingFence && number === last.number;
    const hidden = (opening || closing) && number !== activeLine;
    const classes = ["md-edit-code"];
    if (opening) classes.push("md-edit-code-start");
    if (number === last.number) classes.push("md-edit-code-end");
    if (opening || closing) classes.push("md-edit-code-fence");
    if (hidden) classes.push("md-edit-code-fence-hidden");
    decorations.push(Decoration.line({ class: classes.join(" ") }).range(line.from));

    const fenceFrom = opening ? openingFrom : closing ? closingFrom : line.to;
    if (fenceFrom < line.to) {
      decorations.push((hidden ? hiddenMarker : sourceMarker).range(fenceFrom, line.to));
    }
  }
}

function joinQuoteParagraphLines(doc, paragraphs, hardBreaks, quoteMarkers, position, decorations) {
  const joinedLines = new Set();
  for (const paragraph of paragraphs) {
    const last = doc.lineAt(paragraph.to).number;
    for (let number = doc.lineAt(paragraph.from).number; number < last; number += 1) {
      if (hardBreaks.has(number)) {
        continue;
      }
      const line = doc.line(number);
      const next = doc.line(number + 1);
      const prefixEnd = quoteMarkers.get(next.number)?.at(-1).to ?? next.from;
      const indent = doc.sliceString(prefixEnd, next.to).match(/^[ \t]*/)[0].length;
      const from = line.to - line.text.match(/[ \t]*$/)[0].length;
      const to = prefixEnd + indent;
      if (position > from && position < to) {
        continue;
      }
      // Keep the source break and continuation marker editable behind the rendered space.
      decorations.push(quoteSpace.range(from, to));
      joinedLines.add(next.number);
    }
  }
  return joinedLines;
}

function decorateQuoteMarkers(doc, quoteMarkers, activeLine, listLines, joinedLines, codeLines, decorations) {
  while (joinedLines.has(activeLine)) {
    activeLine -= 1;
  }
  let previousGap = null;
  for (const [number, marks] of quoteMarkers) {
    if (joinedLines.has(number)) {
      continue;
    }
    const line = doc.line(number);
    const start = marks[0].from;
    const end = marks.at(-1).to;
    const tail = doc.sliceString(end, line.to);
    const gap = !tail.trim() && !codeLines.has(number);
    if (gap) {
      const className = number - 1 === previousGap ? "md-edit-quote-gap-empty" : "md-edit-quote-gap";
      decorations.push(Decoration.line({ class: className }).range(line.from));
      previousGap = number;
    }
    if (start > line.from && !listLines.has(number) && /^[ \t]+$/.test(doc.sliceString(line.from, start))) {
      decorations.push(hiddenMarker.range(line.from, start));
    }
    const marker = number === activeLine ? Decoration.mark({
      class: "md-edit-marker md-edit-quote-marker",
      attributes: { style: `--quote-marker-width: ${marks.length}em` },
    }) : hiddenMarker;
    decorations.push(marker.range(start, gap ? line.to : end + (/^[ \t]/.test(tail) ? 1 : 0)));
  }
}

export function decorateEditableMarkdown(state, first, last, { hasReference, taskLabel, inlinePreview }, decorations) {
  const { from } = first;
  const { to } = last;
  const { doc } = state;
  const position = state.selection.main.head;
  const activeLine = doc.lineAt(position).number;
  const quoteDepth = new Map();
  const quoteMarkers = new Map();
  const quoteParagraphs = [];
  const hardBreaks = new Set();
  const codeLines = new Set();
  const listLines = new Map();
  const listNumbers = new Map();
  const tree = ensureSyntaxTree(state, to, 8) ?? syntaxTree(state);
  tree.iterate({
    from,
    to,
    enter({ name, from: start, to: end, node }) {
      const inlineKind = name === "InlineCode" && isCodeWrappedMath(doc.sliceString(start, end)) ? "NoteMath" : name;
      if (["Image", "NoteMath", "NoteFootnote"].includes(inlineKind) && start >= from && end <= to) {
        const widget = inlinePreview(inlineKind, start, end);
        if (widget) {
          decorations.push(Decoration.replace({ widget }).range(start, end));
        }
        return false;
      }
      if (name === "FencedCode" && start >= from && end <= to) {
        const [opening, closing] = node.getChildren("CodeMark");
        if (opening) {
          const firstCodeLine = doc.lineAt(start);
          const lastCodeLine = doc.lineAt(end);
          for (let number = firstCodeLine.number; number <= lastCodeLine.number; number += 1) {
            codeLines.add(number);
          }
          decorateEditableCode(state, firstCodeLine, lastCodeLine, Boolean(closing), decorations, opening.from, closing?.from);
        }
      }
      if (name === "ListItem") {
        collectListLines(node, doc, first.number, last.number, listLines, listNumbers);
      }
      if (name === "Blockquote") {
        const firstLine = doc.lineAt(Math.max(from, start)).number;
        const lastLine = doc.lineAt(Math.min(to, end)).number;
        for (let number = firstLine; number <= lastLine; number += 1) {
          quoteDepth.set(number, (quoteDepth.get(number) ?? 0) + 1);
        }
        return;
      }
      const heading = /^(ATX|Setext)Heading([1-6])$/.exec(name);
      if (heading && start >= from && end <= to) {
        const setext = heading[1] === "Setext";
        const lastLine = doc.lineAt(end);
        const lastTextLine = lastLine.number - (setext ? 1 : 0);
        const headingClass = `md-edit-heading md-edit-heading-${heading[2]}${setext ? " md-edit-setext-heading" : ""}`;
        for (let number = doc.lineAt(start).number; number <= lastTextLine; number += 1) {
          decorations.push(Decoration.line({ class: headingClass }).range(doc.line(number).from));
        }
        if (setext) {
          decorations.push(Decoration.line({ class: "md-setext-underline" }).range(lastLine.from));
        }
      }
      if (start >= from && end <= to) {
        if (name === "Paragraph" && node.parent?.name === "Blockquote") {
          quoteParagraphs.push({ from: start, to: end });
        } else if (name === "HardBreak") {
          hardBreaks.add(doc.lineAt(start).number);
        } else if (name === "QuoteMark") {
          const number = doc.lineAt(start).number;
          const marks = quoteMarkers.get(number) ?? [];
          marks.push({ from: start, to: end });
          quoteMarkers.set(number, marks);
        } else if (name === "HeaderMark") {
          decorations.push(sourceMarker.range(start, end));
        }
      }
      addInlineStyle(node, state, from, to, position, hasReference, decorations);
    },
  });
  decorateListLines(state, listLines, activeLine, taskLabel, decorations);
  const joinedLines = joinQuoteParagraphLines(doc, quoteParagraphs, hardBreaks, quoteMarkers, position, decorations);
  decorateQuoteMarkers(doc, quoteMarkers, activeLine, listLines, joinedLines, codeLines, decorations);
  for (const [number, depth] of quoteDepth) {
    decorations.push(Decoration.line({
      class: "md-edit-quote",
      attributes: { style: `--quote-depth: ${depth}` },
    }).range(doc.line(number).from));
  }
}
