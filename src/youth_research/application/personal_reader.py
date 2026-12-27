from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from uuid import uuid4

from .bibliography_lookup import BibliographyLookupService, parse_identifier
from .pdf_structure_service import PdfStructureService
from youth_research.application.life_vault_service import LifeVaultLockedError, private_entity_ids, private_literature_ids, private_search_entities
from youth_research.application.personal_research import DENIED, PersonalResearch
from youth_research.application.task_calendar_service import ValidationError
from youth_research.domain.entities.base import utc_now_iso

DEFAULT_TEMPLATE = ['研究问题','方法','数据','主要结论','局限','与自己课题的关系','待验证想法']


class PersonalReader(PersonalResearch):
    def __init__(self, service, *, lookup_service=None):
        super().__init__(service)
        self.lookup_service = lookup_service or BibliographyLookupService()
        self.structures = PdfStructureService(self)

    def _locked_reader_entities(self, conn):
        vault = getattr(self.service, "life_vault", None)
        if vault and vault.status()["locked"]:
            return private_entity_ids(conn, self.user)
        return set()

    def _owned(self, conn, table, identity):
        if table == "literature_items":
            private = self._locked_reader_entities(conn)
            if private and identity in private_literature_ids(conn, private):
                raise LifeVaultLockedError("Literature not found")
        return super()._owned(conn, table, identity)

    def structure_inspect(self, *, literature_id, include_blocks=True):
        return self.structures.inspect(literature_id=literature_id,
                                       include_blocks=include_blocks, force_hash=True)

    def set_visibility(self, *, entity_type, entity_id, visibility_level, project_id=None, confirmed=False):
        tables = {
            "literature": "literature_items", "note": "reading_notes", "annotation": "pdf_annotations",
            "literature_items": "literature_items", "reading_notes": "reading_notes",
            "pdf_annotations": "pdf_annotations",
        }
        table = tables.get(entity_type)
        if table is None or visibility_level not in ("L1", "L2"):
            raise ValidationError("无效的可见性或记录类型")
        with self.manager.transaction() as conn:
            if table == "pdf_annotations":
                row = conn.execute("SELECT * FROM pdf_annotations WHERE id=? AND user_id=? AND is_deleted=0",
                                   (entity_id, self.user)).fetchone()
                if row is None:
                    raise ValidationError("批注不存在")
                self._owned(conn, "pdf_annotations", entity_id)
                self._owned(conn, "literature_items", row["literature_id"])
            else:
                self._owned(conn, table, entity_id)
            if visibility_level == "L2":
                if confirmed is not True or not project_id:
                    raise ValidationError("请确认要共享到的项目")
                project = self._owned(conn, "research_projects", project_id)
                if project["status"] != "active":
                    raise ValidationError("请选择活跃项目")
                if table == "literature_items":
                    conn.execute(
                        "DELETE FROM literature_project_links WHERE literature_id=? AND project_id<>?",
                        (entity_id, project_id),
                    )
                    self.service.research_workspace._link_literature_project(
                        conn, entity_id, project_id, confirmed_share=True,
                    )
                elif table == "pdf_annotations":
                    conn.execute("UPDATE pdf_annotations SET scope='project',project_id=? WHERE id=?",
                                 (project_id, entity_id))
                else:
                    conn.execute("UPDATE reading_notes SET project_id=? WHERE id=?", (project_id, entity_id))
            elif table == "pdf_annotations":
                conn.execute("UPDATE pdf_annotations SET scope='global',project_id=NULL WHERE id=?",
                             (entity_id,))
            elif table == "literature_items":
                conn.execute("DELETE FROM literature_project_links WHERE literature_id=?", (entity_id,))
            elif table == "reading_notes":
                conn.execute("UPDATE reading_notes SET project_id=NULL WHERE id=?", (entity_id,))
            conn.execute(f"UPDATE {table} SET visibility_level=?,updated_at=?,version=version+1 WHERE id=?",
                         (visibility_level, utc_now_iso(), entity_id))
            return {"id": entity_id, "visibility_level": visibility_level}

    def _identifier_duplicates(self, conn, doi, exclude=None):
        if not doi:
            return []
        _, _, hidden_literature = self._locked_private_scope(conn)
        candidates = []
        for row in conn.execute(
            "SELECT id,title,doi FROM literature_items WHERE user_id=? AND is_deleted=0 "
            "AND doi IS NOT NULL ORDER BY created_at,id", (self.user,)
        ):
            try:
                matches = parse_identifier(row["doi"]) == ("doi", doi)
            except ValidationError:
                continue
            if matches and row["id"] != exclude and row["id"] not in hidden_literature:
                candidates.append(dict(row))
        return candidates

    def _guard_hidden_identifiers(self, conn, *identifiers):
        _, _, hidden = self._locked_private_scope(conn)
        if not hidden:
            return
        for row in conn.execute(
            "SELECT doi,url FROM literature_items WHERE user_id=? "
            "AND id IN (SELECT value FROM json_each(?))",
            (self.user, json.dumps(sorted(hidden))),
        ):
            for value in row:
                if not value:
                    continue
                try:
                    kind, normalized = parse_identifier(value)
                except ValidationError:
                    continue
                if kind == "arxiv":
                    normalized = re.sub(r"v\d+$", "", normalized)
                if (kind, normalized) in identifiers:
                    raise ValidationError("该文献标识符不可用或受当前访问域限制，无法导入")

    def lookup_identifier(self, *, identifier, confirmed=False, literature_id=None):
        result = self.lookup_service.lookup(identifier, confirmed=confirmed)
        raw_doi = result.get("doi") or (result["normalized_id"] if result["kind"] == "doi" else None)
        doi = parse_identifier(raw_doi)[1] if raw_doi else None
        with self.manager.transaction() as conn:
            if literature_id:
                self._owned(conn, "literature_items", literature_id)
            result["duplicate_candidates"] = self._identifier_duplicates(conn, doi, literature_id)
        return result

    def import_identifier(self, *, identifier, confirmed=False, project_id=None,
                          values=None, duplicate_action="reuse"):
        kind, normalized = parse_identifier(identifier)
        if duplicate_action not in {"reuse", "create", "reject"}:
            raise ValidationError("无效的重复文献处理方式")
        requested = (kind, re.sub(r"v\d+$", "", normalized) if kind == "arxiv" else normalized)
        if values is None:
            if confirmed is not True:
                raise ValidationError("请确认联网查询或提供题录")
            with self.manager.read_connection() as conn:
                self._guard_hidden_identifiers(conn, requested)
            values = self.lookup_service.lookup(identifier, confirmed=True)
        if not isinstance(values, dict):
            raise ValidationError("题录格式无效")
        metadata = {key: values[key] for key in
                    ("title", "authors", "publication_year", "venue", "doi", "url", "abstract")
                    if key in values}
        raw_doi = metadata.get("doi") or (normalized if kind == "doi" else None)
        if raw_doi:
            doi_kind, doi = parse_identifier(raw_doi)
            if doi_kind != "doi":
                raise ValidationError("请输入有效的 DOI")
        else:
            doi = None
        metadata.update(doi=doi, read_status="inbox", priority="medium")
        if kind == "arxiv" and not metadata.get("url"):
            metadata["url"] = f"https://arxiv.org/abs/{normalized}"
        try:
            metadata["publication_year"] = int(metadata["publication_year"]) if metadata.get("publication_year") else None
        except (TypeError, ValueError):
            raise ValidationError("发表年份无效") from None
        with self.manager.transaction() as conn:
            self._guard_hidden_identifiers(conn, requested, ("doi", doi))
            if project_id is not None:
                self.service.research_workspace._validate_projects(conn, self.user, [project_id])
            duplicates = self._identifier_duplicates(conn, doi)
            if duplicates and duplicate_action == "reject":
                raise ValidationError("该 DOI 已存在于文献库")
            reused = bool(duplicates and duplicate_action == "reuse")
            if reused:
                identity = duplicates[0]["id"]
            else:
                if not str(metadata.get("title") or "").strip():
                    raise ValidationError("文献标题不能为空")
                if any(row["doi"] == doi for row in duplicates):
                    # The schema permits only one owner of the canonical DOI.
                    metadata["doi"] = None
                    metadata["url"] = metadata.get("url") or f"https://doi.org/{doi}"
                identity = self.service.create_literature(metadata)
            if project_id:
                self.service.research_workspace._link_literature_project(conn, identity, project_id)
            return dict(literature_id=identity, reused=reused)

    def extract_identifiers(self, *, literature_id):
        with self.manager.transaction() as conn:
            self._owned(conn, "literature_items", literature_id)
            file = conn.execute(
                "SELECT managed_path,original_path FROM literature_files WHERE literature_id=? "
                "AND is_deleted=0 ORDER BY updated_at DESC LIMIT 1", (literature_id,)
            ).fetchone()
        path = (file["managed_path"] or file["original_path"]) if file else None
        if not path:
            raise ValidationError("该文献尚无 PDF")
        return self.lookup_service.extract_from_pdf(Path(path))

    def get_literature(self, *, literature_id):
        with self.manager.transaction() as conn:
            return {'item': self._owned(conn, 'literature_items', literature_id)}

    def relocate(self, *, literature_id, path):
        with self.manager.transaction() as conn:
            self._owned(conn,'literature_items',literature_id)
            row=conn.execute('SELECT id FROM literature_files WHERE literature_id=? AND is_deleted=0 ORDER BY updated_at DESC LIMIT 1',(literature_id,)).fetchone()
            if not row:
                raise ValidationError('该文献尚无 PDF，请使用导入')
            file_id=row['id']
        result = self.service.research_workspace.relocate_pdf(
            user_id=self.user, file_id=file_id, new_path=Path(path),
        )
        self.structures.invalidate(literature_id)
        self.structure_inspect(literature_id=literature_id, include_blocks=False)
        return result

    def repair_annotation(self, *, literature_id, annotation_id, page_index, selected_text, anchor):
        with self.manager.transaction() as conn:
            self._owned(conn,'literature_items',literature_id)
            self._owned(conn, "pdf_annotations", annotation_id)
            annotation=conn.execute('SELECT * FROM pdf_annotations WHERE id=? AND literature_id=? AND is_deleted=0',(annotation_id,literature_id)).fetchone()
            if not annotation or not anchor.get('normalized_rects') or not selected_text.strip() or int(page_index)<0:
                raise ValidationError('请在原文中选择文字，再选择要修复的批注')
            file=conn.execute('SELECT * FROM literature_files WHERE literature_id=? AND is_deleted=0 ORDER BY updated_at DESC LIMIT 1',(literature_id,)).fetchone()
            if not file:
                raise ValidationError('PDF 不存在')
            checksum=self.service.research._file_info(Path(file['managed_path'] or file['original_path']))['checksum']
            conn.execute('UPDATE pdf_annotations SET literature_file_id=?,page_index=?,selected_text=?,updated_at=?,version=version+1 WHERE id=?',(file['id'],int(page_index),selected_text,utc_now_iso(),annotation_id))
            conn.execute("UPDATE annotation_anchors SET file_checksum_sha256=?,selected_text_hash=?,normalized_rects_json=?,anchor_status='relocated',updated_at=? WHERE annotation_id=?",(checksum,hashlib.sha256(selected_text.encode()).hexdigest(),json.dumps(anchor['normalized_rects']),utc_now_iso(),annotation_id))
            return {'repaired':True}

    def metadata(self, *, literature_id, values):
        self.service._guard_literature_access(literature_id)
        if values.get('publication_year') == '':
            values['publication_year'] = None
        if values.get('publication_year') is not None:
            values['publication_year'] = int(values['publication_year'])
        self.service.update_literature(literature_id,values)
        return {'saved':True}

    def collections(self, *, name=None, collection_id=None, literature_ids=None):
        with self.manager.transaction() as conn:
            if name is not None:
                if not name.strip():
                    raise ValidationError('分类名称不能为空')
                collection_id=str(uuid4())
                conn.execute('INSERT INTO literature_collections(id,user_id,name,created_at,updated_at) VALUES (?,?,?,?,?)',(collection_id,self.user,name,utc_now_iso(),utc_now_iso()))
            if collection_id:
                self._owned(conn,'literature_collections',collection_id)
                for identity in literature_ids or []:
                    self._owned(conn,'literature_items',identity)
                    conn.execute('INSERT OR IGNORE INTO literature_collection_links(id,collection_id,literature_id,created_at) VALUES (?,?,?,?)',(str(uuid4()),collection_id,identity,utc_now_iso()))
            return {'items':[dict(r) for r in conn.execute('SELECT * FROM literature_collections WHERE user_id=? AND is_deleted=0 ORDER BY name',(self.user,))]}

    def list_notes(self, *, query='', limit=200):
        rows = self.service._content_rows(
            "SELECT n.*,l.title literature_title FROM reading_notes n "
            "JOIN literature_items l ON l.id=n.literature_id WHERE n.user_id=? AND n.is_deleted=0 "
            "AND (n.title LIKE ? OR n.markdown_text LIKE ?)",
            (self.user, f'%{query}%', f'%{query}%'), ("reading_notes",),
        )
        with self.manager.read_connection() as conn:
            private, projects, hidden = self._locked_private_scope(conn)
        rows = [row for row in rows if row["literature_id"] not in hidden
                and row["project_id"] not in projects
                and ("reading_note", row["id"]) not in private]
        rows.sort(key=lambda row: (row["updated_at"], row["id"]), reverse=True)
        return rows[:min(500, int(limit))]

    def all_notes(self, *, query='', limit=200):
        return {"items": self.list_notes(query=query, limit=limit)}

    def draft(self, *, literature_id, project_id=None, note_id=None, payload=None, expected_revision=None, delete=False):
        with self.manager.transaction() as conn:
            vault = getattr(self.service, "life_vault", None)
            if vault and vault.status()["enabled"]:
                private = private_search_entities(conn, private_entity_ids(conn, self.user))
                is_private = (("literature_item", literature_id) in private
                              or ("reading_note", note_id) in private
                              or ("research_project", project_id) in private)
                # Migrated notes no longer have a row or tag relation in the base database.
                missing_note = note_id and conn.execute(
                    "SELECT 1 FROM reading_notes WHERE id=? AND user_id=?", (note_id, self.user)
                ).fetchone() is None
                if is_private or missing_note:
                    private_db = vault.require_unlocked()
                    if missing_note:
                        note = private_db.execute(
                            "SELECT literature_id FROM main.reading_notes WHERE id=? AND user_id=? AND is_deleted=0",
                            (note_id, self.user),
                        ).fetchone()
                        if note is None or note["literature_id"] != literature_id:
                            raise ValidationError('草稿笔记与文献不匹配')
                    return {"deleted": True} if delete else {
                        "payload": None, "revision": 0, "updated_at": None, "persisted": False,
                    }
            self._owned(conn,'literature_items',literature_id)
            if project_id:
                self._owned(conn,'research_projects',project_id)
            if note_id:
                note = self._owned(conn,'reading_notes',note_id)
                if note['literature_id']!=literature_id:
                    raise ValidationError('草稿笔记与文献不匹配')
            key = (self.user,literature_id,project_id or '',note_id or '')
            row = conn.execute('SELECT * FROM reader_drafts WHERE user_id=? AND literature_id=? AND project_key=? AND note_key=?',key).fetchone()
            if expected_revision is not None and int(expected_revision)!=(row['revision'] if row else 0):
                raise ValidationError('草稿已被另一窗口更新，请保留本地草稿并重新载入')
            if delete:
                conn.execute('DELETE FROM reader_drafts WHERE user_id=? AND literature_id=? AND project_key=? AND note_key=?',key)
                return {'deleted':True}
            if payload is not None:
                encoded = json.dumps(payload,ensure_ascii=False)
                if len(encoded)>2_000_000:
                    raise ValidationError('草稿过大，请拆分笔记')
                conn.execute('''INSERT INTO reader_drafts(user_id,literature_id,project_key,note_key,payload_json,updated_at)
                    VALUES (?,?,?,?,?,?) ON CONFLICT(user_id,literature_id,project_key,note_key) DO UPDATE SET
                    payload_json=excluded.payload_json,updated_at=excluded.updated_at,revision=reader_drafts.revision+1''',(*key,encoded,utc_now_iso()))
                row = conn.execute('SELECT * FROM reader_drafts WHERE user_id=? AND literature_id=? AND project_key=? AND note_key=?',key).fetchone()
            return dict(payload=json.loads(row['payload_json']) if row else None,revision=row['revision'] if row else 0,updated_at=row['updated_at'] if row else None)

    def bookmarks(self, *, literature_id, page_index=None, label='', delete=False):
        with self.manager.transaction() as conn:
            self._owned(conn,'literature_items',literature_id)
            if page_index is not None:
                if int(page_index)<0:
                    raise ValidationError('页码无效')
                if delete:
                    conn.execute('DELETE FROM reading_bookmarks WHERE user_id=? AND literature_id=? AND page_index=?',(self.user,literature_id,int(page_index)))
                else:
                    conn.execute('INSERT INTO reading_bookmarks VALUES (?,?,?,?,?,?) ON CONFLICT(user_id,literature_id,page_index) DO UPDATE SET label=excluded.label',
                        (str(uuid4()),self.user,literature_id,int(page_index),label or f'第 {int(page_index)+1} 页',utc_now_iso()))
            return {'items':[dict(r) for r in conn.execute('SELECT * FROM reading_bookmarks WHERE user_id=? AND literature_id=? ORDER BY page_index',(self.user,literature_id))]}

    def templates(self, *, name=None, fields=None, template_id=None):
        with self.manager.transaction() as conn:
            if not conn.execute('SELECT 1 FROM reading_note_templates WHERE user_id=? AND is_deleted=0',(self.user,)).fetchone():
                conn.execute('INSERT INTO reading_note_templates(id,user_id,name,fields_json,created_at,updated_at) VALUES (?,?,?,?,?,?)',
                    (str(uuid4()),self.user,'科研阅读',json.dumps(DEFAULT_TEMPLATE,ensure_ascii=False),utc_now_iso(),utc_now_iso()))
            if name is not None:
                if not name.strip() or not isinstance(fields,list) or not fields or not all(isinstance(v,str) and v.strip() for v in fields):
                    raise ValidationError('模板需要名称和非空字段列表')
                if template_id:
                    self._owned(conn,'reading_note_templates',template_id)
                    conn.execute('UPDATE reading_note_templates SET name=?,fields_json=?,updated_at=?,version=version+1 WHERE id=?',(name,json.dumps(fields,ensure_ascii=False),utc_now_iso(),template_id))
                else:
                    conn.execute('INSERT INTO reading_note_templates(id,user_id,name,fields_json,created_at,updated_at) VALUES (?,?,?,?,?,?)',(str(uuid4()),self.user,name,json.dumps(fields,ensure_ascii=False),utc_now_iso(),utc_now_iso()))
            return {'items':[dict(r) for r in conn.execute('SELECT * FROM reading_note_templates WHERE user_id=? AND is_deleted=0 ORDER BY created_at',(self.user,))]}

    def questions(self, *, title=None, project_id=None, question_id=None, note_ids=None):
        with self.manager.transaction() as conn:
            if project_id:
                self._owned(conn,'research_projects',project_id)
            if title is not None:
                if not title.strip():
                    raise ValidationError('研究问题不能为空')
                question_id = str(uuid4())
                conn.execute('INSERT INTO evidence_questions VALUES (?,?,?,?,?)',(question_id,self.user,project_id,title,utc_now_iso()))
            private, projects, hidden_literature = self._locked_private_scope(conn)
            if question_id:
                question = conn.execute('SELECT project_id FROM evidence_questions WHERE id=? AND user_id=?',(question_id,self.user)).fetchone()
                if (question is None or question['project_id'] in projects
                        or ("evidence_question", question_id) in private):
                    raise ValidationError('研究问题不存在')
                for identity in note_ids or []:
                    self._owned(conn,'reading_notes',identity)
                    conn.execute('INSERT OR IGNORE INTO question_notes VALUES (?,?)',(question_id,identity))
            questions = [dict(r) for r in conn.execute('SELECT * FROM evidence_questions WHERE user_id=? AND (? IS NULL OR project_id=?) ORDER BY created_at DESC',(self.user,project_id,project_id))]
            questions = [question for question in questions if question['project_id'] not in projects
                         and ("evidence_question", question["id"]) not in private]
            for question in questions:
                question['notes'] = [dict(r) for r in conn.execute('SELECT n.*,l.title literature_title FROM question_notes q JOIN reading_notes n ON n.id=q.note_id JOIN literature_items l ON l.id=n.literature_id WHERE q.question_id=? AND n.is_deleted=0',(question['id'],))]
            for question in questions:
                question["notes"] = [note for note in question["notes"]
                                     if ("reading_note", note["id"]) not in private
                                     and note["project_id"] not in projects
                                     and note["literature_id"] not in hidden_literature]
            return dict(items=questions,question_id=question_id)

    def library(self, *, query='', project_id=None, status=None, offset=0, limit=50, collection_id=None, include_private=True):
        with self.manager.transaction() as conn:
            where,args=['li.user_id=?','li.is_deleted=0'],[self.user]
            private = self._locked_reader_entities(conn)
            hidden = json.dumps(sorted(private_literature_ids(conn, private))) if private else "[]"
            where.append("li.id NOT IN (SELECT value FROM json_each(?))")
            args.append(hidden)
            if query:
                where.append("(li.title LIKE ? OR COALESCE(li.authors,'') LIKE ? OR COALESCE(li.doi,'') LIKE ? OR COALESCE(li.keywords,'') LIKE ?)");args += [f'%{query}%']*4
            if project_id is not None:
                workspace = self.service.research_workspace
                workspace._require_project(conn, self.user, project_id)
                where.append(workspace._literature_project_predicate())
                args.append(project_id)
            if not include_private:
                where.append("li.visibility_level = 'L2'")
            if collection_id:
                where.append('EXISTS(SELECT 1 FROM literature_collection_links l WHERE l.literature_id=li.id AND l.collection_id=?)');args.append(collection_id)
            if status:
                where.append('li.read_status=?');args.append(status)
            predicate=' AND '.join(where)
            count=conn.execute(f'SELECT COUNT(*) FROM literature_items li WHERE {predicate}',args).fetchone()[0]
            items=[dict(r) for r in conn.execute(f'''SELECT li.*,
                (SELECT index_status FROM literature_files f WHERE f.literature_id=li.id AND f.is_deleted=0 ORDER BY f.updated_at DESC LIMIT 1) index_status,
                (SELECT id FROM literature_files f WHERE f.literature_id=li.id AND f.is_deleted=0 ORDER BY f.updated_at DESC LIMIT 1) primary_file_id
                FROM literature_items li WHERE {predicate} ORDER BY li.updated_at DESC,li.id LIMIT ? OFFSET ?''',args+[max(1,min(200,int(limit))),max(0,int(offset))])]
            duplicate_where = ["li.user_id = ?", "li.is_deleted = 0", "COALESCE(li.doi, '') != ''"]
            duplicate_where.append("li.id NOT IN (SELECT value FROM json_each(?))")
            duplicate_args = [self.user, hidden]
            if not include_private:
                duplicate_where.append("li.visibility_level = 'L2'")
                if project_id is not None:
                    duplicate_where.append(workspace._literature_project_predicate())
                    duplicate_args.append(project_id)
            duplicates = [dict(row) for row in conn.execute(f"""
                SELECT lower(replace(replace(trim(doi), 'https://doi.org/', ''), 'http://doi.org/', '')) doi,
                       COUNT(*) count, GROUP_CONCAT(id) ids
                FROM literature_items li
                WHERE {' AND '.join(duplicate_where)}
                GROUP BY 1 HAVING COUNT(*) > 1
                """, duplicate_args)]
            return dict(items=items,total=count,duplicate_candidates=duplicates)

    def import_pdfs(self, *, paths, project_id=None, managed_copy=True, progress=None):
        from .resource_ownership import authenticated_import_mode, validate_import_paths

        vault = self.service.life_vault
        with self.manager.read_connection() as conn:
            if project_id is not None:
                self._owned(conn, "research_projects", project_id)
            validate_import_paths(conn, self.manager, self.user, {"paths": paths}, "paths",
                                  authenticated=authenticated_import_mode(conn, vault), vault=vault)
        items=[]
        for index,path in enumerate(paths):
            if progress:
                progress(index,len(paths),Path(path).name)
            try:
                result=self.service.research_workspace.import_pdf(user_id=self.user,path=Path(path),storage_mode='managed_copy' if managed_copy else 'reference',project_ids=[project_id] if project_id else [])
                items.append(dict(path=path,result=result,status='imported'))
            except (OSError,ValueError,ValidationError) as error:
                items.append(dict(path=path,error=str(error),status='error'))
        return {'items':items}

    def bibliography(self, *, format, content=None, path=None, literature_ids=None, output_path=None, as_text=False):
        if format not in {'bibtex','ris'}:
            raise ValidationError('支持 BibTeX 或 RIS')
        import bibtexparser
        import rispy
        if path:
            from .resource_ownership import authenticated_import_mode, validate_import_source_path

            vault = self.service.life_vault
            with self.manager.read_connection() as conn:
                path = validate_import_source_path(conn, vault.base_dir, self.user, path,
                                                   authenticated=authenticated_import_mode(conn, vault))
            content=path.read_text(encoding='utf-8-sig')
        if content is not None:
            records=bibtexparser.loads(content).entries if format=='bibtex' else rispy.loads(content)
            imported=[];duplicates=[]
            with self.manager.transaction() as conn:
                _, _, hidden_literature = self._locked_private_scope(conn)
                for record in records:
                    doi=str(record.get('doi','')).strip().removeprefix('https://doi.org/').lower()
                    candidates = conn.execute(
                        "SELECT id FROM literature_items WHERE user_id=? "
                        "AND lower(replace(doi,'https://doi.org/',''))=? AND is_deleted=0",
                        (self.user, doi),
                    ) if doi else ()
                    candidates = [row[0] for row in candidates]
                    if candidates:
                        existing = next((identity for identity in candidates if identity not in hidden_literature), None)
                        if existing:
                            duplicates.append(existing)
                        # A hidden row can still reserve the unique DOI.
                        continue
                    authors=record.get('author',record.get('authors',[]))
                    if isinstance(authors,list):
                        authors='; '.join(authors)
                    year=re.search(r'\d{4}',str(record.get('year',record.get('publication_year',''))))
                    values=dict(title=record.get('title') or record.get('primary_title') or '',authors=authors,
                        publication_year=int(year[0]) if year else None,venue=record.get('journal',record.get('secondary_title')),
                        doi=doi or None,url=record.get('url'),abstract=record.get('abstract'),read_status='inbox',priority='medium')
                    imported.append(self.service.create_literature(values))
            return dict(imported=imported,duplicates=duplicates)
        with self.manager.transaction() as conn:
            entries=[self._owned(conn,'literature_items',identity) for identity in literature_ids or []]
        if format=='bibtex':
            database=bibtexparser.bibdatabase.BibDatabase()
            database.entries=[{k:str(v) for k,v in dict(ENTRYTYPE='article',ID='dws_'+e['id'].replace('-',''),title=e['title'],author=e.get('authors'),year=e.get('publication_year'),journal=e.get('venue'),doi=e.get('doi'),url=e.get('url'),abstract=e.get('abstract')).items() if v is not None} for e in entries]
            content=bibtexparser.dumps(database)
        else:
            content=rispy.dumps([{k:v for k,v in dict(type_of_reference='JOUR',primary_title=e['title'],authors=re.split(r';\s*| and ',e.get('authors') or ''),year=str(e['publication_year']) if e.get('publication_year') else None,secondary_title=e.get('venue'),doi=e.get('doi'),url=e.get('url'),abstract=e.get('abstract')).items() if v is not None} for e in entries])
        if as_text:
            return content
        output=self._output_path(output_path,'bibliography','bib' if format=='bibtex' else 'ris')
        with output.open('x',encoding='utf-8') as stream:
            stream.write(content)
        return dict(path=str(output),count=len(entries))

    def index_pdf(self, *, literature_id, progress=None):
        from pypdf import PdfReader
        with self.manager.transaction() as conn:
            self._owned(conn,'literature_items',literature_id)
            row=conn.execute('SELECT * FROM literature_files WHERE literature_id=? AND is_deleted=0 ORDER BY updated_at DESC LIMIT 1',(literature_id,)).fetchone()
            if not row:
                raise ValidationError('请先导入 PDF')
            file=dict(row)
        path=Path(file['managed_path'] if file['storage_mode']=='managed_copy' else file['original_path'])
        fingerprint=self.service.research._file_info(path)['checksum']
        pages=[]
        reader=PdfReader(path)
        for index,page in enumerate(reader.pages):
            if progress:
                progress(index,len(reader.pages),f'索引第 {index+1} 页')
            pages.append(page.extract_text() or '')
        if fingerprint!=self.service.research._file_info(path)['checksum']:
            raise ValidationError('索引期间 PDF 已变化，请重试')
        with self.manager.transaction() as conn:
            conn.execute('DELETE FROM literature_page_text WHERE literature_file_id=?',(file['id'],))
            conn.execute("DELETE FROM research_search_fts WHERE entity_type='pdf_page' AND parent_id=?",(literature_id,))
            for index,text in enumerate(pages):
                identity=str(uuid4())
                conn.execute('INSERT INTO literature_page_text VALUES (?,?,?,?,?,?,?)',(identity,file['id'],index,str(index+1),text,hashlib.sha256(text.encode()).hexdigest(),utc_now_iso()))
                conn.execute("INSERT INTO research_search_fts(entity_type,entity_id,parent_id,page_index,title,body) VALUES ('pdf_page',?,?,?,?,?)",(identity,literature_id,index,'',text))
            status='indexed' if any(t.strip() for t in pages) else 'no_text_layer'
            conn.execute('UPDATE literature_files SET index_status=?,indexed_checksum=? WHERE id=?',(status,fingerprint,file['id']))
        return dict(pages=len(pages),status=status)

    def search(self, *, query, limit=50, offset=0):
        query=query.strip()
        if not query:
            return {'items':[],'total':0}
        pattern='%'+query.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'
        with self.manager.transaction() as conn:
            # LIKE supports literal Chinese substrings as well as Latin terms. Results are paged at the backend.
            pdf_sql = '''
                SELECT 'pdf' kind,l.id literature_id,l.title,p.page_index,p.plain_text body,p.id entity_id,NULL source_json
                FROM literature_page_text p JOIN literature_files f ON f.id=p.literature_file_id JOIN literature_items l ON l.id=f.literature_id
                WHERE l.user_id=? AND l.is_deleted=0 AND f.is_deleted=0 AND f.index_status='indexed'
                  AND p.plain_text LIKE ? ESCAPE '\\' '''
            note_sql = '''
                SELECT 'note',l.id,l.title,COALESCE(json_extract(n.source_json,'$.page_index'),0),
                       COALESCE(n.title,'')||' '||n.markdown_text||' '||COALESCE(json_extract(n.source_json,'$.quote'),''),
                       n.id,n.source_json
                FROM {source}reading_notes n JOIN {parent}literature_items l ON l.id=n.literature_id
                WHERE n.user_id=? AND n.is_deleted=0 AND l.is_deleted=0
                  AND (COALESCE(n.title,'')||' '||n.markdown_text||' '||COALESCE(json_extract(n.source_json,'$.quote'),'')) LIKE ? ESCAPE '\\' '''
            annotation_sql = '''
                SELECT 'annotation',l.id,l.title,a.page_index,
                       COALESCE(a.selected_text,'')||' '||COALESCE(a.comment_text,''),a.id,NULL
                FROM {source}pdf_annotations a JOIN {parent}literature_items l ON l.id=a.literature_id
                WHERE l.user_id=? AND l.is_deleted=0 AND a.is_deleted=0
                  AND (COALESCE(a.selected_text,'')||' '||COALESCE(a.comment_text,'')) LIKE ? ESCAPE '\\' '''
            branches = [pdf_sql, note_sql.format(source="", parent=""), annotation_sql.format(source="", parent="")]
            args = [self.user, pattern] * 3
            vault = getattr(self.service, "life_vault", None)
            status = vault.status() if vault else {}
            vault_hits = []
            if status.get("unlocked"):
                with vault.connection_manager.read_connection() as private_conn:
                    private_tables = {row[0] for row in private_conn.execute(
                        "SELECT name FROM main.sqlite_master WHERE type='table'"
                    )}
                    for table, branch in (("reading_notes", note_sql), ("pdf_annotations", annotation_sql)):
                        if table in private_tables:
                            private_sql = branch.format(source="main.", parent="research.")
                            vault_hits.extend(tuple(row) for row in private_conn.execute(
                                private_sql, (self.user, pattern)
                            ))
            if len(query)>=3:
                match='"'+query.replace('"','""')+'"'
                candidates='SELECT entity_id FROM research_search_fts WHERE research_search_fts MATCH ?'
                branches = [f"{branch} AND {alias}.id IN ({candidates})"
                            for branch, alias in zip(branches, ("p", "n", "a"))]
                args = [self.user, pattern, match] * 3
            visible = " FROM hits"
            if vault_hits:
                # Bind vault hits in memory so both sources share one count and page order.
                branches.append("""
                    SELECT json_extract(value,'$[0]'), json_extract(value,'$[1]'),
                    json_extract(value,'$[2]'), json_extract(value,'$[3]'),
                    json_extract(value,'$[4]'), json_extract(value,'$[5]'),
                    json_extract(value,'$[6]') FROM json_each(?)""")
                args.append(json.dumps(vault_hits))
            sql = "WITH hits AS (" + " UNION ALL ".join(branches) + ") "
            if status.get("locked"):
                private = private_search_entities(conn, private_entity_ids(conn, self.user))
                hidden_literature = {identity for kind, identity in private if kind == "literature_item"}
                hidden_notes = {identity for kind, identity in private if kind == "reading_note"}
                hidden_annotations = {identity for kind, identity in private if kind == "pdf_annotation"}
                for table, hidden in (
                    ("reading_notes", hidden_notes),
                    ("pdf_annotations", hidden_annotations),
                ):
                    hidden.update(row[0] for row in conn.execute(
                        f"SELECT id, project_id, literature_id FROM {table} WHERE user_id=?", (self.user,)
                    ) if ("research_project", row[1]) in private or row[2] in hidden_literature)
                visible += (
                    " WHERE literature_id NOT IN (SELECT value FROM json_each(?))"
                    " AND (kind <> 'note' OR entity_id NOT IN (SELECT value FROM json_each(?)))"
                    " AND (kind <> 'annotation' OR entity_id NOT IN (SELECT value FROM json_each(?)))"
                )
                args.extend(json.dumps(sorted(ids)) for ids in
                            (hidden_literature, hidden_notes, hidden_annotations))
            count = conn.execute(sql + "SELECT COUNT(*)" + visible, args).fetchone()[0]
            items=[dict(r) for r in conn.execute(sql + 'SELECT *' + visible + ' ORDER BY title,page_index,kind,entity_id LIMIT ? OFFSET ?',args+[max(1,min(100,int(limit))),max(0,int(offset))])]
            for item in items:
                body=item.pop('body');start=max(0,body.lower().find(query.lower())-60)
                item['snippet']=('…' if start else '')+body[start:start+220]
            return dict(items=items,total=count)

    def export_notes(self, *, literature_ids=None, question_id=None, output_path=None, as_text=False):
        with self.manager.transaction() as conn:
            private = private_search_entities(conn, private_entity_ids(conn, self.user))
            if question_id:
                question=conn.execute('SELECT * FROM evidence_questions WHERE id=? AND user_id=?',(question_id,self.user)).fetchone()
                if not question:
                    raise ValidationError('研究问题不存在')
                if {("research_project", question["project_id"]), ("evidence_question", question_id)} & private:
                    raise ValidationError(DENIED)
                title=question['title']
                notes=[dict(r) for r in conn.execute('SELECT n.*,l.title literature_title,l.doi FROM question_notes q JOIN reading_notes n ON n.id=q.note_id JOIN literature_items l ON l.id=n.literature_id WHERE q.question_id=? AND n.is_deleted=0',(question_id,))]
            else:
                title='阅读笔记'
                notes=[]
                for identity in literature_ids or []:
                    literature=self._owned(conn,'literature_items',identity)
                    notes += [dict(r,literature_title=literature['title'],doi=literature['doi']) for r in conn.execute('SELECT * FROM reading_notes WHERE user_id=? AND literature_id=? AND is_deleted=0 ORDER BY created_at',(self.user,identity))]
            notes = [note for note in notes if ("reading_note", note["id"]) not in private
                     and ("literature_item", note["literature_id"]) not in private]
        lines=[f'# {title}','']
        for note in notes:
            source=json.loads(note['source_json']) if note['source_json'] else {}
            lines += [f"## {note['title']}",f"来源：{note['literature_title']}"+(f" · DOI: https://doi.org/{note['doi']}" if note.get('doi') else ''),
                f"文献 ID：{note['literature_id']} · 页码：{source['page_index']+1}" if source.get('file_id') and source.get('page_index') is not None else '笔记未记录原文页码',
                f"PDF SHA-256：{source.get('file_checksum','未记录')}",'']
            if source.get('quote'):
                lines += ['> '+source['quote'].replace('\n','\n> '),'']
            lines += [note['markdown_text'],'']
        if as_text:
            return dict(content='\n'.join(lines),count=len(notes))
        output=self._output_path(output_path,'notes','md')
        with output.open('x',encoding='utf-8') as stream:
            stream.write('\n'.join(lines))
        return dict(path=str(output),count=len(notes))

    def export_pdf(self, *, literature_id, output_path=None, project_id=None):
        from pypdf import PdfReader, PdfWriter
        from pypdf.annotations import FreeText, Highlight, Text
        from pypdf.generic import ArrayObject, FloatObject, NameObject
        state=self.service.research_workspace.open_document(user_id=self.user,literature_id=literature_id)
        annotations=self.service.research_workspace.list_annotations(user_id=self.user,literature_id=literature_id,project_id=project_id)
        reader=PdfReader(state['path']);writer=PdfWriter();writer.append(reader)
        skipped=0
        for annotation in annotations:
            index=annotation['page_index']
            if annotation.get('anchor_status')=='needs_repair' or not 0 <= index < len(reader.pages):
                skipped+=1;continue
            rects=annotation.get('normalized_rects') or []
            if annotation['annotation_type'] == 'text_box':
                self._export_text_box(writer, reader, annotation, index, rects, FreeText)
                continue
            if rects:
                for rect in rects:
                    page_index=int(rect.get('page_number',index+1))-1
                    if not 0<=page_index<len(reader.pages):
                        skipped+=1;continue
                    height=float(reader.pages[page_index].mediabox.height)
                    left,top,right,bottom=[float(rect[k]) for k in ('left','top','right','bottom')]
                    quad=ArrayObject([FloatObject(v) for v in (left,height-top,right,height-top,left,height-bottom,right,height-bottom)])
                    mark=Highlight(rect=(left,height-bottom,right,height-top),quad_points=quad,highlight_color=(annotation.get('color_hex') or '#FFFF00').lstrip('#')[-6:])
                    if annotation['annotation_type'] in {'underline','squiggly'}:
                        mark[NameObject('/Subtype')]=NameObject('/Underline' if annotation['annotation_type']=='underline' else '/Squiggly')
                    writer.add_annotation(page_number=page_index,annotation=mark)
            if annotation.get('comment_text') or not rects:
                writer.add_annotation(page_number=index,annotation=Text(rect=(20,20,40,40),text=(annotation.get('selected_text') or '')+'\n'+(annotation.get('comment_text') or '')))
        output=self._output_path(output_path,'annotated','pdf')
        with output.open('xb') as stream:
            writer.write(stream)
        return dict(path=str(output),skipped=skipped)

    @staticmethod
    def _export_text_box(writer, reader, annotation, index, rects, annotation_class):
        import math
        import re

        styles = {}
        for tag in annotation.get('tags') or []:
            prefix, key, value = (tag.split(':', 2) + ['', ''])[:3]
            if prefix == 'style':
                styles[key] = value

        def pdf_color(value, default=None):
            color = str(value or '').lstrip('#')
            return color if re.fullmatch(r'[0-9a-fA-F]{6}', color) else default

        font_size = styles.get('font_size')
        if font_size not in {'11', '13', '15', '18'}:
            font_size = '13'
        placement = (20, 20, 160, 54)
        for rect in rects:
            try:
                page = int(rect.get('page_number', index + 1)) - 1
                left, top, right, bottom = (float(rect[key]) for key in (
                    'left', 'top', 'right', 'bottom',
                ))
            except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
                continue
            if (0 <= page < len(reader.pages) and left < right and top < bottom
                    and all(math.isfinite(v) for v in (left, top, right, bottom))):
                height = float(reader.pages[page].mediabox.height)
                placement = (left, height - bottom, right, height - top)
                index = page
                break
        writer.add_annotation(page_number=index, annotation=annotation_class(
            text=annotation.get('comment_text') or '',
            rect=placement,
            font_size=f'{font_size}pt',
            font_color=pdf_color(annotation.get('color_hex'), '000000'),
            background_color=pdf_color(styles.get('bg')),
            border_color=pdf_color(styles.get('border')),
            bold=styles.get('bold') == '1',
        ))

    def _output_path(self,value,stem,extension):
        path=Path(value) if value else self.service.paths.base_dir/'exports'/f'{stem}-{uuid4().hex[:8]}.{extension}'
        path.parent.mkdir(parents=True,exist_ok=True)
        if path.exists():
            raise ValidationError('导出文件已存在，请选择新文件名')
        return path
