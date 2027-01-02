import type { DocViewerTarget, UserDocSummary } from "../api/docs";
import type { PageGuideKey } from "./pageGuides";
import { currentPaneView, usePaneStore } from "../store/paneStore";
import { routeToView } from "../utils/paneRoute";

export interface DocNavGroupDef {
  id: string;
  label: string;
  slugs: readonly string[];
}

export interface DocNavGroup {
  id: string;
  label: string;
  docs: UserDocSummary[];
}

/** Workflow-ordered navigation groups for Crucible's built-in `docs/*.md` guides.
 *  Any new top-level `docs/*.md` not listed here is automatically appended under
 *  "Other guides" by `groupUserDocs`, so new guides always show up in the sidebar. */
export const DOC_NAV_GROUPS: readonly DocNavGroupDef[] = [
  {
    id: "start",
    label: "Start & Overview",
    slugs: [
      "features",
      "datasets",
      "workspace",
      "keyboard-shortcuts",
      "server",
      "settings",
      "llm-providers",
      "file-browser",
    ],
  },
  {
    id: "browse",
    label: "Browse & Organize",
    slugs: [
      "gallery",
      "image-detail",
      "compare",
      "subfolders",
      "labels",
      "provenance",
      "licenses",
    ],
  },
  {
    id: "quality",
    label: "Quality, Stats & Attributes",
    slugs: [
      "scoring",
      "reading-scores",
      "style-similarity",
      "duplicates",
      "statistics",
      "attributes",
      "content-groups",
      "look-for",
    ],
  },
  {
    id: "analyst",
    label: "Dataset Analyst",
    slugs: [
      "analyst",
      "analyst-chat",
      "analyst-context",
      "analyst-tools",
      "analyst-suggestions",
      "analyst-actions",
      "analyst-plan-and-run",
    ],
  },
  {
    id: "captioning",
    label: "Captioning & Editing",
    slugs: [
      "captioning",
      "caption-models",
      "caption-check",
      "tag-consolidation",
      "editing",
      "detection",
    ],
  },
  {
    id: "video",
    label: "Video",
    slugs: [
      "video",
      "video-extraction",
      "video-reextract",
    ],
  },
  {
    id: "comfy",
    label: "ComfyUI & Automated Runs",
    slugs: [
      "comfyui",
      "comfy-queue",
      "comfy-structured",
      "runs",
      "run-setup",
      "repeating-runs",
    ],
  },
  {
    id: "ship",
    label: "Versioning, Export & Training",
    slugs: [
      "versioning",
      "export",
      "training",
      "training-inspection",
      "training-samples-clip",
    ],
  },
];

/** Default user guide for each app page (`PageGuideKey`), matching `docs/features.md`. */
export const PAGE_DOC_TARGETS: Record<PageGuideKey, DocViewerTarget> = {
  datasets: { slug: "datasets" },
  gallery: { slug: "gallery" },
  "image-detail": { slug: "image-detail" },
  "video-detail": { slug: "video" },
  captioning: { slug: "captioning" },
  quality: { slug: "scoring" },
  stats: { slug: "statistics" },
  health: { slug: "analyst" },
  chat: { slug: "analyst-chat" },
  export: { slug: "export" },
  training: { slug: "training" },
  "bulk-edit": { slug: "editing" },
  consolidate: { slug: "tag-consolidation" },
  versions: { slug: "versioning" },
  comfy: { slug: "comfyui" },
  runs: { slug: "runs" },
  compare: { slug: "compare" },
  "file-browser": { slug: "file-browser" },
  booru: { slug: "workspace", anchor: "booru-tag-lookup" },
  settings: { slug: "settings" },
  logs: { slug: "workspace", anchor: "logs" },
};

/** Resolve the best default doc target for the user's current route or active split pane. */
export function resolveCurrentPageDoc(pathname: string): DocViewerTarget {
  if (/^\/settings(\/|$)/.test(pathname)) return PAGE_DOC_TARGETS.settings;
  if (/^\/logs(\/|$)/.test(pathname)) return PAGE_DOC_TARGETS.logs;

  const paneStore = usePaneStore.getState();
  const page = paneStore.enabled
    ? currentPaneView(paneStore.activePaneId)?.page
    : routeToView(pathname).page;

  if (page && Object.prototype.hasOwnProperty.call(PAGE_DOC_TARGETS, page)) {
    return PAGE_DOC_TARGETS[page];
  }
  return { slug: "features" };
}

/** Group the live allowlisted `docs/*.md` index into ordered workflow sections. */
export function groupUserDocs(docsIndex: Map<string, UserDocSummary>): DocNavGroup[] {
  const seen = new Set<string>();
  const groups: DocNavGroup[] = [];

  for (const def of DOC_NAV_GROUPS) {
    const docs: UserDocSummary[] = [];
    for (const slug of def.slugs) {
      const entry = docsIndex.get(slug);
      if (entry) {
        docs.push(entry);
        seen.add(slug);
      }
    }
    if (docs.length > 0) {
      groups.push({ id: def.id, label: def.label, docs });
    }
  }

  const remaining: UserDocSummary[] = [];
  for (const entry of docsIndex.values()) {
    if (!seen.has(entry.slug)) remaining.push(entry);
  }
  if (remaining.length > 0) {
    remaining.sort((a, b) => a.title.localeCompare(b.title));
    groups.push({ id: "other", label: "Other guides", docs: remaining });
  }

  return groups;
}
