import type { ReactNode } from "react";
import { useDroppable } from "@dnd-kit/core";

interface Props {
  id: string;
  children: (p: { setNodeRef: (el: HTMLElement | null) => void; isOver: boolean }) => ReactNode;
}

/** Render-prop wrapper around `useDroppable`. `useDroppable` only registers when it
 *  runs *inside* the `DndContext` that `GalleryPage` renders, and `SubfolderSidebar`
 *  needs two separate droppables inside it (the sidebar sentinel and the `(root)` row)
 *  below its early-return guard. */
export default function DropZone({ id, children }: Props) {
  const { setNodeRef, isOver } = useDroppable({ id });
  return <>{children({ setNodeRef, isOver })}</>;
}
