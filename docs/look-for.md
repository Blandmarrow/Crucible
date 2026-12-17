# Look for

Find the images that show something no filter can find: a detail the captions never
mention, such as a watermark, a sword or a red cape. A vision model is asked "Does this
image show: …?" about each image, and says yes or no.

Available from: the **Look for…** button in the gallery's toolbar, and the analyst chat,
which can suggest a search as an action you confirm
([Analyst Suggestions](analyst-suggestions.md#suggested-actions)). It works on the
images you have selected in that dataset, or, with nothing selected, on everything the
gallery's filters show, the folder you are in included. With no filter at all, it covers
the whole dataset. A filter matching more than 20,000 images is refused: narrow it first.

## Before you start

You need an LLM provider with a vision model that has passed the **logprobs check**. It is
the same model choice the caption check uses: set it up once in the Captioning page's
**Check captions** mode (see [Checking captions against images](analyst.md#checking-captions-against-images)),
and the dialog remembers it. **Change** in the dialog switches it.

The recommended model is **Gemma 4 31B with thinking off**. It was measured on two real
datasets and found about 93% of the true matches, with a wrong "yes" on about 2% of the
other images. Other models may say yes more easily.

## Running a search

1. **Type what to look for**, in a few plain words: `a red cape`, `a watermark or logo`,
   `blood`. At most 64 characters, with no double quotes.
2. **Optionally, say what not to count.** If a phrase keeps catching the wrong thing, write
   what those wrong images actually show in **Not this**, and the model is told not to count
   it. Look at the trial's wrong yeses first and name what you see: when `glowing magic
   effects` caught characters whose eyes glow behind their glasses, `glare on glasses`
   barely helped, while `glowing eyes or glasses` removed them all. The model takes the
   words literally, so it also drops true matches that look the same (there, monsters with
   glowing eyes): check the trial again after adding it.
3. **Click Try on 25.** The model looks at 25 images first. If the dataset has CLIP vectors
   from a Quality scoring run, those are the 25 likeliest matches; images without a vector
   come after, in a fixed random order. With 25 images or fewer, the button reads **Look at
   N images** and asks them all at once.
4. **Look at the trial's yeses.** If they are wrong, click **Reword**: your words come back,
   and a new search starts from scratch. If they look right, click **Run the rest**.

**Run on all N** skips the trial and asks every image at once.

Each image is one request to the model. On a local model that is about a second or two;
the dialog shows how long is left. On a provider that bills per request, the dialog warns
you before you start. **Stop** ends a run part-way, and the images it reached keep their
answers; **Run the rest** later asks the others, and any that failed.

## Using the matches

When a run is done, the dialog shows how many said yes and no, and the first yeses.

- **Open in gallery** shows the yeses as a gallery filter, with a chip such as
  *Found "red cape"*. Select them, move them, delete them, or do anything else the gallery
  does. **Open the noes** shows the images that said no, to check what was missed.
- **Add as label** puts a label on every yes. The phrase is the suggested name; pick an
  existing label or type a new one, which is made for you. There is no Undo here, as in the
  labels dialog: remove a label from images the usual way.

A label is never added unless you ask. A run you leave unlabelled keeps its answers, so you
can come back to it without asking the model again.

## Past runs

Under the form, the dialog lists the dataset's **Recent runs**: the phrase and how
many said yes. Click one to see its results again, open its matches, label them, run the
rest or **Delete run**. Deleting a run removes its answers only; no image is touched.

A run covers the images it started with. Images added to the dataset later are not in it:
start a new run to include them.
