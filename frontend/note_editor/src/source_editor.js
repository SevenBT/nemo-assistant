import { isolateHistory } from "@codemirror/commands";

const activeEditors = new WeakMap();
const sourceBindings = new WeakMap();
const interactiveContent = "a, button, input, textarea, .md-source-surface";

export function closeSourceEditor(view) {
  activeEditors.get(view)?.(false);
}

export function commitSourceEditor(view) {
  activeEditors.get(view)?.(true);
}

export function prepareSourceSurface(surface, previewTag = "div") {
  const preview = document.createElement(previewTag);
  preview.className = "md-source-preview";
  preview.append(...surface.childNodes);
  surface.append(preview);
  surface.classList.add("md-source-surface");
  return preview;
}

function openSourceEditor(view, surface, range, labels, options = {}) {
  const doc = view.state.doc;
  const original = doc.sliceString(range.from, range.to);
  const initialValue = options.value ?? original;
  const field = document.createElement(options.singleLine ? "input" : "textarea");
  field.className = "md-source-field";
  field.spellcheck = false;
  field.setAttribute("aria-label", options.title ?? labels.edit);
  field.value = initialValue;
  if (!options.singleLine) {
    field.rows = 1;
  }

  const finish = (save, stayOnError = false) => {
    if (activeEditors.get(view) !== finish) {
      return false;
    }
    const changed = save && field.value !== initialValue;
    const insert = changed && options.encode ? options.encode(field.value) : field.value;
    const current = view.state.doc === doc;
    const valid = current && (!changed || !options.validate || options.validate(insert));
    if (save && stayOnError && !valid) {
      field.setAttribute("aria-invalid", "true");
      field.title = current ? labels.invalid : labels.conflict;
      return false;
    }

    activeEditors.delete(view);
    field.remove();
    if (changed && valid && insert !== original) {
      const changes = view.state.changes({ from: range.from, to: range.to, insert });
      view.dispatch({
        changes,
        annotations: isolateHistory.of("full"),
        userEvent: "input.source",
      });
      options.onClose?.();
      return changes;
    }
    options.onClose?.();
    return true;
  };

  activeEditors.set(view, finish);
  field.addEventListener("input", () => {
    field.removeAttribute("aria-invalid");
    field.removeAttribute("title");
  });
  field.addEventListener("blur", () => finish(true));
  field.addEventListener("keydown", (event) => {
    if (event.isComposing) {
      return;
    }
    const save = event.key === "Enter" && (options.singleLine || event.ctrlKey || event.metaKey);
    if (save || event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      if (finish(save, true)) {
        surface.focus({ preventScroll: true });
      }
    }
  });
  surface.append(field);
  field.focus({ preventScroll: true });
  field.setSelectionRange(0, 0);
}

export function bindSourceEditor(view, surface, labels, getEdit, buttonOnly = false, buttonClass = "") {
  const open = () => {
    if (surface.querySelector(":scope > .md-source-field")) {
      return;
    }
    const { range } = getEdit();
    const changes = activeEditors.get(view)?.(true);
    if (surface.isConnected) {
      const edit = getEdit();
      openSourceEditor(view, surface, edit.range, labels, edit.options);
    } else if (changes?.mapPos) {
      // Saving can replace the next widget before it gets focus.
      const from = changes.mapPos(range.from, 1);
      const to = changes.mapPos(range.to, -1);
      for (const candidate of view.contentDOM.querySelectorAll(".md-source-surface")) {
        const binding = sourceBindings.get(candidate);
        const mapped = binding?.getEdit().range;
        if (mapped?.from === from && mapped.to === to) {
          binding.open();
          break;
        }
      }
    }
  };
  sourceBindings.set(surface, { open, getEdit });

  if (buttonOnly) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "md-source-trigger";
    if (buttonClass) {
      button.classList.add(buttonClass);
    }
    button.setAttribute("aria-label", labels.edit);
    button.title = labels.edit;
    button.addEventListener("mousedown", (event) => {
      event.preventDefault();
      event.stopPropagation();
    });
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      open();
    });
    surface.append(button);
    return;
  }

  surface.classList.add("md-editable-object");
  surface.tabIndex = 0;
  surface.title = labels.edit;
  surface.addEventListener("mousedown", (event) => {
    if (event.target.closest(interactiveContent) === surface) {
      event.stopPropagation();
      if (event.button === 0 && activeEditors.has(view)) {
        event.preventDefault();
        open();
      }
    }
  });
  surface.addEventListener("click", (event) => {
    if (event.target.closest(interactiveContent) === surface
      && (event.detail === 0 || window.getSelection().isCollapsed)) {
      event.stopPropagation();
      open();
    }
  });
  surface.addEventListener("keydown", (event) => {
    if (event.target === surface && event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      event.stopPropagation();
      open();
    }
  });
}
