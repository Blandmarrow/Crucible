# Gallery — selection, subfolders, filters and navigation

`GalleryPage` is where a dataset is read and curated: selecting images, organising them into
virtual subfolders, filtering and sorting the grid, dragging cards and folders around, and the
state the page keeps between visits and hands to the detail view's arrows. This file is the
family's entry point: the tables below route from a code path to whichever file in
`docs/dev/gallery/` owns it. The detail view itself is `docs/dev/image-detail.md`; file naming,
imports and rescan are `docs/dev/image-import.md`; the `GET /images/` param contract every
filter sends is `docs/dev/image-filters.md`.

## The family

| File | Covers |
|---|---|
| [selection.md](gallery/selection.md) | `ImageCard`'s `onSelect`, its memo and per-card selection selector, `GalleryCheckbox` and the overlay z-order, the shift-click range model, select-all-matching-filters, the count key and pagination |
| [subfolders.md](gallery/subfolders.md) | The subfolder sidebar: the `(root)` row, create/delete/move/copy, the upload target, expand/collapse and its persistence, the row context menu |
| [subfolder-rename.md](gallery/subfolder-rename.md) | `PATCH /datasets/{id}/subfolders`, `repath_subfolder`, `repathSubfolderMutation`'s path-keyed bookkeeping, the inline rename, `MoveSubfolderModal` |
| [filters.md](gallery/filters.md) | The toolbar's two flex groups, every filter control and what it persists, `SORT_OPTIONS` and the server's sort allowlist |
| [drag-drop.md](gallery/drag-drop.md) | The `DndContext`, droppable-id namespaces and collision detection, dragging cards onto subfolder rows, manual `sort_order` ordering, file-upload drops |
| [drag-gestures.md](gallery/drag-gestures.md) | Reading the drop target (`dropTargetPath` + preview fade/chip), dragging subfolders onto subfolders (`SubfolderRowDnd`), dropping cards onto the analyst chat beside (`chatDrop.ts`) |
| [state.md](gallery/state.md) | The `gallery-state-*` blob, the debounce rules (PM-012), the save effect and unmount flush, **Reset filters**, the `?filter=` deep link, its chip, and **Back to my filters** |
| [nav.md](gallery/nav.md) | The `gallery-nav-*` context the detail view's arrows walk, `injectNavId`, `atEnd`, the live refresh and live total |
| [compare.md](gallery/compare.md) | The Compare page the selection toolbar opens: routing by id list, opening beside the gallery (`neighbourLeafId`), `POST /images/by-ids`, the actions in the view and what was left unbuilt |
| [compare-viewer.md](gallery/compare-viewer.md) | The Compare viewer: `useLinkedViewport`, the pane (`ComparePane`), the A/B frame (`ABView`) |
| [contact-sheet.md](gallery/contact-sheet.md) | The Compare grid and `POST /images/contact-sheet`: which mode a set opens in, `backend/services/contact_sheet.py`, the export dialog |

## Where things live

Each row names the file that **owns** that code. A `+` clause is a second genuine owner,
not a see-also, and says which part of the code it owns.

### Backend

| Editing… | Read |
|---|---|
| `backend/routers/datasets.py` (the `/{dataset_id}/subfolders` routes) | `docs/dev/gallery/subfolder-rename.md` for the `PATCH` and its guard table; + `docs/dev/gallery/subfolders.md` for the create and delete the sidebar calls |
| `backend/services/dataset_service.py` (its subfolder half) | `docs/dev/gallery/subfolder-rename.md` — `repath_subfolder`, the LIKE escaping it duplicates from `delete_subfolder`, the `declared_subfolders` rebuild; + `docs/dev/gallery/subfolders.md` for `list_subfolders`' root row and `delete_subfolder`'s subtree |
| `backend/services/image_filters.py` | `docs/dev/gallery/filters.md` § Sorting for the ordering block and `_ALLOWED_SORT_FIELDS`; + `docs/dev/image-filters.md` for the filter params and `SELECT_ALL_ID_CAP` |
| `backend/routers/images.py` | `docs/dev/gallery/drag-drop.md` for `PATCH /images/batch/reorder`; + `docs/dev/image-filters.md` for `/images/`, `/count` and `/ids`; + `docs/dev/gallery/compare.md` for `_stamped_items` and `POST /images/by-ids`; + `docs/dev/gallery/contact-sheet.md` for `POST /images/contact-sheet` |
| `backend/tests/test_images_by_ids_http.py` | `docs/dev/gallery/compare.md` |
| `backend/services/contact_sheet.py`, `backend/tests/test_contact_sheet_http.py` | `docs/dev/gallery/contact-sheet.md` |
| `backend/tests/test_subfolder_repath_http.py` | `docs/dev/gallery/subfolder-rename.md` |
| `backend/tests/test_image_sort_fields.py` | `docs/dev/gallery/filters.md` § Sorting |

