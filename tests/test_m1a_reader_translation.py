"""Offline integration tests against the real SQLite schema and Baidu form adapter."""

import hashlib
import json
import os
import sqlite3
import struct
import zlib
from pathlib import Path
import random
import time
from threading import Event
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    DecodedStreamObject, DictionaryObject, NameObject,
)

from youth_research.application.personal_workbench import PersonalWorkbench
from youth_research.application.task_calendar_service import ValidationError
from youth_research.application.translation_service import (
    EncryptedTranslationSettingsStore, SequentialRateLimiter, TranslationError, TranslationService,
)
from youth_research.application.workbench_ui_service import WorkbenchUiService
from youth_research.flutter_bridge import Bridge
from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.infrastructure.database.initializer import initialize_database

SOURCE = "Synthetic private paragraph."
RESULT = "Synthetic translated paragraph."
SECRET = "offline-secret"


def make_pdf(path, *, mode="text", changed=False, extra_blocks=False):
    if mode == "corrupted":
        path.write_bytes(b"%PDF-invalid")
        return
    writer = PdfWriter()
    font = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    if mode == "font_issue":
        cmap = DecodedStreamObject()
        mapping = "\n".join(f"<{code:02x}> <fffd>" for code in range(32, 127))
        cmap.set_data(f"""begincmap
1 begincodespacerange
<00> <ff>
endcodespacerange
95 beginbfchar
{mapping}
endbfchar
endcmap""".encode())
        font.get_object()[NameObject("/ToUnicode")] = writer._add_object(cmap)
    for lines in (
        ("Introduction", SOURCE, "x = 42 + 5"),
        ("References", "[1] Synthetic citation." + (" Change." if changed else "")),
    ):
        if extra_blocks:
            lines = ("Repeated header", "Figure 1 caption", "Table 1 data", *lines)
        page = writer.add_blank_page(width=300, height=300)
        if mode != "no_text":
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
            })
            stream = DecodedStreamObject()
            commands = " ".join(f"0 -18 Td ({line}) Tj" for line in lines)
            stream.set_data(f"BT /F1 12 Tf 20 260 Td {commands} ET".encode())
            page[NameObject("/Contents")] = writer._add_object(stream)
    if mode == "encrypted":
        writer.encrypt("synthetic-password")
    writer.write(path)


class OfflineProtector:
    def protect(self, data):
        return data

    def unprotect(self, data):
        return data


@pytest.fixture
def archive(tmp_path):
    db = tmp_path / "archive.sqlite"
    user = initialize_database(db).default_user_id
    manager = ConnectionManager(db)
    paths = SimpleNamespace(base_dir=tmp_path, projects_dir=tmp_path / "projects",
                            attachments_dir=tmp_path / "attachments",
                            backup_dir=tmp_path / "backup", settings_dir=tmp_path / "settings")
    app = WorkbenchUiService(manager, user, paths)
    calls = []
    control = SimpleNamespace(fail=set(), block_at=0, entered=Event(), release=Event())

    def transport(url, body, headers, timeout):
        query = parse_qs(body.decode())["q"][0]
        calls.append(query)
        if len(calls) == control.block_at:
            control.entered.set()
            assert control.release.wait(5)
        if query in control.fail:
            raise OSError(f"{SOURCE} {RESULT} {SECRET}")
        return {"trans_result": [{"dst": RESULT}]}

    clock = [0.0]

    def advance(seconds):
        clock[0] += seconds

    translation = TranslationService(
        EncryptedTranslationSettingsStore(tmp_path / "keys", protector=OfflineProtector()),
        transport=transport, limiter=SequentialRateLimiter(clock=lambda: clock[0], sleep=advance),
    )
    translation.save_settings({"appid": "123456789", "secret": SECRET})
    workbench = PersonalWorkbench(app, translation=translation,
                                  internal_translation=lambda text, source, target: RESULT)
    path = tmp_path / "original.pdf"
    make_pdf(path)
    imported = app.research_workspace.import_pdf(user_id=user, path=path, storage_mode="reference")
    literature = imported["literature_id"]
    yield SimpleNamespace(workbench=workbench, app=app, manager=manager, user=user,
                          literature=literature, path=path, calls=calls, control=control)
    control.release.set()
    workbench.close()
    workbench.full_translation.executor.shutdown(wait=True)


def wait_for(archive, task_id, expected):
    translation = archive.workbench.full_translation
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        task = translation.status(task_id=task_id, refresh=False)
        with translation.lock:
            active = task_id in translation.active
        if not active and task["status"] == expected:
            return task
        time.sleep(.01)
    pytest.fail(f"Expected {expected}, received {task['status']}")


@pytest.mark.parametrize("mode", ["text", "no_text", "corrupted", "encrypted", "font_issue"])
def test_pdf_structure(archive, mode):
    make_pdf(archive.path, mode=mode)
    original = hashlib.sha256(archive.path.read_bytes()).hexdigest()
    dispatch = archive.workbench.dispatch
    request = {"literature_id": archive.literature}
    structure = dispatch("reader/structure_inspect", request)
    assert structure["text_layer_status"] == mode
    assert structure["file_checksum_sha256"] == original
    assert hashlib.sha256(archive.path.read_bytes()).hexdigest() == original
    assert dispatch("reader/structure_inspect", request)["id"] == structure["id"]
    if mode == "text":
        assert {b["block_type"] for b in structure["blocks"]} == {"heading", "paragraph", "formula", "reference"}
        formula, = (b for b in structure["blocks"] if b["block_type"] == "formula")
        assert formula["source_text"] == "x = 42 + 5" and formula["uncertain"]
    elif mode != "font_issue":
        with pytest.raises(ValidationError):
            dispatch("reader/translation_prepare", request)


