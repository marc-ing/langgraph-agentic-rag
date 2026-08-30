const API = "/api/v1";

const state = {
  csrfToken: null,
  admin: null,
  knowledgeBases: [],
  selectedKnowledgeBaseId: null,
  folders: [],
  documents: [],
  users: [],
  groups: [],
  grants: [],
  preview: null,
  selectedFolderId: null,
  contextFolderId: null,
  folderDialogMode: null,
  dragFolderId: null,
  versionDocumentId: null,
  documentDialogMode: null,
  documentDialogId: null,
  jobs: [],
  providerSettings: null,
};

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];
let pendingConfirmation = null;

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function showToast(message, error = false) {
  const toast = $("#toast");
  toast.textContent = message;
  toast.className = `toast show${error ? " error" : ""}`;
  clearTimeout(showToast.timer);
  showToast.timer = setTimeout(() => { toast.className = "toast"; }, 3200);
}

function closeConfirmDialog(confirmed = false) {
  const dialog = $("#confirm-dialog");
  dialog.hidden = true;
  if (!pendingConfirmation) return;
  const { resolve, previousFocus } = pendingConfirmation;
  pendingConfirmation = null;
  if (previousFocus?.isConnected) previousFocus.focus();
  resolve(confirmed);
}

function confirmAction({
  title,
  message,
  confirmLabel = "确认",
  tone = "danger",
  eyebrow = tone === "danger" ? "DANGEROUS OPERATION" : "OPERATION CONFIRMATION",
}) {
  if (pendingConfirmation) closeConfirmDialog(false);
  const dialog = $("#confirm-dialog");
  const card = dialog.querySelector(".confirm-modal");
  const confirmButton = $("#confirm-dialog-confirm");
  card.dataset.tone = tone;
  $("#confirm-dialog-eyebrow").textContent = eyebrow;
  $("#confirm-dialog-title").textContent = title;
  $("#confirm-dialog-message").textContent = message;
  confirmButton.textContent = confirmLabel;
  confirmButton.className = `button ${tone === "danger" ? "danger" : "warning"}`;
  dialog.hidden = false;
  return new Promise((resolve) => {
    pendingConfirmation = { resolve, previousFocus: document.activeElement };
    setTimeout(() => confirmButton.focus(), 0);
  });
}

async function api(path, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = { ...(options.headers || {}) };
  if (options.body && !(options.body instanceof FormData) && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
  if (!["GET", "HEAD"].includes(method) && state.csrfToken) headers["X-CSRF-Token"] = state.csrfToken;
  const response = await fetch(`${API}${path}`, { ...options, method, headers, credentials: "same-origin" });
  if (response.status === 204) return null;
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401 && path !== "/auth/login") showLogin();
    throw new Error(payload.error?.message || payload.detail?.[0]?.msg || `请求失败 (${response.status})`);
  }
  return payload.data;
}

function showLogin() {
  state.csrfToken = null;
  $("#app-view").hidden = true;
  $("#login-view").hidden = false;
}

function showApp(session) {
  state.admin = session.username;
  state.csrfToken = session.csrf_token;
  $("#admin-name").textContent = session.username;
  $("#admin-avatar").textContent = session.username.slice(0, 1).toUpperCase();
  $("#login-view").hidden = true;
  $("#app-view").hidden = false;
}

function selectedKnowledgeBase() {
  return state.knowledgeBases.find((item) => item.id === state.selectedKnowledgeBaseId);
}

function currentFolderMap() {
  return new Map(state.folders.map((folder) => [folder.id, folder]));
}

function orderedFolders() {
  const children = new Map();
  state.folders.forEach((folder) => {
    const key = folder.parent_id || "ROOT";
    if (!children.has(key)) children.set(key, []);
    children.get(key).push(folder);
  });
  children.forEach((items) => items.sort((a, b) => a.name.localeCompare(b.name, "zh-CN")));
  const result = [];
  const visit = (folder, depth) => {
    result.push({ ...folder, visualDepth: depth });
    (children.get(folder.id) || []).forEach((child) => visit(child, depth + 1));
  };
  (children.get("ROOT") || []).forEach((folder) => visit(folder, 0));
  return result;
}

function optionList(items, label, selectedValue = "") {
  return items.map((item) => `<option value="${item.id}" ${item.id === selectedValue ? "selected" : ""}>${escapeHtml(label(item))}</option>`).join("");
}

function renderKnowledgeBases() {
  const options = state.knowledgeBases.length
    ? optionList(state.knowledgeBases, (item) => item.name, state.selectedKnowledgeBaseId)
    : '<option value="">暂无知识库</option>';
  $("#knowledge-base-select").innerHTML = options;
  $("#preview-kb-select").innerHTML = options;
  $("#evaluation-kb-select").innerHTML = options;
  $("#metric-kbs").textContent = state.knowledgeBases.length;
  $("#delete-knowledge-base-button").disabled = !state.selectedKnowledgeBaseId;
}

function renderFolders() {
  const ordered = orderedFolders();
  const tree = $("#folder-tree");
  if (!ordered.length) {
    tree.className = "folder-tree empty-state";
    tree.textContent = "请先创建知识库";
  } else {
    tree.className = "folder-tree";
    tree.innerHTML = ordered.map((folder) => `
      <div class="tree-row ${state.selectedFolderId === folder.id ? "selected" : ""}" style="--depth:${folder.visualDepth}" data-folder-id="${folder.id}" draggable="${folder.is_root ? "false" : "true"}">
        <span class="folder-icon">${folder.is_root ? "◆" : "◇"}</span>
        <span class="tree-name">${escapeHtml(folder.name)}</span>
        <span class="tree-meta">${folder.is_root ? "ROOT" : `L${folder.depth}`}</span>
        <span class="tree-actions">
          <button class="tree-action" type="button" data-add-child="${folder.id}" title="在 ${escapeHtml(folder.name)} 下新建目录" aria-label="在 ${escapeHtml(folder.name)} 下新建目录">+</button>
          <button class="tree-action" type="button" data-folder-menu="${folder.id}" title="更多目录操作" aria-label="${escapeHtml(folder.name)} 更多操作">⋯</button>
        </span>
      </div>`).join("");
  }
  const movable = ordered.filter((folder) => !folder.is_root);
  $("#grant-form [name=folder_id]").innerHTML = optionList(movable, (folder) => folder.name);
  $$("#grant-form button").forEach((button) => {
    button.disabled = !state.selectedKnowledgeBaseId || !ordered.length;
  });
}

