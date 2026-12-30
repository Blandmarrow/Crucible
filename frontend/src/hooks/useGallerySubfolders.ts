import { useState, type Dispatch, type SetStateAction } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { datasetsApi } from "../api/datasets";
import { imagesApi } from "../api/images";
import type { FilterSpec } from "../api/health";
import type { SubfolderInfo } from "../types";
import { apiErrorDetail } from "../utils/apiError";
import { ancestorPaths, type SubfolderNode } from "../utils/subfolderTree";
import { invalidateAttributeScope } from "../constants/queryKeys";
import { hasAnyFilter, isInSubtree, withoutSubtree, type PreviousGalleryFilters } from "../utils/galleryState";

export interface FolderMenuState {
  x: number;
  y: number;
  node: SubfolderNode;
}

export interface UseGallerySubfoldersParams {
  datasetId: string | undefined;
  subfolders: SubfolderInfo[];
  activeSubfolder: string | undefined;
  setActiveSubfolder: Dispatch<SetStateAction<string | undefined>>;
  setExpandedPaths: Dispatch<SetStateAction<Set<string>>>;
  setPreviousFilters: Dispatch<SetStateAction<PreviousGalleryFilters | null>>;
  setActiveLinkSpec: Dispatch<SetStateAction<FilterSpec | null>>;
  setUploadSubfolder: Dispatch<SetStateAction<string>>;
  resetPage: () => void;
}

