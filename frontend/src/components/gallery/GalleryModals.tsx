import { useQuery } from "@tanstack/react-query";
import { ArrowRightFromLine, Copy, Edit2, FolderInput, Plus, Trash2 } from "lucide-react";
import type { ContentSummary } from "../../api/contentGroups";
import { imagesApi, type ImageFilterParams } from "../../api/images";
import type { Dataset, ImageListItem, SubfolderInfo } from "../../types";
import { apiErrorDetail, isNotFound } from "../../utils/apiError";
import type { SubfolderNode } from "../../utils/subfolderTree";
import type { useGallerySubfolders } from "../../hooks/useGallerySubfolders";
import type { useGalleryDnd } from "../../hooks/useGalleryDnd";
import ConfirmDialog from "../common/ConfirmDialog";
import ContextMenu, { type ContextMenuAction } from "../common/ContextMenu";
import ImportFolderModal from "../common/ImportFolderModal";
import ModalShell from "../common/ModalShell";
import MoveToDatasetModal from "../common/MoveToDatasetModal";
import ContentGroupsModal from "../content/ContentGroupsModal";
import GenerationMetadata from "../image/GenerationMetadata";
import LookForDialog from "./LookForDialog";
import MoveSubfolderModal from "./MoveSubfolderModal";

export interface GalleryModalsProps {
  datasetId: string | undefined;
  dataset: Dataset | undefined;
  allDatasets: Dataset[];
  subfolders: SubfolderInfo[];
  activeSubfolder: string | undefined;
  genMetaImage: ImageListItem | null;
  onCloseGenMeta: () => void;
  showContentModal: boolean;
  onCloseContentModal: () => void;
  onContentGrouped: (next: ContentSummary) => void;
  showLookFor: boolean;
  selectedIdsInDataset: string[];
  filterParams: ImageFilterParams;
  onCloseLookFor: () => void;
  showImport: boolean;
  onCloseImport: () => void;
  sf: ReturnType<typeof useGallerySubfolders>;
  dnd: Pick<ReturnType<typeof useGalleryDnd>, "showRenumberConfirm" | "setShowRenumberConfirm" | "renumberMutation">;
}

// Most-used first, destructive last. Four of the six call the *same* setters the hover
// buttons already call — the menu is additive, nothing was relocated into it. Rename
// and Move have no button counterpart because a 180 px row already holds four; that is
// deliberate, not an unfinished set.
function folderMenuActions(node: SubfolderNode, sf: ReturnType<typeof useGallerySubfolders>): ContextMenuAction[] {
  return [
    {
      label: "New subfolder inside…",
      icon: <Plus size={13} />,
      onClick: () => { sf.setCreateChildOf(node.path); sf.setNewChildName(""); },
    },
    {
      label: "Rename…",
      icon: <Edit2 size={13} />,
      onClick: () => { sf.setRenamingPath(node.path); sf.setRenameDraft(node.label); },
    },
    {
      label: "Move to…",
      icon: <FolderInput size={13} />,
      onClick: () => sf.setPendingRepathSubfolder(node),
    },
    {
      label: "Move to another dataset…",
      icon: <ArrowRightFromLine size={13} />,
      onClick: () => sf.setPendingMoveSubfolder(node),
    },
    {
      label: "Copy to another dataset…",
      icon: <Copy size={13} />,
      onClick: () => sf.setPendingCopySubfolder(node),
    },
    {
      label: "Delete",
      icon: <Trash2 size={13} />,
      onClick: () => sf.setPendingDeleteSubfolder(node),
      danger: true,
    },
  ];
}

