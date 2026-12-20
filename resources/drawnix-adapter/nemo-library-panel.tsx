import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { ATTACHED_ELEMENT_CLASS_NAME } from '@plait/core';
import {
  loadCatalog, loadVector, searchCatalog,
  type Catalog, type CatalogKind, type CatalogLanguage, type Diagram, type SymbolEntry, type TemplateEntry,
} from './nemo-catalog';
import './nemo-library.css';

export const LIBRARY_DRAG_TYPE = 'application/x-nemo-canvas-symbol';
const PAGE_SIZE = 30;

const copy = {
  zh: {
    library: '图库', close: '关闭图库', symbols: '图标', templates: '模板',
    search: '搜索名称或别名', category: '图种', all: '所有图种',
    loading: '正在载入图库…', loadFailed: '无法载入图库。', retry: '重试',
    empty: '没有匹配的素材。', previous: '上一页', next: '下一页',
    insert: '插入当前画布', create: '用模板新建', current: '正在应用…',
    insertSymbol: (name: string) => `插入 ${name}`,
    replace: (name: string) => `将所选节点换成 ${name}`,
    overview: (nodes: number, edges: number) => `${nodes} 个节点 · ${edges} 条连线`,
    pagination: (page: number, pages: number) => `第 ${page} / ${pages} 页`,
  },
  en: {
    library: 'Library', close: 'Close library', symbols: 'Symbols', templates: 'Templates',
    search: 'Search names or aliases', category: 'Diagram type', all: 'All diagram types',
    loading: 'Loading the library…', loadFailed: 'The library could not be loaded.', retry: 'Retry',
    empty: 'No matching items.', previous: 'Previous page', next: 'Next page',
    insert: 'Insert into canvas', create: 'New from template', current: 'Applying…',
    insertSymbol: (name: string) => `Insert ${name}`,
    replace: (name: string) => `Replace the selected symbol with ${name}`,
    overview: (nodes: number, edges: number) => `${nodes} nodes · ${edges} connections`,
    pagination: (page: number, pages: number) => `Page ${page} of ${pages}`,
  },
};

const glyphs = {
  library: ['M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z'],
  close: ['M6 6l12 12M18 6L6 18'],
  search: ['M10.5 4a6.5 6.5 0 1 0 0 13a6.5 6.5 0 0 0 0 -13M16 16l4 4'],
  template: ['M4 4h16v16H4zM4 9h16M10 9v11'],
  swap: ['M4 7h15l-4 -4M20 17H5l4 4'],
  previous: ['M15 6l-6 6l6 6'],
  next: ['M9 6l6 6l-6 6'],
  fallback: ['M12 3l9 9l-9 9l-9 -9z'],
};

function VectorIcon({ paths, size = 20 }: { paths: string[]; size?: number }) {
  return (
    <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      {paths.map((path, index) => <path key={index} d={path} />)}
    </svg>
  );
}

function SymbolPreview({ entry }: { entry: SymbolEntry }) {
  const [paths, setPaths] = useState<string[]>();
  useEffect(() => {
    let active = true;
    loadVector(entry).then((vector) => {
      if (active && vector) setPaths(vector.paths);
    }).catch(() => {});
    return () => { active = false; };
  }, [entry]);
  return <VectorIcon paths={paths ?? glyphs.fallback} size={24} />;
}

function previewPoints(diagram: Diagram) {
  const incoming = new Map(diagram.nodes.map(({ id }) => [id, 0]));
  const outgoing = new Map<string, string[]>();
  const ranks = new Map(diagram.nodes.map(({ id }) => [id, 0]));
  for (const { source, target } of diagram.edges) {
    incoming.set(target, (incoming.get(target) ?? 0) + 1);
    const next = outgoing.get(source) ?? [];
    next.push(target);
    outgoing.set(source, next);
  }
  const ready = diagram.nodes.filter(({ id }) => incoming.get(id) === 0).map(({ id }) => id);
  for (const id of ready) {
    for (const target of outgoing.get(id) ?? []) {
      ranks.set(target, Math.max(ranks.get(target) ?? 0, (ranks.get(id) ?? 0) + 1));
      const remaining = (incoming.get(target) ?? 0) - 1;
      incoming.set(target, remaining);
      if (remaining === 0) ready.push(target);
    }
  }
  const layers = new Map<number, string[]>();
  for (const { id } of diagram.nodes) {
    const rank = ranks.get(id) ?? 0;
    const layer = layers.get(rank) ?? [];
    layer.push(id);
    layers.set(rank, layer);
  }
  const lastRank = Math.max(0, ...layers.keys());
  const vertical = diagram.direction === 'DOWN';
  const points = new Map<string, { x: number; y: number }>();
  for (const [rank, ids] of layers) {
    ids.forEach((id, index) => {
      const primary = lastRank ? rank / lastRank : 0.5;
      const secondary = (index + 1) / (ids.length + 1);
      points.set(id, {
        x: 21 + (vertical ? secondary : primary) * 206,
        y: 13 + (vertical ? primary : secondary) * 62,
      });
    });
  }
  return points;
}

