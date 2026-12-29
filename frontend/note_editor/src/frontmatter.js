import { isolateHistory } from "@codemirror/commands";
import { WidgetType } from "@codemirror/view";
import { Document, isMap, isScalar, isSeq, LineCounter, parseDocument, stringify } from "yaml";
import { bindSourceEditor, prepareSourceSurface } from "./source_editor.js";

const delimiter = /^---[ \t]*$/;

export function findFrontmatter(lines) {
  if (!delimiter.test(lines[0].text.replace(/^\uFEFF/, ""))) {
    return null;
  }
  const end = lines.findIndex((line, index) => index > 0 && delimiter.test(line.text));
  if (end < 0) {
    return null;
  }

  const source = lines.slice(1, end).map((line) => line.text + "\n").join("");
  const lineCounter = new LineCounter();
  const yaml = parseDocument(source, { lineCounter });
  if (yaml.errors.length || !isMap(yaml.contents) || !yaml.contents.items.every(({ key }) => isScalar(key))) {
    return null;
  }

  const displayValue = (node) => {
    if (node == null || isScalar(node)) {
      return String(node?.value ?? "");
    }
    return source.slice(node.range[0], node.range[1]).trim();
  };
  const properties = yaml.contents.items.map(({ key, value }) => {
    const name = String(key.value ?? "");
    const tags = name === "tags" && (isSeq(value)
      ? value.items.every((item) => isScalar(item) && typeof item.value === "string")
      : isScalar(value) && (value.value == null || typeof value.value === "string"));
    return {
      name,
      value,
      values: isSeq(value) ? value.items.map(displayValue) : [displayValue(value)],
      kind: tags ? "tags" : isSeq(value) ? "list"
        : isScalar(value) && (value.value == null || typeof value.value === "string") ? "text" : "readonly",
      sourceLine: lineCounter.linePos(key.range[0]).line,
    };
  });
  return { type: "frontmatter", start: 0, end, source, contentFrom: lines[1].from,
    closeFrom: lines[end].from, map: yaml.contents, properties };
}

const panels = new WeakMap();
const valueStyle = { defaultStringType: "QUOTE_DOUBLE", blockQuote: false, lineWidth: 0 };

function button(className, text) {
  const element = document.createElement("button");
  element.type = "button";
  element.className = className;
  element.textContent = text;
  return element;
}

function dispatchPropertyEdit(panel, changes, isolate) {
  panel.view.dispatch({
    changes,
    annotations: isolate ? isolateHistory.of("full") : undefined,
    userEvent: "input.property",
  });
}

function writeProperty(panel, index, encoded) {
  const { block } = panel;
  const property = block.properties[index];
  const [start, end] = property.value.range;
  const previous = block.source.slice(start, end);
  const leading = block.source[start - 1] === ":" ? " " : "";
  const blockComment = property.value.type?.startsWith("BLOCK_")
    ? previous.split("\n", 1)[0].match(/[ \t]+#.*$/)?.[0] ?? ""
    : "";
  const trailing = previous.match(/\n+$/)?.[0] ?? (block.source[end] === "#" ? " " : "");
  dispatchPropertyEdit(panel, {
    from: block.contentFrom + start,
    to: block.contentFrom + end,
    insert: leading + encoded + blockComment + trailing,
  }, property.kind === "tags");
}

function editTags(panel, index, edit) {
  const property = panel.block.properties[index];
  const yaml = new Document();
  const existing = isSeq(property.value);
  const sequence = existing ? property.value.clone() : yaml.createNode(property.values.filter(Boolean));
  if (!existing) {
    sequence.flow = true;
  }
  // These belong to the surrounding property and are outside the value's source range.
  sequence.comment = sequence.commentBefore = sequence.anchor = sequence.tag = undefined;
  edit(sequence.items, yaml);
  yaml.contents = sequence;
  let encoded = yaml.toString(valueStyle).trimEnd();
  if (!sequence.flow) {
    const from = panel.block.contentFrom + property.value.range[0];
    const line = panel.view.state.doc.lineAt(from);
    const indent = line.text.slice(0, from - line.from);
    encoded = encoded.replaceAll("\n", "\n" + indent);
  }
  writeProperty(panel, index, encoded);
}

function createTextField(panel, index, name) {
  const input = document.createElement("textarea");
  input.rows = 1;
  input.className = "md-property-text";
  input.setAttribute("aria-label", name);
  const save = () => {
    if (input.value !== panel.block.properties[index].values[0]) {
      writeProperty(panel, index, stringify(input.value, valueStyle).trimEnd());
    }
  };
  input.addEventListener("input", (event) => {
    if (!event.isComposing) {
      save();
    }
  });
  input.addEventListener("compositionend", save);
  return input;
}

function createTagField(panel, index, value) {
  const input = document.createElement("input");
  input.className = "md-property-tag-input";
  input.setAttribute("aria-label", panel.options.addTagLabel);
  input.placeholder = "+";
  const add = () => {
    const tag = input.value.trim();
    const tags = panel.block.properties[index].values.filter(Boolean);
    if (tag && !tags.includes(tag)) {
      editTags(panel, index, (items, yaml) => items.push(yaml.createNode(tag)));
    }
    input.value = "";
  };
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      add();
    }
  });
  input.addEventListener("blur", add);
  value.append(input);
  return input;
}

