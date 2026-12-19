# Frame extraction

**Experimental.** This page covers extracting frames from videos in the two-step **Extract frames** dialog, tracking runs in the background, finding extracted frames afterward, and installing optional packages for deinterlacing and shot-cut detection.

For adding and managing videos, see [Videos](video.md). After you curate the smaller triage frames produced here, use [Re-extracting frames at full resolution](video-reextract.md) to cut the keepers again at full size.

## Extracting frames

Click **Extract frames** on a video's detail page — or in the **Videos** strip header when multiple videos are selected — to open the two-step dialog. A batch run shares one set of settings, so Step 1 previews the first video and shows how many clips the run covers. Each run handles up to **50 videos**; select fewer if the strip contains more.

### Step 1: Preview, crop, and trim

Step 1 samples the clip and builds a filmstrip. Click any thumbnail in the strip to load it in the large preview.

- **Crop** — drag the edges on the preview or type values underneath. Typed numbers stay as entered until you leave the field, then settle to the nearest allowed value.
- **Detected letterbox matte** — click **Use detected** to crop out the **letterbox matte** (black border bars around the picture) that Crucible found. The label shows how many samples agreed on that border so you can judge its confidence. Click **Clear crop** to keep the full frame.
- **Deinterlacing** — turn on the deinterlace toggle if the video is **interlaced** (recorded as alternating half-frame scanlines that cause horizontal combing).
- **Trim bar** — cut off intros or end cards at the start and end of the clip. The trim handles support keyboard focus and arrow keys (500 ms per press, or 5 seconds with Shift). Adjusting the trim re-samples the clip after a short pause. If the video container cannot seek, the trim bar is disabled with an explanation. If a saved trim from an earlier run no longer fits (for example, because the clip's measured length was corrected downward), the dialog flags it before extraction starts.
- **File warnings** — Step 1 reports if the clip looks interlaced, if **telecine (3:2 pulldown)** is detected (film footage converted to broadcast frame rates — Crucible warns *"Automatic inverse telecine is not available, so expect some duplicated frames"*), if any samples failed to decode, or if the file appears truncated.

If a clip cannot be sampled at all, you can still extract frames. The dialog notes what is unavailable (crop preview, detected matte, and interlace warnings) and continues with any saved crop, deinterlacer, and trim settings.

In a batch run, Step 1 shows the first video's crop, deinterlacer, and trim. Each control is applied to the whole batch **only if you change it**; leave a control untouched and each video keeps its own setting. A batch crop requires every video to share the **same resolution** and be sampled — otherwise Crucible lists the mismatched files and asks you to extract them separately or clear the crop.

### Step 2: Shots, size, and destination

Click **Next** to choose what gets cut and where frames land (**Back** returns to Step 1).

- **Frames per shot and selection** — set how many frames to keep from each shot, and choose whether to pick the **Sharpest** frame from a set of scored candidates or simply the **Middle of shot**.
- **Long edge and sensitivity** — set the target **Long edge** size in pixels (for example, `1024` or `2048`) and adjust cut-detection **Sensitivity**.
- **Detector tuning** — expand this section for speed-versus-accuracy controls on long clips: minimum shot length, frames to skip between checks, and a cap on total shots.

Choose where extracted frames land:

- **New subfolder** (default) — creates a subfolder named after the video, stepping to `clip_2` if that name is already taken. It does not offer an existing-folder picker because colliding names always step forward.
- **Add to …** — places frames alongside the video's previous run, in any existing image subfolder, or in the dataset root (via *Automatic*, if the previous run landed there). To send an entire batch into one shared folder, pick **Add to …** and enter a folder name.
- **Replace** — deletes the previous run's frames before writing new ones (the button shows how many frames will be removed). Deletion is tracked normally, so an earlier snapshot can still restore them.

In **New subfolder** and **Add to …** modes, pick **Name it…** to type a custom folder name instead of using the automatic one (**Replace** always targets each video's previous extraction subfolder).

## While it runs, and afterward

### Running in the background

Extraction runs in the background (one job per video), and frames appear in the gallery as they are written. The progress line notes two automatic fallbacks when they apply:

- Clips with no detectable cuts (static cameras or single long takes) — or any shot longer than two minutes — fall back to **fixed-interval** sampling.
- Clips whose container reports no duration yield a single window, producing one frame regardless of *Frames per shot*.

Closing the dialog or reloading the page is safe. The job continues in the background, and the video's detail page tracks its progress. Reopening the dialog shows a progress bar above the settings so you can watch or cancel the run while setting up another video. A video that is already extracting is never started twice; if it is part of a new selection, its active run appears alongside the new jobs.

### Finding extracted frames

Once extraction produces frames, the video's detail page lists them under **Extracted frames**, grouped by subfolder (most recent first) with frame counts. Click any row to open that subfolder in the gallery.

- **All frames across subfolders** — click **Show all N frames** above the subfolder list to filter the gallery by source video. Unlike a subfolder link, this finds every frame the video produced even after you rename frames or move them to other subfolders.
- **Gallery filter and image lineage** — the same filter appears as **Source video** under the gallery's **Filters** button (when a dataset contains videos). Every extracted image's detail page also shows its source video, timestamp, shot number, and an **all frames** link. The filter survives reloads; clear it with its chip's **×**, **Clear all**, or **Reset sort and filters**.
- **Brightness triage** — video extractions often include dark scenes, fades to black, and bright flashes, so running the **Technical** scorer ([Quality Scoring](scoring.md)) lets you filter and sort by **Brightness** in the gallery or inspect the distribution on [Stats](statistics.md). If an older dataset has no brightness scores recorded yet, re-run Technical scoring to populate them.

## Optional packages

Deinterlacing and shot-cut detection require optional packages installed by `manage.sh update` / `manage.ps1 update`. Without them, the dialog notifies you rather than failing: deinterlacing is disabled, and extraction falls back to fixed-interval sampling instead of shot cuts.

If a video already had deinterlacing turned on before the package went missing, the dialog warns that extracting now will run without deinterlacing and clear that saved setting. **Re-extraction inherits the same requirement**: if a video's saved deinterlacer needs the missing package, re-extraction refuses with an error rather than re-cutting without it.
