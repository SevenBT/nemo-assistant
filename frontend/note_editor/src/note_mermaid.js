let renderer;
let nextDiagramId = 0;

export async function renderMermaidImage(source, preview, label) {
  renderer ??= import("mermaid").then(({ default: mermaid }) => {
    mermaid.initialize({ startOnLoad: false, securityLevel: "stricter", theme: "neutral" });
    return mermaid;
  });
  const mermaid = await renderer;
  if (!preview.isConnected) {
    return null;
  }
  const { svg, width, height } = await mermaid.render("note-mermaid-" + ++nextDiagramId, source);
  // Image mode keeps the generated SVG separate from the note editor's DOM.
  const image = new Image();
  image.alt = label;
  image.className = "md-mermaid-diagram";
  image.width = Math.ceil(width);
  image.height = Math.ceil(height);
  image.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg);
  await image.decode();
  return image;
}
