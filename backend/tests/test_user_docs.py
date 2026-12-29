"""Unit and REST API tests for Crucible's user-documentation indexer & section reader."""
from __future__ import annotations

import os
import re
from pathlib import Path

from backend.services import analyst_context, analyst_tools, user_docs_service
from backend.tests.conftest import API, api_env, needs_symlinks, run

_MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")


def test_index_loads_top_level_docs_only_and_excludes_dev():
    index = user_docs_service.get_index()
    assert len(index.docs) >= 40
    assert "captioning" in index.docs
    assert "gallery" in index.docs
    assert "export" in index.docs
    # Never includes docs/dev/ files or nested subdirectories.
    for slug in index.docs:
        assert "/" not in slug and "\\" not in slug
        assert not slug.startswith("dev")
    for dev_only in ("tool-registry", "tool-catalog", "postmortems", "chat-ui"):
        assert dev_only not in index.docs


def test_every_internal_markdown_anchor_link_resolves_across_all_docs():
    """Verify anchor parity: every `[...](file.md#anchor)` and `[...](#anchor)` across
    top-level `docs/*.md` resolves to a real indexed anchor."""
    docs_dir = user_docs_service.DOCS_DIR
    checked = 0
    broken: list[tuple[str, str]] = []

    for md_file in sorted(docs_dir.glob("*.md")):
        text = md_file.read_text(encoding="utf-8")
        for m in _MD_LINK_RE.finditer(text):
            href = m.group(1).strip()
            if "#" not in href or href.startswith(("http://", "https://", "../")):
                continue
            target_file, anchor = href.split("#", 1)
            target_slug = Path(target_file).stem.lower() if target_file else md_file.stem.lower()
            checked += 1
            if user_docs_service.resolve_doc_ref(target_slug, anchor) is None:
                broken.append((md_file.name, href))

    assert checked >= 100
    assert broken == [], f"Unresolved internal doc anchor links: {broken}"


