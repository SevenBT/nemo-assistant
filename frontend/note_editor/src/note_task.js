import { isolateHistory } from "@codemirror/commands";

export function createTaskCheckbox(checked, label, toggle) {
  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.className = "md-task-checkbox";
  checkbox.checked = checked;
  checkbox.setAttribute("aria-label", label);
  checkbox.addEventListener("change", () => toggle(checkbox.checked));
  return checkbox;
}

export function toggleTaskAt(view, from, checked) {
  view.dispatch({
    changes: { from, to: from + 1, insert: checked ? "x" : " " },
    annotations: isolateHistory.of("full"),
    userEvent: "input.task",
  });
}