function formatBytes(value) {
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KiB`;
  return `${(value / (1024 * 1024)).toFixed(1)} MiB`;
}

function ingestionLabel(status) {
  return {
    PENDING: "等待解析",
    PROCESSING: "处理中",
    READY: "解析完成",
    FAILED: "处理失败",
    DELETED: "已删除",
  }[status] || status;
}

function indexingLabel(status) {
  return {
    PENDING: "等待向量化",
    PROCESSING: "向量化中",
    READY: "可检索",
    FAILED: "索引失败",
    DELETED: "已删除",
  }[status] || status;
}

function documentIngestionState(document) {
  const pendingOcrCount = Number(document.pending_ocr_count || 0);
  const completedOcrCount = Number(document.completed_ocr_count || 0);
  if (document.ingestion_status === "READY" && pendingOcrCount > 0) {
    return {
      className: "pending",
      label: `等待 OCR（${pendingOcrCount}）`,
    };
  }
  if (document.ingestion_status === "READY" && completedOcrCount > 0) {
    const suffix = document.indexing_status ? ` · ${indexingLabel(document.indexing_status)}` : "";
    return { className: (document.indexing_status || "READY").toLowerCase(), label: `OCR 完成（${completedOcrCount}）${suffix}` };
  }
  if (document.ingestion_status === "READY" && document.indexing_status) {
    return {
      className: document.indexing_status.toLowerCase(),
      label: indexingLabel(document.indexing_status),
    };
  }
  return {
    className: document.ingestion_status.toLowerCase(),
    label: ingestionLabel(document.ingestion_status),
  };
}

function renderDocuments() {
  const folder = folderById(state.selectedFolderId);
  const uploadForm = $("#document-upload-form");
  const uploadInput = uploadForm.elements.file;
  const uploadButton = uploadForm.querySelector('button[type="submit"]');
  const canUpload = Boolean(folder && !folder.is_root);
  uploadInput.disabled = !canUpload;
  uploadButton.disabled = !canUpload;
  $("#document-folder-name").textContent = folder ? folder.name : "请选择目录";
  $("#document-upload-hint").textContent = !folder
    ? "选择非根目录后上传。文档自动继承该目录权限。"
    : folder.is_root
      ? "根目录不允许上传文档，请先创建或选择子目录。"
      : `上传到“${folder.name}”，文档自动继承该目录权限。`;

  const list = $("#document-list");
  if (!folder || folder.is_root) {
    list.className = "document-list empty-state";
    list.textContent = folder?.is_root ? "根目录仅作为共享容器" : "请选择一个非根目录";
    return;
  }
  const documents = state.documents.filter((item) => item.folder_id === folder.id);
  if (!documents.length) {
    list.className = "document-list empty-state";
    list.textContent = "该目录还没有文档";
    return;
  }
  list.className = "document-list";
  list.innerHTML = documents.map((document) => {
    const ingestion = documentIngestionState(document);
    return `
    <div class="document-row">
      <span class="document-type">${escapeHtml((document.file_extension || "FILE").toUpperCase())}</span>
      <span class="document-info">
        <strong>${escapeHtml(document.name)}</strong>
        <small>v${document.current_version_number} · ${formatBytes(document.size_bytes)} · SHA ${escapeHtml(document.sha256.slice(0, 8))}…${document.chunk_schema_version ? ` · ${Number(document.chunk_count || 0)} Chunks` : ""}${document.indexed_point_count ? ` · ${Number(document.indexed_point_count)} Vectors` : ""}</small>
      </span>
      <span class="document-status ${ingestion.className}">${escapeHtml(ingestion.label)}</span>
      ${document.chunk_schema_version ? `<button class="tiny-action chunk-action" type="button" data-preview-chunks="${document.id}">预览 Chunk</button>` : ""}
      <button class="tiny-action" type="button" data-document-versions="${document.id}">版本</button>
      <button class="tiny-action" type="button" data-rename-document="${document.id}">重命名</button>
      <button class="tiny-action" type="button" data-move-document="${document.id}">移动</button>
      <button class="tiny-action" type="button" data-upload-version="${document.id}">新版本</button>
      <button class="tiny-action delete" type="button" data-delete-document="${document.id}">删除</button>
    </div>`;
  }).join("");
}

function renderJobs() {
  const list = $("#job-list");
  if (!state.jobs.length) {
    list.className = "job-list empty-state";
    list.textContent = "当前筛选条件下没有任务";
    return;
  }
  list.className = "job-list";
  list.innerHTML = state.jobs.map((job) => `
    <div class="job-row">
      <span class="document-type">${escapeHtml(job.job_type)}</span>
      <span class="document-info"><strong>${escapeHtml(job.document_id.slice(0, 8))}…</strong><small>${escapeHtml(job.id)} · 尝试 ${job.attempt_count}/${job.max_attempts}${job.last_error ? ` · ${escapeHtml(job.last_error)}` : ""}</small></span>
      <span class="document-status ${job.status.toLowerCase()}">${escapeHtml(job.status)}</span>
      ${["FAILED", "CANCELLED"].includes(job.status) ? `<button class="tiny-action" type="button" data-retry-job="${job.id}">重试</button>` : ""}
    </div>`).join("");
}

async function loadJobs() {
  const params = new URLSearchParams({ limit: "200" });
  const status = $("#job-status-filter").value;
  const jobType = $("#job-type-filter").value;
  if (status) params.set("status", status);
  if (jobType) params.set("job_type", jobType);
  if ($("#job-current-kb-only").checked && state.selectedKnowledgeBaseId) {
    params.set("knowledge_base_id", state.selectedKnowledgeBaseId);
  }
  const data = await api(`/admin/ingestion-jobs?${params}`);
  state.jobs = data.items;
  renderJobs();
}

function renderUsers() {
  $("#metric-users").textContent = state.users.filter((user) => user.status === "ACTIVE").length;
  $("#user-list").innerHTML = state.users.length ? state.users.map((user) => `
    <div class="entity-row">
      <span class="entity-avatar">${escapeHtml(user.display_name.slice(0, 1))}</span>
      <span class="entity-info"><strong>${escapeHtml(user.display_name)}</strong><small>${escapeHtml(user.username)}</small></span>
      <span class="status-pill ${user.status === "ACTIVE" ? "" : "disabled"}">${user.status === "ACTIVE" ? "活跃" : "停用"}</span>
      <button class="tiny-action" data-user-status="${user.id}" data-next-status="${user.status === "ACTIVE" ? "DISABLED" : "ACTIVE"}">${user.status === "ACTIVE" ? "停用" : "启用"}</button>
      <button class="tiny-action delete" data-delete-user="${user.id}" title="删除用户">删除</button>
    </div>`).join("") : '<div class="empty-state">还没有 Demo 用户</div>';
  const activeUsers = state.users.filter((user) => user.status === "ACTIVE");
  const userOptions = optionList(activeUsers, (user) => `${user.display_name} (${user.username})`);
  $("#membership-form [name=user_id]").innerHTML = userOptions;
  $("#preview-user-select").innerHTML = userOptions || '<option value="">暂无活跃用户</option>';
  $("#evaluation-user-select").innerHTML = userOptions || '<option value="">暂无活跃用户</option>';
  renderGrantPrincipalOptions();
}

function renderGroups() {
  $("#group-list").innerHTML = state.groups.length ? state.groups.map((group) => `
    <div class="entity-row">
      <span class="entity-avatar group">G</span>
      <span class="entity-info"><strong>${escapeHtml(group.name)}</strong><small>${group.member_ids.length} 位成员 · ${escapeHtml(group.description || "无说明")}</small></span>
      <span class="status-pill ${group.status === "ACTIVE" ? "" : "disabled"}">${group.status === "ACTIVE" ? "活跃" : "停用"}</span>
      <button class="tiny-action" data-group-status="${group.id}" data-next-status="${group.status === "ACTIVE" ? "DISABLED" : "ACTIVE"}">${group.status === "ACTIVE" ? "停用" : "启用"}</button>
      <button class="tiny-action delete" data-delete-group="${group.id}" title="删除用户组">删除</button>
    </div>`).join("") : '<div class="empty-state">还没有用户组</div>';
  const activeGroups = state.groups.filter((group) => group.status === "ACTIVE");
  $("#membership-form [name=group_id]").innerHTML = optionList(activeGroups, (group) => group.name);
  renderGrantPrincipalOptions();
}

function renderGrantPrincipalOptions() {
  const form = $("#grant-form");
  const type = form?.elements.principal_type.value || "USER";
  const items = type === "USER"
    ? state.users.filter((item) => item.status === "ACTIVE")
    : state.groups.filter((item) => item.status === "ACTIVE");
  if (form) form.elements.principal_id.innerHTML = optionList(items, (item) => type === "USER" ? item.display_name : item.name);
}

function principalName(type, id) {
  if (type === "USER") {
    const user = state.users.find((item) => item.id === id);
    return user ? `${user.display_name} (${user.username})` : id;
  }
  return state.groups.find((item) => item.id === id)?.name || id;
}

function renderGrants() {
  const folders = currentFolderMap();
  $("#metric-grants").textContent = state.grants.length;
  $("#grant-list").innerHTML = state.grants.length ? state.grants.map((grant) => `
    <div class="grant-row">
      <span class="grant-type">${grant.principal_type}</span>
      <span class="grant-path"><strong>${escapeHtml(principalName(grant.principal_type, grant.principal_id))}</strong><small>可读 → ${escapeHtml(folders.get(grant.folder_id)?.name || grant.folder_id)}</small></span>
      <button class="tiny-action" data-revoke="${grant.principal_type}|${grant.principal_id}|${grant.folder_id}">撤权</button>
    </div>`).join("") : '<div class="empty-state">当前知识库尚未授权</div>';
  const kb = selectedKnowledgeBase();
  $("#metric-version").textContent = kb ? `v${kb.permission_version}` : "—";
}

function renderAll() {
  renderKnowledgeBases();
  renderFolders();
  renderUsers();
  renderGroups();
  renderGrants();
  renderDocuments();
}

async function loadKnowledgeBaseDetails() {
  if (!state.selectedKnowledgeBaseId) {
    state.folders = [];
    state.documents = [];
    state.grants = [];
    state.selectedFolderId = null;
    renderAll();
    return;
  }
  [state.folders, state.grants, state.documents] = await Promise.all([
    api(`/admin/knowledge-bases/${state.selectedKnowledgeBaseId}/folders`),
    api(`/admin/knowledge-bases/${state.selectedKnowledgeBaseId}/grants`),
    api(`/admin/knowledge-bases/${state.selectedKnowledgeBaseId}/documents`),
  ]);
  if (!state.folders.some((folder) => folder.id === state.selectedFolderId)) {
    state.selectedFolderId = state.folders.find((folder) => !folder.is_root)?.id
      || state.folders[0]?.id
      || null;
  }
  renderAll();
}

async function loadAll() {
  const previousKb = state.selectedKnowledgeBaseId;
  [state.knowledgeBases, state.users, state.groups] = await Promise.all([
    api("/admin/knowledge-bases"), api("/admin/users"), api("/admin/groups"),
  ]);
  state.selectedKnowledgeBaseId = state.knowledgeBases.some((item) => item.id === previousKb)
    ? previousKb : state.knowledgeBases[0]?.id || null;
  if (state.preview && (
    !state.knowledgeBases.some((item) => item.id === state.preview.knowledge_base_id)
    || !state.users.some((item) => item.id === state.preview.user_id)
  )) {
    state.preview = null;
  }
  await loadKnowledgeBaseDetails();
}

async function runAction(action, successMessage) {
  try {
    await action();
    await loadAll();
    showToast(successMessage);
  } catch (error) {
    showToast(error.message, true);
  }
}

function formJson(form) {
  return Object.fromEntries(new FormData(form).entries());
}

function folderById(folderId) {
  return state.folders.find((folder) => folder.id === folderId);
}

function isFolderDescendant(candidateId, ancestorId) {
  const folders = currentFolderMap();
  let current = folders.get(candidateId);
  while (current?.parent_id) {
    if (current.parent_id === ancestorId) return true;
    current = folders.get(current.parent_id);
  }
  return false;
}

function closeFolderContextMenu() {
  $("#folder-context-menu").hidden = true;
  state.contextFolderId = null;
}

function openFolderContextMenu(folderId, x, y) {
  const folder = folderById(folderId);
  if (!folder) return;
  state.contextFolderId = folderId;
  state.selectedFolderId = folderId;
  renderFolders();
  renderDocuments();
  const menu = $("#folder-context-menu");
  menu.querySelector('[data-folder-context-action="move"]').hidden = folder.is_root;
  menu.querySelector('[data-folder-context-action="upload"]').hidden = folder.is_root;
  menu.querySelector('[data-folder-context-action="rename"]').hidden = folder.is_root;
  menu.querySelector('[data-folder-context-action="delete"]').hidden = folder.is_root;
  menu.hidden = false;
  const menuWidth = 190;
  const menuHeight = folder.is_root ? 90 : 230;
  menu.style.left = `${Math.min(x, window.innerWidth - menuWidth - 10)}px`;
  menu.style.top = `${Math.min(y, window.innerHeight - menuHeight - 10)}px`;
}

function closeFolderDialog() {
  $("#folder-dialog").hidden = true;
  state.folderDialogMode = null;
}

function closeChunkDialog() {
  $("#chunk-dialog").hidden = true;
}

async function openChunkDialog(documentId) {
  const document = state.documents.find((item) => item.id === documentId);
  if (!document) return;
  $("#chunk-dialog-title").textContent = `${document.name} · Chunk 预览`;
  $("#chunk-dialog-meta").textContent = "正在读取并校验 MinIO Chunk 产物……";
  $("#chunk-dialog-list").innerHTML = '<div class="empty-state">加载中</div>';
  $("#chunk-dialog").hidden = false;
  try {
    const artifact = await api(`/admin/knowledge-bases/${state.selectedKnowledgeBaseId}/documents/${documentId}/chunks?limit=50`);
    $("#chunk-dialog-meta").textContent = `共 ${artifact.chunk_count} 个 Chunk · ${artifact.chunking_revision} · folder_scope_id ${artifact.folder_scope_id}${artifact.truncated ? " · 当前仅展示前 50 个" : ""}`;
    $("#chunk-dialog-list").innerHTML = artifact.chunks.length ? artifact.chunks.map((chunk) => {
      const sources = chunk.source_refs.map((source) => {
        const page = source.source.page_number ? `P${source.source.page_number}` : null;
        const lines = source.source.line_start ? `L${source.source.line_start}${source.source.line_end && source.source.line_end !== source.source.line_start ? `-${source.source.line_end}` : ""}` : null;
        return [source.block_id, source.block_type, page, lines].filter(Boolean).join(" · ");
      }).join(" / ");
      return `<article class="chunk-preview-item"><header><strong>#${chunk.ordinal + 1}</strong><span>${chunk.char_count} 字符</span><code>${escapeHtml(chunk.chunk_id.slice(0, 8))}…</code></header><p>${escapeHtml(chunk.text)}</p><footer><span>${escapeHtml(chunk.heading_path.join(" / ") || "无标题层级")}</span><small>${escapeHtml(sources)}</small></footer></article>`;
    }).join("") : '<div class="empty-state">该文档当前没有可用文本 Chunk（可能仍在等待 OCR）</div>';
  } catch (error) {
    $("#chunk-dialog-meta").textContent = error.message;
    $("#chunk-dialog-list").innerHTML = '<div class="empty-state">Chunk 产物读取失败</div>';
  }
}

