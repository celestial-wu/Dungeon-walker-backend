"""Create and restore validated SQLite database backups."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

try:
    from .config import DEFAULT_DB_PATH
    from .database_audit import audit_database
except ImportError:
    from config import DEFAULT_DB_PATH
    from database_audit import audit_database


class DatabaseIntegrityError(RuntimeError):
    def __init__(self, report: dict):
        super().__init__("数据库完整性检查未通过")
        self.report = report


def _resolved_path(path: str | Path) -> Path:
    return Path(path).expanduser().resolve()


def _connect_read_only(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError(f"数据库文件不存在：{path}")
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def audit_database_file(path: str | Path) -> dict:
    database_path = _resolved_path(path)
    with closing(_connect_read_only(database_path)) as connection:
        return audit_database(connection)


def _validated_copy(source: str | Path, destination: str | Path) -> dict:
    source_path = _resolved_path(source)
    destination_path = _resolved_path(destination)
    if source_path == destination_path:
        raise ValueError("源数据库和目标路径不能相同")
    if not source_path.is_file():
        raise FileNotFoundError(f"数据库文件不存在：{source_path}")

    destination_path.parent.mkdir(parents=True, exist_ok=True)
    if destination_path.exists():
        raise FileExistsError(f"目标文件已存在：{destination_path}")

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination_path.name}.",
        suffix=".tmp",
        dir=destination_path.parent,
    )
    os.close(descriptor)
    temporary_path = Path(temporary_name)

    try:
        with closing(_connect_read_only(source_path)) as source_connection:
            with closing(sqlite3.connect(temporary_path, timeout=5)) as target_connection:
                source_connection.backup(target_connection)

        report = audit_database_file(temporary_path)
        if not report["ok"]:
            raise DatabaseIntegrityError(report)

        # Publish the verified file atomically and fail if the destination appeared meanwhile.
        os.link(temporary_path, destination_path)
        return report
    finally:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass


def create_backup(source: str | Path, output: str | Path) -> dict:
    report = _validated_copy(source, output)
    return {"ok": True, "operation": "backup", "path": str(_resolved_path(output)), "audit": report}


def restore_backup(backup: str | Path, target: str | Path) -> dict:
    report = _validated_copy(backup, target)
    return {"ok": True, "operation": "restore", "path": str(_resolved_path(target)), "audit": report}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="创建并恢复经过完整性检查的 SQLite 数据库备份")
    commands = parser.add_subparsers(dest="command", required=True)

    backup_parser = commands.add_parser("create", help="创建数据库备份")
    backup_parser.add_argument(
        "--source",
        type=Path,
        default=Path(os.getenv("DUNGEON_DB_PATH", str(DEFAULT_DB_PATH))),
    )
    backup_parser.add_argument("--output", type=Path, required=True)

    restore_parser = commands.add_parser("restore", help="恢复到一个尚不存在的目标路径")
    restore_parser.add_argument("backup", type=Path)
    restore_parser.add_argument("--target", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = _build_parser().parse_args(argv)
    try:
        if arguments.command == "create":
            result = create_backup(arguments.source, arguments.output)
        else:
            result = restore_backup(arguments.backup, arguments.target)
    except DatabaseIntegrityError as error:
        result = {"ok": False, "error": str(error), "audit": error.report}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1
    except (OSError, sqlite3.Error, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False, indent=2))
        return 2

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
