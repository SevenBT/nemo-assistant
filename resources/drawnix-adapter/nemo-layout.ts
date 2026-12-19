import { AStar, PointGraph, removeDuplicatePoints, simplifyOrthogonalPoints } from '@plait/common';
import { PlaitGroupElement, RectangleClient, type PlaitBoard, type PlaitElement, type Point } from '@plait/core';
import {
  ArrowLineShape,
  getArrowLineHandleRefPair,
  PlaitDrawElement,
  type PlaitArrowLine,
} from '@plait/draw';
import { getRectangleByNode, MindElement, PlaitMind, type MindNode } from '@plait/mind';
import ELK, { type ElkExtendedEdge, type ElkNode, type ElkPoint } from 'elkjs/lib/elk-api';
import elkWorkerUrl from 'elkjs/lib/elk-worker.min.js?url';
import { CANVAS_CONTRACT } from './nemo-canvas-contract';

type Direction = 'RIGHT' | 'DOWN' | 'LEFT' | 'UP';
type Bounds = { x: number; y: number; width: number; height: number };
type RouteSection = NonNullable<ElkExtendedEdge['sections']>[number];

const REGION_ROUTE_CLEARANCE = 18;
const MAX_ROUTE_OBSTACLES = 24;
const MAX_ROUTE_RETRIES = 4;

const MAX_LAYOUT_ELEMENTS = CANVAS_CONTRACT.limits.maxLayoutElements;

function mindBounds(node: MindNode): Bounds {
  const rectangles = [getRectangleByNode(node)];
  for (const child of node.children ?? []) rectangles.push(mindBounds(child));
  return RectangleClient.getBoundingRectangle(rectangles);
}

function elementBounds(board: PlaitBoard, element: PlaitElement, storedBounds: Bounds): Bounds {
  if (PlaitMind.isMind(element)) {
    const root = MindElement.getNode(element);
    if (root) return mindBounds(root);
  }
  return board.getRectangle(element) ?? storedBounds;
}

export async function runLayout(graph: ElkNode, signal: AbortSignal): Promise<ElkNode> {
  signal.throwIfAborted();
  const worker = new Worker(elkWorkerUrl);
  const engine = new ELK({ workerFactory: () => worker, algorithms: ['layered'] });
  let abort: () => void = () => {};
  let failure: () => void = () => {};
  try {
    const interrupted = new Promise<never>((_, reject) => {
      abort = () => reject(signal.reason);
      failure = () => reject(new Error('The local layout worker failed.'));
      signal.addEventListener('abort', abort, { once: true });
      worker.addEventListener('error', failure, { once: true });
    });
    return await Promise.race([engine.layout(graph), interrupted]);
  } finally {
    signal.removeEventListener('abort', abort);
    worker.removeEventListener('error', failure);
    engine.terminateWorker();
  }
}

function findOutermostRegion(
  element: PlaitElement,
  groupParents: Map<string, string | undefined>,
  regions: Set<string>,
) {
  let region: string | undefined;
  let id = element.groupId;
  const seen = new Set<string>();
  while (id && groupParents.has(id) && !seen.has(id)) {
    if (regions.has(id)) region = id;
    seen.add(id);
    id = groupParents.get(id);
  }
  return region;
}

function translatePoint([x, y]: Point, [dx, dy]: Point): Point {
  return [x + dx, y + dy];
}

export function stitchElkRoute(sections: ElkExtendedEdge['sections']): Point[] | undefined {
  if (!sections?.length) return undefined;
  const sectionsById = new Map(sections.map((section) => [section.id, section]));
  const ordered: RouteSection[] = [];
  const visited = new Set<string>();
  let section = sections.find((candidate) => !candidate.incomingSections?.length);
  while (section && !visited.has(section.id)) {
    visited.add(section.id);
    ordered.push(section);
    section = sectionsById.get(section.outgoingSections?.[0] ?? '');
  }
  if (ordered.length !== sections.length) return undefined;
  return ordered
    .flatMap((part) => [part.startPoint, ...(part.bendPoints ?? []), part.endPoint])
    .map(({ x, y }): Point => [x, y])
    .filter(([x, y], index, points) =>
      index === 0 || x !== points[index - 1][0] || y !== points[index - 1][1]
    );
}

function isInsideObstacle([x, y]: Point, obstacle: Bounds) {
  return x > obstacle.x && x < obstacle.x + obstacle.width &&
    y > obstacle.y && y < obstacle.y + obstacle.height;
}

