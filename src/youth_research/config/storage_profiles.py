"""Local archive boundaries. A profile is storage, not an authenticated account."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

MANIFEST = "profile-manifest.json"
KINDS = {"formal": "正式", "test": "测试", "demo": "演示"}


def is_test_process() -> bool:
    return bool(os.environ.get("YOUTH_RESEARCH_RUN_MODE") == "test" or os.environ.get("PYTEST_CURRENT_TEST"))


def formal_root() -> Path:
    return (Path(os.environ["APPDATA"]) if os.environ.get("APPDATA") else Path.home()).resolve() / "YouthResearch"


def overlaps(a: Path, b: Path) -> bool:
    a, b = a.resolve(), b.resolve()
    return a == b or a in b.parents or b in a.parents


def clean_name(value: object) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 60 or any(ord(c) < 32 for c in value):
        raise ValueError("存档名称需为 1–60 个字符，不能包含控制字符")
    return value.strip()


@dataclass(frozen=True)
class StorageProfile:
    profile_id: str
    name: str
    kind: str
    root: Path

    def summary(self) -> dict:
        return {"profile_id": self.profile_id, "name": self.name, "kind": self.kind,
                "kind_label": KINDS[self.kind], "data_dir": str(self.root), "schema_version": 1}


def read_profile(root: Path) -> StorageProfile:
    root = root.expanduser().resolve()
    try:
        data = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("schema_version") != 1 or data.get("kind") not in KINDS:
            raise ValueError()
        profile_id = str(UUID(data["profile_id"]))
        return StorageProfile(profile_id, clean_name(data["name"]), data["kind"], root)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError("存档标识缺失或损坏，已停止打开；不会自动连接其他目录") from exc


def ensure_profile(root: Path, *, kind: str, name: str) -> StorageProfile:
    root = root.expanduser().resolve()
    if (root / MANIFEST).exists():
        return read_profile(root)
    if kind not in KINDS:
        raise ValueError("无效的存档类型")
    profile = StorageProfile(str(uuid4()), clean_name(name), kind, root)
    root.mkdir(parents=True, exist_ok=True)
    # Exclusive creation: never overwrite an existing identity or a damaged manifest.
    try:
        with (root / MANIFEST).open("x", encoding="utf-8") as stream:
            json.dump(profile.summary(), stream, ensure_ascii=False, indent=2)
    except FileExistsError:
        return read_profile(root)
    return profile


def validate_test_root(root: Path) -> None:
    """Call before bootstrap/seed. Resolve junctions before checking boundaries."""
    root = root.expanduser().resolve()
    if overlaps(root, formal_root()):
        raise ValueError("测试进程禁止使用正式数据目录及其父子目录")
    for candidate in (root, *root.parents):
        if (candidate / MANIFEST).exists() and read_profile(candidate).kind == "formal":
            raise ValueError("测试进程禁止使用正式存档")


def profile_for_explicit_root(root: Path) -> StorageProfile:
    root = root.expanduser().resolve()
    if is_test_process():
        validate_test_root(root)
    if root != formal_root() and overlaps(root, formal_root()):
        raise ValueError("独立存档不能使用默认正式目录的父目录或子目录")
    for ancestor in root.parents:
        if (ancestor / MANIFEST).exists():
            raise ValueError("存档目录不能嵌套在另一个存档中")
    return ensure_profile(root, kind="formal" if root == formal_root() else "test",
                          name="我的工作台" if root == formal_root() else "外部测试存档")


class ProfileCatalog:
    """Small transactional location index, outside all business archives.

    External data-dir overrides are intentionally session-only and cannot escape
    into the user's real catalog. Tests should inject their own catalog.
    """
    def __init__(self, control_root: Path, legacy_root: Path):
        self.root = control_root.expanduser().resolve()
        self.legacy_root = legacy_root.expanduser().resolve()
        if overlaps(self.root, self.legacy_root):
            raise ValueError("存档管理目录不能与正式数据目录重叠")

    @classmethod
    def from_environment(cls) -> "ProfileCatalog":
        legacy = formal_root()
        control = os.environ.get("YOUTH_RESEARCH_PROFILE_CATALOG")
        return cls(Path(control) if control else legacy.parent / "YouthResearchProfiles", legacy)

    @contextmanager
    def _connect(self):
        self.root.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.root / "catalog.sqlite", timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE IF NOT EXISTS profiles(id TEXT PRIMARY KEY, root TEXT UNIQUE NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS preferences(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def register(self, profile: StorageProfile) -> None:
        if profile.root == self.root or profile.root in self.root.parents:
            raise ValueError("不能把存档管理目录作为业务存档")
        if any((ancestor / MANIFEST).exists() for ancestor in profile.root.parents):
            raise ValueError("存档不能嵌套在其他存档内部")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("SELECT * FROM profiles").fetchall()
            for row in rows:
                path = Path(row["root"]).resolve()
                if row["id"] == profile.profile_id and path != profile.root:
                    raise ValueError("存档 ID 重复；复制的目录不能直接作为独立存档打开")
                if path != profile.root and overlaps(path, profile.root):
                    raise ValueError("两个存档的数据目录不能互相嵌套")
                if path == profile.root and (row["id"] != profile.profile_id or row["kind"] != profile.kind):
                    raise ValueError("存档标识与注册记录不一致")
            conn.execute("INSERT INTO profiles(id,root,name,kind) VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name",
                         (profile.profile_id, str(profile.root), profile.name, profile.kind))

    def startup(self) -> StorageProfile:
        # Initial registration keeps the legacy root and all records in place.
        if is_test_process():
            raise ValueError("测试启动必须指定独立数据目录，禁止使用默认正式存档")
        with self._connect() as conn:
            registered = conn.execute("SELECT id FROM profiles WHERE root=?", (str(self.legacy_root),)).fetchone()
        if registered and not (self.legacy_root / "database" / "youth_research.db").is_file():
            raise ValueError("原正式存档数据库缺失，已停止启动，不会创建替代空库")
        legacy = ensure_profile(self.legacy_root, kind="formal", name="我的工作台")
        if legacy.kind != "formal":
            raise ValueError("原正式目录的存档类型不符，请检查数据路径")
        self.register(legacy)
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM preferences WHERE key='active_formal'").fetchone()
        selected = self.get(row[0]) if row else legacy
        if selected.kind != "formal":
            raise ValueError("默认启动只能连接正式存档")
        return selected

    def list(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM profiles ORDER BY kind='formal' DESC, name").fetchall()
        result = []
        for row in rows:
            try:
                profile = self.get(row["id"])
                result.append({**profile.summary(), "available": True})
            except ValueError:
                result.append({"profile_id": row["id"], "name": row["name"], "kind": row["kind"],
                               "kind_label": KINDS.get(row["kind"], "未知"), "data_dir": row["root"], "available": False})
        return result

    def get(self, profile_id: str) -> StorageProfile:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if row is None:
            raise ValueError("存档不存在，请刷新列表")
        profile = read_profile(Path(row["root"]))
        if profile.profile_id != row["id"] or profile.kind != row["kind"] or str(profile.root) != row["root"]:
            raise ValueError("存档标识或真实路径已变化，已拒绝打开")
        if not (profile.root / "database" / "youth_research.db").is_file():
            raise ValueError("存档数据库缺失，已拒绝创建空库或连接其他目录")
        return profile

    def create(self, name: object, kind: object) -> StorageProfile:
        name = clean_name(name)
        if not isinstance(kind, str) or kind not in {"formal", "test"}:
            raise ValueError("请选择正式或测试存档")
        root = self.root / "archives" / str(uuid4())
        # No copy/seed of user records or credentials from the current archive.
        profile = ensure_profile(root, kind=kind, name=name)
        self.register(profile)
        return profile

    def import_existing(self, path: object) -> StorageProfile:
        if not isinstance(path, str) or not Path(path).is_absolute():
            raise ValueError("请选择存档根目录的绝对路径")
        profile = read_profile(Path(path))
        if not (profile.root / "database" / "youth_research.db").is_file():
            raise ValueError("所选目录缺少存档数据库")
        self.register(profile)
        return profile

    def remember(self, profile: StorageProfile) -> None:
        # A test session must never become the default of an ordinary launch.
        if profile.kind == "formal":
            with self._connect() as conn:
                conn.execute("INSERT INTO preferences(key,value) VALUES('active_formal',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (profile.profile_id,))
