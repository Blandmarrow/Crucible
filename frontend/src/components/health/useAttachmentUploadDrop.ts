import { useRef, useState, type DragEvent } from "react";
import toast from "react-hot-toast";
import { MAX_ATTACHMENT_UPLOAD_BYTES } from "../../api/noteAttachments";
import { apiErrorDetail } from "../../utils/apiError";

interface Options {
  uploadOne: (file: File) => Promise<unknown>;
  onUploaded: () => void;
  successLabel: (count: number) => string;
}

/** Shared file-upload loop (25 MB guard + toast summary) and drag-and-drop state
 *  for `DocsPanel` and `AttachmentLibraryModal`. */
export function useAttachmentUploadDrop({ uploadOne, onUploaded, successLabel }: Options) {
  const dragDepthRef = useRef(0);
  const [isDragging, setIsDragging] = useState(false);
  const [uploading, setUploading] = useState(false);

  const uploadFiles = async (files: File[]) => {
    if (!files.length) return;
    const valid: File[] = [];
    for (const file of files) {
      if (file.size > MAX_ATTACHMENT_UPLOAD_BYTES) {
        toast.error(`“${file.name}” exceeds the 25 MB upload limit.`);
      } else {
        valid.push(file);
      }
    }
    if (!valid.length) return;

    setUploading(true);
    let added = 0;
    try {
      for (const file of valid) {
        try {
          await uploadOne(file);
          added += 1;
        } catch (err) {
          toast.error(apiErrorDetail(err, `Could not upload “${file.name}”`));
        }
      }
      if (added > 0) {
        onUploaded();
        toast.success(successLabel(added));
      }
    } finally {
      setUploading(false);
    }
  };

  const hasFiles = (e: DragEvent) => Array.from(e.dataTransfer.types).includes("Files");

  const dropHandlers = {
    onDragEnter: (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      dragDepthRef.current += 1;
      setIsDragging(true);
    },
    onDragOver: (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "copy";
    },
    onDragLeave: (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
      if (dragDepthRef.current === 0) setIsDragging(false);
    },
    onDrop: (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      dragDepthRef.current = 0;
      setIsDragging(false);
      if (uploading) return;
      const files = Array.from(e.dataTransfer.files);
      void uploadFiles(files);
    },
  };

  return { uploading, isDragging, uploadFiles, dropHandlers };
}
