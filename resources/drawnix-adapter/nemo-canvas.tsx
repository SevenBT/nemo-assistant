import { Component, useEffect, useRef, useState, type DragEvent, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { boardToImage, Drawnix, getBackgroundColor, saveAsPng } from '@drawnix/drawnix';
import {
  Alignment,
  buildText,
  StrokeStyle,
  withGroup,
} from '@plait/common';
import { Board, Wrapper } from '@plait-board/react-board';
import type { BoardChangeData } from '@plait-board/react-board';
import {
  BoardTransforms,
  addSelectedElement,
  clampZoomLevel,
  clearSelectedElement,
  findElements,
  getRectangleByElements,
  getSelectedElements,
  getViewportOrigination,
  PlaitBoard,
  PlaitHistoryBoard,
  PlaitGroupElement,
  RectangleClient,
  ThemeColorMode,
  toHostPoint,
  toViewBoxPoint,
  Transforms,
  WritableClipboardOperationType,
  type PlaitElement,
  type Point,
  type PlaitTheme,
  type Viewport,
} from '@plait/core';
import {
  ArrowLineMarkerType,
  ArrowLineShape,
  createArrowLineElement,
  createDefaultGeometry,
  DrawTransforms,
  getConnectionPoint,
  insertElement,
  PlaitDrawElement,
  withDraw,
  type PlaitArrowLine,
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
import { getSymbol, loadCatalog, localizedDiagram, type CatalogKind, type Diagram, type TemplateEntry } from './nemo-catalog';
import { CanvasLibraryPanel, LIBRARY_DRAG_TYPE } from './nemo-library-panel';
import { makeSymbol, makeSymbolMetadata, SYMBOL_HEIGHT, SYMBOL_WIDTH, toCompatibleElements, withNemoSymbols } from './nemo-symbol';

type EdgeProperties = {
  source_id?: string;
  target_id?: string;
  text?: string;
  arrow?: ArrowLineMarkerType;
  stroke?: string;
  stroke_width?: number;
  line_style?: StrokeStyle;
  shape?: ArrowLineShape;
};

type LayoutDirection = 'RIGHT' | 'DOWN' | 'LEFT' | 'UP';

type CanvasOperation =
  | { type: 'create_mindmap'; markdown: string }
  | { type: 'create_flowchart'; mermaid: string }
  | { type: 'create_library_diagram'; diagram: Diagram; mode?: 'append' | 'replace' }
  | { type: 'insert_symbol'; symbol_id: string; text?: string; x?: number; y?: number }
  | { type: 'replace_symbol'; id: string; symbol_id: string }
  | { type: 'insert_template'; template_id: string; x?: number; y?: number }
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
  | { type: 'resize'; id: string; width: number; height: number }
  | { type: 'set_style'; id: string; fill?: string; stroke?: string; opacity?: number; stroke_width?: number }
  | { type: 'delete' | 'delete_edge'; id: string }
  | ({ type: 'add_edge'; source_id: string; target_id: string } & EdgeProperties)
  | ({ type: 'update_edge' | 'reconnect'; id: string } & EdgeProperties)
  | { type: 'layout'; direction?: LayoutDirection };

type PreparedOperation =
  | { type: 'replace'; elements: PlaitElement[]; point: Point }
  | { type: 'insert_library'; elements: PlaitElement[]; replace: boolean; diagnostics: string[] }
  | { type: 'change_symbol'; id: string; metadata: ReturnType<typeof makeSymbolMetadata> }
  | { type: 'layout'; positions: Map<string, Point>; routes: Map<string, Point[]> }
  | Exclude<CanvasOperation, {
      type: 'create_mindmap' | 'create_flowchart' | 'layout' | 'create_library_diagram' |
        'insert_symbol' | 'replace_symbol' | 'insert_template';
    }>;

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
  requestImport(): void;
  createTemplateDocument(title: string, elements: string, callback: (created: boolean) => void): void;
  documentImportFinished(requestId: string, ok: boolean): void;
  documentChanged(snapshot: string): void;
  selectionChanged(elements: string): void;
  editorWindowResized: { connect(callback: () => void): void };
  aiOperationsApplied(result: string): void;
  documentImported: {
    connect(callback: (snapshot: string, requestId: string) => void): void;
  };
  exportPngRequested: {
    connect(callback: () => void): void;
  };
  thumbnailRequested: {
    connect(callback: (requestId: string, revision: number) => void): void;
  };
  thumbnailRendered(requestId: string, revision: number, thumbnail: string): void;
  aiOperationsRequested: {
    connect(callback: (operations: string) => void): void;
  };
  cancelAiOperationsRequested?: {
    connect(callback: (requestId: string) => void): void;
  };
  aiEditFinished: { connect(callback: (transactionId: string) => void): void };
};

type QWebChannelInstance = {
  objects: { nativeCanvas: NativeCanvasBridge };
};

declare global {
  interface Window {
    nemoCompatibleElements?: () => PlaitElement[];
    nemoConvertDiagram?: (kind: string, source: string) => Promise<{
      elements: PlaitElement[];
      thumbnail: string;
    }>;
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
const MAX_GENERATED_ELEMENTS = 500;

async function convertDiagram(kind: string, source: string): Promise<PlaitElement[]> {
  assertText(source, 'Diagram definition', MAX_DIAGRAM_LENGTH);
  let elements: PlaitElement[];
  if (kind === 'mindmap') {
    if (!/^\s*#/m.test(source) || /!?\[[^\]]*\]\([^)]*\)|<\/?[a-z]/i.test(source)) {
      throw new Error('Use a Markdown heading and plain-text outline for a mind map.');
    }
    const parser = await import('@plait-board/markdown-to-drawnix');
    const element = parser.parseMarkdownToDrawnix(source);
    element.points = [[0, 0]];
    elements = [element];
  } else if (kind === 'flowchart') {
    if (!/^\s*(?:flowchart|graph)\s+(?:TD|TB|BT|LR|RL)\b/i.test(source) ||
        /%%\s*\{|<\/?[a-z]|(?:^|[;\n])\s*(?:click|style|classDef|linkStyle)\b|@\{|\b(?:https?|data|javascript|file):/i.test(source)) {
      throw new Error('Use plain Mermaid flowchart syntax without HTML, links, images, or configuration.');
    }
    const parser = await import('@plait-board/mermaid-to-drawnix');
    const result = await parser.parseMermaidToDrawnix(source, {
      securityLevel: 'strict',
      maxEdges: MAX_GENERATED_ELEMENTS,
    });
    elements = result.elements;
  } else {
    throw new Error('The diagram type must be mindmap or flowchart.');
  }
  const flattened = allElements(elements);
  const ids = new Set(flattened.map((element) => element.id));
  if (!elements.length || flattened.length > MAX_GENERATED_ELEMENTS || ids.size !== flattened.length ||
      flattened.some((element) => !element.id ||
        !['mind', 'mindmap', 'mind_child', 'geometry', 'arrow-line', 'group'].includes(element.type) ||
        element.points?.some((point) => !point.every(Number.isFinite)))) {
    throw new Error('The conversion did not produce a valid editable diagram.');
  }
  normalizeMindTopics(elements);
  return elements;
}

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

function assertDimension(value: unknown) {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 20 || value > 2_000) {
    throw new Error('Width and height must be between 20 and 2000.');
  }
}

function assertColor(value: unknown) {
  if (value !== undefined && (typeof value !== 'string' || !/^#[0-9a-f]{6}$/i.test(value))) {
    throw new Error('Colors must be six-digit hexadecimal values.');
  }
}

function assertStrokeWidth(value: unknown) {
  if (value !== undefined && (typeof value !== 'number' || !Number.isFinite(value) || value < 0.1 || value > 20)) {
    throw new Error('Stroke width must be between 0.1 and 20.');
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
  if (type === 'create_library_diagram') {
    assertKeys(value, ['type', 'diagram', 'mode'], type);
    if (value.mode !== undefined && value.mode !== 'append' && value.mode !== 'replace') {
      throw new Error('The library diagram mode is invalid.');
    }
    return value as CanvasOperation;
  }
  if (type === 'insert_symbol' || type === 'insert_template') {
    assertKeys(value, type === 'insert_symbol' ? ['type', 'symbol_id', 'text', 'x', 'y'] :
      ['type', 'template_id', 'x', 'y'], type);
    assertId(type === 'insert_symbol' ? value.symbol_id : value.template_id);
    if (value.text !== undefined) assertText(value.text, 'Symbol label', 240);
    if (value.x !== undefined || value.y !== undefined) {
      assertCoordinate(value.x, 'Insertion X position');
      assertCoordinate(value.y, 'Insertion Y position');
    }
    return value as CanvasOperation;
  }
  if (type === 'replace_symbol') {
    assertKeys(value, ['type', 'id', 'symbol_id'], type);
    assertId(value.id);
    assertId(value.symbol_id);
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
    assertDimension(value.width);
    assertDimension(value.height);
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
  if (type === 'resize') {
    assertKeys(value, ['type', 'id', 'width', 'height'], type);
    assertId(value.id);
    assertDimension(value.width);
    assertDimension(value.height);
    return value as CanvasOperation;
  }
  if (type === 'set_style') {
    assertKeys(value, ['type', 'id', 'fill', 'stroke', 'opacity', 'stroke_width'], type);
    assertId(value.id);
    const properties = ['fill', 'stroke', 'opacity', 'stroke_width'].filter((key) => value[key] !== undefined);
    if (!properties.length) throw new Error('A style operation must include a style value.');
    assertColor(value.fill);
    assertColor(value.stroke);
    assertStrokeWidth(value.stroke_width);
    if (
      value.opacity !== undefined &&
      (typeof value.opacity !== 'number' || !Number.isFinite(value.opacity) || value.opacity < 0 || value.opacity > 1)
    ) {
      throw new Error('Opacity must be between 0 and 1.');
    }
    return value as CanvasOperation;
  }
  if (type === 'add_edge' || type === 'update_edge' || type === 'reconnect') {
    const fields = ['source_id', 'target_id', 'text', 'arrow', 'stroke', 'stroke_width', 'line_style', 'shape'];
    assertKeys(value, type === 'add_edge' ? ['type', ...fields] : ['type', 'id', ...fields], type);
    if (type !== 'add_edge') {
      assertId(value.id);
      if (!fields.some((field) => value[field] !== undefined)) throw new Error('An edge update needs a property.');
    }
    if (type === 'add_edge' || value.source_id !== undefined) assertId(value.source_id);
    if (type === 'add_edge' || value.target_id !== undefined) assertId(value.target_id);
    if (value.text !== undefined && value.text !== '') assertText(value.text, 'Edge label');
    if (value.arrow !== undefined && !Object.values(ArrowLineMarkerType).includes(value.arrow as ArrowLineMarkerType)) {
      throw new Error('The edge marker is not supported.');
    }
    if (value.line_style !== undefined && !Object.values(StrokeStyle).includes(value.line_style as StrokeStyle)) {
      throw new Error('The edge stroke style is not supported.');
    }
    if (value.shape !== undefined && !Object.values(ArrowLineShape).includes(value.shape as ArrowLineShape)) {
      throw new Error('The edge shape is not supported.');
    }
    assertColor(value.stroke);
    assertStrokeWidth(value.stroke_width);
    return value as CanvasOperation;
  }
  if (type === 'delete' || type === 'delete_edge') {
    assertKeys(value, ['type', 'id'], type);
    assertId(value.id);
    return value as CanvasOperation;
  }
  if (type === 'layout') {
    assertKeys(value, ['type', 'direction'], type);
    if (value.direction !== undefined && !['RIGHT', 'DOWN', 'LEFT', 'UP'].includes(value.direction as string)) {
      throw new Error('The layout direction is not supported.');
    }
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
  if (typeof element.nemoRelationLabel === 'string') {
    summary.relation_label = element.nemoRelationLabel.slice(0, MAX_TEXT_LENGTH);
  }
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

function libraryPlacement(board: PlaitBoard, width: number, height: number, replacing = false): Point {
  const [cx, cy] = centerPoint(board);
  const container = PlaitBoard.getBoardContainer(board);
  const panel = container.closest('.drawnix')?.querySelector('.nemo-library-panel');
  const bounds = container.getBoundingClientRect();
  const inset = panel ? Math.max(0, Math.min(panel.getBoundingClientRect().right - bounds.left, bounds.width - 80)) : 0;
  const center: Point = [cx + inset / (2 * (board.viewport.zoom || 1)) - width / 2, cy - height / 2];
  if (replacing) return center;
  const occupied = board.children.filter((element) => element.points?.length && !PlaitDrawElement.isArrowLine(element))
    .map((element) => board.getRectangle(element) ?? RectangleClient.getRectangleByPoints(element.points as Point[]));
  const isFree = ([x, y]: Point) => occupied.every((box) =>
    x + width + 20 < box.x || x > box.x + box.width + 20 ||
    y + height + 20 < box.y || y > box.y + box.height + 20);
  const offsets: Point[] = [[0, 0], [1, 0], [0, 1], [-1, 0], [0, -1], [1, 1], [-1, 1], [-1, -1], [1, -1]];
  for (const [dx, dy] of offsets) {
    const point: Point = [center[0] + dx * (width + 36), center[1] + dy * (height + 36)];
    if (isFree(point)) return point;
  }
  return [Math.max(...occupied.map((box) => box.x + box.width)) + 40, center[1]];
}

async function prepareOperation(
  board: PlaitBoard, operation: CanvasOperation, signal: AbortSignal
): Promise<PreparedOperation> {
  if (operation.type === 'layout') {
    const { layoutCanvas } = await import('./nemo-layout');
    return { type: 'layout', ...await layoutCanvas(board, operation.direction ?? 'RIGHT', signal) };
  }
  if (operation.type === 'create_mindmap' || operation.type === 'create_flowchart') {
    const mindMap = operation.type === 'create_mindmap';
    const elements = await convertDiagram(
      mindMap ? 'mindmap' : 'flowchart', mindMap ? operation.markdown : operation.mermaid
    );
    const center = centerPoint(board);
    if (mindMap) return { type: 'replace', elements, point: center };
    const bounds = RectangleClient.getBoundingRectangle(
      elements.filter((element) => !PlaitGroupElement.isGroup(element))
        .map((element) => RectangleClient.getRectangleByPoints(element.points as Point[]))
    );
    return { type: 'replace', elements, point: [center[0] - bounds.width / 2, center[1] - bounds.height / 2] };
  }
  if (operation.type === 'insert_symbol' || operation.type === 'replace_symbol') {
    const { entry, descriptor } = await getSymbol(operation.symbol_id);
    if (operation.type === 'replace_symbol') {
      return { type: 'change_symbol', id: operation.id, metadata: makeSymbolMetadata(descriptor) };
    }
    const point: Point = operation.x !== undefined && operation.y !== undefined
      ? [operation.x, operation.y] : libraryPlacement(board, SYMBOL_WIDTH, SYMBOL_HEIGHT);
    const element = makeSymbol(board, descriptor, operation.text ?? entry[initialLanguage], point);
    return { type: 'insert_library', elements: [element], replace: false, diagnostics: [] };
  }
  if (operation.type === 'insert_template' || operation.type === 'create_library_diagram') {
    const { compileLibraryDiagram, validateLibraryDiagram } = await import('./nemo-diagram');
    let definition: Diagram;
    if (operation.type === 'insert_template') {
      const entry = (await loadCatalog()).templates.find(({ id }) => id === operation.template_id);
      if (!entry) throw new Error(`Unknown template: ${operation.template_id}`);
      definition = localizedDiagram(entry.diagram, initialLanguage);
    } else {
      definition = operation.diagram;
    }
    const { elements, bounds, diagnostics } = await compileLibraryDiagram(board, validateLibraryDiagram(definition), signal);
    const replace = operation.type === 'create_library_diagram' && operation.mode === 'replace';
    const point: Point = operation.type === 'insert_template' && operation.x !== undefined && operation.y !== undefined
      ? [operation.x, operation.y] : libraryPlacement(board, bounds.width, bounds.height, replace);
    const [dx, dy] = [point[0] - bounds.x, point[1] - bounds.y];
    for (const element of elements) {
      if (!element.points) continue;
      element.points = (element.points as Point[]).map(([x, y]): Point => [x + dx, y + dy]);
      if (element.points.some((position: Point) => position.some((coordinate) => Math.abs(coordinate) > MAX_COORDINATE))) {
        throw new Error('The resulting coordinates are outside the supported range.');
      }
    }
    return { type: 'insert_library', elements, replace, diagnostics };
  }
  return operation;
}

function translateElement(board: PlaitBoard, element: PlaitElement, path: number[], [x, y]: Point) {
  if (!element.points?.length || element.type === 'mind_child') {
    throw new Error('This element is positioned by its parent layout.');
  }
  const bounds = RectangleClient.getRectangleByPoints(element.points as Point[]);
  const points = (element.points as Point[]).map(([px, py]): Point => [px + x - bounds.x, py + y - bounds.y]);
  if (points.some((point) => point.some((coordinate) => Math.abs(coordinate) > MAX_COORDINATE))) {
    throw new Error('The resulting coordinates are outside the supported range.');
  }
  Transforms.setNode(board, { points }, path);
}

function edgeGeometry(board: PlaitBoard, id: string): PlaitGeometry {
  const element = findElement(board, id);
  if (!element || !PlaitDrawElement.isGeometry(element) || !element.points?.length) {
    throw new Error(`The edge endpoint must be a shape: ${id}`);
  }
  return element;
}

function edgeEnd(element: PlaitGeometry, toward: Point, marker: ArrowLineMarkerType, selfLoop = false) {
  const bounds = RectangleClient.getRectangleByPoints(element.points);
  const dx = toward[0] - (bounds.x + bounds.width / 2);
  const dy = toward[1] - (bounds.y + bounds.height / 2);
  const connection: Point = selfLoop ? [0.5, 0] : Math.abs(dx) >= Math.abs(dy)
    ? [dx < 0 ? 0 : 1, 0.5]
    : [0.5, dy < 0 ? 0 : 1];
  return { boundId: element.id, connection, marker };
}

function elementCenter(element: PlaitGeometry): Point {
  const bounds = RectangleClient.getRectangleByPoints(element.points);
  return [bounds.x + bounds.width / 2, bounds.y + bounds.height / 2];
}

function updateEdge(board: PlaitBoard, changes: EdgeProperties, edge?: PlaitArrowLine, path?: number[]) {
  const properties: Partial<PlaitArrowLine> = {};
  if (changes.shape !== undefined) properties.shape = changes.shape;
  if (changes.text !== undefined) {
    properties.texts = changes.text ? [{ text: buildText(changes.text), position: 0.5 }] : [];
    properties.nemoRelationLabel = changes.text || undefined;
  }
  if (changes.stroke !== undefined) properties.strokeColor = changes.stroke;
  if (changes.stroke_width !== undefined) properties.strokeWidth = changes.stroke_width;
  if (changes.line_style !== undefined) properties.strokeStyle = changes.line_style;
  if (changes.arrow !== undefined && edge) properties.target = { ...edge.target, marker: changes.arrow };

  const shapeChanged = Boolean(edge && changes.shape && edge.shape !== changes.shape);
  const source = changes.source_id
    ? edgeGeometry(board, changes.source_id)
    : shapeChanged && edge?.source.boundId ? edgeGeometry(board, edge.source.boundId) : undefined;
  const target = changes.target_id
    ? edgeGeometry(board, changes.target_id)
    : shapeChanged && edge?.target.boundId ? edgeGeometry(board, edge.target.boundId) : undefined;
  const resolvedSource = source ?? (edge?.source.boundId ? edgeGeometry(board, edge.source.boundId) : undefined);
  const resolvedTarget = target ?? (edge?.target.boundId ? edgeGeometry(board, edge.target.boundId) : undefined);
  const sourcePoint = resolvedSource ? elementCenter(resolvedSource) : edge?.points[0];
  const targetPoint = resolvedTarget ? elementCenter(resolvedTarget) : edge?.points.at(-1);
  if (!sourcePoint || !targetPoint) throw new Error('Both edge endpoints are required.');

  const nextSource = source
    ? edgeEnd(source, targetPoint, edge?.source.marker ?? ArrowLineMarkerType.none)
    : edge?.source;
  const nextTarget = target
    ? edgeEnd(target, sourcePoint, changes.arrow ?? edge?.target.marker ?? ArrowLineMarkerType.arrow,
        resolvedSource?.id === target.id)
    : properties.target ?? edge?.target;
  if (!nextSource || !nextTarget) throw new Error('Both edge endpoints are required.');
  if (source || target || shapeChanged) {
    properties.source = nextSource;
    properties.target = nextTarget;
    properties.points = [
      resolvedSource && nextSource.connection ? getConnectionPoint(resolvedSource, nextSource.connection) : sourcePoint,
      resolvedTarget && nextTarget.connection ? getConnectionPoint(resolvedTarget, nextTarget.connection) : targetPoint,
    ];
  }
  if (edge && path) {
    Transforms.setNode(board, properties, path);
  } else {
    const line = createArrowLineElement(
      changes.shape ?? ArrowLineShape.straight, [sourcePoint, targetPoint], nextSource, nextTarget
    );
    insertElement(board, { ...line, ...properties });
  }
}

function deleteElementWithEdges(board: PlaitBoard, element: PlaitElement) {
  const ids = new Set(allElements([element]).map((child) => child.id));
  const edges = board.children.filter(PlaitDrawElement.isArrowLine).filter((edge) =>
    (edge.source.boundId && ids.has(edge.source.boundId)) || (edge.target.boundId && ids.has(edge.target.boundId))
  );
  for (const edge of edges) {
    const path = findElementPath(board, edge.id);
    if (path) Transforms.removeNode(board, path);
  }
  const path = findElementPath(board, element.id);
  if (path) Transforms.removeNode(board, path);
}

function applyMindChildren(board: PlaitBoard, parentId: string, texts: string[]) {
  const parentPath = findElementPath(board, parentId);
  let parent = findElement(board, parentId);
  if (!parent || !parentPath || !MindElement.isMindElement(board, parent)) {
    throw new Error('The target mind map node no longer exists.');
  }
  if (parent.isCollapsed) {
    Transforms.setNode(board, { isCollapsed: false }, parentPath);
    parent = findElement(board, parentId);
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
  const children = texts.map((text) => createMindElement(
    text,
    inheritedAttributes as Parameters<typeof createMindElement>[1]
  ));
  console.info('[nemo-canvas] ' + JSON.stringify({
    event: 'mind_child_batch',
    parentId,
    parentPath,
    existingChildCount: parent.children?.length ?? 0,
    requestedChildCount: children.length,
  }));
  MindTransforms.insertNodes(board, children, findNewChildNodePath(board, parent));
}

function applyOperation(
  board: PlaitBoard,
  operation: PreparedOperation,
  initialElementIds: ReadonlySet<string>,
) {
  if (operation.type === 'insert_library') {
    clearSelectedElement(board);
    if (operation.replace) {
      for (let index = board.children.length - 1; index >= 0; index -= 1) Transforms.removeNode(board, [index]);
    }
    for (const element of operation.elements) Transforms.insertNode(board, element, [board.children.length]);
    return;
  }
  if (operation.type === 'change_symbol') {
    const element = findElement(board, operation.id);
    const path = findElementPath(board, operation.id);
    if (!element || !path || !PlaitDrawElement.isGeometry(element) || !element.nemoSymbol) {
      throw new Error(`The target is not a library symbol: ${operation.id}`);
    }
    Transforms.setNode(board, { nemoSymbol: operation.metadata }, path);
    return;
  }
  if (operation.type === 'replace') {
    clearSelectedElement(board);
    for (let index = board.children.length - 1; index >= 0; index -= 1) {
      Transforms.removeNode(board, [index]);
    }
    board.insertFragment({ elements: operation.elements }, operation.point, WritableClipboardOperationType.paste);
    return;
  }
  if (operation.type === 'layout') {
    for (const [id, position] of operation.positions) {
      const element = findElement(board, id);
      const path = findElementPath(board, id);
      if (element && path) translateElement(board, element, path, position);
    }
    for (const [id, points] of operation.routes) {
      const path = findElementPath(board, id);
      if (path) Transforms.setNode(board, { points }, path);
    }
    return;
  }
  if (operation.type === 'add_edge') {
    updateEdge(board, operation);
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
    applyMindChildren(board, operation.parent_id, [operation.text]);
    return;
  }

  const element = findElement(board, operation.id);
  const path = findElementPath(board, operation.id);
  if (!element || !path) {
    if (
      (operation.type === 'delete' || operation.type === 'delete_edge') &&
      initialElementIds.has(operation.id)
    ) {
      // Deleting a parent also removes its descendants and attached edges.
      return;
    }
    throw new Error(`The target element no longer exists: ${operation.id}`);
  }
  const mindElement = MindElement.isMindElement(board, element);
  if (operation.type === 'update_text') {
    if (mindElement) {
      MindTransforms.setTopic(board, element, buildText(operation.text));
    } else if (PlaitDrawElement.isGeometry(element) && element.text) {
      Transforms.setNode(board, { text: buildText(operation.text, Alignment.center) }, path);
    } else {
      throw new Error('This element does not support text changes.');
    }
    return;
  }
  if (operation.type === 'move') {
    if (PlaitDrawElement.isArrowLine(element)) throw new Error('Use update_edge to change a connection.');
    translateElement(board, element, path, [operation.x, operation.y]);
    return;
  }
  if (operation.type === 'resize') {
    if (mindElement) {
      MindTransforms.setNodeManualWidth(board, element, operation.width);
    } else if (PlaitDrawElement.isGeometry(element) && element.points?.length === 2) {
      const bounds = RectangleClient.getRectangleByPoints(element.points);
      const points = [[bounds.x, bounds.y], [bounds.x + operation.width, bounds.y + operation.height]];
      if (points.some((point) => point.some((coordinate) => Math.abs(coordinate) > MAX_COORDINATE))) {
        throw new Error('The resized shape exceeds the supported coordinate range.');
      }
      Transforms.setNode(board, { points }, path);
    } else {
      throw new Error('This element does not support resizing.');
    }
    return;
  }
  if (operation.type === 'set_style') {
    if (!mindElement && !PlaitDrawElement.isGeometry(element)) {
      throw new Error('This element does not support node styles.');
    }
    if (mindElement && operation.opacity !== undefined) {
      throw new Error('Mind map nodes do not support custom opacity.');
    }
    const properties: Record<string, unknown> = {};
    if (operation.fill !== undefined) properties.fill = operation.fill;
    if (operation.stroke !== undefined) properties.strokeColor = operation.stroke;
    if (operation.opacity !== undefined) properties.opacity = operation.opacity;
    if (operation.stroke_width !== undefined) properties.strokeWidth = operation.stroke_width;
    Transforms.setNode(board, properties, path);
    return;
  }
  if (operation.type === 'update_edge' || operation.type === 'reconnect' || operation.type === 'delete_edge') {
    if (!PlaitDrawElement.isArrowLine(element)) throw new Error('The element is not a connection.');
    if (operation.type === 'delete_edge') Transforms.removeNode(board, path);
    else updateEdge(board, operation, element, path);
    return;
  }
  if (operation.type === 'delete') deleteElementWithEdges(board, element);
}

function replaceImportedDocument(board: PlaitBoard, imported: CanvasSnapshot) {
  const nextTheme = imported.theme ?? { themeColorMode: ThemeColorMode.default };
  const elementsChanged = JSON.stringify(imported.elements) !== JSON.stringify(board.children);
  const themeChanged = JSON.stringify(nextTheme) !== JSON.stringify(board.theme);
  if (!elementsChanged && !themeChanged) return;

  const previousUndos = [...board.history.undos];
  const previousRedos = [...board.history.redos];
  let appliedError: unknown;
  try {
    PlaitHistoryBoard.withNewBatch(board, () => {
      try {
        if (elementsChanged) {
          clearSelectedElement(board);
          for (let index = board.children.length - 1; index >= 0; index -= 1) {
            Transforms.removeNode(board, [index]);
          }
          imported.elements.forEach((element, index) => Transforms.insertNode(board, element, [index]));
        }
        if (themeChanged) {
          board.apply({ type: 'set_theme', properties: board.theme, newProperties: nextTheme });
        }
      } catch (error) {
        appliedError = error;
      }
    });
    if (appliedError) throw appliedError;
  } catch (error) {
    if (board.history.undos.at(-1) !== previousUndos.at(-1)) board.undo();
    board.history.undos = previousUndos;
    board.history.redos = previousRedos;
    throw error;
  }
}

function observeManualEditing(board: PlaitBoard) {
  const host = PlaitBoard.getBoardContainer(board);
  const { apply, undo, redo } = board;
  const events = new AbortController();
  let pointer: number | undefined;
  let transaction: string | undefined;
  let trusted = false;
  let originalReadonly = board.options.readonly;
  const endPointer = (event: PointerEvent) => {
    if (pointer === event.pointerId) pointer = undefined;
  };
  const options = { capture: true, signal: events.signal };
  host.addEventListener('pointerdown', (event) => {
    if (event.isPrimary && event.button === 0) pointer = event.pointerId;
  }, options);
  window.addEventListener('pointerup', endPointer, options);
  window.addEventListener('pointercancel', endPointer, options);
  window.addEventListener('blur', () => { pointer = undefined; }, options);

  board.apply = (operation) => {
    if (!transaction || trusted || operation.type === 'set_viewport' || operation.type === 'set_selection') {
      apply(operation);
    }
  };
  board.undo = () => { if (!transaction || trusted) undo(); };
  board.redo = () => { if (!transaction || trusted) redo(); };

  return {
    get locked() { return transaction !== undefined; },
    async waitForGesture(signal: AbortSignal) {
      while (!transaction && (pointer !== undefined || PlaitBoard.hasBeenTextEditing(board))) {
        signal.throwIfAborted();
        await new Promise<void>((resolve) => window.setTimeout(resolve, 25));
      }
      signal.throwIfAborted();
    },
    lock(id: string) {
      if (transaction === id) return;
      if (transaction !== undefined) throw new Error('A different AI edit is still active.');
      originalReadonly = board.options.readonly;
      transaction = id;
      board.options.readonly = true;
      host.dataset.nemoAiEditing = 'true';
    },
    unlock(id: string) {
      if (transaction !== id) return;
      transaction = undefined;
      board.options.readonly = originalReadonly;
      delete host.dataset.nemoAiEditing;
    },
    applyFromAi<T>(write: () => T): T {
      trusted = true;
      try {
        return write();
      } finally {
        trusted = false;
      }
    },
    dispose() {
      events.abort();
      if (transaction !== undefined) this.unlock(transaction);
      board.apply = apply;
      board.undo = undo;
      board.redo = redo;
    },
  };
}

async function applyAiOperations(
  bridge: NativeCanvasBridge,
  getBoard: () => PlaitBoard | null,
  publishSnapshot: (board: PlaitBoard) => CanvasSnapshot,
  serializedOperations: string,
  activeOperations: Map<string, AbortController>,
  historyTransactions: WeakMap<PlaitBoard, { id: string; revision: number; batch: PlaitBoard['history']['undos'][number] }>,
  getEditLock: () => ReturnType<typeof observeManualEditing> | null,
) {
  let requestId: string | undefined;
  let transactionId: string | undefined;
  let expectedElementRevision: number | undefined;
  let errorCode = 'invalid_operation';
  let operationCount = 0;
  let failedOperationIndex: number | undefined;
  let failedOperationType: string | undefined;
  let failedOperationId: string | undefined;
  let failedParentId: string | undefined;
  const controller = new AbortController();
  try {
    const payload = JSON.parse(serializedOperations) as {
      requestId?: unknown;
      expectedElementRevision?: unknown;
      transactionId?: unknown;
      lockManualEdits?: unknown;
      operations?: unknown;
    };
    requestId = typeof payload?.requestId === 'string' ? payload.requestId : undefined;
    if (requestId) {
      if (activeOperations.has(requestId)) throw new Error('An operation with this request ID is already active.');
      activeOperations.set(requestId, controller);
    }
    transactionId = typeof payload?.transactionId === 'string' ? payload.transactionId : undefined;
    const requestedRevision = payload?.expectedElementRevision;
    if (
      requestedRevision !== undefined &&
      (!Number.isSafeInteger(requestedRevision) || (requestedRevision as number) < 0)
    ) {
      throw new Error('The expected canvas revision is invalid.');
    }
    expectedElementRevision = requestedRevision as number | undefined;
    const board = getBoard();
    if (!board) throw new Error('The canvas is not ready.');
    const initialSnapshot = publishSnapshot(board);
    if (
      expectedElementRevision !== undefined &&
      expectedElementRevision !== initialSnapshot.elementRevision
    ) {
      errorCode = 'stale_revision';
      throw new Error('The canvas changed while preparing AI changes. Please retry.');
    }
    if (!payload || !Array.isArray(payload.operations) || payload.operations.length === 0 || payload.operations.length > MAX_OPERATIONS) {
      throw new Error(`An AI response must contain 1 to ${MAX_OPERATIONS} operations.`);
    }
    const operations = payload.operations.map(validateOperation);
    operationCount = operations.length;
    if (operations.length !== 1 && operations.some((operation) =>
      ['create_mindmap', 'create_flowchart', 'create_library_diagram', 'layout'].includes(operation.type)
    )) {
      throw new Error('Diagram creation and full layout each require their own batch.');
    }
    const children = board.children;
    const prepared = await Promise.all(
      operations.map((operation) => prepareOperation(board, operation, controller.signal))
    );
    const editLock = getEditLock();
    if (payload.lockManualEdits && editLock) await editLock.waitForGesture(controller.signal);
    controller.signal.throwIfAborted();
    if (getBoard() !== board) {
      errorCode = 'stale_revision';
      throw new Error('The canvas changed while preparing AI changes. Please retry.');
    }
    if (
      board.children !== children ||
      publishSnapshot(board).elementRevision !== initialSnapshot.elementRevision
    ) {
      errorCode = 'stale_revision';
      throw new Error('The canvas changed while preparing AI changes. Please retry.');
    }
    const initialElementIds = new Set(allElements(board.children).map((element) => element.id));
    for (let index = 0; index < prepared.length; index += 1) {
      const operation = prepared[index];
      if (operation.type !== 'delete' && operation.type !== 'delete_edge') continue;
      failedOperationIndex = index;
      failedOperationType = operation.type;
      failedOperationId = operation.id;
      const target = findElement(board, operation.id);
      if (!target || !initialElementIds.has(operation.id)) {
        throw new Error(`The target element no longer exists: ${operation.id}`);
      }
      if (operation.type === 'delete_edge' && !PlaitDrawElement.isArrowLine(target)) {
        throw new Error('The element is not a connection.');
      }
    }
    failedOperationIndex = undefined;
    failedOperationType = undefined;
    failedOperationId = undefined;
    const previousUndos = [...board.history.undos];
    const previousRedos = [...board.history.redos];
    let applyError: unknown;
    let failed = false;
    const write = () => PlaitHistoryBoard.withNewBatch(board, () => {
      for (let index = 0; index < prepared.length;) {
        const operation = prepared[index];
        failedOperationIndex = index;
        failedOperationType = operation.type;
        failedOperationId = 'id' in operation ? operation.id : undefined;
        failedParentId = operation.type === 'add_mind_child' ? operation.parent_id : undefined;
        try {
          if (operation.type === 'add_mind_child') {
            const parentId = operation.parent_id;
            const texts = [operation.text];
            let next = index + 1;
            while (
              next < prepared.length &&
              prepared[next].type === 'add_mind_child' &&
              prepared[next].parent_id === parentId
            ) {
              texts.push((prepared[next] as Extract<PreparedOperation, { type: 'add_mind_child' }>).text);
              next += 1;
            }
            applyMindChildren(board, parentId, texts);
            index = next;
          } else {
            applyOperation(board, operation, initialElementIds);
            index += 1;
          }
        } catch (error) {
          applyError = error;
          failed = true;
          break;
        }
      }
    });
    const applyBatch = () => {
      write();
      if (failed) {
        if (board.history.undos.at(-1) !== previousUndos.at(-1)) board.undo();
        board.history.undos = previousUndos;
        board.history.redos = previousRedos;
        throw applyError;
      }
    };
    if (editLock) {
      const needsLock = payload.lockManualEdits === true && transactionId !== undefined && !editLock.locked;
      if (needsLock) editLock.lock(transactionId!);
      try {
        editLock.applyFromAi(applyBatch);
      } finally {
        // A rejected or unchanged first write should not lock the rest of the turn.
        if (needsLock && (failed || board.history.undos.at(-1) === previousUndos.at(-1))) {
          editLock.unlock(transactionId!);
        }
      }
    } else {
      applyBatch();
    }
    const snapshot = publishSnapshot(board);
    const newBatch = board.history.undos.at(-1);
    if (newBatch && newBatch !== previousUndos.at(-1)) {
      const previousTransaction = historyTransactions.get(board);
      if (transactionId && previousTransaction?.id === transactionId &&
          previousTransaction.revision === initialSnapshot.elementRevision &&
          previousTransaction.batch === previousUndos.at(-1)) {
        previousTransaction.batch.push(...newBatch);
        board.history.undos.pop();
        board.history.undos.push(previousTransaction.batch);
        previousTransaction.revision = snapshot.elementRevision!;
      } else if (transactionId) {
        historyTransactions.set(board, { id: transactionId, revision: snapshot.elementRevision!, batch: newBatch });
      } else {
        historyTransactions.delete(board);
      }
    }
    bridge.aiOperationsApplied(JSON.stringify({
      requestId, expectedElementRevision, ok: true, message: '',
      ...(prepared.some((operation) => operation.type === 'insert_library') ? {
        insertedIds: allElements(snapshot.elements).filter((element) => !initialElementIds.has(element.id))
          .map((element) => element.id).slice(0, 500),
        diagnostics: prepared.flatMap((operation) => operation.type === 'insert_library' ? operation.diagnostics : []).slice(0, 20),
      } : {}),
      manualEditLocked: editLock?.locked === true,
      elementRevision: snapshot.elementRevision,
      snapshot: { elements: snapshot.elements, viewport: snapshot.viewport ?? null, theme: snapshot.theme ?? null },
    }));
  } catch (error) {
    if (controller.signal.aborted) errorCode = 'cancelled';
    const message = error instanceof Error ? error.message : 'Could not apply the AI changes.';
    console.error('[nemo-canvas] ' + JSON.stringify({
      event: 'apply_failed',
      requestId,
      transactionId,
      expectedElementRevision,
      operationCount,
      failedOperationIndex,
      failedOperationType,
      failedOperationId,
      failedParentId,
      errorName: error instanceof Error ? error.name : 'unknown',
      errorCode,
    }));
    bridge.aiOperationsApplied(
      JSON.stringify({
        requestId, expectedElementRevision, ok: false, message, errorCode,
        operationCount, failedOperationIndex, failedOperationType,
        failedOperationId,
      })
    );
  } finally {
    if (requestId && activeOperations.get(requestId) === controller) activeOperations.delete(requestId);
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

async function renderThumbnail(board: PlaitBoard): Promise<string> {
  const elements = findElements(board, { match: () => true, recursion: () => true, isReverse: false });
  if (elements.length === 0) return '';
  const { width, height } = getRectangleByElements(board, elements, false);
  if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) return '';
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    return await Promise.race([
      boardToImage(board, {
        elements,
        ratio: Math.min(2, 900 / Math.max(width, height)),
        fillStyle: getBackgroundColor(board) || 'white',
      }).then((thumbnail) => thumbnail ?? ''),
      new Promise<string>((resolve) => { timer = setTimeout(() => resolve(''), 1000); }),
    ]);
  } catch {
    return '';
  } finally {
    clearTimeout(timer);
  }
}

function NemoCanvas() {
  const [snapshot, setSnapshot] = useState<CanvasSnapshot | null>(null);
  const [libraryBusy, setLibraryBusy] = useState(false);
  const [libraryError, setLibraryError] = useState('');
  const [selectedSymbol, setSelectedSymbol] = useState<string>();
  const libraryAction = useRef<AbortController | null>(null);
  const elementRevisionRef = useRef(0);
  const serializedElementsRef = useRef<string | null>(null);
  const boardRef = useRef<PlaitBoard | null>(null);
  const bridgeRef = useRef<NativeCanvasBridge | null>(null);
  const viewportRef = useRef<ReturnType<typeof observeEditorViewport> | null>(null);
  const editLock = useRef<ReturnType<typeof observeManualEditing> | null>(null);
  const activeOperations = useRef(new Map<string, AbortController>());
  const historyTransactions = useRef(new WeakMap<
    PlaitBoard, { id: string; revision: number; batch: PlaitBoard['history']['undos'][number] }
  >());

  function publishSnapshot(board: PlaitBoard, change?: BoardChangeData): CanvasSnapshot {
    const serializedElements = JSON.stringify(board.children);
    if (serializedElementsRef.current !== null && serializedElements !== serializedElementsRef.current) {
      elementRevisionRef.current += 1;
    }
    serializedElementsRef.current = serializedElements;
    const nextSnapshot: CanvasSnapshot = {
      elements: board.children,
      viewport: change ? viewportRef.current?.onChange(change) ?? board.viewport : board.viewport,
      theme: board.theme,
      elementRevision: elementRevisionRef.current,
    };
    bridgeRef.current?.documentChanged(JSON.stringify(nextSnapshot));
    return nextSnapshot;
  }

  function updateSelection(board: PlaitBoard) {
    const selected = getSelectedElements(board);
    setSelectedSymbol(selected.length === 1 && selected[0].nemoSymbol ? selected[0].id : undefined);
    if (bridgeRef.current) publishSelection(bridgeRef.current, board);
  }

  async function runLibraryAction(work: (board: PlaitBoard, signal: AbortSignal) => Promise<void>) {
    const board = boardRef.current;
    if (!board || libraryAction.current) return;
    setLibraryError('');
    if (editLock.current?.locked) {
      setLibraryError(initialLanguage === 'en' ? 'Wait for the current AI edit to finish.' : '请等待当前 AI 编辑完成。');
      return;
    }
    const controller = new AbortController();
    libraryAction.current = controller;
    setLibraryBusy(true);
    try {
      await work(board, controller.signal);
    } catch (error) {
      if (!controller.signal.aborted) {
        console.error('Canvas library action failed.', error);
        setLibraryError(initialLanguage === 'en'
          ? 'Could not add the library item. The existing drawing is unchanged.'
          : '素材操作失败。现有画布已保留。');
      }
    } finally {
      libraryAction.current = null;
      if (!controller.signal.aborted) setLibraryBusy(false);
    }
  }

  function writeLibraryItem(operation: CanvasOperation) {
    void runLibraryAction(async (board, signal) => {
      const children = board.children;
      const prepared = await prepareOperation(board, operation, signal);
      signal.throwIfAborted();
      if (boardRef.current !== board || board.children !== children || editLock.current?.locked) {
        throw new Error('The canvas changed while preparing the library item.');
      }
      const undos = [...board.history.undos];
      const redos = [...board.history.redos];
      try {
        PlaitHistoryBoard.withNewBatch(board, () => applyOperation(board, prepared, new Set()));
      } catch (error) {
        if (board.history.undos[board.history.undos.length - 1] !== undos[undos.length - 1]) board.undo();
        board.history.undos = undos;
        board.history.redos = redos;
        throw error;
      }
      if (prepared.type === 'insert_library' && prepared.elements.length === 1) {
        addSelectedElement(board, prepared.elements[0]);
      }
      publishSnapshot(board);
      updateSelection(board);
    });
  }

  function insertLibraryItem(kind: CatalogKind, id: string, point?: Point) {
    const coordinates = point ? { x: point[0], y: point[1] } : {};
    writeLibraryItem(kind === 'symbol' ? { type: 'insert_symbol', symbol_id: id, ...coordinates }
      : { type: 'insert_template', template_id: id, ...coordinates });
  }

  function createTemplateDocument(template: TemplateEntry) {
    void runLibraryAction(async (board, signal) => {
      const bridge = bridgeRef.current;
      if (!bridge) throw new Error('The Canvas host is unavailable.');
      const { compileLibraryDiagram, validateLibraryDiagram } = await import('./nemo-diagram');
      const { elements } = await compileLibraryDiagram(
        board, validateLibraryDiagram(localizedDiagram(template.diagram, initialLanguage)), signal,
      );
      signal.throwIfAborted();
      const saved = await new Promise<boolean>((resolve) => {
        bridge.createTemplateDocument(template[initialLanguage], JSON.stringify(elements), resolve);
      });
      if (!saved) throw new Error('The Canvas host could not save the new template document.');
    });
  }

  function handleLibraryDrop(event: DragEvent<HTMLDivElement>) {
    if (!event.dataTransfer.types.includes(LIBRARY_DRAG_TYPE)) return;
    event.preventDefault();
    event.stopPropagation();
    const board = boardRef.current;
    const id = event.dataTransfer.getData(LIBRARY_DRAG_TYPE);
    if (!board || !id || (event.target as HTMLElement).closest('.nemo-library')) return;
    const [x, y] = toViewBoxPoint(board, toHostPoint(board, event.clientX, event.clientY));
    insertLibraryItem('symbol', id, [x - SYMBOL_WIDTH / 2, y - SYMBOL_HEIGHT / 2]);
  }

  useEffect(() => {
    if (!window.qt?.webChannelTransport || !window.QWebChannel) {
      return;
    }

    new window.QWebChannel(window.qt.webChannelTransport, (channel) => {
      const bridge = channel.objects.nativeCanvas;
      bridgeRef.current = bridge;
      bridge.editorWindowResized.connect(() => viewportRef.current?.nativeResize());
      bridge.documentImported.connect((serialized, requestId) => {
        const board = boardRef.current;
        let ok = false;
        try {
          const importedSnapshot = parseSnapshot(serialized);
          if (!board || editLock.current?.locked) return;
          replaceImportedDocument(board, importedSnapshot);
          const viewport = importedSnapshot.viewport;
          if (viewport?.nemoViewMode === 'manual' && viewport.origination
              && typeof viewport.zoom === 'number' && Number.isFinite(viewport.zoom) && viewport.zoom > 0) {
            BoardTransforms.updateViewport(board, viewport.origination, viewport.zoom);
          } else {
            // Let Plait update the imported SVG bounds before fitting the board.
            window.requestAnimationFrame(() => {
              if (boardRef.current === board) editorFitActions.get(board)?.();
            });
          }
          publishSnapshot(board);
          publishSelection(bridge, board);
          ok = true;
        } catch (error) {
          console.error('Could not import the canvas document.', error);
        } finally {
          if (requestId) bridge.documentImportFinished(requestId, ok);
        }
      });
      bridge.exportPngRequested.connect(() => {
        if (boardRef.current) {
          saveAsPng(boardRef.current);
        }
      });
      bridge.thumbnailRequested.connect((requestId, revision) => {
        const board = boardRef.current;
        if (!board || elementRevisionRef.current !== revision) {
          bridge.thumbnailRendered(requestId, revision, '');
          return;
        }
        void renderThumbnail(board).then((thumbnail) => {
          const current = boardRef.current === board && elementRevisionRef.current === revision;
          bridge.thumbnailRendered(requestId, revision, current ? thumbnail : '');
        });
      });
      bridge.aiOperationsRequested.connect((serializedOperations) => {
        void applyAiOperations(
          bridge,
          () => boardRef.current,
          publishSnapshot,
          serializedOperations,
          activeOperations.current,
          historyTransactions.current,
          () => editLock.current,
        );
      });
      bridge.cancelAiOperationsRequested?.connect((requestId) => activeOperations.current.get(requestId)?.abort());
      bridge.aiEditFinished.connect((transactionId) => editLock.current?.unlock(transactionId));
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

  useEffect(() => () => {
    for (const controller of activeOperations.current.values()) controller.abort();
    libraryAction.current?.abort();
    delete window.nemoCompatibleElements;
    viewportRef.current?.dispose();
    editLock.current?.dispose();
    boardRef.current = null;
  }, []);

  if (!snapshot) {
    const loadingMessage = initialLanguage === 'en' ? 'Loading canvas…' : '正在加载画布…';
    return <div className="nemo-canvas-loading" role="status">{loadingMessage}</div>;
  }

  return (
    <div
      style={{ height: '100%', position: 'relative' }}
      onDragOverCapture={(event) => {
        if (event.dataTransfer.types.includes(LIBRARY_DRAG_TYPE)) event.preventDefault();
      }}
      onDropCapture={handleLibraryDrop}
    >
    <Drawnix
      value={snapshot.elements}
      viewport={snapshot.viewport?.nemoViewMode === 'manual' ? snapshot.viewport : undefined}
      theme={snapshot.theme}
      initialLanguage={initialLanguage}
      extraPlugins={editorPlugins}
      creationToolbarContent={
        <>
          <CanvasLibraryPanel
            language={initialLanguage}
            busy={libraryBusy}
            canReplace={Boolean(selectedSymbol)}
            onInsert={insertLibraryItem}
            onReplace={(id) => {
              if (selectedSymbol) writeLibraryItem({ type: 'replace_symbol', id: selectedSymbol, symbol_id: id });
            }}
            onCreate={createTemplateDocument}
          />
          {libraryError && <div className="nemo-library-error" role="alert">
            {libraryError}
            <button type="button" aria-label={initialLanguage === 'en' ? 'Dismiss' : '关闭提示'}
              onClick={() => setLibraryError('')}>×</button>
          </div>}
        </>
      }
      onOpenFile={() => {
        if (!editLock.current?.locked) bridgeRef.current?.requestImport();
      }}
      onChange={(change) => {
        if (boardRef.current) publishSnapshot(boardRef.current, change as BoardChangeData);
      }}
      onSelectionChange={() => {
        if (boardRef.current) updateSelection(boardRef.current);
      }}
      afterInit={(board) => {
        boardRef.current = board;
        window.nemoCompatibleElements = () => toCompatibleElements(board.children, board);
        editLock.current?.dispose();
        editLock.current = observeManualEditing(board);
        viewportRef.current?.dispose();
        viewportRef.current = observeEditorViewport(board, snapshot.viewport);
        publishSnapshot(board);
        if (bridgeRef.current) publishSelection(bridgeRef.current, board);
      }}
    />
    </div>
  );
}

const editorPlugins = [withNemoSymbols];
const previewPlugins = [withDraw, withGroup, withMind, withMindExtend, withCommonPlugin, withFreehand, withNemoSymbols];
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

async function convertDiagramWithThumbnail(kind: string, source: string, rootElement: HTMLElement) {
  const elements = await convertDiagram(kind, source);
  const root = createRoot(rootElement);
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const thumbnail = await new Promise<string>((resolve) => {
      timer = setTimeout(() => resolve(''), 1250);
      root.render(
        <PreviewErrorBoundary onError={() => resolve('')}>
          <div className="drawnix theme--default" inert style={{ width: 800, height: 600 }}>
            <Wrapper value={elements} options={previewOptions} plugins={previewPlugins}>
              <Board afterInit={(board) => { void renderThumbnail(board).then(resolve); }} />
            </Wrapper>
          </div>
        </PreviewErrorBoundary>
      );
    });
    return { elements, thumbnail };
  } finally {
    clearTimeout(timer);
    root.unmount();
  }
}

const rootElement = document.getElementById('root');
if (!rootElement) {
  throw new Error('Drawnix root element is missing.');
}

const mode = new URLSearchParams(window.location.search).get('mode');
if (mode === 'generate') {
  window.nemoConvertDiagram = (kind, source) => convertDiagramWithThumbnail(kind, source, rootElement);
} else {
  createRoot(rootElement).render(<NemoCanvas />);
}