export default function GalleryModals(props: GalleryModalsProps) {
  const { datasetId, genMetaImage, sf, dnd } = props;
  const { pendingDeleteSubfolder, pendingMoveSubfolder, pendingRepathSubfolder, pendingCopySubfolder, folderMenu } = sf;

  // The list says only *whether* an image has generation metadata; the JSON is
  // about 55 KB a row on ComfyUI output, so it is fetched when the modal opens
  // (M9 stage 11). Same key and fetcher as `ImageDetailPage`, so the two share
  // one cache entry and its invalidations.
  const genMetaQuery = useQuery({
    queryKey: ["image", genMetaImage?.id],
    queryFn: () => imagesApi.get(genMetaImage!.id),
    enabled: !!genMetaImage,
    // The detail page's rule: a 404 (deleted while the modal was open) is
    // terminal, anything else keeps the app-wide single retry.
    retry: (failureCount, err) => (isNotFound(err) ? false : failureCount < 1),
  });

  return (
    <>
      {/* Generation metadata modal */}
      {genMetaImage && (
        <ModalShell
          label={`Generation info — ${genMetaImage.filename}`}
          onClose={props.onCloseGenMeta}
          closeOnBackdrop
          overlayClassName="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex items-center justify-center"
          className=""
          style={{
            background: "var(--surface-1)", border: "1px solid var(--line)",
            borderRadius: "var(--r-lg)", padding: "16px 20px",
            width: 480, maxWidth: "90vw", maxHeight: "80vh", overflowY: "auto",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 8 }}>
            <span style={{ fontSize: 13, fontWeight: 600, color: "var(--fg)" }}>
              {genMetaImage.filename}
            </span>
            <button
              className="icon-btn"
              aria-label="Close"
              style={{ width: 24, height: 24 }}
              onClick={props.onCloseGenMeta}
            >
              ×
            </button>
          </div>
          {genMetaQuery.isPending ? (
            <div style={{ fontSize: 12, color: "var(--fg-mute)" }}>Loading…</div>
          ) : genMetaQuery.isError ? (
            <div style={{ fontSize: 12, color: "var(--bad)" }}>
              {apiErrorDetail(genMetaQuery.error, "Could not load the generation info")}
            </div>
          ) : genMetaQuery.data?.generation_metadata ? (
            <GenerationMetadata metadata={genMetaQuery.data.generation_metadata} filename={genMetaImage.filename} />
          ) : (
            <div style={{ fontSize: 12, color: "var(--fg-mute)" }}>No generation info recorded.</div>
          )}
        </ModalShell>
      )}

      {props.showContentModal && datasetId && (
        <ContentGroupsModal
          datasetId={datasetId}
          onClose={props.onCloseContentModal}
          onGrouped={props.onContentGrouped}
        />
      )}
      {props.showLookFor && datasetId && (
        <LookForDialog
          datasetId={datasetId}
          selectedIds={props.selectedIdsInDataset}
          filterParams={props.filterParams}
          onClose={props.onCloseLookFor}
        />
      )}
      {dnd.showRenumberConfirm && (
        <ConfirmDialog
          title="Renumber Files"
          message={`Rename images to sequential names (${props.activeSubfolder ? (props.activeSubfolder.split("/").pop() || "image") : "image"}_001, _002, …) in current custom order?`}
          confirmLabel={dnd.renumberMutation.isPending ? "Renaming…" : "Renumber"}
          onConfirm={() => dnd.renumberMutation.mutate()}
          onCancel={() => dnd.setShowRenumberConfirm(false)}
        />
      )}

      {pendingDeleteSubfolder && (
        <ConfirmDialog
          title={`Delete "${pendingDeleteSubfolder.path || "(root)"}"`}
          message={sf.deleteDialogMessage}
          confirmLabel="Delete Subfolder"
          danger
          onConfirm={() => sf.deleteSubfolderMutation.mutate(pendingDeleteSubfolder.path)}
          onCancel={() => sf.setPendingDeleteSubfolder(null)}
        />
      )}

      {pendingMoveSubfolder && (
        <MoveToDatasetModal
          count={pendingMoveSubfolder.image_count}
          currentDatasetId={datasetId!}
          isPending={sf.moveSubfolderToDatasetMutation.isPending}
          onConfirm={(targetId, subfolder) => sf.moveSubfolderToDatasetMutation.mutate({ targetId, subfolder })}
          onClose={() => sf.setPendingMoveSubfolder(null)}
        />
      )}

      {/* Subfolder row context menu. "All" is the no-filter state rather than a folder,
          and `(root)` has no path to rename and its actions are a pixel away already —
          so neither row gets one. */}
      {folderMenu && (
        <ContextMenu
          x={folderMenu.x}
          y={folderMenu.y}
          actions={folderMenuActions(folderMenu.node, sf)}
          onClose={() => sf.setFolderMenu(null)}
        />
      )}

      {pendingRepathSubfolder && (
        <MoveSubfolderModal
          node={pendingRepathSubfolder}
          subfolders={props.subfolders}
          isPending={sf.repathSubfolderMutation.isPending}
          onConfirm={(newPath) => sf.repathSubfolderMutation.mutate({ path: pendingRepathSubfolder.path, newPath, kind: "move" })}
          onClose={() => sf.setPendingRepathSubfolder(null)}
        />
      )}

      {pendingCopySubfolder && (
        <MoveToDatasetModal
          mode="copy"
          count={pendingCopySubfolder.image_count}
          currentDatasetId={datasetId!}
          isPending={sf.copySubfolderToDatasetMutation.isPending}
          onConfirm={(targetId, subfolder) => sf.copySubfolderToDatasetMutation.mutate({ targetId, subfolder })}
          onClose={() => sf.setPendingCopySubfolder(null)}
        />
      )}

      {props.showImport && (
        <ImportFolderModal
          datasets={props.allDatasets.length ? props.allDatasets : props.dataset ? [props.dataset] : []}
          initialDatasetId={datasetId ?? undefined}
          onClose={props.onCloseImport}
        />
      )}
    </>
  );
}
