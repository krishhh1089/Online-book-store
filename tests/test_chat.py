"""Tests for live customer support chat: WebSockets, persistence, ownership, and admin controls."""

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.main import app
from app.models import ChatConversation, ChatMessage, ChatParticipant
from tests.conftest import ADMIN_TEST_PASSWORD, extract_csrf


def _start_customer_chat(client: TestClient, name: str = "Sita Gurung", email: str = "sita@example.com"):
    me = client.get("/chat/me").json()
    resp = client.post(
        "/chat/conversations",
        json={"name": name, "email": email, "csrf_token": me["csrf_token"]},
    )
    return resp


def _login_admin(client: TestClient) -> str:
    login_page = client.get("/admin/login")
    csrf = extract_csrf(login_page.text)
    res = client.post(
        "/admin/login",
        data={"username": "admin", "password": ADMIN_TEST_PASSWORD, "csrf_token": csrf},
        follow_redirects=False,
    )
    assert res.status_code == 303
    dash = client.get("/admin/chat")
    assert dash.status_code == 200
    return extract_csrf(dash.text)


def test_storefront_widget_present_and_admin_chat_protected(client):
    home = client.get("/")
    assert home.status_code == 200
    assert "htb-chat-widget" in home.text
    assert "/static/js/chat_widget.js" in home.text

    unauth_page = client.get("/admin/chat", follow_redirects=False)
    assert unauth_page.status_code == 303
    assert unauth_page.headers["location"] == "/admin/login"

    unauth_api = client.get("/admin/chat/conversations")
    assert unauth_api.status_code == 401


def test_create_conversation_validation_csrf_and_rate_limit(client):
    me = client.get("/chat/me").json()
    csrf = me["csrf_token"]

    bad_csrf = client.post(
        "/chat/conversations",
        json={"name": "Sita", "email": "sita@example.com", "csrf_token": "wrong"},
    )
    assert bad_csrf.status_code == 403

    bad_email = client.post(
        "/chat/conversations",
        json={"name": "Sita", "email": "not-an-email", "csrf_token": csrf},
    )
    assert bad_email.status_code == 400

    # bad_email above counted as attempt 1 of 10; next 9 succeed, 11th is rate-limited
    for i in range(9):
        ok = client.post(
            "/chat/conversations",
            json={"name": f"Guest {i}", "email": f"g{i}@example.com", "csrf_token": csrf},
        )
        assert ok.status_code == 201

    limited = client.post(
        "/chat/conversations",
        json={"name": "Guest 11", "email": "g11@example.com", "csrf_token": csrf},
    )
    assert limited.status_code == 429


def test_customer_cannot_access_another_customers_conversation(test_env):
    with TestClient(app) as client_a, TestClient(app) as client_b:
        resp_a = _start_customer_chat(client_a, name="Rama", email="rama@example.com")
        assert resp_a.status_code == 201
        conv_id = resp_a.json()["conversation"]["id"]

        # Customer B cannot fetch history
        forbidden = client_b.get(f"/chat/conversations/{conv_id}/messages")
        assert forbidden.status_code == 403

        # Customer B cannot connect to customer or agent WebSocket
        with pytest.raises(WebSocketDisconnect):
            with client_b.websocket_connect(f"/ws/customer/{conv_id}"):
                pass

        with pytest.raises(WebSocketDisconnect):
            with client_b.websocket_connect(f"/ws/agent/{conv_id}"):
                pass