def test_fenced_code_blocks_are_not_parsed_as_headings_and_cache_reloads(tmp_path):
    doc_path = tmp_path / "sample-guide.md"
    doc_path.write_text(
        "# Sample Guide\n\n"
        "Intro paragraph.\n\n"
        "## Real Section\n\n"
        "```bash\n"
        "## Not A Heading\n"
        "### Also Not A Heading\n"
        "```\n\n"
        "~~~\n"
        "## Tilde Fence Comment\n"
        "~~~\n\n"
        "### Real Subsection\n\n"
        "Body here.\n",
        encoding="utf-8",
    )
    # Also create a nested dev/ directory that must never be indexed.
    dev_dir = tmp_path / "dev"
    dev_dir.mkdir()
    (dev_dir / "internal.md").write_text("# Internal Dev Doc\n\nSecret dev notes.\n", encoding="utf-8")

    idx1 = user_docs_service.get_index(tmp_path)
    assert list(idx1.docs) == ["sample-guide"]
    entry = idx1.docs["sample-guide"]
    assert [s.anchor for s in entry.sections] == ["real-section", "real-subsection"]
    assert entry.sections[1].parent_anchor == "real-section"

    # Cache hit on unchanged fingerprint returns the exact same object.
    assert user_docs_service.get_index(tmp_path) is idx1

    # Editing the file changes mtime/size fingerprint and automatically invalidates cache.
    doc_path.write_text(
        "# Sample Guide Updated\n\n"
        "## Real Section\n\n"
        "Updated body.\n\n"
        "## Added Section\n\n"
        "New content.\n",
        encoding="utf-8",
    )
    st = doc_path.stat()
    os.utime(doc_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    idx2 = user_docs_service.get_index(tmp_path)
    assert idx2 is not idx1
    assert idx2.docs["sample-guide"].title == "Sample Guide Updated"
    assert [s.anchor for s in idx2.docs["sample-guide"].sections] == ["real-section", "added-section"]


def test_duplicate_headings_deduplicate_with_github_suffixes(tmp_path):
    (tmp_path / "dupes.md").write_text(
        "# Dupes\n\n"
        "## Options\n\nFirst options.\n\n"
        "### Options\n\nSecond options.\n\n"
        "### Options\n\nThird options.\n",
        encoding="utf-8",
    )
    idx = user_docs_service.get_index(tmp_path)
    anchors = [s.anchor for s in idx.docs["dupes"].sections]
    assert anchors == ["options", "options-1", "options-2"]


def test_path_traversal_and_invalid_slugs_are_rejected():
    bad_slugs = (
        "../CLAUDE",
        "..\\CLAUDE",
        "dev/analyst",
        "dev/tool-registry",
        "captioning/../../secret",
        "/etc/passwd",
        "no-such-page",
        "",
        "Captioning",  # uppercase invalid in strict slug lookup
    )
    for bad in bad_slugs:
        assert user_docs_service.resolve_doc_ref(bad) is None, bad
        assert user_docs_service.get_doc(bad) is None, bad
    assert user_docs_service.resolve_doc_ref("captioning", "no-such-anchor") is None
    assert user_docs_service.resolve_doc_ref("captioning", "delimiter-mode") is not None


def test_search_docs_ranks_relevant_sections_high():
    cases = (
        ("captioning", {"captioning"}),
        ("captions", {"captioning"}),
        ("delimiter mode", {"captioning"}),
        ("AI Toolkit", {"export"}),
        ("video frame extraction", {"video-extraction"}),
    )
    for query, expected_slugs in cases:
        hits = user_docs_service.search_docs(query, limit=6)
        assert hits, f"Expected hits for {query!r}"
        top_slugs = {h.doc_slug for h in hits[:3]}
        assert top_slugs & expected_slugs, (query, [(h.ref, h.score) for h in hits])

    delim_hits = user_docs_service.search_docs("delimiter mode", limit=4)
    assert delim_hits[0].ref == "[[doc:captioning#delimiter-mode]]"
    assert delim_hits[0].excerpt

    # Natural-language questions drop filler words so plain phrasing matches keyword ranking.
    dup_hits = user_docs_service.search_docs("how to delete duplicates", limit=6)
    assert dup_hits and dup_hits[0].doc_slug == "duplicates", [(h.ref, h.score) for h in dup_hits]
    hf_hits = user_docs_service.search_docs("where do I set my huggingface token", limit=6)
    assert hf_hits and hf_hits[0].ref == "[[doc:settings#api-keys]]", [(h.ref, h.score) for h in hf_hits]
    assert user_docs_service.search_docs("   ???   ") == []


def test_read_doc_full_short_outline_long_bundled_parent_and_pagination(tmp_path):
    # 1. Short doc returns full markdown directly when section is omitted.
    (tmp_path / "short.md").write_text(
        "# Short Guide\n\nBrief intro.\n\n## Only Section\n\nShort body.\n",
        encoding="utf-8",
    )
    r_short = user_docs_service.read_doc("short", docs_dir=tmp_path)
    assert r_short.ok and r_short.mode == "full" and r_short.ref == "[[doc:short]]"
    assert "Short body." in r_short.content

    # 2. Long doc returns outline when section is omitted, and normalizes docs/.../.md.
    r_long = user_docs_service.read_doc("docs/captioning.md")
    assert r_long.ok and r_long.mode == "outline" and r_long.doc_slug == "captioning"
    assert "delimiter-mode — Delimiter mode" in r_long.content

    # 3. Exact section by anchor, heading, and unique substring.
    r_sec = user_docs_service.read_doc("captioning", section="#delimiter-mode")
    assert r_sec.ok and r_sec.mode == "section" and r_sec.anchor == "delimiter-mode"
    assert "Overwrite" in r_sec.content and "Append" in r_sec.content
    r_by_head = user_docs_service.read_doc("captioning", section="Delimiter mode")
    assert r_by_head.ok and r_by_head.anchor == "delimiter-mode"

    # 4. Parent ## with ### children bundles together when fitting, or lists children when tight.
    (tmp_path / "nested.md").write_text(
        "# Nested Guide\n\n"
        "## Parent Topic\n\nParent intro.\n\n"
        "### Child One\n\n" + ("alpha " * 80) + "\n\n"
        "### Child Two\n\n" + ("beta " * 80) + "\n",
        encoding="utf-8",
    )
    r_bundled = user_docs_service.read_doc("nested", section="parent-topic", max_chars=4500, docs_dir=tmp_path)
    assert r_bundled.ok and "### Child One" in r_bundled.content and "### Child Two" in r_bundled.content
    r_split = user_docs_service.read_doc("nested", section="parent-topic", max_chars=600, docs_dir=tmp_path)
    assert r_split.ok and "Subsections" in r_split.content
    assert "child-one" in r_split.content and "child-two" in r_split.content

    # 5. Clean offset paging on a long section with tight max_chars (1500), never splitting a code fence.
    para = "Paragraph line explaining an important feature in detail. " * 6
    (tmp_path / "long-sec.md").write_text(
        "# Long Sec\n\n"
        "## Big Section\n\n"
        f"{para}\n\n"
        "```python\n"
        "def fenced():\n"
        "    return 'kept together'\n"
        "```\n\n"
        f"{para}\n\n"
        f"{para}\n\n"
        f"{para}\n\n"
        f"{para}\n",
        encoding="utf-8",
    )
    p1 = user_docs_service.read_doc("long-sec", section="big-section", offset=0, max_chars=1500, docs_dir=tmp_path)
    assert p1.ok and p1.next_offset is not None and len(p1.content) <= 1500
    assert f"Next: offset={p1.next_offset}" in p1.content
    assert p1.content.count("```") % 2 == 0
    p2 = user_docs_service.read_doc(
        "long-sec", section="big-section", offset=p1.next_offset, max_chars=1500, docs_dir=tmp_path,
    )
    assert p2.ok and p2.offset == p1.next_offset and len(p2.content) <= 1500
    assert p2.content.count("```") % 2 == 0
    p_oob = user_docs_service.read_doc("long-sec", section="big-section", offset=99999, max_chars=1500, docs_dir=tmp_path)
    assert not p_oob.ok and "out of range" in (p_oob.error or "")

    # 6. Unknown doc suggests close slug matches.
    r_bad = user_docs_service.read_doc("captionin")
    assert not r_bad.ok and "captioning" in r_bad.suggestions


_READ_DOC_FOOTER_RE = re.compile(r"\n\nChars \d+[–-]\d+ of \d+.*$", re.S)


def _strip_read_doc_footer(content: str) -> str:
    return _READ_DOC_FOOTER_RE.sub("", content)


def _non_empty_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]