function segmentCrossesObstacle([x1, y1]: Point, [x2, y2]: Point, obstacle: Bounds) {
  const overlaps = (first: number, second: number, minimum: number, maximum: number) =>
    Math.max(Math.min(first, second), minimum) < Math.min(Math.max(first, second), maximum);
  if (Math.abs(x1 - x2) < 0.01) {
    return x1 > obstacle.x && x1 < obstacle.x + obstacle.width &&
      overlaps(y1, y2, obstacle.y, obstacle.y + obstacle.height);
  }
  if (Math.abs(y1 - y2) < 0.01) {
    return y1 > obstacle.y && y1 < obstacle.y + obstacle.height &&
      overlaps(x1, x2, obstacle.x, obstacle.x + obstacle.width);
  }
  return true;
}

function pathCrossesObstacles(route: Point[], obstacles: Bounds[]) {
  return route.slice(1).some((point, index) =>
    obstacles.some((obstacle) => segmentCrossesObstacle(route[index], point, obstacle))
  );
}

function simpleOrthogonalRoutes(start: Point, end: Point): Point[][] {
  if (start[0] === end[0] || start[1] === end[1]) return [[start, end]];
  return [
    [start, [end[0], start[1]], end],
    [start, [start[0], end[1]], end],
  ];
}

function visibilityRoute(
  start: Point,
  end: Point,
  bounds: Bounds,
  obstacles: Bounds[],
): Point[] | undefined {
  // Intersections at obstacle corners form a small orthogonal visibility graph.
  const xs = new Set([bounds.x, bounds.x + bounds.width, start[0], end[0]]);
  const ys = new Set([bounds.y, bounds.y + bounds.height, start[1], end[1]]);
  for (const obstacle of obstacles) {
    xs.add(obstacle.x).add(obstacle.x + obstacle.width);
    ys.add(obstacle.y).add(obstacle.y + obstacle.height);
  }
  const horizontal = [...xs].sort((a, b) => a - b);
  const vertical = [...ys].sort((a, b) => a - b);
  const graph = new PointGraph();
  const samePoint = ([x, y]: Point, [a, b]: Point) => x === a && y === b;
  function connect(previous: Point | undefined, point: Point) {
    if (!previous || obstacles.some((obstacle) => segmentCrossesObstacle(previous, point, obstacle))) return;
    graph.connect(previous, point);
    graph.connect(point, previous);
  }
  for (const y of vertical) {
    let previous: Point | undefined;
    for (const x of horizontal) {
      const point: Point = [x, y];
      if (!samePoint(point, start) && !samePoint(point, end) &&
          obstacles.some((obstacle) => isInsideObstacle(point, obstacle))) continue;
      graph.add(point);
      connect(previous, point);
      previous = point;
    }
  }
  for (const x of horizontal) {
    let previous: Point | undefined;
    for (const y of vertical) {
      const point: Point = [x, y];
      if (!graph.has(point)) continue;
      connect(previous, point);
      previous = point;
    }
  }
  const router = new AStar(graph);
  router.search(start, end, start);
  if (!router.cameFrom.has(graph.get(end)!)) return undefined;
  return simplifyOrthogonalPoints([...router.getRoute(start, end), end]);
}

export function routeOrthogonalAroundObstacles(
  start: Point,
  end: Point,
  bounds: Bounds,
  obstacles: Bounds[],
): Point[] | undefined {
  const corridor = {
    x: Math.min(start[0], end[0]) - REGION_ROUTE_CLEARANCE * 4,
    y: Math.min(start[1], end[1]) - REGION_ROUTE_CLEARANCE * 4,
    width: Math.abs(start[0] - end[0]) + REGION_ROUTE_CLEARANCE * 8,
    height: Math.abs(start[1] - end[1]) + REGION_ROUTE_CLEARANCE * 8,
  };
  const relevant = obstacles
    .filter((obstacle) => obstacle.x < corridor.x + corridor.width &&
      obstacle.x + obstacle.width > corridor.x && obstacle.y < corridor.y + corridor.height &&
      obstacle.y + obstacle.height > corridor.y)
    .slice(0, MAX_ROUTE_OBSTACLES);
  return visibilityRoute(start, end, bounds, relevant);
}

