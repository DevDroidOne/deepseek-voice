from pathlib import Path

import pytest

from app.docs import (
    DocError, DocStore, chunk_pages, extract_pages, format_doc_context,
)


def test_extract_and_chunk_text(tmp_path: Path):
    f = tmp_path / "kinematics.md"
    f.write_text(
        "# Kinematics\n\n"
        "Velocity is the rate of change of position with respect to time.\n\n"
        "Acceleration is the rate of change of velocity with respect to time.\n\n"
        "Newton's second law says that the net force on an object equals its mass times acceleration.\n",
        encoding="utf-8",
    )
    title, pages, empty = extract_pages(f)
    assert title == "kinematics"
    assert len(pages) == 1 and empty == 0
    chunks = chunk_pages(pages)
    assert chunks and all(c["page"] == 1 for c in chunks)


def test_docstore_add_retrieve_remove(tmp_path: Path):
    notes = tmp_path / "mechanics_notes.md"
    notes.write_text(
        "Newton's second law states that force equals mass times acceleration.\n\n"
        "Kinetic energy is one half m v squared, and work is force times displacement.\n\n"
        "Momentum is mass times velocity and is conserved in a closed system.\n",
        encoding="utf-8",
    )
    store = DocStore(library_path=tmp_path / "library.json", files_dir=tmp_path / "files")
    meta = store.add_document(notes)
    assert meta["chunks"] >= 1
    assert store.has_docs
    assert (tmp_path / "files" / f"{meta['id']}.md").is_file()

    hits = store.retrieve("What is Newton's second law?", top_k=2)
    assert hits
    assert "force equals mass times acceleration" in hits[0].text
    assert "mechanics notes" in hits[0].doc_title

    hits2 = store.retrieve("What is kinetic energy?", top_k=2)
    assert hits2 and "one half m v squared" in hits2[0].text

    assert store.remove_doc(meta["id"]) is True
    assert not store.has_docs
    assert store.retrieve("Newton") == []
    assert not (tmp_path / "files" / f"{meta['id']}.md").exists()


def test_docstore_persists_across_instances(tmp_path: Path):
    f = tmp_path / "waves.txt"
    f.write_text("The frequency of a wave times its wavelength equals the wave speed.", encoding="utf-8")
    lib, files = tmp_path / "lib.json", tmp_path / "files"
    s1 = DocStore(library_path=lib, files_dir=files)
    meta = s1.add_document(f)
    s2 = DocStore(library_path=lib, files_dir=files)
    assert [d["id"] for d in s2.list_docs()] == [meta["id"]]
    assert s2.retrieve("frequency wavelength speed", top_k=1)


def test_doc_errors(tmp_path: Path):
    store = DocStore(library_path=tmp_path / "lib.json", files_dir=tmp_path / "files")
    with pytest.raises(DocError):
        store.add_document(tmp_path / "missing.md")
    bad = tmp_path / "image.png"
    bad.write_bytes(b"not a doc")
    with pytest.raises(DocError):
        store.add_document(bad)
    empty = tmp_path / "empty.txt"
    empty.write_text("\n\n  \n", encoding="utf-8")
    with pytest.raises(DocError):
        store.add_document(empty)


def test_format_context_includes_citations():
    from app.docs import RetrievedChunk
    chunks = [
        RetrievedChunk("d1", "University Physics", 42, "Force equals mass times acceleration.", 3.2, 0),
        RetrievedChunk("d2", "Waves Notes", 3, "Frequency times wavelength is speed.", 1.1, 2),
    ]
    ctx = format_doc_context(chunks, max_chars=500)
    assert "University Physics, p. 42" in ctx
    assert "Waves Notes, p. 3" in ctx
    assert "Force equals mass times acceleration." in ctx