def test_partial_retry_cache_and_expiry(archive, caplog, monkeypatch):
    dispatch = archive.workbench.dispatch
    request = {"literature_id": archive.literature, "scope_type": "page_range", "page_from": 1, "page_to": 2}
    with pytest.raises(ValidationError, match="页码"):
        dispatch("reader/translation_prepare", {**request, "page_to": 3})
    task = dispatch("reader/translation_prepare", request)
    task_id = task["id"]
    assert task["total_segments"] == 4
    assert task["total_chars"] == sum(map(len, ["Introduction", SOURCE, "x = 42 + 5", "References"]))
    with pytest.raises(ValidationError, match="确认"):
        dispatch("reader/translation_start", {"task_id": task_id, "confirmed": False})
    assert not archive.calls

    archive.control.fail.add(SOURCE)
    dispatch("reader/translation_start", {"task_id": task_id, "confirmed": True})
    failed = wait_for(archive, task_id, "partial")
    assert (failed["completed_segments"], failed["failed_segments"], failed["error_code"]) == (3, 1, "needs_check")
    assert all(value not in caplog.text + (failed["error_message"] or "") for value in (SOURCE, RESULT, SECRET))
    archive.control.fail.clear()
    dispatch("reader/translation_retry", {"task_id": task_id})
    assert wait_for(archive, task_id, "completed")["completed_segments"] == 4
    assert archive.calls.count(SOURCE) == 2
    assert len(archive.calls) == 5

    view = dispatch("reader/translation_view", {"literature_id": archive.literature, "task_id": task_id})
    assert len(view["pairs"]) == 5
    assert sum(item["segment"] is None for item in view["pairs"]) == 1
    segment = view["pairs"][0]["segment"]
    assert dispatch("reader/translation_report", {"segment_id": segment["id"], "reason_type": "terminology"})["id"]

    cases = [{}, {"target_lang": "en"}, {}, {}]
    for index, options in enumerate(cases):
        if index == 2:
            monkeypatch.setattr("youth_research.application.pdf_structure_service.PARSER_VERSION", "test-v2")
        if index == 3:
            make_pdf(archive.path, changed=True)
        fresh = dispatch("reader/translation_prepare", {**request, **options})
        dispatch("reader/translation_start", {"task_id": fresh["id"], "confirmed": True})
        wait_for(archive, fresh["id"], "completed")
        assert len(archive.calls) == 5 + index * 4
    assert dispatch("reader/translation_status", {"task_id": task_id})["status"] == "expired"


@pytest.mark.parametrize("action", ["pause", "cancel"])
def test_cooperative_stop(archive, action):
    dispatch = archive.workbench.dispatch
    archive.control.block_at = 2
    task = dispatch("reader/translation_prepare", {"literature_id": archive.literature})
    identity = task["id"]
    job = dispatch("jobs/start", {"kind": "reader/full_translate",
                                  "params": {"task_id": identity, "confirmed": True}})
    assert job["job_id"] == identity
    assert archive.control.entered.wait(5)
    assert dispatch("reader/translation_status", {"task_id": identity})["completed_segments"] == 1
    assert dispatch("jobs/list", {"job_id": identity})["items"][0]["progress"] == 1
    if action == "cancel":
        dispatch("jobs/cancel", {"job_id": identity})
    else:
        dispatch("reader/translation_pause", {"task_id": identity})
    archive.control.release.set()
    stopped = wait_for(archive, identity, "paused" if action == "pause" else "cancelled")
    assert stopped["completed_segments"] == 2
    assert len(archive.calls) == 2
    if action == "pause":
        dispatch("reader/translation_resume", {"task_id": identity})
        assert wait_for(archive, identity, "completed")["completed_segments"] == 4
        assert len(archive.calls) == 4


def test_quota_and_confidentiality(archive):
    dispatch = archive.workbench.dispatch
    request = {"literature_id": archive.literature}
    with archive.manager.transaction() as conn:
        conn.execute("INSERT INTO translation_quota_usage VALUES (?,?,0,1)",
                     (archive.user, archive.workbench.full_translation._quota(conn)[0]))
    task = dispatch("reader/translation_prepare", request)
    assert task["quota_exceeded"]
    result = dispatch("reader/translation_start", {"task_id": task["id"], "confirmed": True})
    assert result["error_code"] == "quota_exceeded"
    with archive.manager.transaction() as conn:
        conn.execute("UPDATE literature_items SET confidentiality_level='confidential' WHERE id=?",
                     (archive.literature,))
    with pytest.raises(ValidationError, match="机密文献禁止外发"):
        dispatch("reader/translation_prepare", request)
    internal = dispatch("reader/translation_prepare", {**request, "provider": "internal"})
    dispatch("reader/translation_start", {"task_id": internal["id"]})
    wait_for(archive, internal["id"], "completed")
    assert not archive.calls



