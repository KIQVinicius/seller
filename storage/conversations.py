import uuid
from datetime import datetime
from typing import Optional
from sqlalchemy.orm import Session
from .models import Conversation, Message, engine


class ConversationStore:
    def __init__(self):
        self.engine = engine

    def _session(self) -> Session:
        return Session(self.engine)

    def get_or_create(self, phone: str) -> Conversation:
        with self._session() as s:
            conv = s.get(Conversation, phone)
            if not conv:
                conv = Conversation(phone=phone)
                s.add(conv)
                s.commit()
                s.refresh(conv)
            return Conversation(
                phone=conv.phone,
                state=conv.state,
                lead_data=conv.lead_data or {},
                created_at=conv.created_at,
                updated_at=conv.updated_at,
                notified=conv.notified,
            )

    def update_state(self, phone: str, state: str, lead_data: Optional[dict] = None):
        with self._session() as s:
            conv = s.get(Conversation, phone)
            if not conv:
                conv = Conversation(phone=phone)
                s.add(conv)
            conv.state = state
            conv.updated_at = datetime.utcnow()
            if lead_data:
                existing = conv.lead_data or {}
                existing.update(lead_data)
                conv.lead_data = existing
            s.commit()

    def mark_notified(self, phone: str):
        with self._session() as s:
            conv = s.get(Conversation, phone)
            if conv:
                conv.notified = "true"
                s.commit()

    def was_notified(self, phone: str) -> bool:
        with self._session() as s:
            conv = s.get(Conversation, phone)
            return conv.notified == "true" if conv else False

    def add_message(self, phone: str, role: str, content: str):
        with self._session() as s:
            msg = Message(
                id=str(uuid.uuid4()),
                phone=phone,
                role=role,
                content=content,
                created_at=datetime.utcnow(),
            )
            s.add(msg)
            s.commit()

    def get_history(self, phone: str, limit: int = 20) -> list[dict]:
        with self._session() as s:
            msgs = (
                s.query(Message)
                .filter(Message.phone == phone)
                .order_by(Message.created_at.desc())
                .limit(limit)
                .all()
            )
            return [{"role": m.role, "content": m.content} for m in reversed(msgs)]
