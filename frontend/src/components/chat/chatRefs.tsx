import { useQuery } from "@tanstack/react-query";
import type { FilterRef, ImageRef } from "../../api/chats";
import { filterSpecParams, type FilterSpec } from "../../api/health";
import { imagesApi } from "../../api/images";
import { imagesCountKey } from "../../constants/queryKeys";
import { useOpenBeside } from "../../hooks/useOpenBeside";
import { encodeFilterLink } from "../../utils/filterLink";

// The gallery link's label cap (`sanitizeFilterLink`).
const LINK_LABEL_MAX = 200;

/** `[[image:N]]`: the image's thumbnail and number, opening its detail view beside the
 *  chat. An image that has left the dataset keeps its number and opens nothing. */
export function ImageRefChip({ image, datasetId }: { image: ImageRef; datasetId: string }) {
  const openBeside = useOpenBeside();
  if (!image.image_id) {
    return (
      <span className="badge" data-testid={`image-ref-${image.n}`} title="This image is no longer in the dataset">
        image {image.n} · gone
      </span>
    );
  }
  const id = image.image_id;
  return (
    <button
      type="button"
      className="badge chat-ref"
      data-testid={`image-ref-${image.n}`}
      title={image.file_name ? `${image.file_name}: open it beside the chat` : "Open it beside the chat"}
      onClick={() => openBeside(`/datasets/${datasetId}/image/${id}`, { page: "image-detail", datasetId, imageId: id }, { split: true })}
    >
      <img src={imagesApi.thumbnailUrl(id)} alt="" loading="lazy" className="chat-ref-thumb" />
      image {image.n}
    </button>
  );
}

/** `[[filter:N]]`: how many images the filter selects now, opening them in the gallery
 *  beside the chat. The words are Crucible's (`describe_filter`), never the model's. */
export function FilterRefChip({ filter, datasetId }: { filter: FilterRef; datasetId: string }) {
  const openBeside = useOpenBeside();
  const spec = filter.spec as FilterSpec;
  const params = { dataset_id: datasetId, ...filterSpecParams(spec) };
  const unavailable = !!filter.replaced || !!filter.gone;
  const { data: count } = useQuery({
    queryKey: imagesCountKey(datasetId, params),
    queryFn: () => imagesApi.count(params).then((r) => r.count),
    enabled: !unavailable,
  });
  if (filter.replaced) {
    return (
      <span
        className="badge"
        data-testid={`filter-ref-${filter.n}`}
        data-replaced="true"
        title="This content group was replaced by a later regroup"
        style={{ opacity: 0.7 }}
      >
        filter {filter.n} · {filter.label} · replaced by regroup
      </span>
    );
  }
  if (filter.gone) {
    return (
      <span
        className="badge"
        data-testid={`filter-ref-${filter.n}`}
        data-gone="true"
        data-set="true"
        title="This fixed image set is no longer available"
        style={{ opacity: 0.7 }}
      >
        filter {filter.n} · {filter.label} · gone
      </span>
    );
  }
  const open = () => {
    // No keys is the whole dataset, which a link cannot carry (the gallery refuses an
    // empty one): open the gallery as it is.
    if (Object.keys(params).length === 1) {
      openBeside(`/datasets/${datasetId}/gallery`, { page: "gallery", datasetId }, { split: true });
      return;
    }
    // The link's label is capped (`sanitizeFilterLink`), and a search can make ours long.
    const label = filter.label.length > LINK_LABEL_MAX ? `${filter.label.slice(0, LINK_LABEL_MAX - 1)}…` : filter.label;
    const link = encodeFilterLink({ label, spec });
    openBeside(`/datasets/${datasetId}/gallery?filter=${link}`, { page: "gallery", datasetId, filter: link }, { split: true });
  };
  const isSet = !!filter.is_set || !!spec.image_set;
  const isNarrowedSet = isSet && Object.entries(spec).some(
    ([k, v]) => k !== "image_set" && k !== "image_set_part" && v !== undefined && v !== null,
  );
  const kindTitle = isNarrowedSet
    ? `Live filter over a fixed image set (the set stays fixed; extra conditions update live) — ${filter.label}: open in the gallery beside the chat`
    : isSet
      ? `Fixed image set (does not update when images change) — ${filter.label}: open in the gallery beside the chat`
      : `Live filter — ${filter.label}: open these images in the gallery beside the chat`;
  return (
    <button
      type="button"
      className="badge chat-ref"
      data-testid={`filter-ref-${filter.n}`}
      data-set={isSet ? "true" : undefined}
      title={kindTitle}
      onClick={open}
    >
      {count === undefined ? "…" : count.toLocaleString()} images · {filter.label} · Open in gallery
    </button>
  );
}
