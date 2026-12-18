import { Component, useEffect, useRef, useState, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { Drawnix, saveAsPng } from '@drawnix/drawnix';
import {
  Alignment,
  buildText,
  withGroup,
} from '@plait/common';
import { Board, Wrapper } from '@plait-board/react-board';
import type { BoardChangeData } from '@plait-board/react-board';
import {
  BoardTransforms,
  clampZoomLevel,
  getSelectedElements,
  getViewportOrigination,
  PlaitBoard,
  PlaitHistoryBoard,
  PlaitGroupElement,
  RectangleClient,
  ThemeColorMode,
  Transforms,
  WritableClipboardOperationType,
  type PlaitElement,
  type Point,
  type PlaitTheme,
  type Viewport,
} from '@plait/core';
import {
  createDefaultGeometry,
  DrawTransforms,
  insertElement,
  withDraw,
  type PlaitGeometry,
} from '@plait/draw';
import {
  createMindElement,
  findNewChildNodePath,
  INHERIT_ATTRIBUTE_KEYS,
  MindElement,
  MindThemeColors,
  MindTransforms,
  PlaitMind,
  withMind,
} from '@plait/mind';
import { withCommonPlugin } from '../../../packages/drawnix/src/plugins/with-common';
import { withMindExtend } from '../../../packages/drawnix/src/plugins/with-mind-extend';
import { withFreehand } from '../../../packages/drawnix/src/plugins/freehand/with-freehand';

type CanvasOperation =
  | { type: 'create_mindmap'; markdown: string }
  | { type: 'create_flowchart'; mermaid: string }
  | { type: 'add_mind_child'; parent_id: string; text: string }
  | { type: 'add_text'; text: string; x: number; y: number }
  | {
      type: 'add_shape';
      shape: string;
      x: number;
      y: number;
      width: number;
      height: number;
      text?: string;
    }
  | { type: 'update_text'; id: string; text: string }
  | { type: 'move'; id: string; x: number; y: number }
  | { type: 'set_style'; id: string; fill?: string; stroke?: string; opacity?: number }
  | { type: 'delete'; id: string };

type PreparedOperation =
  | { type: 'create_mindmap'; element: PlaitElement; point: [number, number] }
  | { type: 'create_flowchart'; elements: PlaitElement[]; point: [number, number] }
  | Exclude<CanvasOperation, { type: 'create_mindmap' | 'create_flowchart' }>;

type CanvasSnapshot = {
  elements: PlaitElement[];
  viewport?: EditorViewport | null;
  theme?: PlaitTheme;
  elementRevision?: number;
};

type EditorViewport = Viewport & { nemoViewMode?: 'fit' | 'manual' };

type CanvasLanguage = 'en' | 'zh';

const initialLanguage: CanvasLanguage =
  new URLSearchParams(window.location.search).get('lang') === 'en' ? 'en' : 'zh';

type NativeCanvasBridge = {
  loadDocument(callback: (snapshot: string) => void): void;
  documentChanged(snapshot: string): void;
  selectionChanged(elements: string): void;
  editorWindowResized: { connect(callback: () => void): void };
  aiOperationsApplied(result: string): void;
  documentImported: {
    connect(callback: (snapshot: string) => void): void;
  };
  exportPngRequested: {
    connect(callback: () => void): void;
  };
  aiOperationsRequested: {
    connect(callback: (operations: string) => void): void;
  };
};

type NativePreviewBridge = {
  ready(): void;
  rendered(revision: number, ok: boolean): void;
  snapshotChanged: {
    connect(callback: (revision: number, snapshot: string) => void): void;
  };
};

type QWebChannelInstance = {
  objects: { nativeCanvas: NativeCanvasBridge; nativePreview: NativePreviewBridge };
};

declare global {
  interface Window {
    qt?: { webChannelTransport?: unknown };
    QWebChannel?: new (
      transport: unknown,
      callback: (channel: QWebChannelInstance) => void
    ) => void;
  }
}

const parseSnapshot = (serialized: string): CanvasSnapshot => {
  const parsed = JSON.parse(serialized) as CanvasSnapshot;
  if (!parsed || !Array.isArray(parsed.elements)) {
    throw new Error('The host returned an invalid canvas document.');
  }
  normalizeMindTopics(parsed.elements);
  return parsed;
};

function normalizeMindTopics(elements: PlaitElement[]): void {
  for (const element of elements) {
    const data = element.data as Record<string, unknown> | undefined;
    if (
      ['mind', 'mindmap', 'mind_child'].includes(element.type ?? '') &&
      typeof data?.topic === 'string'
    ) {
      element.data = {
        ...data,
        topic: { type: 'paragraph', children: [{ text: data.topic }] },
      } as PlaitElement['data'];
    }
    if (element.children) normalizeMindTopics(element.children);
  }
}

const SHAPES = new Set([
  'rectangle',
  'ellipse',
  'diamond',
  'roundRectangle',
  'parallelogram',
  'triangle',
  'trapezoid',
  'hexagon',
  'octagon',
  'process',
  'decision',
  'data',
  'connector',
  'terminal',
  'document',
  'database',
]);
const MAX_COORDINATE = 100_000;
const MAX_OPERATIONS = 100;
const MAX_TEXT_LENGTH = 2_000;
const MAX_DIAGRAM_LENGTH = 10_000;

function assertObject(value: unknown, label: string): asserts value is Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error(`${label} must be an object.`);
  }
}