function openFolderDialog(mode, folderId) {
  const folder = folderById(folderId);
  if (!folder || (["move", "rename"].includes(mode) && folder.is_root)) return;
  closeFolderContextMenu();
  state.folderDialogMode = mode;
  state.selectedFolderId = folderId;
  const dialog = $("#folder-dialog");
  const form = $("#folder-dialog-form");
  form.reset();
  form.elements.folder_id.value = folderId;
  const usesName = ["create", "rename"].includes(mode);
  $("#folder-dialog-title").textContent = mode === "create"
    ? `在“${folder.name}”下新建目录`
    : mode === "rename" ? `重命名“${folder.name}”` : `移动“${folder.name}”`;
  $("#folder-name-field").hidden = !usesName;
  form.elements.name.required = usesName;
  if (mode === "rename") form.elements.name.value = folder.name;
  $("#folder-target-field").hidden = mode !== "move";
  form.elements.target_parent_id.required = mode === "move";
  $("#folder-dialog-description").textContent = mode === "create"
    ? `新目录会继承“${folder.name}”的用户和用户组权限。`
    : mode === "rename" ? "目录名称会同步用于知识源路由，既有 ACL 不变。" : "移动后将立即按新的父目录重算继承权限。";
  if (mode === "move") {
    const targets = orderedFolders().filter((candidate) => (
      candidate.id !== folderId && !isFolderDescendant(candidate.id, folderId)
    ));
    form.elements.target_parent_id.innerHTML = optionList(
      targets,
      (candidate) => `${"—".repeat(candidate.visualDepth)} ${candidate.name}`,
      folder.parent_id,
    );
  }
  dialog.hidden = false;
  setTimeout(() => (usesName ? form.elements.name : form.elements.target_parent_id).focus(), 0);
}

