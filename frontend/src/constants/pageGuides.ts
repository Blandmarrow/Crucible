export type PageGuideKey =
  | "datasets"
  | "gallery"
  | "captioning"
  | "quality"
  | "stats"
  | "health"
  | "chat"
  | "export"
  | "bulk-edit"
  | "consolidate"
  | "versions"
  | "comfy"
  | "runs"
  | "compare"
  | "file-browser"
  | "booru"
  | "settings";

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
    summary: "Each dataset is a self-contained folder of training images, captions, and scores.",
    points: [
      "Click Import folder to pull in existing images and .txt captions, or New dataset to start empty.",
      "Drag image files directly onto any dataset card to upload them.",
      "Group datasets into categories and drag cards between sections to reorganize.",
    ],
    nextStep: "Typical flow: Import images, run Score images, write captions, then Export.",
  },
  gallery: {
    pageName: "Gallery",
    title: "Browsing and curating images",
    summary: "Inspect, filter, sort, and organize every image in this dataset.",
    points: [
      "Use the filter bar to narrow by caption status, quality flags, scores, labels, attributes, or content groups.",
      "Select images to open the bottom action bar for batch captioning, scoring, labeling, cropping, or moving.",
      "Click any image to open its detail view, right-click for Open beside, or browse with arrow keys, Space to select, Shift+Arrows for ranges, and Enter to open (press ? for all shortcuts).",
    ],
    legend: [
      { name: "Subfolders", desc: "Physical folders on disk; every image lives in one." },
      { name: "Labels", desc: "Global tags shared across datasets (for example, keep or hero)." },
      { name: "Structured Attributes", desc: "Typed per-dataset axes used for coverage matrices and quota balancing." },
      { name: "Content Groups (CLIP est.)", desc: "Fast unsupervised visual clusters for quick browsing.", swatch: "dashed" },
      { name: "Image Sets", desc: "Saved lists of images from Analyst searches, dedupe, or quota solves.", swatch: "emerald" },
    ],
  },
  captioning: {
    pageName: "Captioning",
    title: "Writing and checking captions",
    summary: "Generate captions in batches with local vision models or an external API, then check them against the images.",
    points: [
      "Use Write mode to caption uncaptioned images, re-caption existing ones, or chain multiple models in a pipeline.",
      "Switch to Check captions (top right) to ask a vision model whether each caption matches its image.",
      "Start with a small selection from the gallery to tune your prompt before running the whole dataset.",
    ],
    nextStep: "Next: review captions in the Gallery or clean up repeated tags in Consolidate Tags.",
  },
  quality: {
    pageName: "Score Images",
    title: "Scoring image quality and style",
    summary: "Measure technical sharpness, aesthetic quality, watermarks, NSFW content, duplicates, and style match.",
    points: [
      "Technical scoring runs on CPU and flags blur, noise, flat images, and near-duplicates.",
      "Aesthetic, watermark, NSFW, and style embeddings run on your GPU.",
      "Style similarity compares every image against reference images you pick so you can spot off-style outliers.",
    ],
    nextStep: "Next: open Gallery or Health to filter and remove flagged images.",
  },
  stats: {
    pageName: "Stats",
    title: "Dataset statistics",
    summary: "See the distribution of resolutions, aspect ratios, quality scores, captions, tags, and licenses.",
    points: [
      "Click any histogram bar or tag row to browse the matching images right away.",
      "Use the token chart to spot captions longer than your model's token limit.",
      "Check the tag co-occurrence matrix to find concepts that always appear together.",
    ],
  },
  health: {
    pageName: "Health",
    title: "Dataset health, attributes & content groups",
    summary: "Inspect deterministic quality findings, manage structured attribute axes and quotas, or explore unsupervised CLIP content groups.",
    points: [
      "Findings: set a Goal, target resolution, and caption token limit; click any finding to inspect, open in Gallery, or fix.",
      "Attributes: define typed axes, check the 2D coverage matrix, run calibrated batch tagging, and solve balanced quotas.",
      "Content Groups: explore fast unsupervised CLIP est. visual clusters in Auto or Custom mode.",
    ],
    nextStep: "Need help deciding what to fix first? Click Ask the analyst to talk it through.",
  },
  chat: {
    pageName: "Analyst",
    title: "Dataset analyst chat",
    summary: "Chat with an AI model that can read your health findings, goal, and notes to help plan dataset work.",
    points: [
      "The analyst only suggests changes. Every action runs only after you click Confirm.",
      "Click What gets sent to inspect or restrict which dataset details and images are shared.",
      "Drag images or click a finding's chat button to discuss specific problems directly.",
    ],
  },
  export: {
    pageName: "Export",
    title: "Exporting for training",
    summary: "Package your curated images and captions into a ready-to-train folder structure.",
    points: [
      "Choose Kohya, AI Toolkit, or Plain folder format to match your trainer.",
      "Filter out flagged, low-scoring, or uncaptioned images without deleting them from your dataset.",
      "Optionally resize images, include loss masks from detections, and generate CREDITS.md / licenses.csv.",
    ],
  },
  "bulk-edit": {
    pageName: "Bulk Edit",
    title: "Batch editing and processing",
    summary: "Apply caption edits, file renames, resizing, cropping, upscaling, color LUTs, or detection jobs across many images.",
    points: [
      "Pick a tab for the operation you want, then narrow the target scope at the top.",
      "Preview caption find-and-replace or file renames before applying them.",
      "Create a snapshot on the Versions page first if you plan to overwrite pixels in place.",
    ],
  },
  consolidate: {
    pageName: "Consolidate Tags",
    title: "Merging duplicate and similar tags",
    summary: "Clean up inconsistent wording across comma-separated tag captions.",
    points: [
      "Quick cleanup drops redundant tags within captions and removes exact duplicates without running an ML model.",
      "Find synonyms groups similar tags or phrases (such as 'car' and 'automobile') so you can merge them into one term.",
      "Review and edit every proposed merge before clicking Apply.",
    ],
  },
  versions: {
    pageName: "Versions",
    title: "Snapshots and branches",
    summary: "Save restore points of your dataset's images, captions, labels, and scores before big edits.",
    points: [
      "Create a manual snapshot before bulk captioning, cropping, or deleting images.",
      "Use Compare to see which images, captions, or scores changed between any two snapshots.",
      "Create branches to try separate caption styles or dataset cuts without duplicating files.",
    ],
  },
  comfy: {
    pageName: "ComfyUI",
    title: "Generating images with ComfyUI",
    summary: "Load a ComfyUI workflow, queue prompts in batches, and save results straight into this dataset.",
    points: [
      "Connect your ComfyUI server in Settings, then load or sync a workflow and pin the fields you want to vary.",
      "Add prompt rows by hand, generate them with an LLM, or use Blueprints to expand structured combinations.",
      "Use the prompt library panel to reuse prompts across plans and datasets.",
    ],
    nextStep: "Want to automate generate → score → caption → export? Open Runs.",
  },
  runs: {
    pageName: "Runs",
    title: "ComfyUI runs and Analyst plans",
    summary: "Run hands-off ComfyUI generation pipelines and track multi-step Analyst plans across every chat in this dataset.",
    points: [
      "ComfyUI Runs: pick a plan, choose post-generation stages (score, gate, caption, export), and use Dry run to check models, connection, and budgets before starting.",
      "ComfyUI Runs: enable repeating passes with a quality gate to keep generating until each blueprint folder hits its target.",
      "Analyst Plans: view every multi-step Analyst plan across all chats in this dataset, including status, step progress, and emitted image sets.",
      "Analyst Plans: jump straight into the owning chat with Resume / Review for paused or calibration plans, or Open in Chat for active and completed ones.",
    ],
  },
  compare: {
    pageName: "Compare",
    title: "Comparing images side by side",
    summary: "Inspect images together with linked zoom and pan to judge fine detail.",
    points: [
      "Switch between Side by side (up to 4 images), Grid (all images), and A/B Overlay (Swipe, Flip, or Difference).",
      "Zoom and pan stay linked across images in Side by side and A/B modes so you can inspect the same region.",
      "Use Export current view or Export sheet to save the comparison as a single image.",
    ],
  },
  "file-browser": {
    pageName: "File Browser",
    title: "Browsing local folders",
    summary: "Explore folders on this machine, preview images and videos, and import them into a dataset.",
    points: [
      "Select files or folders and click Import to copy them into a new or existing dataset.",
      "You can also rename, move, create folders, or delete files directly on disk.",
      "Use arrow keys to move and preview media, Enter to open a folder, Backspace to go up, and F2 to rename (press ? for all shortcuts).",
    ],
  },
  booru: {
    pageName: "Booru Browser",
    title: "Looking up booru tags",
    summary: "Search standard anime and illustration tag names and post counts while writing or editing captions.",
    points: [
      "Type part of a tag to see canonical spellings and how often each tag is used.",
      "Click a tag to copy it to your clipboard. Add a Gelbooru API key in Settings for Gelbooru results.",
    ],
  },
  settings: {
    pageName: "Settings",
    title: "Application settings",
    summary: "Configure appearance, default workflows, quality thresholds, LLM providers, labels, and ComfyUI.",
    points: [
      "Add local or cloud LLM servers on the LLM Providers tab to power Captioning, Analyst, and Look for.",
      "Adjust Quality Thresholds to tune what gets flagged as blurry, noisy, duplicate, or watermarked.",
      "Changes to quality thresholds apply on the next scoring run.",
    ],
  },
};