def test_read_doc_offset_paging_survives_varying_caps_without_skipping(tmp_path):
    """Reading a long section to completion with a different `max_chars` cap on every call
    never skips, duplicates, or errors — including `##` sections with `###` children."""
    privacy = {c: False for c in analyst_context.PRIVACY_CATEGORIES}
    index = user_docs_service.get_index()
    caps_cycle = (3000, 6000, 1500, 4800, 3600)

    async def scenario():
        for slug, anchor in (
            ("analyst-context", "what-gets-sent"),
            ("analyst-actions", "available-actions"),
            ("gallery", "filtering-and-pinning"),
        ):
            full_text = index.docs[slug].sections_by_anchor[anchor].text.strip()
            offset = 0
            collected_chunks: list[str] = []
            step = 0
            while True:
                cap = caps_cycle[step % len(caps_cycle)]
                ctx = analyst_tools.ToolCtx(privacy=privacy, chat_id="vary-cap", max_chars=cap)
                out = await analyst_tools._read_doc(
                    None, None, analyst_tools.ReadDocArgs(doc=slug, section=anchor, offset=offset), ctx,
                )
                assert out.error is None, (slug, anchor, offset, cap, out.error)
                rendered = analyst_context.render_tool_result(
                    "Result of read_doc", out.items, privacy, max_chars=cap,
                )
                assert rendered.cut == 0, (slug, anchor, offset, cap, rendered.cut)
                content = out.items[1].text
                collected_chunks.append(_strip_read_doc_footer(content))
                m_next = re.search(r"Next: offset=(\d+)", content)
                if not m_next:
                    break
                next_off = int(m_next.group(1))
                assert next_off > offset, (slug, anchor, offset, next_off)
                offset = next_off
                step += 1
                assert step < 40

            assert step >= 1, f"Expected multi-chunk read for {slug}#{anchor}"
            # Compare normalized whitespace so even a single line longer than the tightest
            # 1,500-char cap that wraps at a space joins back to the exact full text.
            assert " ".join("\n".join(collected_chunks).split()) == " ".join(full_text.split())

            # Direct `_slice_markdown` concatenation is byte-for-byte identical to full_text.
            raw_parts: list[str] = []
            off = 0
            for idx_cap in range(40):
                chunk, nxt = user_docs_service._slice_markdown(
                    full_text, off, caps_cycle[idx_cap % len(caps_cycle)] - 300,
                )
                raw_parts.append(chunk)
                if nxt is None:
                    break
                off = nxt
            assert "".join(raw_parts) == full_text

        # Parent `##` with `###` children: if call 1 couldn't bundle and returned `Next: offset=K`,
        # call 2 with a larger cap must stay on the same split body rather than switching to bundled.
        (tmp_path / "parent-child.md").write_text(
            "# Parent Child\n\n"
            "## Parent\n\n" + ("Parent overview line with useful details.\n" * 45) + "\n"
            "### Child A\n\n" + ("Child A body text. " * 40) + "\n\n"
            "### Child B\n\n" + ("Child B body text. " * 40) + "\n",
            encoding="utf-8",
        )
        r1 = user_docs_service.read_doc("parent-child", section="parent", offset=0, max_chars=900, docs_dir=tmp_path)
        assert r1.ok and r1.next_offset is not None
        r2 = user_docs_service.read_doc(
            "parent-child", section="parent", offset=r1.next_offset, max_chars=4500, docs_dir=tmp_path,
        )
        assert r2.ok and r2.next_offset is None
        joined = _strip_read_doc_footer(r1.content) + "\n" + _strip_read_doc_footer(r2.content)
        assert "Subsections (call read_doc with section=...):" in joined
        assert "child-a" in joined and "child-b" in joined
        assert "Child A body text." not in joined

    run(scenario())


