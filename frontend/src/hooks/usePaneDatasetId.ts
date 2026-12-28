import { useCallback } from "react";
import { useParams, useSearchParams } from "react-router";
import { usePaneContext } from "../contexts/PaneContext";
import { usePaneStore } from "../store/paneStore";

export function usePaneDatasetId(): string | undefined {
  const ctx = usePaneContext();
  const { datasetId } = useParams<{ datasetId: string }>();
  return ctx?.view.datasetId ?? datasetId;
}

export function usePaneImageId(): string | undefined {
  const ctx = usePaneContext();
  const { imageId } = useParams<{ imageId: string }>();
  return ctx?.view.imageId ?? imageId;
}

export function usePaneVideoId(): string | undefined {
  const ctx = usePaneContext();
  const { videoId } = useParams<{ videoId: string }>();
  return ctx?.view.videoId ?? videoId;
}

/**
 * The subfolder a gallery link asked to open at, or undefined for "wherever the
 * page was last left".
 *
 * Written exactly like `usePaneVideoId`, except the fallback is a query string
 * rather than a route param — there is no `:subfolder` segment, and there should
 * not be one: it is a filter, not an identity. Inside a pane the view is the whole
 * answer and the query string is not consulted: `paneGo` only sets the view there,
 * so the URL still carries whatever was routed before split view opened — reading
 * it would apply one pane's deep link to the other, resetting its page. The query
 * string is the carrier in the routed case only. "" is a real value here (the
 * dataset root).
 */
export function usePaneGallerySubfolder(): string | undefined {
  const ctx = usePaneContext();
  const [params] = useSearchParams();
  if (ctx) return ctx.view.subfolder;
  return params.get("subfolder") ?? undefined;
}

/**
 * The video whose frames a gallery link asked to show, or undefined for "no
 * lineage filter asked for".
 *
 * The sibling of `usePaneGallerySubfolder`, and for the same reason: `routeToView`
 * parses the pathname only, so the query-string fallback is what carries the link
 * in the routed (non-split) case — and, for the same reason as its sibling, is not
 * consulted at all inside a pane.
 */
export function usePaneGallerySourceVideo(): string | undefined {
  const ctx = usePaneContext();
  const [params] = useSearchParams();
  if (ctx) return ctx.view.sourceVideoId;
  return params.get("source_video_id") ?? undefined;
}

/**
 * The encoded `?filter=` deep link a gallery was opened with (`utils/filterLink.ts`),
 * and `consume`, which removes it once applied. Same pane-wins-outright rule as the
 * two hooks above.
 *
 * Unlike them, this link is **consumed**: `subfolder` and `source_video_id` stay in
 * the URL harmlessly, because re-applying a folder is idempotent, but this one resets
 * every gallery filter on arrival. Left in place, it would be applied again on the
 * next mount (back from the image detail view) and wipe what the user chose since.
 * So `consume` strips it from the URL with `replace` (no history entry) or clears it
 * from the pane's view.
 */
export function usePaneGalleryFilter(): { encoded: string | undefined; consume: () => void } {
  const ctx = usePaneContext();
  const [params, setParams] = useSearchParams();
  const setView = usePaneStore((s) => s.setView);
  const encoded = ctx ? ctx.view.filter : (params.get("filter") ?? undefined);
  const consume = useCallback(() => {
    if (ctx) {
      if (ctx.view.filter !== undefined) setView(ctx.paneId, { ...ctx.view, filter: undefined });
      return;
    }
    setParams((prev) => {
      if (!prev.has("filter")) return prev;
      const next = new URLSearchParams(prev);
      next.delete("filter");
      return next;
    }, { replace: true });
  }, [ctx, setView, setParams]);
  return { encoded, consume };
}

export type ExportSetPart = "keep" | "extra" | "runner_up";

function parseExportSetPart(raw: string | null | undefined): ExportSetPart | undefined {
  return raw === "keep" || raw === "extra" || raw === "runner_up" ? raw : undefined;
}

/**
 * The one-shot fixed image set an Export page was opened with (`?image_set=` /
 * `?image_set_part=` in the routed case, `PaneView.exportSetId` / `exportSetPart`
 * inside a pane), and `consume`, which clears it once applied. Same pane-wins-outright
 * rule as `usePaneGalleryFilter` above: leaving it on the pane view would re-apply the
 * set right after the user clicks "Switch to full dataset".
 */
export function usePaneExportSet(): {
  setId: string | undefined;
  setPart: ExportSetPart | undefined;
  consume: () => void;
} {
  const ctx = usePaneContext();
  const [params, setParams] = useSearchParams();
  const setView = usePaneStore((s) => s.setView);
  const setId = ctx ? ctx.view.exportSetId : (params.get("image_set") ?? undefined);
  const setPart = ctx
    ? parseExportSetPart(ctx.view.exportSetPart)
    : parseExportSetPart(params.get("image_set_part"));
  const consume = useCallback(() => {
    if (ctx) {
      if (ctx.view.exportSetId !== undefined || ctx.view.exportSetPart !== undefined) {
        setView(ctx.paneId, { ...ctx.view, exportSetId: undefined, exportSetPart: undefined });
      }
      return;
    }
    setParams((prev) => {
      if (!prev.has("image_set") && !prev.has("image_set_part")) return prev;
      const next = new URLSearchParams(prev);
      next.delete("image_set");
      next.delete("image_set_part");
      return next;
    }, { replace: true });
  }, [ctx, setView, setParams]);
  return { setId, setPart, consume };
}

/**
 * The images a Compare page shows, in order: `compareIds` inside a pane, the
 * comma-separated `?ids=` outside one. Same pane-wins-outright rule as the two
 * hooks above, for the same reason. Returns a fresh array on every call, so a
 * caller that needs a stable dependency should key on `ids.join(",")`.
 */
export function usePaneCompareIds(): string[] {
  const ctx = usePaneContext();
  const [params] = useSearchParams();
  if (ctx) return ctx.view.compareIds ?? [];
  return (params.get("ids") ?? "").split(",").filter(Boolean);
}

/** Where the Compare page's set came from (`?from=` outside a pane), with the
 *  same pane-wins-outright rule. Only "dups" means anything. */
export function usePaneCompareFrom(): "dups" | undefined {
  const ctx = usePaneContext();
  const [params] = useSearchParams();
  if (ctx) return ctx.view.compareFrom;
  return params.get("from") === "dups" ? "dups" : undefined;
}