### Frontend

| Editing… | Read |
|---|---|
| `frontend/src/pages/GalleryPage.tsx` | `docs/dev/gallery/state.md` for the unified PM-012 persisted-state, debounce, deep-link, **Reset filters**, and **Back to my filters** lifecycle; coordinates the `useGallery*` hooks and `components/gallery/` views |
| `frontend/src/utils/galleryState.ts` | `docs/dev/gallery/state.md` for `loadSavedState`, `writeSavedState`, sanitizers (`sanitizeScoreFilters`, `sanitizeAttrClauses`, `sanitizePreviousFilters`), `isLinkSpecStillActive`, `decodeFilterLinkToControls`, and subtree helpers (`isInSubtree`, `withoutSubtree`) |
| `frontend/src/utils/galleryFilterSummary.ts` | `docs/dev/gallery/filters.md` for `buildGalleryFilterParams`, `buildGalleryFilterDefs`, chip/tooltip formatters, `buildAnalystFilterLabel`, and `pruneInvalidAttrClauses` |
| `frontend/src/hooks/useGalleryQueries.ts` | `docs/dev/gallery/nav.md` § The stored context for the `writeNavContext` effect, the TanStack queries (`images`, `totalCount`, `subfolders`, `videos`, `contentGroups`, `datasetAxes`, `imageSetInfo`), and `saveImageSetAsLabelMutation` |
| `frontend/src/hooks/useGalleryIngest.ts` | `docs/dev/image-import.md` for disk rescan (`auto_rescan_on_open` + manual), file upload progress, and `docs/dev/gallery/drag-drop.md` for HTML5 file-drag upload overlay |
| `frontend/src/hooks/useGallerySubfolders.ts` | `docs/dev/gallery/subfolders.md` and `docs/dev/gallery/subfolder-rename.md` for `repathSubfolderMutation`, create/delete/move/copy mutations, and sidebar inline-rename/dialog state |
| `frontend/src/hooks/useGalleryDnd.ts` | `docs/dev/gallery/drag-drop.md` and `docs/dev/gallery/drag-gestures.md` for `PointerSensor`, `collisionDetection`, custom-order reorder/renumber, card-onto-subfolder drops, folder drags, and chat drops |
| `frontend/src/hooks/useGalleryGridNav.ts` | `docs/dev/gallery/selection.md` for roving-tabindex keyboard grid nav, `handleSelect`, select-all-matching, and pagination clamping |
| `frontend/src/components/gallery/SubfolderSidebar.tsx`, `frontend/src/components/gallery/SubfolderSidebarRow.tsx` | `docs/dev/gallery/subfolders.md` and `docs/dev/gallery/subfolder-rename.md` for the 180 px sidebar tree, `(root)` drop row, inline rename, and child creation |
| `frontend/src/components/gallery/GalleryDragOverlay.tsx` | `docs/dev/gallery/drag-gestures.md` for the portaled `<DragOverlay>` card fade, multi-select pill, folder target chip, chat drop chip, and folder drag pill |
| `frontend/src/components/gallery/GalleryFilterBar.tsx`, `frontend/src/components/gallery/GalleryActiveChips.tsx`, `frontend/src/components/gallery/GalleryActionButtons.tsx` | `docs/dev/gallery/filters.md` for the toolbar controls, score-add draft form, removable filter/attribute/stale/set-scope chips, **Back to my filters**, **Ask the analyst**, and action buttons |
| `frontend/src/components/gallery/GalleryGrid.tsx` | `docs/dev/gallery/selection.md` for the file-drop overlay, select-all-matching banner, `SortableContext` image grid, and pagination footer |
| `frontend/src/components/gallery/GalleryModals.tsx` | `docs/dev/image-detail.md` § Gallery generation metadata for the generation-info modal + `docs/dev/gallery/subfolders.md` for the subfolder `ContextMenu` (outside `<DndContext>`) and gallery dialogs |
| `frontend/src/components/gallery/ImageCard.tsx` | `docs/dev/gallery/selection.md` for `onSelect`, the memo and selectors, checkbox target, overlay z-order, `.attr-tag` summary, `card-attr-stale-dot`, right-click `ContextMenu` and `Alt+click` Open beside; + `docs/dev/quality/style-match.md` for the style meter; + `docs/dev/image-detail.md` § Gallery generation metadata for the `<Cpu>` button |
| `frontend/src/components/gallery/SetScopePill.tsx` | `docs/dev/gallery/state.md` § The `?filter=` deep link (inline emerald Toolbar Set Pill + anchored Set Scope Popover) |
| `frontend/src/components/gallery/GalleryCheckbox.tsx` | `docs/dev/gallery/selection.md` |
| `frontend/src/components/gallery/MoveSubfolderModal.tsx` | `docs/dev/gallery/subfolder-rename.md` |
| `frontend/src/components/gallery/DropZone.tsx` | `docs/dev/gallery/drag-drop.md` |
| `frontend/src/components/gallery/SubfolderRowDnd.tsx`, `frontend/src/components/chat/chatDrop.ts`, `frontend/e2e/chat-drop.spec.ts` | `docs/dev/gallery/drag-gestures.md` |
| `frontend/src/components/gallery/SelectionToolbar.tsx` | outside this family: `docs/dev/frontend/core.md` § Frontend state; + `docs/dev/gallery/compare.md` for the Compare button |
| `frontend/src/constants/galleryOptions.ts` | `docs/dev/gallery/filters.md` for `SORT_OPTIONS` (append only) and `MISSING_LICENSE`; + `docs/dev/gallery/drag-drop.md` for the `subfolder:` droppable id helpers; + `docs/dev/gallery/drag-gestures.md` for `folder-drag:` and `canDropFolderOn` |
| `frontend/src/store/selectionStore.ts` | `docs/dev/frontend/core.md` § Frontend state; + `docs/dev/gallery/selection.md` for the additive bulk-select rule and `clearDataset` |
| `frontend/src/hooks/usePaneDatasetId.ts` (`usePaneGallerySubfolder`, `usePaneGalleryFilter`) | `docs/dev/panes-routing.md`; + `docs/dev/gallery/subfolders.md` for why a deep link seeds `seenSubfolder` as an arrival; + `docs/dev/gallery/state.md` for the `?filter=` link |
| `frontend/src/utils/filterLink.ts` | `docs/dev/gallery/state.md` § The `?filter=` deep link |
| `frontend/src/components/gallery/FiltersPanel.tsx`, `FilterControls.tsx`, `AddImagesMenu.tsx` | `docs/dev/gallery/filters.md` § The filter row |
| `frontend/src/components/gallery/LookForDialog.tsx`, `AddToContentGroupModal.tsx`, `frontend/src/components/content/ContentGroupsModal.tsx`, `ExamplePickerPanel.tsx` | `docs/dev/analyst/look-for.md`; `docs/dev/analyst/content-groups-ui.md` |
| `frontend/src/utils/galleryNav.ts`, `frontend/src/pages/ImageDetailPage.tsx` (the arrows) | `docs/dev/gallery/nav.md` |
| `frontend/e2e/gallery-select-all.spec.ts` | `docs/dev/gallery/selection.md`; + `docs/dev/frontend/core.md` § Frontend state for the docked `SelectionToolbar`'s regression |
| `frontend/e2e/gallery-subfolders.spec.ts` | `docs/dev/gallery/subfolder-rename.md`; + `docs/dev/gallery/drag-gestures.md` for why the drag is verified by hand |
| `frontend/e2e/gallery-restore.spec.ts` | `docs/dev/gallery/state.md`; + `docs/dev/gallery/subfolders.md` for the expand/collapse round trips |
| `frontend/e2e/gallery-nav-filters.spec.ts` | `docs/dev/gallery/nav.md` |
| `frontend/src/components/compare/` (`ComparePane`, `ABView`, `MetaStrip`), `frontend/src/hooks/useLinkedViewport.ts` | `docs/dev/gallery/compare-viewer.md`; + `docs/dev/gallery/contact-sheet.md` for `CompareGrid` and `ContactSheetDialog` |
| `frontend/src/pages/ComparePage.tsx`, `frontend/src/hooks/useOpenBeside.ts`, `frontend/src/utils/compare.ts`, `frontend/e2e/compare.spec.ts` | `docs/dev/gallery/compare.md` |