function TemplatePreview({ entry, language }: { entry: TemplateEntry; language: CatalogLanguage }) {
  const points = useMemo(() => previewPoints(entry.diagram), [entry]);
  const groupIndex = new Map(entry.diagram.groups?.map(({ id }, index) => [id, index]));
  const vertical = entry.diagram.direction === 'DOWN';
  return (
    <svg aria-hidden="true" className="nemo-library-template-graph" viewBox="0 0 248 88">
      {entry.diagram.edges.map(({ source, target }, index) => {
        const start = points.get(source);
        const end = points.get(target);
        if (!start || !end) return null;
        const middle = vertical ? (start.y + end.y) / 2 : (start.x + end.x) / 2;
        return <path key={index} d={vertical
          ? `M${start.x} ${start.y}V${middle}H${end.x}V${end.y}`
          : `M${start.x} ${start.y}H${middle}V${end.y}H${end.x}`} />;
      })}
      {entry.diagram.nodes.map((node) => {
        const point = points.get(node.id);
        if (!point) return null;
        const color = node.group ? groupIndex.get(node.group) ?? 0 : undefined;
        return (
          <rect key={node.id} data-group={color === undefined ? undefined : color % 3}
            x={point.x - 8} y={point.y - 5} width="16" height="10" rx="2">
            <title>{language === 'en' ? node.label_en ?? node.label : node.label}</title>
          </rect>
        );
      })}
    </svg>
  );
}

type LibraryProps = {
  language: CatalogLanguage;
  busy: boolean;
  canReplace: boolean;
  onInsert: (kind: CatalogKind, id: string) => void;
  onReplace: (id: string) => void;
  onCreate: (template: TemplateEntry) => void;
};

