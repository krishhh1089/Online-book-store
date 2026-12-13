"""Customer and admin live-support chat HTTP + WebSocket routes."""

import json
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.database import get_db
from app.models import ChatConversation
from app.security import get_client_ip, get_csrf_token, rate_limiter, verify_csrf_token
from app.services.admin import is_admin_authenticated
from app.services.chat import (
    ChatServiceError,
    add_message,
    assign_agent,
    chat_manager,
    create_conversation,
    ensure_agent_participant,
    get_or_create_visitor_token,
    mark_conversation_read,
    serialize_conversation,
    serialize_message,
    set_conversation_status,
    validate_guest_info,
    validate_message_content,
    verify_customer_ownership,
)
from app.templating import templates

router = APIRouter(tags=["chat"])


def _get_ws_client_ip(websocket: WebSocket) -> str:
    forwarded = websocket.headers.get("x-forwarded-for")
    if forwarded:
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    if websocket.client and websocket.client.host:
        return websocket.client.host
    return "unknown"


def _is_ws_admin(websocket: WebSocket) -> bool:
    settings = get_settings()
    admin_user = websocket.session.get("admin_user")
    return bool(admin_user and isinstance(admin_user, str) and admin_user == settings.admin_username)


def _identified_customer_from_session(request: Request) -> dict | None:
    """Identify returning/checked-out customers or signed-in users from session."""
    profile = request.session.get("customer_profile")
    if isinstance(profile, dict) and profile.get("name"):
        return {
            "name": str(profile["name"]),
            "email": str(profile.get("email", "")),
            "source": "order_session",
        }
    return None


