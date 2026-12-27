import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { AlertTriangle, X } from "lucide-react";

import { attributeKeys, attributesApi, type AttributeAxis } from "../../api/attributes";
import { invalidateAttributeScope } from "../../constants/queryKeys";
import type { ImageAttributeEntry } from "../../types";
import { apiErrorDetail } from "../../utils/apiError";

interface Props {
  datasetId: string;
  imageId: string;
  attributes?: Record<string, ImageAttributeEntry[]>;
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

  const axes = data?.axes ?? [];
  if (axes.length === 0) return null;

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
      <h3 className="font-medium text-sm uppercase tracking-wide" style={{ color: "var(--fg-dim)" }}>
        Attributes
      </h3>

      <div className="space-y-2.5">
        {axes.map((axis) => {
          const entries = attributes?.[axis.key] ?? [];
          const currentKeys = entries.map((e) => e.value_key);
          const staleEntry = entries.some((e) => e.stale);
          const modelEntry = entries.find((e) => e.source === "model");

          return (
            <div key={axis.id} className="space-y-1" data-testid={`image-attr-axis-${axis.key}`}>
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-medium" style={{ color: "var(--fg)" }}>
                  {axis.display_name}
                  <span style={{ color: "var(--fg-mute)", fontWeight: 400, marginLeft: 4 }}>
                    ({axis.kind})
                  </span>
                </span>
                <div className="flex items-center gap-1.5">
                  {staleEntry && (
                    <span
                      className="badge warn"
                      style={{ fontSize: 10, padding: "1px 5px" }}
                      title="Image pixels or axis rubric changed since this attribute was set"
                    >
                      <AlertTriangle size={10} /> stale
                    </span>
                  )}
                  {modelEntry && !staleEntry && (
                    <span
                      className="text-[10px]"
                      style={{ color: "var(--fg-mute)" }}
                      title={`Tagged by ${modelEntry.model ?? "model"}`}
                    >
                      AI
                    </span>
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