@pytest.mark.parametrize("kind", ["note", "annotation"])
def test_reader_visibility_isolates_projects(archive, kind):
    app = archive.app
    literature = {"literature_id": archive.literature}
    first = app.research.create_project(user_id=archive.user, name="First", status="active")
    second = app.research.create_project(user_id=archive.user, name="Second", status="active")
    if kind == "note":
        identity = app.save_literature_note(
            **literature, project_id=first, title="Note", markdown_text="Synthetic",
            source_type="translation",
        )
        list_items = app.list_literature_notes
    else:
        identity = app.create_literature_annotation(
            **literature, project_id=first, scope="project",
            annotation_type="highlight", page_index=0,
        )
        list_items = app.list_literature_annotations

    def check(visibility, project, scope):
        for context in (first, second, None):
            rows = list_items(**literature, project_id=context)
            if visibility == "L1" or context == second:
                item, = rows
                assert (item["id"], item["visibility_level"], item["project_id"]) == (
                    identity, visibility, project,
                )
                if kind == "annotation":
                    assert item["scope"] == scope
            else:
                assert rows == []
        for context in (first, second):
            rows = list_items(**literature, project_id=context, include_private=False)
            assert [row["id"] for row in rows] == ([identity] if project == context else [])
        assert [row["id"] for row in list_items(**literature, include_other_projects=True)] == [identity]

    check("L1", None, "global")
    if kind == "note":
        assert list_items(**literature)[0]["source_type"] == "translation"

    dispatch = archive.workbench.dispatch
    request = {"entity_type": kind, "entity_id": identity, "visibility_level": "L2", "project_id": second}
    with pytest.raises(ValidationError, match="确认"):
        dispatch("reader/set_visibility", request)
    with pytest.raises(ValidationError):
        dispatch("reader/set_visibility", {**request, "project_id": "missing", "confirmed": True})
    dispatch("reader/set_visibility", {**request, "confirmed": True})
    check("L2", second, "project")

    if kind == "note":
        app.save_literature_note(
            **literature, note_id=identity, project_id=first, title="Edited", markdown_text="Updated",
        )
        check("L2", second, "project")
        assert list_items(**literature, project_id=second)[0]["title"] == "Edited"

    dispatch("reader/set_visibility", {**request, "visibility_level": "L1"})
    check("L1", None, "global")


def test_translation_view_ignores_unconfirmed_and_abandoned_tasks(archive):
    dispatch = archive.workbench.dispatch
    request = {"literature_id": archive.literature, "provider": "internal"}
    pending = dispatch("reader/translation_prepare", request)
    assert dispatch("reader/translation_view", {"literature_id": archive.literature})["task"] is None
    assert dispatch("reader/translation_cancel", {"task_id": pending["id"]})["status"] == "cancelled"
    assert dispatch("reader/translation_view", {"literature_id": archive.literature})["task"] is None

    completed = dispatch("reader/translation_prepare", request)
    dispatch("reader/translation_start", {"task_id": completed["id"], "confirmed": True})
    wait_for(archive, completed["id"], "completed")
    view_request = {"literature_id": archive.literature}
    before = dispatch("reader/translation_view", view_request)
    assert before["task"]["id"] == completed["id"]
    pending = dispatch("reader/translation_prepare", {**request, "target_lang": "en"})
    assert dispatch("reader/translation_view", view_request) == before
    dispatch("reader/translation_cancel", {"task_id": pending["id"]})
    assert dispatch("reader/translation_view", view_request) == before


def test_translation_quota_reports_injected_and_default_provider_availability(archive):
    action = "reader/translation_quota"
    assert archive.workbench.dispatch(action, {})["internal_available"] is True
    for internal in (None, lambda text, source, target: RESULT):
        bridge = Bridge.__new__(Bridge)
        bridge.service = archive.app
        bridge.translation = None
        bridge.internal_translation = internal
        try:
            quota = bridge.dispatch(f"workbench/{action}", {})
            assert quota["internal_available"] is (internal is not None)
            assert quota["used_chars"] == 0
            assert quota["monthly_limit_chars"] > 0
        finally:
            bridge.personal.close()


def test_recover_interrupted_flags_only_tasks_with_recovered_segments(archive):
    dispatch = archive.workbench.dispatch
    request = {"literature_id": archive.literature}
    interrupted, queued, stale = (
        dispatch("reader/translation_prepare", request)["id"] for _ in range(3)
    )
    with archive.manager.transaction() as conn:
        conn.execute("UPDATE translation_tasks SET status='translating' WHERE id IN (?,?)",
                     (interrupted, stale))
        conn.execute("UPDATE translation_tasks SET status='queued' WHERE id=?", (queued,))
        conn.execute("UPDATE translation_segments SET segment_status='in_flight' WHERE task_id=?",
                     (interrupted,))
        conn.execute(
            "UPDATE translation_segments SET segment_status='completed' WHERE task_id=?",
            (stale,),
        )

    translation = archive.workbench.full_translation
    translation.recover_interrupted()
    recovered = translation.status(task_id=interrupted, refresh=False)
    assert (recovered["status"], recovered["error_code"]) == ("paused", "needs_check")
    assert recovered["failed_segments"] == recovered["total_segments"]
    completed = translation.status(task_id=stale, refresh=False)
    assert completed["status"] == "completed"
    assert completed["completed_segments"] == completed["total_segments"]
    assert completed["failed_segments"] == 0
    clean = translation.status(task_id=queued, refresh=False)
    assert (clean["status"], clean["error_code"]) == ("paused", None)
    translation.resume_task(task_id=queued, confirmed=True)
    wait_for(archive, queued, "completed")