def test_realtime_customer_admin_messaging_and_persistence(test_env):
    with TestClient(app) as cust_client, TestClient(app) as admin_client:
        created = _start_customer_chat(cust_client, name="Ananda", email="ananda@example.com")
        assert created.status_code == 201
        conv_id = created.json()["conversation"]["id"]

        _login_admin(admin_client)

        with (
            cust_client.websocket_connect(f"/ws/customer/{conv_id}") as cust_ws,
            admin_client.websocket_connect(f"/ws/agent/{conv_id}") as admin_ws,
        ):
            # Customer sends message -> Admin receives it
            cust_ws.send_json({"type": "message", "content": "Do you have Kedarnath guides?"})
            cust_echo = cust_ws.receive_json()
            admin_recv = admin_ws.receive_json()
            assert cust_echo["type"] == "message"
            assert admin_recv["message"]["content"] == "Do you have Kedarnath guides?"
            assert admin_recv["message"]["sender_type"] == "customer"

            # Typing indicator flows customer -> admin
            cust_ws.send_json({"type": "typing", "is_typing": True})
            typing_evt = admin_ws.receive_json()
            assert typing_evt["type"] == "typing"
            assert typing_evt["is_typing"] is True

            # Admin replies -> Customer receives it in real time
            admin_ws.send_json({"type": "message", "content": "Yes, 18 copies are ready to ship!"})
            admin_echo = admin_ws.receive_json()
            cust_recv = cust_ws.receive_json()
            assert admin_echo["message"]["sender_type"] == "agent"
            assert cust_recv["message"]["content"] == "Yes, 18 copies are ready to ship!"

            # Oversized message is rejected without disconnecting
            cust_ws.send_json({"type": "message", "content": "x" * 2005})
            err_evt = cust_ws.receive_json()
            assert err_evt["type"] == "error"

        # After disconnecting both WebSockets, history persists in DB
        history = cust_client.get(f"/chat/conversations/{conv_id}/messages")
        assert history.status_code == 200
        contents = [m["content"] for m in history.json()["messages"]]
        assert "Do you have Kedarnath guides?" in contents
        assert "Yes, 18 copies are ready to ship!" in contents

        with test_env["session_factory"]() as db:
            participants = db.scalars(
                select(ChatParticipant).where(ChatParticipant.conversation_id == conv_id)
            ).all()
            roles = {p.role for p in participants}
            assert roles == {"customer", "agent"}


def test_admin_assign_close_and_reopen_conversation(test_env):
    with TestClient(app) as cust_client, TestClient(app) as admin_client:
        created = _start_customer_chat(cust_client, name="Meera", email="meera@example.com")
        conv_id = created.json()["conversation"]["id"]
        admin_csrf = _login_admin(admin_client)

        assign_res = admin_client.post(
            f"/admin/chat/{conv_id}/assign",
            json={"agent_name": "Krishna", "csrf_token": admin_csrf},
        )
        assert assign_res.status_code == 200
        assert assign_res.json()["conversation"]["assigned_agent"] == "Krishna"

        close_res = admin_client.post(
            f"/admin/chat/{conv_id}/status",
            json={"status": "closed", "csrf_token": admin_csrf},
        )
        assert close_res.status_code == 200
        assert close_res.json()["conversation"]["status"] == "closed"

        # Customer cannot send messages while closed
        with cust_client.websocket_connect(f"/ws/customer/{conv_id}") as cust_ws:
            cust_ws.send_json({"type": "message", "content": "Hello?"})
            err = cust_ws.receive_json()
            assert err["type"] == "error"
            assert "closed" in err["message"].lower()

        # Admin reopens conversation
        reopen_res = admin_client.post(
            f"/admin/chat/{conv_id}/status",
            json={"status": "open", "csrf_token": admin_csrf},
        )
        assert reopen_res.status_code == 200
        assert reopen_res.json()["conversation"]["status"] == "open"

        with cust_client.websocket_connect(f"/ws/customer/{conv_id}") as cust_ws:
            cust_ws.send_json({"type": "message", "content": "Thanks for reopening!"})
            ok = cust_ws.receive_json()
            assert ok["type"] == "message"
            assert ok["message"]["content"] == "Thanks for reopening!"

        with test_env["session_factory"]() as db:
            conv = db.scalar(select(ChatConversation).where(ChatConversation.id == conv_id))
            assert conv.status == "open"
            msgs = db.scalars(
                select(ChatMessage).where(ChatMessage.conversation_id == conv_id)
            ).all()
            assert any(m.content == "Thanks for reopening!" for m in msgs)
