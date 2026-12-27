from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from uuid import uuid4

from youth_research.application.controlled_assets import asset_fields
from youth_research.application.life_vault_service import LifeVaultLockedError
from youth_research.domain.security_policy import ASSET_TYPE_SCHEMAS, LEGACY_ASSET_TYPE_MAP, canonical_asset_type, has_value
from youth_research.application.traceability_json import ASSET_JSON_FIELDS, EXPERIMENT_JSON_FIELDS, parse_fields, parse_json

from youth_research.application.research_paper_service import STAGES
from youth_research.application.task_calendar_service import ValidationError
from youth_research.domain.entities.base import utc_now_iso


DENIED = "Record unavailable while the life vault is locked"


def reject_schema_bypass(values):
    if {"enforce_schema", "legacy_compat"} & values.keys():
        raise ValidationError("Schema validation controls are internal")


class PersonalResearch:
    def __init__(self,service):
        self.service = service
        self.manager = service.connection_manager
        self.user = service.user_id

    def _locked_private_scope(self, conn):
        scope = getattr(self.service, "locked_private_scope", None)
        return scope(conn) if scope else (set(), set(), set())

    def _owned(self,conn,table,identity):
        row = conn.execute(f'SELECT * FROM {table} WHERE id=? AND user_id=? AND is_deleted=0',(identity,self.user)).fetchone()
        if row is None:
            raise ValidationError('记录不存在或不属于当前用户')
        from .life_vault_service import PRIVATE_TABLES, guard_private_write

        vault = getattr(self.service, "life_vault", None)
        if vault is not None:
            entity_type = next((kind for kind, name in PRIVATE_TABLES.items() if name == table), None)
            if entity_type is not None:
                try:
                    guard_private_write(conn, vault, self.user, entity_type, identity)
                except LifeVaultLockedError as error:
                    raise LifeVaultLockedError(DENIED) from error
        private, projects, _ = self._locked_private_scope(conn)
        if ((table == "research_projects" and identity in projects)
                or (table in {"research_assets", "experiment_records"} and row["project_id"] in projects)
                or (table == "research_assets" and ("research_asset", identity) in private)):
            raise LifeVaultLockedError(DENIED)
        return dict(row)

    def assets(self, *, project_id=None, asset_type=None, query='', tag='', status=None, offset=0, limit=50):
        with self.manager.transaction() as conn:
            where, args = ['a.user_id=?','a.is_deleted=0'],[self.user]
            private, projects, _ = self._locked_private_scope(conn)
            if project_id in projects:
                return dict(items=[], total=0)
            for column, ids in (("project_id", projects),
                                ("id", {identity for kind, identity in private if kind == "research_asset"})):
                if ids:
                    where.append(f"a.{column} NOT IN (SELECT value FROM json_each(?))")
                    args.append(json.dumps(sorted(ids)))
            for key,value in [('project_id',project_id),('verification_status',status)]:
                if value:
                    where.append(f'a.{key}=?');args.append(value)
            if asset_type:
                canonical = canonical_asset_type(asset_type)
                legacy = {key for key, kind in LEGACY_ASSET_TYPE_MAP.items() if kind == canonical}
                types = sorted(legacy | {canonical})
                where.append(f"(a.canonical_asset_type=? OR a.asset_type IN ({','.join('?' for _ in types)}))")
                args.extend([canonical, *types])
            if query:
                where.append("(a.name LIKE ? OR COALESCE(a.description,'') LIKE ?)");args += [f'%{query}%']*2
            if tag:
                where.append('EXISTS(SELECT 1 FROM json_each(a.tags_json) WHERE value=?)');args.append(tag)
            predicate = ' AND '.join(where)
            count = conn.execute(f'SELECT COUNT(*) FROM research_assets a WHERE {predicate}',args).fetchone()[0]
            items = [dict(r) for r in conn.execute(f'SELECT a.*,p.name project_name FROM research_assets a JOIN research_projects p ON p.id=a.project_id WHERE {predicate} ORDER BY a.updated_at DESC,a.id LIMIT ? OFFSET ?',args+[max(1,min(200,int(limit))),max(0,int(offset))])]
            return dict(items=items,total=count)

    def asset_detail(self, *, asset_id):
        with self.manager.read_connection() as conn:
            asset = self._owned(conn,'research_assets',asset_id)
            private, _, _ = self._locked_private_scope(conn)
            versions = [dict(r) for r in conn.execute('SELECT * FROM asset_versions WHERE asset_id=? ORDER BY created_at DESC,rowid DESC',(asset_id,))]
            for version in versions:
                version['recoverable'] = self.snapshot_recoverable(version)
            dependencies = [dict(row) for row in conn.execute("""
                SELECT d.*, a.name target_name FROM asset_dependencies d
                JOIN research_assets a ON a.id=d.target_asset_id WHERE d.source_asset_id=?
            """, (asset_id,)) if ("research_asset", row["target_asset_id"]) not in private]
            experiments = [dict(row) for row in conn.execute("""
                SELECT e.*, b.role, v.version_label, v.id version_id FROM experiment_records e
                JOIN experiment_asset_versions b ON b.experiment_id=e.id
                JOIN asset_versions v ON v.id=b.version_id WHERE v.asset_id=? AND e.is_deleted=0
            """, (asset_id,)) if ("experiment", row["id"]) not in private]
            paper_uses = [dict(row) for row in conn.execute("""
                SELECT u.*, p.title paper_title FROM asset_paper_uses u
                JOIN papers p ON p.id=u.paper_id WHERE u.asset_id=?
            """, (asset_id,)) if ("paper", row["paper_id"]) not in private]
            return dict(
                asset=asset, versions=versions, dependencies=dependencies, experiments=experiments,
                paper_uses=paper_uses, malformed_fields=parse_fields(asset, ASSET_JSON_FIELDS)[1],
            )

    def asset_preview(self, *, asset_id):
        with self.manager.transaction() as conn:
            asset = self._owned(conn, 'research_assets', asset_id)
        path = Path(asset['managed_path'] or asset['original_path'] or '')
        if not path.is_file():
            raise ValidationError('文件不存在，请先重定位')
        if path.suffix.lower() in {'.txt','.md','.csv','.tsv','.json','.yaml','.yml','.toml','.py','.r','.sql','.bib','.ris','.log','.ini','.xml','.html','.tex'}:
            with path.open('rb') as stream:
                data = stream.read(65537)
            return dict(kind='text', text=data[:65536].decode('utf-8-sig',errors='replace'), truncated=len(data)>65536)
        if path.suffix.lower() in {'.png','.jpg','.jpeg','.webp','.bmp'}:
            return dict(kind='image', path=str(path))
        return dict(kind='unsupported', text='此格式暂不支持内嵌预览，可从详情中的文件位置打开。')

    def asset_schemas(self):
        return {"schemas": dict(ASSET_TYPE_SCHEMAS)}

    def asset_create(self, *, storage_mode=None, managed_copy=False, **values):
        reject_schema_bypass(values)
        if storage_mode is None:
            if values.get("source_path"):
                storage_mode = "managed_copy" if managed_copy else "reference"
            else:
                storage_mode = "external_link" if values.get("external_url") else "reference"
        return {"asset_id": self.service.research.add_asset(
            user_id=self.user, enforce_schema=True, legacy_compat=False, storage_mode=storage_mode, **values,
        )}

    def project_security(self, *, project_id, default_confidentiality_level):
        if default_confidentiality_level not in {"internal", "restricted", "confidential"}:
            raise ValidationError("Invalid confidentiality level")
        with self.manager.transaction() as conn:
            project = self._owned(conn, "research_projects", project_id)
            conn.execute("""UPDATE research_projects SET default_confidentiality_level=?,
                updated_at=?, version=version+1 WHERE id=?""",
                (default_confidentiality_level, utc_now_iso(), project_id))
            self.service.research._log(
                conn, self.user, "research", "update", "research_project", project_id,
                before={"default_confidentiality_level": project["default_confidentiality_level"]},
                after={"default_confidentiality_level": default_confidentiality_level},
            )
        return {"saved": True}

    def asset_update(self, *, asset_id, name=None, tags=None, description=None, asset_type=None,
                     **controls):
        reject_schema_bypass(controls)
        with self.manager.transaction() as conn:
            asset = self._owned(conn,'research_assets',asset_id)
            if name is not None and not name.strip():
                raise ValidationError('资产名称不能为空')
            if controls or asset_type is not None:
                project = self._owned(conn, 'research_projects', asset['project_id'])
                fields = asset_fields(
                    asset_type=asset_type if asset_type is not None else asset['asset_type'],
                    project_id=asset['project_id'], existing=asset, enforce_schema=True,
                    default_confidentiality=project['default_confidentiality_level'], **controls,
                )
                assignments = ", ".join(f"{key}=?" for key in fields)
                conn.execute(f"UPDATE research_assets SET {assignments} WHERE id=?", (*fields.values(), asset_id))
            conn.execute('UPDATE research_assets SET name=?,tags_json=?,description=?,updated_at=?,version=version+1 WHERE id=?',
                (name.strip() if name else asset['name'],json.dumps(tags,ensure_ascii=False) if tags is not None else asset['tags_json'],description if description is not None else asset['description'],utc_now_iso(),asset_id))
        return {'saved':True}

    def asset_verify(self, *, asset_ids, progress=None):
        result = []
        for index,identity in enumerate(asset_ids):
            if progress:
                progress(index,len(asset_ids),identity)
            with self.manager.transaction() as conn:
                self._owned(conn,'research_assets',identity)
            try:
                status = self.service.research.verify_asset_hash(asset_id=identity)
            except OSError:
                status = 'inaccessible'
            result.append(dict(asset_id=identity,status=status))
        return {'items':result}

    def asset_version(self, *, asset_id, version_label, change_notes=None):
        with self.manager.read_connection() as conn:
            self._owned(conn, "research_assets", asset_id)
        return {'version_id':self.service.research.create_asset_version(user_id=self.user,asset_id=asset_id,version_label=version_label,change_notes=change_notes)}

    def asset_restore(self, *, asset_id, version_id):
        with self.manager.read_connection() as conn:
            self._owned(conn, "research_assets", asset_id)
        return {'version_id':self.service.research.restore_asset_version(user_id=self.user,asset_id=asset_id,version_id=version_id)}

    def asset_relocate(self, *, asset_id, path, accept_changed=False):
        with self.manager.read_connection() as conn:
            self._owned(conn, "research_assets", asset_id)
        return {'version_id':self.service.research.relocate_asset(user_id=self.user,asset_id=asset_id,path=path,accept_changed=accept_changed)}

    def asset_import(self, *, project_id, paths, asset_type='data', managed_copy=True, progress=None, **controls):
        reject_schema_bypass(controls)
        from .life_vault_service import guard_private_write

        from .resource_ownership import authenticated_import_mode, validate_import_paths

        vault = getattr(self.service, "life_vault", None)
        with self.manager.read_connection() as conn:
            validate_import_paths(conn, self.manager, self.user, {"paths": paths}, "paths",
                                  authenticated=authenticated_import_mode(conn, vault), vault=vault,
                                  allow_owned_asset_snapshot=True)
            guard_private_write(
                conn, vault, self.user, "research_project", project_id,
                ("paper", controls.get("paper_id")), ("task", controls.get("task_id")),
                ("advisor_item", controls.get("advisor_item_id")),
            )
        results = []
        for index,value in enumerate(paths):
            if progress:
                progress(index,len(paths),Path(value).name)
            try:
                identity = self.service.research.add_asset(user_id=self.user,project_id=project_id,name=Path(value).name,
                    asset_type=asset_type,source_path=Path(value),storage_mode='managed_copy' if managed_copy else 'reference', enforce_schema=True, legacy_compat=False, **controls)
                results.append(dict(path=value,asset_id=identity,status='imported'))
            except (OSError, ValidationError) as error:
                results.append(dict(path=value,status='error',error=str(error)))
        return {'items':results}

    def stages(self, *, project_id, stage=None, status=None, notes=None):
        if not isinstance(project_id, str) or not project_id.strip():
            raise ValidationError('项目编号无效')
        with self.manager.transaction() as conn:
            self._owned(conn,'research_projects',project_id)
            if stage is not None or status is not None:
                if stage not in STAGES or status not in ('not_started','in_progress','completed','needs_review'):
                    raise ValidationError('阶段或状态无效')
                conn.execute('INSERT INTO project_stage_states VALUES (?,?,?,?,?) ON CONFLICT(project_id,stage) DO UPDATE SET status=excluded.status,notes=excluded.notes,updated_at=excluded.updated_at',(project_id,stage,status,notes,utc_now_iso()))
                self.service.research._log(conn,self.user,'research','update','research_project',project_id,after=dict(stage=stage,status=status,notes=notes))
            saved = {r['stage']:dict(r) for r in conn.execute('SELECT * FROM project_stage_states WHERE project_id=?',(project_id,))}
            if stage is not None:
                current = next(
                    (name for state in ('in_progress', 'needs_review', 'completed')
                     for name in reversed(STAGES) if saved.get(name, {}).get('status') == state),
                    STAGES[0],
                )
                conn.execute(
                    'UPDATE research_projects SET current_stage=?, updated_at=?, version=version+1 WHERE id=? AND user_id=?',
                    (current, utc_now_iso(), project_id, self.user),
                )
            return {'items':[saved.get(s,dict(project_id=project_id,stage=s,status='not_started',notes=None)) for s in STAGES]}

    def snapshot_recoverable(self, version):
        if version["snapshot_status"] != "available" or not version["snapshot_path"]:
            return False
        try:
            return self.service.research._file_info(Path(version["snapshot_path"]))["checksum"] == version["checksum_sha256"]
        except (OSError, ValidationError):
            return False

    def experiment_detail(self, *, experiment_id):
        with self.manager.read_connection() as conn:
            return self._experiment_detail(conn, experiment_id)

    def _experiment_detail(self, conn, experiment_id):
        experiment = self._owned(conn, 'experiment_records', experiment_id)
        private, _, _ = self._locked_private_scope(conn)
        bound_versions = [dict(row) for row in conn.execute("""
            SELECT b.role, b.version_id, v.*, a.name asset_name
            FROM experiment_asset_versions b JOIN asset_versions v ON v.id=b.version_id
            JOIN research_assets a ON a.id=v.asset_id
            WHERE b.experiment_id=? AND a.is_deleted=0 AND a.user_id=?
            ORDER BY b.role, b.version_id""", (experiment_id, self.user))]
        for binding in bound_versions:
            binding["recoverable"] = self.snapshot_recoverable(binding)
        present = {binding["role"] for binding in bound_versions if binding["recoverable"]}
        bindings = [binding for binding in bound_versions
                    if ("research_asset", binding["asset_id"]) not in private]
        values, malformed = parse_fields(experiment, EXPERIMENT_JSON_FIELDS)
        reasons = values["na_reasons_json"] or {}
        exempt = {role for role, reason in reasons.items() if isinstance(reason, str) and has_value(reason)}
        missing = [
            role for role in ("data", "code", "config", "environment", "output")
            if role not in present and role not in exempt
        ]
        visible_versions = {binding["version_id"] for binding in bindings}
        uses = [dict(row) for row in conn.execute("""
            SELECT DISTINCT u.*, p.title paper_title FROM asset_paper_uses u
            JOIN experiment_asset_versions b ON b.version_id=u.version_id
            JOIN papers p ON p.id=u.paper_id
            WHERE b.experiment_id=? AND p.user_id=? AND p.is_deleted=0""", (experiment_id, self.user))
            if row["version_id"] in visible_versions
            and ("research_asset", row["asset_id"]) not in private
            and ("paper", row["paper_id"]) not in private]
        return dict(experiment=experiment, bindings=bindings, missing_roles=missing, paper_uses=uses, malformed_fields=malformed)

    def experiment_bind(self, *, experiment_id, bindings=None, **changes):
        with self.manager.transaction() as conn:
            experiment = self._owned(conn,'experiment_records',experiment_id)
            private, _, _ = self._locked_private_scope(conn)
            existing = set()
            if bindings is not None:
                for row in conn.execute("""
                    SELECT b.role, b.version_id, v.asset_id FROM experiment_asset_versions b
                    JOIN asset_versions v ON v.id=b.version_id WHERE b.experiment_id=?
                """, (experiment_id,)):
                    if ("research_asset", row["asset_id"]) in private:
                        raise LifeVaultLockedError(DENIED)
                    existing.add((row["role"], row["version_id"]))
            verified = []
            for item in bindings or ():
                if (item["role"], item["version_id"]) in existing:
                    verified.append(item)
                    continue
                version = conn.execute('SELECT v.*,a.project_id,a.user_id FROM asset_versions v JOIN research_assets a ON a.id=v.asset_id WHERE v.id=? AND a.is_deleted=0',(item['version_id'],)).fetchone()
                if version and ("research_asset", version["asset_id"]) in private:
                    raise LifeVaultLockedError(DENIED)
                if not version or version['user_id']!=self.user or version['project_id']!=experiment['project_id']:
                    raise ValidationError('实验只能关联本项目的具体资产版本')
                if item['role'] not in {'data','code','config','output','environment'}:
                    raise ValidationError('实验资产角色无效')
                if not self.snapshot_recoverable(version):
                    raise ValidationError("Snapshot unavailable or checksum mismatch")
                verified.append(item)
            if bindings is not None:
                conn.execute('DELETE FROM experiment_asset_versions WHERE experiment_id=?',(experiment_id,))
                for item in verified:
                    conn.execute('INSERT INTO experiment_asset_versions VALUES (?,?,?)',(experiment_id,item['version_id'],item['role']))
            json_fields = {"parameters": "parameters_json", "environment": "environment_json", "na_reasons": "na_reasons_json"}
            allowed = {"code_commit", "random_seed", "run_log_path", "run_log_excerpt",
                       "failure_reason", "responsible_person", "device_info", "reproducible"}
            fields = {}
            for key, value in changes.items():
                if key in json_fields:
                    if value is None and key in {"parameters", "environment"}:
                        continue
                    if not isinstance(value, dict) and (value is not None or key == "na_reasons"):
                        raise ValidationError("Expected traceability object")
                    fields[json_fields[key]] = None if value is None else json.dumps(value, ensure_ascii=False)
                elif key in json_fields.values():
                    decoded, malformed = parse_json(value, object_only=value is not None)
                    if malformed:
                        raise ValidationError("Invalid traceability JSON")
                    if key == "na_reasons_json" and not isinstance(decoded, dict):
                        raise ValidationError("Expected N/A reasons object")
                    fields[key] = None if decoded is None else json.dumps(decoded, ensure_ascii=False)
                elif key in allowed:
                    fields[key] = value
                else:
                    raise ValidationError("Unknown traceability field")
            fields["updated_at"] = utc_now_iso()
            assignments = ", ".join(f"{key}=?" for key in fields)
            conn.execute(f"UPDATE experiment_records SET {assignments}, version=version+1 WHERE id=?",
                         (*fields.values(), experiment["id"]))
            return {'saved':True}

    def paper_use(self, *, asset_id, version_id, paper_id, location):
        with self.manager.transaction() as conn:
            self._owned(conn,'research_assets',asset_id)
            self._owned(conn,'papers',paper_id)
            if not location.strip() or not conn.execute('SELECT 1 FROM asset_versions WHERE id=? AND asset_id=?',(version_id,asset_id)).fetchone():
                raise ValidationError('请选择资产版本并填写论文使用位置，例如 Figure 2a')
            identity = str(uuid4())
            conn.execute('INSERT INTO asset_paper_uses VALUES (?,?,?,?,?,?)',(identity,asset_id,version_id,paper_id,location,utc_now_iso()))
            return {'id':identity}

    def submission_scope(self, conn, *, project_id=None, paper_id=None, asset_ids=None, recoverable=None):
        if asset_ids is not None and (
            not isinstance(asset_ids, (list, tuple, set))
            or any(not isinstance(identity, str) or not identity.strip() for identity in asset_ids)
        ):
            raise ValidationError("Expected a collection of asset IDs")
        if paper_id is not None:
            if not isinstance(paper_id, str) or not paper_id.strip():
                raise ValidationError("Invalid paper ID")
            self._owned(conn, "papers", paper_id)
            if asset_ids:
                raise ValidationError("Asset IDs cannot be combined with a paper scope")
        assets = {row["id"]: dict(row) for row in conn.execute(
            "SELECT * FROM research_assets WHERE user_id=? AND is_deleted=0 ORDER BY id", (self.user,),
        )}
        versions = {row["id"]: dict(row) for row in conn.execute(
            """SELECT v.* FROM asset_versions v JOIN research_assets a ON a.id=v.asset_id
               WHERE a.user_id=? AND a.is_deleted=0 ORDER BY v.created_at,v.id""", (self.user,),
        )}
        uses = [dict(row) for row in conn.execute(
            """SELECT u.* FROM asset_paper_uses u JOIN papers p ON p.id=u.paper_id
               WHERE p.user_id=? AND p.is_deleted=0 ORDER BY u.id""", (self.user,),
        ) if row["version_id"] in versions and (paper_id is None or row["paper_id"] == paper_id)]
        experiments = {row["id"]: dict(row) for row in conn.execute(
            "SELECT * FROM experiment_records WHERE user_id=? AND is_deleted=0 ORDER BY id", (self.user,),
        )}
        bindings = [dict(row) for row in conn.execute(
            "SELECT * FROM experiment_asset_versions ORDER BY experiment_id,version_id,role"
        ) if row["experiment_id"] in experiments and row["version_id"] in versions]
        dependencies = [dict(row) for row in conn.execute("SELECT * FROM asset_dependencies ORDER BY id")
                        if row["source_asset_id"] in assets and row["target_asset_id"] in assets]
        project_assets = {key for key, asset in assets.items() if asset["project_id"] == project_id}
        if asset_ids is not None and not set(asset_ids) <= project_assets:
            raise ValidationError("Asset outside project scope")
        selected_assets = (set(project_assets if asset_ids is None else asset_ids)
                           if paper_id is None else {use["asset_id"] for use in uses})
        if paper_id is not None and project_id is not None:
            linked_projects = {row[0] for row in conn.execute(
                "SELECT project_id FROM project_paper_links WHERE paper_id=?", (paper_id,),
            )}
            if (linked_projects and project_id not in linked_projects) or not selected_assets <= project_assets:
                raise ValidationError("Paper does not belong to the selected project scope")
        selected_versions = {use["version_id"] for use in uses} if paper_id is not None else set()
        selected_experiments = {
            key for key, row in experiments.items()
            if paper_id is None and asset_ids is None and row["project_id"] == project_id
        }
        recoverable = recoverable or self.snapshot_recoverable
        candidates = {}
        if paper_id is not None:
            for version in reversed(list(versions.values())):
                if version["snapshot_status"] == "available":
                    candidates.setdefault(version["asset_id"], []).append(version)
        while True:
            previous = (len(selected_assets), len(selected_versions), len(selected_experiments))
            upstream = {row["target_asset_id"] for row in dependencies if row["source_asset_id"] in selected_assets}
            selected_assets.update(upstream)
            if paper_id is None:
                selected_versions.update(key for key, row in versions.items() if row["asset_id"] in selected_assets)
            selected_experiments.update(row["experiment_id"] for row in bindings
                                        if row["version_id"] in selected_versions)
            selected_versions.update(row["version_id"] for row in bindings
                                     if row["experiment_id"] in selected_experiments)
            selected_assets.update(versions[key]["asset_id"] for key in selected_versions)
            if previous == (len(selected_assets), len(selected_versions), len(selected_experiments)):
                scoped = dict(
                    assets=[assets[key] for key in sorted(selected_assets)],
                    versions=[versions[key] for key in selected_versions],
                )
                unresolved = self.resolve_submission_versions(scoped, candidates, recoverable)
                if len(scoped["versions"]) == len(selected_versions):
                    break
                selected_versions.update(row["id"] for row in scoped["versions"])
        return unresolved, dict(
            assets=scoped["assets"],
            versions=[row for key, row in versions.items() if key in selected_versions],
            experiments=[row for key, row in experiments.items() if key in selected_experiments],
            dependencies=[row for row in dependencies if row["source_asset_id"] in selected_assets],
            bindings=[row for row in bindings if row["experiment_id"] in selected_experiments],
            paper_uses=[row for row in uses if row["version_id"] in selected_versions],
        )

    @staticmethod
    def resolve_submission_versions(scope, candidates, recoverable):
        versioned = {row["asset_id"] for row in scope["versions"]}
        unresolved = []
        for asset in scope["assets"]:
            identity = asset["id"]
            if identity in versioned:
                continue
            choices = sorted(
                candidates.get(identity, ()),
                key=lambda version: version["version_label"] != asset["current_version_label"],
            )
            selected = next((version for version in choices if recoverable(version)), None)
            if selected is None:
                unresolved.append(asset)
            else:
                scope["versions"].append(selected)
        return unresolved

    def export_package(self, *, project_id=None, paper_id=None, asset_ids=None, output_path=None, progress=None):
        if project_id is None and paper_id is None:
            raise ValidationError("Select a project or paper to export")
        from youth_research.application.pre_submission_check_service import private_submission_scope
        from youth_research.application.life_vault_service import private_entity_ids, private_search_entities

        with self.manager.read_connection() as conn:
            if project_id is not None:
                project = self._owned(conn, "research_projects", project_id)
            unresolved, scope = self.submission_scope(
                conn, project_id=project_id, paper_id=paper_id, asset_ids=asset_ids,
            )
            target = project if paper_id is None else self._owned(conn, "papers", paper_id)
            private = private_search_entities(conn, private_entity_ids(conn, self.user))
            if private_submission_scope(
                conn, user_id=self.user, scope=scope, project_id=project_id, paper_id=paper_id, private=private,
            ):
                raise ValidationError("F30: Research export contains private data")
            scope["paper_uses"] = [
                row for row in scope["paper_uses"] if ("paper", str(row["paper_id"])) not in private
            ]
        from youth_research.application.pre_submission_check_service import (
            _contains_secret, _redact_value, scan_file,
        )

        if unresolved:
            names = ", ".join(_redact_value(asset["name"]) for asset in unresolved)
            raise ValidationError(f"Assets without an exportable version: {names}")
        versions = scope["versions"]

        if any(row.get("data_classification") == "life_private" for row in scope["assets"]):
            raise ValidationError("Private life assets cannot be exported in a research package")
        for row in (*scope["assets"], *versions):
            self.service.research._protect_vault_paths(
                row.get("snapshot_path"), row.get("original_path"), row.get("managed_path"),
            )
        if any(_contains_secret(row) for rows in ([target], *scope.values()) for row in rows):
            raise ValidationError("导出范围检测到凭据 ***，请移除后重试")
        output = Path(output_path) if output_path else self.service.paths.base_dir/'exports'/f'materials-{uuid4().hex[:8]}.zip'
        self.service.research._protect_vault_paths(output)
        output.parent.mkdir(parents=True,exist_ok=True)
        if output.exists():
            raise ValidationError('导出目标已存在，请换一个文件名')
        partial = output.with_name(output.name+'.'+uuid4().hex+'.partial')
        manifest = dict(format='DWS-materials-1',created_at=utc_now_iso(),target=target, **scope, warnings=[])
        try:
            with zipfile.ZipFile(partial,'x',compression=zipfile.ZIP_DEFLATED) as archive:
                for index,version in enumerate(versions):
                    if progress:
                        progress(index,len(versions),version['version_label'])
                    path = Path(version['snapshot_path']) if version['snapshot_path'] else None
                    if version['snapshot_status']!='available' or not path or not path.is_file():
                        manifest['warnings'].append(f"{version['id']}: 仅有版本记录或快照缺失")
                        version['package_path'] = None
                        continue
                    if scan_file(path)[0]:
                        raise ValidationError("导出快照检测到凭据 ***，请移除后重试")
                    name = f"files/{version['asset_id']}/{version['id']}/{path.name}"
                    # Hash the exact bytes written, rejecting concurrent corruption.
                    digest = hashlib.sha256()
                    with path.open('rb') as source, archive.open(name,'w',force_zip64=True) as destination:
                        while chunk := source.read(1024*1024):
                            if progress:
                                progress(index,len(versions),path.name)
                            destination.write(chunk);digest.update(chunk)
                    if digest.hexdigest()!=version['checksum_sha256']:
                        raise ValidationError(f'快照校验失败：{_redact_value(version["version_label"])}')
                    version['package_path'] = name
                archive.writestr('manifest.json',json.dumps(manifest,ensure_ascii=False,indent=2))
                archive.writestr('README.md','# 科研材料包\n\nmanifest.json 保存资产版本、SHA-256、实验输入/输出、代码提交、参数、环境与论文使用位置。\n文件位于 files/，无需原软件即可读取。metadata_only 记录没有可恢复文件；详见 warnings。\n')
            partial.rename(output)
            return dict(path=str(output),warnings=manifest['warnings'],asset_count=len(scope["assets"]),version_count=len(versions))
        finally:
            partial.unlink(missing_ok=True)
