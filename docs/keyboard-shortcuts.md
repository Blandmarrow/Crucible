# Keyboard Shortcuts

Crucible supports keyboard navigation across every main page, modal dialog, and split-pane layout. Press **`?`** anywhere outside a text field (or click the keyboard icon in the top bar) to open the in-app **Keyboard shortcuts** reference.

All shortcuts pause automatically while you are typing in a text field or interacting with an open dialog or menu.

## Global and split panes

| Shortcut | Action |
|---|---|
| `?` | Open or close the **Keyboard shortcuts** modal |
| `` ` `` or `§` *(key above `Tab`)* | Switch focus to the next split pane |
| `Shift` + `` ` `` / `§` | Switch focus to the previous split pane |
| `Esc` | Close the topmost dialog, popover, or context menu |
| `↑` / `↓` (`Home` / `End`) | Move through the Sidebar menu (`→` jumps into the page), Datasets category rail, or Gallery subfolders (`Enter` opens) |
| `←` / `→` (`Home` / `End`) | Move across TopBar buttons, dataset card action buttons (`Esc` returns to card), selection bar, and toolbars |
| `←` `→` `↑` `↓` | Move across Datasets cards or list rows (`Enter` opens) |
| `Tab` / `Shift+Tab` | Move focus forward or backward through controls |

In Split View, tabbing into another pane automatically makes it the active pane so page shortcuts (`←`/`→`, `Space`, `Delete`) target only the pane you are working in.

## Go-to-page chords

Press `g`, then press a second key within 800 ms. Dataset pages use the active dataset (or the active pane's dataset in Split View).

| Chord | Destination | Scope |
|---|---|---|
| `g` then `d` | Datasets | Global |
| `g` then `b` | Booru Browser | Global |
| `g` then `f` | File Browser | Global |
| `g` then `,` | Settings | Global |
| `g` then `l` | Logs | Global |
| `g` then `g` | Gallery | Active dataset |
| `g` then `c` | Captioning | Active dataset |
| `g` then `q` | Score images (Quality) | Active dataset |
| `g` then `s` | Stats | Active dataset |
| `g` then `h` | Health | Active dataset |
| `g` then `a` | Analyst (Chat) | Active dataset |
| `g` then `v` | Versions | Active dataset |
| `g` then `u` | ComfyUI | Active dataset |
| `g` then `r` | Runs | Active dataset |
| `g` then `e` | Export | Active dataset |

On **Image Detail**, if you bound `g` to a custom label hotkey in **Settings → Labels**, the label hotkey always takes priority over the `g` navigation chord.

## Gallery grid

Press `→` or `↓` on an unfocused gallery (or `Tab` into the grid) to place focus on the active image tile:

| Shortcut | Action |
|---|---|
| `←` `→` `↑` `↓` | Move focus across the responsive grid |
| `Home` / `End` | Jump to the first or last tile on the page |
| `Space` | Toggle selection on the focused tile |
| `Shift` + Arrows | Extend or adjust the selection range |
| `Shift` + `Space` | Range-select from the last anchor tile |
| `Enter` | Open the focused image in [Image Detail](image-detail.md) |
| `Ctrl+A` / `Cmd+A` | Select all images on the current page |
| `PageUp` / `PageDown` | Go to the previous or next gallery page |
| `Delete` | Delete selected images (with confirmation) |

## File Browser

| Shortcut | Action |
|---|---|
| `↑` / `↓` | Move through files and folders (previews media files live) |
| `Home` / `End` | Jump to the first or last entry |
| `Enter` | Open the focused folder |
| `Backspace` | Go to the parent folder |
| `F2` | Start inline rename on the focused file or folder |
| `Delete` | Open delete confirmation for the focused entry |
| `Shift+F10` / Menu key | Open the context menu for the focused entry |

## Image Detail, Video Detail, and Compare

- **Image Detail** — `←` / `→` for previous or next image, `Backspace` to go back to the Gallery, `Space` to toggle selection, `Delete` to delete (with confirmation), `Esc` to exit draw-box or SAM point mode, plus any single-key `[a–z, 0–9]` label hotkeys you bind in [Labels](labels.md).
- **Video Detail** — `←` / `→` for previous or next video (paused while the video player itself is focused so arrow scrubbing works), `Backspace` to go back, `Delete` to delete.
- **Compare** — `Backspace` to go back. With a comparison pane focused: `+` / `-` to zoom, `0` to fit, arrow keys to pan (or move the A/B swipe divider), and hold `Space` in A/B Flip mode to show image B ([Compare](compare.md)).