function complexValueEdit(panel, index) {
  const { block } = panel;
  const property = block.properties[index];
  const [start, end] = property.value.range;
  const newline = block.source.slice(start, end).match(/\n+$/)?.[0] ?? "";
  return {
    range: { from: block.contentFrom + start, to: block.contentFrom + end },
    options: {
      title: property.name,
      encode: (value) => newline ? value.replace(/\n+$/, "") + newline : value,
      validate(value) {
        const candidate = block.source.slice(0, start) + value + block.source.slice(end);
        const parsed = parseDocument(candidate);
        return !parsed.errors.length && isMap(parsed.contents) && parsed.contents.items.length === block.map.items.length
          && parsed.contents.items.every(({ key, value }, position) => {
            const previous = block.map.items[position];
            if (!isScalar(key) || !Object.is(key.value, previous.key.value)) {
              return false;
            }
            return position === index || candidate.slice(value?.range?.[0], value?.range?.[1])
              === block.source.slice(previous.value?.range?.[0], previous.value?.range?.[1]);
          });
      },
    },
  };
}

function createProperty(panel, property, index) {
  const row = document.createElement("div");
  row.className = "md-property";
  const key = document.createElement("dt");
  const icon = document.createElement("span");
  icon.className = `md-property-icon${property.name === "tags" ? " md-property-tag-icon" : ""}`;
  icon.setAttribute("aria-hidden", "true");
  icon.textContent = property.name === "tags" ? "" : "≡";
  key.append(icon, document.createTextNode(property.name));
  const value = document.createElement("dd");
  row.append(key, value);

  let input;
  if (property.kind === "text") {
    input = createTextField(panel, index, property.name);
    value.append(input);
  } else if (property.kind === "tags" || property.kind === "list") {
    value.className = "md-property-list";
    if (property.kind === "tags") {
      input = createTagField(panel, index, value);
    }
  }
  let preview;
  if (property.kind === "readonly") {
    preview = document.createElement("span");
    value.append(preview);
  }
  let chipParent = value;
  if (property.kind === "readonly" || property.kind === "list") {
    const rendered = prepareSourceSurface(value);
    if (property.kind === "list") {
      value.classList.remove("md-property-list");
      rendered.classList.add("md-property-list");
      chipParent = rendered;
    }
    bindSourceEditor(panel.view, value, panel.options.sourceLabels, () => complexValueEdit(panel, index));
  }
  return { row, chipParent, input, preview, name: property.name, kind: property.kind, currentValues: [] };
}

function syncProperty(panel, row, property, index) {
  row.row.dataset.sourceLine = String(property.sourceLine);
  if (property.kind === "text") {
    if (row.input.value !== property.values[0]) {
      row.input.value = property.values[0];
    }
  } else if (property.kind === "readonly") {
    row.preview.textContent = property.values[0];
  } else if (property.values.length !== row.currentValues.length
    || property.values.some((value, i) => value !== row.currentValues[i])) {
    row.chipParent.querySelectorAll(".md-property-chip").forEach((chip) => chip.remove());
    property.values.forEach((item, i) => {
      if (!item) {
        return;
      }
      const chip = document.createElement("span");
      chip.className = "md-property-chip";
      const label = document.createElement("span");
      label.textContent = item;
      chip.append(label);
      if (property.kind === "tags") {
        const remove = button("md-property-remove", "×");
        remove.setAttribute("aria-label", `${panel.options.removeTagLabel} ${item}`);
        remove.addEventListener("mousedown", (event) => event.preventDefault());
        remove.addEventListener("click", () => {
          editTags(panel, index, (items) => items.splice(i, 1));
          row.input.focus();
        });
        chip.append(remove);
      }
      row.chipParent.insertBefore(chip, row.input ?? null);
    });
  }
  row.currentValues = property.values;
}

