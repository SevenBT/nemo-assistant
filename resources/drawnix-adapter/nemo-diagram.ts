import { Alignment, buildText, DEFAULT_FONT_FAMILY, getElementSize, getPointOnPolyline } from '@plait/common';
import { createGroup, idCreator, RectangleClient, type PlaitBoard, type PlaitElement, type Point } from '@plait/core';
import {
  ArrowLineMarkerType, ArrowLineShape, BasicShapes, createArrowLineElement, createDefaultGeometry,
  getConnectionPoint, type PlaitGeometry,
} from '@plait/draw';
import { DEFAULT_FONT_SIZE } from '@plait/text-plugins';
import type { ElkExtendedEdge, ElkNode } from 'elkjs/lib/elk-api';
import { getSymbol, loadCatalog, type Diagram } from './nemo-catalog';
import { runLayout, stitchElkRoute } from './nemo-layout';
import { makeSymbol, SYMBOL_WIDTH, SYMBOL_HEIGHT } from './nemo-symbol';

type Bounds = { x: number; y: number; width: number; height: number };
type TextSize = { width: number; height: number };
type Layout = {
  bounds: Map<string, Bounds>;
  routes: Map<string, Point[]>;
  headings: Map<string, TextSize>;
  edgeLabels: Map<number, { center: Point; size: TextSize }>;
};
const ROOT_ID = ':canvas';
const MAX_GROUPS = 20;
const MAX_NODES = 100;
const MAX_EDGES = 200;
const accents: Record<string, string> = {
  architecture: '#518ac8', cloud: '#557fc3', network: '#418e92', process: '#8473b9', data: '#408e78',
};

function record(value: unknown, label: string): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(`Invalid ${label}.`);
  return value as Record<string, unknown>;
}

function identifier(value: unknown): asserts value is string {
  if (typeof value !== 'string' || !value.trim() || value.length > 120 || value === ROOT_ID) {
    throw new Error('A library diagram contains an invalid ID.');
  }
}

function labelText(value: unknown, optional = false) {
  if (optional && value === undefined) return;
  if (typeof value !== 'string' || value.length > 240 || (!optional && !value.trim())) {
    throw new Error('Diagram labels must be at most 240 characters.');
  }
}

export function validateLibraryDiagram(value: unknown): Diagram {
  const diagram = record(value, 'library diagram');
  identifier(diagram.category);
  if (diagram.direction !== undefined && diagram.direction !== 'RIGHT' && diagram.direction !== 'DOWN') {
    throw new Error('A library diagram must flow right or down.');
  }
  const groups = diagram.groups ?? [];
  if (!Array.isArray(groups) || groups.length > MAX_GROUPS ||
      !Array.isArray(diagram.nodes) || !diagram.nodes.length || diagram.nodes.length > MAX_NODES ||
      !Array.isArray(diagram.edges) || diagram.edges.length > MAX_EDGES) {
    throw new Error('A library diagram exceeds the limits for nodes, regions or connections.');
  }
  const parents = new Map<string, string | undefined>();
  for (const value of groups) {
    const { id, label, parent } = record(value, 'region');
    identifier(id);
    labelText(label);
    if (parent !== undefined) identifier(parent);
    if (parents.has(id)) throw new Error(`Duplicate diagram ID: ${id}`);
    parents.set(id, parent);
  }
  for (const [id, parent] of parents) {
    if (parent !== undefined && (!parents.has(parent) || parents.get(parent) !== undefined || parent === id)) {
      throw new Error(`Invalid region nesting: ${id}`);
    }
  }
  const ids = new Set<string>();
  for (const value of diagram.nodes) {
    const { id, label, group, symbol_id } = record(value, 'node');
    identifier(id);
    identifier(symbol_id);
    labelText(label);
    if (ids.has(id) || parents.has(id)) throw new Error(`Duplicate diagram ID: ${id}`);
    if (group !== undefined && (typeof group !== 'string' || !parents.has(group))) {
      throw new Error(`Unknown region for node: ${id}`);
    }
    ids.add(id);
  }
  for (const value of diagram.edges) {
    const { source, target, label } = record(value, 'connection');
    identifier(source);
    identifier(target);
    labelText(label, true);
    if (!ids.has(source) || !ids.has(target)) throw new Error('A connection refers to an unknown node.');
  }
  return diagram as unknown as Diagram;
}

