"""Tests for dataset note attachments, shared library, PDF ingestion, and doc_text paging."""
from __future__ import annotations

import io
import re

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import func, select

from backend.models.note_attachments import DatasetLibraryAttachment, NoteAttachment
from backend.services import doc_text, note_attachments_service as svc
from backend.tests.conftest import API, api_env, run, wait_for_job


def _make_pdf_bytes(pages: list[str], *, password: str | None = None) -> bytes:
    """Build a real, minimal PDF in memory using pypdf with selectable Helvetica text."""
    writer = PdfWriter()
    for text in pages:
        page = writer.add_blank_page(width=612, height=792)
        if text:
            font = DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            })
            font_ref = writer._add_object(font)
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
            })
            lines = text.splitlines() or [text]
            ops = ["BT", "/F1 12 Tf", "72 720 Td", "14 TL"]
            for idx, line in enumerate(lines):
                escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
                ops.append(f"({escaped}) Tj" if idx == 0 else f"T* ({escaped}) Tj")
            ops.append("ET")
            stream = DecodedStreamObject()
            stream.set_data("\n".join(ops).encode("latin-1"))
            stream_ref = writer._add_object(stream)
            page[NameObject("/Contents")] = stream_ref
    if password is not None:
        writer.encrypt(password)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_paste_crud_edit_slug_and_validation(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("notes-ds")
            other = await env.create_dataset("other-ds")
            base = f"{API}/datasets/{ds['id']}/attachments"

            # Empty list initially.
            r = await env.client.get(base)
            assert r.status_code == 200 and r.json()["items"] == []

            # Paste markdown with CRLF normalization.
            r1 = await env.client.post(base, json={
                "title": "Style Guide (v1)",
                "content": "# Style Guide\r\n\r\nKeep film grain intact.\r\n",
                "format": "md",
                "summary": "Core aesthetic rules",
            })
            assert r1.status_code == 201, r1.text
            d1 = r1.json()
            assert d1["scope"] == "dataset"
            assert d1["slug"] == "style-guide-v1"
            assert d1["effective_slug"] == "style-guide-v1"
            assert d1["filename"] is None
            assert d1["format"] == "md"
            assert d1["summary"] == "Core aesthetic rules"
            assert d1["content"] == "# Style Guide\n\nKeep film grain intact."
            assert d1["char_count"] == len(d1["content"])
            assert d1["created_at"].endswith("+00:00")
            assert d1["updated_at"].endswith("+00:00")

            # Duplicate title in same dataset gets unique suffixed slug.
            r2 = await env.client.post(base, json={
                "title": "Style Guide (v1)",
                "content": "Second doc body.",
                "format": "txt",
            })
            assert r2.status_code == 201
            d2 = r2.json()
            assert d2["slug"] == "style-guide-v1-2"

            # Listing omits `content` (deferred column) and sorts deterministically.
            listed = (await env.client.get(base)).json()["items"]
            assert [i["id"] for i in listed] == [d1["id"], d2["id"]]
            assert "content" not in listed[0]

            # GET detail returns content; cross-dataset GET/PATCH/DELETE return 404.
            got = await env.client.get(f"{base}/{d1['id']}")
            assert got.status_code == 200 and got.json()["content"] == d1["content"]
            other_base = f"{API}/datasets/{other['id']}/attachments"
            assert (await env.client.get(f"{other_base}/{d1['id']}")).status_code == 404
            assert (await env.client.patch(f"{other_base}/{d1['id']}", json={"title": "Nope"})).status_code == 404
            assert (await env.client.delete(f"{other_base}/{d1['id']}")).status_code == 404

            # Edit title, summary, and content -> recomputes slug and char_count,
            # trims leading/trailing blank lines, and preserves leading indentation on line 1.
            patched = await env.client.patch(f"{base}/{d1['id']}", json={
                "title": "Revised Style Spec",
                "summary": "Updated summary",
                "content": "\n\n  Line 1\r\nLine 2\r\n\n",
            })
            assert patched.status_code == 200, patched.text
            p = patched.json()
            assert p["title"] == "Revised Style Spec"
            assert p["slug"] == "revised-style-spec"
            assert p["summary"] == "Updated summary"
            assert p["content"] == "  Line 1\nLine 2"
            assert p["char_count"] == len("  Line 1\nLine 2")

            # Reject blank title/content, NUL bytes, and unsupported format.
            assert (await env.client.post(base, json={"title": "   ", "content": "ok"})).status_code == 422
            assert (await env.client.post(base, json={"title": "ok", "content": "   "})).status_code == 422
            assert (await env.client.post(base, json={"title": "ok", "content": "a\x00b"})).status_code == 400
            assert (await env.client.post(base, json={"title": "ok", "content": "hi", "format": "pdf"})).status_code == 422

            # Delete private doc.
            assert (await env.client.delete(f"{base}/{d2['id']}")).status_code == 204
            assert [i["id"] for i in (await env.client.get(base)).json()["items"]] == [d1["id"]]

    run(scenario())


def test_uploads_text_yaml_pdf_and_rejections(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("upload-ds")
            upload_url = f"{API}/datasets/{ds['id']}/attachments/upload"

            # 1. Markdown upload with Windows host path -> filename sanitized to basename only.
            r_md = await env.client.post(
                upload_url,
                files={"file": (r"C:\Users\Alice\docs\trigger_guide.md", b"\xef\xbb\xbf# Guide\r\n\r\nUse zxc.\r\n", "text/markdown")},
                data={"summary": "Trigger words"},
            )
            assert r_md.status_code == 201, r_md.text
            md = r_md.json()
            assert md["filename"] == "trigger_guide.md"
            assert md["title"] == "trigger guide"
            assert md["format"] == "md"
            assert md["content"] == "# Guide\n\nUse zxc."

            # 2. Plain text upload using Windows-1252 fallback (smart quote 0x93 / em-dash 0x97).
            r_txt = await env.client.post(
                upload_url,
                files={"file": ("/etc/secret/notes.txt", b"Caf\xe9 \x97 ready", "text/plain")},
                data={"title": "Cafe Notes"},
            )
            assert r_txt.status_code == 201, r_txt.text
            txt = r_txt.json()
            assert txt["filename"] == "notes.txt"
            assert txt["format"] == "txt"
            assert txt["content"] == "Café — ready"

            # 3. YAML upload preserves `#` comments without treating them as Markdown headings.
            yaml_body = b"# Training Config\n## Optimizer section\nlr: 0.0001\nrank: 16\n"
            r_yaml = await env.client.post(
                upload_url,
                files={"file": ("config.yml", yaml_body, "application/x-yaml")},
                data={"title": "LoRA Config"},
            )
            assert r_yaml.status_code == 201, r_yaml.text
            assert r_yaml.json()["format"] == "yaml"
            assert "## Optimizer section" in r_yaml.json()["content"]

            # 4. Multi-page PDF upload extracts text across pages.
            pdf_bytes = _make_pdf_bytes([
                "Page one alpha specification details.\n" + ("Line A detail text. " * 25),
                "Page two beta calibration parameters.\n" + ("Line B detail text. " * 25),
            ])
            r_pdf = await env.client.post(
                upload_url,
                files={"file": ("spec_sheet.pdf", pdf_bytes, "application/pdf")},
                data={"title": "Spec Sheet PDF"},
            )
            assert r_pdf.status_code == 201, r_pdf.text
            pdf_doc = r_pdf.json()
            assert pdf_doc["format"] == "pdf"
            assert pdf_doc["filename"] == "spec_sheet.pdf"
            assert "Page one alpha specification details" in pdf_doc["content"]
            assert "Page two beta calibration parameters" in pdf_doc["content"]
            assert "--- Page 1 ---" in pdf_doc["content"]
            assert "--- Page 2 ---" in pdf_doc["content"]

            # 5. Rejections: empty, corrupt PDF, image-only PDF, encrypted PDF, NUL bytes, bad ext, invalid encoding.
            r_empty = await env.client.post(upload_url, files={"file": ("empty.txt", b"   \n", "text/plain")})
            assert r_empty.status_code == 422

            r_zero = await env.client.post(upload_url, files={"file": ("zero.pdf", b"", "application/pdf")})
            assert r_zero.status_code == 422

            r_corrupt = await env.client.post(
                upload_url,
                files={"file": ("broken.pdf", b"%PDF-1.4\nnot valid pdf content at all", "application/pdf")},
            )
            assert r_corrupt.status_code in (400, 422)

            img_only_pdf = _make_pdf_bytes([""])
            r_img_only = await env.client.post(
                upload_url,
                files={"file": ("scan.pdf", img_only_pdf, "application/pdf")},
            )
            assert r_img_only.status_code == 422
            assert "selectable text" in r_img_only.json()["detail"].lower()

            enc_pdf = _make_pdf_bytes(["Secret text"], password="hunter2")
            r_enc = await env.client.post(
                upload_url,
                files={"file": ("locked.pdf", enc_pdf, "application/pdf")},
            )
            assert r_enc.status_code in (400, 422)

            r_nul = await env.client.post(
                upload_url,
                files={"file": ("bin.txt", b"hello\x00world", "text/plain")},
            )
            assert r_nul.status_code == 400

            # 0x81 is undefined in both UTF-8 and cp1252.
            r_bad_enc = await env.client.post(
                upload_url,
                files={"file": ("bad.txt", b"\x81\x8d\x8f", "text/plain")},
            )
            assert r_bad_enc.status_code == 400

            r_ext = await env.client.post(
                upload_url,
                files={"file": ("photo.png", b"\x89PNG\r\n", "image/png")},
            )
            assert r_ext.status_code == 400

            # 6. Oversized upload (> MAX_UPLOAD_BYTES) returns 413.
            monkeypatch.setattr(svc, "MAX_UPLOAD_BYTES", 512)
            r_big = await env.client.post(
                upload_url,
                files={"file": ("huge.txt", b"x" * 600, "text/plain")},
            )
            assert r_big.status_code == 413

    run(scenario())


def test_shared_library_live_links_disambiguation_and_cascade(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds1 = await env.create_dataset("ds-one")
            ds2 = await env.create_dataset("ds-two")
            lib_url = f"{API}/note-attachments/library"

            # Create shared library doc (paste) + uploaded library doc.
            lib1 = (await env.client.post(lib_url, json={
                "title": "Style Guide",
                "content": "Shared house style v1.",
                "format": "md",
                "summary": "Global style rules",
            })).json()
            assert lib1["scope"] == "library" and lib1["dataset_id"] is None
            assert lib1["linked_dataset_count"] == 0 and lib1["linked"] is False

            r_lib_up = await env.client.post(
                f"{lib_url}/upload",
                files={"file": ("glossary.txt", b"bokeh: soft background blur", "text/plain")},
            )
            assert r_lib_up.status_code == 201
            lib2 = r_lib_up.json()
            assert lib2["scope"] == "library" and lib2["filename"] == "glossary.txt"

            # Check has_dataset_attachments before any attach/link.
            async with env.Session() as db:
                assert await svc.has_dataset_attachments(db, ds1["id"]) is False

            # Link lib1 to both ds1 and ds2 (idempotent on repeat).
            link1 = await env.client.post(f"{API}/datasets/{ds1['id']}/attachments/library/{lib1['id']}")
            assert link1.status_code == 200
            assert link1.json()["linked_dataset_count"] == 1 and link1.json()["linked"] is True
            link1_again = await env.client.post(f"{API}/datasets/{ds1['id']}/attachments/library/{lib1['id']}")
            assert link1_again.status_code == 200 and link1_again.json()["linked_dataset_count"] == 1

            link2 = await env.client.post(f"{API}/datasets/{ds2['id']}/attachments/library/{lib1['id']}")
            assert link2.status_code == 200 and link2.json()["linked_dataset_count"] == 2

            async with env.Session() as db:
                assert await svc.has_dataset_attachments(db, ds1["id"]) is True

            # Library listing with dataset_id marks linked status accurately.
            lib_for_ds1 = {
                i["id"]: i
                for i in (await env.client.get(lib_url, params={"dataset_id": ds1["id"]})).json()["items"]
            }
            assert lib_for_ds1[lib1["id"]]["linked"] is True
            assert lib_for_ds1[lib1["id"]]["linked_dataset_count"] == 2
            assert lib_for_ds1[lib2["id"]]["linked"] is False

            # Unlinked library doc is 404 via dataset detail route; linked library doc returns detail.
            assert (await env.client.get(f"{API}/datasets/{ds1['id']}/attachments/{lib2['id']}")).status_code == 404
            det = await env.client.get(f"{API}/datasets/{ds1['id']}/attachments/{lib1['id']}")
            assert det.status_code == 200 and det.json()["content"] == "Shared house style v1."

            # Live edit on library doc reflects immediately on linked datasets.
            upd = await env.client.patch(f"{lib_url}/{lib1['id']}", json={"content": "Shared house style v2!"})
            assert upd.status_code == 200 and upd.json()["linked_dataset_count"] == 2
            det2 = await env.client.get(f"{API}/datasets/{ds2['id']}/attachments/{lib1['id']}")
            assert det2.status_code == 200 and det2.json()["content"] == "Shared house style v2!"

            # Cannot PATCH/DELETE a library doc via the dataset-private endpoint.
            assert (await env.client.patch(
                f"{API}/datasets/{ds1['id']}/attachments/{lib1['id']}", json={"title": "Hijack"},
            )).status_code == 404
            assert (await env.client.delete(
                f"{API}/datasets/{ds1['id']}/attachments/{lib1['id']}"
            )).status_code == 404

            # Private doc with colliding slug ("style-guide") comes first and disambiguates library doc.
            priv = (await env.client.post(f"{API}/datasets/{ds1['id']}/attachments", json={
                "title": "Style Guide",
                "content": "Dataset-private override.",
            })).json()
            ds1_items = (await env.client.get(f"{API}/datasets/{ds1['id']}/attachments")).json()["items"]
            assert [i["scope"] for i in ds1_items] == ["dataset", "library"]
            assert [i["effective_slug"] for i in ds1_items] == ["style-guide", "lib-style-guide"]

            # Cannot link a dataset-private doc to another dataset.
            bad_link = await env.client.post(f"{API}/datasets/{ds2['id']}/attachments/library/{priv['id']}")
            assert bad_link.status_code == 400

            # Unlink from ds2 decrements linked_dataset_count.
            assert (await env.client.delete(f"{API}/datasets/{ds2['id']}/attachments/library/{lib1['id']}")).status_code == 204
            lib1_after = (await env.client.get(f"{lib_url}/{lib1['id']}")).json()
            assert lib1_after["linked_dataset_count"] == 1

            # Delete ds1 -> private attachment + ds1's link cascade away, library doc SURVIVES!
            assert (await env.client.delete(f"{API}/datasets/{ds1['id']}")).status_code == 204
            async with env.Session() as db:
                assert await db.get(NoteAttachment, priv["id"]) is None
                assert await db.get(NoteAttachment, lib1["id"]) is not None
                assert await db.scalar(select(func.count()).select_from(DatasetLibraryAttachment)) == 0
            lib1_survives = (await env.client.get(f"{lib_url}/{lib1['id']}")).json()
            assert lib1_survives["linked_dataset_count"] == 0

            # Deleting library doc removes it cleanly.
            assert (await env.client.delete(f"{lib_url}/{lib1['id']}")).status_code == 204
            assert (await env.client.get(f"{lib_url}/{lib1['id']}")).status_code == 404

    run(scenario())


def test_duplicate_dataset_does_not_copy_attachments_or_links(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            src = await env.create_dataset("dup-src")
            await env.client.post(f"{API}/datasets/{src['id']}/attachments", json={
                "title": "Private Spec",
                "content": "Private to src.",
            })
            lib = (await env.client.post(f"{API}/note-attachments/library", json={
                "title": "Shared Ref",
                "content": "Linked to src.",
            })).json()
            await env.client.post(f"{API}/datasets/{src['id']}/attachments/library/{lib['id']}")

            r = await env.client.post(f"{API}/datasets/{src['id']}/duplicate", json={"new_name": "dup-copy"})
            assert r.status_code in (200, 202), r.text
            if "job_id" in r.json():
                assert (await wait_for_job(env, r.json()["job_id"], timeout=60))["status"] == "completed"

            copy = next(d for d in (await env.client.get(f"{API}/datasets/")).json() if d["name"] == "dup-copy")
            assert (await env.client.get(f"{API}/datasets/{copy['id']}/attachments")).json()["items"] == []
            lib_after = (await env.client.get(f"{API}/note-attachments/library/{lib['id']}")).json()
            assert lib_after["linked_dataset_count"] == 1

    run(scenario())


def test_search_and_read_attachments_markdown_and_headingless_paging(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("search-ds")
            base = f"{API}/datasets/{ds['id']}/attachments"

            # 1. Long Markdown doc with sections (outline + section read).
            long_sec_body = "Detailed lighting instruction for backlit portraits. " * 45
            md_doc = (await env.client.post(base, json={
                "title": "Captioning Playbook",
                "content": (
                    "# Captioning Playbook\n\n"
                    "Intro overview for this character dataset.\n\n"
                    "## Lighting Rules\n\n"
                    f"{long_sec_body}\n\n"
                    "## Tagging Policy\n\n"
                    "Never use artist names or quality tags like masterpiece.\n"
                    + ("Extra policy guidance line.\n" * 80)
                ),
                "format": "md",
            })).json()

            # 2. Multi-page PDF (> FULL_DOC_AUTO_LIMIT) -> headingless direct offset paging.
            pdf_bytes = _make_pdf_bytes([
                f"Page {i} telemetry notes. " + (f"Signal batch {i} calibration step. " * 22)
                for i in range(1, 7)
            ])
            pdf_doc = (await env.client.post(
                f"{base}/upload",
                files={"file": ("calibration.pdf", pdf_bytes, "application/pdf")},
                data={"title": "Calibration Manual"},
            )).json()
            assert pdf_doc["char_count"] > doc_text.FULL_DOC_AUTO_LIMIT

            # 3. YAML doc with `##` comment lines -> NOT parsed as Markdown headings.
            yaml_doc = (await env.client.post(base, json={
                "title": "Trainer YAML",
                "content": "# Top comment\n## Not A Markdown Section\nlr: 1e-4\noptimizer: adamw8bit\n",
                "format": "yaml",
            })).json()

            async with env.Session() as db:
                # Search across all attachments finds Markdown sections and non-Markdown bodies.
                res_hits = await svc.search_dataset_attachments(db, ds["id"], "backlit portraits")
                assert res_hits.ok and res_hits.hits and res_hits.hits[0].doc_slug == "captioning-playbook"
                assert res_hits.hits[0].anchor == "lighting-rules"

                yaml_res = await svc.search_dataset_attachments(db, ds["id"], "adamw8bit")
                assert yaml_res.ok and yaml_res.hits and yaml_res.hits[0].doc_slug == "trainer-yaml"
                assert yaml_res.hits[0].anchor is None  # YAML comments never become Markdown anchors

                # Narrow search to one doc; unknown doc returns ok=False with error message.
                scoped = await svc.search_dataset_attachments(
                    db, ds["id"], "calibration", doc="Calibration Manual",
                )
                assert scoped.ok and scoped.hits and all(h.doc_slug == "calibration-manual" for h in scoped.hits)
                miss_doc = await svc.search_dataset_attachments(db, ds["id"], "calibration", doc="nonexistent")
                assert not miss_doc.ok and "Unknown attachment" in (miss_doc.error or "")

                # Read Markdown doc: long -> outline, section -> section text, lookup by title & id.
                r_out = await svc.read_dataset_attachment(db, ds["id"], "captioning-playbook")
                assert r_out.ok and r_out.mode == "outline"
                assert "lighting-rules" in r_out.content
                assert 'read_attachment(doc="captioning-playbook"' in r_out.content

                r_by_title = await svc.read_dataset_attachment(
                    db, ds["id"], "CAPTIONING PLAYBOOK", section="tagging-policy",
                )
                assert r_by_title.ok and r_by_title.mode == "section"
                assert "Never use artist names" in r_by_title.content

                r_by_id = await svc.read_dataset_attachment(db, ds["id"], yaml_doc["id"])
                assert r_by_id.ok and r_by_id.mode == "full"
                assert "optimizer: adamw8bit" in r_by_id.content

                # Miss returns difflib suggestion.
                r_miss = await svc.read_dataset_attachment(db, ds["id"], "captioning-playbok")
                assert not r_miss.ok and "captioning-playbook" in r_miss.suggestions

                # Heading-free multi-page PDF pages directly with section=None and varying max_chars!
                offset = 0
                caps = (1200, 1800, 1000, 1500)
                chunks: list[str] = []
                step = 0
                while True:
                    cap = caps[step % len(caps)]
                    res = await svc.read_dataset_attachment(
                        db, ds["id"], pdf_doc["effective_slug"], section=None, offset=offset, max_chars=cap,
                    )
                    assert res.ok, (offset, cap, res.error)
                    assert res.mode == "paged"
                    assert len(res.content) <= cap
                    body_only = re.sub(r"\n\nChars \d+[–-]\d+ of \d+.*$", "", res.content, flags=re.S)
                    chunks.append(body_only)
                    if res.next_offset is None:
                        assert "(end of document)." in res.content
                        break
                    assert f"Next: offset={res.next_offset}" in res.content
                    assert f'read_attachment(doc="{pdf_doc["effective_slug"]}", offset={res.next_offset})' in res.content
                    assert res.next_offset > offset
                    offset = res.next_offset
                    step += 1
                    assert step < 30

                assert step >= 2
                joined = " ".join("\n".join(chunks).split())
                assert "Page 1 telemetry notes" in joined
                assert "Page 6 telemetry notes" in joined
                assert joined == " ".join(pdf_doc["content"].split())

                # Out-of-range offset returns clean error.
                r_oob = await svc.read_dataset_attachment(
                    db, ds["id"], pdf_doc["effective_slug"], section=None, offset=999_999,
                )
                assert not r_oob.ok and "out of range" in (r_oob.error or "")

                # Keep unused md_doc variable verified.
                assert md_doc["slug"] == "captioning-playbook"

    run(scenario())


def test_review_regressions_pdf_encoding_yaml_chapters_outlines_and_windowed_search(tmp_path, monkeypatch):
    """Regressions for review findings 1, 3, 5, 8, 9, 10, 11, 15, and 16."""
    import asyncio
    import time
    from pypdf.errors import DependencyError

    def _make_encrypted_pdf(text: str, *, user_pw: str, owner_pw: str, algorithm: str) -> bytes:
        writer = PdfWriter()
        page = writer.add_blank_page(width=612, height=792)
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)}),
        })
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1"))
        page[NameObject("/Contents")] = writer._add_object(stream)
        writer.encrypt(user_password=user_pw, owner_password=owner_pw, algorithm=algorithm)
        buf = io.BytesIO()
        writer.write(buf)
        return buf.getvalue()

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("reg-ds")
            base = f"{API}/datasets/{ds['id']}/attachments"
            upload = f"{base}/upload"

            # Finding 3: owner-only RC4 and AES PDFs open cleanly via empty password; user-pw PDFs 422.
            for alg in ("RC4-128", "AES-256"):
                owner_pdf = _make_encrypted_pdf(f"Owner only {alg}", user_pw="", owner_pw="secret", algorithm=alg)
                r_ok = await env.client.post(upload, files={"file": (f"owner_{alg}.pdf", owner_pdf, "application/pdf")})
                assert r_ok.status_code == 201, (alg, r_ok.status_code, r_ok.text)
                assert f"Owner only {alg}" in r_ok.json()["content"]

                user_pdf = _make_encrypted_pdf(f"Locked {alg}", user_pw="openme", owner_pw="secret", algorithm=alg)
                r_lock = await env.client.post(upload, files={"file": (f"locked_{alg}.pdf", user_pdf, "application/pdf")})
                assert r_lock.status_code == 422, (alg, r_lock.status_code, r_lock.text)

            # Finding 3: missing cryptography DependencyError -> 422 (never 500); AttributeError -> 400.
            def _raise_dep(_raw):
                raise DependencyError("cryptography>=3.1 is required")

            def _raise_attr(_raw):
                raise AttributeError("broken xref")

            import pypdf
            with monkeypatch.context() as mp:
                mp.setattr(pypdf, "PdfReader", _raise_dep)
                r_dep = await env.client.post(upload, files={"file": ("aes.pdf", b"%PDF-1.7", "application/pdf")})
                assert r_dep.status_code == 422 and "AES" in r_dep.json()["detail"]

            with monkeypatch.context() as mp:
                mp.setattr(pypdf, "PdfReader", _raise_attr)
                r_attr = await env.client.post(upload, files={"file": ("bad.pdf", b"%PDF-1.7", "application/pdf")})
                assert r_attr.status_code == 400

            # Finding 3: lone UTF-16 surrogates and NUL bytes from PDF extraction are dropped cleanly.
            with monkeypatch.context() as mp:
                mp.setattr(svc, "_extract_pdf_text_sync", lambda _raw: "math \ud835 text")
                r_sur = await env.client.post(upload, files={"file": ("math.pdf", b"%PDF-1.4", "application/pdf")})
                assert r_sur.status_code == 201, r_sur.text
                assert r_sur.json()["content"] == "math  text"

            # Finding 15: leading spaces on line 1 preserved (indented YAML).
            r_yml = await env.client.post(base, json={"title": "Indented YAML", "content": "\n  a: 1\n  b: 2\n", "format": "yaml"})
            assert r_yml.status_code == 201 and r_yml.json()["content"] == "  a: 1\n  b: 2"

            # Finding 16: UTF-16 LE & BE BOM text files decode cleanly.
            for enc, name in (("utf-16-le", "win_le.txt"), ("utf-16-be", "win_be.txt")):
                bom = b"\xff\xfe" if enc == "utf-16-le" else b"\xfe\xff"
                r_u16 = await env.client.post(upload, files={"file": (name, bom + "hello guide".encode(enc), "text/plain")})
                assert r_u16.status_code == 201, (enc, r_u16.status_code, r_u16.text)
                assert r_u16.json()["content"] == "hello guide"

            # Finding 5: exact filename lookup works for both search and read.
            r_fn = await env.client.post(upload, files={"file": ("my_rules.md", b"warm light guidance", "text/markdown")})
            assert r_fn.status_code == 201 and r_fn.json()["slug"] == "my-rules"

            # Finding 1: 200-page heading-free doc search points to Page 150 with exact offset.
            pages = [
                f"--- Page {i} ---\nThis page talks about the learning process, item {i}. " + ("Filler camera text. " * 40)
                for i in range(1, 201)
            ]
            pages[149] = "--- Page 150 ---\nFor warmup, set the rate of learning to 3e-5 and keep 200 steps."
            r_man = await env.client.post(base, json={"title": "Training Manual", "content": "\n\n".join(pages), "format": "txt"})
            assert r_man.status_code == 201

            # Finding 8: multi-`#` Markdown chapters create separate sections.
            ch_md = "# Chapter 1\n\n## 1.1 Setup\n\nsetup text\n\n# Chapter 2 Captions\n\nUse short captions. " + ("word " * 900)
            r_ch = await env.client.post(base, json={"title": "Chapters", "content": ch_md, "format": "md"})
            assert r_ch.status_code == 201

            # Finding 10: short title line + huge single line does not return a tiny first page.
            r_long = await env.client.post(base, json={
                "title": "Long Line",
                "content": "A title line here\n" + ("many words without a break " * 400),
                "format": "txt",
            })
            assert r_long.status_code == 201

            # Finding 11: 150-section Markdown outline pages cleanly across offsets.
            secs = "".join(f"## Section number {i} about a topic\n\nText {i}. " + ("word " * 40) + "\n\n" for i in range(150))
            r_many = await env.client.post(base, json={"title": "Many", "content": "# Many\n\nIntro\n\n" + secs, "format": "md"})
            assert r_many.status_code == 201

            async with env.Session() as db:
                # Verify Finding 5 (exact filename)
                fn_s = await svc.search_dataset_attachments(db, ds["id"], "warm", doc="my_rules.md")
                assert fn_s.ok and len(fn_s.hits) == 1
                fn_r = await svc.read_dataset_attachment(db, ds["id"], "my_rules.md")
                assert fn_r.ok and "warm light guidance" in fn_r.content

                # Verify Finding 1 (windowed search + offset jump in 1 read)
                man_s = await svc.search_dataset_attachments(db, ds["id"], "warmup learning rate", doc="training-manual")
                assert man_s.ok and man_s.hits
                top = man_s.hits[0]
                assert top.heading == "Page 150" and top.offset is not None and top.offset > 100_000
                assert "3e-5" in top.excerpt
                man_r = await svc.read_dataset_attachment(db, ds["id"], "training-manual", offset=top.offset)
                assert man_r.ok and "3e-5" in man_r.content

                # Verify Finding 8 (multi-# chapters)
                ch_s = await svc.search_dataset_attachments(db, ds["id"], "short captions", doc="chapters")
                assert ch_s.ok and ch_s.hits and ch_s.hits[0].anchor == "chapter-2-captions"
                ch_o = await svc.read_dataset_attachment(db, ds["id"], "chapters")
                assert ch_o.ok and "Chapter 2 Captions" in ch_o.content

                # Verify Finding 10 (no tiny first page)
                long_r = await svc.read_dataset_attachment(db, ds["id"], "long-line", max_chars=2500)
                assert long_r.ok and long_r.next_offset is not None and long_r.next_offset > 1000

                # Verify Finding 11 (paged outline lists all 150 sections across pages)
                off, seen_all = 0, ""
                for _ in range(10):
                    o_page = await svc.read_dataset_attachment(db, ds["id"], "many", offset=off, max_chars=3000)
                    assert o_page.ok and o_page.mode == "outline"
                    seen_all += "\n" + o_page.content
                    if o_page.next_offset is None:
                        break
                    off = o_page.next_offset
                assert "section-number-0-about-a-topic" in seen_all
                assert "section-number-149-about-a-topic" in seen_all

                # Verify Finding 9 (event loop stays responsive during search)
                worst = 0.0
                stop = False

                async def _tick():
                    nonlocal worst
                    while not stop:
                        t0 = time.perf_counter()
                        await asyncio.sleep(0.01)
                        worst = max(worst, time.perf_counter() - t0)

                tk = asyncio.create_task(_tick())
                await asyncio.sleep(0.02)
                await svc.search_dataset_attachments(db, ds["id"], "warmup learning rate")
                stop = True
                await tk
                assert worst < 0.25

    run(scenario())