def test_read_doc_intro_is_readable_and_paged_for_every_guide(tmp_path):
    """Every real guide's intro can be read in full via `section='intro'` (even at the
    tightest runtime cap), and truncated outlines name it explicitly."""
    min_cap = analyst_context.TOOL_RESULT_MIN_CHARS
    privacy = {c: False for c in analyst_context.PRIVACY_CATEGORIES}
    ctx = analyst_tools.ToolCtx(privacy=privacy, chat_id="intro-test", max_chars=min_cap)
    index = user_docs_service.get_index()

    # Long intro in `caption-models` notes truncation in outline and exposes WD14 via section="intro".
    outline = user_docs_service.read_doc("caption-models")
    assert outline.ok and outline.mode == "outline"
    assert "intro truncated" in outline.content
    assert 'section="intro"' in outline.content
    assert "- intro — Introduction" in outline.content
    intro_full = user_docs_service.read_doc("caption-models", section="intro")
    assert intro_full.ok and intro_full.is_intro and intro_full.ref == "[[doc:caption-models]]"
    assert "WD14" in intro_full.content

    async def scenario():
        checked_intros = 0
        for slug, entry in index.docs.items():
            if not entry.intro:
                continue
            checked_intros += 1
            offset = 0
            collected: list[str] = []
            for _ in range(25):
                out = await analyst_tools._read_doc(
                    None,
                    None,
                    analyst_tools.ReadDocArgs(doc=slug, section=entry.intro_anchor, offset=offset),
                    ctx,
                )
                assert out.error is None, (slug, offset, out.error)
                rendered = analyst_context.render_tool_result(
                    "Result of read_doc", out.items, privacy, max_chars=min_cap,
                )
                assert rendered.cut == 0, (slug, "intro", offset, rendered.cut)
                assert rendered.categories == []
                content = out.items[1].text
                collected.extend(_non_empty_lines(_strip_read_doc_footer(content)))
                m_next = re.search(r"Next: offset=(\d+)", content)
                if not m_next:
                    break
                offset = int(m_next.group(1))
            expected_lines = _non_empty_lines(f"# {entry.title}\n\n{entry.intro}")
            assert collected == expected_lines, slug
        assert checked_intros >= 40

    run(scenario())

    # If a guide defines its own `## Intro` heading, the virtual top intro uses `doc-intro`.
    (tmp_path / "has-intro.md").write_text(
        "# Custom Guide\n\n"
        + ("Lead-in paragraph before headings. " * 20)
        + "\n\n## Intro\n\nHeading section body.\n",
        encoding="utf-8",
    )
    idx = user_docs_service.get_index(tmp_path)
    assert idx.docs["has-intro"].intro_anchor == "doc-intro"
    r_real = user_docs_service.read_doc("has-intro", section="intro", docs_dir=tmp_path)
    assert r_real.ok and not r_real.is_intro and "Heading section body." in r_real.content
    r_top = user_docs_service.read_doc("has-intro", section="doc-intro", docs_dir=tmp_path)
    assert r_top.ok and r_top.is_intro and "Lead-in paragraph before headings." in r_top.content


