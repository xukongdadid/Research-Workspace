"""Plan and reconcile owner-selected research transfers."""

from collections import Counter
from hashlib import sha256
import json
from uuid import uuid4

from youth_research.application.auth_security_service import AuthorizationError
from youth_research.application.life_vault_service import (
    LIFE_TABLES, _atomic_write, private_entities, private_search_entities, table_names,
)
from youth_research.application.research_backup import (
    confined_file, is_reference_record, private_path, reference_file,
)
from youth_research.application.resource_ownership import require_owned
from youth_research.application.server_storage_service import ServerStorageService
from youth_research.application.task_calendar_service import ValidationError


KINDS = {
    "research_project": ("research_projects", "name"),
    "paper": ("papers", "title"),
    "literature_item": ("literature_items", "title"),
    "research_asset": ("research_assets", "name"),
    "asset_version": ("asset_versions", "version_label"),
    "reading_note": ("reading_notes", "title"),
}
LINKS = {"paper": ("project_paper_links", "paper_id"),
         "literature_item": ("literature_project_links", "literature_id")}
PATH_FIELDS = ("snapshot_path", "managed_path", "original_path")
PRIVACY_PATH_FIELDS = (*PATH_FIELDS, "local_path", "external_url", "url")
POLICIES = {"keep_local", "use_server", "create_copy", "skip"}


PROJECT_PRIVACY_LEVELS = ("restricted", "confidential")


def _project_descendants(conn, level):
    roots = {("research_project", identity) for identity, in conn.execute(
        "SELECT id FROM research_projects WHERE default_confidentiality_level=?", (level,),
    )}
    return private_search_entities(conn, roots, include_classified=False) if roots else set()


