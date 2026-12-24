import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';

export interface WorkspaceItem {
  id: string;
  title: string;
  cols: number;
  rows: number;
  content: ReactNode;
}

interface WindowLayout { order: number; cols: number; rows: number }
const STORAGE_KEY = 'marron.workspace.layout.v1';

function initialLayout(items: WorkspaceItem[]): Record<string, WindowLayout> {
  const defaults = Object.fromEntries(items.map((item, order) => [item.id, { order, cols: item.cols, rows: item.rows }]));
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '{}') as Record<string, Partial<WindowLayout>>;
    for (const item of items) {
      const value = saved[item.id];
      if (!value) continue;
      defaults[item.id] = {
        order: Number.isInteger(value.order) ? value.order! : defaults[item.id].order,
        cols: Number.isInteger(value.cols) ? Math.min(12, Math.max(2, value.cols!)) : item.cols,
        rows: Number.isInteger(value.rows) ? Math.min(12, Math.max(2, value.rows!)) : item.rows,
      };
    }
  } catch { /* Use the default layout when saved browser data is unavailable. */ }
  return defaults;
}

export function WorkspaceGrid({ items }: { items: WorkspaceItem[] }) {
  const [layout, setLayout] = useState(() => initialLayout(items));
  const [draggedId, setDraggedId] = useState<string | null>(null);
  const gridRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    try { localStorage.setItem(STORAGE_KEY, JSON.stringify(layout)); } catch { /* Layout still works for this session. */ }
  }, [layout]);

  const reset = () => setLayout(Object.fromEntries(items.map((item, order) => [item.id, { order, cols: item.cols, rows: item.rows }])));
  const resize = (id: string, dx: number, dy: number, base: WindowLayout) => {
    const colWidth = Math.max(1, (gridRef.current?.clientWidth ?? 1200) / 12);
    setLayout((prev) => ({
      ...prev,
      [id]: {
        ...prev[id],
        cols: Math.min(12, Math.max(2, base.cols + Math.round(dx / colWidth))),
        rows: Math.min(12, Math.max(2, base.rows + Math.round(dy / 94))),
      },
    }));
  };
  const move = (from: string, to: string) => {
    if (from === to) return;
    const ordered = [...items].sort((a, b) => layout[a.id].order - layout[b.id].order);
    const fromIndex = ordered.findIndex((item) => item.id === from);
    const toIndex = ordered.findIndex((item) => item.id === to);
    if (fromIndex < 0 || toIndex < 0) return;
    ordered.splice(toIndex, 0, ...ordered.splice(fromIndex, 1));
    setLayout((prev) => ({ ...prev, ...Object.fromEntries(ordered.map((item, order) => [item.id, { ...prev[item.id], order }])) }));
  };

  return <section className="workspace-shell">
    <div className="workspace-actions"><span>窗口可拖动换位，也可拖右下角调整大小</span><button className="btn sm" onClick={reset}>恢复默认布局</button></div>
    <main className="workspace workspace-grid" ref={gridRef}>
      {[...items].sort((a, b) => layout[a.id].order - layout[b.id].order).map((item) => {
        const size = layout[item.id];
        return <section
          key={item.id}
          className={`workspace-window${draggedId === item.id ? ' is-dragged' : ''}`}
          style={{ '--window-cols': size.cols, '--window-cols-mobile': Math.min(6, size.cols), '--window-rows': size.rows } as CSSProperties}
          onDragOver={(event) => event.preventDefault()}
          onDrop={(event) => { event.preventDefault(); const from = event.dataTransfer.getData('text/plain') || draggedId; if (from) move(from, item.id); setDraggedId(null); }}
        >
          <div className="window-toolbar">
            <button
              className="window-drag-handle"
              draggable
              title={`拖动以移动「${item.title}」窗口`}
              aria-label={`拖动以移动${item.title}窗口`}
              onDragStart={(event) => { setDraggedId(item.id); event.dataTransfer.effectAllowed = 'move'; event.dataTransfer.setData('text/plain', item.id); }}
              onDragEnd={() => setDraggedId(null)}
            ><span aria-hidden="true">⠿</span><b>{item.title}</b><small>拖动</small></button>
            <span className="window-size-label">{size.cols} × {size.rows}</span>
          </div>
          <div className="window-content">{item.content}</div>
          <ResizeHandle onResize={(dx, dy, start) => resize(item.id, dx, dy, start)} layout={size} />
        </section>;
      })}
    </main>
  </section>;
}

function ResizeHandle({ onResize, layout }: { onResize: (dx: number, dy: number, start: WindowLayout) => void; layout: WindowLayout }) {
  const start = useRef<{ x: number; y: number; layout: WindowLayout } | null>(null);
  return <div
    className="window-resize-handle"
    role="slider"
    aria-label="调整窗口大小"
    aria-valuetext={`${layout.cols} 列，${layout.rows} 行`}
    tabIndex={0}
    onPointerDown={(event) => { event.preventDefault(); event.currentTarget.setPointerCapture(event.pointerId); start.current = { x: event.clientX, y: event.clientY, layout: { ...layout } }; }}
    onPointerMove={(event) => { if (!start.current || (event.buttons & 1) !== 1) return; onResize(event.clientX - start.current.x, event.clientY - start.current.y, start.current.layout); }}
    onPointerUp={(event) => { start.current = null; if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId); }}
  />;
}
