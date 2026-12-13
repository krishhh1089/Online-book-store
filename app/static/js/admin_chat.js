(function () {
  "use strict";

  const root = document.getElementById("admin-chat-root");
  if (!root) return;

  const csrfToken = root.dataset.csrf || "";
  const listEl = document.getElementById("admin-conv-list");
  const emptyPrompt = document.getElementById("admin-chat-empty");
  const activePane = document.getElementById("admin-chat-active");
  const custNameEl = document.getElementById("admin-cust-name");
  const custEmailEl = document.getElementById("admin-cust-email");
  const convStatusBadge = document.getElementById("admin-conv-status");
  const wsStatusBadge = document.getElementById("admin-ws-status");
  const agentInput = document.getElementById("admin-agent-input");
  const assignForm = document.getElementById("admin-assign-form");
  const statusBtn = document.getElementById("admin-toggle-status-btn");
  const messagesEl = document.getElementById("admin-chat-messages");
  const typingEl = document.getElementById("admin-chat-typing");
  const replyForm = document.getElementById("admin-reply-form");
  const replyInput = document.getElementById("admin-reply-input");

  let conversations = [];
  try {
    conversations = JSON.parse(root.dataset.conversations || "[]");
  } catch (_e) {
    conversations = [];
  }

  let selectedId = null;
  let activeSocket = null;
  let lobbySocket = null;
  let typingTimer = null;
  const renderedIds = new Set();

  function wsUrl(path) {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    return proto + "//" + window.location.host + path;
  }

  function formatTime(isoStr) {
    try {
      return new Date(isoStr).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    } catch (_e) {
      return "";
    }
  }

  function upsertConversation(conv) {
    const idx = conversations.findIndex(function (c) {
      return c.id === conv.id;
    });
    if (idx >= 0) {
      conversations[idx] = conv;
    } else {
      conversations.unshift(conv);
    }
    conversations.sort(function (a, b) {
      if (a.status !== b.status) return a.status === "open" ? -1 : 1;
      return new Date(b.last_message_at) - new Date(a.last_message_at);
    });
    renderConversationList();
    if (selectedId === conv.id) {
      updateActiveHeader(conv);
    }
  }

  function renderConversationList() {
    listEl.innerHTML = "";
    if (!conversations.length) {
      const empty = document.createElement("div");
      empty.className = "book-meta";
      empty.style.padding = "1rem";
      empty.textContent = "No support conversations yet.";
      listEl.appendChild(empty);
      return;
    }

    conversations.forEach(function (conv) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "admin-conv-item" + (conv.id === selectedId ? " active" : "");
      btn.addEventListener("click", function () {
        selectConversation(conv.id);
      });

      const top = document.createElement("div");
      top.className = "admin-conv-top";

      const title = document.createElement("strong");
      title.textContent = conv.customer_name;
      top.appendChild(title);

      if (conv.unread_admin_count > 0) {
        const unread = document.createElement("span");
        unread.className = "badge badge-stock-low";
        unread.textContent = String(conv.unread_admin_count) + " new";
        top.appendChild(unread);
      }

      const sub = document.createElement("div");
      sub.className = "admin-conv-sub";
      const agentLabel = conv.assigned_agent ? " \u00b7 Agent: " + conv.assigned_agent : " \u00b7 Unassigned";
      sub.textContent = (conv.customer_email || "Authenticated customer") + agentLabel;

      const status = document.createElement("span");
      status.className = "badge " + (conv.status === "open" ? "badge-stock-ok" : "badge-stock-out");
      status.textContent = conv.status === "open" ? "Open" : "Closed";

      btn.appendChild(top);
      btn.appendChild(sub);
      btn.appendChild(status);
      listEl.appendChild(btn);
    });
  }

  function updateActiveHeader(conv) {
    custNameEl.textContent = conv.customer_name;
    custEmailEl.textContent = conv.customer_email || "Session-identified customer";
    convStatusBadge.textContent = conv.status === "open" ? "Open" : "Closed";
    convStatusBadge.className = "badge " + (conv.status === "open" ? "badge-stock-ok" : "badge-stock-out");
    agentInput.value = conv.assigned_agent || "";
    statusBtn.textContent = conv.status === "open" ? "Close Conversation" : "Reopen Conversation";
    statusBtn.dataset.nextStatus = conv.status === "open" ? "closed" : "open";
    replyInput.disabled = conv.status === "closed";
    replyForm.querySelector("button[type='submit']").disabled = conv.status === "closed";
  }

  function appendMessage(msg) {
    if (!msg || (msg.id && renderedIds.has(msg.id))) return;
    if (msg.id) renderedIds.add(msg.id);

    const row = document.createElement("div");
    row.className = "chat-msg chat-msg-" + msg.sender_type;

    const meta = document.createElement("div");
    meta.className = "chat-msg-meta";
    meta.textContent = msg.sender_name + " \u00b7 " + formatTime(msg.created_at);

    const body = document.createElement("div");
    body.className = "chat-msg-body";
    body.textContent = msg.content;

    row.appendChild(meta);
    row.appendChild(body);
    messagesEl.appendChild(row);
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  async function selectConversation(convId) {
    selectedId = convId;
    renderConversationList();
    emptyPrompt.hidden = true;
    activePane.hidden = false;
    typingEl.hidden = true;
    messagesEl.innerHTML = "";
    renderedIds.clear();

    if (activeSocket) {
      activeSocket.close();
      activeSocket = null;
    }

    try {
      const resp = await fetch("/chat/conversations/" + convId + "/messages");
      if (!resp.ok) return;
      const data = await resp.json();
      upsertConversation(data.conversation);
      (data.messages || []).forEach(appendMessage);
    } catch (_e) {
      return;
    }

    wsStatusBadge.textContent = "Connecting...";
    wsStatusBadge.className = "chat-conn-pill conn-warn";
    activeSocket = new WebSocket(wsUrl("/ws/agent/" + convId));

    activeSocket.addEventListener("open", function () {
      wsStatusBadge.textContent = "Live";
      wsStatusBadge.className = "chat-conn-pill conn-ok";
    });

    activeSocket.addEventListener("message", function (event) {
      let data;
      try {
        data = JSON.parse(event.data);
      } catch (_e) {
        return;
      }

      if (data.type === "message" && data.message) {
        appendMessage(data.message);
        typingEl.hidden = true;
        if (data.conversation) {
          upsertConversation(data.conversation);
        }
      } else if (data.type === "typing") {
        if (data.is_typing) {
          typingEl.textContent = (data.sender_name || "Customer") + " is typing...";
          typingEl.hidden = false;
        } else {
          typingEl.hidden = true;
        }
      } else if (data.type === "conversation_updated" && data.conversation) {
        upsertConversation(data.conversation);
      }
    });

    activeSocket.addEventListener("close", function () {
      wsStatusBadge.textContent = "Disconnected";
      wsStatusBadge.className = "chat-conn-pill conn-off";
    });
  }

  replyForm.addEventListener("submit", function (e) {
    e.preventDefault();
    const content = replyInput.value.trim();
    if (!content || !activeSocket || activeSocket.readyState !== WebSocket.OPEN) return;
    activeSocket.send(JSON.stringify({ type: "message", content: content }));
    activeSocket.send(JSON.stringify({ type: "typing", is_typing: false }));
    replyInput.value = "";
  });

  replyInput.addEventListener("input", function () {
    if (!activeSocket || activeSocket.readyState !== WebSocket.OPEN) return;
    activeSocket.send(JSON.stringify({ type: "typing", is_typing: true }));
    clearTimeout(typingTimer);
    typingTimer = setTimeout(function () {
      if (activeSocket && activeSocket.readyState === WebSocket.OPEN) {
        activeSocket.send(JSON.stringify({ type: "typing", is_typing: false }));
      }
    }, 1500);
  });

  assignForm.addEventListener("submit", async function (e) {
    e.preventDefault();
    if (!selectedId) return;
    const agentName = agentInput.value.trim();
    const resp = await fetch("/admin/chat/" + selectedId + "/assign", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": csrfToken,
      },
      body: JSON.stringify({ agent_name: agentName, csrf_token: csrfToken }),
    });
    if (resp.ok) {
      const data = await resp.json();
      upsertConversation(data.conversation);
    }
  });

  statusBtn.addEventListener("click", async function () {
    if (!selectedId) return;
    const nextStatus = statusBtn.dataset.nextStatus || "closed";
    const resp = await fetch("/admin/chat/" + selectedId + "/status", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": csrfToken,
      },
      body: JSON.stringify({ status: nextStatus, csrf_token: csrfToken }),
    });
    if (resp.ok) {
      const data = await resp.json();
      upsertConversation(data.conversation);
    }
  });

  function connectLobby() {
    lobbySocket = new WebSocket(wsUrl("/ws/admin/lobby"));
    lobbySocket.addEventListener("message", function (event) {
      let data;
      try {
        data = JSON.parse(event.data);
      } catch (_e) {
        return;
      }
      if (data.conversation) {
        upsertConversation(data.conversation);
      }
    });
    lobbySocket.addEventListener("close", function () {
      setTimeout(connectLobby, 3000);
    });
  }

  renderConversationList();
  connectLobby();
  if (conversations.length > 0) {
    selectConversation(conversations[0].id);
  }
})();