@router.get("/chat/me")
async def chat_session_state(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    """Return CSRF token, identified customer info, and active conversation if owned by session."""
    csrf = get_csrf_token(request)
    identified = _identified_customer_from_session(request)
    conv_id = request.session.get("chat_conversation_id")

    active_conv = None
    messages_data: list[dict] = []

    if isinstance(conv_id, int):
        conv = db.scalar(
            select(ChatConversation)
            .options(selectinload(ChatConversation.messages))
            .where(ChatConversation.id == conv_id)
        )
        if conv is not None and verify_customer_ownership(conv, request.session):
            active_conv = serialize_conversation(conv)
            messages_data = [serialize_message(m) for m in conv.messages]
        else:
            request.session.pop("chat_conversation_id", None)

    return JSONResponse(
        {
            "csrf_token": csrf,
            "identified_customer": identified,
            "conversation": active_conv,
            "messages": messages_data,
        }
    )


@router.post("/chat/conversations")
async def start_conversation(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    """Create a support conversation for a guest or session-identified customer."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload.")

    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON payload.")

    submitted_csrf = request.headers.get("x-csrf-token") or body.get("csrf_token")
    if not verify_csrf_token(request, submitted_csrf):
        raise HTTPException(status_code=403, detail="Invalid or missing CSRF token.")

    client_ip = get_client_ip(request)
    allowed, retry_after = rate_limiter.check_and_record(
        scope="chat_create",
        key=client_ip,
        limit=10,
        window_seconds=300,
    )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"Too many chat requests. Please wait {retry_after} seconds.",
        )

    identified = _identified_customer_from_session(request)
    raw_name = str(body.get("name") or (identified["name"] if identified else ""))
    raw_email = str(body.get("email") or (identified.get("email", "") if identified else ""))

    # Guest users must provide both name and email; session-identified customers have email optional.
    require_email = identified is None
    try:
        clean_name, clean_email = validate_guest_info(raw_name, raw_email, require_email=require_email)
    except ChatServiceError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    visitor_token = get_or_create_visitor_token(request.session)
    conv, initial_messages = create_conversation(
        db=db,
        customer_name=clean_name,
        customer_email=clean_email,
        session_token=visitor_token,
    )

    request.session["chat_conversation_id"] = conv.id
    if not identified:
        request.session["customer_profile"] = {
            "name": clean_name,
            "email": clean_email or "",
        }

    conv_data = serialize_conversation(conv)
    await chat_manager.broadcast_admin_lobby(
        {
            "type": "new_conversation",
            "conversation": conv_data,
        }
    )

    return JSONResponse(
        {
            "conversation": conv_data,
            "messages": [serialize_message(m) for m in initial_messages],
        },
        status_code=201,
    )


@router.get("/chat/conversations/{conversation_id}/messages")
async def get_conversation_messages(
    conversation_id: int,
    request: Request,
    db: Session = Depends(get_db),
) -> JSONResponse:
    """Return persisted messages for a conversation after verifying ownership or admin role."""
    conv = db.scalar(
        select(ChatConversation)
        .options(selectinload(ChatConversation.messages))
        .where(ChatConversation.id == conversation_id)
    )
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")

    is_admin = is_admin_authenticated(request)
    is_owner = verify_customer_ownership(conv, request.session)
    if not (is_admin or is_owner):
        raise HTTPException(status_code=403, detail="Not authorized to access this conversation.")

    reader_role = "agent" if is_admin else "customer"
    mark_conversation_read(db, conversation_id, reader_role)
    db.refresh(conv)

    return JSONResponse(
        {
            "conversation": serialize_conversation(conv),
            "messages": [serialize_message(m) for m in conv.messages],
        }
    )


@router.websocket("/ws/customer/{conversation_id}")
async def customer_chat_ws(
    websocket: WebSocket,
    conversation_id: int,
    db: Session = Depends(get_db),
) -> None:
    """Real-time WebSocket endpoint for a customer in their own conversation."""
    conv = db.scalar(select(ChatConversation).where(ChatConversation.id == conversation_id))
    if conv is None or not verify_customer_ownership(conv, websocket.session):
        await websocket.close(code=1008, reason="Unauthorized conversation access")
        return
    customer_name = conv.customer_name
    mark_conversation_read(db, conversation_id, "customer")

    await chat_manager.connect_customer(conversation_id, websocket)
    client_ip = _get_ws_client_ip(websocket)

    try:
        while True:
            raw_text = await websocket.receive_text()
            try:
                data = json.loads(raw_text)
            except json.JSONDecodeError:
                await websocket.send_json({"type": "error", "message": "Invalid JSON message."})
                continue

            if not isinstance(data, dict):
                await websocket.send_json({"type": "error", "message": "Invalid event payload."})
                continue

            event_type = data.get("type")
            if event_type == "typing":
                await chat_manager.broadcast_to_counterpart(
                    conversation_id,
                    "customer",
                    {
                        "type": "typing",
                        "sender_type": "customer",
                        "sender_name": customer_name,
                        "is_typing": bool(data.get("is_typing")),
                    },
                )
                continue

            if event_type == "read":
                db.expire_all()
                mark_conversation_read(db, conversation_id, "customer")
                continue

            if event_type != "message":
                await websocket.send_json({"type": "error", "message": "Unsupported event type."})
                continue

            allowed, retry_after = rate_limiter.check_and_record(
                scope="ws_customer_msg",
                key=f"{client_ip}:{conversation_id}",
                limit=30,
                window_seconds=60,
            )
            if not allowed:
                await websocket.send_json(
                    {
                        "type": "error",
                        "message": f"You are sending messages too fast. Wait {retry_after}s.",
                    }
                )
                continue

            try:
                content = validate_message_content(data.get("content"))
                db.expire_all()
                msg = add_message(
                    db=db,
                    conversation_id=conversation_id,
                    sender_type="customer",
                    sender_name=customer_name,
                    content=content,
                )
                conv = db.scalar(
                    select(ChatConversation).where(ChatConversation.id == conversation_id)
                )
                msg_payload = serialize_message(msg)
                conv_payload = serialize_conversation(conv)
            except ChatServiceError as exc:
                await websocket.send_json({"type": "error", "message": str(exc)})
                continue

            await chat_manager.broadcast_to_conversation(
                conversation_id,
                {"type": "message", "message": msg_payload, "conversation": conv_payload},
            )
            await chat_manager.broadcast_admin_lobby(
                {"type": "conversation_updated", "conversation": conv_payload, "last_message": msg_payload}
            )
    except WebSocketDisconnect:
        chat_manager.disconnect_customer(conversation_id, websocket)


@router.websocket("/ws/agent/{conversation_id}")
async def agent_chat_ws(
    websocket: WebSocket,
    conversation_id: int,
    db: Session = Depends(get_db),
) -> None:
    """Real-time WebSocket endpoint for an authenticated admin support agent."""
    if not _is_ws_admin(websocket):
        await websocket.close(code=1008, reason="Admin authentication required")
        return

    agent_name = str(websocket.session.get("admin_user", "Admin"))
    conv = db.scalar(select(ChatConversation).where(ChatConversation.id == conversation_id))
    if conv is None:
        await websocket.close(code=1008, reason="Conversation not found")
        return
    ensure_agent_participant(db, conversation_id, agent_name)
    mark_conversation_read(db, conversation_id, "agent")
    db.refresh(conv)
    conv_payload = serialize_conversation(conv)

    await chat_manager.connect_agent(conversation_id, websocket)
    await chat_manager.broadcast_admin_lobby(
        {"type": "conversation_updated", "conversation": conv_payload}
    )

    try:
        while True:
            raw_text = await websocket.receive_text()
            try:
                data = json.loads(raw_text)
            except json.JSONDecodeError:
                await websocket.send_json({"type": "error", "message": "Invalid JSON message."})
                continue

            if not isinstance(data, dict):
                await websocket.send_json({"type": "error", "message": "Invalid event payload."})
                continue

            event_type = data.get("type")
            if event_type == "typing":
                await chat_manager.broadcast_to_counterpart(
                    conversation_id,
                    "agent",
                    {
                        "type": "typing",
                        "sender_type": "agent",
                        "sender_name": agent_name,
                        "is_typing": bool(data.get("is_typing")),
                    },
                )
                continue

            if event_type == "read":
                db.expire_all()
                mark_conversation_read(db, conversation_id, "agent")
                continue

            if event_type != "message":
                await websocket.send_json({"type": "error", "message": "Unsupported event type."})
                continue

            try:
                content = validate_message_content(data.get("content"))
                db.expire_all()
                msg = add_message(
                    db=db,
                    conversation_id=conversation_id,
                    sender_type="agent",
                    sender_name=agent_name,
                    content=content,
                )
                mark_conversation_read(db, conversation_id, "agent")
                conv = db.scalar(
                    select(ChatConversation).where(ChatConversation.id == conversation_id)
                )
                msg_payload = serialize_message(msg)
                conv_payload = serialize_conversation(conv)
            except ChatServiceError as exc:
                await websocket.send_json({"type": "error", "message": str(exc)})
                continue

            await chat_manager.broadcast_to_conversation(
                conversation_id,
                {"type": "message", "message": msg_payload, "conversation": conv_payload},
            )
            await chat_manager.broadcast_admin_lobby(
                {"type": "conversation_updated", "conversation": conv_payload, "last_message": msg_payload}
            )
    except WebSocketDisconnect:
        chat_manager.disconnect_agent(conversation_id, websocket)


@router.websocket("/ws/admin/lobby")
async def admin_lobby_ws(websocket: WebSocket) -> None:
    """Real-time lobby stream for /admin/chat to receive new conversations and unread updates."""
    if not _is_ws_admin(websocket):
        await websocket.close(code=1008, reason="Admin authentication required")
        return

    await chat_manager.connect_admin_lobby(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        chat_manager.disconnect_admin_lobby(websocket)


@router.get("/admin/chat", response_class=HTMLResponse)
def admin_chat_dashboard(request: Request, db: Session = Depends(get_db)):
    """Render the admin live support chat dashboard."""
    if not is_admin_authenticated(request):
        return RedirectResponse(url="/admin/login", status_code=303)

    conversations = db.scalars(
        select(ChatConversation).order_by(
            ChatConversation.status.asc(),
            ChatConversation.last_message_at.desc(),
            ChatConversation.id.desc(),
        )
    ).all()

    settings = get_settings()
    return templates.TemplateResponse(
        request=request,
        name="admin/chat.html",
        context={
            "active_nav": "admin",
            "admin_tab": "chat",
            "conversations": [serialize_conversation(c) for c in conversations],
            "admin_username": settings.admin_username,
        },
    )


@router.get("/admin/chat/conversations")
def admin_list_conversations(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    """Return all support conversations for the authenticated admin."""
    if not is_admin_authenticated(request):
        raise HTTPException(status_code=401, detail="Admin authentication required.")

    conversations = db.scalars(
        select(ChatConversation).order_by(
            ChatConversation.status.asc(),
            ChatConversation.last_message_at.desc(),
            ChatConversation.id.desc(),
        )
    ).all()
    return JSONResponse({"conversations": [serialize_conversation(c) for c in conversations]})


@router.post("/admin/chat/{conversation_id}/assign")
async def admin_assign_agent(
    conversation_id: int,
    request: Request,
    db: Session = Depends(get_db),
) -> JSONResponse:
    """Assign a support agent to a conversation."""
    if not is_admin_authenticated(request):
        raise HTTPException(status_code=401, detail="Admin authentication required.")

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload.")

    submitted_csrf = request.headers.get("x-csrf-token") or (
        body.get("csrf_token") if isinstance(body, dict) else None
    )
    if not verify_csrf_token(request, submitted_csrf):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")

    agent_name = str(body.get("agent_name", "")) if isinstance(body, dict) else ""
    try:
        conv = assign_agent(db, conversation_id, agent_name)
    except ChatServiceError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    conv_payload = serialize_conversation(conv)
    await chat_manager.broadcast_to_conversation(
        conversation_id,
        {"type": "conversation_updated", "conversation": conv_payload},
    )
    await chat_manager.broadcast_admin_lobby(
        {"type": "conversation_updated", "conversation": conv_payload}
    )
    return JSONResponse({"conversation": conv_payload})


@router.post("/admin/chat/{conversation_id}/status")
async def admin_update_chat_status(
    conversation_id: int,
    request: Request,
    db: Session = Depends(get_db),
) -> JSONResponse:
    """Close or reopen a support conversation."""
    if not is_admin_authenticated(request):
        raise HTTPException(status_code=401, detail="Admin authentication required.")

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload.")

    submitted_csrf = request.headers.get("x-csrf-token") or (
        body.get("csrf_token") if isinstance(body, dict) else None
    )
    if not verify_csrf_token(request, submitted_csrf):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")

    new_status = str(body.get("status", "")).strip().lower() if isinstance(body, dict) else ""
    actor_name = str(request.session.get("admin_user", "Admin"))
    try:
        conv, sys_msg = set_conversation_status(db, conversation_id, new_status, actor_name)
    except ChatServiceError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    conv_payload = serialize_conversation(conv)
    msg_payload = serialize_message(sys_msg)
    await chat_manager.broadcast_to_conversation(
        conversation_id,
        {"type": "message", "message": msg_payload, "conversation": conv_payload},
    )
    await chat_manager.broadcast_admin_lobby(
        {"type": "conversation_updated", "conversation": conv_payload}
    )
    return JSONResponse({"conversation": conv_payload, "message": msg_payload})
