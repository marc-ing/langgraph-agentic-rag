const DEMO_API = "/api/v1/demo";

const demoState = {
  sessionId: null,
  users: [],
  knowledgeBases: [],
  streaming: false,
};

const $ = (selector) => document.querySelector(selector);

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function showToast(message, error = false) {
  const toast = $("#demo-toast");
  toast.textContent = message;
  toast.className = `demo-toast show${error ? " error" : ""}`;
  clearTimeout(showToast.timer);
  showToast.timer = setTimeout(() => { toast.className = "demo-toast"; }, 3500);
}

async function demoApi(path, options = {}) {
  const response = await fetch(`${DEMO_API}${path}`, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.error?.message || `请求失败 (${response.status})`);
  return payload.data;
}

function optionHtml(items, label) {
  return items.map((item) => `<option value="${escapeHtml(item.id)}">${escapeHtml(label(item))}</option>`).join("");
}

async function loadSelectors() {
  try {
    const [users, knowledgeBases] = await Promise.all([
      demoApi("/users"),
      demoApi("/knowledge-bases"),
    ]);
    demoState.users = users.items;
    demoState.knowledgeBases = knowledgeBases.items;
    $("#demo-user-select").innerHTML = users.items.length
      ? optionHtml(users.items, (item) => item.display_name)
      : '<option value="">暂无可用用户</option>';
    $("#demo-kb-select").innerHTML = knowledgeBases.items.length
      ? optionHtml(knowledgeBases.items, (item) => item.name)
      : '<option value="">暂无知识库</option>';
    $("#demo-start-button").disabled = !users.items.length || !knowledgeBases.items.length;
  } catch (error) {
    showToast(error.message, true);
  }
}

async function closeCurrentSession() {
  const sessionId = demoState.sessionId;
  demoState.sessionId = null;
  if (!sessionId) return;
  try { await demoApi(`/sessions/${sessionId}`, { method: "DELETE" }); } catch (_) { /* expired */ }
}

async function startSession() {
  if (demoState.streaming) return;
  await closeCurrentSession();
  const userId = $("#demo-user-select").value;
  const knowledgeBaseId = $("#demo-kb-select").value;
  if (!userId || !knowledgeBaseId) return;
  const button = $("#demo-start-button");
  button.disabled = true;
  button.textContent = "正在计算权限…";
  try {
    const session = await demoApi("/sessions", {
      method: "POST",
      body: JSON.stringify({ user_id: userId, knowledge_base_id: knowledgeBaseId }),
    });
    demoState.sessionId = session.session_id;
    $("#demo-permission-version").textContent = `v${session.permission_version}`;
    $("#demo-session-state").className = "session-state active";
    $("#demo-session-state").innerHTML = `<i></i>${escapeHtml(session.user.display_name)} · ${escapeHtml(session.knowledge_base.name)}`;
    $("#demo-question-input").disabled = false;
    $("#demo-send-button").disabled = false;
    $("#demo-question-input").placeholder = `以“${session.user.display_name}”身份提问……`;
    await loadVisibleFolders();
    $("#demo-question-input").focus();
    showToast("身份权限已加载");
  } catch (error) {
    showToast(error.message, true);
  } finally {
    button.disabled = false;
    button.textContent = "重新进入知识库";
  }
}

async function loadVisibleFolders() {
  if (!demoState.sessionId) return;
  const scope = await demoApi(`/sessions/${demoState.sessionId}/folders`);
  $("#demo-permission-version").textContent = `v${scope.permission_version}`;
  $("#demo-scope-list").innerHTML = scope.items.length
    ? scope.items.map((item) => `<span>${escapeHtml(item.name)}</span>`).join("")
    : "<p>当前身份没有可读取目录</p>";
}

function parseSseBlock(block) {
  let eventName = "message";
  const dataLines = [];
  block.split("\n").forEach((line) => {
    if (line.startsWith("event:")) eventName = line.slice(6).trim();
    if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
  });
  if (!dataLines.length) return null;
  return { eventName, data: JSON.parse(dataLines.join("\n")) };
}

function handleAnswerEvent(eventName, data) {
  if (eventName === "meta") {
    $("#demo-permission-version").textContent = `v${data.permission_version}`;
    $("#demo-answer-meta").textContent = [data.retrieval_mode, data.llm_model].filter(Boolean).join(" · ");
  } else if (eventName === "route") {
    $("#demo-route").innerHTML = data.visible_scopes.map((scope) => `<span>路由：${escapeHtml(scope.name)}</span>`).join("");
  } else if (eventName === "token") {
    $("#demo-answer-text").textContent += data.text;
  } else if (eventName === "citation") {
    const link = document.createElement("a");
    const line = Number(data.location?.line_start);
    const fragment = Number.isInteger(line) && line > 0 ? `#L${line}` : "";
    link.href = `${DEMO_API}/sessions/${demoState.sessionId}/citations/${data.citation_id}/view${fragment}`;
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = data.label;
    $("#demo-citations").append(link);
  } else if (eventName === "done") {
    $("#demo-answer-meta").textContent += ` · ${data.latency_ms} ms · ${data.finish_reason}`;
  } else if (eventName === "error") {
    $("#demo-answer-text").textContent = data.message;
    showToast(data.message, true);
  }
}

async function sendQuestion(event) {
  event.preventDefault();
  if (!demoState.sessionId || demoState.streaming) return;
  const question = $("#demo-question-input").value.trim();
  if (!question) return;
  demoState.streaming = true;
  $("#demo-send-button").disabled = true;
  $("#demo-question-input").disabled = true;
  $("#demo-welcome").hidden = true;
  $("#demo-conversation").hidden = false;
  $("#demo-user-label").textContent = $("#demo-user-select").selectedOptions[0]?.textContent || "当前用户";
  $("#demo-question-text").textContent = question;
  $("#demo-answer-text").textContent = "";
  $("#demo-answer-text").className = "answer-text loading";
  $("#demo-route").innerHTML = "";
  $("#demo-citations").innerHTML = "";
  $("#demo-answer-meta").textContent = "正在执行权限路由与检索…";
  try {
    const response = await fetch(`${DEMO_API}/sessions/${demoState.sessionId}/messages`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
      body: JSON.stringify({ question }),
    });
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(payload.error?.message || `问答失败 (${response.status})`);
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
      let boundary;
      while ((boundary = buffer.indexOf("\n\n")) >= 0) {
        const parsed = parseSseBlock(buffer.slice(0, boundary));
        buffer = buffer.slice(boundary + 2);
        if (parsed) handleAnswerEvent(parsed.eventName, parsed.data);
      }
      if (done) break;
    }
  } catch (error) {
    $("#demo-answer-text").textContent = error.message;
    showToast(error.message, true);
  } finally {
    $("#demo-answer-text").className = "answer-text";
    demoState.streaming = false;
    $("#demo-send-button").disabled = false;
    $("#demo-question-input").disabled = false;
    $("#demo-question-input").value = "";
    $("#demo-question-input").focus();
  }
}

$("#demo-start-button").addEventListener("click", startSession);
$("#demo-question-form").addEventListener("submit", sendQuestion);
$("#demo-question-input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    event.currentTarget.form.requestSubmit();
  }
});
window.addEventListener("pagehide", () => {
  if (demoState.sessionId) fetch(`${DEMO_API}/sessions/${demoState.sessionId}`, { method: "DELETE", keepalive: true });
});

loadSelectors();
