import { create } from "zustand";
import {
  GALLERY_CARD_ATTRIBUTES_KEY,
  GALLERY_CHECKBOX_SIZE_KEY,
  GALLERY_LICENSE_BADGE_KEY,
  GALLERY_STYLE_METER_KEY,
  LABEL_HOTKEYS_KEY,
  SIDEBAR_SHOW_BOORU_KEY,
  SYNONYMS_ENABLED_KEY,
  clampGalleryCheckboxSize,
  getGalleryCardAttributes,
  getGalleryCheckboxSize,
  getGalleryLicenseBadge,
  getGalleryStyleMeter,
  getLabelHotkeysEnabled,
  getSidebarShowBooru,
  getSynonymsEnabled,
} from "../constants/storage";

/**
 * Live UI preferences that must reach already-mounted components.
 *
 * These are localStorage-backed like the other preference keys, but reading
 * localStorage at render time is not enough: split-view panes can hold
 * SettingsPage and GalleryPage at the same time, so a change made in Settings
 * has to re-render the gallery cards immediately rather than on next mount.
 *
 * Keys live in constants/storage.ts (single registry); this store owns the
 * write-back so components never touch localStorage for these directly.
 */
interface UiPrefsStore {
  /** Gallery selection checkbox edge length, in px. */
  galleryCheckboxSize: number;
  setGalleryCheckboxSize: (size: number) => void;
  /** Whether gallery cards show each image's effective license. */
  galleryLicenseBadge: boolean;
  setGalleryLicenseBadge: (on: boolean) => void;
  /** Whether gallery cards show the style-match percentile meter. On by default.
   *  Also gates the request behind it — `useStyleDistribution` takes this as its
   *  `enabled`, so switching it off stops the fetch, not just the render. */
  galleryStyleMeter: boolean;
  setGalleryStyleMeter: (on: boolean) => void;
  /** Whether gallery cards show a compact 1-line attribute summary (when axes exist). On by default. */
  galleryCardAttributes: boolean;
  setGalleryCardAttributes: (on: boolean) => void;
  /** Whether Booru Browser appears in the sidebar bottom Utility Dock (4 slots vs 3). On by default. */
  showBooruInSidebar: boolean;
  setShowBooruInSidebar: (on: boolean) => void;
  /** Whether single-key label hotkeys are live in the image detail view. On by
   *  default. In the store rather than read from localStorage at render time so
   *  toggling it in Settings reaches an already-mounted detail pane in split
   *  view — the same reason the three preferences above live here. */
  labelHotkeysEnabled: boolean;
  setLabelHotkeysEnabled: (on: boolean) => void;
  /** Whether selecting a word in the caption editor shows the synonym card (#52).
   *  Off by default. Here so a detail pane already open in split view follows a
   *  change made in Settings. */
  synonymsEnabled: boolean;
  setSynonymsEnabled: (on: boolean) => void;
}

export const useUiPrefsStore = create<UiPrefsStore>((set) => ({
  galleryCheckboxSize: getGalleryCheckboxSize(),
  setGalleryCheckboxSize: (size) => {
    const clamped = clampGalleryCheckboxSize(size);
    localStorage.setItem(GALLERY_CHECKBOX_SIZE_KEY, String(clamped));
    set({ galleryCheckboxSize: clamped });
  },
  galleryLicenseBadge: getGalleryLicenseBadge(),
  setGalleryLicenseBadge: (on) => {
    localStorage.setItem(GALLERY_LICENSE_BADGE_KEY, String(on));
    set({ galleryLicenseBadge: on });
  },
  galleryStyleMeter: getGalleryStyleMeter(),
  setGalleryStyleMeter: (on) => {
    localStorage.setItem(GALLERY_STYLE_METER_KEY, String(on));
    set({ galleryStyleMeter: on });
  },
  galleryCardAttributes: getGalleryCardAttributes(),
  setGalleryCardAttributes: (on) => {
    localStorage.setItem(GALLERY_CARD_ATTRIBUTES_KEY, String(on));
    set({ galleryCardAttributes: on });
  },
  showBooruInSidebar: getSidebarShowBooru(),
  setShowBooruInSidebar: (on) => {
    localStorage.setItem(SIDEBAR_SHOW_BOORU_KEY, String(on));
    set({ showBooruInSidebar: on });
  },
  labelHotkeysEnabled: getLabelHotkeysEnabled(),
  setLabelHotkeysEnabled: (on) => {
    localStorage.setItem(LABEL_HOTKEYS_KEY, String(on));
    set({ labelHotkeysEnabled: on });
  },
  synonymsEnabled: getSynonymsEnabled(),
  setSynonymsEnabled: (on) => {
    localStorage.setItem(SYNONYMS_ENABLED_KEY, String(on));
    set({ synonymsEnabled: on });
  },
}));
