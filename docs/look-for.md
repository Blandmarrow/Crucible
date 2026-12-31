# Look for

Find images showing a visual detail that captions do not mention—such as a watermark, a sword, or a red cape. A vision model looks at each image and answers *"Does this image show: …?"* with yes or no.

Open **Look for…** from the Gallery toolbar, or confirm a search suggested by [Analyst Chat](analyst-actions.md#available-actions). The search covers your current selection; if nothing is selected, it covers everything matching the active Gallery filters and current folder (or the entire dataset if no filters are active). Filters matching more than 20,000 images are rejected—narrow your filter first.

## Before you start

You need an LLM provider with **Allow sending images to this provider** enabled and a vision model. Unchecked models show *"Will check vision and logprobs automatically before starting."*—Crucible runs **Check vision** (verifies the model sees images at the provider's **Max image size**) and **Check logprobs** (verifies the server returns token probabilities so the model can answer yes or no consistently) automatically when you start. If an automatic check fails or cannot finish, the Look for job fails immediately without asking any image. Models that failed a check stay blocked until you re-check or switch models; models capped at 256 px stay blocked until you lower **Max image size** in Settings → [LLM Providers](llm-providers.md#llm-providers), after which the next run re-checks automatically (or you can re-check manually beforehand). Configure your preferred model once in **Captioning → Check captions** ([Checking captions against images](caption-check.md)); the **Look for** dialog remembers your choice, and **Change** lets you switch models.

The recommended model is **Gemma 4 31B with thinking off**. On real datasets, it catches roughly 93% of true matches with about 2% false positives. Other models may flag matches more loosely.

## Running a search

1. **Enter what to look for** in plain words—for example, `a red cape`, `a watermark or logo`, or `blood` (up to 64 characters, no double quotes).
2. **Optionally exclude lookalikes.** If a trial keeps catching the wrong subject, describe what those false matches actually show in **Not this**. Review the trial's matches first and name what you see: when `glowing magic effects` matched characters with glowing eyes behind glasses, `glare on glasses` barely helped, whereas `glowing eyes or glasses` filtered them out. Because the model follows exclusions literally, it also drops true matches sharing that trait (such as monsters with glowing eyes)—re-check the trial after adding an exclusion.
3. **Click Try on 25.** The model inspects 25 images first. If the dataset has CLIP embeddings from a **Score images** run, Crucible picks the 25 likeliest matches first; images without embeddings follow in a fixed random order. To run that CLIP ranking on CPU (0 VRAM) while a local vision model occupies your GPU, enable **CLIP text queries on CPU** in Settings → [Analyst](llm-providers.md#analyst). For 25 images or fewer, the button reads **Look at N images** and checks all of them immediately.
4. **Review the trial matches.** If the results miss the mark, click **Reword** to edit your phrase and start fresh. If they look accurate, click **Run the rest**.

Click **Run on all N** to skip the 25-image trial and check every image at once.

Each image uses one model request (typically 1 to 2 seconds on a local model), and the dialog estimates the time remaining. On billed providers, the dialog warns before you start, and each call counts toward today's daily billed token budget in Settings → [Analyst](llm-providers.md#analyst) without stopping the Look for run itself once started (though an automatic first-use model check is refused if the remaining daily budget cannot cover it, and a large billed run can exhaust the daily budget for Analyst Chat until tomorrow). Click **Stop** to pause partway—completed answers are saved, and **Run the rest** later checks remaining and failed images.

## Using the matches

When a run finishes, the dialog reports total matches and non-matches alongside thumbnails of the first matches:

- **Open in gallery**: Applies a Gallery filter showing only matches, with a chip such as *Found "red cape"*. From there you can select, move, delete, or edit them as usual.
- **Open non-matches**: Shows every image that did not match so you can spot missed items.
- **Add as label**: Applies a label to every match, pre-filled with your search phrase. Pick an existing label or type a new one to create it. Like the regular labels dialog, there is no Undo—remove labels from images the usual way.

Crucible never adds labels automatically. Leaving a run unlabeled keeps all its answers saved so you can revisit them without re-running the model.

## Past runs

Below the form, **Recent runs** lists past searches for this dataset with their phrases and match counts. Click any run to view results again, open matches or non-matches, apply a label, run remaining images, or click **Delete run** (which deletes stored answers only and leaves all images untouched).

Each run covers the images present when it started. Images added to the dataset afterward are not included—start a new run to cover them.