@pytest.mark.parametrize("malformed", ["truncated", "random"])
def test_malformed_pdf_is_corrupted(archive, malformed):
    if malformed == "truncated":
        original = archive.path.read_bytes()
        data = original[:len(original) // 2]
    else:
        data = random.Random(42).randbytes(512)
    archive.path.write_bytes(data)
    structure = archive.workbench.dispatch("reader/structure_inspect", {"literature_id": archive.literature})
    assert structure["text_layer_status"] == "corrupted"
    assert structure["blocks"] == []


def test_translation_report_validates_and_normalizes_comments(archive):
    dispatch = archive.workbench.dispatch
    literature = {"literature_id": archive.literature}
    task = dispatch("reader/translation_prepare", literature)
    view = dispatch("reader/translation_view", {**literature, "task_id": task["id"]})
    segment = view["pairs"][0]["segment"]
    request = {"segment_id": segment["id"], "reason_type": "terminology"}
    for value in (123, [], {}, "x" * 2001):
        with pytest.raises(ValidationError, match="备注"):
            dispatch("reader/translation_report", {**request, "comment_text": value})
    for value, expected in ((None, ""), ("  corrected  ", "corrected"), ("x" * 2000, "x" * 2000)):
        report = dispatch("reader/translation_report", {**request, "comment_text": value})
        with archive.manager.read_connection() as conn:
            row = conn.execute("SELECT comment_text FROM translation_error_reports WHERE id=?",
                               (report["id"],)).fetchone()
        assert row[0] == expected

def test_literature_visibility_downgrade_unlinks_project(archive):
    project = archive.app.research.create_project(user_id=archive.user, name="Shared", status="active")
    workspace = archive.app.research_workspace
    request = dict(entity_type="literature", entity_id=archive.literature, project_id=project)
    dispatch = archive.workbench.dispatch
    dispatch("reader/set_visibility", dict(request, visibility_level="L2", confirmed=True))
    assert [row["id"] for row in workspace.list_literature(user_id=archive.user, project_id=project)] == [
        archive.literature,
    ]
    dispatch("reader/set_visibility", dict(request, visibility_level="L1"))
    assert workspace.list_literature(user_id=archive.user, project_id=project) == []
    with archive.manager.read_connection() as conn:
        assert conn.execute("SELECT 1 FROM literature_project_links WHERE literature_id=?",
                            (archive.literature,)).fetchone() is None


def test_legacy_translation_requires_owned_nonconfidential_literature(archive):
    bridge = Bridge.__new__(Bridge)
    bridge.service = archive.app
    bridge.translation = archive.workbench.full_translation.translation
    bridge.internal_translation = None
    params = {"selected_text": SOURCE, "confirmed": True}
    with archive.manager.transaction() as conn:
        conn.execute("UPDATE literature_items SET confidentiality_level='confidential' WHERE id=?",
                     (archive.literature,))
    try:
        for ids in ({}, {"literature_id": ""}, {"literature_id": archive.literature}):
            with pytest.raises(ValueError):
                bridge.dispatch("literature_translate", {**params, **ids})
        assert archive.calls == []
    finally:
        bridge.personal.close()


@pytest.mark.parametrize("code", ["52003", "54001"])
def test_deterministic_provider_errors_stop_without_charging(archive, code):
    def reject(url, body, headers, timeout):
        archive.calls.append(body)
        raise TranslationError(code)

    service = archive.workbench.full_translation
    service.translation._transport = reject
    task = service.prepare_task(literature_id=archive.literature)
    assert task["total_segments"] == 4
    service.start_task(task_id=task["id"], confirmed=True)
    stopped = wait_for(archive, task["id"], "failed")
    assert (stopped["failed_segments"], stopped["error_code"]) == (1, code)
    assert stopped["error_message"]
    assert len(archive.calls) == 1
    assert service.quota()["used_chars"] == 0


def test_structural_alignment_preserves_split_and_merged_segments(archive):
    service = archive.workbench.full_translation
    service.internal = lambda *_: "Wrapped\ntranslation"
    task = service.prepare_task(literature_id=archive.literature, provider="internal")
    task_id = task["id"]
    service.start_task(task_id=task_id)
    wait_for(archive, task_id, "completed")
    with archive.manager.transaction() as conn:
        split, merge, covered, ordinary = conn.execute(
            "SELECT * FROM translation_segments WHERE task_id=? ORDER BY segment_order", (task_id,),
        ).fetchall()
        indexes = {
            tuple(column[2] for column in conn.execute(f"PRAGMA index_info('{row[1]}')"))
            for row in conn.execute("PRAGMA index_list('translation_segments')") if row[2]
        }
        assert {("task_id", "segment_order"), ("task_id", "block_id", "split_index")} <= indexes
        duplicate = dict(split, id="split-second", segment_order=4, translated_text="Second part")
        insert = (f"INSERT INTO translation_segments ({','.join(duplicate)}) "
                  f"VALUES ({','.join('?' for _ in duplicate)})")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, tuple(duplicate.values()))
        for row in (ordinary, covered, merge):
            conn.execute("UPDATE translation_segments SET segment_order=? WHERE id=?",
                         (row["segment_order"] + 1, row["id"]))
        duplicate.update(segment_order=1, split_index=1)
        conn.execute(insert, tuple(duplicate.values()))
        conn.execute("UPDATE translation_segments SET block_ids_json=? WHERE id=?",
                     (json.dumps([merge["block_id"], covered["block_id"]]), merge["id"]))
        conn.execute("DELETE FROM translation_segments WHERE id=?", (covered["id"],))
    pairs = service.translation_view(literature_id=archive.literature, task_id=task_id)["pairs"]
    matches = {pair["block"]["id"]: pair for pair in pairs}
    assert [seg["id"] for pair in pairs for seg in pair["segments"]] == [
        split["id"], duplicate["id"], merge["id"], ordinary["id"],
    ]
    assert [seg["alignment_type"] for seg in matches[split["block_id"]]["segments"]] == ["1:N", "1:N"]
    merged = matches[merge["block_id"]]
    assert merged["segment"]["alignment_type"] == "N:1"
    assert [block["id"] for block in merged["blocks"]] == [merge["block_id"], covered["block_id"]]
    assert matches[ordinary["block_id"]]["segment"]["alignment_type"] == "1:1"


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_repeated_pdf_lines_retain_distinct_boxes(archive, rotation):
    from youth_research.application.pdf_structure_service import _page_lines

    page = PdfReader(archive.path).pages[0]
    page["/Contents"].set_data(
        b"BT /F1 12 Tf 20 260 Td (Repeated) Tj 0 -30 Td (Repeated) Tj ET"
    )
    page.rotate(rotation)
    first, second = _page_lines(page)
    assert first[0] == second[0] == "Repeated"
    assert first[1] != second[1]
    for line in (first, second):
        box, = line[1]
        assert 0 <= box["left"] < box["right"] <= 1
        assert 0 <= box["top"] < box["bottom"] <= 1


