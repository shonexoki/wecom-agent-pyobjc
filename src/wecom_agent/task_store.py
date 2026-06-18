from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

from wecom_agent.logging_utils import get_logger
from wecom_agent.models import ConversationCursor, ConversationMessageRecord, ConversationMessageSource, ConversationTopicStatus, ConversationTopicSummary, InboundMessageRecord, Priority, TaskRecord, TaskStatus, UnreadMessageView


class TaskStore:
    def __init__(self, db_path: Path, task_file_path: Path | None = None) -> None:
        self.db_path = db_path
        self.task_file_path = task_file_path
        self.logger = get_logger("task_store")

    def init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if self.task_file_path is not None:
            self.task_file_path.parent.mkdir(parents=True, exist_ok=True)
            if not self.task_file_path.exists():
                self.task_file_path.write_text("", encoding="utf-8")
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                create table if not exists tasks (
                    id integer primary key autoincrement,
                    title text not null,
                    requester text not null,
                    priority text not null,
                    status text not null,
                    progress text not null default '',
                    due_at text null,
                    blocking_reason text not null default '',
                    created_at text not null default current_timestamp,
                    updated_at text not null default current_timestamp
                )
                """
            )
            conn.execute(
                """
                create trigger if not exists tasks_updated_at
                after update on tasks
                for each row
                begin
                    update tasks set updated_at = current_timestamp where id = old.id;
                end
                """
            )
            conn.execute(
                """
                create table if not exists processed_messages (
                    conversation_name text not null,
                    message_fingerprint text not null,
                    message_text text not null default '',
                    created_at text not null default current_timestamp,
                    primary key (conversation_name, message_fingerprint)
                )
                """
            )
            columns = {
                str(row[1])
                for row in conn.execute("pragma table_info(processed_messages)").fetchall()
            }
            if "message_text" not in columns:
                conn.execute(
                    """
                    alter table processed_messages
                    add column message_text text not null default ''
                    """
                )
            conn.execute(
                """
                create table if not exists conversation_cursors (
                    conversation_name text primary key,
                    last_message_fingerprint text not null,
                    last_message_sender text not null default '',
                    last_message_timestamp_hint text null,
                    last_message_text text not null default '',
                    updated_at text not null default current_timestamp
                )
                """
            )
            conn.execute(
                """
                create table if not exists inbound_messages (
                    conversation_name text not null,
                    message_fingerprint text not null,
                    sender text not null default '',
                    timestamp_hint text null,
                    message_text text not null default '',
                    captured_at text not null default current_timestamp,
                    primary key (conversation_name, message_fingerprint)
                )
                """
            )
            conn.execute(
                """
                create table if not exists conversation_messages (
                    conversation_name text not null,
                    message_fingerprint text not null,
                    source text not null,
                    sender text not null default '',
                    is_from_self integer not null default 0,
                    timestamp_hint text null,
                    message_text text not null default '',
                    created_at text not null default current_timestamp,
                    primary key (conversation_name, message_fingerprint, source)
                )
                """
            )
            conn.execute(
                """
                create table if not exists conversation_topic_summaries (
                    id integer primary key autoincrement,
                    conversation_name text not null,
                    topic_id text not null,
                    topic_title text not null,
                    summary text not null default '',
                    key_points_json text not null default '[]',
                    open_questions_json text not null default '[]',
                    participants_json text not null default '[]',
                    status text not null default 'active',
                    started_at text null,
                    last_active_at text null,
                    source_message_start_fingerprint text null,
                    source_message_end_fingerprint text null,
                    updated_at text not null default current_timestamp,
                    unique(conversation_name, topic_id)
                )
                """
            )

    def add_task(
        self,
        title: str,
        requester: str,
        priority: Priority,
        status: TaskStatus,
        progress: str = "",
        due_at: str | None = None,
    ) -> int:
        if self.task_file_path is not None:
            return self._append_task_file_record(
                title=title,
                requester=requester,
                priority=priority,
                status=status,
                progress=progress,
                due_at=due_at,
            )
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute(
                """
                insert into tasks (title, requester, priority, status, progress, due_at)
                values (?, ?, ?, ?, ?, ?)
                """,
                (title, requester, priority.value, status.value, progress, due_at),
            )
            return int(cursor.lastrowid)

    def update_task(
        self,
        task_id: int,
        *,
        title: str | None = None,
        requester: str | None = None,
        priority: Priority | None = None,
        status: TaskStatus | None = None,
        progress: str | None = None,
        due_at: str | None = None,
        blocking_reason: str | None = None,
    ) -> bool:
        if self.task_file_path is not None:
            return self._update_task_file_record(
                task_id,
                title=title,
                requester=requester,
                priority=priority,
                status=status,
                progress=progress,
                due_at=due_at,
                blocking_reason=blocking_reason,
            )

        updates: list[str] = []
        params: list[object] = []
        if title is not None:
            updates.append("title = ?")
            params.append(title)
        if requester is not None:
            updates.append("requester = ?")
            params.append(requester)
        if priority is not None:
            updates.append("priority = ?")
            params.append(priority.value)
        if status is not None:
            updates.append("status = ?")
            params.append(status.value)
        if progress is not None:
            updates.append("progress = ?")
            params.append(progress)
        if due_at is not None:
            updates.append("due_at = ?")
            params.append(due_at)
        if blocking_reason is not None:
            updates.append("blocking_reason = ?")
            params.append(blocking_reason)
        if not updates:
            return False

        params.append(task_id)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute(
                f"""
                update tasks
                set {", ".join(updates)}
                where id = ?
                """,
                params,
            )
            return cursor.rowcount > 0

    def list_tasks(self) -> list[TaskRecord]:
        if self.task_file_path is not None:
            return self._list_tasks_from_file()
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                select id, title, requester, priority, status, progress, due_at,
                       blocking_reason, created_at, updated_at
                from tasks
                order by
                    case priority
                        when 'P0' then 0
                        when 'P1' then 1
                        when 'P2' then 2
                        else 3
                    end,
                    updated_at desc
                """
            ).fetchall()
        return [self._to_task(row) for row in rows]

    def get_task(self, task_id: int) -> TaskRecord | None:
        if self.task_file_path is not None:
            for task in self._list_tasks_from_file():
                if task.id == task_id:
                    return task
            return None
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                select id, title, requester, priority, status, progress, due_at,
                       blocking_reason, created_at, updated_at
                from tasks
                where id = ?
                limit 1
                """,
                (task_id,),
            ).fetchone()
        if row is None:
            return None
        return self._to_task(row)

    def delete_task(self, task_id: int) -> bool:
        if self.task_file_path is not None:
            return self._delete_task_file_record(task_id)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute(
                """
                delete from tasks
                where id = ?
                """,
                (task_id,),
            )
            return cursor.rowcount > 0

    def find_best_match(self, text: str) -> TaskRecord | None:
        normalized = text.strip().lower()
        if not normalized:
            return None

        for task in self.list_tasks():
            title = task.title.lower()
            if title in normalized or normalized in title:
                return task
        return None

    def is_message_processed(self, conversation_name: str, message_fingerprint: str) -> bool:
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                """
                select 1
                from processed_messages
                where conversation_name = ? and message_fingerprint = ?
                limit 1
                """,
                (conversation_name, message_fingerprint),
            ).fetchone()
        return row is not None

    def list_processed_message_texts(self, conversation_name: str, limit: int = 50) -> list[str]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                select message_text
                from processed_messages
                where conversation_name = ?
                order by created_at desc
                limit ?
                """,
                (conversation_name, limit),
            ).fetchall()
        return [str(row[0] or "") for row in rows if row and row[0]]

    def mark_message_processed(self, conversation_name: str, message_fingerprint: str, message_text: str = "") -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                insert or ignore into processed_messages (conversation_name, message_fingerprint, message_text)
                values (?, ?, ?)
                """,
                (conversation_name, message_fingerprint, message_text),
            )

    def list_processed_fingerprints(self, conversation_name: str, limit: int = 200) -> set[str]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                select message_fingerprint
                from processed_messages
                where conversation_name = ?
                order by created_at desc
                limit ?
                """,
                (conversation_name, limit),
            ).fetchall()
        return {str(row[0]) for row in rows if row and row[0]}

    def get_conversation_cursor(self, conversation_name: str) -> ConversationCursor | None:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                select conversation_name,
                       last_message_fingerprint,
                       last_message_sender,
                       last_message_timestamp_hint,
                       last_message_text,
                       updated_at
                from conversation_cursors
                where conversation_name = ?
                limit 1
                """,
                (conversation_name,),
            ).fetchone()
        if row is None:
            return None
        try:
            return ConversationCursor(
                conversation_name=str(row["conversation_name"]),
                last_message_fingerprint=str(row["last_message_fingerprint"]),
                last_message_sender=str(row["last_message_sender"] or ""),
                last_message_timestamp_hint=row["last_message_timestamp_hint"],
                last_message_text=str(row["last_message_text"] or ""),
                updated_at=row["updated_at"],
            )
        except Exception:
            self.logger.exception("failed to convert sqlite row to ConversationCursor")
            raise

    def upsert_conversation_cursor(
        self,
        conversation_name: str,
        last_message_fingerprint: str,
        last_message_sender: str = "",
        last_message_timestamp_hint: str | None = None,
        last_message_text: str = "",
    ) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                insert into conversation_cursors (
                    conversation_name,
                    last_message_fingerprint,
                    last_message_sender,
                    last_message_timestamp_hint,
                    last_message_text,
                    updated_at
                )
                values (?, ?, ?, ?, ?, current_timestamp)
                on conflict(conversation_name) do update set
                    last_message_fingerprint = excluded.last_message_fingerprint,
                    last_message_sender = excluded.last_message_sender,
                    last_message_timestamp_hint = excluded.last_message_timestamp_hint,
                    last_message_text = excluded.last_message_text,
                    updated_at = current_timestamp
                """,
                (
                    conversation_name,
                    last_message_fingerprint,
                    last_message_sender,
                    last_message_timestamp_hint,
                    last_message_text,
                ),
            )

    def upsert_inbound_message(
        self,
        conversation_name: str,
        message_fingerprint: str,
        sender: str,
        timestamp_hint: str | None,
        message_text: str,
    ) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                insert into inbound_messages (
                    conversation_name,
                    message_fingerprint,
                    sender,
                    timestamp_hint,
                    message_text
                )
                values (?, ?, ?, ?, ?)
                on conflict(conversation_name, message_fingerprint) do update set
                    sender = excluded.sender,
                    timestamp_hint = excluded.timestamp_hint,
                    message_text = excluded.message_text
                """,
                (
                    conversation_name,
                    message_fingerprint,
                    sender,
                    timestamp_hint,
                    message_text,
                ),
            )
        self.upsert_conversation_message(
            conversation_name=conversation_name,
            message_fingerprint=message_fingerprint,
            source=ConversationMessageSource.INBOUND,
            sender=sender,
            is_from_self=False,
            timestamp_hint=timestamp_hint,
            message_text=message_text,
        )

    def upsert_conversation_message(
        self,
        *,
        conversation_name: str,
        message_fingerprint: str,
        source: ConversationMessageSource,
        sender: str,
        is_from_self: bool,
        timestamp_hint: str | None,
        message_text: str,
    ) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                insert into conversation_messages (
                    conversation_name,
                    message_fingerprint,
                    source,
                    sender,
                    is_from_self,
                    timestamp_hint,
                    message_text
                )
                values (?, ?, ?, ?, ?, ?, ?)
                on conflict(conversation_name, message_fingerprint, source) do update set
                    sender = excluded.sender,
                    is_from_self = excluded.is_from_self,
                    timestamp_hint = excluded.timestamp_hint,
                    message_text = excluded.message_text
                """,
                (
                    conversation_name,
                    message_fingerprint,
                    source.value,
                    sender,
                    1 if is_from_self else 0,
                    timestamp_hint,
                    message_text,
                ),
            )

    def list_recent_conversation_messages(
        self,
        conversation_name: str,
        limit: int = 30,
        sources: tuple[ConversationMessageSource, ...] | None = None,
    ) -> list[ConversationMessageRecord]:
        clauses = ["conversation_name = ?"]
        params: list[object] = [conversation_name]
        if sources:
            placeholders = ", ".join("?" for _ in sources)
            clauses.append(f"source in ({placeholders})")
            params.extend(source.value for source in sources)
        params.append(limit)
        query = f"""
            select conversation_name,
                   message_fingerprint,
                   source,
                   sender,
                   is_from_self,
                   timestamp_hint,
                   message_text,
                   created_at
            from conversation_messages
            where {" and ".join(clauses)}
            order by created_at desc
            limit ?
        """
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(query, params).fetchall()
        result: list[ConversationMessageRecord] = []
        for row in rows:
            try:
                result.append(
                    ConversationMessageRecord(
                        conversation_name=str(row["conversation_name"]),
                        message_fingerprint=str(row["message_fingerprint"]),
                        source=ConversationMessageSource(str(row["source"])),
                        sender=str(row["sender"] or ""),
                        is_from_self=bool(row["is_from_self"]),
                        timestamp_hint=row["timestamp_hint"],
                        message_text=str(row["message_text"] or ""),
                        created_at=row["created_at"],
                    )
                )
            except Exception:
                self.logger.exception("failed to convert sqlite row to ConversationMessageRecord")
                raise
        return result

    def get_active_topic_summary(self, conversation_name: str) -> ConversationTopicSummary | None:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                select *
                from conversation_topic_summaries
                where conversation_name = ? and status = ?
                order by last_active_at desc, updated_at desc
                limit 1
                """,
                (conversation_name, ConversationTopicStatus.ACTIVE.value),
            ).fetchone()
        return self._to_topic_summary(row) if row is not None else None

    def list_recent_topic_summaries(self, conversation_name: str, limit: int = 3) -> list[ConversationTopicSummary]:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                select *
                from conversation_topic_summaries
                where conversation_name = ?
                order by last_active_at desc, updated_at desc
                limit ?
                """,
                (conversation_name, limit),
            ).fetchall()
        return [self._to_topic_summary(row) for row in rows]

    def upsert_topic_summary(
        self,
        *,
        conversation_name: str,
        topic_id: str | None,
        topic_title: str,
        summary: str,
        key_points: list[str],
        open_questions: list[str],
        participants: list[str],
        status: ConversationTopicStatus,
        started_at: str | None,
        last_active_at: str | None,
        source_message_start_fingerprint: str | None,
        source_message_end_fingerprint: str | None,
    ) -> str:
        resolved_topic_id = (topic_id or "").strip() or str(uuid.uuid4())
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                insert into conversation_topic_summaries (
                    conversation_name,
                    topic_id,
                    topic_title,
                    summary,
                    key_points_json,
                    open_questions_json,
                    participants_json,
                    status,
                    started_at,
                    last_active_at,
                    source_message_start_fingerprint,
                    source_message_end_fingerprint,
                    updated_at
                )
                values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, current_timestamp)
                on conflict(conversation_name, topic_id) do update set
                    topic_title = excluded.topic_title,
                    summary = excluded.summary,
                    key_points_json = excluded.key_points_json,
                    open_questions_json = excluded.open_questions_json,
                    participants_json = excluded.participants_json,
                    status = excluded.status,
                    started_at = coalesce(conversation_topic_summaries.started_at, excluded.started_at),
                    last_active_at = excluded.last_active_at,
                    source_message_start_fingerprint = coalesce(conversation_topic_summaries.source_message_start_fingerprint, excluded.source_message_start_fingerprint),
                    source_message_end_fingerprint = excluded.source_message_end_fingerprint,
                    updated_at = current_timestamp
                """,
                (
                    conversation_name,
                    resolved_topic_id,
                    topic_title,
                    summary,
                    json.dumps(key_points, ensure_ascii=False),
                    json.dumps(open_questions, ensure_ascii=False),
                    json.dumps(participants, ensure_ascii=False),
                    status.value,
                    started_at,
                    last_active_at,
                    source_message_start_fingerprint,
                    source_message_end_fingerprint,
                ),
            )
        return resolved_topic_id

    def list_recent_inbound_messages(self, conversation_name: str, limit: int = 20) -> list[InboundMessageRecord]:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                select conversation_name,
                       message_fingerprint,
                       sender,
                       timestamp_hint,
                       message_text,
                       captured_at
                from inbound_messages
                where conversation_name = ?
                order by captured_at desc
                limit ?
                """,
                (conversation_name, limit),
            ).fetchall()
        return [
            InboundMessageRecord(
                conversation_name=str(row["conversation_name"]),
                message_fingerprint=str(row["message_fingerprint"]),
                sender=str(row["sender"] or ""),
                timestamp_hint=row["timestamp_hint"],
                message_text=str(row["message_text"] or ""),
                captured_at=row["captured_at"],
            )
            for row in rows
        ]

    def list_unread_message_views(
        self,
        conversation_name: str | None = None,
        limit: int = 100,
        only_unprocessed: bool = False,
        captured_since: str | None = None,
    ) -> list[UnreadMessageView]:
        clauses = []
        params: list[object] = []
        if conversation_name:
            clauses.append("i.conversation_name = ?")
            params.append(conversation_name)
        if captured_since:
            clauses.append("i.captured_at >= ?")
            params.append(captured_since)
        if only_unprocessed:
            clauses.append("p.message_fingerprint is null")

        where_sql = ""
        if clauses:
            where_sql = "where " + " and ".join(clauses)

        query = f"""
            select
                i.conversation_name,
                i.message_fingerprint,
                i.sender,
                i.timestamp_hint,
                i.message_text,
                i.captured_at,
                case when p.message_fingerprint is null then 0 else 1 end as processed,
                p.created_at as processed_at
            from inbound_messages i
            left join processed_messages p
              on p.conversation_name = i.conversation_name
             and p.message_fingerprint = i.message_fingerprint
            {where_sql}
            order by i.captured_at desc
            limit ?
        """
        params.append(limit)
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(query, params).fetchall()
        return [
            UnreadMessageView(
                conversation_name=str(row["conversation_name"]),
                message_fingerprint=str(row["message_fingerprint"]),
                sender=str(row["sender"] or ""),
                timestamp_hint=row["timestamp_hint"],
                message_text=str(row["message_text"] or ""),
                captured_at=row["captured_at"],
                processed=bool(row["processed"]),
                processed_at=row["processed_at"],
            )
            for row in rows
        ]

    def list_inbound_conversations(self, limit: int = 100, only_unprocessed: bool = False) -> list[dict[str, object]]:
        where_sql = ""
        if only_unprocessed:
            where_sql = "where p.message_fingerprint is null"
        query = f"""
            select
                i.conversation_name,
                count(*) as message_count,
                max(i.captured_at) as latest_captured_at,
                sum(case when p.message_fingerprint is null then 1 else 0 end) as unprocessed_count
            from inbound_messages i
            left join processed_messages p
              on p.conversation_name = i.conversation_name
             and p.message_fingerprint = i.message_fingerprint
            {where_sql}
            group by i.conversation_name
            order by latest_captured_at desc
            limit ?
        """
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(query, (limit,)).fetchall()
        return [
            {
                "conversation_name": str(row["conversation_name"]),
                "message_count": int(row["message_count"] or 0),
                "latest_captured_at": row["latest_captured_at"],
                "unprocessed_count": int(row["unprocessed_count"] or 0),
            }
            for row in rows
        ]

    @staticmethod
    def _to_task(row: sqlite3.Row) -> TaskRecord:
        logger = get_logger("task_store")
        try:
            return TaskRecord(
                id=int(row["id"]),
                title=str(row["title"]),
                requester=str(row["requester"]),
                priority=Priority(str(row["priority"])),
                status=TaskStatus(str(row["status"])),
                progress=str(row["progress"] or ""),
                due_at=row["due_at"],
                blocking_reason=str(row["blocking_reason"] or ""),
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
        except Exception:
            logger.exception("failed to convert sqlite row to TaskRecord")
            raise

    def _append_task_file_record(
        self,
        *,
        title: str,
        requester: str,
        priority: Priority,
        status: TaskStatus,
        progress: str,
        due_at: str | None,
    ) -> int:
        if self.task_file_path is None:
            raise RuntimeError("task_file_path is not configured")
        tasks = self._list_tasks_from_file()
        next_id = max((task.id or 0 for task in tasks), default=0) + 1
        record = {
            "id": next_id,
            "title": title,
            "requester": requester,
            "priority": priority.value,
            "status": status.value,
            "progress": progress,
            "due_at": due_at,
        }
        with self.task_file_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        return next_id

    def _update_task_file_record(
        self,
        task_id: int,
        *,
        title: str | None = None,
        requester: str | None = None,
        priority: Priority | None = None,
        status: TaskStatus | None = None,
        progress: str | None = None,
        due_at: str | None = None,
        blocking_reason: str | None = None,
    ) -> bool:
        tasks = self._list_tasks_from_file()
        updated = False
        rewritten: list[dict[str, object]] = []
        for task in tasks:
            if task.id != task_id:
                rewritten.append(self._task_record_to_file_dict(task))
                continue
            updated_task = TaskRecord(
                id=task.id,
                title=title if title is not None else task.title,
                requester=requester if requester is not None else task.requester,
                priority=priority if priority is not None else task.priority,
                status=status if status is not None else task.status,
                progress=progress if progress is not None else task.progress,
                due_at=due_at if due_at is not None else task.due_at,
                blocking_reason=blocking_reason if blocking_reason is not None else task.blocking_reason,
                created_at=task.created_at,
                updated_at=datetime.now().isoformat(timespec="seconds"),
            )
            rewritten.append(self._task_record_to_file_dict(updated_task))
            updated = True
        if updated:
            self._write_task_file_records(rewritten)
        return updated

    def _delete_task_file_record(self, task_id: int) -> bool:
        tasks = self._list_tasks_from_file()
        rewritten = [self._task_record_to_file_dict(task) for task in tasks if task.id != task_id]
        if len(rewritten) == len(tasks):
            return False
        self._write_task_file_records(rewritten)
        return True

    def _list_tasks_from_file(self) -> list[TaskRecord]:
        if self.task_file_path is None or not self.task_file_path.exists():
            return []
        tasks: list[TaskRecord] = []
        for line_index, raw_line in enumerate(self.task_file_path.read_text(encoding="utf-8").splitlines(), start=1):
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            task = self._parse_task_file_line(line, line_index)
            if task is not None:
                tasks.append(task)
        tasks.sort(
            key=lambda task: (
                {"P0": 0, "P1": 1, "P2": 2, "P3": 3}.get(task.priority.value, 9),
                -(task.id or 0),
            )
        )
        return tasks

    def _parse_task_file_line(self, line: str, line_index: int) -> TaskRecord | None:
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            title = line.strip()
            if not title:
                return None
            return TaskRecord(
                id=line_index,
                title=title,
                requester="manual_file",
                priority=Priority.P2,
                status=TaskStatus.TODO,
                progress="",
                due_at=None,
            )

        if not isinstance(data, dict):
            self.logger.warning("skip invalid task file line because parsed payload is not object line=%s", line_index)
            return None
        title = str(data.get("title", "") or "").strip()
        if not title:
            self.logger.warning("skip invalid task file line because title is empty line=%s", line_index)
            return None
        priority_raw = str(data.get("priority", Priority.P2.value) or Priority.P2.value).strip().upper()
        status_raw = str(data.get("status", TaskStatus.TODO.value) or TaskStatus.TODO.value).strip().lower()
        try:
            priority = Priority(priority_raw)
        except ValueError:
            priority = Priority.P2
        try:
            status = TaskStatus(status_raw)
        except ValueError:
            status = TaskStatus.TODO
        task_id = data.get("id")
        return TaskRecord(
            id=int(task_id) if task_id not in (None, "") else line_index,
            title=title,
            requester=str(data.get("requester", "") or "manual_file"),
            priority=priority,
            status=status,
            progress=str(data.get("progress", "") or ""),
            due_at=str(data.get("due_at", "") or "").strip() or None,
            blocking_reason=str(data.get("blocking_reason", "") or ""),
            created_at=str(data.get("created_at", "") or "") or None,
            updated_at=str(data.get("updated_at", "") or "") or None,
        )

    def _write_task_file_records(self, records: list[dict[str, object]]) -> None:
        if self.task_file_path is None:
            raise RuntimeError("task_file_path is not configured")
        lines = [json.dumps(record, ensure_ascii=False) for record in records]
        content = "\n".join(lines)
        if content:
            content += "\n"
        self.task_file_path.write_text(content, encoding="utf-8")

    @staticmethod
    def _task_record_to_file_dict(task: TaskRecord) -> dict[str, object]:
        return {
            "id": task.id,
            "title": task.title,
            "requester": task.requester,
            "priority": task.priority.value,
            "status": task.status.value,
            "progress": task.progress,
            "due_at": task.due_at,
            "blocking_reason": task.blocking_reason,
            "created_at": task.created_at,
            "updated_at": task.updated_at,
        }

    @staticmethod
    def _to_topic_summary(row: sqlite3.Row) -> ConversationTopicSummary:
        return ConversationTopicSummary(
            id=int(row["id"]) if row["id"] is not None else None,
            conversation_name=str(row["conversation_name"]),
            topic_id=str(row["topic_id"]),
            topic_title=str(row["topic_title"] or ""),
            summary=str(row["summary"] or ""),
            key_points=TaskStore._parse_json_text_list(row["key_points_json"]),
            open_questions=TaskStore._parse_json_text_list(row["open_questions_json"]),
            participants=TaskStore._parse_json_text_list(row["participants_json"]),
            status=ConversationTopicStatus(str(row["status"] or ConversationTopicStatus.ACTIVE.value)),
            started_at=row["started_at"],
            last_active_at=row["last_active_at"],
            source_message_start_fingerprint=row["source_message_start_fingerprint"],
            source_message_end_fingerprint=row["source_message_end_fingerprint"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _parse_json_text_list(raw: object) -> list[str]:
        if raw is None:
            return []
        try:
            value = json.loads(str(raw))
        except Exception:
            return []
        if not isinstance(value, list):
            return []
        return [str(item).strip() for item in value if str(item).strip()]
