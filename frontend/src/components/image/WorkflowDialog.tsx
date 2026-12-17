import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Copy, Check, Download, X } from "lucide-react";
import toast from "react-hot-toast";
import ModalShell from "../common/ModalShell";
import WorkflowGraph from "./WorkflowGraph";
import { copyText } from "../../utils/clipboard";
import type { GenerationMetadata } from "../../types";

/**
 * The ComfyUI workflow in a large dialog: a node graph and the raw JSON.
 *
 * Portalled to `document.body` so it stacks above the gallery's inline z-50
 * generation-info modal (this dialog's `.dialog-bg` is z-60) and is not clipped
 * by any panel it is opened from. React events still bubble through a portal to
 * the opener's ancestors, so the wrapper stops click and key events: the
 * gallery's backdrop must not close under it, nor the detail page's hotkeys fire
 * while the find box has focus.
 */

const MAX_MATCHES = 2000;

interface Props {
  workflow: Record<string, unknown>;
  trace?: GenerationMetadata["trace"];
  /** Image filename, used to name the downloaded file. */
  filename?: string;
  onClose: () => void;
}

function downloadName(filename?: string): string {
  const stem = (filename ?? "").replace(/\.[^./\\]+$/, "").replace(/[^\w.\- ]+/g, "_").trim();
  return `${stem || "comfyui"}-workflow.json`;
}

function findMatches(text: string, query: string): number[] {
  if (!query) return [];
  const hay = text.toLowerCase();
  const needle = query.toLowerCase();
  const out: number[] = [];
  let i = hay.indexOf(needle);
  while (i !== -1 && out.length < MAX_MATCHES) {
    out.push(i);
    i = hay.indexOf(needle, i + needle.length);
  }
  return out;
}