def test_014_legacy_private_records_survive_rollback_and_upgrade(archive):
    from youth_research.infrastructure.database.migration_runner import MigrationRunner

    project = archive.app.research.create_project(user_id=archive.user, name="Legacy", status="active")
    note = archive.app.save_literature_note(literature_id=archive.literature, title="Note", markdown_text="Legacy")
    annotation = archive.app.create_literature_annotation(
        literature_id=archive.literature, annotation_type="highlight", page_index=0,
    )
    runner = MigrationRunner(archive.manager)
    runner.rollback("020")
    runner.rollback("019")
    runner.rollback("018")
    runner.rollback("017")
    runner.rollback("016")
    runner.rollback("015")
    runner.rollback("014")
    assert runner.current_schema_version() == "1.13.0"
    with archive.manager.transaction() as conn:
        archive.app.research_workspace._link_literature_project(conn, archive.literature, project)
        conn.execute("UPDATE reading_notes SET project_id=? WHERE id=?", (project, note))
        conn.execute("UPDATE pdf_annotations SET project_id=?, scope='project' WHERE id=?", (project, annotation))
    for attempt in range(2):
        if attempt:
            runner.rollback("020")
            runner.rollback("019")
            runner.rollback("018")
            runner.rollback("017")
            runner.rollback("016")
            runner.rollback("015")
            runner.rollback("014")
        assert runner.migrate() == ["014", "015", "016", "017", "018", "019", "020"]
        with archive.manager.read_connection() as conn:
            assert tuple(conn.execute("SELECT visibility_level,project_id FROM reading_notes WHERE id=?",
                                      (note,)).fetchone()) == ("L1", project)
            assert tuple(conn.execute("SELECT visibility_level,project_id,scope,user_id FROM pdf_annotations WHERE id=?",
                                      (annotation,)).fetchone()) == ("L1", project, "project", archive.user)
            assert conn.execute(
                "SELECT visibility_level FROM literature_items WHERE id=?", (archive.literature,),
            ).fetchone()[0] == "L1"
            assert conn.execute(
                "SELECT project_id FROM literature_project_links WHERE literature_id=?",
                (archive.literature,),
            ).fetchone()[0] == project
        workspace = archive.app.research_workspace
        shared = dict(user_id=archive.user, project_id=project, include_private=False)
        assert workspace.list_literature(**shared) == []
        assert workspace.list_reading_notes(literature_id=archive.literature, **shared) == []
        assert workspace.list_annotations(literature_id=archive.literature, **shared) == []

def test_literature_project_association_paths(archive):
    app = archive.app
    dispatch = archive.workbench.dispatch
    first, second = [
        app.research.create_project(user_id=archive.user, name=name, status="active")
        for name in ("First", "Second")
    ]

    def listing(project, include_private=True):
        filters = dict(project_id=project, include_private=include_private)
        reader = dispatch("reader/library", filters)["items"]
        workspace = app.research_workspace.list_literature(user_id=archive.user, **filters)
        assert {row["id"]: row["visibility_level"] for row in reader} == {
            row["id"]: row["visibility_level"] for row in workspace
        }
        return {row["id"] for row in reader}

    metadata = {
        "identifier": "10.1234/project-test", "values": {"title": "Project document"},
        "project_id": first,
    }
    imported = dispatch("reader/import_identifier", metadata)["literature_id"]
    assert dispatch("reader/import_identifier", metadata) == {
        "literature_id": imported, "reused": True,
    }
    assert listing(first) == {imported}
    assert listing(first, False) == set()
    app.link_literature_project(imported, second)
    assert listing(second) == {imported}
    app.research_workspace.import_pdf(user_id=archive.user, path=archive.path,
                                       storage_mode="reference", project_ids=[first, second])
    assert listing(first) == listing(second) == {imported, archive.literature}
    assert listing(first, False) == listing(second, False) == set()
    fresh_path = archive.path.with_name("fresh.pdf")
    make_pdf(fresh_path, changed=True)
    fresh_pdf = app.research_workspace.import_pdf(
        user_id=archive.user, path=fresh_path, storage_mode="reference", project_ids=[first],
    )
    assert not fresh_pdf["reused"]
    assert listing(first) == {imported, archive.literature, fresh_pdf["literature_id"]}
    assert listing(first, False) == set()
    planning = app.research.create_project(user_id=archive.user, name="Planning")
    assert dispatch("reader/import_identifier", dict(metadata, project_id=planning))["reused"]
    planned_import = dispatch("reader/import_identifier", dict(
        metadata, identifier="10.1234/new", project_id=planning,
    ))["literature_id"]
    app.link_literature_project(fresh_pdf["literature_id"], planning)
    app.research_workspace.import_pdf(
        user_id=archive.user, path=archive.path, storage_mode="reference", project_ids=[planning],
    )
    assert listing(planning) == {imported, planned_import, fresh_pdf["literature_id"], archive.literature}
    with pytest.raises(ValidationError):
        dispatch("reader/set_visibility", dict(entity_type="literature", entity_id=imported,
                 visibility_level="L2", project_id=planning, confirmed=True))
    with pytest.raises(ValidationError):
        dispatch("reader/set_visibility", dict(entity_type="literature", entity_id=imported,
                 visibility_level="L2", project_id=second, confirmed=False))
    for identity in (imported, archive.literature):
        dispatch("reader/set_visibility", dict(entity_type="literature", entity_id=identity,
                 visibility_level="L2", project_id=second, confirmed=True))
    assert listing(first) == {fresh_pdf["literature_id"]}
    assert listing(second, False) == listing(second) == {imported, archive.literature}
    error = "已共享文献不能直接关联其他项目"
    app.link_literature_project(imported, second)
    with pytest.raises(ValidationError, match=error):
        app.link_literature_project(imported, first)
    with pytest.raises(ValidationError, match=error):
        dispatch("reader/import_identifier", metadata)
    with pytest.raises(ValidationError, match=error):
        app.research_workspace.import_pdf(
            user_id=archive.user, path=archive.path, storage_mode="reference",
            project_ids=[first],
        )
    assert listing(first, False) == set()
    assert listing(second, False) == {imported, archive.literature}
    dispatch("reader/set_visibility", dict(
        entity_type="literature", entity_id=imported, visibility_level="L2",
        project_id=first, confirmed=True,
    ))
    assert listing(first, False) == {imported}
    assert listing(second, False) == {archive.literature}