const edgeKey = (index: number) => `:${index}`;
const outline = (box: Bounds): [Point, Point] => [[box.x, box.y], [box.x + box.width, box.y + box.height]];

function measureText(board: PlaitBoard, label: string, maxWidth = 10_000): TextSize {
  return getElementSize(board, buildText(label), {
    fontSize: DEFAULT_FONT_SIZE,
    fontFamily: DEFAULT_FONT_FAMILY,
  }, maxWidth);
}

function nodeSize(board: PlaitBoard, label: string): Bounds {
  const measured = measureText(board, label);
  const width = Math.min(340, Math.max(SYMBOL_WIDTH, Math.ceil(measured.width + 24)));
  const wrapped = measureText(board, label, Math.max(80, width - 24));
  return {
    x: 0,
    y: 0,
    width,
    height: Math.max(SYMBOL_HEIGHT, 34 + 7 + wrapped.height + 16),
  };
}

async function layoutDiagram(
  board: PlaitBoard, diagram: Diagram, signal: AbortSignal, sizes: Map<string, Bounds>,
  showEdgeLabel: boolean[],
): Promise<Layout> {
  // Prefix edge IDs independently of user node IDs. ELK can route a single graph
  // across regions when INCLUDE_CHILDREN is inherited from the root.
  const containers = new Map<string, ElkNode>();
  const headings = new Map((diagram.groups ?? []).map((region) => {
    const measured = measureText(board, region.label, 280);
    return [region.id, {
      width: Math.max(220, Math.min(340, Math.ceil(measured.width + 48))),
      height: Math.max(30, Math.ceil(measured.height)),
    }];
  }));
  const root: ElkNode = {
    id: ROOT_ID, children: [], edges: [],
    layoutOptions: {
      'elk.algorithm': 'layered', 'elk.hierarchyHandling': 'INCLUDE_CHILDREN',
      'elk.direction': diagram.direction ?? 'RIGHT', 'elk.edgeRouting': 'ORTHOGONAL',
      'elk.spacing.nodeNode': '42', 'elk.layered.spacing.nodeNodeBetweenLayers': '82',
      'elk.spacing.edgeNode': '22', 'elk.layered.spacing.edgeNodeBetweenLayers': '22',
    },
  };
  for (const region of diagram.groups ?? []) {
    const heading = headings.get(region.id)!;
    containers.set(region.id, {
      id: region.id, children: [], width: heading.width, height: Math.max(156, heading.height + 108),
      layoutOptions: {
        'elk.padding': `[top=${heading.height + 18},left=26,bottom=26,right=26]`,
        'elk.nodeSize.constraints': 'MINIMUM_SIZE',
        'elk.nodeSize.minimum': `(${heading.width}, ${Math.max(156, heading.height + 108)})`,
      },
    });
  }
  for (const region of diagram.groups ?? []) {
    (containers.get(region.parent ?? '') ?? root).children!.push(containers.get(region.id)!);
  }
  for (const node of diagram.nodes) {
    const { width, height } = sizes.get(node.id)!;
    (containers.get(node.group ?? '') ?? root).children!.push({ id: node.id, width, height });
  }
  const edgePrefix = ':'.repeat(121);
  diagram.edges.forEach((edge, index) => {
    const link: ElkExtendedEdge = { id: edgePrefix + edgeKey(index), sources: [edge.source], targets: [edge.target] };
    if (edge.label && showEdgeLabel[index]) {
      const label = measureText(board, edge.label);
      link.labels = [{ text: edge.label, width: Math.ceil(label.width + 12), height: Math.ceil(label.height + 8) }];
    }
    root.edges!.push(link);
  });
  const result = await runLayout(root, signal);
  const bounds = new Map<string, Bounds>();
  const routes = new Map<string, Point[]>();
  const edgeLabels = new Map<number, { center: Point; size: TextSize }>();
  const outputEdges: { graphId: string; edge: ElkExtendedEdge & { container?: string } }[] = [];
  function collect(graph: ElkNode, origin: Point) {
    for (const node of graph.children ?? []) {
      const { x = 0, y = 0, width = 0, height = 0 } = node;
      const absolute: Point = [origin[0] + x, origin[1] + y];
      bounds.set(node.id, { x: absolute[0], y: absolute[1], width, height });
      collect(node, absolute);
    }
    for (const edge of graph.edges ?? []) outputEdges.push({ graphId: graph.id, edge });
  }
  collect(result, [0, 0]);
  for (const { graphId, edge } of outputEdges) {
    const points = stitchElkRoute(edge.sections);
    if (!points) continue;
    // ELK 0.9 writes edge sections in the edge's container coordinates even
    // when it keeps the edge in the root's JSON edges array.
    const owner = bounds.get(edge.container ?? graphId);
    const key = edge.id.slice(edgePrefix.length);
    routes.set(key, points.map(([x, y]) => [x + (owner?.x ?? 0), y + (owner?.y ?? 0)]));
    const placedLabel = edge.labels?.[0];
    if (placedLabel && Number.isFinite(placedLabel.x) && Number.isFinite(placedLabel.y)) {
      const index = Number(key.slice(1));
      edgeLabels.set(index, {
        center: [
          placedLabel.x! + (owner?.x ?? 0) + (placedLabel.width ?? 0) / 2,
          placedLabel.y! + (owner?.y ?? 0) + (placedLabel.height ?? 0) / 2,
        ],
        size: { width: placedLabel.width ?? 0, height: placedLabel.height ?? 0 },
      });
    }
  }
  return { bounds, routes, headings, edgeLabels };
}

