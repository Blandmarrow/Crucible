#!/usr/bin/env python3
"""Measure real input-token counts (`prompt_tokens`) for images across LLM providers.

Crucible defaults to `IMAGE_TOKENS = 1,000` (`backend/services/analyst_images.py`, matching
`yes_no_call.IMAGE_TOKENS`) up to 1024 px when no matching Check vision measurement is
stored; Check vision now measures per-model `image_tokens` at `max_image_px` automatically.
This read-only measurement harness sends synthetic RGB test images encoded through Crucible's
exact `openai_compat_captioner.encode_data_url` + `chat_stream.stream_chat` pipeline
and reports the measured `tokens_in` delta against a text-only baseline across common
resolutions, aspect ratios, and batch sizes (1, 4, 8, 16 images).

Nothing touches the real database (read-only `--from-db` lookup only) or datasets
folder, and no private images leave the machine.

Run from the repo root with the venv active:

    python scripts/measure_image_tokens.py --from-db Gemini --pause 2
    python scripts/measure_image_tokens.py --from-db Strata --model qwen4-35b-a3b-ud-q8_k_xl
    python scripts/measure_image_tokens.py --base-url http://localhost:1234/v1 --model google/gemma-4-12b-qat
    python scripts/measure_image_tokens.py --dry-run
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from PIL import Image, ImageDraw  # noqa: E402

from backend.ml.chat_stream import ChatStreamError, stream_chat  # noqa: E402
from backend.ml.openai_compat_captioner import encode_data_url, make_client  # noqa: E402
from backend.services.analyst_images import IMAGE_TOKENS, image_part  # noqa: E402

PROMPT_TEXT = "Reply with the single word OK."


@dataclass(frozen=True)
class Case:
    label: str
    width: int
    height: int
    max_side: int
    count: int


DEFAULT_CASES: tuple[Case, ...] = (
    Case("256x256 (1:1)", 256, 256, 256, 1),
    Case("512x512 (1:1)", 512, 512, 512, 1),
    Case("1024x1024 (1:1)", 1024, 1024, 1024, 1),
    Case("1024x576 (16:9)", 1024, 576, 1024, 1),
    Case("682x1024 (2:3)", 682, 1024, 1024, 1),
    Case("2048x2048 (1:1)", 2048, 2048, 2048, 1),
    Case("1024x1024 x4", 1024, 1024, 1024, 4),
    Case("1024x1024 x8", 1024, 1024, 1024, 8),
    Case("1024x1024 x16", 1024, 1024, 1024, 16),
)


def provider_from_db(name: str) -> dict:
    db = REPO / "dataset_manager.db"
    if not db.exists():
        sys.exit(f"Dev database not found: {db}")
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    except sqlite3.OperationalError as exc:
        sys.exit(f"Could not open dev database {db}: {exc}")
    try:
        row = con.execute(
            "select base_url, api_key, default_model from openai_providers where name = ?",
            (name,),
        ).fetchone()
    finally:
        con.close()
    if row is None:
        sys.exit(f"No provider named {name!r} in {db}.")
    return {
        "base_url": row[0],
        "api_key": row[1] or "",
        "model": row[2] or "",
    }


def make_synthetic_image(path: Path, width: int, height: int, seed: int) -> None:
    """Create a distinct patterned RGB PNG so JPEG size is realistic and no server
    deduplicates identical images across a multi-image batch."""
    img = Image.new("RGB", (width, height), ((seed * 53) % 200 + 20, (seed * 97) % 200 + 20, (seed * 131) % 200 + 20))
    draw = ImageDraw.Draw(img)
    # Concentric bands + diagonal stripes give rich JPEG detail without external assets.
    step = max(min(width, height) // 8, 16)
    for i in range(0, min(width, height) // 2, step):
        r = (seed * 37 + i * 3) % 256
        g = (seed * 71 + i * 5) % 256
        b = (seed * 113 + i * 7) % 256
        draw.rectangle((i, i, width - i - 1, height - i - 1), outline=(r, g, b), width=4)
        draw.line((i * 2, 0, 0, i * 2), fill=(b, r, g), width=3)
    draw.ellipse(
        (width // 4, height // 4, (3 * width) // 4, (3 * height) // 4),
        fill=((seed * 61) % 220 + 15, (seed * 29) % 220 + 15, (seed * 83) % 220 + 15),
        outline=(240, 240, 240),
        width=5,
    )
    img.save(path, format="PNG")
    img.close()


def build_messages(urls: list[str]) -> list[dict]:
    """Match Crucible's analyst image message shape (`[[image:N]]` text part + image_url)."""
    parts: list[dict] = [{"type": "text", "text": PROMPT_TEXT}]
    for idx, url in enumerate(urls, start=1):
        parts.append({"type": "text", "text": f"[[image:{idx}]]"})
        parts.append(image_part(url))
    return [{"role": "user", "content": parts}]