def test_shared_literature_filters_derived_metadata(archive):
    app = archive.app
    dispatch = archive.workbench.dispatch
    first, second = [
        app.research.create_project(user_id=archive.user, name=name, status="active")
        for name in ("First", "Second")
    ]
    doi = "10.1234/shared-metadata"
    shared = app.research_workspace.import_pdf(
        user_id=archive.user, path=archive.path, storage_mode="reference",
        metadata={"doi": doi}, duplicate_action="create",
    )["literature_id"]
    # Distinct stored DOI spellings resolve to the same duplicate group.
    private, elsewhere = [
        app.create_literature({
            "title": "Same DOI", "doi": f"{scheme}://doi.org/{doi}",
            "read_status": "inbox", "priority": "medium",
        })
        for scheme in ("https", "http")
    ]
    for identity, project in ((shared, first), (elsewhere, second)):
        dispatch("reader/set_visibility", dict(
            entity_type="literature", entity_id=identity, visibility_level="L2",
            project_id=project, confirmed=True,
        ))
    app.link_literature_project(private, first)
    for project in (first, second):
        note = app.save_literature_note(
            literature_id=shared, project_id=project, title="Note", markdown_text="Text",
        )
        annotation = app.create_literature_annotation(
            literature_id=shared, project_id=project, scope="project",
            annotation_type="highlight", page_index=0,
        )
        if project == second:
            for kind, identity in (("note", note), ("annotation", annotation)):
                dispatch("reader/set_visibility", dict(
                    entity_type=kind, entity_id=identity, visibility_level="L2",
                    project_id=second, confirmed=True,
                ))
    filters = dict(project_id=first, include_private=False)
    row, = app.list_literature(**filters)
    assert row["id"] == shared
    assert (row["annotation_count"], row["note_count"]) == (0, 0)
    assert (row["project_ids"], row["project_names"]) == (first, "First")
    global_row = next(row for row in app.list_literature(include_private=False) if row["id"] == shared)
    assert (global_row["annotation_count"], global_row["note_count"]) == (1, 1)
    assert dispatch("reader/library", filters)["duplicate_candidates"] == []
    duplicate, = dispatch("reader/library", {"include_private": False})["duplicate_candidates"]
    assert set(duplicate["ids"].split(",")) == {shared, elsewhere}


@pytest.mark.parametrize("project_context", [False, True])
def test_literature_listing_excludes_private_items(archive, project_context):
    app = archive.app
    first, second = [
        app.research.create_project(user_id=archive.user, name=name, status="active")
        for name in ("First", "Second")
    ]
    app.link_literature_project(archive.literature, first)
    dispatch = archive.workbench.dispatch
    shared = set()
    for project in (first, second):
        identity = dispatch("reader/import_identifier", {
            "identifier": f"10.1234/{project}", "values": {"title": "Shared"},
        })["literature_id"]
        dispatch("reader/set_visibility", {
            "entity_type": "literature", "entity_id": identity,
            "visibility_level": "L2", "project_id": project, "confirmed": True,
        })
        if not project_context or project == first:
            shared.add(identity)

    bridge = Bridge.__new__(Bridge)
    bridge.service = app
    filters = {"project_id": first} if project_context else {}
    listings = (
        lambda params: app.research_workspace.list_literature(user_id=archive.user, **params),
        lambda params: app.list_literature(**params),
        lambda params: dispatch("reader/library", params)["items"],
        lambda params: bridge.dispatch("list_literature", params),
    )
    for listing in listings:
        assert {row["id"] for row in listing(filters)} == shared | {archive.literature}
        assert {row["id"] for row in listing({**filters, "include_private": False})} == shared


@pytest.mark.parametrize("size", [0, None])
def test_pdf_structure_accepts_invalid_font_size(monkeypatch, size):
    from youth_research.application.pdf_structure_service import _extract

    def extract_text(*, visitor_text):
        visitor_text(SOURCE, (1, 0, 0, 1, 0, 0), (1, 0, 0, 1, 10, 80), None, size)
        return SOURCE

    page = SimpleNamespace(cropbox=SimpleNamespace(width=300, height=100, left=0, bottom=0),
                           rotation=0, extract_text=extract_text)
    reader = SimpleNamespace(is_encrypted=False, pages=[page])
    monkeypatch.setattr("pypdf.PdfReader", lambda _: reader)
    status, _, pages = _extract(b"%PDF-test")
    assert status == "text"
    lines, = pages
    (line, boxes), = lines
    assert line == SOURCE
    box, = boxes
    assert box["left"] < box["right"]
    assert box["top"] < box["bottom"]