function syncPanel(panel) {
  const { properties } = panel.block;
  for (const row of panel.rows.splice(properties.length)) {
    row.row.remove();
  }
  properties.forEach((property, index) => {
    let row = panel.rows[index];
    if (row?.name !== property.name || row.kind !== property.kind) {
      const next = createProperty(panel, property, index);
      if (row) {
        row.row.replaceWith(next.row);
      } else {
        panel.list.append(next.row);
      }
      row = panel.rows[index] = next;
    }
    syncProperty(panel, row, property, index);
  });
}

function addProperty(panel, input) {
  const name = input.value.trim();
  if (!name) {
    return;
  }
  const { block } = panel;
  if (block.properties.some((entry) => entry.name === name)) {
    input.setCustomValidity(panel.options.duplicatePropertyLabel);
    input.reportValidity();
    return;
  }
  if (block.map.flow) {
    const key = stringify(name, { defaultStringType: "QUOTE_DOUBLE", lineWidth: 0 }).trimEnd();
    dispatchPropertyEdit(panel, {
      from: block.contentFrom + block.map.range[0] + 1, insert: `${key}: ""${block.properties.length ? ", " : ""}`,
    }, true);
  } else {
    const key = stringify(name, { blockQuote: false, lineWidth: 0 }).trimEnd();
    const indent = panel.view.state.doc.lineAt(block.contentFrom + block.map.range[0]).text.match(/^[ \t]*/)[0];
    dispatchPropertyEdit(panel, { from: block.closeFrom, insert: `${indent}${key}: ""\n` }, true);
  }
  input.value = "";
  input.hidden = true;
  panel.rows.find((row) => row.name === name)?.input?.focus();
}

export class FrontmatterWidget extends WidgetType {
  constructor(block, options) {
    super();
    this.block = block;
    this.options = options;
  }

  eq(other) {
    return this.block.source === other.block.source && this.block.contentFrom === other.block.contentFrom;
  }

  toDOM(view) {
    const wrapper = document.createElement("div");
    wrapper.className = "md-rendered-block md-rendered-frontmatter";
    const heading = document.createElement("div");
    heading.className = "md-properties-heading";
    const title = document.createElement("span");
    title.textContent = this.options.propertiesLabel;
    const source = button("md-property-action md-property-source", this.options.propertiesSourceLabel);
    source.addEventListener("click", () => this.options.openPropertiesSource(view, panel.block.contentFrom));
    heading.append(title, source);
    const list = document.createElement("dl");
    list.className = "md-properties";
    const panel = { view, block: this.block, options: this.options, list, rows: [] };
    panels.set(wrapper, panel);
    const add = button("md-property-action md-property-add", `+ ${this.options.addPropertyLabel}`);
    const name = document.createElement("input");
    name.className = "md-property-name";
    name.setAttribute("aria-label", this.options.propertyNameLabel);
    name.placeholder = this.options.propertyNameLabel;
    name.hidden = true;
    add.addEventListener("click", () => {
      if (name.hidden) {
        name.hidden = false;
        name.focus();
      } else {
        addProperty(panel, name);
      }
    });
    name.addEventListener("input", () => name.setCustomValidity(""));
    name.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.isComposing) {
        event.preventDefault();
        addProperty(panel, name);
      } else if (event.key === "Escape" && !event.isComposing) {
        name.hidden = true;
        name.value = "";
        name.setCustomValidity("");
        add.focus();
      }
    });
    wrapper.append(heading, list, add, name);
    syncPanel(panel);
    return wrapper;
  }

  updateDOM(dom) {
    const panel = panels.get(dom);
    panel.block = this.block;
    syncPanel(panel);
    return true;
  }
}