function moveFolderTo(folderId, targetParentId) {
  return api(
    `/admin/knowledge-bases/${state.selectedKnowledgeBaseId}/folders/${folderId}/move`,
    { method: "POST", body: JSON.stringify({ target_parent_id: targetParentId }) },
  );
}

function closeDocumentDialog() {
  $("#document-dialog").hidden = true;
  state.documentDialogMode = null;
  state.documentDialogId = null;
}

function openDocumentDialog(mode, documentId) {
  const document = state.documents.find((item) => item.id === documentId);
  if (!document) return;
  state.documentDialogMode = mode;
  state.documentDialogId = documentId;
  const form = $("#document-dialog-form");
  form.reset();
  form.elements.document_id.value = documentId;
  const renaming = mode === "rename";
  $("#document-dialog-title").textContent = renaming ? `重命名“${document.name}”` : `移动“${document.name}”`;
  $("#document-name-field").hidden = !renaming;
  form.elements.name.required = renaming;
  if (renaming) form.elements.name.value = document.name;
  $("#document-target-field").hidden = renaming;
  form.elements.target_folder_id.required = !renaming;
  if (!renaming) {
    const targets = orderedFolders().filter((folder) => !folder.is_root && folder.id !== document.folder_id);
    form.elements.target_folder_id.innerHTML = optionList(targets, (folder) => `${"—".repeat(folder.visualDepth)} ${folder.name}`);
  }
  $("#document-dialog-description").textContent = renaming
    ? "重命名只更新展示名称，不会重新生成向量。"
    : "移动会立即关闭旧目录下的检索入口，并在目标目录权限范围下重新解析和索引。";
  $("#document-dialog").hidden = false;
  setTimeout(() => (renaming ? form.elements.name : form.elements.target_folder_id).focus(), 0);
}

function closeVersionDialog() {
  $("#version-dialog").hidden = true;
}

async function openVersionDialog(documentId) {
  const document = state.documents.find((item) => item.id === documentId);
  if (!document) return;
  $("#version-dialog-title").textContent = `${document.name} · 版本记录`;
  $("#version-dialog-list").innerHTML = '<div class="empty-state">加载中</div>';
  $("#version-dialog").hidden = false;
  try {
    const versions = await api(`/admin/knowledge-bases/${state.selectedKnowledgeBaseId}/documents/${documentId}/versions`);
    $("#version-dialog-list").innerHTML = versions.map((version) => `
      <div class="version-row"><div><strong>v${version.version_number}${version.is_active ? " · 当前可问答" : ""}</strong><small>${escapeHtml(version.original_filename)} · ${formatBytes(version.size_bytes)} · ${escapeHtml(version.created_by)}</small></div><span class="document-status ${version.indexing_status.toLowerCase()}">${escapeHtml(indexingLabel(version.indexing_status))}</span></div>`).join("") || '<div class="empty-state">暂无版本记录</div>';
  } catch (error) {
    $("#version-dialog-list").innerHTML = `<div class="empty-state">${escapeHtml(error.message)}</div>`;
  }
}

async function calculatePreview() {
  const kbId = $("#preview-kb-select").value;
  const userId = $("#preview-user-select").value;
  if (!kbId || !userId) return showToast("请先选择知识库和用户", true);
  try {
    if (kbId !== state.selectedKnowledgeBaseId) {
      state.selectedKnowledgeBaseId = kbId;
      await loadKnowledgeBaseDetails();
    }
    state.preview = await api(`/admin/knowledge-bases/${kbId}/authorization/${userId}`);
    renderScope();
    showToast("Allowed Scope 已重新计算");
  } catch (error) { showToast(error.message, true); }
}

