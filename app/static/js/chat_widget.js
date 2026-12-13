(function () {
  "use strict";

  const toggleBtn = document.getElementById("htb-chat-toggle");
  const unreadBadge = document.getElementById("htb-chat-unread");
  const panel = document.getElementById("htb-chat-panel");
  const closeBtn = document.getElementById("htb-chat-close");
  const statusEl = document.getElementById("htb-chat-conn");
  const prechatForm = document.getElementById("htb-prechat-form");
  const nameInput = document.getElementById("htb-chat-name");
  const emailInput = document.getElementById("htb-chat-email");
  const prechatError = document.getElementById("htb-prechat-error");
  const threadWrap = document.getElementById("htb-chat-thread");
  const messagesEl = document.getElementById("htb-chat-messages");
  const typingEl = document.getElementById("htb-chat-typing");
  const closedBanner = document.getElementById("htb-chat-closed");
  const msgForm = document.getElementById("htb-chat-msg-form");
  const msgInput = document.getElementById("htb-chat-input");

  if (!toggleBtn || !panel) return;

  let csrfToken = "";
  let conversation = null;
  let socket = null;
  let unreadCount = 0;
  let isOpen = false;
  let typingTimer = null;
  let reconnectTimer = null;
  const renderedIds = new Set();

  function wsUrl(path) {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    return proto + "//" + window.location.host + path;
  }

  function setStatus(text, stateClass) {
    statusEl.textContent = text;
    statusEl.className = "chat-conn-pill " + (stateClass || "");
  }

  function updateUnreadBadge() {
    if (unreadCount > 0 && !isOpen) {
      unreadBadge.textContent = String(unreadCount);
      unreadBadge.hidden = false;
    } else {
      unreadBadge.hidden = true;
    }
  }

  function formatTime(isoStr) {
    try {
      const d = new Date(isoStr);
      return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    } catch (_e) {
      return "";
    }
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

  function applyConversationState(conv) {
    conversation = conv;
    if (!conv) return;
    prechatForm.hidden = true;
    threadWrap.hidden = false;

    const isClosed = conv.status === "closed";
    closedBanner.hidden = !isClosed;
    msgInput.disabled = isClosed;
    msgForm.querySelector("button[type='submit']").disabled = isClosed;
  }

  function connectSocket() {
    if (!conversation) return;
    if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) {
      return;
    }

    setStatus("Connecting...", "conn-warn");
    socket = new WebSocket(wsUrl("/ws/customer/" + conversation.id));

    socket.addEventListener("open", function () {
      setStatus("Connected", "conn-ok");
      if (isOpen) {
        socket.send(JSON.stringify({ type: "read" }));
      }
    });

    socket.addEventListener("message", function (event) {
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
          applyConversationState(data.conversation);
        }
        if (data.message.sender_type === "agent") {
          if (isOpen && socket.readyState === WebSocket.OPEN) {
            socket.send(JSON.stringify({ type: "read" }));
            unreadCount = 0;
          } else {
            unreadCount += 1;
          }
          updateUnreadBadge();
        }
      } else if (data.type === "typing") {
        if (data.is_typing) {
          typingEl.textContent = (data.sender_name || "Support") + " is typing...";
          typingEl.hidden = false;
        } else {
          typingEl.hidden = true;
        }
      } else if (data.type === "conversation_updated" && data.conversation) {
        applyConversationState(data.conversation);
      } else if (data.type === "error" && data.message) {
        appendMessage({
          id: null,
          sender_type: "system",
          sender_name: "System",
          content: data.message,
          created_at: new Date().toISOString(),
        });
      }
    });

    socket.addEventListener("close", function () {
      setStatus("Offline", "conn-off");
      if (conversation && conversation.status === "open") {
        clearTimeout(reconnectTimer);
        reconnectTimer = setTimeout(connectSocket, 3000);
      }
    });
  }

  function openPanel() {
    isOpen = true;
    panel.hidden = false;
    toggleBtn.setAttribute("aria-expanded", "true");
    unreadCount = 0;
    updateUnreadBadge();
    if (socket && socket.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ type: "read" }));
    }
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function closePanel() {
    isOpen = false;
    panel.hidden = true;
    toggleBtn.setAttribute("aria-expanded", "false");
  }

  toggleBtn.addEventListener("click", function () {
    if (isOpen) closePanel();
    else openPanel();
  });

  closeBtn.addEventListener("click", closePanel);

  prechatForm.addEventListener("submit", async function (e) {
    e.preventDefault();
    prechatError.hidden = true;

    const payload = {
      name: nameInput.value.trim(),
      email: emailInput.value.trim(),
      csrf_token: csrfToken,
    };

    try {
      const resp = await fetch("/chat/conversations", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrfToken,
        },
        body: JSON.stringify(payload),
      });
      const data = await resp.json();
      if (!resp.ok) {
        prechatError.textContent = data.detail || "Unable to start chat.";
        prechatError.hidden = false;
        return;
      }
      applyConversationState(data.conversation);
      (data.messages || []).forEach(appendMessage);
      connectSocket();
      msgInput.focus();
    } catch (_err) {
      prechatError.textContent = "Network error. Please try again.";
      prechatError.hidden = false;
    }
  });

  msgForm.addEventListener("submit", function (e) {
    e.preventDefault();
    const content = msgInput.value.trim();
    if (!content || !socket || socket.readyState !== WebSocket.OPEN) return;
    socket.send(JSON.stringify({ type: "message", content: content }));
    socket.send(JSON.stringify({ type: "typing", is_typing: false }));
    msgInput.value = "";
  });

  msgInput.addEventListener("input", function () {
    if (!socket || socket.readyState !== WebSocket.OPEN) return;
    socket.send(JSON.stringify({ type: "typing", is_typing: true }));
    clearTimeout(typingTimer);
    typingTimer = setTimeout(function () {
      if (socket && socket.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify({ type: "typing", is_typing: false }));
      }
    }, 1500);
  });

  async function initWidget() {
    try {
      const resp = await fetch("/chat/me");
      if (!resp.ok) return;
      const data = await resp.json();
      csrfToken = data.csrf_token || "";

      if (data.identified_customer) {
        if (data.identified_customer.name && !nameInput.value) {
          nameInput.value = data.identified_customer.name;
        }
        if (data.identified_customer.email && !emailInput.value) {
          emailInput.value = data.identified_customer.email;
        }
      }

      if (data.conversation) {
        applyConversationState(data.conversation);
        (data.messages || []).forEach(appendMessage);
        unreadCount = data.conversation.unread_customer_count || 0;
        updateUnreadBadge();
        connectSocket();
      } else {
        setStatus("Ready", "conn-ok");
      }
    } catch (_err) {
      setStatus("Offline", "conn-off");
    }
  }

  initWidget();
})();
