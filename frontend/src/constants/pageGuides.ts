export type PageGuideKey =
  | "datasets"
  | "gallery"
  | "image-detail"
  | "video-detail"
  | "captioning"
  | "quality"
  | "stats"
  | "health"
  | "chat"
  | "export"
  | "training"
  | "bulk-edit"
  | "consolidate"
  | "versions"
  | "comfy"
  | "runs"
  | "compare"
  | "file-browser"
  | "booru"
  | "settings"
  | "logs";

export interface PageGuideLegendItem {
  name: string;
  desc: string;
  swatch?: "default" | "dashed" | "emerald";
}

export interface PageGuideContent {
  pageName: string;
  title: string;
  summary: string;
  points: string[];
  legend?: PageGuideLegendItem[];
  nextStep?: string;
}

export const PAGE_GUIDES: Record<PageGuideKey, PageGuideContent> = {
  datasets: {
    pageName: "Datasets",
    title: "Managing datasets",
    summary: "Each dataset is a self-contained folder of training images, videos, captions, and scores.",
    points: [
      "Click Import folder to pull in existing images, videos, and .txt captions, or New dataset to start empty.",
      "Drag images or videos directly onto any dataset card or row to upload them.",
      "Use New category and drag datasets between sections or onto the Categories rail to organize them.",
      "Hover or focus a dataset to Edit, Duplicate, Import captions, Rescan folder from disk, or Delete.",
    ],
    nextStep: "Typical flow: Import images, run Score images, write captions, then Export.",
  },
  gallery: {
    pageName: "Gallery",
    title: "Browsing and curating images",
    summary: "Inspect, filter, sort, and organize every image and source video in this dataset.",
    points: [
      "Use Filters (pinning favorites to the row), Attributes, or Look for… (vision-model search) to narrow images; click Add images or drag images, videos, or .txt captions onto the grid.",
      "Select images to open the bottom bar for Caption, Check captions, Score, Labels, Attributes, Compare, Ask the analyst, plus More and Customize bar…",
      "When a dataset has videos, use the Videos strip above the grid to preview clips or Extract frames; drag images onto subfolders or a split Analyst pane to organize or discuss them.",
      "Click any image to open its detail view, right-click for Open beside, or browse with arrow keys, Space to select, Shift+Arrows for ranges, and Enter to open (press ? for all shortcuts).",
    ],
    legend: [
      { name: "Subfolders", desc: "Physical folders on disk; images live in the dataset root or a subfolder." },
      { name: "Labels", desc: "Global tags shared across datasets (for example, keep or hero)." },
      { name: "Structured Attributes", desc: "Typed per-dataset axes used for coverage matrices and quota balancing." },
      { name: "Content Groups (CLIP est.)", desc: "Fast unsupervised visual clusters for quick browsing.", swatch: "dashed" },
      { name: "Image Sets", desc: "Saved lists of images from Analyst searches, dedupe, or quota solves.", swatch: "emerald" },
    ],
  },
  "image-detail": {
    pageName: "Image Detail",
    title: "Inspecting and editing an image",
    summary: "Review one image up close, edit its caption and metadata, or run single-image pixel tools.",
    points: [
      "Use the top bar to Crop (with resize or Crop & Upscale), Upscale, apply LUTs, Draw Box or run Detections, Crop to Subject, Remove Watermark, Compare, or Ask the analyst.",
      "Edit captions on the right with live token counts (or drop a .txt file onto the box), check the caption, merge redundant tags, or expand Generate with AI to Generate new or Fix current.",
      "Inspect quality scores, style match and DINOv2 layers, detections, generation info, provenance, Labels, and Attributes (including verifying stale attributes).",
      "Step through the current gallery view with ←/→, Space to select, Backspace to go back, Delete to remove, and single-key label hotkeys from Settings → Labels (press ? for all shortcuts).",
    ],
  },
  "video-detail": {
    pageName: "Video Detail",
    title: "Inspecting and extracting video frames",
    summary: "Preview a source video clip, inspect its metadata, and extract training frames into the gallery.",
    points: [
      "Review dimensions, duration, FPS, codec, and provenance — or rename the file — in Video Info. FFmpeg extraction still works even if your browser cannot play the codec.",
      "Click Extract frames to trim, crop, deinterlace, detect shots, and pull sharp frames into a gallery subfolder.",
      "Under Extracted frames, open all frames (or a subfolder) in the gallery, or click the scissors icon to Re-extract at Full Resolution.",
      "Delete video removes only the source clip and poster; extracted frames stay in your dataset. Use ←/→ to switch videos and Backspace to go back.",
    ],
  },
  captioning: {
    pageName: "Captioning",
    title: "Writing and checking captions",
    summary: "Generate captions in batches with local models, taggers, or local/cloud LLM providers, then check them against the images.",
    points: [
      "Use Write captions to caption uncaptioned images, re-caption existing ones, or chain multiple models in a pipeline — with options for Existing captions ({previous_caption}, presets), Target resolution, and Post-processing.",
      "Switch to Check captions (top right) to ask a vision model with logprobs support whether each caption matches its image, then jump straight to mismatches in the gallery.",
      "Providers need Allow sending images enabled in Settings → LLM Providers to caption or check images. Start with a small gallery selection to tune your prompt first.",
    ],
    nextStep: "Next: review captions in the Gallery or clean up repeated tags in Consolidate Tags.",
  },
  quality: {
    pageName: "Score images",
    title: "Scoring image quality and style",
    summary: "Measure technical sharpness, aesthetic quality, watermarks, NSFW content, near-duplicates, and style match.",
    points: [
      "Technical scoring runs on CPU and flags blur, noise, flat images, and near-duplicates; aesthetic, watermark, NSFW, and style embeddings run on your GPU.",
      "Use Score what's missing to resume unscored images or re-score images marked stale after in-place edits; switch aesthetic models (LAION or SigLIP V2.5) and unify mixed scores under Aesthetic coverage.",
      "Style similarity supports CLIP, DINOv2 (including per-layer scoring), or both against dataset or local reference images once embeddings are computed.",
      "Resolve near-duplicates directly in the Duplicate groups panel below using Keep best, Keep first, or Compare.",
    ],
    nextStep: "Next: open Gallery or Health to filter and review flagged images.",
  },
  stats: {
    pageName: "Stats",
    title: "Dataset statistics",
    summary: "See distributions of aspect ratios, megapixels, file sizes, quality scores, captions, tags, licenses, and detections.",
    points: [
      "Click most histogram bars, Quality flags cards, or Licenses rows to browse the matching images right away.",
      "Click the pencil icon on a histogram to customize its bucket edges, or use the top controls to filter by subfolder, toggle panels in Display settings, and export CSVs.",
      "Use the token chart to spot captions past your model's limit, the tag co-occurrence matrix to find paired concepts, and Detections & Masks to inspect labeled regions.",
    ],
  },
  health: {
    pageName: "Health",
    title: "Dataset health, attributes & content groups",
    summary: "Review deterministic quality findings, manage structured attribute axes and quotas, or group images visually with CLIP.",
    points: [
      "Findings: set a Goal, target resolution, and caption token limit; inspect findings against your last snapshot, dismiss ones you want to keep, or run Re-flag from stored scores… after threshold changes.",
      "Use the Notes rail (This dataset, About me & Docs) to record standing guidance and attach long-form reference docs (or link shared library docs) that the Analyst reads on demand.",
      "Attributes: define typed axes, check the 2D coverage matrix, run calibrated batch tagging, and solve balanced quotas.",
      "Content Groups: explore fast unsupervised CLIP est. clusters in Auto mode, or define your own match/exclude rules and examples in Custom mode.",
    ],
    nextStep: "Need help deciding what to fix first? Click Ask the analyst to talk it through.",
  },
  chat: {
    pageName: "Analyst",
    title: "Dataset analyst chat",
    summary: "Chat with an AI model that reads your health findings, goal, and notes to investigate issues and run dataset workflows.",
    points: [
      "Review suggested notes/goal edits with Accept, run single actions (like Look for or recaption trials) with Confirm, or start multi-step curation plans with Approve & Run (with Pause, calibration, and Visual Audit review checkpoints).",
      "Click What gets sent to inspect or restrict which dataset details, tool results, and images are shared with the model.",
      "Drag images from a split Gallery pane, or click Ask the analyst on a Gallery filter, selection, image detail view, or Health page to bring context straight into chat.",
    ],
  },
  export: {
    pageName: "Export",
    title: "Exporting for training",
    summary: "Package your curated images, captions, and optional loss masks into a ready-to-train folder structure.",
    points: [
      "Choose kohya, ai-toolkit, or plain folder format, pick caption format (.txt, .caption, or JSONL), and optionally resize, convert image formats, strip generation metadata, or export Captions only.",
      "Filter by flags, scores, captions, Labels, Licenses, Style similarity, Subfolders, Dataset attributes, or an Image Set — check Export summary for counts and stale-score or mixed-model warnings.",
      "Every export automatically writes CREDITS.md, licenses.csv, and a .crucible-export.json sidecar, and logs provenance in Recent exports.",
    ],
  },
  training: {
    pageName: "Training",
    title: "Tracking LoRA training runs",
    summary: "Import external LoRA training runs, track live pace and ETA, tag checkpoint verdicts, inspect loss and CLIP/aesthetic trajectories, and check outputs for potential memorization.",
    points: [
      "Click + Import Run to preview and import an AI-Toolkit folder (auto-linking .crucible-export.json receipts and loss_log.db) or any Generic Folder with a step regex and optional CSV loss log.",
      "Track live progress, pace (s/it), elapsed time, and running-only ETA on Cards or Compact table, and turn on opt-in Auto-sync (60s) to pull in new checkpoints and loss logs quietly while a run trains.",
      "Tag checkpoints as Sweet spot, Underfit, Overcooked, or Artifacted in Step progression or the zoom viewer, jump straight to ★ Best: @step, and switch between Loss (±σ bands, Right Y-axis metrics) and CLIP Trajectory (Style Centroid, Max-NN, Mode Collapse, Drift, and Aesthetic) — drag to zoom, Shift/middle-drag to pan, or open the Expand dialog for a larger view.",
      "Run CLIP Check to flag potential memorization against the linked training set (cos > 0.92 — a warning sign to inspect visually), compute CLIP trajectories + CPU LAION aesthetics automatically, and optionally enable Aesthetic V2.5 (GPU) — raw trainer configs stay local in the UI and are never sent to the Analyst.",
    ],
  },
  "bulk-edit": {
    pageName: "Bulk Edit",
    title: "Batch editing and processing",
    summary: "Apply caption edits, upscaling, subject cropping, detections, color LUTs, file renames, thumbnail rebuilds, or bulk deletes across many images.",
    points: [
      "Pick a tab for the operation you want, then narrow the Scope at the top (live affected-image counts update automatically; on Delete, the quality-flag toggle switches to flagged images only).",
      "Edit Captions applies immediately on click, while Upscale, Crop to Subject, and Apply LUT let you choose New file or Replace original.",
      "Detections lets you run models (Florence-2, NudeNet, SAM 2.1, SAM 3) or bulk-delete existing detections by label, model, or score.",
      "Create a snapshot on the Versions page first if you plan to replace files in place or bulk delete.",
    ],
  },
  consolidate: {
    pageName: "Consolidate Tags",
    title: "Merging duplicate and similar tags",
    summary: "Clean up inconsistent wording across comma-separated tag lists and natural-language caption phrases.",
    points: [
      "Optionally limit Scope to a subfolder, then use Quick cleanup to preview and drop exact duplicates or redundant phrases without running an ML model.",
      "Use Find synonyms (Analyze) and tune Similarity threshold to cluster related tags or phrases (such as 'car' and 'automobile').",
      "Sort, filter, and expand clusters to edit Merge to targets or exclude variants before clicking Apply.",
    ],
  },
  versions: {
    pageName: "Versions",
    title: "Snapshots and branches",
    summary: "Save restore points of your dataset's images, captions, labels, scores, detections, attributes, and provenance before big edits.",
    points: [
      "Click + Create Snapshot before bulk edits, or rely on automatic safety snapshots (Pre-restore, Pre-reflag, Analyst action, Analyst plan) when versioning is enabled in Settings.",
      "Use Compare ▾ to see added, removed, or changed images, captions, scores, detections, and attributes between any two snapshots.",
      "Create branches to try separate caption styles or dataset cuts without duplicating files; pin key snapshots, filter by text or date, and use Prune storage to reclaim unreferenced backups.",
    ],
  },
  comfy: {
    pageName: "ComfyUI",
    title: "Generating images with ComfyUI",
    summary: "Load or sync a ComfyUI workflow, queue prompts in batches, and save generated images straight into this dataset.",
    points: [
      "Connect your server in Settings → ComfyUI, then on Workflow & Pins load a .json file, Scan folder…, or Sync from canvas and pin the inputs you want to vary.",
      "On Rows, organize prompts into plans and folders, use Add (hand-typed, Paste prompts…, Import .txt…, Generate prompts…, or bulk Edit prompts…), and drag rows across folders or plans.",
      "Use the Blueprint tab to draft from a description, expand structured combinations, Top up short folders, or rewrite prompts with an LLM; open Library to reuse prompts from Library or Other plans.",
    ],
    nextStep: "Want to automate generate → score → caption → export? Open Runs.",
  },
  runs: {
    pageName: "Runs",
    title: "ComfyUI runs and Analyst plans",
    summary: "Run hands-off ComfyUI generation pipelines and track multi-step Analyst plans across every chat in this dataset.",
    points: [
      "ComfyUI Runs: pick a plan, choose stages (snapshot, blueprint fill/rewrite, generate, VRAM handoff, score, gate, caption, export), and run Dry run to verify prerequisites and estimate image, disk, and call counts.",
      "ComfyUI Runs: enable repeating passes with a quality gate to keep generating until folders hit their target; save/import reusable Recipes or use Raise limits and resume on capped runs.",
      "Analyst Plans: track every multi-step plan across chats in this dataset, Pause or Cancel active runs, and click emitted Image Set chips to open them in Gallery.",
      "Analyst Plans: jump straight into the owning chat with Resume / Review for paused or checkpointed plans, or Open in Chat for active and completed ones.",
    ],
  },
  compare: {
    pageName: "Compare",
    title: "Comparing images side by side",
    summary: "Inspect images together with linked zoom and pan to judge fine detail and pick winners.",
    points: [
      "Switch between Side by side (up to 4 images), A/B (Swipe, Flip — hold Space to toggle — or Difference), and Grid (tick up to 4 images, then click Compare ticked).",
      "Zoom and pan stay linked in Side by side and A/B modes, with Match pixels, Pixelated, Fit, and 100% controls for fine detail.",
      "Use each pane's corner actions in Side by side to open in detail view, reorder, edit Labels, Delete, or click Keep this one to resolve duplicate groups.",
      "Use Export current view (in Side by side) or Export sheet to save the comparison as a single image.",
    ],
  },
  "file-browser": {
    pageName: "File Browser",
    title: "Browsing local folders",
    summary: "Explore folders on this machine, preview images and videos with generation metadata, and import folders into datasets.",
    points: [
      "Right-click any folder (or press Shift+F10) and choose Import into Dataset to copy its images — and optionally videos via Include videos — into an existing dataset.",
      "Toggle Media only to hide non-media files, or use New Folder, Rename (F2), and Delete directly on disk.",
      "Use arrow keys to move and preview media, Enter to open a folder, Backspace to go up, and F2 to rename (press ? for all shortcuts).",
    ],
  },
  booru: {
    pageName: "Booru Browser",
    title: "Looking up booru tags",
    summary: "Search Safebooru and Gelbooru tag names, categories, and post counts while writing or editing captions.",
    points: [
      "Choose Safebooru or Gelbooru, type part of a tag, and press Enter (or click Search) to see canonical spellings, category badges, and post counts.",
      "Click Copy on any row to copy the tag to your clipboard. Add a Gelbooru API key and user ID in Settings → API Keys to raise Gelbooru's rate limit.",
    ],
  },
  settings: {
    pageName: "Settings",
    title: "Application settings",
    summary: "Configure Gallery and Captioning defaults, Labels, UI Behavior, Quality Thresholds, Versioning, LLM Providers, Analyst, ComfyUI, and API Keys.",
    points: [
      "Add local or cloud servers on LLM Providers (alongside Ollama and Local GPU Handoff for VRAM sharing) to power Captioning, Check captions, Analyst, Look for, Attribute Tagger, Visual Audit, and ComfyUI prompts.",
      "Configure Analyst budgets, tool limits, Plan-and-Run Auto Mode, action snapshots, and per-provider privacy defaults on the Analyst tab.",
      "Tune blur, noise, uniformity, duplicate, watermark, NSFW, and detection thresholds on Quality Thresholds — then use Re-flag from stored scores… on Health to apply score-threshold changes without re-scoring.",
      "Manage HuggingFace and Gelbooru credentials on API Keys (overriding .env) and global label hotkeys on Labels.",
    ],
  },
  logs: {
    pageName: "Logs",
    title: "Job history and session errors",
    summary: "Monitor recent background jobs, retry interrupted runs, and inspect browser errors from this session.",
    points: [
      "History lists the last 200 background jobs with status, duration, item counts, errors, and partial-failure or budget-stop notices; filter by label, type, or dataset ID.",
      "Click Retry on failed or cancelled retryable jobs — retried scoring jobs resume only unscored or stale images.",
      "Errors captures client-side JavaScript errors from the current browser session with expandable Stack trace details, Copy Errors, and Clear.",
    ],
  },
};
