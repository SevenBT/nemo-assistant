# Third-Party Notices

This project includes code ported or adapted from third-party open-source
projects. The copyright and license notices for those components are
reproduced below. As required by their licenses, the copyright notices and
permission notices are retained in this distribution.

---

## Eclipse Layout Kernel (elkjs)

- Upstream: https://github.com/kieler/elkjs
- Corresponding source: https://github.com/kieler/elkjs/tree/0.9.3
- Published JavaScript package: https://registry.npmjs.org/elkjs/-/elkjs-0.9.3.tgz
- Version: 0.9.3 (Drawnix's pinned npm lockfile)
- License: EPL-2.0, included at \`drawnix/assets/elkjs-LICENSE.md\`

Nemo bundles the published ELK JavaScript and runs layout in a local Web Worker.

## Tabler Icons

- Upstream: https://github.com/tabler/tabler-icons/tree/v3.34.1
- Version: 3.34.1
- License: MIT, included at \`drawnix/assets/canvas-catalog/tabler-LICENSE.txt\`

The offline Canvas library includes a selection of Tabler outline icons stored
as SVG path data.

---

## Drawnix static web application

- Homepage: https://github.com/plait-board/drawnix
- Upstream revision: \`b138ff867943ddff6c4c79560e10ab6ee3b5600e\`
- License: MIT
- Bundled files: \`drawnix/\`

The Drawnix production web build is bundled as a local application resource.
The upstream index's Umami analytics script is removed by
\`scripts/sync_drawnix.py\`. The upstream MIT license is included at
\`drawnix/LICENSE.txt\`.

### License (Drawnix)

\`\`\`
MIT License

Copyright (c) 2024 Drawnix

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
\`\`\`

---

## RapidOCR and PP-OCRv6 / PP-OCRv4 models

- Upstream: https://github.com/RapidAI/RapidOCR
- Version: rapidocr 3.10.1 (Apache-2.0)
- Model source: https://www.modelscope.cn/models/RapidAI/RapidOCR (tag `v3.10.0`)
- Bundled model files: `resources/ocr/models/PP-OCRv6_det_tiny.onnx`,
  `resources/ocr/models/PP-OCRv6_rec_tiny.onnx`,
  `resources/ocr/models/ch_ppocr_mobile_v2.0_cls_mobile.onnx`
- License: Apache-2.0, included at `resources/ocr/LICENSE`

RapidOCR is distributed under the Apache License, Version 2.0. The bundled
PaddleOCR-derived model weights are also distributed under Apache-2.0;
copyright in the upstream weights is held by Baidu and/or the applicable
PaddleOCR rights holders. Checksums, provenance, and model notices are recorded
in `resources/ocr/NOTICE.md`.
