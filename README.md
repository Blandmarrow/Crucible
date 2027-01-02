<p align="center">
  <img src="docs/images/crucible-mark.svg" alt="" width="72" />
</p>

# Crucible

Crucible is a local dataset engineering platform for AI image training. Instead of juggling folders, captioning scripts, scoring tools, duplicate finders, and export scripts, it brings the entire dataset workflow into one application.

**Import or Generate → Organize → Score & Curate → Caption → Refine → Version → Export → Train & Iterate**

![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-blue)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)
![Node](https://img.shields.io/badge/node-20.19%2B%20or%2022.12%2B-green)

![Crucible main interface](docs/images/CrucibleMainImage.PNG)

---

## Workflow

Every step from raw images to a training-ready export, in order:

1. **Import or Generate** — Import images from local folders (with subfolder preservation, a native "Browse…" picker, and `.txt` caption sidecars) or from the built-in File Browser, capturing source and license provenance as you go ([details](docs/datasets.md#getting-images-in), [provenance](docs/provenance.md)). You can also generate images against your own ComfyUI workflow ([details](docs/comfyui.md)) or foldered [ComfyUI Blueprints](docs/comfy-structured.md), or extract frames from video sources shot by shot ([details](docs/video.md)).
2. **Organize** — Group datasets into named categories, drag cards between sections or sidebar categories, and switch between card grid and compact rows ([details](docs/datasets.md)). File images into logical subfolders ([details](docs/subfolders.md)), tag them across folders with a shared label vocabulary ([details](docs/labels.md)), and define structured per-dataset [attributes](docs/attributes.md) (such as subject type or camera angle).
3. **Score & Curate** — Score every image for aesthetic quality, technical sharpness, watermarks, NSFW content, duplicates, and style similarity, then filter by flags, score ranges, attributes, and detected objects ([details](docs/scoring.md)) or inspect candidates side by side in [Compare](docs/compare.md). Find images by describing what they show ([Look for](docs/look-for.md)), group them by visual content ([Content groups](docs/content-groups.md)), run calibrated vision batch tagging and the 2D coverage / [Quota Solver](docs/attributes.md), and work through automated Health checks with [Analyst Chat](docs/analyst-chat.md) or multi-step [Plan-and-Run Auto Mode](docs/analyst-plan-and-run.md) ([Health & Notes](docs/analyst.md)).
4. **Caption** — Batch-caption images with local ML models (Florence-2, PaliGemma-2, JoyCaption, WD14, Ollama) or any OpenAI-compatible API ([details](docs/captioning.md), [choosing a model](docs/caption-models.md)). Then verify each caption against its image with a vision model in **Check captions** ([details](docs/caption-check.md)).
5. **Refine** — Consolidate duplicate and synonymous tags, batch-edit captions, crop, resize, upscale, apply LUT color grades, detect and segment objects, remove watermarks, and reorder images manually ([details](docs/editing.md)).
6. **Version** — Capture named snapshots and branches, compare changes between them, and restore any prior dataset state ([details](docs/versioning.md)).
7. **Export** — Output to Kohya, AI Toolkit, or a plain folder — ready to train Stable Diffusion, SDXL, Flux, and more — with per-export filtering (including attributes and fixed image / quota sets), resizing, loss masks, `.crucible-export.json` export history, and `CREDITS.md` / `licenses.csv` attribution manifests ([details](docs/export.md)).
8. **Train & Iterate** — Import external LoRA runs (AI-Toolkit, Generic Folder—including Kohya, SimpleTuner, and OneTrainer—or Notes-Only), auto-link `.crucible-export.json` export receipts, sync live runs, compare `Run A vs Run B` loss curves, CLIP/aesthetic trajectories, and checkpoint samples, check for potential CLIP memorization against your training corpus, and review iterations with Analyst Chat ([details](docs/training.md)).

Want to automate the loop end to end? [Automated Runs](docs/runs.md) chain fill, generation, scoring, captioning, and export into repeating pipelines with reusable recipes.

---

## Features

Every feature has its own page. The [feature index](docs/features.md) lists them in workflow order and by sidebar page, and the [Docs](#docs) table below links each one.

---

## Prerequisites

- **GPU (recommended for AI features):** NVIDIA (CUDA 12.6+), AMD ROCm 6.3+ (Linux only), or Apple Silicon. Most models need ~6 GB VRAM; JoyCaption needs ~17 GB. Technical scoring and duplicate detection run on CPU.
- **Git installs only:** Python 3.12+ and Node.js 20.19+ or 22.12+ (Node 21.x and older 20.x/22.x releases are not supported). You do not need these for the Windows Portable Zip, and `setup` can install them for you if missing.

Nothing else is required up front. Two optional features connect to external apps if you use them: the ComfyUI generation page needs a running ComfyUI server ([details](docs/comfyui.md)), and Analyst Chat, Plan-and-Run, Check captions, Look for, Attribute batch tagging, Visual audits, and ComfyUI prompt generation need an LLM provider such as LM Studio, Strata, Ollama, or a hosted API ([details](docs/llm-providers.md)). If you run a local LLM server alongside ComfyUI or Crucible's local ML models on one GPU, enable **Local GPU Handoff** in Settings → [LLM Providers](docs/llm-providers.md#local-gpu-handoff).

---

## Installation

### Option 1: Windows Portable Zip (recommended on Windows)

No Git, Python, or Node.js required.

1. Download **`Crucible-vX.Y.Z-windows-portable.zip`** from the [Releases](https://github.com/Blandmarrow/Crucible/releases/latest) page.
2. Extract the folder anywhere on your PC (for example, `C:\Crucible`).
3. Double-click **`Crucible.bat`** to open the Crucible Launcher.
4. Choose the components you want (leave **PyTorch GPU support** checked if you have an NVIDIA GPU) and click **Install selected**. Nothing downloads until you confirm.
5. Once setup finishes, click **Start Crucible**.

To update later, open `Crucible.bat` and click **Update** — your datasets, settings, and downloaded models stay intact. If you move the Crucible folder somewhere else later, just open `Crucible.bat` from the new location: Crucible repairs its Python environment in place (without re-downloading PyTorch) and automatically updates dataset paths on the next start.

### Option 2: Git install (Windows, Linux, macOS)

```bash
git clone https://github.com/Blandmarrow/Crucible
cd Crucible
```

**Windows** — double-click **`Crucible.bat`** to use the launcher window, or run in PowerShell:

```powershell
.\manage.ps1 setup
```

**Linux / macOS**:

```bash
chmod +x manage.sh && ./manage.sh setup
```

Setup detects your GPU and asks before downloading PyTorch (~2.5 GB).

> **NVIDIA GPUs — keep GPU PyTorch enabled.** Setup installs GPU support into Crucible's own environment; already having CUDA on your PC does not replace it. Declining leaves AI features running on CPU (you can re-run Setup anytime to enable it).

### Optional extras

These apply to both portable and Git installs:

- **SAM 2 (object masking)** — offered during Setup (~50 MB). Only needed for Grounded SAM 2.1 masks and Crop to Subject; everything else works without it.
- **SAM 3 (text-prompt masking)** — offered during Setup (~50–65 MB). Also needs its model file downloaded manually: get `sam3.safetensors` (~3.4 GB) from [1038lab/sam3](https://huggingface.co/1038lab/sam3) and place it in `models/sam3/` (only `.safetensors` files are supported).
- **ComfyUI bridge** — if you use the ComfyUI generation page, the **CrucibleBridge** extension lets *Sync from canvas* pull the workflow you currently have open instead of the last one you queued. Copy its folder into ComfyUI's `custom_nodes/` — see [extras/ComfyUI-CrucibleBridge/README.md](extras/ComfyUI-CrucibleBridge/README.md).
- **API keys** — only needed for PaliGemma-2 or Gelbooru (Safebooru works without a key). Set them in **Settings → API Keys** inside the app with no restart, or copy `.env.example` to `.env`:

  ```env
  HF_TOKEN=hf_...           # PaliGemma-2 (accept license at huggingface.co first)
  GELBOORU_API_KEY=...      # Optional — Safebooru works without a key
  GELBOORU_USER_ID=...
  ```

  Keys saved in Settings take precedence over `.env`; clearing them falls back to `.env`. See [docs/settings.md](docs/settings.md).

<details>
<summary><strong>Manual installation (advanced — without the setup script)</strong></summary>

**1. Create the Python virtual environment**

```powershell
# Windows
python -m venv venv
```
```bash
# Linux / macOS
python3 -m venv venv
```

> **Tip**: Add `--system-site-packages` if you already have a GPU-capable PyTorch installed in your system Python and want to reuse it instead of downloading it again.

**2. Activate the virtual environment**

```powershell
# Windows
venv\Scripts\Activate.ps1
```
```bash
# Linux / macOS
source venv/bin/activate
```

Keep the venv active for all remaining steps.

**3. Install PyTorch**

This must happen *before* `requirements.txt` so that packages like `open_clip_torch` link against the GPU build. Replace `<INDEX_URL>` with the URL matching your hardware from the tables below:

```bash
pip install "torch>=2.7,<2.16" torchvision --index-url <INDEX_URL>
```

> PyTorch is capped below `2.16` because PyTorch 2.16 removes `torch.jit.load`/`torch.jit.script`, which LaMa and SAM 2 require. If a CPU-only PyTorch is **already** installed in the venv, that command does nothing — the existing build already satisfies `torch>=2.7,<2.16`, so pip skips it and reports success. Uninstall first with `pip uninstall -y torch torchvision`, then run the command above. Verify with `python -c "import torch; print(torch.cuda.is_available())"`.

**NVIDIA GPU** — check your CUDA version with `nvidia-smi`. CUDA 12.6 or newer is required:

| CUDA version | `<INDEX_URL>` |
|---|---|
| ≥ 12.8 | `https://download.pytorch.org/whl/cu128` |
| 12.6 | `https://download.pytorch.org/whl/cu126` |

> If your driver reports CUDA 12.4 or older, update your NVIDIA driver to version 560.94 or newer before proceeding.

**AMD GPU / ROCm** (Linux only) — ROCm 6.3 or newer is required:

| ROCm version | `<INDEX_URL>` |
|---|---|
| ≥ 6.3 | `https://download.pytorch.org/whl/rocm6.3` |

**Apple Silicon** — no special wheel needed; standard PyTorch already includes MPS support. Skip this step.

**CPU only** — skip this step; PyTorch will be installed as a CPU-only build in step 4.

**4. Install Python dependencies**

```powershell
# Windows
pip install -r backend\requirements.txt
```
```bash
# Linux / macOS
pip install -r backend/requirements.txt
```

**4.5. Install SAM2 (optional — segmentation features)**

```bash
pip install "git+https://github.com/facebookresearch/sam2.git" pycocotools
```

On Windows without Visual Studio C++ build tools / `nvcc`, set `$env:SAM2_BUILD_CUDA = "0"` before running `pip install` to skip compiling SAM 2's optional CUDA C++ extension (`manage.ps1` does this automatically). Skipping this step disables Grounded SAM 2.1 segmentation only; everything else still works.

**4.6. Install SAM3 (optional — SAM 3 text-prompt segmentation)**

```bash
pip install "git+https://github.com/facebookresearch/sam3.git" --no-deps
pip install iopath ftfy pycocotools "setuptools<81"
pip install triton-windows   # Windows only
```

(`--no-deps` avoids `sam3`'s pins on `numpy<2` and `ftfy==6.1.1`, which conflict with `requirements.txt`; the second command installs its actual runtime dependencies.)

SAM 3 requires `triton`. PyTorch's Linux wheels already include it, but its **Windows** wheels do not — hence the third command. Without it, SAM 3 fails to load with `ModuleNotFoundError: No module named 'triton'`.

Then download the checkpoint `sam3.safetensors` (~3.4 GB) from [1038lab/sam3](https://huggingface.co/1038lab/sam3) into `models/sam3/`. Skipping this disables SAM 3 segmentation only.

**5. Build the frontend**

```bash
cd frontend
npm install
npm run build
```

Database migrations run automatically the first time you start the app with `.\manage.ps1 start` / `./manage.sh start`.

</details>

---

## Usage

**Windows** — double-click **`Crucible.bat`** to start, stop, restart, or update Crucible from the launcher window (you can also change the port or enable LAN access there). If you prefer PowerShell, use `manage.ps1` (or pass commands directly to `Crucible.bat`, like `Crucible.bat start`):

| Command | Effect |
|---|---|
| `.\manage.ps1 start` | Start Crucible on `:8000` (change with `CRUCIBLE_PORT`) |
| `.\manage.ps1 update` | Update to the latest version |
| `.\manage.ps1 dev` | Developer mode: backend hot-reload + Vite on `:5173` (Git installs only) |

**Linux / macOS** — same commands via `./manage.sh start`, `./manage.sh dev`, and `./manage.sh update`.

`start` opens your browser on http://localhost:8000 right away and shows a loading screen until the server is ready, then loads the app automatically. Set `CRUCIBLE_NO_BROWSER=1` to launch without opening a browser ([details](docs/server.md#starting-up)). To use other ports — for example, to run two installs on one machine — see [Changing the ports](docs/server.md#changing-the-ports).

On first launch, the **Datasets** page displays a **Getting started** checklist that guides you through adding images, scoring quality, writing captions, and exporting. Every main feature page also includes a **`? Guide`** button in its header and inline **`?`** help tips next to technical controls ([details](docs/workspace.md#in-app-help-and-guides)).

> **If `update` stops at "git pull failed"** with *"Your local changes to the following files would be overwritten by merge"*, you have edited a tracked file. Run `git stash` (to keep your changes) or `git checkout -- <file>` (to discard them), then re-run `update`. `frontend/package-lock.json` is handled automatically — `update` discards npm's rewrites of it, since it is regenerated from the repo copy anyway.

To shut down, click the power icon in the top-right corner of the app, or press `Ctrl+C` in the terminal. The circular-arrow button beside it restarts the server in place without needing the terminal ([details](docs/server.md#restarting--shutting-down)).

### Access from other devices (LAN)

By default, Crucible listens on your computer only (`127.0.0.1`). To open it from a phone, tablet, or another computer on your network, opt in:

| | Windows | Linux / macOS |
|---|---|---|
| One run | `.\manage.ps1 start -Lan` | `./manage.sh start --lan` |
| Every run | `CRUCIBLE_HOST=0.0.0.0` in `.env` | same |

`dev` accepts the same flag. The launcher prints the address to open on the other device (for example, `http://192.168.1.20:8000`). On Windows, allow Python through the firewall on *private* networks when prompted.

> **Crucible has no login.** With LAN access enabled, anyone who can reach that address can browse, edit, and delete your datasets, and shut the server down. Only turn it on at home or on another network you trust — never on public Wi-Fi.

Browsing by IP address or by your computer's own hostname (`mypc`, `mypc.local`) works as-is. Any other hostname — such as a DNS entry or reverse proxy — must be listed in `.env` as `CRUCIBLE_ALLOWED_HOSTS=crucible.home.lan` (comma-separated). Requests naming an unknown host are refused to block DNS rebinding attacks.

---

## Tech Stack

**Backend:** Python · FastAPI · SQLAlchemy (async) · SQLite · Alembic · Pillow · OpenCV · PyTorch · Transformers · OpenCLIP · sentence-transformers · spandrel

**Frontend:** React 19 · TypeScript · Vite · TanStack Query · Zustand · Tailwind CSS

**Data:** synonym suggestions use [Open English WordNet](https://en-word.net/) (CC BY 4.0), derived from Princeton WordNet, downloaded when you turn the feature on. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

---

## Docs

Start at the [feature index](docs/features.md), or jump straight to a topic:

### Datasets, browsing & organizing

| Topic | |
|---|---|
| Datasets | [docs/datasets.md](docs/datasets.md) |
| Gallery | [docs/gallery.md](docs/gallery.md) |
| Image Detail | [docs/image-detail.md](docs/image-detail.md) |
| Compare | [docs/compare.md](docs/compare.md) |
| Subfolders | [docs/subfolders.md](docs/subfolders.md) |
| Labels | [docs/labels.md](docs/labels.md) |
| File Browser | [docs/file-browser.md](docs/file-browser.md) |

### Video & ComfyUI automation

| Topic | |
|---|---|
| Videos | [docs/video.md](docs/video.md) |
| Frame Extraction | [docs/video-extraction.md](docs/video-extraction.md) |
| Re-extracting Frames | [docs/video-reextract.md](docs/video-reextract.md) |
| ComfyUI Generation | [docs/comfyui.md](docs/comfyui.md) |
| ComfyUI Queue | [docs/comfy-queue.md](docs/comfy-queue.md) |
| ComfyUI Blueprints | [docs/comfy-structured.md](docs/comfy-structured.md) |
| Automated Runs | [docs/runs.md](docs/runs.md) |
| Setting up a run | [docs/run-setup.md](docs/run-setup.md) |
| Repeating a run | [docs/repeating-runs.md](docs/repeating-runs.md) |

### Scoring, attributes & AI Analyst

| Topic | |
|---|---|
| Quality Scoring | [docs/scoring.md](docs/scoring.md) |
| Reading Your Scores — flags, stale scores, the aesthetic model | [docs/reading-scores.md](docs/reading-scores.md) |
| Style Similarity | [docs/style-similarity.md](docs/style-similarity.md) |
| Duplicate Resolution | [docs/duplicates.md](docs/duplicates.md) |
| Stats Dashboard | [docs/statistics.md](docs/statistics.md) |
| Dataset Analyst: Health, Notes & Reference Docs | [docs/analyst.md](docs/analyst.md) |
| Dataset Attributes and Quota Solver | [docs/attributes.md](docs/attributes.md) |
| Look for: find images by what they show | [docs/look-for.md](docs/look-for.md) |
| Content groups: what a dataset is made of | [docs/content-groups.md](docs/content-groups.md) |
| Analyst Chat | [docs/analyst-chat.md](docs/analyst-chat.md) |
| What the Analyst Sees — what is sent, context limits, and budgets | [docs/analyst-context.md](docs/analyst-context.md) |
| Analyst Tools — read-only lookups, privacy rules, and reply links | [docs/analyst-tools.md](docs/analyst-tools.md) |
| Analyst Suggestions — notes, settings, and action confirmation cards | [docs/analyst-suggestions.md](docs/analyst-suggestions.md) |
| Analyst Actions — standalone batch actions proposed in chat | [docs/analyst-actions.md](docs/analyst-actions.md) |
| Plan-and-Run Auto Mode — multi-step curation plans and fixed image sets | [docs/analyst-plan-and-run.md](docs/analyst-plan-and-run.md) |

### Captioning, detection & editing

| Topic | |
|---|---|
| AI Captioning | [docs/captioning.md](docs/captioning.md) |
| Caption Models — which to pick, and when images come back uncaptioned | [docs/caption-models.md](docs/caption-models.md) |
| Checking Captions Against Images | [docs/caption-check.md](docs/caption-check.md) |
| Object Detection | [docs/detection.md](docs/detection.md) |
| Batch Editing & Image Processing | [docs/editing.md](docs/editing.md) |
| Tag Consolidation | [docs/tag-consolidation.md](docs/tag-consolidation.md) |

### Versioning, provenance, export & app setup

| Topic | |
|---|---|
| Dataset Versioning | [docs/versioning.md](docs/versioning.md) |
| Source & License Provenance | [docs/provenance.md](docs/provenance.md) |
| Licenses and Credits | [docs/licenses.md](docs/licenses.md) |
| Export | [docs/export.md](docs/export.md) |
| Training — LoRA runs, importing, progress/ETA, and Sync | [docs/training.md](docs/training.md) |
| Training Inspection & Analysis — A → B diffs, loss curves, and CLIP & aesthetic trajectories | [docs/training-inspection.md](docs/training-inspection.md) |
| Training Samples, CLIP Check & Analyst — sample comparison, verdicts, potential CLIP memorization checks, and Analyst | [docs/training-samples-clip.md](docs/training-samples-clip.md) |
| Settings | [docs/settings.md](docs/settings.md) |
| LLM Providers and Analyst Settings | [docs/llm-providers.md](docs/llm-providers.md) |
| Workspace — guides, dialogs, jobs, hardware meters, split view, logs, booru lookup | [docs/workspace.md](docs/workspace.md) |
| Keyboard Shortcuts — navigation chords, gallery & file browser keys, split panes | [docs/keyboard-shortcuts.md](docs/keyboard-shortcuts.md) |
| Server — starting, restarting, shutting down, database backups | [docs/server.md](docs/server.md) |