function assertKeys(value: Record<string, unknown>, allowed: string[], label: string) {
  if (Object.keys(value).some((key) => !allowed.includes(key))) {
    throw new Error(`${label} contains unsupported fields.`);
  }
}

function assertCoordinate(value: unknown, label: string): asserts value is number {
  if (
    typeof value !== 'number' ||
    !Number.isFinite(value) ||
    Math.abs(value) > MAX_COORDINATE
  ) {
    throw new Error(`${label} is outside the supported range.`);
  }
}

function assertText(value: unknown, label: string, maximum = MAX_TEXT_LENGTH) {
  if (typeof value !== 'string' || value.length === 0 || value.length > maximum) {
    throw new Error(`${label} must contain 1 to ${maximum} characters.`);
  }
}

function validateOperation(value: unknown): CanvasOperation {
  assertObject(value, 'An AI operation');
  const type = value.type;
  if (type === 'create_mindmap' || type === 'create_flowchart') {
    assertKeys(value, ['type', type === 'create_mindmap' ? 'markdown' : 'mermaid'], type);
    const definition = type === 'create_mindmap' ? value.markdown : value.mermaid;
    assertText(
      definition,
      type === 'create_mindmap' ? 'Mind map definition' : 'Flowchart definition',
      MAX_DIAGRAM_LENGTH
    );
    return value as CanvasOperation;
  }
  if (type === 'add_mind_child') {
    assertKeys(value, ['type', 'parent_id', 'text'], type);
    assertId(value.parent_id);
    assertText(value.text, 'Mind map child text');
    return value as CanvasOperation;
  }
  if (type === 'add_text') {
    assertKeys(value, ['type', 'text', 'x', 'y'], type);
    assertText(value.text, 'Text');
    assertCoordinate(value.x, 'Text X position');
    assertCoordinate(value.y, 'Text Y position');
    return value as CanvasOperation;
  }
  if (type === 'add_shape') {
    assertKeys(value, ['type', 'shape', 'x', 'y', 'width', 'height', 'text'], type);
    if (typeof value.shape !== 'string' || !SHAPES.has(value.shape)) {
      throw new Error('The requested shape is not supported.');
    }
    assertCoordinate(value.x, 'Shape X position');
    assertCoordinate(value.y, 'Shape Y position');
    if (
      typeof value.width !== 'number' ||
      !Number.isFinite(value.width) ||
      value.width < 20 ||
      value.width > 2_000 ||
      typeof value.height !== 'number' ||
      !Number.isFinite(value.height) ||
      value.height < 20 ||
      value.height > 2_000
    ) {
      throw new Error('Shape width and height must be between 20 and 2000.');
    }
    if (value.text !== undefined) assertText(value.text, 'Shape text');
    return value as CanvasOperation;
  }
  if (type === 'update_text') {
    assertKeys(value, ['type', 'id', 'text'], type);
    assertId(value.id);
    assertText(value.text, 'Updated text');
    return value as CanvasOperation;
  }
  if (type === 'move') {
    assertKeys(value, ['type', 'id', 'x', 'y'], type);
    assertId(value.id);
    assertCoordinate(value.x, 'Target X position');
    assertCoordinate(value.y, 'Target Y position');
    return value as CanvasOperation;
  }
  if (type === 'set_style') {
    assertKeys(value, ['type', 'id', 'fill', 'stroke', 'opacity'], type);
    assertId(value.id);
    const properties = ['fill', 'stroke', 'opacity'].filter((key) => value[key] !== undefined);
    if (!properties.length) throw new Error('A style operation must include a style value.');
    for (const key of ['fill', 'stroke']) {
      if (value[key] !== undefined && (typeof value[key] !== 'string' || !/^#[0-9a-f]{6}$/i.test(value[key] as string))) {
        throw new Error(`${key} must be a six-digit hexadecimal color.`);
      }
    }
    if (
      value.opacity !== undefined &&
      (typeof value.opacity !== 'number' || !Number.isFinite(value.opacity) || value.opacity < 0 || value.opacity > 1)
    ) {
      throw new Error('Opacity must be between 0 and 1.');
    }
    return value as CanvasOperation;
  }
  if (type === 'delete') {
    assertKeys(value, ['type', 'id'], type);
    assertId(value.id);
    return value as CanvasOperation;
  }
  throw new Error('The requested operation is not supported.');
}

function assertId(value: unknown): asserts value is string {
  if (typeof value !== 'string' || value.length === 0 || value.length > 200) {
    throw new Error('The operation has an invalid element ID.');
  }
}

function findElement(board: PlaitBoard, id: string): PlaitElement | undefined {
  const visit = (elements: PlaitElement[]): PlaitElement | undefined => {
    for (const element of elements) {
      if (element.id === id) return element;
      const nested = element.children ? visit(element.children) : undefined;
      if (nested) return nested;
    }
    return undefined;
  };
  return visit(board.children);
}

function findElementPath(board: PlaitBoard, id: string): number[] | undefined {
  const visit = (elements: PlaitElement[], parentPath: number[]): number[] | undefined => {
    for (let index = 0; index < elements.length; index += 1) {
      const element = elements[index];
      const path = [...parentPath, index];
      if (element.id === id) return path;
      if (element.children) {
        const nestedPath = visit(element.children, path);
        if (nestedPath) return nestedPath;
      }
    }
    return undefined;
  };
  return visit(board.children, []);
}

function textFromValue(value: unknown): string {
  if (typeof value === 'string') return value;
  if (Array.isArray(value)) return value.map(textFromValue).join('');
  if (!value || typeof value !== 'object') return '';
  const record = value as Record<string, unknown>;
  if (typeof record.topic === 'string') return record.topic;
  if (typeof record.text === 'string') return record.text;
  const content = record.children ?? record.text ?? record.texts;
  return textFromValue(content);
}

function summarizeElement(element: PlaitElement) {
  const summary: Record<string, unknown> = {
    id: element.id,
    type: element.type ?? 'unknown',
  };
  const data = element.data as Record<string, unknown> | undefined;
  const text = textFromValue(data?.topic ?? element.text ?? element.texts);
  if (text) summary.text = text.slice(0, MAX_TEXT_LENGTH);
  if (Array.isArray(element.points)) summary.geometry = { points: element.points };
  const style: Record<string, unknown> = {};
  for (const key of ['fill', 'strokeColor', 'strokeWidth', 'opacity']) {
    if (element[key] !== undefined) style[key === 'strokeColor' ? 'stroke' : key] = element[key];
  }
  if (Object.keys(style).length) summary.style = style;
  return summary;
}

function allElements(elements: PlaitElement[]): PlaitElement[] {
  return elements.flatMap((element) => [element, ...(element.children ? allElements(element.children) : [])]);
}

function centerPoint(board: PlaitBoard): [number, number] {
  const container = PlaitBoard.getBoardContainer(board);
  const origin = getViewportOrigination(board) ?? [0, 0];
  const zoom = board.viewport.zoom || 1;
  return [origin[0] + container.clientWidth / (2 * zoom), origin[1] + container.clientHeight / (2 * zoom)];
}

async function prepareOperation(board: PlaitBoard, operation: CanvasOperation): Promise<PreparedOperation> {
  if (operation.type === 'create_mindmap') {
    const parser = await import('@plait-board/markdown-to-drawnix');
    const element = await parser.parseMarkdownToDrawnix(operation.markdown);
    if (!element) throw new Error('The mind map definition could not be parsed.');
    element.points = [[0, 0]];
    return { type: operation.type, element, point: centerPoint(board) };
  }
  if (operation.type === 'create_flowchart') {
    const parser = await import('@plait-board/mermaid-to-drawnix');
    const result = await parser.parseMermaidToDrawnix(operation.mermaid);
    if (!result.elements.length) throw new Error('The flowchart definition produced no elements.');
    const diagramElements = result.elements.filter((element) => !PlaitGroupElement.isGroup(element));
    const diagramBounds = RectangleClient.getBoundingRectangle(
      diagramElements.map((element) =>
        RectangleClient.getRectangleByPoints(element.points as Point[])
      )
    );
    const center = centerPoint(board);
    const point: [number, number] = [
      center[0] - diagramBounds.width / 2,
      center[1] - diagramBounds.height / 2,
    ];
    return { type: operation.type, elements: result.elements, point };
  }
  return operation;
}

function validateTarget(board: PlaitBoard, operation: CanvasOperation) {
  if (
    operation.type !== 'update_text' &&
    operation.type !== 'move' &&
    operation.type !== 'set_style' &&
    operation.type !== 'delete' &&
    operation.type !== 'add_mind_child'
  ) return;
  const targetId = operation.type === 'add_mind_child' ? operation.parent_id : operation.id;
  const target = findElement(board, targetId);
  if (!target) throw new Error(`The target element no longer exists: ${targetId}`);
  if (operation.type === 'add_mind_child') {
    if (!MindElement.isMindElement(board, target)) {
      throw new Error('A mind map child must be added under a mind map node.');
    }
    return;
  }
  if (operation.type === 'move' && !Array.isArray(target.points)) {
    throw new Error('This element does not support position changes.');
  }
  if (
    operation.type === 'set_style' &&
    (target.type !== 'geometry' || !Array.isArray(target.points))
  ) {
    throw new Error('This element does not support style changes.');
  }
  const mindElement = ['mind', 'mindmap', 'mind_child'].includes(target.type ?? '');
  if (
    operation.type === 'update_text' &&
    !((mindElement && target.data?.topic !== undefined) || (target.type === 'geometry' && target.text))
  ) {
    throw new Error('This element does not support text changes.');
  }
}

function applyOperation(board: PlaitBoard, operation: PreparedOperation) {
  if (operation.type === 'create_mindmap') {
    board.insertFragment(
      { elements: [JSON.parse(JSON.stringify(operation.element))] },
      operation.point,
      WritableClipboardOperationType.paste
    );
    return;
  }
  if (operation.type === 'create_flowchart') {
    board.insertFragment(
      { elements: JSON.parse(JSON.stringify(operation.elements)) },
      operation.point,
      WritableClipboardOperationType.paste
    );
    return;
  }
  if (operation.type === 'add_text') {
    DrawTransforms.insertText(board, [operation.x, operation.y], operation.text);
    return;
  }
  if (operation.type === 'add_shape') {
    const points: [[number, number], [number, number]] = [
      [operation.x, operation.y],
      [operation.x + operation.width, operation.y + operation.height],
    ];
    const element = createDefaultGeometry(board, points, operation.shape as any);
    if (operation.text) {
      (element as PlaitGeometry).text = buildText(operation.text, Alignment.center) as any;
    }
    insertElement(board, element);
    return;
  }
  if (operation.type === 'add_mind_child') {
    const parentPath = findElementPath(board, operation.parent_id);
    let parent = findElement(board, operation.parent_id);
    if (!parent || !parentPath || !MindElement.isMindElement(board, parent)) {
      throw new Error('The target mind map node no longer exists.');
    }
    if (parent.isCollapsed) {
      Transforms.setNode(board, { isCollapsed: false }, parentPath);
      parent = findElement(board, operation.parent_id);
      if (!parent) throw new Error('The target mind map node no longer exists.');
    }
    const inheritedAttributes: Record<string, unknown> = {};
    if (!PlaitMind.isMind(parent)) {
      const parentRecord = parent as unknown as Record<string, unknown>;
      for (const key of INHERIT_ATTRIBUTE_KEYS) {
        if (key !== 'layout' && parentRecord[key] !== undefined) {
          inheritedAttributes[key] = parentRecord[key];
        }
      }
    }
    const child = createMindElement(
      operation.text,
      inheritedAttributes as Parameters<typeof createMindElement>[1]
    );
    MindTransforms.insertNodes(board, [child], findNewChildNodePath(board, parent));
    return;
  }

  const element = findElement(board, operation.id);
  if (!element) throw new Error(`The target element no longer exists: ${operation.id}`);
  const path = findElementPath(board, operation.id);
  if (!path) throw new Error(`The target element no longer exists: ${operation.id}`);
  if (operation.type === 'update_text') {
    if (element.data?.topic !== undefined) {
      MindTransforms.setTopic(board, element, buildText(operation.text));
    } else {
      Transforms.setNode(board, { text: buildText(operation.text, Alignment.center) }, path);
    }
    return;
  }
  if (operation.type === 'move') {
    const firstPoint = element.points?.[0];
    if (!firstPoint) throw new Error('The target element has no movable geometry.');
    const offsetX = operation.x - firstPoint[0];
    const offsetY = operation.y - firstPoint[1];
    const points = element.points.map(([x, y]) => [x + offsetX, y + offsetY]);
    Transforms.setNode(board, { points }, path);
    return;
  }
  if (operation.type === 'set_style') {
    const properties: Record<string, unknown> = {};
    if (operation.fill !== undefined) properties.fill = operation.fill;
    if (operation.stroke !== undefined) properties.strokeColor = operation.stroke;
    if (operation.opacity !== undefined) properties.opacity = operation.opacity;
    Transforms.setNode(board, properties, path);
    return;
  }
  if (operation.type === 'delete') Transforms.removeNode(board, path);
}

async function applyAiOperations(
  bridge: NativeCanvasBridge,
  getBoard: () => PlaitBoard | null,
  getElementRevision: () => number,
  serializedOperations: string
) {
  let requestId: string | undefined;
  let expectedElementRevision: number | undefined;
  try {
    const payload = JSON.parse(serializedOperations) as {
      requestId?: unknown;
      expectedElementRevision?: unknown;
      operations?: unknown;
    };
    requestId = typeof payload?.requestId === 'string' ? payload.requestId : undefined;
    const requestedRevision = payload?.expectedElementRevision;
    if (
      requestedRevision !== undefined &&
      (!Number.isSafeInteger(requestedRevision) || (requestedRevision as number) < 0)
    ) {
      throw new Error('The expected canvas revision is invalid.');
    }
    expectedElementRevision = requestedRevision as number | undefined;
    if (
      expectedElementRevision !== undefined &&
      expectedElementRevision !== getElementRevision()
    ) {
      throw new Error('The canvas changed while preparing AI changes. Please retry.');
    }
    const board = getBoard();
    if (!board) throw new Error('The canvas is not ready.');
    if (!payload || !Array.isArray(payload.operations) || payload.operations.length === 0 || payload.operations.length > MAX_OPERATIONS) {
      throw new Error(`An AI response must contain 1 to ${MAX_OPERATIONS} operations.`);
    }
    const operations = payload.operations.map(validateOperation);
    operations.forEach((operation) => validateTarget(board, operation));
    const children = board.children;
    const prepared = await Promise.all(operations.map((operation) => prepareOperation(board, operation)));
    if (
      getBoard() !== board ||
      board.children !== children ||
      (expectedElementRevision !== undefined && expectedElementRevision !== getElementRevision())
    ) {
      throw new Error('The canvas changed while preparing AI changes. Please retry.');
    }
    const previousUndos = [...board.history.undos];
    const previousRedos = [...board.history.redos];
    let applyError: unknown;
    let failed = false;
    PlaitHistoryBoard.withNewBatch(board, () => {
      try {
        prepared.forEach((operation) => applyOperation(board, operation));
      } catch (error) {
        applyError = error;
        failed = true;
      }
    });
    if (failed) {
      if (board.history.undos.at(-1) !== previousUndos.at(-1)) board.undo();
      board.history.undos = previousUndos;
      board.history.redos = previousRedos;
      throw applyError;
    }
    bridge.aiOperationsApplied(
      JSON.stringify({ requestId, expectedElementRevision, ok: true, message: '' })
    );
  } catch (error) {
    const message = error instanceof Error ? error.message : 'Could not apply the AI changes.';
    bridge.aiOperationsApplied(
      JSON.stringify({ requestId, expectedElementRevision, ok: false, message })
    );
  }
}

function publishSelection(bridge: NativeCanvasBridge, board: PlaitBoard) {
  const selection = getSelectedElements(board).map(summarizeElement);
  bridge.selectionChanged(JSON.stringify(selection));
}

type CanvasSize = { width: number; height: number };

function viewportCenter(origin: Point, zoom: number, size: CanvasSize): Point {
  return [origin[0] + size.width / (2 * zoom), origin[1] + size.height / (2 * zoom)];
}

// Drawnix's toolbar, shortcuts and own Import action all call this transform.
// Delegate only editor boards to Nemo so the library preview keeps Plait's fit.
const editorFitActions = new WeakMap<PlaitBoard, () => void>();
const plaitFitViewport = BoardTransforms.fitViewport;
BoardTransforms.fitViewport = (board) => {
  const fit = editorFitActions.get(board);
  if (fit) fit();
  else plaitFitViewport(board);
};

function observeEditorViewport(board: PlaitBoard, savedViewport?: EditorViewport | null) {
  const container = PlaitBoard.getBoardContainer(board);
  const viewportContainer = PlaitBoard.getViewportContainer(board);
  const readSize = (): CanvasSize => {
    const { width, height } = viewportContainer.getBoundingClientRect();
    return { width, height };
  };
  // Legacy snapshots had no distinction between manually positioned and
  // automatically scrolled viewports. Start them centered on their content.
  let mode = savedViewport?.nemoViewMode === 'manual' ? 'manual' : 'fit';
  let size = readSize();
  let zoom = board.viewport.zoom;
  let origin: Point = getViewportOrigination(board) ?? [0, 0];
  let center = viewportCenter(origin, zoom, size);
  let manualReference = { size, zoom };
  let nativeResize = false;
  let resizeTimer: number | undefined;
  let contentIsEmpty = board.children.length === 0;

  const positionViewport = () => {
    origin = [center[0] - size.width / (2 * zoom), center[1] - size.height / (2 * zoom)];
    BoardTransforms.updateViewport(board, origin, zoom);
  };

  const fitContent = () => {
    const horizontalPadding = 48;
    const verticalPadding = 92; // Keep content clear of the floating Drawnix toolbar.
    if (!board.children.length || size.width <= 2 * horizontalPadding || size.height <= 2 * verticalPadding) return;
    const bounds = PlaitBoard.getElementHost(board).getBBox();
    center = [bounds.x + bounds.width / 2, bounds.y + bounds.height / 2];
    zoom = Math.min(
      (size.width - horizontalPadding * 2) / Math.max(bounds.width, 1),
      (size.height - verticalPadding * 2) / Math.max(bounds.height, 1),
      4
    );
    zoom = Math.max(zoom, 0.01);
    positionViewport();
  };

  const fit = () => {
    mode = 'fit';
    size = readSize();
    fitContent();
  };
  editorFitActions.set(board, fit);

  const scheduleResize = () => {
    window.clearTimeout(resizeTimer);
    // Qt's window resize signal and Chromium's resized surface arrive
    // separately. Let both settle before reading the final canvas area.
    resizeTimer = window.setTimeout(() => {
      resizeTimer = undefined;
      const nextSize = readSize();
      const shouldScale = nativeResize || nextSize.width !== size.width;
      nativeResize = false;
      if (
        nextSize.width <= 32 || nextSize.height <= 32 ||
        (nextSize.width === size.width && nextSize.height === size.height)
      ) return;
      size = nextSize;
      if (shouldScale) {
        if (mode === 'fit' && !contentIsEmpty) {
          fitContent();
          return;
        }
        const scale = Math.min(
          size.width / manualReference.size.width,
          size.height / manualReference.size.height
        );
        zoom = clampZoomLevel(manualReference.zoom * scale);
      } else {
        manualReference = { size, zoom };
      }
      positionViewport();
    }, 48);
  };
  const observer = new ResizeObserver(scheduleResize);
  observer.observe(container);
  observer.observe(viewportContainer);
  // Board.afterInit runs before Plait initializes the viewport's scroll and SVG.
  const initialFrame = window.requestAnimationFrame(() => {
    if (mode === 'fit' && !contentIsEmpty) fit();
  });

  return {
    nativeResize() {
      nativeResize = true;
      scheduleResize();
    },
    onChange(change: BoardChangeData): EditorViewport {
      const wasEmpty = contentIsEmpty;
      contentIsEmpty = change.children.length === 0;
      if (wasEmpty && !contentIsEmpty && mode === 'fit') queueMicrotask(fit);
      const nextOrigin = change.viewport.origination;
      if (
        nextOrigin && !nativeResize && resizeTimer === undefined &&
        change.operations.some((operation) => operation.type === 'set_viewport') &&
        (
          change.viewport.zoom !== zoom ||
          Math.abs(nextOrigin[0] - origin[0]) * zoom > 2 ||
          Math.abs(nextOrigin[1] - origin[1]) * zoom > 2
        )
      ) {
        mode = 'manual';
        origin = nextOrigin;
        zoom = change.viewport.zoom;
        center = viewportCenter(origin, zoom, size);
        manualReference = { size, zoom };
      }
      return { ...change.viewport, nemoViewMode: mode };
    },
    dispose() {
      editorFitActions.delete(board);
      observer.disconnect();
      window.cancelAnimationFrame(initialFrame);
      window.clearTimeout(resizeTimer);
    },
  };
}

function NemoCanvas() {
  const [snapshot, setSnapshot] = useState<CanvasSnapshot | null>(null);
  const [revision, setRevision] = useState(0);
  const elementRevisionRef = useRef(0);
  const serializedElementsRef = useRef<string | null>(null);
  const boardRef = useRef<PlaitBoard | null>(null);
  const bridgeRef = useRef<NativeCanvasBridge | null>(null);
  const viewportRef = useRef<ReturnType<typeof observeEditorViewport> | null>(null);

  useEffect(() => {
    if (!window.qt?.webChannelTransport || !window.QWebChannel) {
      return;
    }

    new window.QWebChannel(window.qt.webChannelTransport, (channel) => {
      const bridge = channel.objects.nativeCanvas;
      bridgeRef.current = bridge;
      bridge.editorWindowResized.connect(() => viewportRef.current?.nativeResize());
      bridge.documentImported.connect((serialized) => {
        try {
          const importedSnapshot = parseSnapshot(serialized);
          elementRevisionRef.current += 1;
          serializedElementsRef.current = JSON.stringify(importedSnapshot.elements);
          setSnapshot(importedSnapshot);
          setRevision((current) => current + 1);
        } catch (error) {
          console.error('Could not import the canvas document.', error);
        }
      });
      bridge.exportPngRequested.connect(() => {
        if (boardRef.current) {
          saveAsPng(boardRef.current);
        }
      });
      bridge.aiOperationsRequested.connect((serializedOperations) => {
        void applyAiOperations(
          bridge,
          () => boardRef.current,
          () => elementRevisionRef.current,
          serializedOperations
        );
      });
      bridge.loadDocument((serialized) => {
        try {
          const loadedSnapshot = parseSnapshot(serialized);
          elementRevisionRef.current = 0;
          serializedElementsRef.current = JSON.stringify(loadedSnapshot.elements);
          setSnapshot(loadedSnapshot);
        } catch (error) {
          console.error('Could not load the canvas document.', error);
        }
      });
    });
  }, []);

  useEffect(() => () => viewportRef.current?.dispose(), []);

  if (!snapshot) {
    const loadingMessage = initialLanguage === 'en' ? 'Loading canvas…' : '正在加载画布…';
    return <div className="nemo-canvas-loading" role="status">{loadingMessage}</div>;
  }

  return (
    <Drawnix
      key={revision}
      value={snapshot.elements}
      viewport={snapshot.viewport?.nemoViewMode === 'manual' ? snapshot.viewport : undefined}
      theme={snapshot.theme}
      initialLanguage={initialLanguage}
      onChange={(change) => {
        const boardChange = change as BoardChangeData;
        const serializedElements = JSON.stringify(boardChange.children);
        if (serializedElementsRef.current === null) {
          serializedElementsRef.current = serializedElements;
        } else if (serializedElements !== serializedElementsRef.current) {
          elementRevisionRef.current += 1;
          serializedElementsRef.current = serializedElements;
        }
        const nextSnapshot: CanvasSnapshot = {
          elements: boardChange.children,
          viewport: viewportRef.current?.onChange(boardChange) ?? boardChange.viewport,
          theme: boardChange.theme,
        };
        nextSnapshot.elementRevision = elementRevisionRef.current;
        bridgeRef.current?.documentChanged(JSON.stringify(nextSnapshot));
      }}
      onSelectionChange={() => {
        if (bridgeRef.current && boardRef.current) {
          publishSelection(bridgeRef.current, boardRef.current);
        }
      }}
      afterInit={(board) => {
        boardRef.current = board;
        viewportRef.current?.dispose();
        viewportRef.current = observeEditorViewport(board, snapshot.viewport);
        if (bridgeRef.current) publishSelection(bridgeRef.current, board);
      }}
    />
  );
}

const previewPlugins = [withDraw, withGroup, withMind, withMindExtend, withCommonPlugin, withFreehand];
const previewOptions = {
  readonly: true,
  hideScrollbar: true,
  disabledScrollOnNonFocus: true,
  themeColors: MindThemeColors,
};

class PreviewErrorBoundary extends Component<
  { children: ReactNode; onError: () => void },
  { failed: boolean }
> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch() {
    this.props.onError();
  }

  render() {
    return this.state.failed ? null : this.props.children;
  }
}

