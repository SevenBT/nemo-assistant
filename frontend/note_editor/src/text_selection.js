import { ViewPlugin } from "@codemirror/view";

const highlightName = "note-selection";

function addTextRanges(highlight, selection, root) {
  const ancestor = selection.commonAncestorContainer;
  const walker = root.ownerDocument.createTreeWalker(ancestor, NodeFilter.SHOW_TEXT);
  for (let node = ancestor.nodeType === Node.TEXT_NODE ? ancestor : walker.nextNode(); node; node = walker.nextNode()) {
    if (!root.contains(node) || !selection.intersectsNode(node)) {
      continue;
    }
    const start = node === selection.startContainer ? selection.startOffset : 0;
    const end = node === selection.endContainer ? selection.endOffset : node.length;
    const selectedText = node.data.slice(start, end);
    const first = selectedText.search(/\S/);
    if (first < 0) {
      continue;
    }
    const range = root.ownerDocument.createRange();
    range.setStart(node, start + first);
    range.setEnd(node, start + selectedText.trimEnd().length);
    highlight.add(range);
  }
}

export const textSelectionHighlight = ViewPlugin.fromClass(class {
  constructor(view) {
    this.view = view;
    this.document = view.contentDOM.ownerDocument;
    this.window = this.document.defaultView;
    this.registry = this.window.CSS?.highlights;
    if (!this.registry) {
      return;
    }
    this.highlight = new this.window.Highlight();
    this.registry.set(highlightName, this.highlight);
    this.schedule = () => {
      if (!this.frame) {
        this.frame = this.window.requestAnimationFrame(() => {
          this.frame = 0;
          this.paint();
        });
      }
    };
    this.document.addEventListener("selectionchange", this.schedule);
    this.schedule();
  }

  update(update) {
    if (update.selectionSet || update.docChanged || update.viewportChanged || update.focusChanged) {
      this.schedule?.();
    }
  }

  paint() {
    const { view, document, highlight } = this;
    const root = view.contentDOM;
    highlight.clear();
    if (document.activeElement?.matches("input, textarea")) {
      return;
    }
    const selection = document.getSelection();
    const hasDOMSelection = selection && !selection.isCollapsed && selection.rangeCount > 0
      && root.contains(selection.anchorNode) && root.contains(selection.focusNode);
    if (hasDOMSelection) {
      addTextRanges(highlight, selection.getRangeAt(0), root);
    }
    if (!view.hasFocus) {
      return;
    }
    for (const range of view.state.selection.ranges) {
      if (range.empty || range === view.state.selection.main) {
        continue;
      }
      const from = Math.max(range.from, view.viewport.from);
      const to = Math.min(range.to, view.viewport.to);
      if (from >= to) {
        continue;
      }
      const start = view.domAtPos(from, 1);
      const end = view.domAtPos(to, -1);
      const visibleRange = document.createRange();
      visibleRange.setStart(start.node, start.offset);
      visibleRange.setEnd(end.node, end.offset);
      addTextRanges(highlight, visibleRange, root);
    }
  }

  destroy() {
    if (this.schedule) {
      this.document.removeEventListener("selectionchange", this.schedule);
      this.window.cancelAnimationFrame(this.frame);
      if (this.registry.get(highlightName) === this.highlight) {
        this.registry.delete(highlightName);
      }
    }
  }
});
