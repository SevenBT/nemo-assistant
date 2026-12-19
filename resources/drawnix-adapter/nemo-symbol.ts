import { Alignment, buildText } from '@plait/common';
import {
  createGroup,
  idCreator,
  RectangleClient,
  rotatePoints,
  setAngleForG,
  type PlaitBoard,
  type PlaitElement,
  type PlaitPlugin,
  type PlaitPluginElementContext,
  type Point,
} from '@plait/core';
import {
  BasicShapes,
  createGeometryElement,
  GeometryComponent,
  getStrokeColorByElement,
  getTextRectangle,
  PlaitDrawElement,
  SingleTextGenerator,
  type PlaitCommonGeometry,
  type PlaitGeometry,
  type PlaitImage,
  type PlaitText,
  type PlaitArrowLine,
} from '@plait/draw';

const SVG_NAMESPACE = 'http://www.w3.org/2000/svg';
const VECTOR_SIZE = 24;
const ICON_SIZE = 34;
const TEXT_PADDING = 4;

export const SYMBOL_WIDTH = 136;
export const SYMBOL_HEIGHT = 92;

export type NemoVector = { paths: string[] };

type SymbolDescriptor = { id: string; version?: number; vector?: NemoVector };

type SymbolMetadata = { id: string; version: number; vector?: NemoVector };

export function validateNemoVector(value: unknown): NemoVector | null {
  if (!value || typeof value !== 'object' || !('paths' in value)) return null;
  const { paths } = value;
  if (
    !Array.isArray(paths) || paths.length < 1 || paths.length > 64
    || paths.some((path) =>
      typeof path !== 'string' || path.length > 4096
      || !/^\s*[Mm][\dMmLlHhVvCcSsQqTtAaZzEe .,+\s-]+$/.test(path)
    )
    || paths.reduce((length, path) => length + path.length, 0) > 16000
  ) return null;
  return { paths };
}

export function makeSymbolMetadata(descriptor: SymbolDescriptor): SymbolMetadata {
  const vector = validateNemoVector(descriptor.vector);
  return {
    id: descriptor.id,
    version: descriptor.version ?? 1,
    ...(vector ? { vector } : {}),
  };
}

function readSymbolMetadata(element: PlaitElement): SymbolMetadata | null {
  const value = element.nemoSymbol;
  if (
    !value || typeof value.id !== 'string' || !/^[a-z0-9][a-z0-9._-]{0,119}$/i.test(value.id)
    || !Number.isInteger(value.version) || value.version < 1
  ) return null;
  return makeSymbolMetadata(value);
}

export function makeSymbol(
  _board: PlaitBoard,
  descriptor: SymbolDescriptor,
  text: string,
  [x, y]: Point,
): PlaitGeometry {
  const element = createGeometryElement(
    BasicShapes.roundRectangle,
    [[x, y], [x + SYMBOL_WIDTH, y + SYMBOL_HEIGHT]],
    text,
    { strokeWidth: 1.5 },
  );
  element.nemoSymbol = makeSymbolMetadata(descriptor);
  return element;
}

function appearance(element: PlaitGeometry, text: RectangleClient) {
  const rect = RectangleClient.getRectangleByPoints(element.points);
  const width = Math.max(0, rect.width);
  const height = Math.max(0, rect.height);
  const textHeight = Math.max(0, text.height);
  const hasText = textHeight > 0;
  const visibleTextHeight = Math.min(textHeight, Math.max(0, height - 10));
  const gap = hasText ? 7 : 0;
  const padding = Math.min(8, height / 8, width / 8);
  const size = Math.max(0, Math.min(ICON_SIZE, width - 2 * padding, height - visibleTextHeight - gap - 2 * padding));
  const contentHeight = size + gap + visibleTextHeight;
  const top = rect.y + (height - contentHeight) / 2;
  return {
    center: RectangleClient.getCenterPoint(rect),
    icon: { x: rect.x + (width - size) / 2, y: top, width: size, height: size },
    text: { ...text, y: top + size + gap },
  };
}

function strokeColor(board: PlaitBoard | undefined, element: PlaitGeometry): string {
  const candidate = (board && getStrokeColorByElement(board, element)) || element.strokeColor || '';
  return /^#[0-9a-f]{3,8}$/i.test(candidate) ? candidate : '#44566c';
}

class NemoSymbolGeometry extends GeometryComponent {
  private glyph?: SVGGElement;

  override initializeTextManage() {
    super.initializeTextManage();
    const generator = this.textGenerator;
    if (generator instanceof SingleTextGenerator) {
      const nativeRectangle = generator.getRectangle.bind(generator);
      generator.getRectangle = (text) => {
        const rectangle = nativeRectangle(text);
        return readSymbolMetadata(this.element)?.vector
          ? appearance(this.element, rectangle).text
          : rectangle;
      };
    }
  }

  override initialize() {
    super.initialize();
    this.drawSymbol();
  }

  override onContextChanged(
    value: PlaitPluginElementContext<PlaitCommonGeometry, PlaitBoard>,
    previous: PlaitPluginElementContext<PlaitCommonGeometry, PlaitBoard>,
  ) {
    super.onContextChanged(value, previous);
    if (value.element !== previous.element || value.hasThemeChanged) this.drawSymbol();
  }

