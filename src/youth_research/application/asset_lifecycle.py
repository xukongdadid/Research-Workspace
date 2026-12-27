"""File lifecycle operations. Snapshots are never used as writable current files."""
from __future__ import annotations

import shutil
from pathlib import Path

from youth_research.application.controlled_assets import asset_fields
from uuid import uuid4

from youth_research.application.life_vault_service import guard_private_write
from youth_research.application.task_calendar_service import ValidationError
from youth_research.domain.entities.base import utc_now_iso


class AssetLifecycle:
    def _protect_vault_paths(self, *paths):
        for path in paths:
            if path is not None:
                self._validate_asset_source(None, "local", path, authenticated=False)

    def _validate_asset_source(self, conn, user_id, path, *, authenticated=None, snapshot=False):
        from .resource_ownership import authenticated_import_mode, import_archive_root, validate_import_source_path

        vault = getattr(self, "life_vault", None)
        if authenticated is None:
            authenticated = authenticated_import_mode(conn, vault)
        archive = getattr(self, "vault_base_dir", None) or import_archive_root(self.connection_manager, vault)
        return validate_import_source_path(
            conn, archive, user_id, path,
            authenticated=authenticated, allow_owned_asset_snapshot=snapshot, vault=vault,
        )

    def _copy_verified(self, source: Path, target: Path, created: list[Path]):
        self._protect_vault_paths(source, target)
        before = self._file_info(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive create prevents accidental overwrites even if identifiers collide.
        with target.open('xb') as output:
            created.append(target)
            with source.open('rb') as stream:
                progress = getattr(self.connection_manager._local,'file_progress',None)
                if progress is None:
                    shutil.copyfileobj(stream, output, 1024 * 1024)
                else:
                    copied=0
                    while chunk := stream.read(1024*1024):
                        progress(copied,before['size'],f'复制 {source.name}')
                        output.write(chunk)
                        copied += len(chunk)
        after = self._file_info(target)
        if before['checksum'] != after['checksum'] or self._file_info(source)['checksum'] != before['checksum']:
            raise ValidationError('复制期间源文件发生变化，请重试')
        return after

    def _cleanup_copies(self, created):
        for path in reversed(created):
            path.unlink(missing_ok=True)
            # Remove only empty directories allocated below the managed root.
            parent = path.parent
            while parent != self.managed_root and parent.is_relative_to(self.managed_root):
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent

    def add_asset(self, *, user_id, project_id, name, asset_type, source_path=None,
                  external_url=None, storage_mode='reference', description=None,
                  data_source=None, environment_info=None, reproduction_steps=None, enforce_schema=True, legacy_compat=False, **controls):
        if not name.strip():
            raise ValidationError('资产名称不能为空')
        if storage_mode not in {'reference','managed_copy','external_link'}:
            raise ValidationError('资产存储方式无效')
        if storage_mode != 'external_link' and source_path is None:
            raise ValidationError('本地资产必须提供源文件路径')
        if storage_mode == 'external_link' and not external_url:
            raise ValidationError('请填写来源链接')
        asset_id, version_id = str(uuid4()), str(uuid4())
        created = []
        try:
            with self.connection_manager.transaction() as conn:
                guard_private_write(
                    conn, getattr(self, "life_vault", None), user_id, "research_project", project_id,
                    ("paper", controls.get("paper_id")), ("task", controls.get("task_id")),
                    ("advisor_item", controls.get("advisor_item_id")),
                )
                project = conn.execute('SELECT default_confidentiality_level FROM research_projects WHERE id=? AND user_id=? AND is_deleted=0', (project_id,user_id)).fetchone()
                if project is None:
                    raise ValidationError('科研项目不存在')
                fields = asset_fields(asset_type=asset_type, project_id=project_id,
                                      default_confidentiality=project[0],
                                      enforce_schema=enforce_schema and not legacy_compat, **controls)
                fields.pop("asset_type")
                original = None
                managed = snapshot = None
                info = dict(checksum=None,size=None,modified=None)
                if source_path is not None:
                    source = self._validate_asset_source(conn, user_id, source_path, snapshot=True)
                    original = str(source)
                    base = self.managed_root / project_id / asset_id
                    if storage_mode == 'managed_copy':
                        current = base / 'current' / version_id / source.name
                        info = self._copy_verified(source,current,created)
                        managed = str(current.resolve())
                        source = current
                    # Explicit initial snapshot also protects referenced files against later changes.
                    target = base / 'versions' / version_id / source.name
                    info = self._copy_verified(source,target,created)
                    snapshot = str(target.resolve())
                now = utc_now_iso()
                source_type = {'reference':'local_path','managed_copy':'managed_copy','external_link':'external_link'}[storage_mode]
                conn.execute('''INSERT INTO research_assets(id,user_id,project_id,name,asset_type,description,source_type,
                    original_path,managed_path,external_url,current_version_label,checksum_sha256,file_size_bytes,
                    file_modified_at,verification_status,data_source,environment_info,reproduction_steps,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,'v1',?,?,?,?,?,?,?,?,?)''',
                    (asset_id,user_id,project_id,name.strip(),asset_type,description,source_type,original,managed,external_url,
                     info['checksum'],info['size'],info['modified'],'normal' if snapshot else 'not_checked',data_source,environment_info,reproduction_steps,now,now))
                assignments = ", ".join(f"{key}=?" for key in fields)
                conn.execute(f"UPDATE research_assets SET {assignments} WHERE id=?", (*fields.values(), asset_id))
                conn.execute('''INSERT INTO asset_versions(id,asset_id,version_label,description,original_path,managed_path,
                    checksum_sha256,file_size_bytes,file_modified_at,change_notes,created_at,created_by_user_id,snapshot_path,snapshot_status)
                    VALUES (?,?,'v1',?,?,?,?,?,?,'initial',?,?,?,?)''',
                    (version_id,asset_id,description,original,managed,info['checksum'],info['size'],info['modified'],now,user_id,snapshot,'available' if snapshot else 'metadata_only'))
                self._log(conn,user_id,'research','create','research_asset',asset_id)
            return asset_id
        except BaseException:
            self._cleanup_copies(created)
            raise

    def create_asset_version(self, *, user_id, asset_id, version_label, change_notes=None, source_path=None):
        if not version_label.strip():
            raise ValidationError('版本名称不能为空')
        created = []
        try:
            with self.connection_manager.transaction() as conn:
                guard_private_write(conn, getattr(self, "life_vault", None), user_id, "research_asset", asset_id)
                asset = self._asset(conn,asset_id)
                if asset['user_id'] != user_id:
                    raise ValidationError('资产不属于当前用户')
                if conn.execute('SELECT 1 FROM asset_versions WHERE asset_id=? AND version_label=?',(asset_id,version_label)).fetchone():
                    raise ValidationError('版本名称已经存在')
                value = source_path or asset['managed_path'] or asset['original_path']
                if not value:
                    raise ValidationError('外部链接没有可保存的文件，请先导入本地文件')
                source = self._validate_asset_source(conn, user_id, value, snapshot=True)
                version_id = str(uuid4())
                base = self.managed_root / asset['project_id'] / asset_id
                target = base / 'versions' / version_id / source.name
                info = self._copy_verified(source,target,created)
                managed = asset['managed_path']
                original = asset['original_path']
                if source_path:
                    # A restore/replacement gets its own writable current file; originals remain untouched.
                    current = base / 'current' / version_id / source.name
                    self._copy_verified(target,current,created)
                    managed = str(current.resolve())
                now = utc_now_iso()
                conn.execute('''INSERT INTO asset_versions(id,asset_id,version_label,description,original_path,managed_path,
                    checksum_sha256,file_size_bytes,file_modified_at,change_notes,created_at,created_by_user_id,snapshot_path,snapshot_status)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'available')''',
                    (version_id,asset_id,version_label,asset['description'],original,managed,info['checksum'],info['size'],info['modified'],change_notes,now,user_id,str(target.resolve())))
                conn.execute('''UPDATE research_assets SET current_version_label=?,checksum_sha256=?,file_size_bytes=?,file_modified_at=?,
                    managed_path=?,source_type=CASE WHEN ? IS NOT NULL THEN 'managed_copy' ELSE source_type END,
                    verification_status='normal',updated_at=?,version=version+1 WHERE id=?''',
                    (version_label,info['checksum'],info['size'],info['modified'],managed,managed,now,asset_id))
                self._log(conn,user_id,'research','update','research_asset',asset_id,after={'version_id':version_id,'change_notes':change_notes})
            return version_id
        except BaseException:
            self._cleanup_copies(created)
            raise

    def restore_asset_version(self, *, user_id, asset_id, version_id):
        conn = self.connection_manager.connect()
        try:
            asset = self._asset(conn,asset_id)
            version = conn.execute('SELECT * FROM asset_versions WHERE id=? AND asset_id=?',(version_id,asset_id)).fetchone()
            if asset['user_id'] != user_id or version is None:
                raise ValidationError('资产版本不存在')
            if version['snapshot_status'] != 'available' or not version['snapshot_path']:
                raise ValidationError('此历史版本仅有版本记录，无法恢复')
            path = Path(version['snapshot_path'])
            if self._file_info(path)['checksum'] != version['checksum_sha256']:
                raise ValidationError('历史快照校验失败，已停止恢复')
            return self.create_asset_version(user_id=user_id,asset_id=asset_id,
                version_label=f"恢复-{version['version_label']}-{str(uuid4())[:8]}",
                change_notes=f'恢复自版本 {version_id}',source_path=path)
        finally:
            conn.close()

    def relocate_asset(self, *, user_id, asset_id, path, accept_changed=False):
        conn = self.connection_manager.connect()
        try:
            asset = self._asset(conn,asset_id)
            if asset['user_id'] != user_id:
                raise ValidationError('资产不属于当前用户')
            path = self._validate_asset_source(conn, user_id, path, snapshot=True)
            info = self._file_info(path)
            if info['checksum'] != asset['checksum_sha256'] and not accept_changed:
                raise ValidationError('内容与原文件不同；请确认作为新版本接收')
        finally:
            conn.close()
        return self.create_asset_version(user_id=user_id,asset_id=asset_id,
            version_label=f'重定位-{str(uuid4())[:8]}',change_notes='重定位文件并创建快照',source_path=path)

    def add_asset_dependency(self, *, source_asset_id, target_asset_id, relation_type='depends_on'):
        if source_asset_id == target_asset_id:
            raise ValidationError('科研资产不能依赖自身')
        with self.connection_manager.transaction() as conn:
            from .resource_ownership import require_owned

            actor = self._actor(conn)
            require_owned(conn, actor, "research_asset", source_asset_id)
            require_owned(conn, actor, "research_asset", target_asset_id)
            source, target = self._asset(conn,source_asset_id), self._asset(conn,target_asset_id)
            guard_private_write(conn, getattr(self, "life_vault", None), source["user_id"],
                                "research_asset", source_asset_id)
            guard_private_write(conn, getattr(self, "life_vault", None), target["user_id"],
                                "research_asset", target_asset_id)
            if source['user_id'] != target['user_id'] or source['project_id'] != target['project_id']:
                raise ValidationError('依赖资产必须属于同一科研项目')
            cycle = conn.execute('''WITH RECURSIVE reachable(id) AS (
                SELECT target_asset_id FROM asset_dependencies WHERE source_asset_id=?
                UNION SELECT d.target_asset_id FROM asset_dependencies d JOIN reachable r ON d.source_asset_id=r.id)
                SELECT 1 FROM reachable WHERE id=?''',(target_asset_id,source_asset_id)).fetchone()
            if cycle:
                raise ValidationError('此依赖会形成循环，无法建立可追溯的处理顺序')
            existing = conn.execute('SELECT id FROM asset_dependencies WHERE source_asset_id=? AND target_asset_id=? AND relation_type=?',(source_asset_id,target_asset_id,relation_type)).fetchone()
            if existing:
                return existing['id']
            identity = str(uuid4())
            conn.execute('INSERT INTO asset_dependencies(id,source_asset_id,target_asset_id,relation_type,created_at) VALUES (?,?,?,?,?)',(identity,source_asset_id,target_asset_id,relation_type,utc_now_iso()))
            return identity