function anchor(box: Bounds, [x, y]: Point, boundId: string, marker: ArrowLineMarkerType) {
  const clamp = (fraction: number) => Math.max(0, Math.min(1, fraction));
  const connection: Point = [clamp((x - box.x) / box.width), clamp((y - box.y) / box.height)];
  return { boundId, marker, connection };
}

function fallbackRoute(source: Bounds, target: Bounds, vertical: boolean): Point[] {
  if (source === target) {
    const [x, y] = [source.x + source.width, source.y + source.height / 2];
    return [[x, y], [x + 24, y], [x + 24, source.y - 20], [source.x + source.width / 2, source.y - 20],
      [source.x + source.width / 2, source.y]];
  }
  const right = target.x >= source.x;
  const down = target.y >= source.y;
  if (vertical) {
    const first: Point = [source.x + source.width / 2, source.y + (down ? source.height : 0)];
    const end: Point = [target.x + target.width / 2, target.y + (down ? 0 : target.height)];
    const y = (first[1] + end[1]) / 2;
    return [first, [first[0], y], [end[0], y], end];
  }
  const first: Point = [source.x + (right ? source.width : 0), source.y + source.height / 2];
  const end: Point = [target.x + (right ? 0 : target.width), target.y + target.height / 2];
  const x = (first[0] + end[0]) / 2;
  return [first, [x, first[1]], [x, end[1]], end];
}

function intersects(box: Bounds, [x1, y1]: Point, [x2, y2]: Point) {
  const overlap = (a: number, b: number, lower: number, upper: number) =>
    Math.max(Math.min(a, b), lower) < Math.min(Math.max(a, b), upper);
  return Math.abs(x1 - x2) < 0.01 ? x1 > box.x && x1 < box.x + box.width &&
    overlap(y1, y2, box.y, box.y + box.height) : Math.abs(y1 - y2) < 0.01 &&
    y1 > box.y && y1 < box.y + box.height && overlap(x1, x2, box.x, box.x + box.width);
}

