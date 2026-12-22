import { ensureSyntaxTree, syntaxTree } from "@codemirror/language";
import { isCodeWrappedMath } from "./note_math.js";
import { bindSourceEditor, prepareSourceSurface } from "./source_editor.js";

const inlineObjects = new Map([
  ["Image", "img, .md-image-placeholder"],
  ["NoteMath", ".md-math-inline"],
  ["NoteFootnote", ".md-footnote-ref"],
]);

export function bindInlineObject(element, view, range, labels, preserveClick = false) {
  const options = { singleLine: !view.state.sliceDoc(range.from, range.to).includes("\n") };
  const link = element.closest("a");
  const rendered = link ?? element;
  const surface = document.createElement("span");
  surface.className = "md-inline-source";
  if (element.matches("img, .md-image-placeholder")) {
    surface.classList.add("md-image-source");
  }
  rendered.replaceWith(surface);
  surface.append(rendered);
  prepareSourceSurface(surface, "span");
  bindSourceEditor(view, surface, labels, () => ({ range, options }), preserveClick || Boolean(link));
  return surface;
}

export function bindRenderedObjects(root, view, from, to, labels) {
  const selectors = [...inlineObjects.values()];
  if (!root.querySelector(selectors.join(","))) {
    return;
  }
  const tree = ensureSyntaxTree(view.state, to, 8) ?? syntaxTree(view.state);
  const objects = new Map([...inlineObjects.keys()].map((name) => [name, []]));
  tree.iterate({ from, to, enter(node) {
    if (node.from >= from && node.to <= to) {
      const name = node.name === "InlineCode" && isCodeWrappedMath(view.state.sliceDoc(node.from, node.to))
        ? "NoteMath" : node.name;
      objects.get(name)?.push({ from: node.from, to: node.to });
    }
  } });
  for (const [name, selector] of inlineObjects) {
    const elements = [...root.querySelectorAll(selector)];
    const ranges = objects.get(name);
    if (elements.length === ranges.length) {
      elements.forEach((element, index) => {
        bindInlineObject(element, view, ranges[index], labels, name === "NoteFootnote");
      });
    }
  }
}

