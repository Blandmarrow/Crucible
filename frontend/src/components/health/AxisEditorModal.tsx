import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { Plus, Trash2 } from "lucide-react";

import { attributesApi, type AttributeAxis, type AttributeValueDef } from "../../api/attributes";
import { invalidateAttributeScope } from "../../constants/queryKeys";
import ModalShell from "../common/ModalShell";
import { apiErrorDetail } from "../../utils/apiError";

interface Props {
  datasetId: string;
  axis?: AttributeAxis | null;
  onClose: () => void;
}

interface ValueRow extends AttributeValueDef {
  keyTouched: boolean;
}

function slugifyKey(raw: string): string {
  return raw
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_]+/g, "_")
    .replace(/^_+/, "")
    .slice(0, 64);
}

export default function AxisEditorModal({ datasetId, axis, onClose }: Props) {
  const qc = useQueryClient();
  const isEdit = Boolean(axis);

  const [displayName, setDisplayName] = useState(axis?.display_name ?? "");
  const [key, setKey] = useState(axis?.key ?? "");
  const [keyTouched, setKeyTouched] = useState(isEdit);
  const [kind, setKind] = useState<"single" | "multi">(axis?.kind ?? "single");
  const [rubric, setRubric] = useState(axis?.rubric ?? "");
  const [values, setValues] = useState<ValueRow[]>(
    axis?.allowed_values.length
      ? axis.allowed_values.map((v) => ({ ...v, keyTouched: true }))
      : [
          { key: "", label: "", desc: "", keyTouched: false },
          { key: "", label: "", desc: "", keyTouched: false },
        ],
  );
  const [pruneNeededMsg, setPruneNeededMsg] = useState<string | null>(null);

  const save = useMutation({
    mutationFn: (pruneRemoved: boolean) => {
      const cleanedValues = values
        .map((v) => ({
          key: slugifyKey(v.key || v.label),
          label: v.label.trim() || v.key.trim(),
          desc: v.desc.trim(),
        }))
        .filter((v) => v.key.length > 0);
      if (cleanedValues.length === 0) {
        throw new Error("Add at least one allowed value");
      }
      if (isEdit && axis) {
        return attributesApi.updateAxis(datasetId, axis.id, {
          display_name: displayName.trim(),
          allowed_values: cleanedValues,
          rubric: rubric.trim(),
          prune_removed: pruneRemoved,
        });
      }
      return attributesApi.createAxis(datasetId, {
        key: slugifyKey(key || displayName),
        display_name: displayName.trim(),
        kind,
        allowed_values: cleanedValues,
        rubric: rubric.trim(),
      });
    },
    onSuccess: (res) => {
      invalidateAttributeScope(qc, datasetId);
      const pruned = "pruned_assignments" in res && typeof res.pruned_assignments === "number"
        ? res.pruned_assignments
        : 0;
      toast.success(
        isEdit
          ? pruned > 0
            ? `Updated axis (pruned ${pruned} removed assignments)`
            : "Updated attribute axis"
          : "Created attribute axis",
      );
      onClose();
    },
    onError: (err: unknown) => {
      const status = (err as { response?: { status?: number } })?.response?.status;
      const detail = apiErrorDetail(err, "Could not save attribute axis");
      if (isEdit && status === 409 && detail.includes("prune_removed")) {
        setPruneNeededMsg(detail);
        return;
      }
      toast.error(detail);
    },
  });

  const updateRow = (idx: number, patch: Partial<AttributeValueDef>) => {
    setValues((prev) =>
      prev.map((row, i) => {
        if (i !== idx) return row;
        const next: ValueRow = { ...row, ...patch };
        if (patch.key !== undefined) {
          next.keyTouched = true;
        }
        if (patch.label !== undefined && !next.keyTouched) {
          next.key = slugifyKey(patch.label);
        }
        return next;
      }),
    );
  };

  return (
    <ModalShell
      onClose={onClose}
      label={isEdit ? `Edit axis: ${axis?.display_name}` : "New attribute axis"}
      className="card"
      style={{ width: 580, maxWidth: "95vw", maxHeight: "90vh", overflowY: "auto", padding: 20, display: "flex", flexDirection: "column", gap: 14 }}
    >
      <h3 style={{ margin: 0, fontSize: 15 }}>
        {isEdit ? `Edit attribute axis: ${axis?.display_name}` : "New attribute axis"}
      </h3>

      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
        <label className="label" style={{ marginBottom: 0 }}>
          Display name
          <input
            className="input"
            value={displayName}
            placeholder="e.g. Camera angle"
            onChange={(e) => {
              const v = e.target.value;
              setDisplayName(v);
              if (!keyTouched) setKey(slugifyKey(v));
            }}
            style={{ marginTop: 4 }}
            data-testid="axis-display-name"
          />
        </label>
        <label className="label" style={{ marginBottom: 0 }}>
          Key (slug)
          <input
            className="input mono"
            value={key}
            disabled={isEdit}
            placeholder="e.g. camera_angle"
            onChange={(e) => {
              setKeyTouched(true);
              setKey(e.target.value);
            }}
            style={{ marginTop: 4 }}
            data-testid="axis-key"
          />
        </label>
      </div>

      <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
        <span style={{ fontSize: 12, fontWeight: 500, color: "var(--fg-dim)" }}>Type:</span>
        {(["single", "multi"] as const).map((k) => (
          <button
            key={k}
            type="button"
            disabled={isEdit}
            className={kind === k ? "btn sm primary" : "btn sm"}
            onClick={() => setKind(k)}
            data-testid={`axis-kind-${k}`}
          >
            {k === "single" ? "Single choice" : "Multi choice"}
          </button>
        ))}
        {isEdit && (
          <span style={{ fontSize: 11, color: "var(--fg-mute)" }}>
            Axis key and kind are locked after creation.
          </span>
        )}
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <span style={{ fontSize: 12, fontWeight: 600 }}>Allowed values</span>
          <button
            type="button"
            className="btn sm"
            onClick={() => setValues((prev) => [...prev, { key: "", label: "", desc: "", keyTouched: false }])}
            data-testid="axis-add-value"
          >
            <Plus size={12} /> Add value
          </button>
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          {values.map((val, idx) => (
            <div key={idx} style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1.3fr auto", gap: 6, alignItems: "center" }}>
              <input
                className="input"
                placeholder="Label (e.g. Wide)"
                value={val.label}
                onChange={(e) => updateRow(idx, { label: e.target.value })}
                data-testid={`axis-val-label-${idx}`}
              />
              <input
                className="input mono"
                placeholder="key (e.g. wide)"
                value={val.key}
                onChange={(e) => updateRow(idx, { key: e.target.value })}
                data-testid={`axis-val-key-${idx}`}
              />
              <input
                className="input"
                placeholder="Short hint (optional)"
                value={val.desc}
                onChange={(e) => updateRow(idx, { desc: e.target.value })}
                data-testid={`axis-val-desc-${idx}`}
              />
              <button
                type="button"
                className="icon-btn"
                aria-label={`Remove value ${idx + 1}`}
                disabled={values.length <= 1}
                onClick={() => setValues((prev) => prev.filter((_, i) => i !== idx))}
              >
                <Trash2 size={13} />
              </button>
            </div>
          ))}
        </div>
        {kind === "single" && (
          <span style={{ fontSize: 11, color: "var(--fg-mute)" }}>
            Tip: include an <code>unclear</code> or <code>other</code> fallback value on single-choice axes for AI batch tagging.
          </span>
        )}
      </div>

      <label className="label" style={{ marginBottom: 0 }}>
        Tagging rubric (optional — guides the vision batch tagger)
        <textarea
          className="input"
          rows={3}
          value={rubric}
          placeholder="Describe edge cases and when to pick each value…"
          onChange={(e) => setRubric(e.target.value)}
          style={{ marginTop: 4 }}
          data-testid="axis-rubric"
        />
      </label>

      {pruneNeededMsg && (
        <div
          className="card"
          style={{ padding: 10, borderColor: "var(--warn)", fontSize: 12, display: "flex", flexDirection: "column", gap: 8 }}
          data-testid="axis-prune-warning"
        >
          <span>{pruneNeededMsg}</span>
          <div style={{ display: "flex", gap: 8 }}>
            <button
              type="button"
              className="btn sm danger"
              disabled={save.isPending}
              onClick={() => save.mutate(true)}
              data-testid="axis-confirm-prune"
            >
              Remove values and prune assignments
            </button>
            <button type="button" className="btn sm" onClick={() => setPruneNeededMsg(null)}>
              Keep values
            </button>
          </div>
        </div>
      )}

      <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 4 }}>
        <button type="button" className="btn sm" onClick={onClose}>
          Cancel
        </button>
        <button
          type="button"
          className="btn sm primary"
          disabled={save.isPending || !displayName.trim()}
          onClick={() => save.mutate(false)}
          data-testid="axis-save-btn"
        >
          {save.isPending ? "Saving…" : isEdit ? "Save changes" : "Create axis"}
        </button>
      </div>
    </ModalShell>
  );
}
