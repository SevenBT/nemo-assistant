import { PlaitGroupElement, RectangleClient, type PlaitBoard, type PlaitElement, type Point } from '@plait/core';
import { PlaitDrawElement, type PlaitArrowLine } from '@plait/draw';
import { getRectangleByNode, MindElement, PlaitMind, type MindNode } from '@plait/mind';
import ELK, { type ElkExtendedEdge, type ElkNode, type ElkPoint } from 'elkjs/lib/elk-api';
import elkWorkerUrl from 'elkjs/lib/elk-worker.min.js?url';

type Direction = 'RIGHT' | 'DOWN' | 'LEFT' | 'UP';
type Bounds = { x: number; y: number; width: number; height: number };

const MAX_LAYOUT_ELEMENTS = 2_000;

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

async function runLayout(graph: ElkNode, signal: AbortSignal): Promise<ElkNode> {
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

export async function layoutCanvas(board: PlaitBoard, direction: Direction, signal: AbortSignal) {
  if (board.children.length > MAX_LAYOUT_ELEMENTS) {
    throw new Error(`Whole-canvas layout supports up to ${MAX_LAYOUT_ELEMENTS} top-level elements.`);
  }
  const rectangles = new Map<string, { display: Bounds; stored: Bounds }>();
  const connections: PlaitArrowLine[] = [];
  for (const element of board.children) {
    if (PlaitGroupElement.isGroup(element) || !element.points?.length) continue;
    if (PlaitDrawElement.isArrowLine(element) && (element.source.boundId || element.target.boundId)) {
      connections.push(element);
      continue;
    }
    const stored = RectangleClient.getRectangleByPoints(element.points as Point[]);
    rectangles.set(element.id, { display: elementBounds(board, element, stored), stored });
  }
  if (rectangles.size === 0) throw new Error('There are no diagram elements to arrange.');

  const children = [...rectangles].map(([id, { display }]): ElkNode => ({
    id,
    width: Math.max(1, display.width),
    height: Math.max(1, display.height),
  }));
  const childrenById = new Map(children.map((node) => [node.id, node]));
  const edges: ElkExtendedEdge[] = [];
  for (const edge of connections) {
    const source = childrenById.get(edge.source.boundId ?? '');
    const target = childrenById.get(edge.target.boundId ?? '');
    if (source && target) edges.push({ id: edge.id, sources: [source.id], targets: [target.id] });
  }
  const graph = await runLayout({
    id: 'canvas',
    layoutOptions: {
      'elk.algorithm': 'layered',
      'elk.direction': direction,
      'elk.edgeRouting': 'ORTHOGONAL',
      'elk.spacing.nodeNode': '36',
      'elk.layered.spacing.nodeNodeBetweenLayers': '64',
    },
    children,
    edges,
  }, signal);

  const previous = RectangleClient.getBoundingRectangle([...rectangles.values()].map(({ display }) => display));
  const offset: Point = [previous.x + (previous.width - (graph.width ?? 0)) / 2,
    previous.y + (previous.height - (graph.height ?? 0)) / 2];
  const positions = new Map<string, Point>();
  const routes = new Map<string, Point[]>();
  const point = ({ x, y }: ElkPoint): Point => [x + offset[0], y + offset[1]];
  for (const node of graph.children ?? []) {
    const previousNode = rectangles.get(node.id)!;
    positions.set(node.id, point({
      x: (node.x ?? 0) + previousNode.stored.x - previousNode.display.x,
      y: (node.y ?? 0) + previousNode.stored.y - previousNode.display.y,
    }));
  }
  for (const edge of graph.edges ?? []) {
    const section = edge.sections?.[0];
    if (section) {
      routes.set(edge.id, [section.startPoint, ...(section.bendPoints ?? []), section.endPoint].map(point));
    }
  }
  // An edge that has one free end moves with its attached node.
  for (const edge of connections) {
    if (routes.has(edge.id)) continue;
    const boundId = edge.source.boundId ?? edge.target.boundId;
    if (!boundId) continue;
    const position = positions.get(boundId);
    const original = rectangles.get(boundId)?.stored;
    if (position && original) {
      routes.set(edge.id, edge.points.map(([x, y]) =>
        [x + position[0] - original.x, y + position[1] - original.y]
      ));
    }
  }
  return { positions, routes };
}
