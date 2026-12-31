import type { PageType, PaneView } from "../contexts/PaneContext";
import { compareUrl } from "./compare";

/** The pane view a routed path stands for. Only the path is read: the query string
 *  (a deep-link filter, Compare's ids) never reaches a pane this way, which is why
 *  `updateFirstLeaf` keeps those fields when a sync leaves the pane where it is. */
export function routeToView(pathname: string): PaneView {
  // Both of these must stay above dsPageMatch: /datasets/x/image/y also matches
  // the generic pattern, which would yield an invalid `page: "image"`.
  const dsImageMatch = pathname.match(/^\/datasets\/([^/]+)\/image\/([^/]+)/);
  if (dsImageMatch) return { page: "image-detail", datasetId: dsImageMatch[1], imageId: dsImageMatch[2] };
  const dsVideoMatch = pathname.match(/^\/datasets\/([^/]+)\/video\/([^/]+)/);
  if (dsVideoMatch) return { page: "video-detail", datasetId: dsVideoMatch[1], videoId: dsVideoMatch[2] };
  const dsTrainingMatch = pathname.match(/^\/datasets\/([^/]+)\/training(\/|$)/);
  if (dsTrainingMatch) return { page: "training", datasetId: dsTrainingMatch[1] };
  const dsPageMatch = pathname.match(/^\/datasets\/([^/]+)\/([^/]+)/);
  if (dsPageMatch) {
    const seg = dsPageMatch[2] as PageType;
    return { page: seg as PageType, datasetId: dsPageMatch[1] };
  }
  if (pathname.startsWith("/booru")) return { page: "booru" };
  if (pathname.startsWith("/file-browser")) return { page: "file-browser" };
  // The ids live in the query string, which this function never sees, so a pane
  // synced from a routed /compare opens empty and says so (docs/dev/gallery/compare.md).
  if (pathname.startsWith("/compare")) return { page: "compare" };
  return { page: "datasets" };
}

/** The URL for a pane view: the inverse of `routeToView`, used to keep the address bar
 *  on whatever the first pane shows. Null when the view has no URL of its own (a
 *  dataset page with no dataset picked yet). */
export function viewToPath(view: PaneView): string | null {
  switch (view.page) {
    case "datasets": return "/datasets";
    case "booru": return "/booru";
    case "file-browser": return "/file-browser";
    case "compare": return view.compareIds?.length ? compareUrl(view.compareIds, view.compareFrom) : "/compare";
    case "image-detail":
      return view.datasetId && view.imageId ? `/datasets/${view.datasetId}/image/${view.imageId}` : null;
    case "video-detail":
      return view.datasetId && view.videoId ? `/datasets/${view.datasetId}/video/${view.videoId}` : null;
    default:
      return view.datasetId ? `/datasets/${view.datasetId}/${view.page}` : null;
  }
}
