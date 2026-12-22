import React, { useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { Excalidraw, convertToExcalidrawElements } from "@excalidraw/excalidraw";
import "@excalidraw/excalidraw/index.css";
import "katex/dist/katex.min.css";
import katex from "katex";
import "./styles.css";
import { waitForSketchFonts } from "./sketchFonts.js";

// Load Excalidraw's canvas fonts from the local dist/fonts folder (no CDN).
window.EXCALIDRAW_ASSET_PATH = new URL("./", window.location.href).toString();

// ------------------------------------------------------------------ Excalidraw scene builder
const PALETTE = {
  blue: { stroke: "#1971c2", bg: "#d7e8ff" },
  red: { stroke: "#e03131", bg: "#ffe0e0" },
  green: { stroke: "#2f9e44", bg: "#d9f3e1" },
  orange: { stroke: "#e8590c", bg: "#ffe8d3" },
  violet: { stroke: "#6741d9", bg: "#e8e1ff" },
  gray: { stroke: "#495057", bg: "#eef0f3" },
  black: { stroke: "#1e1e1e", bg: "#f4f1e8" },
};
const TEXT_SIZES = { s: 15, m: 19, l: 25 };

function colorOf(name) {
  return PALETTE[name] || PALETTE.black;
}

function textSkeleton(x, y, text, color, size, fontSize) {
  return {
    type: "text",
    x,
    y,
    text: String(text || ""),
    fontSize: fontSize || TEXT_SIZES[size] || 19,
    strokeColor: color.stroke,
    textAlign: "left",
    verticalAlign: "top",
  };
}

function arrowLabelSkeleton(from, to, label, color) {
  const [x1, y1] = from;
  const [x2, y2] = to;
  const dx = x2 - x1;
  const dy = y2 - y1;
  const len = Math.hypot(dx, dy) || 1;
  // offset label to the side of the arrow so it doesn't sit on the line
  const ox = (-dy / len) * 16;
  const oy = (dx / len) * 16;
  const lx = (x1 + x2) / 2 + (dx >= 0 ? ox : -ox);
  const ly = (y1 + y2) / 2 + (dy >= 0 ? oy : -oy);
  return textSkeleton(Math.max(8, lx), Math.max(8, ly), label, color, "s", 16);
}

export function buildExcalidrawElements(elements) {
  const skeletons = [];
  for (const el of elements || []) {
    const c = colorOf(el.color);
    try {
      if (el.kind === "box") {
        const shape = el.shape === "ellipse" ? "ellipse" : el.shape === "diamond" ? "diamond" : "rectangle";
        const sk = {
          type: shape,
          x: el.x,
          y: el.y,
          width: el.w,
          height: el.h,
          strokeColor: c.stroke,
          backgroundColor: c.bg,
          fillStyle: "solid",
          strokeWidth: 2,
          roughness: 1,
          roundness: shape === "rectangle" ? { type: 3 } : undefined,
        };
        if (el.text) {
          sk.label = {
            text: el.text,
            fontSize: 17,
            strokeColor: "#1a1d24",
            textAlign: "center",
            verticalAlign: "middle",
          };
        }
        skeletons.push(sk);
      } else if (el.kind === "arrow" || el.kind === "line") {
        const [x1, y1] = el.from;
        const [x2, y2] = el.to;
        const dx = x2 - x1;
        const dy = y2 - y1;
        const sk = {
          type: el.kind,
          x: x1,
          y: y1,
          width: dx,
          height: dy,
          // Explicit points keep vertical arrows/lines from falling back to
          // Excalidraw's default 100px width and turning diagonal.
          points: [[0, 0], [dx, dy]],
          strokeColor: c.stroke,
          strokeWidth: el.kind === "arrow" ? 2.4 : 2,
          strokeStyle: el.dashed ? "dashed" : "solid",
          roughness: 1,
          // arrow head a bit smaller than the giant default for clean diagrams
          endArrowhead: el.kind === "arrow" ? "arrow" : null,
        };
        skeletons.push(sk);
        if (el.kind === "arrow" && el.label) {
          skeletons.push(arrowLabelSkeleton(el.from, el.to, el.label, c));
        }
      } else if (el.kind === "curve") {
        const pts = el.points || [];
        if (pts.length >= 2) {
          const [x0, y0] = pts[0];
          const local = pts.map(([px, py]) => [px - x0, py - y0]);
          skeletons.push({
            type: "line",
            x: x0,
            y: y0,
            points: local,
            strokeColor: c.stroke,
            strokeWidth: 2.2,
            roughness: 1,
          });
          if (el.label) {
            const mid = pts[Math.floor(pts.length / 2)];
            skeletons.push(textSkeleton(mid[0] + 10, mid[1] - 24, el.label, c, "s", 16));
          }
        }
      } else if (el.kind === "text") {
        skeletons.push(textSkeleton(el.x, el.y, el.text, c, el.size));
      }
    } catch (e) {
      // ignore a malformed primitive and keep the rest of the sketch
    }
  }
  return convertToExcalidrawElements(skeletons, { regenerateIds: true });
}

// ------------------------------------------------------------------ KaTeX formula
const FORMULA_BASE_PX = 17.5;

// Shrink a formula just enough to fit the card width (readable minimum ~56%),
// and let it scroll horizontally only when it is still too wide after that.
function fitFormula(outer, inner) {
  if (!outer || !inner) return;
  const avail = outer.clientWidth;
  if (avail <= 8) return;
  inner.style.fontSize = `${FORMULA_BASE_PX}px`;
  inner.style.width = "max-content";
  const natural = inner.getBoundingClientRect().width;
  inner.style.width = "";
  if (!natural || !isFinite(natural)) return;
  let size = FORMULA_BASE_PX;
  const room = Math.max(40, avail - 4);
  if (natural > room) {
    size = Math.max(FORMULA_BASE_PX * 0.56, FORMULA_BASE_PX * (room / natural));
  }
  inner.style.fontSize = `${size.toFixed(2)}px`;
  outer.classList.toggle("formula-scrollable", inner.scrollWidth > avail + 1);
}

function Formula({ tex }) {
  const outerRef = useRef(null);
  const ref = useRef(null);
  useEffect(() => {
    if (!ref.current) return;
    try {
      katex.render(tex || "", ref.current, {
        displayMode: true,
        throwOnError: false,
        strict: "ignore",
        trust: false,
      });
    } catch (e) {
      ref.current.textContent = tex;
    }
    const outer = outerRef.current;
    const inner = ref.current;
    let lastW = -1;
    let frame = 0;
    const run = (force) => {
      if (!outer || !inner) return;
      const w = outer.clientWidth;
      if (!force && w === lastW) return;
      lastW = w;
      fitFormula(outer, inner);
    };
    run(true);
    frame = requestAnimationFrame(() => run(true));
    const timers = [setTimeout(() => run(true), 80), setTimeout(() => run(true), 350)];
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(() => run(true)).catch(() => {});
    }
    let ro = null;
    if (typeof ResizeObserver !== "undefined" && outer) {
      ro = new ResizeObserver(() => run(false));
      ro.observe(outer);
    }
    return () => {
      cancelAnimationFrame(frame);
      timers.forEach(clearTimeout);
      if (ro) ro.disconnect();
    };
  }, [tex]);
  return (
    <div className="formula-scroll" ref={outerRef}>
      <div className="formula-tex" ref={ref} />
    </div>
  );
}

