# Re-extracting frames at full resolution

**Experimental.** Re-extraction is the second pass over a video's frames. The first pass ([Frame extraction](video-extraction.md)) writes smaller triage frames on purpose — a long clip can yield hundreds of frames, and a 1024px frame is enough to score, spot duplicates, and decide what to keep. Once you delete the rejects, **Re-extract** cuts the survivors again from the original video at full size.

This is not an upscale. Crucible records the exact timestamp each frame came from, seeks back to that point in the original video, and decodes it fresh using the same crop and deinterlacer from the first pass. Frames are replaced in place: same subfolder, captions, and scores, just higher resolution.

Re-extraction requires the same [Optional packages](video-extraction.md#optional-packages) as initial extraction. For managing video files, see [Videos](video.md).

## Where to start re-extraction

You can launch **Re-extract** from three places:

- **Gallery selection bar** — select frames in the gallery and choose **More → Re-extract**.
- **Image Detail** page — open a single frame and click **re-extract** on the line naming its source video.
- **Video detail page** — click the scissors icon beside any row under **Extracted frames** to re-extract an entire batch at once.

## Options and skipped frames

Before you start, the dialog summarizes what it can process — for example, *"38 frames from 2 videos will be re-extracted · 3 skipped (already edited in place)"*. Selecting ordinary images alongside video frames is harmless; Crucible simply counts them as skipped.

A frame is skipped when:

- It did not come from a video.
- Its source video has been deleted or moved off disk.
- It was edited in place (cropped, upscaled, or color-graded), because re-cutting would overwrite those edits.
- Crucible has no recorded timestamp for it.
- Its source video is already running an extraction job.

Choose two output settings:

- **Format** — **JPEG** or **PNG** (lossless, larger files). Switching to PNG changes the file extension and removes the old file while keeping captions and thumbnails attached.
- **Max long edge** — leave empty for the video's native resolution, or enter a pixel cap.

Each run handles up to **5,000 frames**. If your selection is larger, narrow it to a single subfolder or a smaller gallery selection first.

## Progress and quality scores

Closing the dialog mid-run (with Escape, **✕**, or **Close**) is safe. Re-extraction runs in the background and continues without the window open. Reopening it on the same frames reconnects to the progress bar, and when the job finishes, the gallery, open image, and video's **Extracted frames** list refresh automatically.

The completion message counts how many frames succeeded and how many failed. When failures occur, it names up to three files and the first error reason, and the **Logs** page keeps that summary after a reload.

Re-extracted frames are marked **scores stale** because their pixels changed; existing quality scores stay visible with a stale marker until you re-run scoring to reflect the full-resolution images. If you created a snapshot beforehand, restoring it brings back the original smaller frames.
