import json
import os
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from youth_research.application.bibliography_lookup import BibliographyLookupService, parse_identifier
from youth_research.application.personal_workbench import PersonalWorkbench
from youth_research.application.task_calendar_service import ValidationError
from youth_research.application.workbench_ui_service import WorkbenchUiService
from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.initializer import initialize_database


@pytest.fixture(autouse=True)
def test_mode(monkeypatch):
    monkeypatch.setenv("YOUTH_RESEARCH_RUN_MODE", "test")


@pytest.fixture
def workspace(tmp_path):
    db = tmp_path / "archive.sqlite"
    user = initialize_database(db).default_user_id
    paths = SimpleNamespace(base_dir=tmp_path, projects_dir=tmp_path / "assets",
                            attachments_dir=tmp_path / "attachments", backup_dir=tmp_path / "backups",
                            settings_dir=tmp_path / "settings")
    if os.name == "nt":
        paths.projects_dir = Path("\\\\?\\" + str(paths.projects_dir))
    service = WorkbenchUiService(ConnectionManager(db), user, paths)
    workbench = PersonalWorkbench(service)
    try:
        yield workbench
    finally:
        workbench.close()


@pytest.mark.parametrize("raw,expected", [
    ("10.1234/Test", ("doi", "10.1234/test")),
    ("https://doi.org/10.1234/a", ("doi", "10.1234/a")),
    ("http://dx.doi.org/10.1234/a", ("doi", "10.1234/a")),
    ("arXiv:2401.01234v2", ("arxiv", "2401.01234v2")),
    ("hep-th/9901001", ("arxiv", "hep-th/9901001")),
    ("https://arxiv.org/pdf/2401.0123.pdf", ("arxiv", "2401.0123")),
    ("https://arxiv.org/abs/2401.0123", ("arxiv", "2401.0123")),
    ("", None), ("10.123/a", None), ("2401.12", None),
])
def test_parse(raw, expected):
    if expected:
        assert parse_identifier(raw) == expected
    else:
        with pytest.raises(ValidationError, match="有效"):
            parse_identifier(raw)


def test_lookup():
    calls = []
    def transport(url, timeout):
        calls.append((url, timeout))
        return 200, json.dumps({"message": {"title": ["Paper"], "author": [
            {"given": "Ada", "family": "Lovelace"}], "abstract": "<jats:p>Summary</jats:p>",
            "created": {"date-parts": [[2024]]}, "DOI": "10.1234/example"}}).encode()

    lookup = BibliographyLookupService(transport)
    assert lookup.lookup("doi:10.1234/example")["requires_confirmation"]
    assert not calls
    result = lookup.lookup("10.1234/example", confirmed=True)
    assert calls == [("https://api.crossref.org/works/10.1234%2Fexample", 15.0)]
    assert (result["title"], result["authors"], result["abstract"], result["publication_year"]) == (
        "Paper", "Ada Lovelace", "Summary", 2024)
    atom = b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Preprint</title><published>2024-01-01</published><author><name>Ada</name></author><summary>Text</summary><id>https://arxiv.org/abs/2401.01234</id></entry></feed>'
    result = BibliographyLookupService(lambda url, timeout: (200, atom)).lookup("2401.01234", confirmed=True)
    assert (result["title"], result["venue"], result["authors"]) == ("Preprint", "arXiv", "Ada")


@pytest.mark.parametrize("identifier,status,body,message", [
    ("10.1234/a", 404, b"", "未找到"),
    ("10.1234/a", 500, b"", "HTTP 500"),
    ("10.1234/a", None, b"", "超时"),
    ("10.1234/a", 200, b"{", "无法解析"),
    ("2401.01234", 200, b"<", "无法解析"),
    ("2401.01234", 200, b'<feed xmlns="http://www.w3.org/2005/Atom"/>', "未找到"),
])
def test_lookup_errors(identifier, status, body, message):
    def transport(url, timeout):
        if status is None:
            raise TimeoutError
        return status, body

    with pytest.raises(ValidationError, match=message):
        BibliographyLookupService(transport).lookup(identifier, confirmed=True)


