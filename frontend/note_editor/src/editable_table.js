import { isolateHistory } from "@codemirror/commands";
import { ensureSyntaxTree, syntaxTree } from "@codemirror/language";

const activeCells = new WeakMap();
const interactiveContent = "a, button, textarea, .md-editable-object";

export function commitTableCell(view) {
  activeCells.get(view)?.finish(true);
}

function tableCellSpans(state, row) {
  const delimiters = row.getChildren("TableDelimiter");
  const trimmed = (from, to) => state.sliceDoc(from, to).trim();
  const leading = delimiters.length && !trimmed(row.from, delimiters[0].from) ? delimiters.shift() : null;
  const trailing = delimiters.length && !trimmed(delimiters.at(-1).to, row.to) ? delimiters.pop() : null;
  const left = [leading?.to ?? row.from, ...delimiters.map((part) => part.to)];
  const right = [...delimiters.map((part) => part.from), trailing?.from ?? row.to];
  const ranges = left.map((start, index) => {
    const source = state.sliceDoc(start, right[index]);
    const match = /\S(?:[^]*\S)?/.exec(source);
    const from = start + (match?.index ?? source.length);
    return { from, to: from + (match?.[0].length ?? 0), empty: !match };
  });
  return { ranges, leading, trailing };
}

function tableCellInsert(doc, range, spans, index, value) {
  const text = value.replace(/[\r\n]+/g, " ").trim()
    .replace(/(\\*)\|/g, (_match, slashes) => slashes + (slashes.length % 2 ? "|" : "\\|"));
  const missing = index - spans.ranges.length;
  if (missing >= 0) {
    return text ? (spans.trailing ? "" : " |") + " |".repeat(missing) + " " + text + " |" : "";
  }
  if (!text) {
    // Keep an empty edge cell distinct from an optional outer pipe.
    const needsLeadingPipe = index === 0 && !spans.leading;
    const needsTrailingPipe = index === spans.ranges.length - 1 && !spans.trailing;
    return (needsLeadingPipe ? "| " : "") + (needsTrailingPipe ? " |" : "");
  }
  const before = doc.sliceString(Math.max(0, range.from - 1), range.from);
  const after = doc.sliceString(range.to, Math.min(doc.length, range.to + 1));
  const endsWithEscapingBackslash = /(?:^|[^\\])(?:\\\\)*\\$/.test(text);
  return (range.empty && before === "|" ? " " : "") + text
    + (after === "|" && (range.empty || endsWithEscapingBackslash) ? " " : "");
}

function locateCell(view, cell) {
  const line = cell.parentElement.dataset.sourceLine;
  const column = cell.cellIndex + 1;
  return () => cell.isConnected ? cell : view.contentDOM.querySelector(
    '.md-rendered-table tr[data-source-line="' + line + '"] > :nth-child(' + column + ')',
  );
}

function editCell(view, cell, content, row, spans, index, label) {
  const current = activeCells.get(view);
  if (current?.cell === cell) {
    return;
  }
  if (current) {
    const locate = locateCell(view, cell);
    current.finish(true);
    const next = locate();
    if (next !== cell) {
      next?.click();
      return;
    }
  }

  const doc = view.state.doc;
  const range = spans.ranges[index] ?? { from: row.to, to: row.to };
  const original = doc.sliceString(range.from, range.to);
  const field = document.createElement("textarea");
  field.className = "md-table-cell-input";
  field.rows = 1;
  field.spellcheck = false;
  field.setAttribute("aria-label", label);
  field.value = original;

  const finish = (save) => {
    if (activeCells.get(view)?.finish !== finish) {
      return;
    }
    activeCells.delete(view);
    field.remove();
    if (!save || view.state.doc !== doc || field.value === original) {
      return;
    }
    const insert = tableCellInsert(doc, range, spans, index, field.value);
    if (insert !== original) {
      view.dispatch({
        changes: { from: range.from, to: range.to, insert },
        annotations: isolateHistory.of("full"),
        userEvent: "input.source",
      });
    }
  };
  activeCells.set(view, { cell, finish });
  field.addEventListener("blur", () => finish(true));
  field.addEventListener("keydown", (event) => {
    if (event.isComposing || (event.key !== "Enter" && event.key !== "Escape")) {
      return;
    }
    event.preventDefault();
    const locate = locateCell(view, cell);
    finish(event.key === "Enter");
    locate()?.focus({ preventScroll: true });
  });
  content.append(field);
  field.focus({ preventScroll: true });
  field.setSelectionRange(original.length, original.length);
}

function bindCell(cell, view, row, spans, index, label) {
  const content = document.createElement("div");
  content.className = "md-table-cell-content";
  const value = document.createElement("div");
  value.className = "md-table-cell-value";
  value.append(...cell.childNodes);
  content.append(value);
  cell.append(content);
  cell.classList.add("md-editable-cell");
  cell.tabIndex = 0;

  const edit = () => editCell(view, cell, content, row, spans, index, label);
  cell.addEventListener("mousedown", (event) => {
    event.stopPropagation();
    const active = activeCells.get(view);
    if (event.button === 0 && active && active.cell !== cell && !event.target.closest(interactiveContent)) {
      // Keep the previous editor focused until the click identifies the next cell.
      event.preventDefault();
    }
  });
  cell.addEventListener("click", (event) => {
    if (!event.target.closest(interactiveContent) && (event.detail === 0 || window.getSelection().isCollapsed)) {
      edit();
    }
  });
  cell.addEventListener("keydown", (event) => {
    if (event.target === cell && !event.isComposing && event.key === "Enter") {
      event.preventDefault();
      edit();
    }
  });
}

export function bindTableCells(root, view, from, to, label) {
  const tree = ensureSyntaxTree(view.state, to, 8) ?? syntaxTree(view.state);
  const rows = new Map();
  tree.iterate({ from, to, enter({ name, node }) {
    if (name === "TableHeader" || name === "TableRow") {
      rows.set(view.state.doc.lineAt(node.from).number - 1, node);
    }
  } });
  for (const rendered of root.querySelectorAll("tr[data-source-line]")) {
    const row = rows.get(Number(rendered.dataset.sourceLine));
    if (row) {
      const spans = tableCellSpans(view.state, row);
      [...rendered.cells].forEach((cell, index) => bindCell(cell, view, row, spans, index, label));
    }
  }
}