def test_slice_markdown_avoids_near_empty_first_chunks():
    """A short lead-in paragraph before a long list or table packs onto the first chunk
    instead of producing a tiny stub page."""
    index = user_docs_service.get_index()
    for limit in (1240, 4500):
        sec_text = index.docs["analyst-actions"].sections_by_anchor["available-actions"].text.strip()
        chunk, nxt = user_docs_service._slice_markdown(sec_text, 0, limit)
        if nxt is not None:
            assert len(chunk) >= (limit - 160) * 0.5, (limit, len(chunk))


def test_docs_rest_api_list_get_and_404(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            r_list = await env.client.get(f"{API}/docs")
            assert r_list.status_code == 200, r_list.text
            payload = r_list.json()
            assert "docs" in payload and len(payload["docs"]) >= 40
            cap = next(d for d in payload["docs"] if d["slug"] == "captioning")
            assert cap["title"] == "AI Captioning"
            assert any(s["anchor"] == "delimiter-mode" and s["level"] == 2 for s in cap["sections"])

            r_get = await env.client.get(f"{API}/docs/captioning")
            assert r_get.status_code == 200, r_get.text
            detail = r_get.json()
            assert detail["slug"] == "captioning"
            assert detail["title"] == "AI Captioning"
            assert "## Delimiter mode" in detail["markdown"]
            assert any(s["anchor"] == "delimiter-mode" for s in detail["sections"])

            for bad in ("no-such-page", "%2e%2e", "..%2FCLAUDE", "dev/tool-registry", "dev%2Ftool-registry", "captioning/extra"):
                r_bad = await env.client.get(f"{API}/docs/{bad}")
                assert r_bad.status_code == 404, (bad, r_bad.status_code)

    run(scenario())


def test_docs_rest_api_search(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            r_hit = await env.client.get(f"{API}/docs/search", params={"q": "delimiter mode", "limit": 10})
            assert r_hit.status_code == 200, r_hit.text
            data = r_hit.json()
            assert data["query"] == "delimiter mode"
            assert len(data["hits"]) >= 1
            assert any(
                h["slug"] == "captioning" and h["anchor"] == "delimiter-mode" and h["excerpt"]
                for h in data["hits"]
            ), data["hits"]

            # `limit` caps the returned hits.
            r_one = await env.client.get(f"{API}/docs/search", params={"q": "caption", "limit": 1})
            assert r_one.status_code == 200, r_one.text
            assert len(r_one.json()["hits"]) == 1

            # `docs/dev/` content is never indexed or exposed through search.
            r_dev = await env.client.get(f"{API}/docs/search", params={"q": "postmortems tool-registry"})
            assert r_dev.status_code == 200, r_dev.text
            for h in r_dev.json()["hits"]:
                assert "/" not in h["slug"] and not h["slug"].startswith("dev"), h

            # Blank or whitespace queries return an empty list cleanly (200, not 422).
            for blank in ("", "   "):
                r_blank = await env.client.get(f"{API}/docs/search", params={"q": blank})
                assert r_blank.status_code == 200, (blank, r_blank.text)
                assert r_blank.json()["hits"] == []

            # Bounds validation on `limit` and `q` length.
            assert (await env.client.get(f"{API}/docs/search", params={"q": "caption", "limit": 0})).status_code == 422
            assert (await env.client.get(f"{API}/docs/search", params={"q": "caption", "limit": 100})).status_code == 422
            assert (await env.client.get(f"{API}/docs/search", params={"q": "a" * 201})).status_code == 422

    run(scenario())


def test_missing_docs_dir_returns_empty_cleanly(tmp_path):
    missing = tmp_path / "does-not-exist"
    idx = user_docs_service.get_index(missing)
    assert idx.docs == {}
    assert user_docs_service.search_docs("captioning", docs_dir=missing) == []
    res = user_docs_service.read_doc("captioning", docs_dir=missing)
    assert not res.ok and res.mode == "error"
    assert user_docs_service.resolve_doc_ref("captioning", docs_dir=missing) is None
    assert user_docs_service.list_docs(docs_dir=missing) == []
    assert user_docs_service.get_doc("captioning", docs_dir=missing) is None


@needs_symlinks
def test_symlinks_escaping_docs_dir_or_into_dev_are_rejected(tmp_path):
    docs_dir = tmp_path / "docs"
    dev_dir = docs_dir / "dev"
    docs_dir.mkdir()
    dev_dir.mkdir()

    (docs_dir / "real.md").write_text("# Real Guide\n\n## Intro\n\nVisible.\n", encoding="utf-8")
    outside = tmp_path / "secret.md"
    outside.write_text("# Secret\n\nOutside docs.\n", encoding="utf-8")
    dev_file = dev_dir / "internal.md"
    dev_file.write_text("# Dev Note\n\nInternal only.\n", encoding="utf-8")

    (docs_dir / "escape-outside.md").symlink_to(outside)
    (docs_dir / "escape-dev.md").symlink_to(dev_file)

    idx = user_docs_service.get_index(docs_dir)
    assert list(idx.docs) == ["real"]
    assert user_docs_service.resolve_doc_ref("escape-outside", docs_dir=docs_dir) is None
    assert user_docs_service.resolve_doc_ref("escape-dev", docs_dir=docs_dir) is None


def test_read_doc_fits_tool_result_min_chars_for_every_real_doc_and_section():
    """At the tightest runtime cap (`TOOL_RESULT_MIN_CHARS = 1500`), every real doc outline
    and every section fits inside `render_tool_result` with `cut == 0`."""
    min_cap = analyst_context.TOOL_RESULT_MIN_CHARS
    budget = analyst_context.tool_result_budget("Result of read_doc", min_cap)
    privacy = {c: False for c in analyst_context.PRIVACY_CATEGORIES}
    ctx = analyst_tools.ToolCtx(privacy=privacy, chat_id="tight-docs", max_chars=min_cap)

    async def scenario():
        index = user_docs_service.get_index()
        assert len(index.docs) >= 40
        for slug, entry in index.docs.items():
            # 1. Whole-doc / outline read
            out = await analyst_tools._read_doc(None, None, analyst_tools.ReadDocArgs(doc=slug), ctx)
            assert out.error is None, (slug, out.error)
            rendered = analyst_context.render_tool_result(
                "Result of read_doc", out.items, privacy, max_chars=min_cap,
            )
            assert rendered.cut == 0, (slug, "outline", rendered.cut, rendered.chars)
            assert rendered.categories == []
            assert len(out.items[1].text) <= budget

            # 2. Every section (first chunk + continuation if truncated)
            for sec in entry.sections:
                sec_out = await analyst_tools._read_doc(
                    None, None, analyst_tools.ReadDocArgs(doc=slug, section=sec.anchor), ctx,
                )
                assert sec_out.error is None, (slug, sec.anchor, sec_out.error)
                sec_rendered = analyst_context.render_tool_result(
                    "Result of read_doc", sec_out.items, privacy, max_chars=min_cap,
                )
                assert sec_rendered.cut == 0, (slug, sec.anchor, sec_rendered.cut, sec_rendered.chars)
                assert sec_rendered.categories == []
                assert len(sec_out.items[1].text) <= budget
                m_next = re.search(r"Next: offset=(\d+)", sec_out.items[1].text)
                if m_next:
                    cont_out = await analyst_tools._read_doc(
                        None,
                        None,
                        analyst_tools.ReadDocArgs(doc=slug, section=sec.anchor, offset=int(m_next.group(1))),
                        ctx,
                    )
                    assert cont_out.error is None, (slug, sec.anchor, "cont", cont_out.error)
                    cont_rendered = analyst_context.render_tool_result(
                        "Result of read_doc", cont_out.items, privacy, max_chars=min_cap,
                    )
                    assert cont_rendered.cut == 0, (slug, sec.anchor, "cont", cont_rendered.cut)

    run(scenario())