export function useGallerySubfolders({
  datasetId,
  subfolders,
  activeSubfolder,
  setActiveSubfolder,
  setExpandedPaths,
  setPreviousFilters,
  setActiveLinkSpec,
  setUploadSubfolder,
  resetPage,
}: UseGallerySubfoldersParams) {
  const qc = useQueryClient();

  const [showCreateSubfolder, setShowCreateSubfolder] = useState(false);
  const [newSubfolderName, setNewSubfolderName] = useState("");
  const [pendingDeleteSubfolder, setPendingDeleteSubfolder] = useState<SubfolderInfo | null>(null);
  const [pendingMoveSubfolder, setPendingMoveSubfolder] = useState<SubfolderInfo | null>(null);
  const [pendingCopySubfolder, setPendingCopySubfolder] = useState<SubfolderInfo | null>(null);
  const [createChildOf, setCreateChildOf] = useState<string | null>(null);
  const [newChildName, setNewChildName] = useState("");
  // Right-click menu on a named subfolder row. Rendered with the other overlays, not
  // inside SubfolderSidebarRow — the node it describes may collapse out from under it.
  const [folderMenu, setFolderMenu] = useState<FolderMenuState | null>(null);
  const [pendingRepathSubfolder, setPendingRepathSubfolder] = useState<SubfolderNode | null>(null);
  // Inline rename. Single-segment by construction (see the input's onChange).
  const [renamingPath, setRenamingPath] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");

  // One mutation for rename, the Move-to… picker and the drag — all three are the same
  // subtree prefix rewrite server-side, and all three need the same client-side
  // re-pointing afterwards. Deliberately *not* folded into moveToSubfolderMutation:
  // that one's clear() touches the module-global selection store, which must never
  // fire for a folder operation. See docs/dev/gallery/subfolder-rename.md § Renaming and moving a subfolder.
  const repathSubfolderMutation = useMutation({
    mutationFn: (p: { path: string; newPath: string; kind: "rename" | "move" }) =>
      datasetsApi.repathSubfolder(datasetId!, p.path, p.newPath),
    onSuccess: (data, vars) => {
      const from = data.previous_path;
      const to = data.path;
      const inSubtree = (p: string) => isInSubtree(p, from);
      const rewrite = (p: string) => to + p.slice(from.length);

      qc.invalidateQueries({ queryKey: ["subfolders", datasetId] });
      // The count key nests under this prefix, so pagination refreshes for free.
      qc.invalidateQueries({ queryKey: ["images", datasetId] });

      // Re-point, never clear: unlike a delete, the folder still exists. And no
      // resetPage() — the image set is identical, only its label changed.
      if (activeSubfolder !== undefined && inSubtree(activeSubfolder)) setActiveSubfolder(rewrite(activeSubfolder));
      setPreviousFilters((prev) =>
        prev && prev.activeSubfolder !== undefined && inSubtree(prev.activeSubfolder)
          ? { ...prev, activeSubfolder: rewrite(prev.activeSubfolder) }
          : prev,
      );
      setActiveLinkSpec((prev) =>
        prev?.subfolder !== undefined && inSubtree(prev.subfolder)
          ? { ...prev, subfolder: rewrite(prev.subfolder) }
          : prev,
      );
      // expandedPaths is a Set keyed by path, so a re-path orphans every key and
      // silently collapses the branch the user was working in. Rebuild it through the
      // same map, and add the destination's ancestors so a folder dropped into a
      // collapsed parent is revealed where it landed.
      setExpandedPaths(prev => {
        const next = new Set<string>();
        for (const p of prev) next.add(inSubtree(p) ? rewrite(p) : p);
        for (const p of ancestorPaths(to)) next.add(p);
        return next;
      });
      // The activeSubfolder effect covers the common case, but the user can override
      // the upload target independently — re-point it or the <select> renders blank.
      setUploadSubfolder(prev => (inSubtree(prev) ? rewrite(prev) : prev));
      setCreateChildOf(prev => (prev !== null && inSubtree(prev) ? null : prev));

      setRenamingPath(null);
      setPendingRepathSubfolder(null);
      const parent = to.includes("/") ? to.slice(0, to.lastIndexOf("/")) : "";
      toast.success(
        vars.kind === "rename"
          ? `Renamed to "${to}"`
          : `Moved "${to.split("/").pop()}" into "${parent || "(root)"}"`
      );
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not move the subfolder")),
  });

  const createSubfolderMutation = useMutation({
    mutationFn: (path: string) => datasetsApi.createSubfolder(datasetId!, path),
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: ["subfolders", datasetId] });
      setShowCreateSubfolder(false);
      setNewSubfolderName("");
      setCreateChildOf(null);
      setNewChildName("");
      // Selecting it is also what reveals it: the activeSubfolder effect opens every
      // ancestor, so a child created inside a collapsed parent is visible where it landed.
      setActiveSubfolder(data.path);
      toast.success(`Created subfolder "${data.path}"`);
    },
    onError: () => toast.error("Failed to create subfolder"),
  });

  const deleteSubfolderMutation = useMutation({
    mutationFn: (path: string) => datasetsApi.deleteSubfolder(datasetId!, path),
    onSuccess: (_data, path) => {
      qc.invalidateQueries({ queryKey: ["subfolders", datasetId] });
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      setPendingDeleteSubfolder(null);
      // The same re-pointing repathSubfolderMutation does, except the folder is gone, so
      // every path-keyed piece of state under it is cleared rather than rewritten.
      // `delete_subfolder` removes `path` *and* `path/%` plus every declared entry below,
      // so the whole subtree goes. Pruning expandedPaths matters now that the set is
      // persisted: dead keys would be stored forever, and a folder later re-created at the
      // same path would come back pre-expanded.
      if (activeSubfolder !== undefined && isInSubtree(activeSubfolder, path)) {
        setActiveSubfolder(undefined);
        resetPage();
      }
      setPreviousFilters((prev) => {
        if (!prev || prev.activeSubfolder === undefined || !isInSubtree(prev.activeSubfolder, path)) return prev;
        const next: PreviousGalleryFilters = { ...prev, activeSubfolder: undefined };
        return hasAnyFilter(next) ? next : null;
      });
      setExpandedPaths(prev => withoutSubtree(prev, path));
      // `isInSubtree("", path)` is false, so the root upload target is never disturbed.
      setUploadSubfolder(prev => (isInSubtree(prev, path) ? "" : prev));
      setCreateChildOf(prev => (prev !== null && isInSubtree(prev, path) ? null : prev));
      toast.success(`Deleted subfolder "${path}"`);
    },
    onError: () => toast.error("Failed to delete subfolder"),
  });

  const moveSubfolderToDatasetMutation = useMutation({
    mutationFn: (params: { targetId: string; subfolder: string }) =>
      imagesApi.batchMoveDataset(
        { source_dataset_id: datasetId!, source_subfolder: pendingMoveSubfolder!.path },
        params.targetId,
        params.subfolder,
      ),
    onSuccess: (data) => {
      const moved = pendingMoveSubfolder?.path;
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      qc.invalidateQueries({ queryKey: ["subfolders", datasetId] });
      qc.invalidateQueries({ queryKey: ["images", data.target_dataset_id] });
      qc.invalidateQueries({ queryKey: ["subfolders", data.target_dataset_id] });
      qc.invalidateQueries({ queryKey: ["datasets"] });
      qc.invalidateQueries({ queryKey: ["dataset", datasetId] });
      qc.invalidateQueries({ queryKey: ["dataset", data.target_dataset_id] });
      invalidateAttributeScope(qc, datasetId);
      invalidateAttributeScope(qc, data.target_dataset_id);
      // Deliberately prunes nothing from expandedPaths, unlike the delete above: the
      // backend matches `Image.subfolder == source_subfolder` exactly, one level, and
      // never touches declared_subfolders — move `alpha` and everything under
      // `alpha/inner` stays exactly where it was. Snapping the branch shut here would
      // close a folder that is still full, and persist that as the user's choice.
      if (moved !== undefined) {
        if (activeSubfolder !== undefined && isInSubtree(activeSubfolder, moved)) {
          setActiveSubfolder(undefined);
          resetPage();
        }
        // Match exact level (`===`), matching `batchMoveDataset`'s one-level contract
        // above so a saved child folder (`alpha/inner`) whose images stayed put is kept.
        setPreviousFilters((prev) => {
          if (!prev || prev.activeSubfolder === undefined || prev.activeSubfolder !== moved) return prev;
          const next: PreviousGalleryFilters = { ...prev, activeSubfolder: undefined };
          return hasAnyFilter(next) ? next : null;
        });
      }
      toast.success(`Moved ${data.moved} image${data.moved !== 1 ? "s" : ""} to dataset`);
      if (data.attribute_conflicts?.length) {
        toast(`Attribute merge warnings: ${data.attribute_conflicts.join("; ")}`, {
          icon: "⚠️",
          duration: 6000,
        });
      }
      setPendingMoveSubfolder(null);
    },
    onError: () => toast.error("Move to dataset failed"),
  });

  const copySubfolderToDatasetMutation = useMutation({
    mutationFn: (params: { targetId: string; subfolder: string }) =>
      imagesApi.batchCopyDataset(
        { source_dataset_id: datasetId!, source_subfolder: pendingCopySubfolder!.path },
        params.targetId,
        params.subfolder,
      ),
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: ["images", data.target_dataset_id] });
      qc.invalidateQueries({ queryKey: ["subfolders", data.target_dataset_id] });
      qc.invalidateQueries({ queryKey: ["datasets"] });
      qc.invalidateQueries({ queryKey: ["dataset", data.target_dataset_id] });
      invalidateAttributeScope(qc, data.target_dataset_id);
      toast.success(`Copied ${data.copied} image${data.copied !== 1 ? "s" : ""} to dataset`);
      if (data.attribute_conflicts?.length) {
        toast(`Attribute merge warnings: ${data.attribute_conflicts.join("; ")}`, {
          icon: "⚠️",
          duration: 6000,
        });
      }
      setPendingCopySubfolder(null);
    },
    onError: () => toast.error("Copy to dataset failed"),
  });

  const deleteDialogMessage = pendingDeleteSubfolder
    ? (() => {
        const childFolders = pendingDeleteSubfolder.path
          ? subfolders.filter(sf => sf.path.startsWith(pendingDeleteSubfolder.path + "/"))
          : [];
        const childCount = childFolders.length;
        const totalImages = pendingDeleteSubfolder.image_count + childFolders.reduce((s, sf) => s + sf.image_count, 0);
        const parts: string[] = [];
        if (childCount > 0) parts.push(`${childCount} child subfolder${childCount !== 1 ? "s" : ""}`);
        if (totalImages > 0) parts.push(`${totalImages} image${totalImages !== 1 ? "s" : ""}`);
        return parts.length > 0
          ? `This will remove ${parts.join(" and ")}. All images will be moved to root (ungrouped) — not deleted.`
          : "This empty subfolder will be removed.";
      })()
    : "";

  // Enter commits a rename. `name` is already separator-free (stripped on input) and
  // trimmed; the no-op cases are dropped here rather than sent, which is what makes the
  // endpoint's empty/same-path/'..' 400 branches unreachable from the UI.
  const commitRename = (node: SubfolderNode) => {
    const name = renameDraft.trim();
    if (!name || name === node.label || name === "." || name === "..") { setRenamingPath(null); return; }
    const parent = node.path.includes("/") ? node.path.slice(0, node.path.lastIndexOf("/")) : "";
    repathSubfolderMutation.mutate({
      path: node.path,
      newPath: parent ? `${parent}/${name}` : name,
      kind: "rename",
    });
  };

  return {
    showCreateSubfolder, setShowCreateSubfolder,
    newSubfolderName, setNewSubfolderName,
    createChildOf, setCreateChildOf,
    newChildName, setNewChildName,
    folderMenu, setFolderMenu,
    renamingPath, setRenamingPath,
    renameDraft, setRenameDraft,
    pendingDeleteSubfolder, setPendingDeleteSubfolder,
    pendingMoveSubfolder, setPendingMoveSubfolder,
    pendingCopySubfolder, setPendingCopySubfolder,
    pendingRepathSubfolder, setPendingRepathSubfolder,
    repathSubfolderMutation,
    createSubfolderMutation,
    deleteSubfolderMutation,
    moveSubfolderToDatasetMutation,
    copySubfolderToDatasetMutation,
    deleteDialogMessage,
    commitRename,
  };
}
