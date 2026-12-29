# Setting up a run

Configure the start form for an automated run: caption and export settings, pre-flight dry runs, and reusable recipes. For stage details, monitoring, and recovery, see [Automated Runs](runs.md). For repeating passes until every folder is full, see [Repeating a run](repeating-runs.md).

## Caption and export settings

Enabling **Caption** or **Export** reveals the same controls found on the Captioning and Export pages so you can configure them for this run:

- **Caption:** model selection (for LM Studio or another provider, choose from its model list), prompt or saved prompt preset, style, OpenAI-compatible **Temperature** and **Disable thinking**, target resolution, handling of existing captions, quality filters, and post-processing options.
- **Export:** format, output folder, concept and repeats, caption file format, filters, resize, image format, **JPEG quality**, metadata stripping, and captions-only mode.

The export **Has caption** filter starts checked so uncaptioned images are excluded by default. A custom resize takes a whole number from `64` to `8192` px (longest side); leaving it blank defaults to `1024` px.

Each section includes a **Fill from the Captioning page** or **Fill from the Export page** button that copies what that page last used, which you can then adjust. If **Include current caption** was checked on the Captioning page, the copied prompt already includes `{previous_caption}` (see [Building on the current caption](caption-models.md#building-on-the-current-caption)). Otherwise, the form starts from defaults. Once started, a run locks in its settings so later changes on other pages do not affect it.

Loss masks, license and label filters, and exporting specific subfolders are available only on the Export page for now.

## Checking before you start

Click **Dry run** to run a preview check of your settings without writing files or generating images. The report lists:

- **Blocking issues** that prevent starting, such as an unreachable ComfyUI server, a blueprint exceeding the row limit, or a caption model missing from your provider.
- **Warnings** that allow starting, such as **Snapshot the dataset** enabled while versioning is off.
- **First-pass summary:** active stages, rows to generate, expected image count, estimated disk space, and approximate rewrite and caption LLM calls (marked when using a billed provider).
- **Per-folder breakdown:** current image counts against targets, first-pass rows per folder, and totals.

Click **Close** to dismiss the report.

**Start run** runs the same validation and stops on the first blocking issue before writing anything. If you edit the form after running a dry run, the report displays **"Form changed. Run dry run again."**

## Saving the form as a recipe

Crucible remembers your form settings between visits, storing the chosen plan and base folder per dataset.

To save a reusable configuration, enter a name under **Recipe** and click **Save as recipe**. Recipes are shared across all datasets. Select a saved recipe and click **Load** to populate the form (keeping your current plan and run name), or click **Rename** or **Delete**.

Click **Export** to save a recipe as a shareable file, and **Import…** to load one. Exported recipe files omit your export folder and reference LLM providers by name rather than internal ID. On import, Crucible matches any provider with the same name in your Settings; if none matches, the field stays blank and prompts you to pick one. It also stays blank with an *ambiguous* note if two providers in your Settings differ only in capitalization.

You can also click **Use these settings** on any entry under **Past runs** to reload its configuration into the start form (see [Following a run](runs.md#following-a-run)).
