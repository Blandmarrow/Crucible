import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { AlertTriangle, Check, X } from "lucide-react";

import { attributeKeys, attributesApi, type AttributeAxis } from "../../api/attributes";
import { invalidateAttributeScope } from "../../constants/queryKeys";
import type { ImageAttributeEntry } from "../../types";
import { apiErrorDetail } from "../../utils/apiError";

interface Props {
  datasetId: string;
  imageId: string;
  attributes?: Record<string, ImageAttributeEntry[]>;
}

function shortModelName(model: string | null): string | null {
  if (!model) return null;
  const trimmed = model.trim();
  if (!trimmed) return null;
  const slash = trimmed.lastIndexOf("/");
  return slash >= 0 ? trimmed.slice(slash + 1) : trimmed;
}

function staleReasonMessage(entries: ImageAttributeEntry[]): string {
  const hasPixel = entries.some((e) => e.stale_reason === "pixel_edited" || e.stale_reason === "both");
  const hasRubric = entries.some((e) => e.stale_reason === "rubric_changed" || e.stale_reason === "both");
  if (hasPixel && hasRubric) return "Image pixels and axis rubric changed since tagging";
  if (hasPixel) return "Image pixels changed after tagging";
  if (hasRubric) return "Axis rubric changed since AI tagging";
  return "Image pixels or axis rubric changed since tagging";
}

/**
 * Per-image structured dataset attributes panel (`ImageDetailPage`, beside `LabelsPanel`).
 * Hidden completely when the dataset defines zero attribute axes.
 */