def test_archive_workflow(workspace, tmp_path, monkeypatch):
    wb = workspace
    project = wb.service.research.create_project(user_id=wb.user, name="Project")
    imported = wb.dispatch("reader/import_identifier", dict(
        identifier="10.1234/example", values={"title": "Paper"}, project_id=project))
    identity = imported["literature_id"]
    assert wb.reader.import_identifier(identifier="doi:10.1234/EXAMPLE", values={})["literature_id"] == identity
    with pytest.raises(ValidationError, match="已存在"):
        wb.reader.import_identifier(identifier="10.1234/example", values={}, duplicate_action="reject")
    with pytest.raises(ValidationError, match="PDF"):
        wb.reader.extract_identifiers(literature_id=identity)
    pdf = tmp_path / "paper.pdf"
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=400)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): DictionaryObject({
            NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })}),
    })
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 12 Tf 20 200 Td (DOI: 10.1234/example arXiv:2401.01234) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(content)
    writer.write(pdf)
    pdf_item = wb.reader.import_pdfs(paths=[str(pdf)], managed_copy=False)
    with wb.manager.transaction() as conn:
        assert conn.execute("SELECT project_id FROM literature_project_links WHERE literature_id=?", (identity,)).fetchone()[0] == project
        pdf_id = conn.execute("SELECT literature_id FROM literature_files").fetchone()[0]
        conn.execute("INSERT INTO reading_notes(id,user_id,literature_id,title,markdown_text,created_at,updated_at) "
                     "VALUES ('note',?,?,'Evidence','Quote','now','now')", (wb.user, identity))
    assert pdf_item
    assert wb.reader.extract_identifiers(literature_id=pdf_id) == {
        "dois": ["10.1234/example"], "arxiv_ids": ["2401.01234"]}
    binary = tmp_path / "asset.bin"
    binary.write_bytes(b"binary-payload")
    asset = wb.service.research.add_asset(legacy_compat=True, user_id=wb.user, project_id=project, name="Asset",
                                          asset_type="data", source_path=binary, storage_mode="managed_copy")
    assert wb.health_check()["ok"]
    private = tmp_path / "private"
    private.mkdir()
    secret = b"api_key=portable-test-secret"
    (private / "provider.dpapi").write_bytes(secret)
    monkeypatch.setattr(wb.service.advisor.key_store, "load", lambda: {"provider": "portable-test-secret"})
    with wb.manager.transaction() as conn:
        conn.execute("UPDATE reading_notes SET markdown_text='Quote portable-test-secret' WHERE id='note'")
    with ZipFile(wb.export_portable_bundle()["path"]) as bundle:
        names = bundle.namelist()
        assert {"README.md", "bibliography/library.bib", "bibliography/library.ris",
                "notes/library.md", "research/projects_and_experiments.json",
                "research/assets_manifest.csv"} <= set(names)
        assert all(not name.lower().endswith((".pdf", ".dpapi")) and "private/" not in name for name in names)
        assert all(secret not in bundle.read(name) and b"portable-test-secret" not in bundle.read(name)
                   and b"binary-payload" not in bundle.read(name) for name in names)
        assert b"Quote" in bundle.read("notes/library.md")
    with wb.manager.transaction() as conn:
        managed = conn.execute("SELECT managed_path FROM research_assets WHERE id=?", (asset,)).fetchone()[0]
        conn.execute("UPDATE literature_items SET is_deleted=1 WHERE id=?", (identity,))
    Path(managed).unlink()
    pdf.write_bytes(b"changed")
    health = wb.health_check()
    assert not health["ok"]
    assert health["assets"]["missing"] == health["literature_files"]["changed"] == 1
    assert health["orphan_records"][0]["id"] == "note"
    assert (Path(__file__).resolve().parents[1] / "VERSION").read_text(encoding="utf-8").strip() == "opentest-V0.1"
