"""Live customer support chat service and WebSocket connection manager."""

from collections import defaultdict
import re
import secrets
from fastapi import WebSocket
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import (
    CHAT_CONVERSATION_STATUSES,
    ChatConversation,
    ChatMessage,
    ChatParticipant,
    utc_now,
)


EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_MESSAGE_LENGTH = 2000


class ChatServiceError(Exception):
    """Domain validation or authorization error for chat operations."""


class ChatConnectionManager:
    """Manages active WebSocket connections for customers, support agents, and the admin lobby."""

    def __init__(self) -> None:
        self._customer_sockets: dict[int, set[WebSocket]] = defaultdict(set)
        self._agent_sockets: dict[int, set[WebSocket]] = defaultdict(set)
        self._admin_lobby: set[WebSocket] = set()

    async def connect_customer(self, conversation_id: int, websocket: WebSocket) -> None:
        await websocket.accept()
        self._customer_sockets[conversation_id].add(websocket)

    def disconnect_customer(self, conversation_id: int, websocket: WebSocket) -> None:
        sockets = self._customer_sockets.get(conversation_id)
        if sockets is not None:
            sockets.discard(websocket)
            if not sockets:
                self._customer_sockets.pop(conversation_id, None)

    async def connect_agent(self, conversation_id: int, websocket: WebSocket) -> None:
        await websocket.accept()
        self._agent_sockets[conversation_id].add(websocket)

    def disconnect_agent(self, conversation_id: int, websocket: WebSocket) -> None:
        sockets = self._agent_sockets.get(conversation_id)
        if sockets is not None:
            sockets.discard(websocket)
            if not sockets:
                self._agent_sockets.pop(conversation_id, None)

    async def connect_admin_lobby(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self._admin_lobby.add(websocket)

    def disconnect_admin_lobby(self, websocket: WebSocket) -> None:
        self._admin_lobby.discard(websocket)

    async def _send_safe(self, sockets: set[WebSocket], payload: dict) -> list[WebSocket]:
        dead: list[WebSocket] = []
        for ws in list(sockets):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        return dead

    async def broadcast_to_conversation(self, conversation_id: int, payload: dict) -> None:
        """Broadcast an event to both customer and agent sockets in a conversation."""
        if conversation_id in self._customer_sockets:
            dead_cust = await self._send_safe(self._customer_sockets[conversation_id], payload)
            for ws in dead_cust:
                self.disconnect_customer(conversation_id, ws)

        if conversation_id in self._agent_sockets:
            dead_agent = await self._send_safe(self._agent_sockets[conversation_id], payload)
            for ws in dead_agent:
                self.disconnect_agent(conversation_id, ws)

    async def broadcast_to_counterpart(
        self,
        conversation_id: int,
        sender_role: str,
        payload: dict,
    ) -> None:
        """Broadcast typing/read events only to the opposite side."""
        if sender_role == "customer":
            if conversation_id in self._agent_sockets:
                dead = await self._send_safe(self._agent_sockets[conversation_id], payload)
                for ws in dead:
                    self.disconnect_agent(conversation_id, ws)
        else:
            if conversation_id in self._customer_sockets:
                dead = await self._send_safe(self._customer_sockets[conversation_id], payload)
                for ws in dead:
                    self.disconnect_customer(conversation_id, ws)

    async def broadcast_admin_lobby(self, payload: dict) -> None:
        """Notify all connected admin dashboard tabs of conversation updates."""
        dead = await self._send_safe(self._admin_lobby, payload)
        for ws in dead:
            self.disconnect_admin_lobby(ws)


chat_manager = ChatConnectionManager()


def get_or_create_visitor_token(session: dict) -> str:
    """Return the signed-session visitor token for chat ownership checks."""
    token = session.get("chat_visitor_token")
    if not token or not isinstance(token, str):
        token = secrets.token_urlsafe(32)
        session["chat_visitor_token"] = token
    return token


def verify_customer_ownership(conversation: ChatConversation, session: dict) -> bool:
    """Verify the current session owns the requested customer conversation."""
    token = session.get("chat_visitor_token")
    if not token or not isinstance(token, str):
        return False
    return secrets.compare_digest(conversation.session_token, token)


def validate_guest_info(name: str, email: str, require_email: bool = True) -> tuple[str, str | None]:
    """Validate customer name and optional/required email."""
    clean_name = name.strip()
    clean_email = email.strip().lower()

    if len(clean_name) < 2 or len(clean_name) > 120:
        raise ChatServiceError("Please enter your name (2 to 120 characters).")

    if require_email:
        if not clean_email or len(clean_email) > 255 or not EMAIL_PATTERN.match(clean_email):
            raise ChatServiceError("Please enter a valid email address.")
    elif clean_email:
        if len(clean_email) > 255 or not EMAIL_PATTERN.match(clean_email):
            raise ChatServiceError("Please enter a valid email address.")

    return clean_name, (clean_email or None)


def validate_message_content(raw_content: object) -> str:
    """Validate incoming chat message text and enforce length limits."""
    if not isinstance(raw_content, str):
        raise ChatServiceError("Message content must be text.")
    cleaned = raw_content.strip()
    if not cleaned:
        raise ChatServiceError("Message cannot be empty.")
    if len(cleaned) > MAX_MESSAGE_LENGTH:
        raise ChatServiceError(f"Message must be {MAX_MESSAGE_LENGTH} characters or fewer.")
    return cleaned


def serialize_message(msg: ChatMessage) -> dict:
    """Serialize a ChatMessage ORM instance into JSON-safe dict."""
    return {
        "id": msg.id,
        "conversation_id": msg.conversation_id,
        "sender_type": msg.sender_type,
        "sender_name": msg.sender_name,
        "content": msg.content,
        "is_read": msg.is_read,
        "created_at": msg.created_at.isoformat(),
    }


def serialize_conversation(conv: ChatConversation) -> dict:
    """Serialize a ChatConversation ORM instance into JSON-safe dict."""
    return {
        "id": conv.id,
        "customer_name": conv.customer_name,
        "customer_email": conv.customer_email,
        "status": conv.status,
        "assigned_agent": conv.assigned_agent,
        "unread_customer_count": conv.unread_customer_count,
        "unread_admin_count": conv.unread_admin_count,
        "last_message_at": conv.last_message_at.isoformat(),
        "created_at": conv.created_at.isoformat(),
    }


def create_conversation(
    db: Session,
    customer_name: str,
    customer_email: str | None,
    session_token: str,
) -> tuple[ChatConversation, list[ChatMessage]]:
    """Create a new support conversation, customer participant, and welcome message."""
    now = utc_now()
    conv = ChatConversation(
        customer_name=customer_name,
        customer_email=customer_email,
        session_token=session_token,
        status="open",
        unread_customer_count=0,
        unread_admin_count=1,
        last_message_at=now,
    )
    db.add(conv)
    db.flush()

    participant = ChatParticipant(
        conversation_id=conv.id,
        role="customer",
        identifier=customer_email or session_token[:32],
        display_name=customer_name,
        last_seen_at=now,
    )
    welcome = ChatMessage(
        conversation_id=conv.id,
        sender_type="system",
        sender_name="Himalayan Temple Books",
        content=(
            f"Namaste {customer_name}! How can we help you with temple books, "
            "orders, or pilgrimage guides today?"
        ),
        is_read=True,
        created_at=now,
    )
    db.add(participant)
    db.add(welcome)
    db.commit()
    db.refresh(conv)
    db.refresh(welcome)
    return conv, [welcome]


def add_message(
    db: Session,
    conversation_id: int,
    sender_type: str,
    sender_name: str,
    content: str,
) -> ChatMessage:
    """Persist a chat message and update unread counters."""
    conv = db.scalar(select(ChatConversation).where(ChatConversation.id == conversation_id))
    if conv is None:
        raise ChatServiceError("Conversation not found.")
    if conv.status == "closed":
        raise ChatServiceError("This conversation is closed.")

    now = utc_now()
    msg = ChatMessage(
        conversation_id=conversation_id,
        sender_type=sender_type,
        sender_name=sender_name,
        content=content,
        is_read=False,
        created_at=now,
    )
    db.add(msg)

    conv.last_message_at = now
    if sender_type == "customer":
        conv.unread_admin_count += 1
    elif sender_type == "agent":
        conv.unread_customer_count += 1

    db.commit()
    db.refresh(msg)
    return msg


def mark_conversation_read(db: Session, conversation_id: int, reader_role: str) -> None:
    """Reset unread counter for the reader and mark opposite-side messages as read."""
    conv = db.scalar(select(ChatConversation).where(ChatConversation.id == conversation_id))
    if conv is None:
        return

    if reader_role == "customer":
        conv.unread_customer_count = 0
        target_sender = "agent"
    else:
        conv.unread_admin_count = 0
        target_sender = "customer"

    db.execute(
        update(ChatMessage)
        .where(
            ChatMessage.conversation_id == conversation_id,
            ChatMessage.sender_type == target_sender,
            ChatMessage.is_read.is_(False),
        )
        .values(is_read=True)
    )
    db.commit()


def ensure_agent_participant(db: Session, conversation_id: int, agent_name: str) -> None:
    """Record or refresh an admin agent's participation in a conversation."""
    now = utc_now()
    existing = db.scalar(
        select(ChatParticipant).where(
            ChatParticipant.conversation_id == conversation_id,
            ChatParticipant.role == "agent",
            ChatParticipant.identifier == agent_name,
        )
    )
    if existing is None:
        db.add(
            ChatParticipant(
                conversation_id=conversation_id,
                role="agent",
                identifier=agent_name,
                display_name=agent_name,
                last_seen_at=now,
            )
        )
    else:
        existing.last_seen_at = now
    db.commit()


def assign_agent(db: Session, conversation_id: int, agent_name: str) -> ChatConversation:
    """Assign a support agent to a conversation."""
    clean_agent = agent_name.strip()
    if len(clean_agent) < 2 or len(clean_agent) > 100:
        raise ChatServiceError("Agent name must be between 2 and 100 characters.")

    conv = db.scalar(select(ChatConversation).where(ChatConversation.id == conversation_id))
    if conv is None:
        raise ChatServiceError("Conversation not found.")

    conv.assigned_agent = clean_agent
    db.commit()
    db.refresh(conv)
    ensure_agent_participant(db, conversation_id, clean_agent)
    return conv


def set_conversation_status(
    db: Session,
    conversation_id: int,
    new_status: str,
    actor_name: str,
) -> tuple[ChatConversation, ChatMessage]:
    """Open or close a conversation and append a persisted system audit message."""
    if new_status not in CHAT_CONVERSATION_STATUSES:
        raise ChatServiceError("Status must be 'open' or 'closed'.")

    conv = db.scalar(select(ChatConversation).where(ChatConversation.id == conversation_id))
    if conv is None:
        raise ChatServiceError("Conversation not found.")

    now = utc_now()
    conv.status = new_status
    conv.last_message_at = now
    note = (
        f"Conversation closed by {actor_name}."
        if new_status == "closed"
        else f"Conversation reopened by {actor_name}."
    )
    sys_msg = ChatMessage(
        conversation_id=conversation_id,
        sender_type="system",
        sender_name="System",
        content=note,
        is_read=True,
        created_at=now,
    )
    db.add(sys_msg)
    db.commit()
    db.refresh(conv)
    db.refresh(sys_msg)
    return conv, sys_msg