function routeInsideRegion(
  start: Point,
  end: Point,
  bounds: Bounds,
  allObstacles: Bounds[],
): Point[] {
  const inflated = allObstacles.map((obstacle) => ({
    x: Math.max(bounds.x, obstacle.x - REGION_ROUTE_CLEARANCE),
    y: Math.max(bounds.y, obstacle.y - REGION_ROUTE_CLEARANCE),
    width: Math.min(bounds.x + bounds.width, obstacle.x + obstacle.width + REGION_ROUTE_CLEARANCE)
      - Math.max(bounds.x, obstacle.x - REGION_ROUTE_CLEARANCE),
    height: Math.min(bounds.y + bounds.height, obstacle.y + obstacle.height + REGION_ROUTE_CLEARANCE)
      - Math.max(bounds.y, obstacle.y - REGION_ROUTE_CLEARANCE),
  }));
  const simple = simpleOrthogonalRoutes(start, end);
  const clear = simple.filter((route) => !pathCrossesObstacles(route, inflated));
  if (clear.length) {
    return clear.reduce((best, route) =>
      route.length < best.length ? route : best
    );
  }

  const routeBounds = {
    x: Math.min(start[0], end[0]) - REGION_ROUTE_CLEARANCE,
    y: Math.min(start[1], end[1]) - REGION_ROUTE_CLEARANCE,
    width: Math.abs(start[0] - end[0]) + 2 * REGION_ROUTE_CLEARANCE,
    height: Math.abs(start[1] - end[1]) + 2 * REGION_ROUTE_CLEARANCE,
  };
  const intersects = (obstacle: Bounds, region: Bounds) =>
    obstacle.x < region.x + region.width && obstacle.x + obstacle.width > region.x &&
    obstacle.y < region.y + region.height && obstacle.y + obstacle.height > region.y;
  const selected = inflated.filter((obstacle) => intersects(obstacle, routeBounds)).slice(0, MAX_ROUTE_OBSTACLES);
  for (let retry = 0; retry < MAX_ROUTE_RETRIES; retry += 1) {
    const route = visibilityRoute(start, end, bounds, selected);
    if (!route) break;
    const conflict = inflated.find((obstacle) =>
      !selected.includes(obstacle) && pathCrossesObstacles(route, [obstacle])
    );
    if (!conflict) return route;
    if (selected.length >= MAX_ROUTE_OBSTACLES) break;
    selected.push(conflict);
  }
  const fallback = simple.find((route) => !pathCrossesObstacles(route, allObstacles));
  return fallback ?? simple[0];
}

function connectRegionRoute(
  board: PlaitBoard,
  edge: PlaitArrowLine,
  route: Point[],
  sourceBox: Bounds,
  targetBox: Bounds,
  sourceObstacles: Bounds[],
  targetObstacles: Bounds[],
  sourceDelta: Point,
  targetDelta: Point,
) {
  const handles = getArrowLineHandleRefPair(board, edge);
  const source = translatePoint(handles.source.point, sourceDelta);
  const target = translatePoint(handles.target.point, targetDelta);
  if (edge.shape === ArrowLineShape.straight) return [source, target];
  if (edge.shape === ArrowLineShape.curve) {
    const last = edge.points.length - 1;
    const control = edge.points.slice(1, last).map((point, index) => {
      const fraction = (index + 1) / last;
      return translatePoint(point, [
        sourceDelta[0] + fraction * (targetDelta[0] - sourceDelta[0]),
        sourceDelta[1] + fraction * (targetDelta[1] - sourceDelta[1]),
      ]);
    });
    return [source, ...control, target];
  }
  const start = routeInsideRegion(source, route[0], sourceBox, sourceObstacles);
  const end = routeInsideRegion(target, route[route.length - 1], targetBox, targetObstacles).reverse();
  return simplifyOrthogonalPoints(removeDuplicatePoints([...start, ...route.slice(1, -1), ...end]));
}

