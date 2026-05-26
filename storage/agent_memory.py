import uuid
import logging
from datetime import datetime
from sqlalchemy import Column, String, Text, Integer, DateTime, JSON
from sqlalchemy.orm import Session
from .models import Base, engine

logger = logging.getLogger(__name__)


class AgentMemory(Base):
    __tablename__ = "agent_memories"

    id = Column(String, primary_key=True)
    lesson = Column(Text)        # "Distribuidoras com Sankhya → QUENTE 85% das vezes"
    outcome = Column(String)     # PRONTO, FRIO, HUMANO, EMAIL_CONVERTED
    module = Column(String)      # whatsapp, email, ads
    tags = Column(JSON)          # ["distribuição", "Sankhya", "médio porte"]
    votes = Column(Integer, default=1)
    created_at = Column(DateTime, default=datetime.utcnow)


class MemoryManager:
    def __init__(self):
        self.engine = engine

    def _session(self) -> Session:
        return Session(self.engine)

    def save_lesson(self, lesson: str, outcome: str, module: str, tags: list[str]) -> AgentMemory:
        with self._session() as s:
            mem = AgentMemory(
                id=str(uuid.uuid4()),
                lesson=lesson,
                outcome=outcome,
                module=module,
                tags=tags,
                created_at=datetime.utcnow(),
            )
            s.add(mem)
            s.commit()
            logger.info("Saved memory [%s]: %s", outcome, lesson[:80])
            return mem

    def upvote(self, memory_id: str):
        with self._session() as s:
            mem = s.get(AgentMemory, memory_id)
            if mem:
                mem.votes += 1
                s.commit()

    def get_relevant(self, keywords: list[str], module: str = None, limit: int = 6) -> list[AgentMemory]:
        """Simple keyword match against tags. Returns highest-voted relevant memories."""
        with self._session() as s:
            query = s.query(AgentMemory)
            if module:
                query = query.filter(AgentMemory.module == module)
            memories = query.order_by(AgentMemory.votes.desc()).limit(100).all()

            # Filter by keyword overlap
            scored = []
            kw_lower = [k.lower() for k in keywords]
            for mem in memories:
                tags_lower = [t.lower() for t in (mem.tags or [])]
                overlap = sum(1 for k in kw_lower if any(k in t for t in tags_lower))
                if overlap > 0:
                    scored.append((overlap * mem.votes, mem))

            scored.sort(key=lambda x: x[0], reverse=True)
            return [mem for _, mem in scored[:limit]]

    def get_recent(self, limit: int = 20) -> list[dict]:
        with self._session() as s:
            mems = (
                s.query(AgentMemory)
                .order_by(AgentMemory.created_at.desc())
                .limit(limit)
                .all()
            )
            return [
                {
                    "id": m.id,
                    "lesson": m.lesson,
                    "outcome": m.outcome,
                    "module": m.module,
                    "tags": m.tags,
                    "votes": m.votes,
                    "created_at": m.created_at.isoformat() if m.created_at else None,
                }
                for m in mems
            ]

    def format_for_agent(self, memories: list[AgentMemory]) -> str:
        if not memories:
            return ""
        lines = ["[Lições aprendidas com conversas anteriores — use para guiar sua decisão]:"]
        for m in memories:
            outcome_icon = {"PRONTO": "✅", "FRIO": "❌", "HUMANO": "🤚"}.get(m.outcome, "•")
            lines.append(f"{outcome_icon} {m.lesson}")
        return "\n".join(lines)


# Singleton
memory_manager = MemoryManager()