class SelectiveMigration:
    def _target(self, conn, actor, target):
        if not isinstance(target, str) or not target:
            raise AuthorizationError()
        ServerStorageService(self.auth, self.archive_root)._require_project(conn, actor, target)
        if conn.execute("""SELECT 1 FROM research_projects WHERE id=?
            AND default_confidentiality_level IN (?, ?)""", (target, *PROJECT_PRIVACY_LEVELS)).fetchone():
            raise AuthorizationError()

    def _plan(self, conn, actor, target, *, preview=False):
        self._target(conn, actor, target)
        private = private_search_entities(conn, private_entities(conn), include_classified=True)
        if ("research_project", target) in private:
            raise AuthorizationError()
        project_privacy = {level: _project_descendants(conn, level) for level in PROJECT_PRIVACY_LEVELS}
        conflict_exclusions = private.union(*project_privacy.values())
        sharing = {(r[0], r[1]) for r in conn.execute("""
            SELECT r.entity_type,r.entity_id FROM tag_relations r JOIN tags t ON t.id=r.tag_id
            WHERE t.user_id=? AND t.is_deleted=0 AND lower(t.name)='research_shareable'
        """, (actor,))}
        excluded = {}
        scope = []
        for kind, (table, label) in KINDS.items():
            if kind == "asset_version":
                rows = conn.execute("""SELECT v.* FROM asset_versions v JOIN research_assets a
                    ON v.asset_id=a.id WHERE a.user_id=? AND a.is_deleted=0
                    AND a.project_id IS NOT ?""", (actor, target))
            else:
                rows = conn.execute(f"SELECT * FROM {table} WHERE user_id=? AND is_deleted=0", (actor,))
            scope.extend((kind, label, dict(row)) for row in rows)
        blocked_literature = {r[0] for r in conn.execute("""
            SELECT f.literature_id, f.managed_path, f.original_path FROM literature_files f
            JOIN literature_items l ON l.id=f.literature_id WHERE l.user_id=? AND f.is_deleted=0
        """, (actor,)) if any(private_path(path) for path in r[1:] if path)}
        for kind, _, row in scope:
            key = kind, row["id"]
            levels = {row.get("data_classification"), row.get("confidentiality_level"),
                      row.get("default_confidentiality_level")}
            levels.update(level for level, descendants in project_privacy.items() if key in descendants)
            if (key in private or any(private_path(row[field]) for field in PRIVACY_PATH_FIELDS if row.get(field))
                    or kind == "literature_item" and row["id"] in blocked_literature):
                excluded[key] = "life_private"
            elif "restricted" in levels:
                excluded[key] = "restricted"
            elif "confidential" in levels:
                excluded[key] = "confidential"
        plan = {}
        linked = {
            (kind, identity) for kind, (table, field) in LINKS.items()
            for identity, in conn.execute(f"SELECT {field} FROM {table} WHERE project_id=?", (target,))
        }
        shared_literature = {
            row["id"] for kind, _, row in scope
            if kind == "literature_item" and (kind, row["id"]) not in excluded
            and (row["visibility_level"] == "L2" or (kind, row["id"]) in sharing)
        }
        shared_assets = {
            row["id"] for kind, _, row in scope
            if kind == "research_asset"
            and (kind, row["id"]) not in excluded
            and row["data_classification"] not in {"restricted", "confidential", "life_private"}
            and (row["data_classification"] == "public_reference"
                 or (kind, row["id"]) in sharing
                 or row["visibility_level"] == "L2" and row["ownership"] == "project")
        }
        for kind, label, row in scope:
            key = kind, row["id"]
            parent = ("research_asset", row.get("asset_id"))
            literature = ("literature_item", row.get("literature_id"))
            if key in excluded or parent in excluded or literature in excluded:
                excluded.setdefault(key, excluded.get(parent) or excluded.get(literature))
                continue
            classification = row.get("data_classification")
            if classification in {"restricted", "confidential"}:
                continue
            if kind == "research_asset" and row["id"] not in shared_assets:
                continue
            project_note = (kind == "reading_note" and row["note_type"] == "project"
                            and row["project_id"] and literature[1] in shared_literature)
            if not (key in sharing or project_note or parent[1] in shared_assets or row.get("visibility_level") == "L2"
                    or classification == "public_reference"):
                continue
            if (key in linked or row["id"] == target
                    or row.get("project_id") == target and kind in {"research_asset", "reading_note"}):
                continue
            if preview:
                try:
                    self._migration_files(conn, actor, kind, row, preview=True)
                except (AuthorizationError, ValidationError, OSError, ValueError):
                    continue
            conflicts = self._conflicts(conn, kind, label, row, target, actor, conflict_exclusions | excluded.keys())
            plan[f"{kind}:{row['id']}"] = (row, {
                "id": row["id"], "entity_type": kind, "label": row[label],
                "conflict": {
                    "kind": "matching_target", "count": len(conflicts),
                    "items": [{"id": match["id"], "label": match[label], "version": match.get("version")}
                              for match in conflicts],
                } if conflicts else None,
            }, conflicts)
        counts = Counter(excluded.values())
        count = counts["life_private"]
        life_tables = set(LIFE_TABLES) | {"life_vault_configs"}
        for table in life_tables & table_names(conn):
            if "user_id" in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
                count += conn.execute(f"SELECT count(*) FROM {table} WHERE user_id=?", (actor,)).fetchone()[0]
        private_dir = self.archive_root / "private"
        if not private_dir.is_symlink():
            count += sum(path.is_file() for path in private_dir.glob("*.dpapi"))
            actor_dir = private_dir / actor
            if actor_dir.parent == private_dir and not actor_dir.is_symlink():
                count += sum(path.is_file() for path in actor_dir.rglob("*.dpapi"))
        counts["life_private"] = count
        return plan, counts

    @staticmethod
    def _conflicts(conn, kind, label, row, target, actor, private):
        table = KINDS[kind][0]
        if kind == "research_project":
            matches = conn.execute("""SELECT * FROM research_projects WHERE id=? AND user_id=? AND is_deleted=0
                AND default_confidentiality_level NOT IN ('restricted','confidential')
                AND (id=? OR lower(name)=lower(?))""", (target, actor, row["id"], row[label]))
        elif kind in LINKS:
            link, foreign_key = LINKS[kind]
            matches = conn.execute(f"""SELECT t.* FROM {table} t JOIN {link} l ON l.{foreign_key}=t.id
                WHERE l.project_id=? AND t.user_id=? AND t.is_deleted=0 AND (t.id=? OR t.{label}=? COLLATE NOCASE)""",
                (target, actor, row["id"], row[label]))
        elif kind == "asset_version":
            matches = conn.execute("""SELECT v.* FROM asset_versions v JOIN research_assets a ON a.id=v.asset_id
                JOIN research_assets source ON source.id=? WHERE a.project_id=? AND a.user_id=? AND a.is_deleted=0
                AND a.data_classification NOT IN ('restricted','confidential','life_private')
                AND a.confidentiality_level NOT IN ('restricted','confidential')
                AND a.name=source.name COLLATE NOCASE AND v.version_label=? COLLATE NOCASE AND v.id<>?""",
                (row["asset_id"], target, actor, row[label], row["id"]))
        elif kind == "research_asset":
            matches = conn.execute("""SELECT * FROM research_assets
                WHERE project_id=? AND user_id=? AND is_deleted=0
                AND data_classification NOT IN ('restricted','confidential','life_private')
                AND (id=? OR name=? COLLATE NOCASE)""", (target, actor, row["id"], row[label]))
        else:
            matches = conn.execute(f"""SELECT * FROM {table} WHERE project_id=? AND user_id=? AND is_deleted=0
                AND (id=? OR {label}=? COLLATE NOCASE)""", (target, actor, row["id"], row[label]))
        return [dict(match) for match in matches if (kind, match["id"]) not in private
                and ("confidentiality_level" not in match.keys()
                     or match["confidentiality_level"] not in {"restricted", "confidential"})
                and not any(private_path(match[field]) for field in PRIVACY_PATH_FIELDS
                            if field in match.keys() and match[field])]

    def migration_preview(self, conn, session, target_project_id):
        plan, counts = self._plan(conn, session["user_id"], target_project_id, preview=True)
        return {"items": [dict(item, key=key) for key, (_, item, _) in plan.items()],
                "excluded_life_count": counts["life_private"], "privacy_reason": "private_data_excluded"}

    def _receipt(self, conn, session, operation_id, reauth_token, confirm_shareable, route):
        if confirm_shareable is not True or not isinstance(operation_id, str) or not 0 < len(operation_id) <= 128:
            raise ValidationError("Explicit sharing confirmation and an operation ID are required")
        self.auth.consume_reauth(conn, session, reauth_token, route)
        return conn.execute("SELECT * FROM migration_batches WHERE user_id=? AND operation_id=?",
                            (session["user_id"], operation_id)).fetchone()

    def migration_report(self, conn, session, operation_id, reauth_token=None, confirm_shareable=False):
        batch = self._receipt(conn, session, operation_id, reauth_token, confirm_shareable, "migration/report")
        if batch is None:
            raise AuthorizationError()
        self._target(conn, session["user_id"], batch["target_project_id"])
        report = json.loads(batch["report_json"])
        plan, _ = self._plan(conn, session["user_id"], batch["target_project_id"])
        if any(key not in plan for key in report["selected_items"]):
            raise AuthorizationError()
        return report

    def migration_execute(self, conn, session, target_project_id, operation_id, selected_items,
                          decisions=None, reauth_token=None, confirm_shareable=False):
        actor = session["user_id"]
        self._target(conn, actor, target_project_id)
        batch = self._receipt(conn, session, operation_id, reauth_token, confirm_shareable, "migration/execute")
        if not isinstance(selected_items, list) or not selected_items or any(
            not isinstance(key, str) for key in selected_items
        ) or len(set(selected_items)) != len(selected_items):
            raise ValidationError("Select distinct research items")
        decisions = {} if decisions is None else decisions
        if not isinstance(decisions, dict) or set(decisions) - set(selected_items) or any(
            not isinstance(value, str) or value not in POLICIES for value in decisions.values()
        ):
            raise ValidationError("Invalid migration conflict decisions")
        for key in selected_items:
            kind, _, identity = key.partition(":")
            require_owned(conn, actor, kind, identity)
        plan, excluded = self._plan(conn, actor, target_project_id)
        if any(key not in plan for key in selected_items):
            raise AuthorizationError()
        if batch is not None:
            if batch["target_project_id"] != target_project_id:
                raise AuthorizationError()
            report = json.loads(batch["report_json"])
            if sorted(selected_items) != sorted(report["selected_items"]) or decisions != report["decisions"]:
                raise ValidationError("Operation ID already used with different selections")
            return report
        checksum_verified_count = 0
        for key in selected_items:
            source, item, conflicts = plan[key]
            if conflicts and key not in decisions:
                raise ValidationError("Resolve every target conflict explicitly")
            if decisions.get(key) in {"use_server", "keep_local"} and len(conflicts) != 1:
                raise ValidationError("This decision requires exactly one conflict; choose create_copy or skip")
        mapped = self._existing_target_parents(conn, actor, target_project_id)
        project_copies = {}
        pending_blobs = {}
        results = []
        for key in sorted(selected_items, key=lambda value: list(KINDS).index(value.split(":")[0])):
            source, item, conflicts = plan[key]
            kind = item["entity_type"]
            identity = source["id"]
            decision = decisions.get(key)
            source_project = source.get("project_id")
            if project_copies and kind == "asset_version":
                source_project = conn.execute("SELECT project_id FROM research_assets WHERE id=?",
                                              (source["asset_id"],)).fetchone()[0]
            destination = project_copies.get(source_project, target_project_id)
            if project_copies and kind in LINKS:
                link, fk = LINKS[kind]
                destinations = {project_copies[project_id] for project_id, in conn.execute(
                    f"SELECT project_id FROM {link} WHERE {fk}=?", (identity,),
                ) if project_id in project_copies}
                if len(destinations) > 1:
                    raise ValidationError("Select one project copy for a shared item")
                if destinations:
                    destination = destinations.pop()
            if destination != target_project_id and decision in {"keep_local", "use_server"}:
                raise ValidationError("Choose create_copy or skip for items moving to a project copy")
            files = []
            action = "skipped_conflict"
            if decision not in {"use_server", "skip"}:
                match = conflicts[0] if len(conflicts) == 1 and decision == "keep_local" else None
                if conflicts and decision == "keep_local" and (
                    match is None or match.get("user_id", match.get("created_by_user_id")) != actor
                ):
                    raise AuthorizationError()
                files = self._migration_files(conn, actor, kind, source)
                checksum_verified_count += len(files)
                target = self._transfer(
                    conn, kind, source, actor, destination, mapped, files, match,
                    decision == "create_copy", pending_blobs,
                )
                mapped[kind, identity] = target
                action = "updated" if match else "kept_copy" if decision == "create_copy" else "created"
                if kind == "research_project" and action in {"created", "kept_copy"} and target != target_project_id:
                    project_copies[identity] = target
            elif decision == "use_server" and len(conflicts) == 1:
                target_id = conflicts[0]["id"]
                require_owned(conn, actor, kind, target_id)
                mapped[kind, identity] = target_id
            results.append({"entity_type": kind, "entity_id": identity, "action_taken": action,
                            "classification": "research_shareable", "status": "completed",
                            "sha256": files[0][2] if files else "",
                            "target_entity_id": mapped.get((kind, identity))})
        for classification, count in sorted(excluded.items()):
            if count:
                # Preserve the 019 action enum for existing databases.
                results.append({"entity_type": "excluded", "entity_id": "", "classification": classification,
                                "action_taken": "excluded_life_private", "sha256": "", "status": "excluded",
                                "note": f"Excluded {count} {classification} item(s)"})
        batch_id = str(uuid4())
        report = dict(batch_id=batch_id, operation_id=operation_id, status="completed", items=results,
                      selected_items=selected_items, decisions=decisions, selected_count=len(selected_items),
                      excluded_life_count=excluded["life_private"], conflict_count=sum(bool(plan[k][2]) for k in selected_items),
                      checksum_verified_count=checksum_verified_count,
                      migrated_count=sum(r["action_taken"] in {"created", "updated", "kept_copy"} for r in results))
        stamp = self.auth.stamp()
        conn.execute("""INSERT INTO migration_batches VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (batch_id, actor, target_project_id, operation_id, "completed", len(selected_items),
                      report["migrated_count"], report["excluded_life_count"], report["conflict_count"],
                      report["checksum_verified_count"], json.dumps(report), stamp, stamp))
        for item in results:
            conn.execute("""INSERT INTO migration_reconciliation_items
                (id,batch_id,entity_type,entity_id,classification,action_taken,sha256,status,note)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (str(uuid4()), batch_id, *(item[k] for k in (
                    "entity_type", "entity_id", "classification", "action_taken", "sha256", "status")), item.get("note", "")))
        try:
            for path, raw in pending_blobs.items():
                self.auth.db.on_rollback(conn, lambda path=path: path.unlink(missing_ok=True))
                _atomic_write(path, raw)
        except OSError:
            raise ValidationError("Unable to store migrated research files") from None
        return report

    @staticmethod
    def _existing_target_parents(conn, actor, project):
        private = private_search_entities(conn, private_entities(conn), include_classified=True)
        private.update(*(_project_descendants(conn, level) for level in PROJECT_PRIVACY_LEVELS))
        specs = (
            ("literature_item", """SELECT li.* FROM literature_items li
                JOIN literature_project_links link ON link.literature_id=li.id
                WHERE li.user_id=? AND link.project_id=? AND li.is_deleted=0"""),
            ("research_asset", """SELECT * FROM research_assets
                WHERE user_id=? AND project_id=? AND is_deleted=0
                AND data_classification NOT IN ('restricted','confidential','life_private')"""),
        )
        return {
            (kind, row["id"]): row["id"]
            for kind, query in specs
            for row in map(dict, conn.execute(query, (actor, project)))
            if (kind, row["id"]) not in private
            and row.get("confidentiality_level") not in {"restricted", "confidential"}
            and not any(private_path(row[field]) for field in PRIVACY_PATH_FIELDS if row.get(field))
        }

    def _migration_files(self, conn, actor, kind, row, *, preview=False):
        records = [row]
        if kind == "literature_item":
            records = [dict(r) for r in conn.execute(
                "SELECT * FROM literature_files WHERE literature_id=? AND is_deleted=0", (row["id"],))]
            for record in records:
                require_owned(conn, actor, "literature_file", record["id"])
            if row.get("local_path") and not records:
                raise ValidationError("Literature file requires a verified file record")
        files = []
        for record in records:
            table = "literature_files" if kind == "literature_item" else KINDS[kind][0]
            reference = is_reference_record(conn, table, record)
            field = next((field for field in PATH_FIELDS if record.get(field)), None)
            if field is None:
                continue
            external_reference = reference and (kind == "literature_item" or field == "original_path")
            resolve = reference_file if external_reference else confined_file
            try:
                path = resolve(self.archive_root, record[field])
            except (OSError, ValueError, RuntimeError):
                raise ValidationError("Research file unavailable") from None
            if preview:
                if not path.is_file():
                    raise ValidationError("Research file unavailable")
                continue
            expected = (record.get("current_checksum_sha256") or record.get("checksum_sha256")
                        or record.get("imported_checksum_sha256"))
            try:
                raw = path.read_bytes()
            except OSError:
                raise ValidationError("Research file unavailable") from None
            digest = sha256(raw).hexdigest()
            if expected and expected != digest:
                raise ValidationError("Research file checksum mismatch")
            files.append((record, raw, digest))
        return files

    def _transfer(self, conn, kind, source, actor, project, mapped, files, match, copy, pending_blobs):
        row = dict(source)
        row["id"] = match["id"] if match else str(uuid4())
        table, label = KINDS[kind]
        if kind == "research_project" and match:
            columns = ("id", "name", "background", "research_idea", "scientific_questions",
                       "objectives", "technical_route", "current_stage", "updated_at")
            self._write_row(conn, table, {column: row[column] for column in columns}, True)
            return row["id"]
        if copy:
            row[label] = f"{row[label]} (copy {row['id'][:8]})"
        if kind in {"research_asset", "reading_note"}:
            row["project_id"] = project
        if kind == "research_asset":
            row.pop("canonical_asset_type", None)
            row.update(ownership="project", visibility_level="L2")
            if files:
                row["source_type"] = "managed_copy"
        if kind == "literature_item":
            row["local_path"] = None
            row["last_read_project_id"] = None
            if row.get("doi"):
                collision = conn.execute(
                    "SELECT 1 FROM literature_items WHERE user_id=? AND doi=? AND id<>?",
                    (row["user_id"], row["doi"], row["id"]),
                ).fetchone()
                if collision:
                    doi_url = f"https://doi.org/{row['doi']}"
                    if row["url"] and row["url"] != doi_url:
                        row["relevance_notes"] = "\n".join(filter(None, (row["relevance_notes"], doi_url)))
                    else:
                        row["url"] = doi_url
                    row["doi"] = match["doi"] if match else None
        if kind == "asset_version":
            row["asset_id"] = mapped.get(("research_asset", source["asset_id"]))
            if row["asset_id"] is None:
                raise ValidationError("Select the parent research asset with its version")
            if match and (match["asset_id"] != row["asset_id"] or conn.execute(
                "SELECT 1 FROM submission_package_items WHERE asset_version_id=?", (match["id"],),
            ).fetchone()):
                raise ValidationError("Create a copy to preserve the existing asset version")
        if kind == "reading_note":
            row["literature_id"] = mapped.get(("literature_item", source["literature_id"]))
            row["template_id"] = None
            if row["literature_id"] is None:
                raise ValidationError("Select the parent literature with its note")
        if kind == "literature_item":
            self._write_row(conn, table, row, match is not None)
        for record, raw, digest in files:
            root = self.archive_root / "server_storage"
            relative = f"blobs/{digest[:2]}/{digest}"
            path = confined_file(root, relative, server=True)
            if path.exists() and sha256(path.read_bytes()).hexdigest() != digest:
                raise ValidationError("Stored research file checksum mismatch")
            if not path.exists():
                pending_blobs[path] = raw
            existing = conn.execute("SELECT size_bytes,storage_rel_path FROM server_storage_objects WHERE sha256=?",
                                    (digest,)).fetchone()
            if existing is not None and tuple(existing) != (len(raw), relative):
                raise ValidationError("Stored research file metadata mismatch")
            conn.execute("""INSERT INTO server_storage_objects
                (id,sha256,size_bytes,storage_rel_path,created_by,created_at) VALUES (?,?,?,?,?,?)
                ON CONFLICT(sha256) DO UPDATE SET ref_count=ref_count+1""",
                (str(uuid4()), digest, len(raw), relative, actor, self.auth.stamp()))
            file_row = dict(record) if kind == "literature_item" else row
            for field in PATH_FIELDS:
                if field in file_row:
                    file_row[field] = str(path) if field != "original_path" else None
            if kind == "literature_item":
                file_row.update(id=str(uuid4()), literature_id=row["id"], storage_mode="managed_copy",
                                imported_checksum_sha256=digest, current_checksum_sha256=digest,
                                verification_status="normal", last_verified_at=None)
                self._write_row(conn, "literature_files", file_row, False)
        if kind != "literature_item":
            self._write_row(conn, table, row, match is not None)
        if kind in LINKS and not match:
            link, fk = LINKS[kind]
            conn.execute(f"INSERT INTO {link}(id,project_id,{fk},created_at) VALUES (?,?,?,?)",
                         (str(uuid4()), project, row["id"], self.auth.stamp()))
        return row["id"]

    @staticmethod
    def _write_row(conn, table, row, update):
        if update:
            columns = [key for key in row if key != "id"]
            assignments = ",".join(f'"{key}"=?' for key in columns)
            conn.execute(f"UPDATE {table} SET {assignments} WHERE id=?",
                         (*(row[key] for key in columns), row["id"]))
        else:
            marks = ",".join("?" for _ in row)
            columns = ",".join(f'"{key}"' for key in row)
            conn.execute(f"INSERT INTO {table}({columns}) VALUES ({marks})", tuple(row.values()))
