import type { ToolCall } from "../../api/chats";
import { ImageRefChip } from "./chatRefs";
import { useChatRefs } from "./chatRefIndex";

/** A running call, as the store keeps it until its result arrives. */
export interface RunningCall {
  call_id: string;
  name: string;
  arguments: string;
}

function parseArgs(raw: string): Record<string, unknown> {
  try {
    const v: unknown = JSON.parse(raw || "{}");
    return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

/** The model's own text, as a short quote: it is shown, never trusted. */
function quoted(v: unknown): string | null {
  if (typeof v !== "string" || !v.trim()) return null;
  const s = v.trim();
  return s.length > 60 ? `${s.slice(0, 59)}…` : s;
}

function formatSortLabel(v: unknown): string {
  const s = quoted(v);
  return s ? ` (by ${s.replace(/_score$/, "").replace(/_/g, " ")})` : "";
}

/** `breakdown`'s views in words (`backend/services/analyst_breakdown.py::VIEWS`). */
const BREAKDOWN_WORDS: Record<string, string> = {
  subfolder: "subfolder",
  label: "label",
  detection_class: "detected object",
  edits: "edit",
  captioned_by: "captioning model",
  video_frames: "source video",
  generated: "signs of being generated",
  content: "content group",
  look_for: "look-for run",
  scores: "score spread",
  duplicates: "duplicate group",
  attributes: "dataset attributes",
};

/** `get_guide` topics in words (`backend/services/analyst_guides.py::GUIDES`). */
const GUIDE_WORDS: Record<string, string> = {
  recaption: "recaptioning",
  content_groups: "custom content groups",
  attributes: "dataset attributes & quotas",
  plan: "plan-and-run",
  training: "training run analysis",
};

/** A call in words: what the analyst looked up. An unknown tool shows its name. */
function describeCall(name: string, raw: string): string {
  const a = parseArgs(raw);
  switch (name) {
    case "list_snapshots":
      return "Listed the snapshots";
    case "get_finding": {
      const id = quoted(a.finding_id);
      return id ? `Read the finding ${id}` : "Read a finding";
    }
    case "sample_captions": {
      const id = quoted(a.finding_id);
      if (id) return `Read captions for ${id}`;
      if (typeof a.filter_number === "number") return "Read captions for a filter";
      return a.filter ? "Read captions matching a filter" : "Read sample captions";
    }
    case "count_images":
      return "Counted the images a filter selects";
    case "get_image": {
      const name = quoted(a.file_name);
      if (name) return `Looked at ${name}`;
      return typeof a.image === "number" ? `Looked at image ${a.image}` : "Looked at an image";
    }
    case "view_images": {
      if (Array.isArray(a.images) && a.images.length && a.images.every((n) => typeof n === "number")) {
        const nums = a.images as number[];
        return `Looked at image${nums.length === 1 ? "" : "s"} ${nums.join(", ")}`;
      }
      const sort = formatSortLabel(a.sort_by);
      const id = quoted(a.finding_id);
      if (id) return `Looked at images for ${id}${sort}`;
      if (typeof a.filter_number === "number") return `Looked at images a filter selects${sort}`;
      return sort ? `Looked at images${sort}` : "Looked at sample images";
    }
    case "list_images": {
      const sort = formatSortLabel(a.sort_by);
      const id = quoted(a.finding_id);
      if (id) return `Listed images for ${id}${sort}`;
      if (typeof a.filter_number === "number") return `Listed images for a filter${sort}`;
      return `Listed images${sort}`;
    }
    case "tag_stats": {
      const text = quoted(a.contains);
      return text ? `Counted tags containing “${text}”` : "Counted tags";
    }
    case "breakdown": {
      // Own keys only: a model's `by: "constructor"` must not find the prototype's.
      const by = typeof a.by === "string" && Object.hasOwn(BREAKDOWN_WORDS, a.by) ? BREAKDOWN_WORDS[a.by] : undefined;
      const scope = typeof a.filter_number === "number" ? " for a filter" : "";
      return by ? `Counted images by ${by}${scope}` : `Counted images${scope}`;
    }
    case "compare_snapshot":
      return "Compared with a snapshot";
    case "source_stats":
      return "Counted images by source and license";
    case "search_visual": {
      const phrases = Array.isArray(a.phrases)
        ? a.phrases.map((p) => quoted(p)).filter((p): p is string => p !== null)
        : [];
      if (phrases.length) {
        const shown = phrases.slice(0, 2).map((p) => `“${p}”`).join(", ");
        return `Searched visually for ${shown}${phrases.length > 2 ? "…" : ""}`;
      }
      if (Array.isArray(a.example_images) && a.example_images.length) {
        return "Searched visually with example images";
      }
      return "Searched visually";
    }
    case "find_near_duplicates": {
      const sim = typeof a.similarity_min === "number" && Number.isFinite(a.similarity_min) ? a.similarity_min : null;
      const across = a.across_videos === true ? " across videos" : "";
      return sim !== null
        ? `Searched for near-duplicates${across} (CLIP ≥ ${sim})`
        : `Searched for near-duplicates${across}`;
    }
    case "make_set": {
      const bits: string[] = [];
      const hasRankBy = Array.isArray(a.rank_by) && a.rank_by.length > 0;
      const isRandom = a.random === true;
      const takeStr =
        typeof a.take === "number" && Number.isFinite(a.take)
          ? `${a.take}`
          : typeof a.take_percent === "number" && Number.isFinite(a.take_percent)
            ? `${a.take_percent}%`
            : null;
      if (takeStr !== null) {
        bits.push(isRandom ? `random ${takeStr}` : hasRankBy ? `top ${takeStr}` : `first ${takeStr}`);
      } else if (isRandom) {
        bits.push("random");
      }
      const perMap: Record<string, string> = {
        folder: "folder",
        video: "video",
        label: "label",
        content_group: "content group",
      };
      if (typeof a.per === "string" && Object.hasOwn(perMap, a.per)) {
        bits.push(`per ${perMap[a.per]}`);
      }
      if (!isRandom && hasRankBy) {
        const fields = (a.rank_by as unknown[])
          .map((t) =>
            t && typeof t === "object" && typeof (t as { field?: unknown }).field === "string"
              ? (t as { field: string }).field.replace(/_score$/, "").replace(/_/g, " ")
              : null,
          )
          .filter((f): f is string => f !== null);
        if (fields.length) bits.push(`by ${fields.join(" & ")}`);
      }
      return bits.length ? `Built an image set (${bits.join(" ")})` : "Combined filters into an image set";
    }
    case "solve_quota": {
      const t = typeof a.target_total === "number" && Number.isFinite(a.target_total) ? a.target_total : null;
      return t !== null ? `Solved a balanced quota set (target ${t})` : "Solved a balanced quota set";
    }
    case "propose_plan": {
      const title = quoted(a.title);
      return title ? `Drafting a curation plan (“${title}”)` : "Drafting a curation plan";
    }
    case "list_training_runs": {
      const status = quoted(a.status);
      const trainer = quoted(a.trainer);
      const bits = [status, trainer].filter((x): x is string => x !== null);
      return bits.length ? `Listed training runs (${bits.join(", ")})` : "Listed training runs";
    }
    case "compare_training_runs":
      return quoted(a.other_run_id) ? "Compared two training runs" : "Inspected a training run";
    case "view_training_samples": {
      const cross = Boolean(quoted(a.other_run_id));
      const flagged = a.flagged_only === true;
      const withNn = a.include_nearest_neighbor === true;
      if (cross) return "Compared training samples across two runs";
      if (flagged && withNn) return "Looked at flagged training samples with nearest neighbors";
      if (flagged) return "Looked at memorization-flagged training samples";
      if (withNn) return "Looked at training samples with nearest neighbors";
      return "Looked at training run samples";
    }
    case "get_guide": {
      const rawTopic = typeof a.topic === "string" ? a.topic.trim().toLowerCase() : "";
      const topic = rawTopic && Object.hasOwn(GUIDE_WORDS, rawTopic)
        ? GUIDE_WORDS[rawTopic]
        : quoted(a.topic);
      return topic ? `Read the ${topic} guide` : "Read a guide";
    }
    case "search_docs": {
      const q = quoted(a.query);
      return q ? `Searched the docs for “${q}”` : "Searched the docs";
    }
    case "read_doc": {
      const doc = quoted(a.doc);
      const section = quoted(a.section);
      if (doc && section) return `Read the ${doc} docs (${section})`;
      return doc ? `Read the ${doc} docs` : "Read the docs";
    }
    case "search_attachments": {
      const q = quoted(a.query);
      return q ? `Searched attached docs for “${q}”` : "Searched attached docs";
    }
    case "read_attachment": {
      const doc = quoted(a.doc);
      const section = quoted(a.section);
      if (doc && section) return `Read attached doc ${doc} (${section})`;
      return doc ? `Read attached doc ${doc}` : "Read an attached doc";
    }
    default:
      return `Called ${quoted(name) ?? "a tool"}`;
  }
}

/** What a reply looked up, above its text (M12 phase 3, docs/dev/analyst/chat-ui.md
 *  § Tool calls). Each stored call opens to the exact text its result sent the model,
 *  so the transparency of "What gets sent" reaches the tools too. */
export default function ToolCalls({ calls, running, datasetId }: { calls: ToolCall[]; running: RunningCall[]; datasetId: string }) {
  const refs = useChatRefs();
  if (!calls.length && !running.length) return null;
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 2, margin: "0 0 8px" }} data-testid="chat-tool-calls">
      {calls.map((c) => (
        <details key={c.id} data-testid="chat-tool-call" data-tool={c.name} data-status={c.status}>
          <summary style={{ cursor: "pointer", fontSize: 12, overflowWrap: "anywhere", color: c.status === "error" ? "var(--warn)" : "var(--fg-mute)" }}>
            {describeCall(c.name, c.arguments)}
            {c.status === "error" ? " (failed)" : ""}
          </summary>
          <div style={{ fontSize: 11.5, color: "var(--fg-dim)", margin: "4px 0 2px" }}>
            Sent to the model: {c.chars.toLocaleString()} characters
            {c.name === "view_training_samples"
              ? c.images?.length
                ? ` plus training sample images and ${c.images.length} dataset image${c.images.length === 1 ? "" : "s"}`
                : c.categories?.includes("images")
                  ? " plus training sample images"
                  : ""
              : c.images?.length
                ? ` and ${c.images.length} image${c.images.length === 1 ? "" : "s"}`
                : ""}
            {c.categories?.length ? `, carrying ${c.categories.join(", ").replace(/_/g, " ")}` : ""}.
          </div>
          {c.images?.length ? (
            <div data-testid="chat-tool-images" style={{ display: "flex", flexWrap: "wrap", gap: 6, margin: "0 0 4px" }}>
              {c.images.map((n) => {
                const image = refs?.images.get(n);
                // Not in the refs yet: they refetch after the call, so this is a number
                // still loading, not an image that is gone.
                return image ? (
                  <ImageRefChip key={n} image={image} datasetId={datasetId} />
                ) : (
                  <span key={n} className="badge" data-testid={`image-ref-${n}`}>image {n}</span>
                );
              })}
            </div>
          ) : null}
          <pre className="mono" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", fontSize: 11.5, margin: 0, padding: "6px 8px", background: "var(--surface-2)", borderRadius: 6, color: "var(--fg)", maxHeight: 260, overflowY: "auto" }}>
            {c.result_text}
          </pre>
        </details>
      ))}
      {running.map((r, i) => (
        <div key={`running-${i}-${r.call_id}`} style={{ fontSize: 12, color: "var(--fg-mute)", overflowWrap: "anywhere" }} data-testid="chat-tool-running">
          {describeCall(r.name, r.arguments)}…
        </div>
      ))}
    </div>
  );
}