@pytest.mark.parametrize("project_context", [False, True])
@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("other_projects", [False, True])
def test_reader_visibility_flags(archive, project_context, private, other_projects):
    app = archive.app
    first, second = [
        app.research.create_project(user_id=archive.user, name=name, status="active")
        for name in ("First", "Second")
    ]
    args = {"literature_id": archive.literature}
    private_id, first_id, second_id = [
        app.save_literature_note(**args, title=title, markdown_text=title)
        for title in ("Private", "First", "Second")
    ]
    for note, project in ((first_id, first), (second_id, second)):
        archive.workbench.dispatch("reader/set_visibility", dict(
            entity_type="note", entity_id=note, visibility_level="L2",
            project_id=project, confirmed=True))
    rows = app.list_literature_notes(**args, project_id=first if project_context else None,
                                     include_private=private, include_other_projects=other_projects)
    expected = {private_id} if private else set()
    if other_projects:
        expected.update((first_id, second_id))
    elif project_context:
        expected.add(first_id)
    assert {row["id"] for row in rows} == expected


@pytest.mark.parametrize("unavailable", ["missing", "unreadable"])
def test_unavailable_pdf_and_parser_upgrade(archive, monkeypatch, unavailable):
    from youth_research.application import pdf_structure_service

    assert pdf_structure_service.PARSER_VERSION == "dws-pdf-struct-v3"
    service = archive.workbench.full_translation
    args = {"literature_id": archive.literature}
    completed = service.prepare_task(**args, provider="internal")["id"]
    service.start_task(task_id=completed)
    wait_for(archive, completed, "completed")
    paused = service.prepare_task(**args, provider="internal")["id"]
    with archive.manager.transaction() as conn:
        conn.execute("UPDATE translation_tasks SET status='paused' WHERE id=?", (paused,))
    original = archive.path.read_bytes()
    if unavailable == "missing":
        archive.path.unlink()
    else:
        archive.path.unlink()
        archive.path.mkdir()  # Reading a directory raises an OSError.
    structure = service.structures.inspect(**args)
    assert structure["text_layer_status"] == "corrupted"
    assert structure["status_detail"] == "PDF 文件缺失或暂不可读，请检查文件路径"
    for identity, status in ((completed, "completed"), (paused, "paused")):
        assert service.status(task_id=identity)["status"] == status
    if unavailable == "unreadable":
        archive.path.rmdir()
    archive.path.write_bytes(original)
    assert service.status(task_id=paused)["status"] == "paused"
    view = service.translation_view(**args, task_id=completed)
    assert any(pair["segments"] for pair in view["pairs"])
    monkeypatch.setattr(pdf_structure_service, "PARSER_VERSION", "test-parser-upgrade")
    assert service.status(task_id=paused)["status"] == "expired"
    assert service.translation_view(**args, task_id=completed) == view


@pytest.mark.parametrize("selection, count", [("Intro-\r\nduction", 1),
                                              ("Introduction  \n Synthetic", 2)])
def test_normalized_selection_anchors(archive, selection, count):
    service = archive.workbench.full_translation
    args = {"literature_id": archive.literature}
    task = service.prepare_task(**args, provider="internal", scope_type="selection",
                                page_from=1, selection_text=selection)
    pair, = [pair for pair in service.translation_view(**args, task_id=task["id"])["pairs"]
             if pair["segments"]]
    assert pair["block"]["source_text"] == "Introduction"
    assert len(pair["segment"]["block_ids"]) == count


def test_font_issue_pdf_can_translate(archive):
    make_pdf(archive.path, mode="font_issue")
    service = archive.workbench.full_translation
    task = service.prepare_task(literature_id=archive.literature, provider="internal")
    service.start_task(task_id=task["id"])
    wait_for(archive, task["id"], "completed")

def test_pdf_line_boxes_keep_consecutive_visitor_fragments():
    from youth_research.application.pdf_structure_service import _page_lines

    def extract_text(*, visitor_text):
        matrix = [1, 0, 0, 1, 0, 0]
        visitor_text("Multi", matrix, [1, 0, 0, 1, 10, 90], None, 10)
        visitor_text(" run\n", matrix, [1, 0, 0, 1, 40, 90], None, 10)
        return "Multi run\n"

    page = SimpleNamespace(cropbox=SimpleNamespace(width=100, height=100, left=0, bottom=0),
                           rotation=0, extract_text=extract_text)
    (line, boxes), = _page_lines(page)
    assert line == "Multi run"
    assert [box["left"] for box in boxes] == [0.1, 0.4]


@pytest.mark.parametrize("error", [AssertionError, ZeroDivisionError, RuntimeError])
def test_pdf_extraction_errors_report_corruption(archive, monkeypatch, error):
    from youth_research.application import pdf_structure_service

    def fail(_page):
        raise error()

    monkeypatch.setattr(pdf_structure_service, "_page_lines", fail)
    structure = archive.workbench.full_translation.structures.inspect(literature_id=archive.literature)
    assert structure["text_layer_status"] == "corrupted"

def test_pdf_hash_is_reused_by_translation_worker_and_polls(archive, monkeypatch):
    path = archive.path
    read_bytes, sha256 = Path.read_bytes, hashlib.sha256
    original = read_bytes(path)
    reads, hashes = [], []

    def read(candidate):
        if candidate == path:
            reads.append(candidate)
        return read_bytes(candidate)

    def digest(data=b""):
        if data == original:
            hashes.append(data)
        return sha256(data)

    monkeypatch.setattr(Path, "read_bytes", read)
    monkeypatch.setattr(hashlib, "sha256", digest)
    service = archive.workbench.full_translation
    args = {"literature_id": archive.literature}
    task = service.prepare_task(**args, provider="internal")
    assert task["total_segments"] == 4
    service.start_task(task_id=task["id"], operation_id="start-once")
    for _ in range(5):
        service.status(task_id=task["id"])
        service.translation_view(**args, task_id=task["id"])
    assert wait_for(archive, task["id"], "completed")["completed_segments"] == 4
    assert service.start_task(task_id=task["id"], operation_id="start-once")["id"] == task["id"]
    assert len(reads) == len(hashes) == 1
    service.structures.inspect(**args, force_hash=True)
    assert len(reads) == len(hashes) == 2


