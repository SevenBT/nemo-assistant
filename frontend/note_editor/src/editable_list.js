import { Decoration, WidgetType } from "@codemirror/view";
import { createTaskCheckbox, toggleTaskAt } from "./note_task.js";

const activeListMarker = Decoration.mark({ class: "md-edit-list-marker md-edit-marker" });
const activeTaskMarker = Decoration.mark({ class: "md-edit-marker" });
const hiddenIndent = Decoration.replace({});
const completedTask = Decoration.mark({ class: "md-edit-task-completed" });
const bullets = ["•", "◦", "▪"];

class ListMarkerWidget extends WidgetType {
  constructor(text) {
    super();
    this.text = text;
  }

  eq(other) {
    return this.text === other.text;
  }

  toDOM() {
    const marker = document.createElement("span");
    marker.className = "md-edit-list-marker";
    marker.setAttribute("aria-hidden", "true");
    marker.textContent = this.text;
    return marker;
  }
}

class ListTaskWidget extends WidgetType {
  constructor(from, source, label) {
    super();
    this.from = from;
    this.source = source;
    this.label = label;
  }

  eq(other) {
    return this.from === other.from && this.source === other.source && this.label === other.label;
  }

  toDOM(view) {
    return createTaskCheckbox(this.source[1] !== " ", this.label, (checked) => {
      if (view.state.sliceDoc(this.from, this.from + this.source.length) === this.source) {
        toggleTaskAt(view, this.from + 1, checked);
      }
    });
  }
}

export function collectListLines(node, doc, first, last, listLines, listNumbers) {
  const marker = node.getChild("ListMark");
  if (!marker) {
    return;
  }
  const start = doc.lineAt(marker.from);
  const end = doc.lineAt(node.to).number;
  let depth = 1;
  for (let parent = node.parent.parent; parent; parent = parent.parent) {
    if (parent.name === "ListItem") {
      depth += 1;
    }
  }

  const spacing = doc.sliceString(marker.to, start.to).match(/^[ \t]*/)[0].length;
  const markerEnd = marker.to + spacing;
  const ordered = node.parent.name === "OrderedList";
  const label = ordered ? doc.sliceString(marker.from, marker.to) : bullets[Math.min(depth - 1, 2)];
  const counterKey = node.parent.from;
  const number = ordered ? listNumbers.get(counterKey) ?? Number.parseInt(label, 10) : null;
  if (ordered) {
    listNumbers.set(counterKey, number + 1);
  }
  const task = node.getChild("Task")?.getChild("TaskMarker");
  const indent = markerEnd - start.from;
  for (let line = Math.max(first, start.number); line <= Math.min(last, end); line += 1) {
    listLines.set(line, { depth, indent, marker, markerEnd, label, number, task, start: line === start.number });
  }
}

export function decorateListLines(state, listLines, activeLine, taskLabel, decorations) {
  const { doc } = state;
  for (const [number, list] of listLines) {
    const line = doc.line(number);
    const markerWidth = Math.max(1.65, list.label.length * 0.66, String(list.number ?? "").length * 0.66 + 0.5);
    decorations.push(Decoration.line({
      class: list.start ? "md-edit-list md-edit-list-start" : "md-edit-list",
      attributes: { style: `--list-depth: ${list.depth}; --list-marker-width: ${markerWidth}em` },
    }).range(line.from));

    const leading = line.text.match(/^[ \t]*/)[0].length;
    const indent = Math.min(leading, list.start ? list.marker.from - line.from : list.indent);
    if (indent > 0) {
      decorations.push(hiddenIndent.range(line.from, line.from + indent));
    }
    if (list.start) {
      const marker = number === activeLine ? activeListMarker : Decoration.replace({
        widget: new ListMarkerWidget(list.number === null ? list.label : `${list.number}.`),
      });
      decorations.push(marker.range(list.marker.from, list.markerEnd));
    }
    if (list.task) {
      const taskSource = doc.sliceString(list.task.from, list.task.to);
      if (list.start) {
        const label = doc.sliceString(list.task.to, line.to).trim() || taskLabel;
        const task = number === activeLine ? activeTaskMarker : Decoration.replace({
          widget: new ListTaskWidget(list.task.from, taskSource, label),
        });
        decorations.push(task.range(list.task.from, list.task.to));
      }
      const contentStart = list.start ? list.task.to : line.from + indent;
      if (taskSource[1] !== " " && contentStart < line.to) {
        decorations.push(completedTask.range(contentStart, line.to));
      }
    }
  }
}
