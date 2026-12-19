import { validateNemoVector } from './nemo-symbol';

export type CatalogKind = 'symbol' | 'template';
export type CatalogLanguage = 'zh' | 'en';
export type CatalogCategory = { id: string; zh: string; en: string };
type Entry = { id: string; zh: string; en: string; aliases: string[]; categories: string[]; version?: number };
export type SymbolEntry = Entry & { asset?: string };
export type Diagram = {
  category: string;
  direction?: 'RIGHT' | 'DOWN';
  groups?: { id: string; label: string; label_en?: string; parent?: string }[];
  nodes: { id: string; label: string; label_en?: string; symbol_id: string; group?: string }[];
  edges: { source: string; target: string; label?: string; label_en?: string }[];
};
export type TemplateEntry = Entry & { diagram: Diagram };
export type Catalog = { version: number; categories: CatalogCategory[]; symbols: SymbolEntry[]; templates: TemplateEntry[] };

const root = '/assets/canvas-catalog/';
let catalogPromise: Promise<Catalog> | undefined;
const vectorPromises = new Map<string, ReturnType<typeof fetchVector>>();

async function readJson(path: string) {
  const response = await fetch(root + path);
  if (!response.ok) throw new Error('The Canvas library resource could not be loaded.');
  return response.json();
}

export function loadCatalog() {
  return catalogPromise ??= readJson('catalog.json').then((data: Catalog) => {
    if (data.version !== 1 || !Array.isArray(data.categories) ||
        !Array.isArray(data.symbols) || !Array.isArray(data.templates)) {
      throw new Error('The Canvas library version is unsupported.');
    }
    return data;
  }).catch((error) => {
    catalogPromise = undefined;
    throw error;
  });
}

function symbolAsset(entry: SymbolEntry) {
  const asset = entry.asset;
  if (!asset || !/^icons\/[a-z0-9-]+\.json$/.test(asset)) return undefined;
  return asset;
}

async function fetchVector(asset: string) {
  const vector = validateNemoVector(await readJson(asset));
  if (!vector) throw new Error('The symbol has invalid vector data.');
  return vector;
}

export function loadVector(entry: SymbolEntry) {
  const asset = symbolAsset(entry);
  if (!asset) return Promise.resolve(undefined);
  let pending = vectorPromises.get(asset);
  if (!pending) {
    pending = fetchVector(asset).catch((error) => {
      vectorPromises.delete(asset);
      throw error;
    });
    vectorPromises.set(asset, pending);
  }
  return pending;
}

export async function getSymbol(id: string, catalog?: Catalog) {
  const entry = (catalog ?? await loadCatalog()).symbols.find((symbol) => symbol.id === id);
  if (!entry) throw new Error(`Unknown symbol: ${id}`);
  return { entry, descriptor: { id, version: entry.version ?? 1, vector: await loadVector(entry) } };
}

function normalize(value: string) {
  return value.normalize('NFKC').toLowerCase().trim().replace(/\s+/g, ' ');
}

export function searchCatalog<T extends Entry>(entries: T[], query: string, category: string) {
  const text = normalize(query);
  const tokens = text ? text.split(' ') : [];
  return entries.flatMap((entry) => {
    if (category && !entry.categories.includes(category)) return [];
    const names = [entry.id, entry.zh, entry.en, ...entry.aliases].map(normalize);
    const haystack = [...names, ...entry.categories].join(' ');
    if (!tokens.every((token) => haystack.includes(token))) return [];
    const rank = names.includes(text) ? 0 : names.some((name) => name.startsWith(text)) ? 1 : 2;
    return [{ entry, rank }];
  }).sort((a, b) => a.rank - b.rank).map(({ entry }) => entry);
}

export function localizedDiagram(diagram: Diagram, language: CatalogLanguage): Diagram {
  if (language === 'zh') return diagram;
  return {
    ...diagram,
    groups: diagram.groups?.map((group) => ({ ...group, label: group.label_en ?? group.label })),
    nodes: diagram.nodes.map((node) => ({ ...node, label: node.label_en ?? node.label })),
    edges: diagram.edges.map((edge) => ({ ...edge, label: edge.label_en ?? edge.label })),
  };
}
