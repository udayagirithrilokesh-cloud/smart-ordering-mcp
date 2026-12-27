/* Twiggy Genie web client. Strict XSS hygiene: textContent/DOM nodes only. */
(() => {
  const TOKEN_KEY = "twiggy_token";
  const CONV_KEY = "twiggy_conv_id";

  let token = localStorage.getItem(TOKEN_KEY) || "";
  let convId = localStorage.getItem(CONV_KEY) || "";
  let profile = null;
  let ordersTimer = null;

  const $ = (id) => document.getElementById(id);

  function el(tag, attrs = {}, text = "") {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") node.className = v;
      else node.setAttribute(k, v);
    }
    if (text !== "") node.textContent = text;
    return node;
  }

  function clearNode(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  async function api(path, opts = {}) {
    const headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
    if (token) headers["Authorization"] = `Bearer ${token}`;
    const res = await fetch(path, Object.assign({}, opts, { headers }));
    if (res.status === 401 && token && !path.startsWith("/api/auth/")) {
      logout();
      throw new Error("Session expired. Please log in again.");
    }
    if (!res.ok) {
      let msg = `Request failed (${res.status})`;
      try {
        const body = await res.json();
        if (typeof body.detail === "string") msg = body.detail;
        else if (body.detail && body.detail.message) msg = body.detail.message;
      } catch (_e) {}
      throw new Error(msg);
    }
    return res.json();
  }

  function setStatus(text) {
    $("statusBadge").textContent = text;
  }

  function renderUserPill() {
    if (!profile) return;
    const algs = profile.allergens && profile.allergens.length
      ? `no ${profile.allergens.join(", ")}`
      : "no allergies";
    $("userPill").textContent = `${profile.city} · ${profile.diet} · ${algs} · ₹${profile.default_budget}`;
  }

  function appendMessage(role, text) {
    const cls = role === "user" ? "msg msg-user" : role === "error" ? "msg msg-error" : "msg msg-assistant";
    const node = el("div", { class: cls }, text);
    $("messages").appendChild(node);
    $("messages").scrollTop = $("messages").scrollHeight;
    return node;
  }

  function appendTraceItem(container, name, isErr, payload) {
    const details = el("details", { class: "trace-item" });
    const summary = el("summary", {}, `${isErr ? "!" : "✓"} ${name}`);
    const pre = el("pre", {}, JSON.stringify(payload, null, 2));
    details.appendChild(summary);
    details.appendChild(pre);
    container.appendChild(details);
    $("messages").scrollTop = $("messages").scrollHeight;
  }

  function appendPreviewCard(preview) {
    const card = el("div", { class: "preview-card" });
    card.appendChild(el("h3", {}, `Order preview — ${preview.restaurant_name}`));
    for (const item of preview.items || []) {
      const row = el("div", { class: "row-between" });
      row.appendChild(el("span", {}, `${item.quantity} × ${item.name} (${item.dish_id})`));
      row.appendChild(el("strong", {}, `₹${item.line_total}`));
      card.appendChild(row);
    }
    const tot = el("div", { class: "row-between" });
    tot.appendChild(el("span", {}, `ETA ~${preview.eta_minutes} min · ${preview.address}`));
    tot.appendChild(el("strong", {}, `Total: ₹${preview.total}`));
    card.appendChild(tot);

    for (const w of preview.warnings || []) {
      card.appendChild(el("span", { class: "warn-pill" }, w));
    }
    $("messages").appendChild(card);
    $("messages").scrollTop = $("messages").scrollHeight;
  }

  function renderCart(cart) {
    const box = $("cartContainer");
    clearNode(box);
    if (!cart || !cart.items || cart.items.length === 0) {
      box.appendChild(el("p", { class: "muted" }, "Your cart is empty."));
      return;
    }
    box.appendChild(el("div", { class: "muted" }, `${cart.restaurant_name || cart.restaurant_id} · ETA ~${cart.eta_minutes || "-"} min`));
    for (const it of cart.items) {
      const row = el("div", { class: "cart-row" });
      const top = el("div", { class: "row-between" });
      top.appendChild(el("strong", {}, `${it.quantity} × ${it.name}`));
      top.appendChild(el("span", {}, `₹${it.line_total}`));
      row.appendChild(top);
      row.appendChild(el("span", { class: "muted" }, `${it.dish_id} · ₹${it.unit_price} each · ${it.veg_type}`));
      box.appendChild(row);
    }
    const foot = el("div", { class: "row-between" });
    foot.appendChild(el("strong", {}, "Total"));
    foot.appendChild(el("strong", {}, `₹${cart.total}`));
    box.appendChild(foot);
  }

  function renderOrders(orders) {
    const box = $("ordersContainer");
    clearNode(box);
    if (!orders || orders.length === 0) {
      box.appendChild(el("p", { class: "muted" }, "No orders yet."));
      return;
    }
    for (const o of orders) {
      const card = el("div", { class: "order-card" });
      const head = el("div", { class: "row-between" });
      head.appendChild(el("strong", {}, o.order_id));
      head.appendChild(el("span", { class: `order-status ${o.status}` }, o.status));
      card.appendChild(head);
      card.appendChild(el("div", { class: "muted" }, `${o.restaurant_name} · ₹${o.total} · ETA ~${o.eta_minutes} min`));
      if (o.can_cancel) {
        const btn = el("button", { class: "btn btn-danger btn-sm", type: "button" }, "Cancel order");
        btn.addEventListener("click", async () => {
          try {
            await api(`/api/orders/${encodeURIComponent(o.order_id)}/cancel`, { method: "POST" });
            await refreshOrders();
          } catch (err) {
            appendMessage("error", err.message);
          }
        });
        card.appendChild(btn);
      }
      box.appendChild(card);
    }
  }

  async function refreshCart() {
    try {
      renderCart(await api("/api/cart"));
    } catch (_e) {}
  }

  async function refreshOrders() {
    try {
      renderOrders(await api("/api/orders"));
    } catch (_e) {}
  }

  async function loadHistory() {
    clearNode($("messages"));
    if (!convId) {
      appendMessage("assistant", "Hi! I'm Twiggy Genie. Tell me what you're craving, plus any spice, budget, or allergy rules.");
      return;
    }
    try {
      const data = await api(`/api/chat/history?conversation_id=${encodeURIComponent(convId)}`);
      if (!data.messages || data.messages.length === 0) {
        appendMessage("assistant", "Hi! I'm Twiggy Genie. Tell me what you're craving, plus any spice, budget, or allergy rules.");
        return;
      }
      for (const m of data.messages) {
        appendMessage(m.role, m.content);
      }
    } catch (_e) {
      appendMessage("assistant", "Hi! I'm Twiggy Genie. Tell me what you're craving.");
    }
  }

  async function enterApp() {
    $("authView").classList.add("hidden");
    $("appView").classList.remove("hidden");
    $("userBar").classList.remove("hidden");
    renderUserPill();
    await Promise.all([loadHistory(), refreshCart(), refreshOrders()]);
    if (ordersTimer) clearInterval(ordersTimer);
    ordersTimer = setInterval(refreshOrders, 6000);
  }

  function logout() {
    token = "";
    profile = null;
    localStorage.removeItem(TOKEN_KEY);
    if (ordersTimer) { clearInterval(ordersTimer); ordersTimer = null; }
    $("appView").classList.add("hidden");
    $("userBar").classList.add("hidden");
    $("authView").classList.remove("hidden");
  }

  async function sendChatMessage(text) {
    const trimmed = text.trim();
    if (!trimmed) return;
    appendMessage("user", trimmed);
    $("chatInput").value = "";
    $("sendBtn").disabled = true;
    setStatus("Thinking...");

    const traceWrap = el("div", { class: "trace-wrap" });
    $("messages").appendChild(traceWrap);

    try {
      const res = await fetch("/api/chat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Authorization": `Bearer ${token}`,
        },
        body: JSON.stringify({ message: trimmed, conversation_id: convId || null }),
      });
      if (res.status === 401) { logout(); return; }
      if (!res.ok || !res.body) throw new Error(`Chat request failed (${res.status})`);

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const parts = buf.split("\n\n");
        buf = parts.pop() || "";

        for (const chunk of parts) {
          let eventName = "message";
          let dataLine = "";
          for (const line of chunk.split("\n")) {
            if (line.startsWith("event:")) eventName = line.slice(6).trim();
            else if (line.startsWith("data:")) dataLine += line.slice(5).trim();
          }
          if (!dataLine) continue;
          const payload = JSON.parse(dataLine);

          if (eventName === "meta" && payload.conversation_id) {
            convId = payload.conversation_id;
            localStorage.setItem(CONV_KEY, convId);
          } else if (eventName === "tool_call") {
            setStatus(`Calling ${payload.name}...`);
          } else if (eventName === "tool_result") {
            appendTraceItem(traceWrap, payload.name, payload.is_error, payload.result);
          } else if (eventName === "preview") {
            appendPreviewCard(payload);
          } else if (eventName === "assistant") {
            appendMessage("assistant", payload.text);
          } else if (eventName === "cart") {
            renderCart(payload);
          } else if (eventName === "error") {
            appendMessage("error", payload.message || "Error");
          } else if (eventName === "done") {
            setStatus(`Done · ${payload.tool_calls || 0} tools · ${payload.latency_ms || 0} ms`);
            if (payload.order_placed) refreshOrders();
          }
        }
      }
      if (!traceWrap.firstChild) traceWrap.remove();
    } catch (err) {
      appendMessage("error", err.message);
      setStatus("Error");
    } finally {
      $("sendBtn").disabled = false;
      $("chatInput").focus();
    }
  }

  // Event wiring
  $("tabLogin").addEventListener("click", () => {
    $("tabLogin").classList.add("active");
    $("tabSignup").classList.remove("active");
    $("loginForm").classList.remove("hidden");
    $("signupForm").classList.add("hidden");
  });

  $("tabSignup").addEventListener("click", () => {
    $("tabSignup").classList.add("active");
    $("tabLogin").classList.remove("active");
    $("signupForm").classList.remove("hidden");
    $("loginForm").classList.add("hidden");
  });

  $("fillDemoBtn").addEventListener("click", () => {
    $("loginEmail").value = "demo-veg@twiggy.local";
    $("loginPassword").value = "twiggy-demo-password";
  });

  $("loginForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("loginError").textContent = "";
    try {
      const data = await api("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ email: $("loginEmail").value, password: $("loginPassword").value }),
      });
      token = data.token;
      profile = data.user;
      localStorage.setItem(TOKEN_KEY, token);
      await enterApp();
    } catch (err) {
      $("loginError").textContent = err.message;
    }
  });

  $("signupForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("signupError").textContent = "";
    const allergens = $("suAllergens").value.split(",").map((s) => s.trim()).filter(Boolean);
    try {
      const data = await api("/api/auth/signup", {
        method: "POST",
        body: JSON.stringify({
          name: $("suName").value,
          email: $("suEmail").value,
          password: $("suPassword").value,
          city: $("suCity").value,
          diet: $("suDiet").value,
          address: $("suAddress").value,
          allergens,
          default_budget: Number($("suBudget").value),
        }),
      });
      token = data.token;
      profile = data.user;
      localStorage.setItem(TOKEN_KEY, token);
      await enterApp();
    } catch (err) {
      $("signupError").textContent = err.message;
    }
  });

  $("chatForm").addEventListener("submit", (e) => {
    e.preventDefault();
    sendChatMessage($("chatInput").value);
  });

  document.querySelectorAll(".chip").forEach((btn) => {
    btn.addEventListener("click", () => sendChatMessage(btn.getAttribute("data-prompt") || ""));
  });

  $("clearCartBtn").addEventListener("click", async () => {
    try { renderCart(await api("/api/cart", { method: "DELETE" })); } catch (_e) {}
  });
  $("refreshOrdersBtn").addEventListener("click", refreshOrders);
  $("logoutBtn").addEventListener("click", logout);

  $("newChatBtn").addEventListener("click", async () => {
    if (convId) {
      try { await api(`/api/chat/reset?conversation_id=${encodeURIComponent(convId)}`, { method: "POST" }); } catch (_e) {}
    }
    convId = "";
    localStorage.removeItem(CONV_KEY);
    await loadHistory();
    setStatus("Ready");
  });

  $("profileBtn").addEventListener("click", () => {
    if (!profile) return;
    $("pfName").value = profile.name;
    $("pfAddress").value = profile.address;
    $("pfCity").value = profile.city;
    $("pfDiet").value = profile.diet;
    $("pfAllergens").value = (profile.allergens || []).join(", ");
    $("pfBudget").value = String(profile.default_budget);
    $("profileError").textContent = "";
    $("profileDialog").showModal();
  });

  $("closeProfileBtn").addEventListener("click", () => $("profileDialog").close());

  $("profileForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("profileError").textContent = "";
    const allergens = $("pfAllergens").value.split(",").map((s) => s.trim()).filter(Boolean);
    try {
      profile = await api("/api/profile", {
        method: "PUT",
        body: JSON.stringify({
          name: $("pfName").value,
          address: $("pfAddress").value,
          city: $("pfCity").value,
          diet: $("pfDiet").value,
          allergens,
          default_budget: Number($("pfBudget").value),
        }),
      });
      renderUserPill();
      $("profileDialog").close();
      await refreshCart();
    } catch (err) {
      $("profileError").textContent = err.message;
    }
  });

  // Boot
  (async () => {
    if (!token) return;
    try {
      profile = await api("/api/profile");
      await enterApp();
    } catch (_e) {
      logout();
    }
  })();
})();