def build_label_only_messages(count: int) -> list[dict]:
    """Text-only message carrying the same `[[image:N]]` labels as `build_messages`,
    so label tokens can be separated from pure pixel tokens."""
    parts: list[dict] = [{"type": "text", "text": PROMPT_TEXT}]
    for idx in range(1, count + 1):
        parts.append({"type": "text", "text": f"[[image:{idx}]]"})
    return [{"role": "user", "content": parts}]


def _scrub_error(msg: str, api_key: str) -> str:
    if api_key:
        msg = msg.replace(api_key, "[redacted]")
    return msg


async def measure_one(
    client,
    model: str,
    messages: list[dict],
    *,
    api_key: str,
    max_tokens: int,
    first_token_s: float,
    idle_s: float,
) -> dict:
    t0 = time.perf_counter()
    reply_parts: list[str] = []
    try:
        res = await stream_chat(
            client,
            model=model,
            messages=messages,
            max_tokens=max_tokens,
            first_token_s=first_token_s,
            idle_s=idle_s,
            on_text=reply_parts.append,
        )
        return {
            "ok": True,
            "tokens_in": res.tokens_in,
            "tokens_out": res.tokens_out,
            "tokens_cached": res.tokens_cached,
            "finish_reason": res.finish_reason,
            "elapsed_s": round(time.perf_counter() - t0, 2),
            "error": None,
        }
    except ChatStreamError as exc:
        return {
            "ok": False,
            "tokens_in": None,
            "tokens_out": None,
            "tokens_cached": None,
            "finish_reason": None,
            "elapsed_s": round(time.perf_counter() - t0, 2),
            "error": _scrub_error(f"{exc.kind}: {exc}", api_key),
        }


def encode_case_urls(tmp_dir: Path, case: Case) -> tuple[list[str], int]:
    urls: list[str] = []
    jpeg_bytes = 0
    for idx in range(1, case.count + 1):
        png_path = tmp_dir / f"{case.width}x{case.height}_{idx}.png"
        if not png_path.exists():
            make_synthetic_image(png_path, case.width, case.height, seed=idx + case.width)
        url = encode_data_url(str(png_path), case.max_side)
        urls.append(url)
        # Base64 length -> approximate raw JPEG bytes
        b64 = url.split(",", 1)[1]
        jpeg_bytes += (len(b64) * 3) // 4
    return urls, jpeg_bytes // max(case.count, 1)


