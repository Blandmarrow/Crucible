import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronRight } from "lucide-react";
import { datasetExportsKey, exportApi, type DatasetExportRecord } from "../../api/export";

const KIND_LABELS: Record<string, string> = {
  kohya: "Kohya",
  aitoolkit: "AI-Toolkit",
  plain: "Plain",
};

const PART_LABELS: Record<string, string> = {
  keep: "Keep",
  runner_up: "Runner-ups",
  extra: "Extra copies",
};

function relativeTime(iso: string): string {
  const diffMs = Date.now() - new Date(iso).getTime();
  if (Number.isNaN(diffMs)) return iso;
  const mins = Math.floor(diffMs / 60_000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days}d ago`;
  return new Date(iso).toLocaleDateString();
}

function SidecarBadge({ rec }: { rec: DatasetExportRecord }) {
  if (rec.sidecar_status === "ok") {
    return (
      <span
        className="badge good"
        title=".crucible-export.json sidecar is present and matches this export"
      >
        sidecar ok
      </span>
    );
  }
  if (rec.sidecar_status === "stale") {
    return (
      <span
        className="badge warn"
        title=".crucible-export.json was marked stale after a partial overwrite"
      >
        sidecar stale
      </span>
    );
  }
  return (
    <span
      className="badge"
      title=".crucible-export.json was not found in the recorded output folder (folder may have been moved or overwritten)"
    >
      sidecar missing
    </span>
  );
}

export default function RecentExportsCard({ datasetId }: { datasetId: string }) {
  const [expanded, setExpanded] = useState(true);

  const { data: exportsList = [], isLoading } = useQuery({
    queryKey: datasetExportsKey(datasetId),
    queryFn: () => exportApi.listExports(datasetId, 20),
    enabled: !!datasetId,
    staleTime: 15_000,
  });

  return (
    <div className="panel" data-testid="recent-exports-card">
      <button
        type="button"
        className="fold-h"
        aria-expanded={expanded}
        onClick={() => setExpanded((v) => !v)}
        style={{ padding: "12px 18px" }}
        data-testid="recent-exports-toggle"
      >
        {expanded ? <ChevronDown size={13} style={{ color: "var(--fg-dim)" }} /> : <ChevronRight size={13} style={{ color: "var(--fg-dim)" }} />}
        <span className="fold-name">Recent exports</span>
        <span className="mono" style={{ fontSize: 11, color: "var(--fg-dim)" }}>
          {exportsList.length}
        </span>
      </button>

      {expanded && (
        <div style={{ borderTop: "1px solid var(--line)", padding: "10px 14px", display: "flex", flexDirection: "column", gap: 8 }}>
          {isLoading ? (
            <div style={{ fontSize: 12, color: "var(--fg-dim)" }}>Loading exports…</div>
          ) : exportsList.length === 0 ? (
            <div style={{ fontSize: 12, color: "var(--fg-dim)" }} data-testid="recent-exports-empty">
              No recorded exports yet. Completed exports appear here with snapshot and sidecar provenance.
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 8, maxHeight: 320, overflowY: "auto" }}>
              {exportsList.map((rec) => {
                const snapLabel = rec.version_name || (rec.version_id ? rec.version_id.slice(0, 8) : null);
                const partText = rec.image_set_part ? (PART_LABELS[rec.image_set_part] ?? rec.image_set_part) : null;
                return (
                  <div
                    key={rec.id}
                    data-testid={`recent-export-row-${rec.id}`}
                    style={{
                      padding: "8px 10px",
                      borderRadius: "var(--r)",
                      border: "1px solid var(--line)",
                      background: "var(--surface-2)",
                      display: "flex",
                      flexDirection: "column",
                      gap: 5,
                      fontSize: 11.5,
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                      <span className="mono" style={{ color: "var(--fg)", fontWeight: 500 }} title={`Export ID: ${rec.id}`}>
                        #{rec.id.slice(0, 8)}
                      </span>
                      <span className="badge solid">{KIND_LABELS[rec.export_kind] ?? rec.export_kind}</span>
                      <span className="mono" style={{ color: "var(--fg-mute)" }}>
                        {rec.image_count.toLocaleString()} img
                      </span>
                      <span style={{ marginLeft: "auto", color: "var(--fg-dim)", fontSize: 11 }} title={new Date(rec.created_at).toLocaleString()}>
                        {relativeTime(rec.created_at)}
                      </span>
                    </div>

                    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                      {snapLabel ? (
                        <>
                          <span style={{ color: "var(--fg-mute)" }} title={rec.version_id ? `Snapshot ${rec.version_id}` : undefined}>
                            Snap: <span className="mono" style={{ color: "var(--fg)" }}>{snapLabel}</span>
                          </span>
                          {rec.version_dirty === true ? (
                            <span className="badge warn" title="Dataset had uncommitted edits when exported">dirty</span>
                          ) : rec.version_dirty === false ? (
                            <span className="badge good" title="Dataset matched snapshot cleanly at export time">clean</span>
                          ) : null}
                        </>
                      ) : (
                        <span style={{ color: "var(--fg-dim)" }}>No snapshot</span>
                      )}
                      <SidecarBadge rec={rec} />
                    </div>

                    {rec.image_set_id && (
                      <div style={{ color: "var(--accent-text)", fontSize: 11, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={rec.image_set_label ?? rec.image_set_id}>
                        Set: {rec.image_set_label ?? rec.image_set_id.slice(0, 8)}
                        {partText && !rec.image_set_label?.toLowerCase().includes(partText.toLowerCase()) ? ` · ${partText}` : ""}
                      </div>
                    )}

                    {rec.provenance_warning && (
                      <div style={{ color: "var(--warn)", fontSize: 11 }}>
                        ⚠ {rec.provenance_warning}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