async function runPermissionAwareRetrieval() {
  const kbId = $("#preview-kb-select").value;
  const userId = $("#preview-user-select").value;
  const question = $("#question-input").value.trim();
  if (!kbId || !userId) return showToast("请先选择知识库和用户", true);
  if (!question) return showToast("请输入检索问题", true);
  if (!state.preview || state.preview.knowledge_base_id !== kbId || state.preview.user_id !== userId) {
    await calculatePreview();
  }
  if (!state.preview) return;

  const button = $("#simulate-button");
  const result = $("#simulation-result");
  button.disabled = true;
  button.textContent = "正在执行权限过滤与检索…";
  result.innerHTML = "<p>正在使用当前 Allowed Scope 执行 Dense + Sparse 混合检索与候选验权……</p>";
  try {
    const data = await api(`/admin/knowledge-bases/${kbId}/retrieval/${userId}`, {
      method: "POST",
      body: JSON.stringify({ query: question, limit: 8 }),
    });
    state.preview.permission_version = data.permission_version;
    state.preview.allowed_folder_ids = data.allowed_folder_ids;
    renderScope();
    const modeLabel = data.retrieval_mode === "hybrid_rrf_rerank" ? `混合检索 + ${data.rerank_model || "Rerank"}` : "Dense + Sparse RRF";
    const meta = `<div class="retrieval-meta"><span>Permission v${data.permission_version}</span><span>${escapeHtml(modeLabel)}</span><span>${data.vector_candidate_count} 个混合候选</span><span>${data.rejected_candidate_count} 个被二次验权拒绝</span>${data.permission_changed_during_query ? "<span>查询期间权限已刷新</span>" : ""}</div>`;
    if (!data.chunks.length) {
      result.innerHTML = `${meta}<div class="retrieval-empty">当前身份在授权范围内没有检索到可用 Chunk。无权限目录没有进入候选集。</div>`;
      return;
    }
    result.innerHTML = `${meta}<div class="retrieval-results">${data.chunks.map((chunk) => {
      const heading = chunk.heading_path.join(" / ") || "无标题层级";
      const scoreLabel = chunk.rerank_score == null ? `RRF ${Number(chunk.score).toFixed(4)}` : `Rerank ${Number(chunk.rerank_score).toFixed(4)} · RRF ${Number(chunk.fusion_score).toFixed(4)}`;
      return `<article class="retrieval-item"><header><strong>${escapeHtml(chunk.document_name)} · v${chunk.version_number}</strong><span>${scoreLabel}</span></header><p>${escapeHtml(chunk.text)}</p><footer><span>${escapeHtml(heading)}</span><code>${escapeHtml(chunk.chunk_id.slice(0, 8))}…</code></footer></article>`;
    }).join("")}</div>`;
  } catch (error) {
    result.innerHTML = `<div class="retrieval-error">${escapeHtml(error.message)}</div>`;
    showToast(error.message, true);
  } finally {
    button.disabled = false;
    button.textContent = "执行权限感知检索";
  }
}

async function runEvaluation() {
  const knowledgeBaseId = $("#evaluation-kb-select").value;
  const userId = $("#evaluation-user-select").value;
  if (!knowledgeBaseId || !userId) return showToast("请先选择知识库和用户", true);
  let cases;
  try {
    cases = JSON.parse($("#evaluation-cases").value);
  } catch (_) {
    return showToast("评测用例不是合法 JSON", true);
  }
  if (!Array.isArray(cases) || !cases.length) return showToast("至少需要一条评测用例", true);
  const button = $("#run-evaluation-button");
  button.disabled = true;
  button.textContent = "评测运行中…";
  $("#evaluation-result").textContent = "正在按当前用户权限执行 Agentic RAG……";
  try {
    const report = await api("/admin/evaluations/run", {
      method: "POST",
      body: JSON.stringify({ knowledge_base_id: knowledgeBaseId, user_id: userId, cases }),
    });
    $("#evaluation-result").textContent = JSON.stringify(report, null, 2);
    showToast(report.passed ? "评测通过" : `评测未通过：${report.threshold_failures.join("；")}`, !report.passed);
  } catch (error) {
    $("#evaluation-result").textContent = error.message;
    showToast(error.message, true);
  } finally {
    button.disabled = false;
    button.textContent = "运行评测";
  }
}

function setProviderField(id, value) {
  const field = $(id);
  if (field) field.value = value ?? "";
}

function renderProviderSettings(data) {
  state.providerSettings = data;
  const source = data.source === "database" ? "MySQL" : ".env 默认值";
  const updated = data.updated_at ? new Date(data.updated_at).toLocaleString("zh-CN") : "尚未保存到数据库";
  const qdrant = data.infrastructure?.qdrant_enabled
    ? `Qdrant 已启用 · ${data.infrastructure.qdrant_collection}`
    : "Qdrant 未启用，Embedding 不能启用";
  $("#provider-settings-meta").innerHTML = `<span>配置来源：<strong>${escapeHtml(source)}</strong></span><span>Configuration v${data.configuration_version}</span><span>${escapeHtml(updated)}</span><span>${escapeHtml(qdrant)}</span>`;

  ["embedding", "rerank", "llm"].forEach((name) => {
    const config = data[name];
    setProviderField(`#${name}-provider`, config.provider);
    setProviderField(`#${name}-endpoint`, config.endpoint);
    setProviderField(`#${name}-model`, config.model);
    setProviderField(`#${name}-timeout`, config.timeout_seconds);
    setProviderField(`#${name}-api-key`, "");
    $(`#${name}-clear-api-key`).checked = false;
    const status = $(`#${name}-key-status`);
    status.textContent = config.api_key_configured ? "Key 已加密保存" : "未配置 Key";
    status.classList.toggle("configured", config.api_key_configured);
    const testResult = $(`#${name}-test-result`);
    testResult.className = "provider-test-result";
    testResult.textContent = "尚未测试当前配置";
  });
  setProviderField("#embedding-dimension", data.embedding.dimension);
  setProviderField("#embedding-revision", data.embedding.revision);
  setProviderField("#rerank-max-candidates", data.rerank.max_candidates);
  setProviderField("#llm-max-output-tokens", data.llm.max_output_tokens);
  setProviderField("#llm-temperature", data.llm.temperature);
}

async function loadProviderSettings() {
  const data = await api("/admin/provider-settings");
  renderProviderSettings(data);
}

function optionalSecret(id) {
  const value = $(id).value.trim();
  return value || null;
}

function providerSettingsPayload() {
  return {
    expected_configuration_version: state.providerSettings?.configuration_version ?? 0,
    embedding: {
      provider: $("#embedding-provider").value,
      endpoint: $("#embedding-endpoint").value.trim(),
      api_key: optionalSecret("#embedding-api-key"),
      clear_api_key: $("#embedding-clear-api-key").checked,
      model: $("#embedding-model").value.trim(),
      dimension: Number($("#embedding-dimension").value),
      revision: $("#embedding-revision").value.trim(),
      timeout_seconds: Number($("#embedding-timeout").value),
    },
    rerank: {
      provider: $("#rerank-provider").value,
      endpoint: $("#rerank-endpoint").value.trim(),
      api_key: optionalSecret("#rerank-api-key"),
      clear_api_key: $("#rerank-clear-api-key").checked,
      model: $("#rerank-model").value.trim(),
      timeout_seconds: Number($("#rerank-timeout").value),
      max_candidates: Number($("#rerank-max-candidates").value),
    },
    llm: {
      provider: $("#llm-provider").value,
      endpoint: $("#llm-endpoint").value.trim(),
      api_key: optionalSecret("#llm-api-key"),
      clear_api_key: $("#llm-clear-api-key").checked,
      model: $("#llm-model").value.trim(),
      timeout_seconds: Number($("#llm-timeout").value),
      max_output_tokens: Number($("#llm-max-output-tokens").value),
      temperature: Number($("#llm-temperature").value),
    },
  };
}

function providerConnectionPayload(name) {
  const draft = providerSettingsPayload()[name];
  return {
    provider_kind: name,
    endpoint: draft.endpoint,
    api_key: draft.api_key,
    use_saved_api_key: !draft.clear_api_key,
    model: draft.model,
    timeout_seconds: Math.min(draft.timeout_seconds, 120),
    dimension: name === "embedding" ? draft.dimension : null,
  };
}