// ------------------------------------------------------------------ Excalidraw sketch view
function SketchView({ card, editable }) {
  const [fontTick, setFontTick] = useState(0);
  const elements = useMemo(
    () => buildExcalidrawElements(card.elements),
    [card, fontTick]
  );
  const [api, setApi] = useState(null);
  const [expanded, setExpanded] = useState(false);
  const appliedElements = useRef(null);
  const fitRef = useRef(() => {});
  const dense = (card.elements || []).length > 22;
  const initialData = useMemo(
    () => ({
      elements,
      appState: { viewBackgroundColor: "#fffdf7" },
      scrollToContent: true,
    }),
    [elements]
  );
  useEffect(() => {
    if (!api) return;
    const fit = () => {
      try {
        api.scrollToContent(elements, {
          fitToViewport: true,
          viewportZoomFactor: 0.9,
          animate: false,
        });
      } catch (e) {}
    };
    fitRef.current = fit;
    fit();
    const t = setTimeout(fit, 220);
    return () => clearTimeout(t);
  }, [api, elements]);
  useEffect(() => {
    if (!api) return undefined;
    let cancelled = false;
    waitForSketchFonts(document).then((ok) => {
      if (ok && !cancelled) setFontTick((t) => t + 1);
    });
    return () => {
      cancelled = true;
    };
  }, [api]);
  useEffect(() => {
    if (!api || !elements) return;
    if (appliedElements.current === elements) return;
    const first = appliedElements.current === null;
    appliedElements.current = elements;
    if (!first) {
      try {
        api.updateScene({ elements });
      } catch (e) {}
    }
  }, [api, elements]);
  useEffect(() => {
    if (!api) return;
    const t = setTimeout(() => {
      try {
        fitRef.current();
      } catch (e) {}
    }, 280);
    return () => clearTimeout(t);
  }, [api, expanded]);
  const zoomBy = (factor) => {
    if (!api) return;
    try {
      const st = api.getAppState();
      const cur = (st.zoom && st.zoom.value) || 1;
      const next = Math.min(4, Math.max(0.15, cur * factor));
      api.updateScene({ appState: { zoom: { value: next } } });
    } catch (e) {}
  };
  return (
    <div
      className={`sketch-wrap ${editable ? "sketch-edit" : "sketch-view"} ${expanded ? "sketch-expanded" : ""}`}
      style={!expanded && dense ? { height: 460 } : undefined}
    >
      <Excalidraw
        excalidrawAPI={setApi}
        initialData={initialData}
        viewModeEnabled={!editable}
        theme="light"
      />
      <div
        className="sketch-tools"
        onPointerDown={(e) => e.stopPropagation()}
        onMouseDown={(e) => e.stopPropagation()}
      >
        <button type="button" title="Zoom out" aria-label="Zoom out" onClick={() => zoomBy(1 / 1.25)}>
          −
        </button>
        <button type="button" title="Zoom in" aria-label="Zoom in" onClick={() => zoomBy(1.25)}>
          +
        </button>
        <button type="button" title="Fit sketch to card" onClick={() => fitRef.current()}>
          Fit
        </button>
        <button
          type="button"
          title={expanded ? "Collapse sketch" : "Expand sketch"}
          aria-label={expanded ? "Collapse sketch" : "Expand sketch"}
          onClick={() => setExpanded((v) => !v)}
        >
          {expanded ? "⤡" : "⤢"}
        </button>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ cards
function TypeBadge({ type }) {
  const meta =
    type === "formula"
      ? { label: "Formula", cls: "badge-formula" }
      : type === "diagram"
      ? { label: "Sketch", cls: "badge-diagram" }
      : { label: "Image", cls: "badge-image" };
  return (
    <span className={`type-badge ${meta.cls}`}>
      <span className="badge-dot" />
      {meta.label}
    </span>
  );
}

function Card({ card, editable }) {
  if (card.type === "formula") {
    return (
      <article className="paper-card card-formula">
        <header className="card-head">
          <TypeBadge type="formula" />
          <h3>{card.title || "Formula"}</h3>
        </header>
        <div className="formula-list">
          {(card.latex && card.latex.length ? card.latex : [""]).map((tex, i) => (
            <Formula key={i} tex={tex} />
          ))}
        </div>
        {card.caption ? <p className="card-caption">{card.caption}</p> : null}
      </article>
    );
  }
  if (card.type === "diagram") {
    return (
      <article className="paper-card card-diagram">
        <header className="card-head">
          <TypeBadge type="diagram" />
          <h3>{card.title || "Sketch"}</h3>
        </header>
        <SketchView card={card} editable={editable} />
        {card.caption ? (
          <div className="sketch-caption-row">
            <span className="hint-dot" />
            <p className="card-caption">{card.caption}</p>
          </div>
        ) : null}
      </article>
    );
  }
  if (card.type === "image") {
    return (
      <article className="paper-card card-image">
        <header className="card-head">
          <TypeBadge type="image" />
          <h3>{card.title || "Reference image"}</h3>
        </header>
        {card.data_url ? (
          <div className="image-frame">
            <img src={card.data_url} alt={card.caption || card.title || "Reference"} />
          </div>
        ) : (
          <div className="image-error">
            {card.error || "No image could be loaded for this card."}
          </div>
        )}
        {card.caption ? <p className="card-caption image-caption">{card.caption}</p> : null}
        {card.credit || card.source ? (
          <p className="card-credit">
            {[card.image_title, card.credit].filter(Boolean).join(" · ")}
            {card.page_url ? (
              <>
                {" · "}
                <a href={card.page_url} target="_blank" rel="noreferrer">
                  source
                </a>
              </>
            ) : null}
          </p>
        ) : null}
      </article>
    );
  }
  return null;
}

// ------------------------------------------------------------------ shell
function EmptyBoard() {
  return (
    <div className="empty-board">
      <div className="empty-orbit">
        <div className="orbit-ring ring-a" />
        <div className="orbit-ring ring-b" />
        <div className="orbit-core">{}</div>
      </div>
      <h2>Your study board is clear</h2>
      <p>
        While you talk, ask for a <b>diagram</b>, a <b>formula</b>, or a{" "}
        <b>reference picture</b> and it will appear here.
      </p>
      <div className="empty-examples">
        <span>“draw a free-body diagram…”</span>
        <span>“show the formula for…”</span>
        <span>“find a picture of…”</span>
      </div>
    </div>
  );
}

function fmtTime(ms) {
  try {
    const d = new Date(ms * 1000);
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch (e) {
    return "";
  }
}

function App() {
  const [board, setBoard] = useState({ pages: [], activeId: null });
  const [selectedId, setSelectedId] = useState(null);
  const [editable, setEditable] = useState(false);
  const scrollRef = useRef(null);

  useEffect(() => {
    const timer = setTimeout(() => {
      if (scrollRef.current) scrollRef.current.scrollTop = 0;
    }, 320);
    return () => clearTimeout(timer);
  }, [selectedId, board]);

  useEffect(() => {
    const apply = (payload) => {
      if (!payload || !Array.isArray(payload.pages)) return;
      setBoard(payload);
      setSelectedId(payload.activeId || payload.pages[0]?.id || null);
    };
    window.__dsvApplyBoard = apply;
    window.setBoard = apply;
    if (window.__pendingBoard) {
      apply(window.__pendingBoard);
      delete window.__pendingBoard;
    }
    window.setBoardEditable = (v) => setEditable(!!v);
    if (typeof window.__pendingEditable === "boolean") {
      setEditable(window.__pendingEditable);
      delete window.__pendingEditable;
    }
    return () => {};
  }, []);

  const pages = board.pages || [];
  const activePage = pages.find((p) => p.id === selectedId) || pages[0] || null;

  return (
    <div className="board-shell">
      {pages.length === 0 ? (
        <EmptyBoard />
      ) : (
        <>
          <aside className="page-rail">
            <div className="rail-title">Pages</div>
            <div className="rail-list">
              {pages.map((p, i) => (
                <button
                  key={p.id}
                  className={`page-chip ${activePage && p.id === activePage.id ? "active" : ""}`}
                  onClick={() => setSelectedId(p.id)}
                  title={p.title}
                >
                  <span className="chip-index">{pages.length - i}</span>
                  <span className="chip-body">
                    <span className="chip-title">{p.title || "Study page"}</span>
                    <span className="chip-sub">
                      {(p.cards || []).length} card{(p.cards || []).length === 1 ? "" : "s"} · {fmtTime(p.created)}
                    </span>
                  </span>
                </button>
              ))}
            </div>
            <div className="rail-foot">Scroll to pan · pinch / Ctrl+scroll to zoom · use − + Fit on a sketch</div>
          </aside>
          <main className="card-scroll" ref={scrollRef}>
            <div className="page-heading">
              <div>
                <div className="eyebrow">Study page</div>
                <h1>{activePage?.title || "Study Board"}</h1>
                {activePage?.query ? (
                  <div className="page-query">for “{activePage.query}”</div>
                ) : null}
              </div>
              <div className="page-count">
                {(activePage?.cards || []).length} card{(activePage?.cards || []).length === 1 ? "" : "s"}
              </div>
            </div>
            {(activePage?.cards || []).map((c, i) => (
              <Card key={`${activePage.id}-${i}`} card={c} editable={editable} />
            ))}
            {activePage?.errors?.length ? (
              <div className="card-note">{activePage.errors.join(" ")}</div>
            ) : null}
            <div className="scroll-pad" />
          </main>
        </>
      )}
    </div>
  );
}

const rootEl = document.getElementById("root");
if (rootEl) {
  createRoot(rootEl).render(<App />);
}