export function CanvasLibraryPanel({ language, busy, canReplace, onInsert, onReplace, onCreate }: LibraryProps) {
  const strings = copy[language];
  const panelId = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
  const [catalog, setCatalog] = useState<Catalog>();
  const [loadError, setLoadError] = useState(false);
  const [retry, setRetry] = useState(0);
  const [kind, setKind] = useState<CatalogKind>('symbol');
  const [query, setQuery] = useState('');
  const [category, setCategory] = useState('');
  const [selectedTemplate, setSelectedTemplate] = useState('');
  const [page, setPage] = useState(0);
  const results = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open || catalog) return;
    let active = true;
    setLoadError(false);
    loadCatalog().then((loaded) => {
      if (active) setCatalog(loaded);
    }).catch(() => {
      if (active) setLoadError(true);
    });
    return () => { active = false; };
  }, [open, catalog, retry]);

  useEffect(() => {
    if (open) search.current?.focus();
  }, [open]);

  function close() {
    setOpen(false);
    trigger.current?.focus();
  }

  function resetPage() {
    setPage(0);
    results.current?.scrollTo(0, 0);
  }

  const symbols = useMemo(
    () => kind === 'symbol' ? searchCatalog(catalog?.symbols ?? [], query, category) : [],
    [catalog, kind, query, category],
  );
  const templates = useMemo(
    () => kind === 'template' ? searchCatalog(catalog?.templates ?? [], query, category) : [],
    [catalog, kind, query, category],
  );
  const detail = templates.find((item) => item.id === selectedTemplate);
  const pages = Math.max(1, Math.ceil(symbols.length / PAGE_SIZE));
  const visibleSymbols = symbols.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE);

  return (
    <div className={`nemo-library ${ATTACHED_ELEMENT_CLASS_NAME}`}
      onPointerDown={(event) => event.stopPropagation()}
      onCopy={(event) => event.stopPropagation()}
      onCut={(event) => event.stopPropagation()}
      onPaste={(event) => event.stopPropagation()}
      onKeyDown={(event) => {
        event.stopPropagation();
        if (open && event.key === 'Escape') {
          event.preventDefault();
          close();
        }
      }}>
      <button ref={trigger} className="nemo-library-trigger" type="button" aria-controls={panelId}
        aria-expanded={open} onClick={() => open ? close() : setOpen(true)}>
        <VectorIcon paths={glyphs.library} size={15} />
        {strings.library}
      </button>
      {open && (
        <section id={panelId} className="nemo-library-panel" aria-label={strings.library}>
          <div className="nemo-library-header">
            <div className="nemo-library-tabs" role="group" aria-label={strings.library}>
              <button type="button" aria-pressed={kind === 'symbol'} onClick={() => {
                setKind('symbol');
                resetPage();
              }}>{strings.symbols}</button>
              <button type="button" aria-pressed={kind === 'template'} onClick={() => {
                setKind('template');
                resetPage();
              }}>{strings.templates}</button>
            </div>
            <button className="nemo-library-icon-button" type="button" aria-label={strings.close} title={strings.close}
              onClick={close}><VectorIcon paths={glyphs.close} size={16} /></button>
          </div>
          <label className="nemo-library-search">
            <VectorIcon paths={glyphs.search} size={17} />
            <input ref={search} type="search" aria-label={strings.search} placeholder={strings.search} value={query}
              onChange={(event) => {
                setQuery(event.currentTarget.value);
                resetPage();
              }} />
          </label>
          <select className="nemo-library-category" aria-label={strings.category} value={category}
            onChange={(event) => {
              setCategory(event.currentTarget.value);
              resetPage();
            }}>
            <option value="">{strings.all}</option>
            {catalog?.categories.map((item) => <option key={item.id} value={item.id}>{item[language]}</option>)}
          </select>
          <div className="nemo-library-results" ref={results}>
            {loadError && <div className="nemo-library-empty" role="status">
              {strings.loadFailed}
              <button type="button" onClick={() => setRetry((attempt) => attempt + 1)}>{strings.retry}</button>
            </div>}
            {!loadError && !catalog && <div className="nemo-library-empty" role="status">{strings.loading}</div>}
            {catalog && !symbols.length && !templates.length &&
              <div className="nemo-library-empty" role="status">{strings.empty}</div>}
            {!!symbols.length && (
              <ul className="nemo-library-grid">
                {visibleSymbols.map((entry) => (
                  <li key={entry.id} className="nemo-library-symbol" data-category={entry.categories[0]}>
                    <button type="button" disabled={busy} title={strings.insertSymbol(entry[language])}
                      aria-label={strings.insertSymbol(entry[language])} onClick={() => onInsert('symbol', entry.id)}
                      draggable={!busy}
                      onDragStart={(event) => {
                        event.dataTransfer.setData(LIBRARY_DRAG_TYPE, entry.id);
                        event.dataTransfer.effectAllowed = 'copy';
                      }}>
                      <SymbolPreview entry={entry} />
                      <span>{entry[language]}</span>
                    </button>
                    {canReplace && (
                      <button type="button" className="nemo-library-icon-button nemo-library-swap"
                        disabled={busy} title={strings.replace(entry[language])}
                        aria-label={strings.replace(entry[language])} onClick={() => onReplace(entry.id)}>
                        <VectorIcon paths={glyphs.swap} size={13} />
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            )}
            {!!templates.length && (
              <ul className="nemo-library-template-list">
                {templates.map((entry) => (
                  <li key={entry.id}>
                    <button type="button" aria-pressed={detail?.id === entry.id}
                      onClick={() => setSelectedTemplate((selected) => selected === entry.id ? '' : entry.id)}>
                      <VectorIcon paths={glyphs.template} size={17} />
                      <span>{entry[language]}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
          {kind === 'symbol' && pages > 1 && (
            <nav className="nemo-library-pagination" aria-label={strings.pagination(page + 1, pages)}>
              <button className="nemo-library-icon-button" type="button" aria-label={strings.previous}
                title={strings.previous} disabled={page === 0} onClick={() => {
                  setPage(page - 1);
                  results.current?.scrollTo(0, 0);
                }}><VectorIcon paths={glyphs.previous} size={16} /></button>
              <span aria-live="polite">{strings.pagination(page + 1, pages)}</span>
              <button className="nemo-library-icon-button" type="button" aria-label={strings.next}
                title={strings.next} disabled={page + 1 >= pages} onClick={() => {
                  setPage(page + 1);
                  results.current?.scrollTo(0, 0);
                }}><VectorIcon paths={glyphs.next} size={16} /></button>
            </nav>
          )}
          {detail && (
            <div className="nemo-library-template-detail">
              <strong>{detail[language]}</strong>
              <p>{strings.overview(detail.diagram.nodes.length, detail.diagram.edges.length)}</p>
              <TemplatePreview entry={detail} language={language} />
              <div className="nemo-library-actions">
                <button type="button" disabled={busy} onClick={() => onInsert('template', detail.id)}>{strings.insert}</button>
                <button type="button" disabled={busy} onClick={() => onCreate(detail)}>{strings.create}</button>
              </div>
            </div>
          )}
          {busy && <div className="nemo-library-status" role="status">{strings.current}</div>}
        </section>
      )}
    </div>
  );
}