def render_markdown(
    model: str,
    base_url: str,
    base_tokens: int | None,
    label_baselines: dict[int, int | None],
    rows: list[dict],
) -> str:
    lines = [
        f"### Image token measurement — `{model}`",
        "",
        f"- Endpoint: `{base_url}`",
        f"- Crucible estimate: `IMAGE_TOKENS = {IMAGE_TOKENS}`",
        f"- Text-only baseline (`0` images): `{base_tokens}` tokens in",
        "",
        "| Case | Encoded size | Avg JPEG | Count | Tokens in | Delta vs text | Per image (total) | Per image (pixels only) | % of 1,000 | Time | Notes |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in rows:
        t_in = r["tokens_in"]
        cnt = r["count"]
        if t_in is not None and base_tokens is not None:
            delta_total = t_in - base_tokens
            per_total = delta_total / cnt
            pct = (per_total / IMAGE_TOKENS) * 100.0
            lbl_base = label_baselines.get(cnt)
            per_px = f"{(t_in - lbl_base) / cnt:.1f}" if lbl_base is not None else "—"
            delta_s = str(delta_total)
            per_total_s = f"{per_total:.1f}"
            pct_s = f"{pct:.0f}%"
        else:
            delta_s = per_total_s = per_px = pct_s = "—"
        note = r["error"] or (f"cached={r['tokens_cached']}" if r["tokens_cached"] else "ok")
        lines.append(
            f"| {r['label']} | {r['width']}×{r['height']} | {r['avg_jpeg_kb']:.1f} KB | {cnt} "
            f"| {t_in if t_in is not None else '—'} | {delta_s} | {per_total_s} | {per_px} "
            f"| {pct_s} | {r['elapsed_s']:.2f}s | {note} |"
        )
    return "\n".join(lines) + "\n"


async def run_measurements(args: argparse.Namespace) -> int:
    cases = list(DEFAULT_CASES)
    if args.max_count is not None:
        cases = [c for c in cases if c.count <= args.max_count]

    if args.dry_run:
        with tempfile.TemporaryDirectory(prefix="crucible-img-tok-") as td:
            tmp_dir = Path(td)
            print(f"Dry run ({len(cases)} cases, IMAGE_TOKENS={IMAGE_TOKENS}):")
            for case in cases:
                urls, avg_bytes = encode_case_urls(tmp_dir, case)
                msgs = build_messages(urls)
                print(
                    f"  {case.label:<18} count={case.count:<2} max_side={case.max_side:<4} "
                    f"avg_jpeg={avg_bytes / 1024:6.1f} KB  parts={len(msgs[0]['content'])}"
                )
        return 0

    cfg = provider_from_db(args.from_db) if args.from_db else {"base_url": "", "api_key": "", "model": ""}
    base_url = args.base_url or cfg["base_url"]
    model = args.model or cfg["model"]
    api_key = os.environ.get(args.api_key_env, "") if args.api_key_env else cfg["api_key"]
    if not base_url or not model:
        sys.exit("Provide --from-db NAME (with optional --model) or both --base-url and --model.")

    client = make_client(base_url, api_key, timeout_s=args.first_token_s)
    if client is None:
        sys.exit("openai package is not installed in this Python environment.")

    rows: list[dict] = []
    label_baselines: dict[int, int | None] = {}
    try:
        async def pause_if_needed() -> None:
            if args.pause > 0:
                await asyncio.sleep(args.pause)

        # 1. Text-only baseline (0 images)
        base_res = await measure_one(
            client, model, build_messages([]),
            api_key=api_key, max_tokens=args.max_tokens, first_token_s=args.first_token_s, idle_s=args.idle_s,
        )
        base_tokens = base_res["tokens_in"]
        print(f"[baseline 0 images] tokens_in={base_tokens} ({base_res['elapsed_s']}s) err={base_res['error']}", file=sys.stderr)
        if not base_res["ok"]:
            print("Aborting: text-only baseline request failed.", file=sys.stderr)
            return 1

        # 2. Label-only baselines for each distinct image count so `[[image:k]]` overhead is separated
        distinct_counts = sorted({c.count for c in cases})
        for cnt in distinct_counts:
            await pause_if_needed()
            res = await measure_one(
                client, model, build_label_only_messages(cnt),
                api_key=api_key, max_tokens=args.max_tokens, first_token_s=args.first_token_s, idle_s=args.idle_s,
            )
            label_baselines[cnt] = res["tokens_in"]
            print(f"[labels-only x{cnt}] tokens_in={res['tokens_in']} ({res['elapsed_s']}s) err={res['error']}", file=sys.stderr)

        # 3. Image cases
        with tempfile.TemporaryDirectory(prefix="crucible-img-tok-") as td:
            tmp_dir = Path(td)
            for case in cases:
                await pause_if_needed()
                urls, avg_bytes = encode_case_urls(tmp_dir, case)
                msgs = build_messages(urls)
                res = await measure_one(
                    client, model, msgs,
                    api_key=api_key, max_tokens=args.max_tokens, first_token_s=args.first_token_s, idle_s=args.idle_s,
                )
                row = {
                    "label": case.label,
                    "width": case.width,
                    "height": case.height,
                    "max_side": case.max_side,
                    "count": case.count,
                    "avg_jpeg_kb": avg_bytes / 1024.0,
                    **res,
                }
                rows.append(row)
                delta = (res["tokens_in"] - base_tokens) if (res["tokens_in"] is not None and base_tokens is not None) else None
                per_img = f"{delta / case.count:.1f}" if delta is not None else "—"
                print(
                    f"[{case.label}] tokens_in={res['tokens_in']} delta={delta} per_img={per_img} "
                    f"({res['elapsed_s']}s) err={res['error']}",
                    file=sys.stderr,
                )
    finally:
        await client.close()

    md = render_markdown(model, base_url, base_tokens, label_baselines, rows)
    print(md)
    if args.out:
        out_path = Path(args.out)
        out_path.write_text(md, encoding="utf-8")
        print(f"Wrote Markdown report to {out_path}", file=sys.stderr)
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(
                {
                    "model": model,
                    "base_url": base_url,
                    "image_tokens_estimate": IMAGE_TOKENS,
                    "base_tokens": base_tokens,
                    "label_baselines": label_baselines,
                    "rows": rows,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    return 0


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Measure real image prompt-token counts across LLM providers.")
    p.add_argument("--from-db", help="Read provider base_url, api_key, and default_model from dataset_manager.db.")
    p.add_argument("--base-url", help="OpenAI-compatible base URL (overrides --from-db).")
    p.add_argument("--model", help="Model ID to query (overrides --from-db default_model).")
    p.add_argument("--api-key-env", help="Environment variable holding the API key.")
    p.add_argument("--pause", type=float, default=0.0, help="Seconds to sleep between requests (for rate-limited APIs).")
    p.add_argument("--max-tokens", type=int, default=64, help="Max output tokens per probe (default 64).")
    p.add_argument("--first-token-s", type=float, default=180.0, help="First-token timeout in seconds (default 180).")
    p.add_argument("--idle-s", type=float, default=60.0, help="Stream idle timeout in seconds (default 60).")
    p.add_argument("--max-count", type=int, help="Cap batch image count (e.g. 8 to skip x16).")
    p.add_argument("--out", help="Optional path to write the Markdown table.")
    p.add_argument("--json-out", help="Optional path to write raw JSON results.")
    p.add_argument("--dry-run", action="store_true", help="Encode all test images locally and print sizes without calling any server.")
    return p.parse_args()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_measurements(parse_args())))
