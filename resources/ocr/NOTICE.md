# OCR Model Notices

Nemo Assistant bundles the following model artifacts from the RapidOCR
PP-OCRv6 and PP-OCRv4 model registries so local OCR works without network
access:

- `models/PP-OCRv6_det_tiny.onnx` — PP-OCRv6 detection (tiny)
- `models/PP-OCRv6_rec_tiny.onnx` — PP-OCRv6 recognition (tiny, multilingual)
- `models/ch_ppocr_mobile_v2.0_cls_mobile.onnx` — text-line orientation classifier

Upstream project: https://github.com/RapidAI/RapidOCR
Model source: https://www.modelscope.cn/models/RapidAI/RapidOCR (tag `v3.10.0`)
RapidOCR version: 3.10.1

The RapidOCR source code and these model artifacts are distributed under the
Apache License, Version 2.0. Copyright in the upstream model weights is held by
Baidu and/or the applicable PaddleOCR rights holders; RapidOCR does not claim
ownership of the upstream weights. The full Apache License text is included in
`../LICENSE` (from the `rapidocr` 3.10.1 distribution).

SHA-256 checksums:

- `PP-OCRv6_det_tiny.onnx`: `f42c0fbd294d95eac1a550e131b277dac97462c8025fa4b6c3cec1b7894bd3d5`
- `PP-OCRv6_rec_tiny.onnx`: `e16e242de5937ad92609223f19bc2aff3727ee40b095f996907c24749bad251b`
- `ch_ppocr_mobile_v2.0_cls_mobile.onnx`: `e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c`