function boxesOverlap(a: Bounds, b: Bounds) {
  return a.x < b.x + b.width && a.x + a.width > b.x &&
    a.y < b.y + b.height && a.y + a.height > b.y;
}

function labelBounds(points: Point[], size: TextSize): Bounds {
  const [x, y] = getPointOnPolyline(points, 0.5);
  return { x: x - size.width / 2, y: y - size.height / 2, ...size };
}

function nearestRoutePosition(points: Point[], target: Point): { position: number; center: Point } {
  let totalLength = 0;
  const lengths = points.slice(1).map(([x, y], index) => {
    const length = Math.hypot(x - points[index][0], y - points[index][1]);
    totalLength += length;
    return length;
  });
  if (!totalLength) return { position: 0.5, center: points[0] };

  let traveled = 0;
  let bestDistance = Infinity;
  let result = { position: 0.5, center: points[0] };
  for (let index = 0; index < lengths.length; index += 1) {
    const length = lengths[index];
    if (!length) continue;
    const start = points[index];
    const end = points[index + 1];
    const progress = Math.max(0, Math.min(1,
      ((target[0] - start[0]) * (end[0] - start[0]) +
       (target[1] - start[1]) * (end[1] - start[1])) / (length * length)));
    const center: Point = [
      start[0] + progress * (end[0] - start[0]),
      start[1] + progress * (end[1] - start[1]),
    ];
    const distance = Math.hypot(target[0] - center[0], target[1] - center[1]);
    if (distance < bestDistance) {
      const position = Math.max(0.01, Math.min(0.99, (traveled + progress * length) / totalLength));
      result = { position, center };
      bestDistance = distance;
    }
    traveled += length;
  }
  return result;
}

function routesCross(first: Point[], second: Point[]) {
  for (let firstIndex = 1; firstIndex < first.length; firstIndex += 1) {
    const [a, b] = [first[firstIndex - 1], first[firstIndex]];
    for (let secondIndex = 1; secondIndex < second.length; secondIndex += 1) {
      const [c, d] = [second[secondIndex - 1], second[secondIndex]];
      const aHorizontal = Math.abs(a[1] - b[1]) < 0.01;
      const cHorizontal = Math.abs(c[1] - d[1]) < 0.01;
      if (aHorizontal === cHorizontal) continue;
      const [horizontalStart, horizontalEnd] = aHorizontal ? [a, b] : [c, d];
      const [verticalStart, verticalEnd] = aHorizontal ? [c, d] : [a, b];
      if (Math.abs(verticalStart[0] - verticalEnd[0]) >= 0.01) continue;
      const x = verticalStart[0];
      const y = horizontalStart[1];
      if (x > Math.min(horizontalStart[0], horizontalEnd[0]) &&
          x < Math.max(horizontalStart[0], horizontalEnd[0]) &&
          y > Math.min(verticalStart[1], verticalEnd[1]) &&
          y < Math.max(verticalStart[1], verticalEnd[1])) {
        return true;
      }
    }
  }
  return false;
}