function PreviewBoard({ snapshot, onRendered }: {
  snapshot: CanvasSnapshot;
  onRendered: (ok: boolean) => void;
}) {
  const container = useRef<HTMLDivElement>(null);
  const board = useRef<PlaitBoard | null>(null);
  const colorMode = snapshot.theme?.themeColorMode ?? ThemeColorMode.default;

  useEffect(() => {
    const element = container.current;
    if (!element) return;
    let reported = false;
    let frame = 0;
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        if (!board.current || element.clientWidth <= 32 || element.clientHeight <= 32) return;
        try {
          BoardTransforms.fitViewport(board.current);
          if (!reported) onRendered(true);
        } catch {
          onRendered(false);
        }
        reported = true;
      });
    });
    observer.observe(element);
    return () => {
      observer.disconnect();
      cancelAnimationFrame(frame);
      board.current = null;
    };
  }, [onRendered]);

  return (
    <div
      className={`drawnix nemo-canvas-preview theme--${colorMode}`}
      ref={container}
      inert
      style={{ width: '100vw', height: '100vh', pointerEvents: 'none', overflow: 'hidden' }}
    >
      <Wrapper value={snapshot.elements} theme={snapshot.theme} options={previewOptions} plugins={previewPlugins}>
        <Board afterInit={(value) => { board.current = value; }} />
      </Wrapper>
    </div>
  );
}

