from pathlib import Path

import pytest
from pypdf import PdfReader

import test_personal_workbench as fixtures


def test_version():
    assert (Path(__file__).resolve().parents[1] / 'VERSION').read_text(
        encoding='utf-8'
    ).strip() == 'opentest-V0.1'


@pytest.mark.parametrize('rects', [None, [], [
    dict(left=20, top=30, right=120, bottom=70, page_number=1),
]])
def test_text_box_and_note_source_round_trip(rects):
    fixture = fixtures.WorkbenchTest()
    try:
        fixture.setUp()
        service = fixture.service
        literature = service.research_workspace.import_pdf(
            user_id=fixture.user, path=fixture._pdf(), storage_mode='managed_copy',
        )['literature_id']
        state = service.open_literature_document(literature_id=literature)
        anchor = {} if rects is None else {'normalized_rects': rects}
        styles = ['style:font_size:15', 'style:bg:#FFF8D6', 'style:bold:1']
        annotation_id = service.create_literature_annotation(
            literature_id=literature, page_index=0, annotation_type='text_box',
            comment_text='Unique reader label', color_hex='#254060',
            tags=styles, anchor=anchor,
        )
        annotation, = service.list_literature_annotations(literature_id=literature)
        assert annotation['id'] == annotation_id
        assert annotation['annotation_type'] == 'text_box'
        assert annotation['comment_text'] == 'Unique reader label'
        assert annotation['color_hex'] == '#254060'
        assert annotation['tags'] == styles
        assert any(hit['entity_id'] == annotation_id for hit in
                   fixture.reader.search(query='Unique reader label')['items'])
        output = fixture.reader.export_pdf(literature_id=literature)
        exported, = PdfReader(output['path']).pages[0]['/Annots']
        assert exported.get_object()['/Subtype'] == '/FreeText'
        assert exported.get_object()['/Contents'] == 'Unique reader label'
        if rects:
            assert list(exported.get_object()['/Rect']) == [20, 330, 120, 370]

        service.save_literature_note(
            literature_id=literature, title='Note', markdown_text='## Heading',
            source=dict(page_index=0, file_id=state['file_id'], anchor=anchor),
        )
        note, = service.list_literature_notes(literature_id=literature)
        assert note['source']['page_index'] == 0
        assert note['source']['anchor'] == anchor
    finally:
        fixture.doCleanups()