export default function AttributesPanel({ datasetId, imageId, attributes }: Props) {
  const qc = useQueryClient();
  const { data } = useQuery({
    queryKey: attributeKeys.axes(datasetId),
    queryFn: () => attributesApi.listAxes(datasetId),
  });

  const assign = useMutation({
    mutationFn: (body: { axis_id: string; set_values?: string[]; add?: string[]; remove?: string[]; clear?: boolean }) =>
      attributesApi.assign(datasetId, { image_ids: [imageId], ...body }),
    onSuccess: () => {
      invalidateAttributeScope(qc, datasetId);
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not update attribute")),
  });

  const verify = useMutation({
    mutationFn: (axisId?: string) =>
      attributesApi.verify(datasetId, {
        image_ids: [imageId],
        ...(axisId ? { axis_id: axisId } : {}),
      }),
    onSuccess: () => {
      invalidateAttributeScope(qc, datasetId);
      qc.invalidateQueries({ queryKey: ["image", imageId] });
      qc.invalidateQueries({ queryKey: ["images"] });
      toast.success("Marked attributes as verified");
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not verify attributes")),
  });

  const axes = data?.axes ?? [];
  if (axes.length === 0) return null;

  let taggedAxesCount = 0;
  let aiCount = 0;
  let manualCount = 0;
  const allStaleEntries: ImageAttributeEntry[] = [];

  for (const axis of axes) {
    const entries = attributes?.[axis.key] ?? [];
    if (entries.length === 0) continue;
    taggedAxesCount += 1;
    const hasModel = entries.some((e) => e.source === "model");
    const hasManual = entries.some((e) => e.source === "manual");
    if (hasModel) aiCount += 1;
    if (hasManual) manualCount += 1;
    for (const entry of entries) {
      if (entry.stale) allStaleEntries.push(entry);
    }
  }

  const handleToggle = (axis: AttributeAxis, valueKey: string, currentKeys: string[]) => {
    if (axis.kind === "single") {
      if (currentKeys.includes(valueKey)) {
        assign.mutate({ axis_id: axis.id, clear: true });
      } else {
        assign.mutate({ axis_id: axis.id, set_values: [valueKey] });
      }
    } else if (currentKeys.includes(valueKey)) {
      assign.mutate({ axis_id: axis.id, remove: [valueKey] });
    } else {
      assign.mutate({ axis_id: axis.id, add: [valueKey] });
    }
  };

  return (
    <div
      className="p-4 space-y-2.5"
      style={{ borderTop: "1px solid var(--line)" }}
      role="group"
      aria-label="Attributes"
      data-testid="image-attributes-panel"
    >
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <div className="flex items-center gap-2 min-w-0">
          <h3 className="font-medium text-sm uppercase tracking-wide" style={{ color: "var(--fg-dim)" }}>
            Attributes
          </h3>
          <span
            className="badge"
            data-testid="image-attr-coverage"
            style={{ fontSize: 10.5, padding: "1px 6px" }}
          >
            {taggedAxesCount} / {axes.length} tagged
          </span>
        </div>
        {taggedAxesCount > 0 && (
          <span className="text-[11px]" style={{ color: "var(--fg-mute)" }}>
            {aiCount} AI · {manualCount} Manual
          </span>
        )}
      </div>

      {allStaleEntries.length > 0 && (
        <div
          data-testid="image-attr-stale-callout"
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 8,
            flexWrap: "wrap",
            padding: "8px 10px",
            borderRadius: "var(--r)",
            border: "1px solid color-mix(in srgb, var(--warn) 40%, transparent)",
            background: "var(--warn-bg)",
            color: "var(--warn)",
            fontSize: 11.5,
            lineHeight: 1.35,
          }}
        >
          <span style={{ display: "inline-flex", alignItems: "center", gap: 6, minWidth: 0, flex: "1 1 140px" }}>
            <AlertTriangle size={13} style={{ flexShrink: 0 }} aria-hidden="true" />
            <span>{staleReasonMessage(allStaleEntries)}</span>
          </span>
          <button
            type="button"
            className="btn sm"
            data-testid="image-attr-verify-all-btn"
            disabled={verify.isPending}
            onClick={() => verify.mutate(undefined)}
            style={{
              borderColor: "color-mix(in srgb, var(--warn) 50%, transparent)",
              color: "var(--warn)",
              flexShrink: 0,
            }}
          >
            <Check size={11} /> Mark verified
          </button>
        </div>
      )}

      <div className="space-y-2.5">
        {axes.map((axis) => {
          const entries = attributes?.[axis.key] ?? [];
          const currentKeys = entries.map((e) => e.value_key);
          const axisStaleEntries = entries.filter((e) => e.stale);
          const isStale = axisStaleEntries.length > 0;
          const modelEntry = entries.find((e) => e.source === "model");
          const manualEntry = entries.find((e) => e.source === "manual");
          const modelShort = modelEntry ? shortModelName(modelEntry.model) : null;
          const confPct =
            modelEntry?.confidence != null ? `${Math.round(modelEntry.confidence * 100)}%` : null;

          return (
            <div key={axis.id} className="space-y-1" data-testid={`image-attr-axis-${axis.key}`}>
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <span className="text-xs font-medium" style={{ color: "var(--fg)" }}>
                  {axis.display_name}
                  <span style={{ color: "var(--fg-mute)", fontWeight: 400, marginLeft: 4 }}>
                    ({axis.kind})
                  </span>
                </span>
                <div className="flex items-center gap-1.5 flex-wrap">
                  {modelEntry ? (
                    <span
                      className="badge info"
                      data-testid={`image-attr-source-${axis.key}`}
                      style={{ fontSize: 10, padding: "1px 5px", maxWidth: 160, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
                      title={`Tagged by ${modelEntry.model ?? "model"}${confPct ? ` (${confPct} confidence)` : ""}`}
                    >
                      AI{modelShort ? ` · ${modelShort}` : ""}{confPct ? ` ${confPct}` : ""}
                    </span>
                  ) : manualEntry ? (
                    <span
                      className="badge"
                      data-testid={`image-attr-source-${axis.key}`}
                      style={{ fontSize: 10, padding: "1px 5px" }}
                      title="Set manually"
                    >
                      Manual
                    </span>
                  ) : null}
                  {isStale && (
                    <>
                      <span
                        className="badge warn"
                        style={{ fontSize: 10, padding: "1px 5px" }}
                        title={staleReasonMessage(axisStaleEntries)}
                      >
                        <AlertTriangle size={10} /> Stale
                      </span>
                      <button
                        type="button"
                        className="btn sm"
                        data-testid={`image-attr-verify-${axis.key}`}
                        disabled={verify.isPending}
                        onClick={() => verify.mutate(axis.id)}
                        title="Confirm this attribute is still accurate"
                        style={{
                          fontSize: 10,
                          height: "auto",
                          padding: "1px 6px",
                          borderColor: "color-mix(in srgb, var(--warn) 45%, transparent)",
                          color: "var(--warn)",
                        }}
                      >
                        Verify
                      </button>
                    </>
                  )}
                  {currentKeys.length > 0 && (
                    <button
                      type="button"
                      className="icon-btn"
                      aria-label={`Clear ${axis.display_name}`}
                      disabled={assign.isPending}
                      onClick={() => assign.mutate({ axis_id: axis.id, clear: true })}
                      title="Clear values for this axis"
                      style={{ width: 16, height: 16 }}
                    >
                      <X size={11} />
                    </button>
                  )}
                </div>
              </div>

              <div className="flex flex-wrap gap-1">
                {axis.allowed_values.map((val) => {
                  const active = currentKeys.includes(val.key);
                  return (
                    <button
                      key={val.key}
                      type="button"
                      disabled={assign.isPending}
                      onClick={() => handleToggle(axis, val.key, currentKeys)}
                      className={active ? "btn sm primary" : "btn sm"}
                      style={{ fontSize: 11, padding: "2px 7px", height: "auto" }}
                      title={val.desc || val.key}
                      data-testid={`image-attr-${axis.key}-${val.key}`}
                    >
                      {val.label || val.key}
                    </button>
                  );
                })}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
