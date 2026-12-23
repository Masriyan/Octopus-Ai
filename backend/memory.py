"""
Octopus AI — Memory Manager
Persistent conversation storage and context management.
"""
import json
import re
import uuid
import os
import time
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import List, Dict, Optional
from pathlib import Path
from config import get_data_dir
from vector_memory import VectorMemory

logger = logging.getLogger("octopus.memory")

# Conversation ids are uuid4 hex (current) or 8-hex (pre-3.0). Anything else is
# refused before it becomes part of a filesystem path.
_CONV_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class MemoryManager:
    """Manages short-term conversation context and long-term vector embeddings."""

    def __init__(self):
        self.data_dir = Path(get_data_dir())
        self.conv_dir = self.data_dir / "conversations"
        self.conv_dir.mkdir(parents=True, exist_ok=True)
        self.migrated_legacy = self._migrate_legacy()

        # Initialize Vector Memory for cross-session RAG
        self.vector_db = VectorMemory(
            persist_directory=str(self.data_dir / "vector_db")
        )

        # Embedding is CPU-bound; run it on a single background worker so it
        # never blocks the async event loop that serves WebSocket streams.
        self._embed_pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="octopus-embed"
        )

    def _conv_path(self, conv_id: str) -> Path:
        if not isinstance(conv_id, str) or not _CONV_ID.fullmatch(conv_id):
            raise ValueError("invalid conversation id")
        return self.conv_dir / f"{conv_id}.json"

    def _migrate_legacy(self) -> list[str]:
        """Copy pre-3.0 conversations (data/memory/conversations) into the
        current store so they show up in the sidebar again.

        Copy, never move: the originals stay untouched, an existing conversation
        with the same id is never overwritten, and the original modification
        time is kept so the sidebar order stays right. Idempotent."""
        legacy_dir = self.data_dir / "memory" / "conversations"
        migrated: list[str] = []
        if not legacy_dir.is_dir():
            return migrated
        for src in sorted(legacy_dir.glob("*.json")):
            try:
                with open(src, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                conv_id = data.get("id") if isinstance(data, dict) else None
                if (not isinstance(conv_id, str) or not _CONV_ID.fullmatch(conv_id)
                        or not isinstance(data.get("messages"), list)):
                    logger.warning("Skipping unrecognised legacy conversation %s", src.name)
                    continue
                target = self._conv_path(conv_id)
                if target.exists():
                    continue
                data.setdefault("title", "Untitled")
                data.setdefault("created_at", datetime.fromtimestamp(src.stat().st_mtime).isoformat())
                data.setdefault("updated_at", data["created_at"])
                self._save(conv_id, data)
                st = src.stat()
                os.utime(target, (st.st_atime, st.st_mtime))
                migrated.append(conv_id)
            except (OSError, ValueError) as e:
                logger.warning("Could not migrate legacy conversation %s: %s", src.name, e)
        if migrated:
            logger.info("Migrated %d legacy conversation(s) from %s", len(migrated), legacy_dir)
        return migrated

    def create_conversation(self, title: str = "New Chat") -> dict:
        conv_id = uuid.uuid4().hex
        conv = {
            "id": conv_id,
            "title": title,
            "created_at": datetime.now().isoformat(),
            "updated_at": datetime.now().isoformat(),
            "messages": [],
        }
        self._save(conv_id, conv)
        return conv

    def list_conversations(self) -> list:
        conversations = []
        for f in sorted(
            self.conv_dir.glob("*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        ):
            try:
                with open(f, "r") as fh:
                    data = json.load(fh)
                    conversations.append({
                        "id": data["id"],
                        "title": data.get("title", "Untitled"),
                        "updated_at": data.get("updated_at", ""),
                        "message_count": len(data.get("messages", [])),
                    })
            except (json.JSONDecodeError, KeyError):
                continue
        return conversations

    def get_conversation(self, conv_id: str) -> dict | None:
        try:
            path = self._conv_path(conv_id)
        except ValueError:
            return None
        if not path.exists():
            return None
        try:
            with open(path, "r") as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError):
            return None

    def add_message(
        self, conv_id: str, role: str, content: str, tool_calls: list = None,
        tool_call_id: str = None, name: str = None,
    ) -> dict:
        conv = self.get_conversation(conv_id)
        if not conv:
            # Never silently fork history into a fresh conversation: callers
            # keep using the old id, so every later message would land in yet
            # another orphan file.
            raise ValueError(f"Conversation {conv_id!r} not found or unreadable")

        msg_id = uuid.uuid4().hex
        msg = {
            "id": msg_id,
            "role": role,
            "content": content,
            "timestamp": time.time(),
        }

        if tool_calls:
            msg["tool_calls"] = tool_calls
        if tool_call_id:
            msg["tool_call_id"] = tool_call_id
        if name:
            msg["name"] = name

        conv["messages"].append(msg)
        conv["updated_at"] = datetime.now().isoformat()

        # Auto-generate title for first user message
        if role == "user" and len(
            [m for m in conv["messages"] if m["role"] == "user"]
        ) == 1:
            conv["title"] = (
                content[:30] + "..." if len(content) > 30 else content
            )

        self._save(conv_id, conv)

        # Store in Vector Memory off the event loop (fire-and-forget).
        # Don't embed massive text dumps (like full file reads).
        if role in ("user", "assistant") and self.vector_db.enabled and len(content) < 4000:
            self._embed_pool.submit(
                self._safe_embed, conv_id, msg_id, role, content
            )

        return msg

    def _safe_embed(self, conv_id: str, msg_id: str, role: str, content: str):
        try:
            self.vector_db.add_conversation_message(conv_id, msg_id, role, content)
        except Exception as e:
            logger.warning(f"Vector embedding failed: {e}")

    def get_context_messages(
        self, conv_id: str, max_messages: int = 50
    ) -> list:
        conv = self.get_conversation(conv_id)
        if not conv:
            return []
        return conv.get("messages", [])[-max_messages:]

    def rename_conversation(self, conv_id: str, title: str) -> bool:
        conv = self.get_conversation(conv_id)
        if not conv:
            return False
        conv["title"] = title
        conv["updated_at"] = datetime.now().isoformat()
        self._save(conv_id, conv)
        return True

    def export_conversation(self, conv_id: str, fmt: str = "json") -> str | None:
        conv = self.get_conversation(conv_id)
        if not conv:
            return None

        if fmt == "markdown":
            lines = [f"# {conv.get('title', 'Conversation')}\n"]
            lines.append(f"*Created: {conv.get('created_at', 'Unknown')}*\n\n---\n")
            for msg in conv.get("messages", []):
                role = msg["role"].capitalize()
                if role == "Tool":
                    lines.append(f"**🔧 Tool Result:**\n```json\n{msg['content']}\n```\n\n")
                else:
                    avatar = "👤" if role == "User" else "🐙"
                    lines.append(f"**{avatar} {role}:**\n{msg['content']}\n\n")
            return "\n".join(lines)
        else:
            return json.dumps(conv, indent=2, default=str)

    def delete_conversation(self, conv_id: str) -> bool:
        try:
            path = self._conv_path(conv_id)
        except ValueError:
            return False
        if path.exists():
            path.unlink()
            # Deleted conversations must not keep resurfacing through RAG.
            if self.vector_db.enabled:
                self._embed_pool.submit(self._safe_forget, conv_id)
            return True
        return False

    def _safe_forget(self, conv_id: str):
        try:
            self.vector_db.delete_conversation(conv_id)
        except Exception as e:
            logger.warning(f"Vector memory delete failed: {e}")

    def _save(self, conv_id: str, data: dict):
        """Atomic write: a crash mid-save never leaves a truncated JSON file."""
        path = self._conv_path(conv_id)
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            with open(tmp, "w") as f:
                json.dump(data, f, indent=2, default=str)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                tmp.unlink()