function NemoCanvasPreview() {
  const [current, setCurrent] = useState<{
    revision: number;
    snapshot: CanvasSnapshot;
    onRendered: (ok: boolean) => void;
  } | null>(null);

  useEffect(() => {
    if (!window.qt?.webChannelTransport || !window.QWebChannel) return;
    new window.QWebChannel(window.qt.webChannelTransport, ({ objects }) => {
      const bridge = objects.nativePreview;
      bridge.snapshotChanged.connect((revision, serialized) => {
        if (!serialized) {
          setCurrent(null);
          return;
        }
        try {
          setCurrent({
            revision,
            snapshot: parseSnapshot(serialized),
            onRendered: (ok) => bridge.rendered(revision, ok),
          });
        } catch {
          setCurrent(null);
          bridge.rendered(revision, false);
        }
      });
      bridge.ready();
    });
  }, []);

  if (!current) return null;
  return (
    <PreviewErrorBoundary key={current.revision} onError={() => current.onRendered(false)}>
      <PreviewBoard snapshot={current.snapshot} onRendered={current.onRendered} />
    </PreviewErrorBoundary>
  );
}

const rootElement = document.getElementById('root');
if (!rootElement) {
  throw new Error('Drawnix root element is missing.');
}

const previewMode = new URLSearchParams(window.location.search).get('mode') === 'preview';
if (previewMode) document.body.style.margin = '0';
createRoot(rootElement).render(previewMode ? <NemoCanvasPreview /> : <NemoCanvas />);
