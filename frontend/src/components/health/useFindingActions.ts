import { useOpenBeside } from "../../hooks/useOpenBeside";
import { usePaneNavigate } from "../../hooks/usePaneNavigate";
import type { Finding } from "../../api/health";
import type { PageType, PaneView } from "../../contexts/PaneContext";
import { requestCaptioningOpen } from "../../utils/captioningIntent";
import { encodeFilterLink } from "../../utils/filterLink";

/**
 * A finding's two navigating buttons, shared by the Health page and the chat.
 *
 * `beside` is the chat's: its buttons open beside it, in the neighbouring pane or a
 * new one, so the conversation that suggested the page stays on screen (the user's
 * ruling of 2026-12-09). The Health page moves its own pane, as any page link does.
 */
export function useFindingActions(datasetId: string, opts?: { beside?: boolean }) {
  const { go: goHere } = usePaneNavigate();
  const openBeside = useOpenBeside();
  const go = (url: string, view: PaneView) =>
    opts?.beside ? openBeside(url, view, { split: true }) : goHere(url, view);

  // The finding's images in the gallery, where they can be selected and acted on
  // (the modal only previews them). The gallery applies the link once and clears
  // every other filter: see docs/dev/gallery/state.md.
  const openInGallery = (f: Finding) => {
    if (!f.filter_spec) return;
    const filter = encodeFilterLink({ label: f.title, spec: f.filter_spec });
    go(`/datasets/${datasetId}/gallery?filter=${filter}`, { page: "gallery", datasetId, filter });
  };

  const openFix = (f: Finding) => {
    if (!f.fix) return;
    if (f.fix.page === "captioning") {
      const targetMode = f.id === "captions_unchecked" ? "check" : "write";
      const targetScope = f.id === "caption_mismatch" ? "answered_no" : undefined;
      requestCaptioningOpen(targetMode, targetScope);
    }
    if (f.fix.page === "datasets") go("/", { page: "datasets" });
    else go(`/datasets/${datasetId}/${f.fix.page}`, { page: f.fix.page as PageType, datasetId });
  };

  return { openInGallery, openFix };
}