export default function WorkflowDialog({ workflow, trace, filename, onClose }: Props) {
  const json = useMemo(() => {
    try { return JSON.stringify(workflow, null, 2) ?? ""; } catch { return ""; }
  }, [workflow]);
  const hasGraph = Array.isArray(workflow.nodes) && workflow.nodes.length > 0;
  const [tab, setTab] = useState<"graph" | "json">(hasGraph ? "graph" : "json");
  const [copied, setCopied] = useState(false);
  const copiedTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [query, setQuery] = useState("");
  const [current, setCurrent] = useState(0);
  const currentRef = useRef<HTMLElement | null>(null);

  useEffect(() => () => { if (copiedTimer.current) clearTimeout(copiedTimer.current); }, []);

  // The wrapper's onKeyDown only sees keys while focus is inside the dialog. When focus
  // falls to <body> (the node panel's close button unmounts under it), page hotkeys on
  // window (the detail page's arrows, Delete, Space, label keys) would act on the image
  // behind. Stop them here, in the capture phase. Escape still passes, so
  // useModalBehavior's document fallback can close the dialog.
  const rootRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") return;
      if (e.target instanceof Node && rootRef.current?.contains(e.target)) return;
      e.stopPropagation();
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, []);

  const matches = useMemo(() => findMatches(json, query), [json, query]);
  const cur = matches.length ? Math.min(current, matches.length - 1) : 0;

  useEffect(() => {
    currentRef.current?.scrollIntoView({ block: "center" });
  }, [cur, matches, tab]);

  const body = useMemo(() => {
    if (!query || matches.length === 0) return json;
    const parts: React.ReactNode[] = [];
    let last = 0;
    matches.forEach((start, i) => {
      if (start > last) parts.push(json.slice(last, start));
      const isCur = i === cur;
      parts.push(
        <mark
          key={start}
          ref={isCur ? (el) => { currentRef.current = el; } : undefined}
          style={{
            background: isCur ? "var(--accent)" : "var(--warn-bg)",
            color: isCur ? "var(--on-accent)" : "var(--warn)",
            borderRadius: 2,
          }}
        >
          {json.slice(start, start + query.length)}
        </mark>,
      );
      last = start + query.length;
    });
    parts.push(json.slice(last));
    return parts;
  }, [json, query, matches, cur]);

  const copy = () => {
    void copyText(json).then((ok) => {
      if (!ok) { toast.error("Could not copy to the clipboard"); return; }
      setCopied(true);
      if (copiedTimer.current) clearTimeout(copiedTimer.current);
      copiedTimer.current = setTimeout(() => setCopied(false), 1500);
    });
  };

  const download = () => {
    const url = URL.createObjectURL(new Blob([json], { type: "application/json" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = downloadName(filename);
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  const step = (dir: 1 | -1) => {
    if (matches.length === 0) return;
    setCurrent((cur + dir + matches.length) % matches.length);
  };

  const tabBtn = (id: "graph" | "json", label: string, disabled = false) => (
    <button
      type="button"
      role="tab"
      aria-selected={tab === id}
      disabled={disabled}
      onClick={() => setTab(id)}
      className="btn btn-ghost"
      style={{
        color: tab === id ? "var(--accent-text)" : undefined,
        borderBottom: tab === id ? "2px solid var(--accent-text)" : "2px solid transparent",
        borderRadius: 0,
        opacity: disabled ? 0.4 : 1,
      }}
    >
      {label}
    </button>
  );

  return createPortal(
    <div ref={rootRef} onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
      <ModalShell
        label="ComfyUI workflow"
        onClose={onClose}
        closeOnBackdrop
        style={{
          width: "92vw", maxWidth: "100%", height: "88vh", maxHeight: "100%",
          padding: 0, display: "flex", flexDirection: "column", overflow: "hidden",
        }}
      >
        <div
          data-testid="workflow-dialog"
          style={{ display: "flex", flexDirection: "column", flex: 1, minHeight: 0 }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 8, padding: "8px 12px", borderBottom: "1px solid var(--line)" }}>
            <h3 style={{ margin: 0, marginRight: 8 }}>Workflow</h3>
            <div role="tablist" aria-label="Workflow view" style={{ display: "flex" }}>
              {tabBtn("graph", "Graph", !hasGraph)}
              {tabBtn("json", "JSON")}
            </div>
            <div style={{ flex: 1 }} />
            <button type="button" className="btn btn-ghost" onClick={copy} style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
              {copied ? <Check size={13} className="text-accent-text" /> : <Copy size={13} />}
              Copy
            </button>
            <button type="button" className="btn btn-ghost" onClick={download} style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
              <Download size={13} />
              Download .json
            </button>
            <button type="button" className="icon-btn" aria-label="Close" onClick={onClose} style={{ width: 26, height: 26 }}>
              <X size={14} />
            </button>
          </div>

          {tab === "json" && (
            <div style={{ display: "flex", alignItems: "center", gap: 8, padding: "6px 12px", borderBottom: "1px solid var(--line)" }}>
              <input
                type="search"
                aria-label="Find in JSON"
                placeholder="Find in JSON (Enter for next)"
                value={query}
                onChange={(e) => { setQuery(e.target.value); setCurrent(0); }}
                onKeyDown={(e) => {
                  if (e.key === "Enter") { e.preventDefault(); step(e.shiftKey ? -1 : 1); }
                }}
                style={{ width: 280, fontSize: 12 }}
              />
              {query && (
                <span style={{ fontSize: 11, color: "var(--fg-mute)" }}>
                  {matches.length === 0 ? "No matches" : `${cur + 1} / ${matches.length}${matches.length >= MAX_MATCHES ? "+" : ""}`}
                </span>
              )}
            </div>
          )}

          <div style={{ flex: 1, minHeight: 0, position: "relative" }}>
            {tab === "graph" && hasGraph ? (
              <WorkflowGraph workflow={workflow} trace={trace} />
            ) : (
              <div style={{ position: "absolute", inset: 0, overflow: "auto", background: "var(--surface-2)" }}>
                <pre
                  data-testid="workflow-json"
                  style={{
                    margin: 0, padding: 12, fontSize: 12, lineHeight: 1.5, color: "var(--fg)",
                    fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
                    whiteSpace: "pre-wrap", wordBreak: "break-word",
                  }}
                >
                  {body}
                </pre>
              </div>
            )}
          </div>
        </div>
      </ModalShell>
    </div>,
    document.body,
  );
}
