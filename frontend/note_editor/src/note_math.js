import katex from "katex";

export function renderMath(target, source, displayMode = false) {
  try {
    katex.render(source, target, {
      displayMode,
      output: "mathml",
      trust: false,
      strict: "ignore",
      maxExpand: 1000,
      maxSize: 50,
    });
  } catch (error) {
    if (!(error instanceof katex.ParseError)) {
      throw error;
    }
    target.textContent = source;
    target.classList.add("md-math-invalid");
  }
}

export function isCodeWrappedMath(source) {
  return /^(`+)\s*(?:\$(?:\\[^\n]|[^$\\\n])+\$|\\\(.+?\\\))\s*\1$/.test(source);
}
