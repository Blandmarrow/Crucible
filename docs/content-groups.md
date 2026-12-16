# Content groups

See what a dataset is made of: its images sorted into groups by what they show, largest
first, so you can spot the kind of picture there is too much of, and the odd ones out.
Crucible does this on your computer from each image's CLIP vector, a summary of the
picture that the Quality page stores. No image is changed and nothing is sent anywhere.

Available from: the **Content** section at the bottom of the **Health** page, and from
there the gallery, where a group opens as a filter.

## Groups are a guide, not a verdict

CLIP sorts by many things at once: subject, framing, colour, setting. Some groups are
clearly one kind of picture; others are looser, held together by something you may not
see at first. When this was measured on real datasets, the groups held up well on a
varied set of game renders and less well on frames from one show. So **judge each group by
its thumbnails**, and never by its name or its size alone. For the same reason, the
groups are never a Health finding, and the analyst chat does not see them.

## Before you start

Grouping needs at least 30 images with a CLIP vector. If the section says **Too few CLIP
vectors to group**, its button takes you to the Quality page, where the **Style
embeddings · CLIP** check adds them (it needs the GPU). Images without a vector are left out of
the groups and counted.

## Grouping

Press **Group images**. It takes a few seconds, longer on a very large dataset. The number
of groups follows the size of the dataset: 2 for a small one, about 6 for 700 images, and
at most 12.

The line above the groups says how many images were grouped, how many have no vector, when
the grouping was made, and how many images **changed since**: added, removed, or edited
(an edit that changes the pixels clears the image's vector). The groups do not update by
themselves: press **Regroup** to include the changes. Regroup replaces the groups; a
gallery filter opened on an old group then says so.

## Reading a group

Each row shows the group's name, its share of the grouped images, how many images it
holds, and six of its most typical images.

- **The name** is up to three tags or caption words that the group has far more often than
  the rest of the dataset. A group whose images have too few captions, or where no word
  stands out, is called **Group N**.
- **Open a row** to see twelve images. **Most typical** shows those nearest the group's
  centre: what the group is, and where near-repeats pile up. **Least typical** shows those
  farthest from it: the odd ones out, or images that belong in another group. Below them,
  the row says why the group has its name, with how often each word appears in the group
  and elsewhere.

## In the gallery

**Show in gallery** opens the group's images in the gallery as a filter chip. Beside the
chip, **Typical** narrows it:

- **All of the group**
- **Most typical 25%**: the quarter nearest the centre. If a group is too big, this is
  where to thin it, by hand, since near-repeats teach a model less than varied images.
- **Least typical 25%**: the quarter farthest from the centre, to check for images that do
  not belong.

From there the gallery's usual tools apply: select, label, move to rejects or delete.
Crucible never picks images to remove for you.
