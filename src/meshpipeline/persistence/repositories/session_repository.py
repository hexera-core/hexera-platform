# Responsibility: Read and write chat sessions, their messages and their intake gate.
# Boundaries: a message and its gate consequence are written together - the two cannot diverge.
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from meshpipeline.persistence.models import ChatSession
from meshpipeline.persistence.repositories import tenant_scope


class SessionRepository:
    async def create(self, db: AsyncSession, owner_id: str, *,
                     organization_id: str = "") -> ChatSession:
        s = ChatSession(**tenant_scope.stamp(owner_id=owner_id, organization_id=organization_id),
                        messages=[])
        db.add(s)
        await db.flush()
        return s

    async def get_for_owner(self, db: AsyncSession, session_id: uuid.UUID,
                            owner_id: str, *, organization_id: str = "") -> ChatSession | None:
        res = await db.execute(
            select(ChatSession).where(
                ChatSession.id == session_id,
                tenant_scope.scope(ChatSession, owner_id=owner_id,
                                   organization_id=organization_id)))
        return res.scalar_one_or_none()

    async def get_for_owner_by_geometry_source(self, db: AsyncSession,
                                               geometry_source_id: uuid.UUID, owner_id: str, *,
                                               organization_id: str = "") -> ChatSession | None:
        # The conversation an upload opened, found from the upload's side - how a repeated finish
        # of one direct upload answers with the session the first finish created. Scoped like every
        # tenant read; the first-created row wins should a source ever be shared.
        res = await db.execute(
            select(ChatSession).where(
                ChatSession.geometry_source_id == geometry_source_id,
                tenant_scope.scope(ChatSession, owner_id=owner_id,
                                   organization_id=organization_id))
            .order_by(ChatSession.created_at, ChatSession.id)
            .limit(1))
        return res.scalar_one_or_none()

    async def list_for_owner(self, db: AsyncSession, owner_id: str, *,
                             organization_id: str = "", limit: int = 25,
                             before: tuple[datetime, uuid.UUID] | None = None
                             ) -> list[ChatSession]:
        """One page of this tenant's conversations, newest first.

        Ordered on `created_at` rather than `updated_at` even though the latter is what a user
        thinks of as recency: `updated_at` moves under the keyset, so a row edited mid-scroll
        would jump pages and could be served twice or skipped. Recency-ordering is a later
        decision that needs a stable sort key, not this one.
        """
        statement = (
            select(ChatSession)
            .where(tenant_scope.scope(ChatSession, owner_id=owner_id,
                                      organization_id=organization_id))
            .order_by(ChatSession.created_at.desc(), ChatSession.id.desc())
            .limit(limit))
        if before is not None:
            statement = statement.where(
                tuple_(ChatSession.created_at, ChatSession.id) < before)
        result = await db.execute(statement)
        return list(result.scalars().all())

    async def get_internal(self, db: AsyncSession, session_id: uuid.UUID) -> ChatSession | None:
        result = await db.execute(select(ChatSession).where(ChatSession.id == session_id))
        return result.scalar_one_or_none()

    async def get_by_job_id(self, db: AsyncSession, job_id: uuid.UUID) -> ChatSession | None:
        result = await db.execute(select(ChatSession).where(ChatSession.job_id == job_id))
        return result.scalar_one_or_none()

    async def get_for_update(self, db: AsyncSession, session_id: uuid.UUID) -> ChatSession | None:
        result = await db.execute(
            select(ChatSession).where(ChatSession.id == session_id).with_for_update()
        )
        return result.scalar_one_or_none()

    async def append_message(self, db: AsyncSession, session_id: uuid.UUID,
                              role: str, content: str, *, extra: dict | None = None) -> None:
        """One turn appended. `extra`: what a user's turn carries beside its words (its attachments and picked
        faces, contracts/user_notes.carried) - plain rows, never a file's bytes."""
        if role == "assistant":
            # WORD-tmp9: what the chat shows again later carries no tool's name either (the user's own turns are
            # kept word for word: a typed "use cfMesh" still finds its engine)
            from meshpipeline.contracts.engine_text import without_tool_names
            content = without_tool_names(content)
        s = await self.get_internal(db, session_id)
        if s:
            msgs = list(s.messages or [])
            msgs.append({"role": role, "content": content, **(extra or {})})
            s.messages = msgs

    async def set_messages(self, db: AsyncSession, session_id: uuid.UUID,
                           messages: list[dict]) -> None:
        """The whole conversation, rewritten: only for a message re-worded where it stands (the
        geometry check's declaration, re-read after the file's unit changed)."""
        s = await self.get_internal(db, session_id)
        if s:
            s.messages = list(messages)

    async def set_request_txt(self, db: AsyncSession, session_id: uuid.UUID,
                               request_txt: str) -> None:
        s = await self.get_internal(db, session_id)
        if s:
            s.request_txt = request_txt
            s.intake_submitted = bool(request_txt)

    async def set_review_brief_txt(self, db: AsyncSession, session_id: uuid.UUID,
                                    review_brief_txt: str) -> None:
        s = await self.get_internal(db, session_id)
        if s:
            s.review_brief_txt = review_brief_txt

    async def set_intake_patches(self, db: AsyncSession, session_id: uuid.UUID,
                                  patches: list | None) -> None:
        s = await self.get_internal(db, session_id)
        if s:
            s.intake_patches = patches if patches is not None else []

    async def set_dimensionality(self, db: AsyncSession, session_id: uuid.UUID,
                                  dimensionality: str) -> None:
        s = await self.get_internal(db, session_id)
        if s:
            s.dimensionality = dimensionality

    async def set_purpose(self, db: AsyncSession, session_id: uuid.UUID,
                          purpose: str) -> None:
        s = await self.get_internal(db, session_id)
        if s:
            s.purpose = purpose

    async def set_input_kind(self, db: AsyncSession, session_id: uuid.UUID,
                             input_kind: str) -> None:
        s = await self.get_internal(db, session_id)
        if s:
            s.input_kind = input_kind

    async def set_requested_mesh_fidelity(self, db: AsyncSession, session_id: uuid.UUID,
                                          requested_mesh_fidelity: str | None) -> None:
        s = await self.get_internal(db, session_id)
        if s:
            s.requested_mesh_fidelity = requested_mesh_fidelity or None

    async def set_mesh_engine(self, db: AsyncSession, session_id: uuid.UUID,
                              mesh_engine: str) -> None:
        s = await self.get_internal(db, session_id)
        if s:
            s.mesh_engine = mesh_engine

    async def set_task_label(self, db: AsyncSession, session_id: uuid.UUID,
                             domain: str) -> None:
        s = await self.get_internal(db, session_id)
        if s:
            s.domain = domain

    async def add_attachment(self, db: AsyncSession, session_id: uuid.UUID, owner_id: str, attachment_id: str,
                             entry: dict, *, most: int, with_run: bool = False) -> str:
        """One attached file's entry added to the session's index (application/chat_attachments), under the
        session row lock: "added", or why not - "not_found" (no such session of this owner), "running" (a run is
        linked and the caller did not say it takes files: chat_attachments.run_takes_files), "full" (the index
        already holds `most`)."""
        s = await self.get_for_update(db, session_id)
        if s is None or s.owner_id != owner_id:
            return "not_found"
        if s.job_id and not with_run:
            return "running"
        index = dict(s.attachments or {})
        if len(index) >= most:
            return "full"
        s.attachments = {**index, attachment_id: dict(entry)}
        return "added"

    async def set_user_notes(self, db: AsyncSession, session_id: uuid.UUID,
                             notes: list) -> None:
        """Add the user's notes to the session's: MERGED, never replaced, so a submission's
        chat notes never erase one typed in the console's box (contracts/user_notes)."""
        from meshpipeline.contracts.user_notes import merge
        s = await self.get_internal(db, session_id)
        if s:
            s.user_notes = merge(getattr(s, "user_notes", None), notes)

    async def remove_user_note(self, db: AsyncSession, session_id: uuid.UUID, note_id: str,
                               text: str = "") -> bool:
        """PLAN-fea-46: take one of the user's notes back (contracts/user_notes.without); True when it was there."""
        from meshpipeline.contracts.user_notes import without
        s = await self.get_internal(db, session_id)
        if not s:
            return False
        kept, found = without(getattr(s, "user_notes", None), note_id, text)
        if found:
            s.user_notes = kept
        return found

    async def set_engine_params(self, db: AsyncSession, session_id: uuid.UUID,
                                params: dict) -> None:
        s = await self.get_internal(db, session_id)
        if s:
            s.engine_params = dict(params)

    async def set_intake_gate(self, db: AsyncSession, session_id: uuid.UUID,
                              gate: dict | None) -> None:
        s = await self.get_internal(db, session_id)
        if s:
            # Prune empty sub-keys so a cleared gate stores NULL rather than {"selection": null, …}.
            _g = {k: v for k, v in (gate or {}).items() if v}
            s.intake_gate = _g or None

    async def bind_geometry_interpretation(self, db: AsyncSession, session_id: uuid.UUID,
                                           interpretation_id: uuid.UUID) -> None:
        s = await self.get_internal(db, session_id)
        if s:
            s.geometry_interpretation_id = interpretation_id

    async def append_intake_event(self, db: AsyncSession, session_id: uuid.UUID,
                                   event: dict) -> None:
        # Buffered for emission into the job's ALWAYS-written runtime sample record
        # at dispatch; the privacy switch gates corpus export, not this record.
        s = await self.get_internal(db, session_id)
        if s:
            events = list(s.llm_metadata or [])
            events.append(event)
            s.llm_metadata = events

    async def link_job(self, db: AsyncSession, session_id: uuid.UUID,
                        job_id: uuid.UUID) -> None:
        s = await self.get_internal(db, session_id)
        if s:
            s.job_id = job_id
            # WHERE THE RUN STARTED in the conversation: the last message so far carries the run's id, so the
            # console draws the run's box right after it on a reload, as it did live (ui/js/core/conversation.js).
            # The model never sees the mark - its messages are rebuilt from role and words alone.
            msgs = list(s.messages or [])
            if msgs and isinstance(msgs[-1], dict):
                msgs[-1] = {**msgs[-1], "job_id": str(job_id)}
                s.messages = msgs

    async def release_job(self, db: AsyncSession, session_id: uuid.UUID) -> None:
        """Let the conversation move on from a run that has ended.

        The job row keeps everything about that run, and the dispatched approval snapshot on the
        gate keeps its id; only the session's "current run" pointer is cleared, so the next
        approval links a new job exactly as the first one did. Never called while the run is in
        flight - that decision belongs to the message authority (agents/intake/message.py).
        """
        s = await self.get_internal(db, session_id)
        if s:
            s.job_id = None