  private drawSymbol() {
    this.glyph?.remove();
    this.glyph = undefined;
    const element = this.element;
    const vector = readSymbolMetadata(element)?.vector;
    if (!vector || !PlaitDrawElement.isGeometry(element)) return;

    const { icon, center } = appearance(element, getTextRectangle(this.board, element));
    if (icon.width <= 0) return;

    const glyph = document.createElementNS(SVG_NAMESPACE, 'g');
    glyph.setAttribute('class', 'nemo-symbol-glyph');
    glyph.setAttribute('pointer-events', 'none');
    glyph.setAttribute('aria-hidden', 'true');
    if (element.angle) setAngleForG(glyph, center, element.angle);

    const drawing = document.createElementNS(SVG_NAMESPACE, 'g');
    drawing.setAttribute('transform', 'translate(' + icon.x + ' ' + icon.y + ') scale(' + icon.width / VECTOR_SIZE + ')');
    drawing.setAttribute('fill', 'none');
    drawing.setAttribute('stroke', strokeColor(this.board, element));
    drawing.setAttribute('stroke-width', '2');
    drawing.setAttribute('stroke-linecap', 'round');
    drawing.setAttribute('stroke-linejoin', 'round');
    for (const path of vector.paths) {
      const child = document.createElementNS(SVG_NAMESPACE, 'path');
      child.setAttribute('d', path);
      drawing.append(child);
    }
    glyph.append(drawing);
    const label = this.textGenerator instanceof SingleTextGenerator ? this.textGenerator.textManage?.g : null;
    const host = this.getElementG();
    host.insertBefore(glyph, label?.parentNode === host ? label : null);
    this.glyph = glyph;
  }
}

export const withNemoSymbols: PlaitPlugin = (board) => {
  const drawElement = board.drawElement;
  board.drawElement = (context) => {
    const component = drawElement(context);
    // A plain node can later acquire a symbol without changing its existing Plait component.
    return component === GeometryComponent ? NemoSymbolGeometry : component;
  };
  return board;
};

function rectanglePoints(
  rectangle: RectangleClient,
  center: Point,
  angle: number,
): [Point, Point] {
  const partCenter = RectangleClient.getCenterPoint(rectangle);
  const [x, y] = rotatePoints(partCenter, center, angle);
  return [
    [x - rectangle.width / 2, y - rectangle.height / 2],
    [x + rectangle.width / 2, y + rectangle.height / 2],
  ];
}

function iconDataUrl(vector: NemoVector, color: string) {
  const paths = vector.paths.map((path) => '<path d="' + path + '"/>').join('');
  const svg = '<svg xmlns="' + SVG_NAMESPACE + '" width="24" height="24" viewBox="0 0 24 24" '
    + 'fill="none" stroke="' + color + '" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    + paths + '</svg>';
  return 'data:image/svg+xml;base64,' + btoa(svg);
}

export function toCompatibleElements(elements: PlaitElement[], board?: PlaitBoard): PlaitElement[] {
  return elements.flatMap((source) => {
    const element = structuredClone(source);
    const relationLabel = typeof source.nemoRelationLabel === 'string' ? source.nemoRelationLabel : undefined;
    delete element.nemoSymbol;
    delete element.nemoRelationLabel;
    delete element.nemoGroupId;
    delete element.nemoRegion;
    delete element.nemoRegionTitle;
    if (source.children) element.children = toCompatibleElements(source.children, board);

    if (relationLabel && PlaitDrawElement.isArrowLine(source) && source.texts.length === 0) {
      (element as PlaitArrowLine).texts = [{ text: buildText(relationLabel), position: 0.5 }];
      return [element];
    }

    const symbol = readSymbolMetadata(source);
    if (!symbol?.vector || !PlaitDrawElement.isGeometry(source)) return [element];
    const geometry = element as PlaitGeometry;
    const rectangle = RectangleClient.getRectangleByPoints(geometry.points);
    const textRectangle = board ? getTextRectangle(board, source) : {
      x: rectangle.x + TEXT_PADDING,
      width: Math.max(0, rectangle.width - 2 * TEXT_PADDING),
      y: rectangle.y,
      height: 20,
    };
    const { icon, text, center } = appearance(geometry, textRectangle);
    if (icon.width <= 0) return [element];

    const angle = geometry.angle ?? 0;
    const group = createGroup(geometry.groupId);
    geometry.groupId = group.id;
    const image: PlaitImage = {
      id: idCreator(),
      type: 'image',
      points: rectanglePoints(icon, center, angle),
      url: iconDataUrl(symbol.vector, strokeColor(board, geometry)),
      angle,
      groupId: group.id,
      opacity: geometry.opacity,
    };
    if (!geometry.text) return [group, geometry, image];

    const label = createGeometryElement(
      BasicShapes.text,
      rectanglePoints({ ...text, x: text.x - TEXT_PADDING, width: text.width + 2 * TEXT_PADDING }, center, angle),
      geometry.text,
    ) as PlaitText;
    label.autoSize = false;
    label.angle = angle;
    label.groupId = group.id;
    label.opacity = geometry.opacity;
    geometry.text = buildText('', Alignment.center) as PlaitGeometry['text'];
    return [group, geometry, image, label];
  });
}