async function testProviderConnection(name) {
  const button = $(`[data-provider-test="${name}"]`);
  const result = $(`#${name}-test-result`);
  const originalLabel = button.textContent;
  button.disabled = true;
  button.textContent = "测试中…";
  result.className = "provider-test-result testing";
  result.textContent = "正在发送最小真实请求，不会保存当前表单…";
  try {
    const data = await api("/admin/provider-settings/test", {
      method: "POST",
      body: JSON.stringify(providerConnectionPayload(name)),
    });
    result.className = `provider-test-result ${data.ok ? "success" : "error"}`;
    result.textContent = `${data.ok ? "连接成功" : "连接失败"} · ${data.latency_ms} ms · ${data.message}`;
    showToast(`${name.toUpperCase()} ${data.ok ? "连接测试成功" : "连接测试失败"}`, !data.ok);
  } catch (error) {
    result.className = "provider-test-result error";
    result.textContent = `测试请求失败 · ${error.message}`;
    showToast(error.message, true);
  } finally {
    button.disabled = false;
    button.textContent = originalLabel;
  }
}

function renderScope() {
  const scopeTree = $("#scope-tree");
  if (!state.preview) {
    scopeTree.className = "scope-tree empty-state";
    scopeTree.textContent = "请选择用户并计算权限";
    return;
  }
  const allowed = new Set(state.preview.allowed_folder_ids);
  const ordered = orderedFolders();
  scopeTree.className = "scope-tree";
  scopeTree.innerHTML = ordered.map((folder) => {
    const className = folder.is_root ? "scope-root" : allowed.has(folder.id) ? "scope-allowed" : "scope-denied";
    const label = folder.is_root ? "共享容器" : allowed.has(folder.id) ? "可检索" : "已隔离";
    return `<div class="tree-row ${className}" style="--depth:${folder.visualDepth}"><i class="access-icon"></i><span class="tree-name">${escapeHtml(folder.name)}</span><span class="tree-meta">${label}</span></div>`;
  }).join("");
  $("#scope-version").textContent = `Permission v${state.preview.permission_version}`;
}

