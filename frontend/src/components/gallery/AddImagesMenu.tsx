import { useId, type ReactNode } from "react";

import { usePopover } from "../../hooks/usePopover";
import { MENU_PANEL_STYLE } from "../common/menuStyle";

/**
 * "Add images ▾": Upload, Import folder and Rescan behind one button, with the upload's
 * destination subfolder inside it (M12 review pass, ruling 7).
 *
 * A non-modal `role="dialog"` built on `usePopover`, not a `MenuButton`: the "Upload into"
 * `<select>` cannot live inside `role="menu"`, whose arrow keys would fight the select's
 * own (`docs/dev/menus-popovers.md`).
 *
 * The file input is **not** in here. It stays mounted in the toolbar, because this panel
 * unmounts when it closes and a file chooser opened from an unmounted input never reports
 * back; "Upload files…" just clicks it. Busy states read on the trigger as well as on
 * their item, since the panel is closed while they run.
 */
export default function AddImagesMenu({
  subfolders, uploadSubfolder, onUploadSubfolder, uploading, rescanning, onUpload, onImport, onRescan,
}: {
  /** Named subfolders to offer as an upload destination; the root is always offered. */
  subfolders: string[];
  uploadSubfolder: string;
  onUploadSubfolder: (path: string) => void;
  uploading: boolean;
  rescanning: boolean;
  /** Opens the file chooser — a click on the toolbar's hidden file input. */
  onUpload: () => void;
  onImport: () => void;
  onRescan: () => void;
}) {
  const { open, setOpen, anchorRef, triggerRef } = usePopover<HTMLDivElement>();
  const panelId = useId();
  const status = uploading ? "Uploading…" : rescanning ? "Rescanning…" : null;

  const closeAndFocus = () => {
    setOpen(false);
    triggerRef.current?.focus();
  };

  return (
    <div ref={anchorRef} style={{ position: "relative", display: "inline-flex" }}>
      <button
        type="button"
        ref={triggerRef}
        className="btn"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        onClick={() => setOpen((o) => !o)}
        style={{ whiteSpace: "nowrap" }}
      >
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden>
          <path d="M8 10V2M5 5l3-3 3 3M2.5 13.5h11"/>
        </svg>
        Add images
        {status && <span style={{ color: "var(--fg-mute)" }}>· {status}</span>}
        <svg width="9" height="9" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden>
          <path d="M3 6l5 5 5-5" />
        </svg>
      </button>

      {open && (
        <div
          id={panelId}
          role="dialog"
          aria-label="Add images"
          style={{
            ...MENU_PANEL_STYLE,
            position: "absolute", top: "calc(100% + 4px)", right: 0, zIndex: 1000,
            width: 260, display: "flex", flexDirection: "column",
          }}
        >
          {subfolders.length > 0 && (
            <label style={{ display: "flex", alignItems: "center", gap: 8, padding: "6px 14px 8px", fontSize: 12, color: "var(--fg-mute)" }}>
              Upload into
              <select
                className="select"
                style={{ flex: 1, minWidth: 0 }}
                value={uploadSubfolder}
                onChange={(e) => onUploadSubfolder(e.target.value)}
                title="Upload to subfolder"
              >
                <option value="">(root)</option>
                {subfolders.map((p) => <option key={p} value={p}>{p}</option>)}
              </select>
            </label>
          )}

          <Item
            disabled={uploading}
            title={uploading ? "An upload into this dataset is already running" : "Upload images or videos from this computer"}
            onClick={() => { onUpload(); closeAndFocus(); }}
          >
            {uploading ? "Uploading…" : "Upload files…"}
          </Item>
          <Item
            title="Import a folder of images into this dataset"
            // Focus goes to the trigger first: the import dialog records what had focus
            // as the place to hand it back, and this item is about to unmount.
            onClick={() => { triggerRef.current?.focus(); setOpen(false); onImport(); }}
          >
            Import folder…
          </Item>
          <Item
            disabled={rescanning}
            title="Rescan folder from disk — pick up images and .txt captions added outside the app"
            onClick={() => { onRescan(); closeAndFocus(); }}
          >
            {rescanning ? "Rescanning…" : "Rescan from disk"}
          </Item>
        </div>
      )}
    </div>
  );
}

/** One action row. `aria-disabled`, not `disabled`, so the reason in `title` still shows
 *  — the menus' disabled-item rule. */
function Item({ disabled, title, onClick, children }: {
  disabled?: boolean;
  title: string;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      aria-disabled={disabled || undefined}
      title={title}
      onClick={() => { if (!disabled) onClick(); }}
      style={{
        display: "block", width: "100%", padding: "7px 14px", fontSize: 13,
        background: "none", border: "none", color: "var(--fg)", textAlign: "left",
        cursor: disabled ? "default" : "pointer", opacity: disabled ? 0.45 : 1,
      }}
      onMouseEnter={(e) => { if (!disabled) e.currentTarget.style.background = "var(--surface-3)"; }}
      onMouseLeave={(e) => (e.currentTarget.style.background = "none")}
    >
      {children}
    </button>
  );
}