export async function layoutCanvas(board: PlaitBoard, direction: Direction, signal: AbortSignal) {
  if (board.children.length > MAX_LAYOUT_ELEMENTS) {
    throw new Error('Whole-canvas layout supports up to ' + MAX_LAYOUT_ELEMENTS + ' top-level elements.');
  }
  const rectangles = new Map<string, {
    blockId: string;
    stored: Bounds;
    display: Bounds;
    isRegionDecoration: boolean;
  }>();
  const membersByBlock = new Map<string, Bounds[]>();
  const connections: PlaitArrowLine[] = [];
  const groupParents = new Map<string, string | undefined>();
  const regions = new Set<string>();
  for (const element of board.children) {
    if (PlaitGroupElement.isGroup(element)) groupParents.set(element.id, element.groupId);
    if (element.nemoRegion && element.groupId) regions.add(element.groupId);
  }

  for (const element of board.children) {
    if (PlaitGroupElement.isGroup(element) || !element.points?.length) continue;
    if (PlaitDrawElement.isArrowLine(element) && (element.source.boundId || element.target.boundId)) {
      connections.push(element);
      continue;
    }
    const stored = RectangleClient.getRectangleByPoints(element.points as Point[]);
    const display = elementBounds(board, element, stored);
    const blockId = findOutermostRegion(element, groupParents, regions) ?? element.id;
    rectangles.set(element.id, {
      blockId,
      stored,
      display,
      isRegionDecoration: Boolean(element.nemoRegion || element.nemoRegionTitle),
    });
    const members = membersByBlock.get(blockId);
    if (members) members.push(display);
    else membersByBlock.set(blockId, [display]);
  }
  if (!rectangles.size) throw new Error('There are no diagram elements to arrange.');

  const edges: ElkExtendedEdge[] = [];
  for (const edge of connections) {
    const source = rectangles.get(edge.source.boundId ?? '')?.blockId;
    const target = rectangles.get(edge.target.boundId ?? '')?.blockId;
    if (!source || !target) continue;
    if (source === target && regions.has(source)) {
      membersByBlock.get(source)?.push(RectangleClient.getRectangleByPoints(edge.points));
    } else {
      edges.push({ id: edge.id, sources: [source], targets: [target] });
    }
  }

  const blocks = new Map([...membersByBlock].map(([id, rectangles]) => [
    id, RectangleClient.getBoundingRectangle(rectangles),
  ]));
  const graph = await runLayout({
    id: 'canvas',
    layoutOptions: {
      'elk.algorithm': 'layered',
      'elk.direction': direction,
      'elk.edgeRouting': 'ORTHOGONAL',
      'elk.spacing.nodeNode': '36',
      'elk.layered.spacing.nodeNodeBetweenLayers': '64',
    },
    children: [...blocks].map(([id, { width, height }]) => ({
      id, width: Math.max(1, width), height: Math.max(1, height),
    })),
    edges,
  }, signal);

  const previous = RectangleClient.getBoundingRectangle([...blocks.values()]);
  const offset: Point = [previous.x + (previous.width - (graph.width ?? 0)) / 2,
    previous.y + (previous.height - (graph.height ?? 0)) / 2];
  const point = ({ x, y }: ElkPoint): Point => [x + offset[0], y + offset[1]];
  const blockDeltas = new Map<string, Point>();
  const positions = new Map<string, Point>();
  for (const node of graph.children ?? []) {
    const before = blocks.get(node.id)!;
    blockDeltas.set(node.id, point({ x: (node.x ?? 0) - before.x, y: (node.y ?? 0) - before.y }));
  }
  for (const [id, { blockId, stored }] of rectangles) {
    const delta = blockDeltas.get(blockId);
    if (delta) positions.set(id, translatePoint([stored.x, stored.y], delta));
  }

  const sections = new Map((graph.edges ?? []).map((edge) => [edge.id, stitchElkRoute(edge.sections)]));
  const routes = new Map<string, Point[]>();
  for (const edge of connections) {
    const source = rectangles.get(edge.source.boundId ?? '')?.blockId;
    const target = rectangles.get(edge.target.boundId ?? '')?.blockId;
    const section = sections.get(edge.id);
    if (section) {
      const points = section.map(([x, y]): Point => [x + offset[0], y + offset[1]]);
      if (source && target && (regions.has(source) || regions.has(target))) {
        const sourceDelta = blockDeltas.get(source)!;
        const targetDelta = blockDeltas.get(target)!;
        const sourceBox = blocks.get(source)!;
        const targetBox = blocks.get(target)!;
        const sourceObstacles = [...rectangles.values()]
          .filter((node) => node.blockId === source && node.display !== undefined)
          .filter((node) => !node.isRegionDecoration)
          .filter((node) => node !== rectangles.get(edge.source.boundId!))
          .map(({ display }) => ({
            x: display.x + sourceDelta[0],
            y: display.y + sourceDelta[1],
            width: display.width,
            height: display.height,
          }));
        const targetObstacles = [...rectangles.values()]
          .filter((node) => node.blockId === target && node.display !== undefined)
          .filter((node) => !node.isRegionDecoration)
          .filter((node) => node !== rectangles.get(edge.target.boundId!))
          .map(({ display }) => ({
            x: display.x + targetDelta[0],
            y: display.y + targetDelta[1],
            width: display.width,
            height: display.height,
          }));
        routes.set(edge.id, connectRegionRoute(
          board, edge, points,
          { ...sourceBox, x: sourceBox.x + sourceDelta[0], y: sourceBox.y + sourceDelta[1] },
          { ...targetBox, x: targetBox.x + targetDelta[0], y: targetBox.y + targetDelta[1] },
          sourceObstacles,
          targetObstacles,
          sourceDelta, targetDelta,
        ));
      } else {
        routes.set(edge.id, points);
      }
      continue;
    }
    // Internal routes and lines with a free end move with their attached block.
    const owner = source ?? target;
    const delta = owner && blockDeltas.get(owner);
    if (delta) routes.set(edge.id, edge.points.map((point) => translatePoint(point, delta)));
  }
  return { positions, routes };
}