function bindEvents() {
  $("#login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    $("#login-error").textContent = "";
    try {
      const data = await api("/auth/login", { method: "POST", body: JSON.stringify(formJson(form)) });
      showApp(data);
      form.reset();
      await loadAll();
    } catch (error) { $("#login-error").textContent = error.message; }
  });
  $("#logout-button").addEventListener("click", async () => { await api("/auth/logout", { method: "POST" }); showLogin(); });
  $("#refresh-button").addEventListener("click", () => runAction(async () => {}, "数据已刷新"));
  $("#knowledge-base-select").addEventListener("change", async (event) => { state.selectedKnowledgeBaseId = event.target.value; state.selectedFolderId = null; await loadKnowledgeBaseDetails(); });
  $("#preview-kb-select").addEventListener("change", (event) => { $("#knowledge-base-select").value = event.target.value; });

  $("#knowledge-base-form").addEventListener("submit", (event) => {
    event.preventDefault(); const form = event.currentTarget; const payload = formJson(form);
    if (!payload.root_name) payload.root_name = "共享知识库";
    runAction(async () => { const data = await api("/admin/knowledge-bases", { method: "POST", body: JSON.stringify(payload) }); state.selectedKnowledgeBaseId = data.knowledge_base.id; form.reset(); }, "知识库已创建");
  });
  $("#delete-knowledge-base-button").addEventListener("click", async () => {
    const knowledgeBase = selectedKnowledgeBase();
    if (!knowledgeBase) return;
    const confirmed = await confirmAction({
      title: `删除知识库“${knowledgeBase.name}”？`,
      message: "整棵目录树、全部文档对象和所有 Grant 将被删除。此操作不可撤销。",
      confirmLabel: "删除知识库",
    });
    if (!confirmed) return;
    runAction(async () => {
      await api(`/admin/knowledge-bases/${knowledgeBase.id}`, { method: "DELETE" });
      state.selectedKnowledgeBaseId = null;
      state.selectedFolderId = null;
      state.preview = null;
      renderScope();
    }, "知识库已删除");
  });
  $("#folder-dialog-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const payload = formJson(event.currentTarget);
    const mode = state.folderDialogMode;
    closeFolderDialog();
    if (mode === "create") {
      runAction(
        () => api(`/admin/knowledge-bases/${state.selectedKnowledgeBaseId}/folders`, {
          method: "POST",
          body: JSON.stringify({ parent_id: payload.folder_id, name: payload.name }),
        }),
        "目录已创建",
      );
    } else if (mode === "move") {
      runAction(
        () => moveFolderTo(payload.folder_id, payload.target_parent_id),
        "目录已移动，继承权限已重算",
      );
    } else if (mode === "rename") {
      runAction(
        () => api(`/admin/knowledge-bases/${state.selectedKnowledgeBaseId}/folders/${payload.folder_id}`, {
          method: "PATCH",
          body: JSON.stringify({ name: payload.name }),
        }),
        "目录已重命名",
      );
    }
  });
  $("#folder-dialog-close").addEventListener("click", closeFolderDialog);
  $("#folder-dialog-cancel").addEventListener("click", closeFolderDialog);
  $("#folder-dialog").addEventListener("click", (event) => {
    if (event.target === event.currentTarget) closeFolderDialog();
  });
  $("#chunk-dialog-close").addEventListener("click", closeChunkDialog);
  $("#chunk-dialog-done").addEventListener("click", closeChunkDialog);
  $("#chunk-dialog").addEventListener("click", (event) => {
    if (event.target === event.currentTarget) closeChunkDialog();
  });
  $("#document-dialog-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const payload = formJson(form);
    const document = state.documents.find((item) => item.id === payload.document_id);
    const mode = state.documentDialogMode;
    closeDocumentDialog();
    if (!document) return;
    if (mode === "rename") {
      runAction(
        () => api(`/admin/knowledge-bases/${state.selectedKnowledgeBaseId}/documents/${document.id}`, {
          method: "PATCH",
          body: JSON.stringify({ name: payload.name, expected_row_version: document.row_version }),
        }),
        "文档已重命名",
      );
    } else if (mode === "move") {
      runAction(
        () => api(`/admin/knowledge-bases/${state.selectedKnowledgeBaseId}/documents/${document.id}/move`, {
          method: "POST",
          body: JSON.stringify({ target_folder_id: payload.target_folder_id, expected_row_version: document.row_version }),
        }),
        "文档已移动，正在目标权限范围下重新处理",
      );
    }
  });
  $("#document-dialog-close").addEventListener("click", closeDocumentDialog);
  $("#document-dialog-cancel").addEventListener("click", closeDocumentDialog);
  $("#document-dialog").addEventListener("click", (event) => {
    if (event.target === event.currentTarget) closeDocumentDialog();
  });
  $("#version-dialog-close").addEventListener("click", closeVersionDialog);
  $("#version-dialog-done").addEventListener("click", closeVersionDialog);
  $("#version-dialog").addEventListener("click", (event) => {
    if (event.target === event.currentTarget) closeVersionDialog();
  });
  $("#confirm-dialog-close").addEventListener("click", () => closeConfirmDialog(false));
  $("#confirm-dialog-cancel").addEventListener("click", () => closeConfirmDialog(false));
  $("#confirm-dialog-confirm").addEventListener("click", () => closeConfirmDialog(true));
  $("#confirm-dialog").addEventListener("click", (event) => {
    if (event.target === event.currentTarget) closeConfirmDialog(false);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!$("#confirm-dialog").hidden) closeConfirmDialog(false);
    else if (!$("#version-dialog").hidden) closeVersionDialog();
    else if (!$("#document-dialog").hidden) closeDocumentDialog();
    else if (!$("#chunk-dialog").hidden) closeChunkDialog();
    else if (!$("#folder-dialog").hidden) closeFolderDialog();
  });
  $("#document-upload-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    if (form.dataset.uploading === "true") return;
    const folder = folderById(state.selectedFolderId);
    const file = form.elements.file.files[0];
    if (!folder || folder.is_root || !file) return showToast("请选择非根目录和文件", true);
    const body = new FormData();
    body.append("file", file);
    form.dataset.uploading = "true";
    form.querySelector('button[type="submit"]').disabled = true;
    try {
      await api(`/admin/knowledge-bases/${state.selectedKnowledgeBaseId}/folders/${folder.id}/documents`, { method: "POST", body });
      form.reset();
      await loadAll();
      showToast("文档已上传，等待解析");
    } catch (error) {
      showToast(error.message, true);
    } finally {
      delete form.dataset.uploading;
      renderDocuments();
    }
  });
  $("#document-upload-form [name=file]").addEventListener("change", (event) => {
    if (event.target.files[0]) event.target.form.requestSubmit();
  });
  $("#document-version-input").addEventListener("change", (event) => {
    const file = event.target.files[0];
    const documentId = state.versionDocumentId;
    state.versionDocumentId = null;
    if (!file || !documentId) return;
    const body = new FormData();
    body.append("file", file);
    runAction(
      () => api(`/admin/knowledge-bases/${state.selectedKnowledgeBaseId}/documents/${documentId}/versions`, { method: "POST", body }),
      "新版本已上传，等待解析",
    );
  });
  $("#user-form").addEventListener("submit", (event) => {
    event.preventDefault(); const form = event.currentTarget;
    runAction(async () => { await api("/admin/users", { method: "POST", body: JSON.stringify(formJson(form)) }); form.reset(); }, "用户已创建");
  });
  $("#group-form").addEventListener("submit", (event) => {
    event.preventDefault(); const form = event.currentTarget;
    runAction(async () => { await api("/admin/groups", { method: "POST", body: JSON.stringify(formJson(form)) }); form.reset(); }, "用户组已创建");
  });
  $("#membership-form").addEventListener("submit", (event) => {
    event.preventDefault(); const payload = formJson(event.currentTarget);
    runAction(() => api(`/admin/groups/${payload.group_id}/members`, { method: "POST", body: JSON.stringify({ user_id: payload.user_id }) }), "用户已加入组");
  });
  $("#remove-member-button").addEventListener("click", () => {
    const payload = formJson($("#membership-form"));
    runAction(() => api(`/admin/groups/${payload.group_id}/members/${payload.user_id}`, { method: "DELETE" }), "用户已移出组");
  });
  $("#grant-form [name=principal_type]").addEventListener("change", renderGrantPrincipalOptions);
  $("#grant-form").addEventListener("submit", (event) => {
    event.preventDefault();
    runAction(() => api(`/admin/knowledge-bases/${state.selectedKnowledgeBaseId}/grants`, { method: "POST", body: JSON.stringify(formJson(event.currentTarget)) }), "目录权限已授予");
  });

  document.addEventListener("click", async (event) => {
    const addChildButton = event.target.closest("[data-add-child]");
    if (addChildButton) {
      openFolderDialog("create", addChildButton.dataset.addChild);
      return;
    }
    const folderMenuButton = event.target.closest("[data-folder-menu]");
    if (folderMenuButton) {
      const rect = folderMenuButton.getBoundingClientRect();
      openFolderContextMenu(folderMenuButton.dataset.folderMenu, rect.left, rect.bottom + 5);
      return;
    }
    const contextAction = event.target.closest("[data-folder-context-action]");
    if (contextAction) {
      const folderId = state.contextFolderId;
      if (contextAction.dataset.folderContextAction === "upload") {
        closeFolderContextMenu();
        $("#document-upload-form [name=file]").click();
      } else if (contextAction.dataset.folderContextAction === "delete") {
        const folder = folderById(folderId);
        closeFolderContextMenu();
        if (folder && await confirmAction({
          title: `删除目录“${folder.name}”？`,
          message: "目录及其子目录、文档、ACL 和对象存储内容都将删除。权限范围会立即重新计算。",
          confirmLabel: "递归删除目录",
        })) {
          runAction(
            () => api(`/admin/knowledge-bases/${state.selectedKnowledgeBaseId}/folders/${folder.id}?recursive=true`, { method: "DELETE" }),
            "目录及其内容已删除",
          );
        }
      } else {
        openFolderDialog(contextAction.dataset.folderContextAction, folderId);
      }
      return;
    }
    const folderRow = event.target.closest("#folder-tree [data-folder-id]");
    if (folderRow) {
      state.selectedFolderId = folderRow.dataset.folderId;
      renderFolders();
      renderDocuments();
      closeFolderContextMenu();
      return;
    }
    const versionButton = event.target.closest("[data-upload-version]");
    if (versionButton) {
      state.versionDocumentId = versionButton.dataset.uploadVersion;
      const input = $("#document-version-input");
      input.value = "";
      input.click();
      return;
    }
    const versionsButton = event.target.closest("[data-document-versions]");
    if (versionsButton) {
      openVersionDialog(versionsButton.dataset.documentVersions);
      return;
    }
    const renameDocumentButton = event.target.closest("[data-rename-document]");
    if (renameDocumentButton) {
      openDocumentDialog("rename", renameDocumentButton.dataset.renameDocument);
      return;
    }
    const moveDocumentButton = event.target.closest("[data-move-document]");
    if (moveDocumentButton) {
      openDocumentDialog("move", moveDocumentButton.dataset.moveDocument);
      return;
    }
    const previewChunksButton = event.target.closest("[data-preview-chunks]");
    if (previewChunksButton) {
      openChunkDialog(previewChunksButton.dataset.previewChunks);
      return;
    }
    const deleteDocumentButton = event.target.closest("[data-delete-document]");
    if (deleteDocumentButton) {
      const document = state.documents.find((item) => item.id === deleteDocumentButton.dataset.deleteDocument);
      if (document && await confirmAction({
        title: `删除文档“${document.name}”？`,
        message: "文档会立即退出可见范围。系统会立即清理对象，失败时记录任务供后续 Worker 重试。",
        confirmLabel: "删除文档",
      })) {
        runAction(
          () => api(`/admin/knowledge-bases/${state.selectedKnowledgeBaseId}/documents/${document.id}`, { method: "DELETE" }),
          "文档已删除并退出检索范围",
        );
      }
      return;
    }
    const userButton = event.target.closest("[data-user-status]");
    if (userButton) runAction(() => api(`/admin/users/${userButton.dataset.userStatus}/status`, { method: "PATCH", body: JSON.stringify({ status: userButton.dataset.nextStatus }) }), "用户状态已更新");
    const deleteUserButton = event.target.closest("[data-delete-user]");
    if (deleteUserButton) {
      const user = state.users.find((item) => item.id === deleteUserButton.dataset.deleteUser);
      if (user && await confirmAction({
        title: `删除用户“${user.display_name}”？`,
        message: "该用户的直接 Grant 和用户组成员关系会一并删除。",
        confirmLabel: "删除用户",
      })) {
        runAction(async () => {
          await api(`/admin/users/${user.id}`, { method: "DELETE" });
          if (state.preview?.user_id === user.id) { state.preview = null; renderScope(); }
        }, "用户已删除");
      }
      return;
    }
    const groupButton = event.target.closest("[data-group-status]");
    if (groupButton) runAction(() => api(`/admin/groups/${groupButton.dataset.groupStatus}/status`, { method: "PATCH", body: JSON.stringify({ status: groupButton.dataset.nextStatus }) }), "用户组状态已更新");
    const deleteGroupButton = event.target.closest("[data-delete-group]");
    if (deleteGroupButton) {
      const group = state.groups.find((item) => item.id === deleteGroupButton.dataset.deleteGroup);
      if (group && await confirmAction({
        title: `删除用户组“${group.name}”？`,
        message: "该用户组的 Grant 和所有成员关系会一并删除。",
        confirmLabel: "删除用户组",
      })) {
        runAction(() => api(`/admin/groups/${group.id}`, { method: "DELETE" }), "用户组已删除");
      }
      return;
    }
    const revokeButton = event.target.closest("[data-revoke]");
    if (revokeButton) {
      const [type, principalId, folderId] = revokeButton.dataset.revoke.split("|");
      runAction(() => api(`/admin/knowledge-bases/${state.selectedKnowledgeBaseId}/grants/${type}/${principalId}/folders/${folderId}`, { method: "DELETE" }), "目录权限已撤销");
    }
    const retryJobButton = event.target.closest("[data-retry-job]");
    if (retryJobButton) {
      runAction(
        async () => { await api(`/admin/ingestion-jobs/${retryJobButton.dataset.retryJob}/retry`, { method: "POST" }); await loadJobs(); },
        "任务已重新排队",
      );
      return;
    }
    if (!event.target.closest("#folder-context-menu")) closeFolderContextMenu();
  });

  $("#folder-tree").addEventListener("contextmenu", (event) => {
    const row = event.target.closest("[data-folder-id]");
    if (!row) return;
    event.preventDefault();
    openFolderContextMenu(row.dataset.folderId, event.clientX, event.clientY);
  });
  $("#folder-tree").addEventListener("dragstart", (event) => {
    const row = event.target.closest("[data-folder-id]");
    const folder = row ? folderById(row.dataset.folderId) : null;
    if (!folder || folder.is_root) { event.preventDefault(); return; }
    state.dragFolderId = folder.id;
    row.classList.add("dragging");
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", folder.id);
  });
  $("#folder-tree").addEventListener("dragover", (event) => {
    const row = event.target.closest("[data-folder-id]");
    if (!row || !state.dragFolderId) return;
    const targetId = row.dataset.folderId;
    if (targetId === state.dragFolderId || isFolderDescendant(targetId, state.dragFolderId)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    $$("#folder-tree .drag-over").forEach((item) => item.classList.remove("drag-over"));
    row.classList.add("drag-over");
  });
  $("#folder-tree").addEventListener("dragleave", (event) => {
    event.target.closest("[data-folder-id]")?.classList.remove("drag-over");
  });
  $("#folder-tree").addEventListener("drop", async (event) => {
    event.preventDefault();
    const row = event.target.closest("[data-folder-id]");
    const source = folderById(state.dragFolderId);
    const target = row ? folderById(row.dataset.folderId) : null;
    $$("#folder-tree .drag-over").forEach((item) => item.classList.remove("drag-over"));
    if (!source || !target || source.id === target.id || isFolderDescendant(target.id, source.id)) return;
    if (await confirmAction({
      title: `移动目录“${source.name}”？`,
      message: `目标位置：“${target.name}”\n移动后会立即按新的父目录重算继承权限。`,
      confirmLabel: "确认移动",
      tone: "warning",
    })) {
      runAction(() => moveFolderTo(source.id, target.id), "目录已移动，继承权限已重算");
    }
  });
  $("#folder-tree").addEventListener("dragend", () => {
    state.dragFolderId = null;
    $$("#folder-tree .dragging, #folder-tree .drag-over").forEach((item) => item.classList.remove("dragging", "drag-over"));
  });
  $$('[data-principal-tab]').forEach((button) => button.addEventListener("click", () => {
    $$('[data-principal-tab]').forEach((item) => item.classList.toggle("active", item === button));
    $("#users-panel").hidden = button.dataset.principalTab !== "users";
    $("#groups-panel").hidden = button.dataset.principalTab !== "groups";
  }));
  $$(".nav-item").forEach((button) => button.addEventListener("click", () => {
    $$(".nav-item").forEach((item) => item.classList.toggle("active", item === button));
    $("#workspace-section").hidden = button.dataset.section !== "workspace";
    $("#preview-section").hidden = button.dataset.section !== "preview";
    $("#jobs-section").hidden = button.dataset.section !== "jobs";
    $("#evaluation-section").hidden = button.dataset.section !== "evaluation";
    $("#settings-section").hidden = button.dataset.section !== "settings";
    if (button.dataset.section === "preview") { renderKnowledgeBases(); renderUsers(); }
    if (button.dataset.section === "jobs") loadJobs().catch((error) => showToast(error.message, true));
    if (button.dataset.section === "settings") loadProviderSettings().catch((error) => showToast(error.message, true));
  }));
  $("#refresh-jobs-button").addEventListener("click", () => loadJobs().catch((error) => showToast(error.message, true)));
  $("#job-status-filter").addEventListener("change", () => loadJobs().catch((error) => showToast(error.message, true)));
  $("#job-type-filter").addEventListener("change", () => loadJobs().catch((error) => showToast(error.message, true)));
  $("#job-current-kb-only").addEventListener("change", () => loadJobs().catch((error) => showToast(error.message, true)));
  $("#preview-button").addEventListener("click", calculatePreview);
  $("#simulate-button").addEventListener("click", runPermissionAwareRetrieval);
  $("#run-evaluation-button").addEventListener("click", runEvaluation);
  $("#refresh-provider-settings-button").addEventListener("click", () => loadProviderSettings().catch((error) => showToast(error.message, true)));
  $("#provider-settings-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $("#save-provider-settings-button");
    button.disabled = true;
    try {
      const data = await api("/admin/provider-settings", {
        method: "PUT",
        body: JSON.stringify(providerSettingsPayload()),
      });
      renderProviderSettings(data);
      showToast("模型服务设置已加密保存并生效");
    } catch (error) {
      showToast(error.message, true);
    } finally {
      button.disabled = false;
    }
  });
  ["embedding", "rerank", "llm"].forEach((name) => {
    $(`[data-provider-test="${name}"]`).addEventListener("click", () => testProviderConnection(name));
    $(`#${name}-clear-api-key`).addEventListener("change", (event) => {
      if (event.target.checked) $(`#${name}-api-key`).value = "";
    });
  });
}

async function initialize() {
  bindEvents();
  try {
    const session = await api("/auth/session");
    showApp(session);
    await loadAll();
  } catch (_) { showLogin(); }
}

initialize();
