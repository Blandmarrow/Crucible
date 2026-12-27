import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";

import { attributesApi, type AttributeAxis } from "../../api/attributes";
import { invalidateAttributeScope } from "../../constants/queryKeys";
import ModalShell from "../common/ModalShell";
import { apiErrorDetail } from "../../utils/apiError";

interface Props {
  datasetId: string;
  imageIds: string[];
  axes: AttributeAxis[];
  onClose: () => void;
}

type OpMode = "set" | "add" | "remove" | "clear";

/** Bulk attribute editor opened from `SelectionToolbar`. */
export default function AttributesBulkModal({ datasetId, imageIds, axes, onClose }: Props) {
  const qc = useQueryClient();
  const [axisId, setAxisId] = useState<string>(axes[0]?.id ?? "");
  const [op, setOp] = useState<OpMode>("set");
  const [selectedValues, setSelectedValues] = useState<string[]>([]);

  const axis = axes.find((a) => a.id === axisId) ?? axes[0];

  const handleAxisChange = (nextId: string) => {
    setAxisId(nextId);
    setSelectedValues([]);
    const nextAxis = axes.find((a) => a.id === nextId);
    if (nextAxis?.kind === "single" && (op === "add" || op === "remove")) {
      setOp("set");
    }
  };

  const toggleVal = (key: string) => {
    if (!axis) return;
    if (axis.kind === "single" && op === "set") {
      setSelectedValues([key]);
      return;
    }
    setSelectedValues((prev) => (prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]));
  };

  const apply = useMutation({
    mutationFn: () => {
      if (!axis) throw new Error("Choose an axis");
      if (op === "clear") {
        return attributesApi.assign(datasetId, { image_ids: imageIds, axis_id: axis.id, clear: true });
      }
      if (op === "set") {
        return attributesApi.assign(datasetId, { image_ids: imageIds, axis_id: axis.id, set_values: selectedValues });
      }
      if (op === "add") {
        return attributesApi.assign(datasetId, { image_ids: imageIds, axis_id: axis.id, add: selectedValues });
      }
      return attributesApi.assign(datasetId, { image_ids: imageIds, axis_id: axis.id, remove: selectedValues });
    },
    onSuccess: (res) => {
      invalidateAttributeScope(qc, datasetId);
      toast.success(`Updated attributes on ${res.updated} image${res.updated !== 1 ? "s" : ""}`);
      onClose();
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not update attributes")),
  });

  const canSubmit = Boolean(axis) && (op === "clear" || selectedValues.length > 0) && !apply.isPending;

  return (
    <ModalShell
      onClose={onClose}
      label="Edit attributes"
      className="card"
      style={{ width: 460, maxWidth: "94vw", padding: 20, display: "flex", flexDirection: "column", gap: 14 }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <h3 style={{ margin: 0, fontSize: 15 }}>
          Edit attributes ({imageIds.length} image{imageIds.length !== 1 ? "s" : ""})
        </h3>
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        <label className="label" style={{ marginBottom: 0 }}>
          Attribute axis
          <select
            className="input"
            value={axis?.id ?? ""}
            onChange={(e) => handleAxisChange(e.target.value)}
            style={{ marginTop: 4 }}
            data-testid="bulk-attr-axis-select"
          >
            {axes.map((a) => (
              <option key={a.id} value={a.id}>
                {a.display_name} ({a.kind})
              </option>
            ))}
          </select>
        </label>

        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
          {(["set", ...(axis?.kind === "multi" ? ["add", "remove"] : []), "clear"] as OpMode[]).map((m) => (
            <button
              key={m}
              type="button"
              className={op === m ? "btn sm primary" : "btn sm"}
              onClick={() => {
                setOp(m);
                if (m === "set" && axis?.kind === "single" && selectedValues.length > 1) {
                  setSelectedValues(selectedValues.slice(0, 1));
                }
              }}
              data-testid={`bulk-attr-op-${m}`}
            >
              {m === "set" ? "Replace" : m === "add" ? "Add" : m === "remove" ? "Remove" : "Clear axis"}
            </button>
          ))}
        </div>

        {op !== "clear" && axis && (
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6, maxHeight: 220, overflowY: "auto", padding: "4px 0" }}>
            {axis.allowed_values.map((v) => {
              const active = selectedValues.includes(v.key);
              return (
                <button
                  key={v.key}
                  type="button"
                  className={active ? "btn sm primary" : "btn sm"}
                  onClick={() => toggleVal(v.key)}
                  title={v.desc || v.key}
                  data-testid={`bulk-attr-val-${v.key}`}
                >
                  {v.label || v.key}
                </button>
              );
            })}
          </div>
        )}
      </div>

      <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 4 }}>
        <button type="button" className="btn sm" onClick={onClose}>
          Cancel
        </button>
        <button
          type="button"
          className="btn sm primary"
          disabled={!canSubmit}
          onClick={() => apply.mutate()}
          data-testid="bulk-attr-apply"
        >
          {apply.isPending ? "Applying…" : "Apply"}
        </button>
      </div>
    </ModalShell>
  );
}