export async function compileLibraryDiagram(board: PlaitBoard, diagram: Diagram, signal: AbortSignal) {
  const catalog = await loadCatalog();
  if (!catalog.categories.some(({ id }) => id === diagram.category)) {
    throw new Error(`Unknown diagram category: ${diagram.category}`);
  }
  const assetIds = [...new Set(diagram.nodes.map((node) => node.symbol_id))];
  const symbols = new Map(await Promise.all(assetIds.map(async (id) => [id, await getSymbol(id, catalog)] as const)));
  signal.throwIfAborted();
  const sizes = new Map(diagram.nodes.map(({ id, label }) => [id, nodeSize(board, label)]));
  const labelKeys = new Set<string>();
  const showEdgeLabel = diagram.edges.map(({ label, target }) => {
    if (!label?.trim()) return false;
    const key = `${target}\u0000${label.normalize('NFKC').toLocaleLowerCase()}`;
    if (labelKeys.has(key)) return false;
    labelKeys.add(key);
    return true;
  });
  const { bounds, routes, headings, edgeLabels } =
    await layoutDiagram(board, diagram, signal, sizes, showEdgeLabel);
  const diagnostics: string[] = [];
  const note = (text: string) => { if (diagnostics.length < 20) diagnostics.push(text.slice(0, 240)); };
  const regions = diagram.groups ?? [];
  const groupIds = new Map(regions.map((region) => [region.id, idCreator()]));
  const regionElementIds = new Map<string, string>();
  const headingBoxes = new Map<string, Bounds>();
  const elements: PlaitElement[] = regions.map(({ id, parent }) => ({
    ...createGroup(parent ? groupIds.get(parent) : undefined), id: groupIds.get(id)!,
  }));
  const accent = accents[diagram.category] ?? accents.architecture;
  const orderedRegions = [...regions].sort((a, b) => Number(Boolean(a.parent)) - Number(Boolean(b.parent)));
  for (const region of orderedRegions) {
    const box = bounds.get(region.id)!;
    const heading = headings.get(region.id)!;
    const shape = createDefaultGeometry(board, outline(box), BasicShapes.roundRectangle);
    regionElementIds.set(region.id, shape.id);
    elements.push({
      ...shape, groupId: groupIds.get(region.id), fill: `${accent}12`, strokeColor: accent, strokeWidth: 1,
      nemoRegion: { label: region.label, category: diagram.category, depth: region.parent ? 2 : 1 },
    });
    const title = createDefaultGeometry(
      board, [[box.x + 12, box.y + 8], [box.x + box.width - 12, box.y + 8 + heading.height]], BasicShapes.text,
    );
    const text = measureText(board, region.label, box.width - 32);
    headingBoxes.set(title.id, { x: box.x + 16, y: box.y + 8 + (heading.height - text.height) / 2, ...text });
    elements.push({ ...title, text: buildText(region.label, Alignment.left), groupId: groupIds.get(region.id), nemoRegionTitle: true });
  }
  const nodes = new Map<string, PlaitGeometry>();
  for (const node of diagram.nodes) {
    const box = bounds.get(node.id)!;
    const { descriptor } = symbols.get(node.symbol_id)!;
    const shape = makeSymbol(board, descriptor, node.label, [box.x, box.y]);
    nodes.set(node.id, {
      ...shape, points: outline(box), strokeColor: accent,
      groupId: node.group ? groupIds.get(node.group) : undefined,
    });
  }
  const nodeBoxes = diagram.nodes.map(({ id }) => ({ id, box: bounds.get(id)! }));
  for (const { id, parent } of regions) {
    if (!parent) continue;
    const region = bounds.get(id)!;
    const outer = bounds.get(parent)!;
    if (region.x < outer.x || region.y < outer.y || region.x + region.width > outer.x + outer.width ||
        region.y + region.height > outer.y + outer.height) {
      note(`Region ${regionElementIds.get(id)!} extends outside parent ${regionElementIds.get(parent)!}.`);
    }
  }
  for (const node of diagram.nodes) {
    if (!node.group) continue;
    const region = bounds.get(node.group)!;
    const box = bounds.get(node.id)!;
    if (box.x < region.x || box.y < region.y || box.x + box.width > region.x + region.width ||
        box.y + box.height > region.y + region.height) {
      note(`Node ${nodes.get(node.id)!.id} extends outside region ${regionElementIds.get(node.group)!}.`);
    }
  }
  nodeBoxes.forEach(({ id, box }, index) => {
    for (const other of nodeBoxes.slice(index + 1)) {
      if (boxesOverlap(box, other.box)) {
        note(`Overlapping nodes: ${nodes.get(id)!.id}, ${nodes.get(other.id)!.id}`);
      }
    }
  });
  const routesForDiagnostics: { id: string; source: string; target: string; points: Point[]; label?: Bounds }[] = [];
  diagram.edges.forEach((edge, index) => {
    const source = nodes.get(edge.source)!;
    const target = nodes.get(edge.target)!;
    const sourceBox = bounds.get(edge.source)!;
    const targetBox = bounds.get(edge.target)!;
    let points = (routes.get(edgeKey(index)) ??
      fallbackRoute(sourceBox, targetBox, diagram.direction === 'DOWN')).slice();
    const showLabel = showEdgeLabel[index];
    const placedLabel = showLabel ? edgeLabels.get(index) : undefined;
    const labelSize = showLabel && edge.label ? measureText(board, edge.label) : undefined;
    const labelAt = (route: Point[]) => {
      if (!labelSize) return undefined;
      const position = nearestRoutePosition(route, placedLabel?.center ?? getPointOnPolyline(route, 0.5));
      return { ...labelBounds([position.center], labelSize), position: position.position };
    };
    const from = anchor(sourceBox, points[0], source.id, ArrowLineMarkerType.none);
    const to = anchor(targetBox, points[points.length - 1], target.id, ArrowLineMarkerType.arrow);
    points[0] = getConnectionPoint(source, from.connection);
    points[points.length - 1] = getConnectionPoint(target, to.connection);
    const line = createArrowLineElement(ArrowLineShape.elbow, [points[0], points[points.length - 1]], from, to);
    if (edge.label && !showLabel) line.nemoRelationLabel = edge.label;
    const labelPlacement = showLabel && edge.label ? labelAt(points) : undefined;
    const label = labelPlacement ? { x: labelPlacement.x, y: labelPlacement.y,
      width: labelPlacement.width, height: labelPlacement.height } : undefined;
    routesForDiagnostics.push({ id: line.id, source: source.id, target: target.id, points, label });
    for (const { id, box } of nodeBoxes) {
      if (id !== edge.source && id !== edge.target &&
          points.slice(1).some((end, i) => intersects(box, points[i], end))) {
        note(`Connection ${source.id} → ${target.id} crosses ${nodes.get(id)!.id}.`);
      }
      if (label && boxesOverlap(label, box)) {
        note(`Connection label ${line.id} overlaps node ${nodes.get(id)!.id}.`);
      }
    }
    for (const [id, headingBox] of headingBoxes) {
      if (label && boxesOverlap(label, headingBox)) note(`Connection label ${line.id} overlaps region title ${id}.`);
    }
    const firstGroup = source.groupId;
    elements.push({
      ...line, points, groupId: firstGroup && firstGroup === target.groupId ? firstGroup : undefined,
      texts: showLabel && edge.label
        ? [{ text: buildText(edge.label), position: labelPlacement?.position ?? 0.5 }] : [],
    });
  });
  for (let first = 0; first < routesForDiagnostics.length; first += 1) {
    const left = routesForDiagnostics[first];
    for (let second = first + 1; second < routesForDiagnostics.length; second += 1) {
      const right = routesForDiagnostics[second];
      if (left.label && right.label && boxesOverlap(left.label, right.label)) {
        note(`Connection labels ${left.id} and ${right.id} overlap.`);
      }
      if (left.source === right.source || left.source === right.target ||
          left.target === right.source || left.target === right.target) continue;
      if (routesCross(left.points, right.points)) {
        note(`Connections ${left.source} → ${left.target} and ${right.source} → ${right.target} cross.`);
      }
    }
  }
  elements.push(...nodes.values());
  const box = RectangleClient.getBoundingRectangle([...bounds.values()]);
  return { elements, bounds: box, diagnostics };
}