@pytest.mark.parametrize("error", [zlib.error, struct.error, RuntimeError])
@pytest.mark.parametrize("during_page", [False, True])
def test_pdf_parser_errors_are_corrupted(monkeypatch, error, during_page):
    from youth_research.application.pdf_structure_service import _extract

    def fail(*args, **kwargs):
        raise error("internal parser details")

    page = SimpleNamespace(cropbox=SimpleNamespace(width=100, height=100, left=0, bottom=0),
                           extract_text=fail)
    reader = SimpleNamespace(is_encrypted=False, pages=[page])
    monkeypatch.setattr("pypdf.PdfReader", (lambda _: reader) if during_page else fail)
    assert _extract(b"%PDF-malformed") == ("corrupted", "PDF 文件损坏或格式异常，请检查原文件", [])


def test_multiline_and_multirun_visitor_rects():
    from youth_research.application.pdf_structure_service import _page_lines

    def extract_text(*, visitor_text):
        matrix = (1, 0, 0, 1, 0, 0)
        visitor_text("First line\nSecond", matrix, (1, 0, 0, 1, 10, 80), None, 10)
        visitor_text(" line\n", matrix, (1, 0, 0, 1, 45, 67.5), None, 10)
        return "First line\nSecond line\n"

    page = SimpleNamespace(cropbox=SimpleNamespace(width=100, height=100, left=0, bottom=0),
                           rotation=0, extract_text=extract_text)
    (first, first_rects), (second, second_rects) = _page_lines(page)
    assert (first, second) == ("First line", "Second line")
    assert len(first_rects) == 1 and len(second_rects) == 2
    assert first_rects[0]["top"] < second_rects[0]["top"] == second_rects[1]["top"]


@pytest.mark.parametrize("code", ["52001", "52002"])
def test_ambiguous_baidu_error_charges_and_retains_warning(archive, code):
    def reject(url, body, headers, timeout):
        return {"error_code": code}

    service = archive.workbench.full_translation
    service.translation._transport = reject
    task = service.prepare_task(literature_id=archive.literature, scope_type="selection",
                                page_from=1, selection_text=SOURCE)
    service.start_task(task_id=task["id"], confirmed=True)
    stopped = wait_for(archive, task["id"], "failed")
    assert (stopped["failed_segments"], stopped["error_code"]) == (1, "needs_check")
    assert "核对费用" in stopped["estimated_fee_note"]
    assert service.quota()["used_chars"] == task["total_chars"]


@pytest.mark.parametrize(("kind", "option"), [
    ("caption", "captions"), ("table", "tables"),
    ("reference", "references"), ("header_footer", "headers_footers"),
])
def test_page_scope_filters_optional_blocks(archive, kind, option):
    make_pdf(archive.path, extra_blocks=True)
    dispatch = archive.workbench.dispatch
    structure = dispatch("reader/structure_inspect", {"literature_id": archive.literature})
    page = 2 if kind == "reference" else 1
    blocks = [b for b in structure["blocks"] if b["page_index"] == page - 1]
    matching = {b["id"] for b in blocks if b["block_type"] == kind}
    assert matching
    common = {b["id"] for b in blocks if b["block_type"] in
              {"heading", "paragraph", "list_item", "formula"}}
    for enabled in (False, True):
        task = dispatch("reader/translation_prepare", dict(
            literature_id=archive.literature, scope_type="page", page_from=page,
            include_options={option: enabled}, provider="internal",
        ))
        assert task["page_from"] == task["page_to"] == page
        with archive.manager.read_connection() as conn:
            segments = conn.execute(
                "SELECT block_id, page_index FROM translation_segments WHERE task_id=?", (task["id"],),
            ).fetchall()
        assert segments and all(row["page_index"] == page - 1 for row in segments)
        assert {row["block_id"] for row in segments} == common | (matching if enabled else set())


def test_explicit_inspection_expires_same_stat_replacement(archive):
    service = archive.workbench.full_translation
    dispatch = archive.workbench.dispatch
    args = {"literature_id": archive.literature}
    original = dispatch("reader/structure_inspect", args)
    task = service.prepare_task(**args, provider="internal")
    stat = archive.path.stat()
    data = archive.path.read_bytes()
    assert SOURCE.encode() in data
    archive.path.write_bytes(data.replace(SOURCE.encode(), SOURCE.upper().encode()))
    os.utime(archive.path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert archive.path.stat().st_size == stat.st_size
    assert archive.path.stat().st_mtime_ns == stat.st_mtime_ns
    assert service.status(task_id=task["id"])["status"] == "pending_confirmation"
    replacement = dispatch("reader/structure_inspect", args)
    assert replacement["file_checksum_sha256"] != original["file_checksum_sha256"]
    assert service.status(task_id=task["id"], refresh=False)["status"] == "expired"


def test_translation_quota_uses_archive_month_at_utc_boundary(archive, monkeypatch):
    from youth_research.application import full_translation_service

    monkeypatch.setattr(full_translation_service, "utc_now_iso", lambda: "2026-01-31T16:00:00+00:00")
    with archive.manager.transaction() as conn:
        conn.executemany(
            "INSERT INTO translation_quota_usage(user_id, month_key, used_chars) VALUES (?, ?, ?)",
            [(archive.user, "2026-01", 11), (archive.user, "2026-02", 23)],
        )
    assert archive.workbench.full_translation.quota()["used_chars"] == 23
