# Videos

**Experimental.** Videos are stored as **sources**, not gallery images. Each video lives in a dataset's `videos/` folder and is excluded from the dataset's image count and image size totals. You add videos to extract frames from them; extracted frames become ordinary images that you can score, caption, label, and export like any other image (see [Gallery](gallery.md)).

This page covers adding, browsing, and managing videos. For turning videos into frames, see [Frame extraction](video-extraction.md). For re-cutting curated frames at full size, see [Re-extracting frames at full resolution](video-reextract.md).

## Adding videos

- **Upload or drag and drop** — drop video files onto the gallery or pick them with the upload button. Supported formats are `.mp4`, `.mkv`, `.webm`, `.mov`, and `.avi`. Crucible rejects files it cannot decode rather than storing broken clips.
- **Folder import** — check **Include videos** in the import dialog to bring videos in alongside images. It is off by default so importing a mixed folder does not silently copy large video files. Videos always land flat in `videos/`; subfolder and **Preserve structure** options apply to images only.
- **Duplicate dataset** — check **Copy N videos** to include videos when duplicating a dataset (the checkbox shows how much disk space they need). It is off by default, unavailable when duplicating from a snapshot (snapshots do not capture videos), and refused up front if disk space is short.
- **Rescan** — registers videos placed directly in the dataset's `videos/` folder and flags videos whose files are missing. Crucible never renames video files, even when two differ only by extension; their poster frames get distinct filenames instead.

## Browsing and selecting videos

A dataset's videos appear in a **Videos** strip above the image grid. Each card shows a poster frame from the middle of the clip and its duration. If Crucible cannot decode frames for a poster, the card still lists and plays with a film icon, and Crucible retries generating the poster a few minutes later.

Use the header arrow to collapse or expand the strip (the state is remembered per dataset). Datasets with no videos hide the strip. Video counts appear separately from image counts on the dataset card and in the gallery header.

Check the box on a card to select a video, or shift-click a second card to select the range between them. When one or more videos are selected, the strip header offers:

- **Extract frames** — opens frame extraction with one shared set of settings for every selected video.
- **Delete** — removes the selected videos after confirmation. The **Delete** key does the same, unless gallery images are also selected (in that case, **Delete** removes the selected images instead).
- **Clear** — drops the selection. Switching datasets also clears it.

If deleting a video fails (for example, the file is open in another program), that video stays selected and shows the error so you can close the program and press **Delete** again.

## Video detail view

Click any video card to open it. The video plays inline with a scrubber, and the side panel shows dimensions, length, frame rate, codec, file size, and license.

- **Missing durations** — clips whose headers do not record a valid length, or clips longer than 24 hours, show **—** instead of `0:00`.
- **Navigation and renaming** — press **←** and **→** to step through the dataset's videos. Click the pencil icon beside the filename to rename a clip; Crucible keeps the original file extension and adds a numeric suffix if the target name is already in use.
- **Deleting a video** — click **Delete video** (or press **Delete**) to remove the video and its poster. Frames already extracted from it are ordinary images and are never deleted; the confirmation shows how many exist, and those images keep their files while losing only the link back to the video. Renaming or deleting is refused cleanly if the file is open in another program (for example, a media player).
- **Moving between datasets** — videos stay in the dataset where they were added. The gallery's **More → Move to Dataset** action moves images only; to use a video in another dataset, add it there.

## Browser playback compatibility

Some videos will not play inside the browser even though Crucible can read them. Browsers support a limited set of codecs and containers, so formats like 10-bit H.264, HEVC/H.265, ProRes, `.mkv`, and `.avi` often fail to play (Firefox may even report them as "corrupt" when the file is fine).

When Crucible detects an unsupported format in advance, it shows a note under **Codec** in the detail panel. If playback fails anyway, a message over the poster explains whether the browser lacks a decoder or whether the file could not be loaded (for example, if it was moved, renamed, or deleted).

**Everything else still works on unplayable videos.** Poster generation, sampling, shot detection, and frame extraction all read the file directly on the server rather than through the browser, so unplayable clips extract the same as any other video.
