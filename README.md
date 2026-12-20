<p align="center">
  <img src="docs/images/crucible-mark.svg" alt="" width="72" />
</p>

# Crucible

Crucible is a local dataset engineering platform for AI image training. Instead of juggling folders, captioning scripts, scoring tools, duplicate finders, and export scripts, it brings the entire dataset workflow into one application.

**Import or Generate → Organize → Score & Curate → Caption → Refine → Version → Export**

![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-blue)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)
![Node](https://img.shields.io/badge/node-20.19%2B%20or%2022.12%2B-green)

![Crucible main interface](docs/images/CrucibleMainImage.PNG)

▶ [Watch the showcase on YouTube](https://www.youtube.com/watch?v=Ig4j5ijovCI)

---

## Workflow

Every step from raw images to a training-ready export, in order:

1. **Import or Generate** — Import images from local folders (with subfolder preservation, a native "Browse…" picker, and `.txt` caption sidecars) or from the built-in File Browser, capturing source and license provenance as you go ([details](docs/datasets.md#getting-images-in), [provenance](docs/provenance.md)). You can also generate images by queuing prompts against your own ComfyUI workflow ([details](docs/comfyui.md)) or extract frames from video sources shot by shot ([details](docs/video.md)).
2. **Organize** — Group datasets into named categories, drag cards between sections or sidebar categories, and switch between card grid and compact rows ([details](docs/datasets.md)). File images into logical subfolders ([details](docs/subfolders.md)) and tag them across folders with a shared label vocabulary ([details](docs/labels.md)).
3. **Score & Curate** — Score every image for aesthetic quality, technical sharpness, watermarks, NSFW content, duplicates, and style similarity, then filter by flags, score ranges, and detected objects ([details](docs/scoring.md)). Find images by describing what they show ([details](docs/look-for.md)), group them by visual content ([details](docs/content-groups.md)), and review automated Health checks with an AI analyst ([details](docs/analyst.md)).
4. **Caption** — Batch-caption images with local ML models (Florence-2, PaliGemma-2, JoyCaption, WD14, Ollama) or any OpenAI-compatible API ([details](docs/captioning.md), [choosing a model](docs/caption-models.md)). Then verify each caption against its image with a vision model in **Check captions** ([details](docs/analyst.md#checking-captions-against-images)).
5. **Refine** — Consolidate duplicate and synonymous tags, batch-edit captions, crop, resize, upscale, apply LUT color grades, detect and segment objects, remove watermarks, and reorder images manually ([details](docs/editing.md)).
6. **Version** — Capture named snapshots and branches, compare changes between them, and restore any prior dataset state ([details](docs/versioning.md)).
7. **Export** — Output to Kohya, AI Toolkit, or a plain folder — ready to train Stable Diffusion, SDXL, Flux, and more — with per-export filtering, resizing, loss masks, and `CREDITS.md` / `licenses.csv` attribution manifests ([details](docs/export.md)).

---

## Features

Every feature has its own page. The [feature index](docs/features.md) lists them in workflow order and by sidebar page, and the [Docs](#docs) table below links each one.

---

## Prerequisites

| Requirement | Version / Notes |
|---|---|
| Python | 3.12+ |
| Node.js | 20.19+ or 22.12+ (the build tooling refuses 21.x and older 20.x/22.x releases) |
| GPU (ML features) | NVIDIA CUDA 12.6+ · AMD ROCm 6.3+ (Linux only) · Apple Silicon |

Python and Node.js are installed by `setup` if missing — you are prompted before each download. GPU inference requires ~6 GB VRAM for most models; JoyCaption requires ~17 GB. The technical scorer and duplicate detector run on CPU only.

Nothing else needs to be installed up front. Two kinds of features connect to an external program, and only if you use them: the ComfyUI generation page needs a running ComfyUI server (local or remote) reachable from your Crucible machine ([details](docs/comfyui.md)), and Analyst chat, Check captions, and Look for need an LLM provider such as LM Studio or a hosted API ([details](docs/llm-providers.md)).

---

## Installation

### Option 1: Windows Portable Zip (easiest — no Git, Python, or Node.js required)

1. Download **`Crucible-vX.Y.Z-windows-portable.zip`** from the [Releases](https://github.com/Blandmarrow/Crucible/releases/latest) page.
2. Extract the folder anywhere on your PC (for example, `C:\Crucible`).
3. Double-click **`Crucible.bat`**. The Crucible Launcher window opens.
4. Review the checkboxes (Crucible core packages, GPU PyTorch, optional SAM 2 and SAM 3) and click **Install selected**. Nothing downloads until you agree.
5. Once setup finishes, click **Start Crucible**.

The portable folder bundles standalone Python 3.12 and the pre-built UI. To update later, open `Crucible.bat` and click **Update** — it checks GitHub Releases, verifies the download's SHA-256 checksum, and updates app files while leaving your datasets, database, `.env`, models, and `venv` untouched. If you move the folder to a new path after Setup, Python's `venv/pyvenv.cfg` keeps the old absolute path and stops working; `manage.ps1` detects this automatically and asks you to run Setup again.

### Option 2: Git install (Windows, Linux, macOS)

```bash
git clone https://github.com/Blandmarrow/Crucible
```

**Windows** — double-click **`Crucible.bat`** to use the graphical launcher (Setup, Start, Update, LAN toggle, Port, and live activity log), or run in PowerShell:

```powershell
.\manage.ps1 setup
```

*(Passing arguments like `Crucible.bat start` or `Crucible.bat --cli` runs `manage.ps1` directly in the console.)*

**Linux / macOS**:

```bash
chmod +x manage.sh && ./manage.sh setup
```

Setup auto-detects your GPU and prompts before downloading the matching PyTorch wheel (~2.5 GB) — no manual pre-install needed.

> **Answer Y to the GPU PyTorch prompt.** It installs the CUDA-enabled PyTorch build *into the venv*; it is not the system CUDA toolkit, and having CUDA already installed on your machine does not replace it. Declining leaves every ML feature running on CPU. To check afterward:
>
> ```bash
> python -c "import torch; print(torch.__version__, torch.cuda.is_available())"
> ```
>
> A `+cpu` version or `False` means you are on CPU — re-run setup or update and answer Y.

During setup you are also prompted to install **SAM2** (Segment Anything Model 2, ~50 MB from GitHub) — required only for Grounded SAM 2.1 segmentation; all other features work without it.

You are likewise prompted to install **SAM3** (Segment Anything Model 3, ~50 MB from GitHub) — required only for SAM 3 text-prompt segmentation. SAM 3 also needs its checkpoint downloaded manually: get `sam3.safetensors` (~3.4 GB) from [1038lab/sam3](https://huggingface.co/1038lab/sam3) and place it in `models/sam3/`. Only safetensors checkpoints are supported.

**Optional: ComfyUI bridge** — if you use the ComfyUI generation page, the **CrucibleBridge** extension lets *Sync from canvas* pull the workflow you currently have open instead of the last one you queued. It is a simple copy-a-folder install into ComfyUI's `custom_nodes/` and is completely optional — see [extras/ComfyUI-CrucibleBridge/README.md](extras/ComfyUI-CrucibleBridge/README.md).

<details>
<summary><strong>Manual installation (if you prefer not to use the setup script)</strong></summary>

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
pip install "torch>=2.7" --index-url <INDEX_URL>
```

> If a CPU-only PyTorch is **already** installed in the venv, that command does nothing — the existing build already satisfies `torch>=2.7`, so pip skips it and reports success. Uninstall first with `pip uninstall -y torch torchvision`, then run the command above. Verify with `python -c "import torch; print(torch.cuda.is_available())"`.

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

Skipping this disables Grounded SAM 2.1 segmentation only; everything else still works.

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

**Optional: API keys** — copy `.env.example` to `.env` if you need PaliGemma-2 or Gelbooru:

```env
HF_TOKEN=hf_...           # PaliGemma-2 (accept license at huggingface.co first)
GELBOORU_API_KEY=...      # Optional — Safebooru works without a key
GELBOORU_USER_ID=...
```

All three can also be set from **Settings → API Keys** once the app is running, with no restart. A key saved there takes precedence over the `.env` value; clearing it falls back to `.env`. See [docs/settings.md](docs/settings.md).

---

## Usage

**Windows** — double-click **`Crucible.bat`** to open the Crucible Launcher window (Start, Stop, Restart, Update, Setup / Components, **Allow LAN access**, **Port**, version & update badge, and a collapsible activity log), or run from PowerShell:

| Command | Effect |
|---|---|
| `.\manage.ps1 start` | Production server on :8000 (change with `CRUCIBLE_PORT`) |
| `.\manage.ps1 dev` | Backend hot-reload + Vite dev server (:5173, change with `CRUCIBLE_VITE_PORT`) |
| `.\manage.ps1 update` | Pull latest + rebuild |

**Linux / macOS** — same commands via `./manage.sh start`, `./manage.sh dev`, and `./manage.sh update`.

`start` opens your browser on http://localhost:8000 right away and shows a loading screen until the server is ready, then loads the app automatically. Set `CRUCIBLE_NO_BROWSER=1` to launch without opening a browser ([details](docs/server.md#starting-up)). To use other ports — for example, to run two installs on one machine — see [Changing the ports](docs/server.md#changing-the-ports).

On first launch, the **Datasets** page displays a **Getting started** checklist that guides you through adding images, scoring quality, writing captions, and exporting. Every main feature page also includes a **`? Guide`** button in its header and inline **`?`** help tips next to technical controls ([details](docs/workspace.md#in-app-help-and-guides)).

> **If `update` stops at "git pull failed"** with *"Your local changes to the following files would be overwritten by merge"*, you have edited a tracked file. Run `git stash` (to keep your changes) or `git checkout -- <file>` (to discard them), then re-run `update`. `frontend/package-lock.json` is handled automatically — `update` discards npm's rewrites of it, since it is regenerated from the repo copy anyway.

To shut down, click the power icon in the top-right corner of the app, or press `Ctrl+C` in the terminal. The circular-arrow button beside it restarts the server in place without needing the terminal ([details](docs/server.md#restarting--shutting-down)).

### Access from other devices (LAN)

By default, Crucible listens on this machine only (`127.0.0.1`). To open it from a phone, tablet, or another computer on your network, opt in:

| | Windows | Linux / macOS |
|---|---|---|
| One run | `.\manage.ps1 start -Lan` | `./manage.sh start --lan` |
| Every run | `CRUCIBLE_HOST=0.0.0.0` in `.env` | same |

`dev` accepts the same flag. The launcher prints the address to open on the other device (for example, `http://192.168.1.20:8000`). On Windows, allow Python through the firewall on *private* networks when prompted.

> **Crucible has no login.** With LAN access enabled, anyone who can reach that address can browse, edit, and delete your datasets, and shut the server down. Only turn it on at home or on another network you trust — never on public Wi-Fi.

Browsing by IP address or by this computer's own hostname (`mypc`, `mypc.local`) works as-is. Any other hostname — such as a DNS entry or reverse proxy — must be listed in `.env` as `CRUCIBLE_ALLOWED_HOSTS=crucible.home.lan` (comma-separated). Requests naming an unknown host are refused to block DNS rebinding attacks.

---

## Tech Stack

**Backend:** Python · FastAPI · SQLAlchemy (async) · SQLite · Alembic · Pillow · OpenCV · PyTorch · Transformers · OpenCLIP · sentence-transformers · spandrel

**Frontend:** React 19 · TypeScript · Vite · TanStack Query · Zustand · Tailwind CSS

**Data:** synonym suggestions use [Open English WordNet](https://en-word.net/) (CC BY 4.0), derived from Princeton WordNet, downloaded when you turn the feature on. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

---

## Docs

Start at the [feature index](docs/features.md), or jump straight to a topic:

| Topic | |
|---|---|
| Feature index | [docs/features.md](docs/features.md) |
| Datasets | [docs/datasets.md](docs/datasets.md) |
| Gallery | [docs/gallery.md](docs/gallery.md) |
| Image Detail | [docs/image-detail.md](docs/image-detail.md) |
| Compare | [docs/compare.md](docs/compare.md) |
| Subfolders | [docs/subfolders.md](docs/subfolders.md) |
| Labels | [docs/labels.md](docs/labels.md) |
| Videos | [docs/video.md](docs/video.md) |
| Frame Extraction | [docs/video-extraction.md](docs/video-extraction.md) |
| Re-extracting Frames | [docs/video-reextract.md](docs/video-reextract.md) |
| ComfyUI Generation | [docs/comfyui.md](docs/comfyui.md) |
| ComfyUI Queue | [docs/comfy-queue.md](docs/comfy-queue.md) |
| ComfyUI Blueprints | [docs/comfy-structured.md](docs/comfy-structured.md) |
| Automated Runs | [docs/runs.md](docs/runs.md) |
| Setting up a run | [docs/run-setup.md](docs/run-setup.md) |
| Repeating a run | [docs/repeating-runs.md](docs/repeating-runs.md) |
| AI Captioning | [docs/captioning.md](docs/captioning.md) |
| Caption Models — which to pick, and when images come back uncaptioned | [docs/caption-models.md](docs/caption-models.md) |
| Quality Scoring | [docs/scoring.md](docs/scoring.md) |
| Reading Your Scores — flags, stale scores, the aesthetic model | [docs/reading-scores.md](docs/reading-scores.md) |
| Style Similarity | [docs/style-similarity.md](docs/style-similarity.md) |
| Duplicate Resolution | [docs/duplicates.md](docs/duplicates.md) |
| Object Detection | [docs/detection.md](docs/detection.md) |
| Batch Editing & Image Processing | [docs/editing.md](docs/editing.md) |
| Tag Consolidation | [docs/tag-consolidation.md](docs/tag-consolidation.md) |
| Stats Dashboard | [docs/statistics.md](docs/statistics.md) |
| Dataset Analyst: Health and Notes | [docs/analyst.md](docs/analyst.md) |
| Look for: find images by what they show | [docs/look-for.md](docs/look-for.md) |
| Content groups: what a dataset is made of | [docs/content-groups.md](docs/content-groups.md) |
| Analyst Chat | [docs/analyst-chat.md](docs/analyst-chat.md) |
| What the Analyst Sees — what is sent, lookups, context, and budgets | [docs/analyst-context.md](docs/analyst-context.md) |
| Analyst Suggestions — notes and actions | [docs/analyst-suggestions.md](docs/analyst-suggestions.md) |
| Dataset Versioning | [docs/versioning.md](docs/versioning.md) |
| Source & License Provenance | [docs/provenance.md](docs/provenance.md) |
| Licenses and Credits | [docs/licenses.md](docs/licenses.md) |
| Export | [docs/export.md](docs/export.md) |
| Settings | [docs/settings.md](docs/settings.md) |
| LLM Providers and Analyst Settings | [docs/llm-providers.md](docs/llm-providers.md) |
| Workspace — guides, dialogs, jobs, hardware meters, split view, logs, booru lookup | [docs/workspace.md](docs/workspace.md) |
| Keyboard Shortcuts — navigation chords, gallery & file browser keys, split panes | [docs/keyboard-shortcuts.md](docs/keyboard-shortcuts.md) |
| Server — starting, restarting, shutting down, database backups | [docs/server.md](docs/server.md) |
| File Browser | [docs/file-browser.md](docs/file-browser.md) |
