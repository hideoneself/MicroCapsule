/**
 * 微舱 (MicroCapsule) — 前端应用主脚本
 *
 * 单页应用架构，无外部依赖。
 * 通过 fetch API 与后端交互，JWT 存储在 localStorage。
 */
(function () {
    "use strict";

    // ============================================================
    //  状态管理
    // ============================================================
    const state = {
        token: localStorage.getItem("token") || null,
        user: null,
        currentPage: "dashboard",
        marketPage: 1,
        currentAppId: null,
        marketFilter: "all",
        uploadHistory: [],
    };

    // ============================================================
    //  DOM 引用缓存
    // ============================================================
    const $ = (sel) => document.querySelector(sel);
    const $$ = (sel) => document.querySelectorAll(sel);

    const DOM = {
        // 导航
        sidebar: $("#sidebar"),
        navItems: $$(".nav-item"),
        navUpload: $("#nav-upload"),
        navAdmin: $("#nav-admin"),
        navAdminLogs: $("#nav-admin-logs"),
        navUpgrade: $("#nav-upgrade"),

        // 用户
        userName: $("#user-name"),
        userRole: $("#user-role"),
        userAvatar: $("#user-avatar"),
        btnLogout: $("#btn-logout"),

        // 页面
        pages: $$(".page"),
        pageMarket: $("#page-market"),
        pageDashboard: $("#page-dashboard"),
        pageDetail: $("#page-detail"),
        pageUpload: $("#page-upload"),
        pageAdmin: $("#page-admin-users"),
        pageAdminLogs: $("#page-admin-logs"),

        // 仪表盘
        statApps: $("#stat-apps"),
        statRunning: $("#stat-running"),
        statUsers: $("#stat-users"),
        statLogs: $("#stat-logs"),
        recentApps: $("#recent-apps tbody"),

        // 市场
        appGrid: $("#app-grid"),
        marketSearch: $("#market-search"),
        btnSearch: $("#btn-search"),
        marketPagination: $("#market-pagination"),
        filterTabs: $$(".filter-tab"),
        uploadPercent: $("#upload-percent"),
        uploadHistoryList: $("#upload-history-list"),
        adminUserSearch: $("#admin-user-search"),
        // 定时任务
        navTasks: $("#nav-tasks"),
        tasksTable: $("#tasks-table tbody"),
        btnCreateTask: $("#btn-create-task"),
        taskModal: $("#task-modal"),
        taskModalTitle: $("#task-modal-title"),
        taskForm: $("#task-form"),
        taskAppId: $("#task-app-id"),
        taskHour: $("#task-hour"),
        taskMinute: $("#task-minute"),
        taskDow: $("#task-dow"),
        taskDesc: $("#task-desc"),
        btnTaskSave: $("#btn-task-save"),
        btnTaskCancel: $("#btn-task-cancel"),
        btnTaskModalClose: $("#btn-task-modal-close"),
        taskError: $("#task-error"),
        btnModalClose: $("#btn-modal-close"),

        // 详情
        detailName: $("#detail-name"),
        detailDesc: $("#detail-desc"),
        detailInfo: $("#detail-info"),
        detailActions: $("#detail-actions"),
        logOutput: $("#log-output"),
        btnRefreshLogs: $("#btn-refresh-logs"),
        btnClearLogs: $("#btn-clear-logs"),
        btnBackMarket: $("#btn-back-market"),
        btnScan: $("#btn-scan"),
        scanResults: $("#scan-results"),

        // 上传
        uploadZone: $("#upload-zone"),
        fileInput: $("#file-input"),
        btnSelectFile: $("#btn-select-file"),
        uploadInfo: $("#upload-info"),
        uploadFilename: $("#upload-filename"),
        uploadProgressBar: $("#upload-progress-bar"),
        uploadStatus: $("#upload-status"),

        // 管理
        adminUsersTable: $("#admin-users-table tbody"),
        btnCreateUser: $("#btn-create-user"),
        createUserModal: $("#create-user-modal"),
        createUserForm: $("#create-user-form"),
        btnCancelCreate: $("#btn-cancel-create"),
        cuUsername: $("#cu-username"),
        cuPassword: $("#cu-password"),
        cuDisplay: $("#cu-display"),
        cuRole: $("#cu-role"),
        cuError: $("#cu-error"),

        // 登录
        loginModal: $("#login-modal"),
        loginForm: $("#login-form"),
        registerForm: $("#register-form"),
        loginError: $("#login-error"),
        regError: $("#reg-error"),
        tabs: $$(".tab"),

        // Toast
        toastContainer: $("#toast-container"),
    };

    // ============================================================
    //  API 客户端
    // ============================================================
    const API_BASE = "/api";

    async function api(method, path, data) {
        const headers = { "Content-Type": "application/json" };
        if (state.token) headers["Authorization"] = `Bearer ${state.token}`;

        const opts = { method, headers };
        if (data && method !== "GET") opts.body = JSON.stringify(data);

        const res = await fetch(`${API_BASE}${path}`, opts);
        const body = await res.json().catch(() => ({}));

        if (!res.ok) {
            // 检测密码修改拦截（后端返回 X-Require-Password-Change 头）
            if (res.status === 403 && res.headers.get("X-Require-Password-Change")) {
                showChangePasswordModal(true);
                throw new Error("请先修改默认密码后再使用平台");
            }
            const msg =
                typeof body.detail === "string"
                    ? body.detail
                    : body.detail?.message || `请求失败 (${res.status})`;
            throw new Error(msg);
        }
        return body;
    }

    async function apiUpload(path, file, onProgress) {
        return new Promise((resolve, reject) => {
            const xhr = new XMLHttpRequest();
            xhr.open("POST", `${API_BASE}${path}`);

            if (state.token) xhr.setRequestHeader("Authorization", `Bearer ${state.token}`);

            xhr.upload.onprogress = (e) => {
                if (e.lengthComputable && onProgress) {
                    onProgress(Math.round((e.loaded / e.total) * 100));
                }
            };

            xhr.onload = () => {
                try {
                    const body = JSON.parse(xhr.responseText);
                    if (xhr.status >= 400) {
                        // 如果有 findings（静态扫描），格式化成详细错误信息
                        const detail = body.detail || {};
                        let msg = typeof detail === "string" ? detail : (detail.message || "上传失败");
                        if (detail.findings && detail.findings.length > 0) {
                            msg += "\n\n--- 风险详情 ---";
                            detail.findings.forEach(f => {
                                const fileInfo = f.file || "未知文件";
                                const lineInfo = f.line ? `:${f.line}` : "";
                                const riskInfo = f.risk || "未知风险";
                                const snippetInfo = f.snippet ? ` [${f.snippet}]` : "";
                                msg += `\n  \u2022 ${fileInfo}${lineInfo} — ${riskInfo}${snippetInfo}`;
                            });
                        }
                        reject(new Error(msg));
                    } else {
                        resolve(body);
                    }
                } catch {
                    reject(new Error("解析响应失败"));
                }
            };
            xhr.onerror = () => reject(new Error("网络错误"));

            const fd = new FormData();
            fd.append("file", file);
            xhr.send(fd);
        });
    }

    // ============================================================
    //  Toast 通知
    // ============================================================
    function toast(message, type = "info") {
        const el = document.createElement("div");
        el.className = `toast toast-${type}`;
        el.textContent = message;
        DOM.toastContainer.appendChild(el);
        setTimeout(() => el.remove(), 3000);
    }

    // ============================================================
    //  认证
    // ============================================================
    function showLogin() {
        DOM.loginModal.classList.remove("hidden");
    }

    function hideLogin() {
        DOM.loginModal.classList.add("hidden");
    }

    async function handleLogin(e) {
        e.preventDefault();
        const username = $("#login-username").value.trim();
        const password = $("#login-password").value;
        if (!username || !password) return;

        try {
            const res = await api("POST", "/auth/login", { username, password });
            state.token = res.access_token;
            state.user = res.user;
            localStorage.setItem("token", state.token);
            localStorage.setItem("user", JSON.stringify(state.user));
            hideLogin();
            updateUserUI();
            updateNav();
            toast(`欢迎回来，${state.user.display_name || state.user.username}`, "success");
            refreshCurrentPage();

            // 首次登录强制修改密码
            if (res.require_password_change) {
                showChangePasswordModal(true);
            }
        } catch (err) {
            DOM.loginError.textContent = err.message;
        }
    }

    async function handleRegister(e) {
        e.preventDefault();
        const username = $("#reg-username").value.trim();
        const password = $("#reg-password").value;
        const display = $("#reg-display").value.trim();

        if (!username || !password) return;

        try {
            const res = await api("POST", "/auth/register", {
                username,
                password,
                display_name: display || username,
                role: "user",
            });
            state.token = res.access_token;
            state.user = res.user;
            localStorage.setItem("token", state.token);
            localStorage.setItem("user", JSON.stringify(state.user));
            hideLogin();
            updateUserUI();
            updateNav();
            toast("注册成功", "success");
            refreshCurrentPage();
        } catch (err) {
            DOM.regError.textContent = err.message;
        }
    }

    function logout() {
        state.token = null;
        state.user = null;
        localStorage.removeItem("token");
        localStorage.removeItem("user");
        updateUserUI();
        updateNav();
        showLogin();
        toast("已退出登录", "info");
    }

    function updateUserUI() {
        if (state.user) {
            DOM.userName.textContent = state.user.display_name || state.user.username;
            DOM.userRole.textContent =
                { user: "普通用户", developer: "开发者", admin: "管理员" }[state.user.role] || state.user.role;
            DOM.userAvatar.textContent = (state.user.display_name || state.user.username)[0].toUpperCase();
        } else {
            DOM.userName.textContent = "未登录";
            DOM.userRole.textContent = "-";
            DOM.userAvatar.textContent = "?";
        }
    }

    function updateNav() {
        const role = state.user?.role || "guest";
        // 应用市场: 普通用户不可见
        var navMarket = document.getElementById("nav-market");
        if (navMarket) navMarket.classList.toggle("hidden", role === "user");
        // 上传应用: developer / admin
        DOM.navUpload.classList.toggle("hidden", !["developer", "admin"].includes(role));
        // 定时任务: developer / admin
        DOM.navTasks.classList.toggle("hidden", !["developer", "admin"].includes(role));
        // 系统管理: admin only
        DOM.navAdmin.classList.toggle("hidden", role !== "admin");
        DOM.navAdminLogs.classList.toggle("hidden", role !== "admin");
        // 平台升级: admin only
        if (DOM.navUpgrade) DOM.navUpgrade.classList.toggle("hidden", role !== "admin");
    }

    // ============================================================
    //  路由 / 页面切换
    // ============================================================
    function navigate(page, params) {
        // 检查登录
        if (!state.token && page !== "dashboard") {
            showLogin();
            return;
        }

        DOM.pages.forEach((p) => p.classList.remove("active"));
        DOM.navItems.forEach((n) => n.classList.remove("active"));

        const targetPage = $(`#page-${page}`);
        const targetNav = document.querySelector(`[data-page="${page}"]`);
        if (targetPage) targetPage.classList.add("active");
        if (targetNav) targetNav.classList.add("active");

        state.currentPage = page;

        switch (page) {
            case "dashboard":
                loadDashboard();
                break;
            case "market":
                loadMarket();
                break;
            case "detail":
                if (params?.appId) {
                    state.currentAppId = params.appId;
                    loadDetail(params.appId);
                } else if (state.currentAppId) {
                    loadDetail(state.currentAppId);
                }
                break;
            case "upload":
                break;
            case "admin-users":
                loadAdminUsers();
                break;
            case "tasks":
                loadTasks();
                break;
            case "admin-logs":
                loadPlatformLogs();
                break;
            case "upgrade":
                loadUpgrade();
                break;
        }
    }

    function refreshCurrentPage() {
        navigate(state.currentPage);
    }

    // ============================================================
    //  仪表盘
    // ============================================================
    async function loadDashboard() {
        if (!state.user) return;

        // 所有用户可见全部应用
        try {
            const apps = await api("GET", "/apps?page=1&page_size=20");
            const items = apps.items || [];
            if (items.length === 0) {
                DOM.recentApps.innerHTML = "<tr><td colspan='5'><div class='empty-state'><div class='empty-icon'>\ud83d\udce6</div><p>\u6682\u65e0\u5e94\u7528\u6570\u636e</p></div></td></tr>";
            } else {
                DOM.recentApps.innerHTML = items.map(renderAppRow).join("");
            }

            DOM.statApps.textContent = apps.total || 0;
            var running = items.filter(function(a) { return a.status === "running"; }).length;
            DOM.statRunning.textContent = running;

            // 统计信息：仅管理员可见全局数据
            if (state.user.role === "admin") {
                try {
                    var stats = await api("GET", "/admin/stats");
                    DOM.statUsers.textContent = stats.total_users || "-";
                    DOM.statLogs.textContent = stats.total_logs || "-";
                } catch(e) {
                    DOM.statUsers.textContent = "-";
                    DOM.statLogs.textContent = "-";
                }
            } else {
                DOM.statUsers.textContent = "-";
                DOM.statLogs.textContent = "-";
            }

            // 操作按钮按角色控制
            var btnMarket = document.getElementById("btn-dash-market");
            var btnUpload = document.getElementById("btn-dash-upload");
            if (btnMarket) btnMarket.style.display = state.user.role === "user" ? "none" : "";
            if (btnUpload) btnUpload.style.display = ["developer", "admin"].includes(state.user.role) ? "" : "none";
        } catch (err) {
            toast(err.message, "error");
        }
    }

                function renderAppRow(app) {
        var statusLabels = { running: "运行中", stopped: "已停止", error: "异常" };
        var statusLabels = { running: "运行中", stopped: "已停止", error: "异常" };
        var statusCls = { running: "badge-running", stopped: "badge-stopped", error: "badge-error" };
        var port = app.port || 5000;
        var isRunning = app.status === "running";
        var hasPort = isRunning && port > 0;
        var startDisabled = isRunning ? "disabled" : "";
        var stopDisabled = isRunning ? "" : "disabled";
        var visitDisabled = hasPort ? "" : "disabled";

        // 按角色控制操作按钮
        var role = state.user?.role || "guest";
        var isOwner = state.user?.id === app.owner_id;

        var startBtn = (role === "admin" || (role === "developer" && isOwner))
            ? "<button class=\"btn btn-sm\" data-action=\"start\" data-appid=\"" + escapeHtml(app.app_id) + "\" " + startDisabled + ">▶ 启动</button>"
            : "";
        var stopBtn = (role === "admin" || (role === "developer" && isOwner))
            ? "<button class=\"btn btn-sm btn-danger\" data-action=\"stop\" data-appid=\"" + escapeHtml(app.app_id) + "\" " + stopDisabled + ">⏹ 停止</button>"
            : "";
        var visitBtn = "<button class=\"btn btn-sm\" data-action=\"visit\" data-appid=\"" + escapeHtml(app.app_id) + "\" data-port=\"" + port + "\" " + visitDisabled + ">↗ 访问</button>";
        var detailBtn = (role === "admin" || (role === "developer" && isOwner))
            ? "<button class=\"btn btn-sm\" data-action=\"detail\" data-appid=\"" + escapeHtml(app.app_id) + "\">详情</button>"
            : "";

        return "<tr>"
            + "<td><code>" + escapeHtml(app.app_id) + "</code></td>"
            + "<td>" + escapeHtml(app.name) + "</td>"
            + "<td>" + escapeHtml(app.version) + "</td>"
            + "<td><span class=\"badge " + (statusCls[app.status] || "badge-stopped") + "\">" + (statusLabels[app.status] || app.status) + "</span></td>"
            + '<td class="col-actions" style="white-space:nowrap;display:flex;gap:4px;justify-content:flex-end;">'
            + startBtn + stopBtn + visitBtn + detailBtn
            + "</td>"
            + "</tr>";
    }

    // ============================================================
    //  应用市场
    // ============================================================
    let marketData = { items: [], total: 0 };

    async function loadMarket(page, filter) {
        page = page || state.marketPage || 1;
        filter = filter || state.marketFilter || "all";
        state.marketPage = page;
        state.marketFilter = filter;

        DOM.filterTabs.forEach(function(t) {
            t.classList.toggle("active", t.dataset.filter === filter);
        });

        const keyword = DOM.marketSearch.value.trim();

        try {
            let url = `/apps?page=${page}&page_size=12&scope=market`;
            if (keyword) url += `&keyword=${encodeURIComponent(keyword)}`;
            if (filter && filter !== "all") url += `&status=${filter}`;

            marketData = await api("GET", url);
            var items = marketData.items || [];

            if (items.length === 0) {
                DOM.appGrid.innerHTML = `<div style="grid-column:1/-1;"><div class="empty-state"><div class="empty-icon">🔍</div><p>${keyword ? "未找到匹配的应用" : "暂无应用"}</p></div></div>`;
            } else {
                DOM.appGrid.innerHTML = items.map(renderAppCard).join("");
            }

            renderPagination(Math.ceil((marketData.total || 0) / 12), page);
        } catch (err) {
            toast(err.message, "error");
        }
    }

    function renderAppCard(app) {
        const statusLabels = { running: "运行中", stopped: "已停止", error: "异常" };
        const statusCls = { running: "badge-running", stopped: "badge-stopped", error: "badge-error" };
        const statusCardCls = { running: "status-running", stopped: "status-stopped", error: "status-error" };
        return '<div class="app-card ' + (statusCardCls[app.status] || "status-stopped") + '" data-action="card-detail" data-appid="' + escapeHtml(app.app_id) + '">'
            + '<div class="app-card-header">'
            + '<div>'
            + '<div class="app-card-title">' + escapeHtml(app.name) + '</div>'
            + '<div class="app-card-id">' + escapeHtml(app.app_id) + '</div>'
            + '</div>'
            + '<span class="badge ' + (statusCls[app.status] || "badge-stopped") + '">' + (statusLabels[app.status] || app.status) + '</span>'
            + '</div>'
            + '<div class="app-card-desc">' + escapeHtml(app.description || "暂无描述") + '</div>'
            + '<div class="app-card-footer">'
            + '<span class="app-card-version">v' + escapeHtml(app.version) + '</span>'
            + '<span class="app-card-version" style="color:var(--text-muted)">' + (app.max_memory_mb || 0) + 'MB</span>'
            + '</div>'
            + '</div>';
    }

    function renderPagination(totalPages, current) {
        if (totalPages <= 1) {
            DOM.marketPagination.innerHTML = "";
            return;
        }

        let html = "";
        for (let i = 1; i <= totalPages; i++) {
            const active = i === current ? "active" : "";
            html += `<button class="${active}" onclick="loadMarket(${i})">${i}</button>`;
        }
        DOM.marketPagination.innerHTML = html;
    }

    // 暴露到全局供 onclick 使用
    window.loadMarket = loadMarket;
    window.navigate = navigate;
    window.refreshCurrentPage = refreshCurrentPage;

    // ============================================================
    //  应用详情
    // ============================================================
    async function loadDetail(appId) {
        try {
            const app = await api("GET", `/apps/${appId}`);
            DOM.detailName.textContent = app.name;
            DOM.detailDesc.textContent = `v${app.version} — ${app.description || "暂无描述"}`;

            const statusLabels = { running: "运行中", stopped: "已停止", error: "异常" };
            const statusCls = { running: "badge-running", stopped: "badge-stopped", error: "badge-error" };

            DOM.detailInfo.innerHTML = `
                <div class="info-item"><div class="info-label">应用 ID</div><div class="info-value"><code>${app.app_id}</code></div></div>
                <div class="info-item"><div class="info-label">版本</div><div class="info-value">${app.version}</div></div>
                <div class="info-item"><div class="info-label">状态</div><div class="info-value"><span class="badge ${statusCls[app.status]}">${statusLabels[app.status] || app.status}</span></div></div>
                <div class="info-item"><div class="info-label">内存限制</div><div class="info-value">${app.max_memory_mb} MB</div></div>
                <div class="info-item"><div class="info-label">进程 PID</div><div class="info-value">${app.pid > 0 ? app.pid : "-"}</div></div>
                <div class="info-item"><div class="info-label">所属者 ID</div><div class="info-value">${app.owner_id}</div></div>
                <div class="info-item"><div class="info-label">创建时间</div><div class="info-value">${formatTime(app.created_at)}</div></div>
                <div class="info-item"><div class="info-label">更新时间</div><div class="info-value">${formatTime(app.updated_at)}</div></div>
            `;

            // 操作按钮
            const role = state.user?.role;
            const isOwner = state.user?.id === app.owner_id;
            const canManage = role === "admin" || (role === "developer" && isOwner);

            let actionsHtml = "";
            if (canManage) {
                if (app.status === "running") {
                    actionsHtml += `<button class="btn btn-danger btn-sm" onclick="actionApp('${app.app_id}','stop',this)">⏹ 停止</button>`;
                    actionsHtml += `<button class="btn btn-sm" onclick="actionApp('${app.app_id}','restart',this)">⟳ 重启</button>`;
                } else {
                    actionsHtml += `<button class="btn btn-primary btn-sm" onclick="actionApp('${app.app_id}','start',this)">▶ 启动</button>`;
                }
                actionsHtml += `<button class="btn btn-danger btn-sm" onclick="actionApp('${app.app_id}','delete',this)">✕ 删除</button>`;
            } else {
                actionsHtml = `<span style="color:var(--text-muted);font-size:13px;">无权管理此应用</span>`;
            }
            DOM.detailActions.innerHTML = actionsHtml;

            // 加载日志
            loadLogs(appId);
            DOM.scanResults.innerHTML = "";
            // 绑定配置按钮事件
            setTimeout(function() {
                var btnLoadEnv = document.getElementById("btn-load-env");
                var btnSaveEnv = document.getElementById("btn-save-env");
                if (btnLoadEnv) btnLoadEnv.onclick = function() { loadAppEnv(appId); };
                if (btnSaveEnv) btnSaveEnv.onclick = function() { saveAppEnv(appId); };
                loadAppEnv(appId);

                var btnLoad = document.getElementById("btn-load-config");
                var btnSave = document.getElementById("btn-save-config");
                if (btnLoad) btnLoad.onclick = function() { loadAppConfig(appId); };
                if (btnSave) btnSave.onclick = function() { saveAppConfig(appId); };
                loadAppConfig(appId);
            }, 200);
        } catch (err) {
            toast(err.message, "error");
        }
    }

    async function actionApp(appId, action, btn) {
        var originalText = "";
        if (btn) {
            originalText = btn.textContent || btn.innerText;
            btn.disabled = true;
            if (action === "start") btn.textContent = "⏳ 启动中...";
            else if (action === "stop") btn.textContent = "⏳ 停止中...";
            else if (action === "restart") btn.textContent = "⏳ 重启中...";
        }
        if (action === "delete") {
            if (!confirm("确定要删除应用 " + appId + "？此操作不可撤销。")) {
                if (btn) { btn.disabled = false; btn.textContent = originalText; }
                return;
            }
        }
        try {
            if (action === "delete") {
                await api("DELETE", "/apps/" + appId);
                navigate('market');
            } else {
                await api("POST", "/apps/" + appId + "/" + action);
                refreshCurrentPage();
            }
        } catch (err) {
            toast(err.message, "error");
            if (btn) { btn.disabled = false; btn.textContent = originalText; }
        }
    }

    window.actionApp = actionApp;


    async function loadLogs(appId) {
        try {
            const logs = await api("GET", `/apps/${appId}/logs?limit=50`);
            if (!logs.items || logs.items.length === 0) {
                DOM.logOutput.innerHTML = "<code>暂无日志</code>";
                return;
            }
            const html = logs.items
                .reverse()
                .map(
                    (l) =>
                        `<span style="color:var(--text-muted)">[${formatTime(l.created_at)}]</span> ` +
                        `<span style="color:${l.log_type === "stderr" ? "var(--red-400)" : l.log_type === "system" ? "var(--cyan-400)" : "var(--gray-300)"}">[${l.log_type}]</span> ` +
                        `${escapeHtml(l.message)}`
                )
                .join("\n");
            DOM.logOutput.innerHTML = html;
            DOM.logOutput.parentElement.scrollTop = DOM.logOutput.parentElement.scrollHeight;
        } catch (err) {
            DOM.logOutput.innerHTML = `<code style="color:var(--red-400)">加载日志失败: ${err.message}</code>`;
        }
    }

    async function scanApp(appId) {
        DOM.scanResults.innerHTML = '<p style="color:var(--text-muted)">扫描中...</p>';
        try {
            const res = await api("POST", `/apps/${appId}/scan`);
            const findings = res.findings || [];

            if (findings.length === 0) {
                DOM.scanResults.innerHTML = '<p style="color:var(--green-400)">✅ 扫描完成，未发现安全风险。</p>';
                return;
            }

            // 按严重级别排序：HIGH > MEDIUM > LOW > INFO
            const sevOrder = { HIGH: 0, MEDIUM: 1, LOW: 2, INFO: 3 };
            findings.sort(function(a, b) { return (sevOrder[a.severity] || 9) - (sevOrder[b.severity] || 9); });

            // 统计各级别数量
            var counts = { HIGH: 0, MEDIUM: 0, LOW: 0, INFO: 0 };
            findings.forEach(function(f) { if (counts[f.severity] !== undefined) counts[f.severity]++; });

            var sevColors = { HIGH: "var(--red-400)", MEDIUM: "#f59e0b", LOW: "#3b82f6", INFO: "var(--text-muted)" };
            var sevLabels = { HIGH: "高危", MEDIUM: "中危", LOW: "低危", INFO: "信息" };

            var html = '<div style="margin-bottom:10px;font-size:13px;">';
            html += '<span style="color:' + sevColors.HIGH + '">高危: ' + counts.HIGH + '</span> &nbsp; ';
            html += '<span style="color:' + sevColors.MEDIUM + '">中危: ' + counts.MEDIUM + '</span> &nbsp; ';
            html += '<span style="color:' + sevColors.LOW + '">低危: ' + counts.LOW + '</span> &nbsp; ';
            html += '<span style="color:' + sevColors.INFO + '">信息: ' + counts.INFO + '</span>';
            html += '</div>';
            html += '<table style="width:100%;font-size:12px;border-collapse:collapse;">';
            html += '<thead><tr style="border-bottom:1px solid var(--border-color);text-align:left;">';
            html += '<th style="padding:6px 8px;">级别</th><th style="padding:6px 8px;">文件</th>';
            html += '<th style="padding:6px 8px;">行号</th><th style="padding:6px 8px;">风险描述</th>';
            html += '<th style="padding:6px 8px;">代码片段</th></tr></thead><tbody>';

            findings.forEach(function(f) {
                var color = sevColors[f.severity] || "var(--text-muted)";
                var label = sevLabels[f.severity] || f.severity;
                html += '<tr style="border-bottom:1px solid rgba(255,255,255,0.05);">';
                html += '<td style="padding:6px 8px;color:' + color + ';font-weight:600;white-space:nowrap;">' + escapeHtml(label) + '</td>';
                html += '<td style="padding:6px 8px;max-width:150px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="' + escapeHtml(f.file) + '">' + escapeHtml(f.file) + '</td>';
                html += '<td style="padding:6px 8px;">' + (f.line || '-') + '</td>';
                html += '<td style="padding:6px 8px;">' + escapeHtml(f.risk) + '</td>';
                html += '<td style="padding:6px 8px;max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-muted);font-family:monospace;" title="' + escapeHtml(f.snippet) + '">' + escapeHtml(f.snippet) + '</td>';
                html += '</tr>';
            });

            html += '</tbody></table>';
            DOM.scanResults.innerHTML = html;
        } catch (err) {
            DOM.scanResults.innerHTML = '<p style="color:var(--red-400)">扫描失败: ' + escapeHtml(err.message) + '</p>';
        }
    }

    // ============================================================
    //  运行时配置编辑器
    // ============================================================

    // -- ENV 环境变量编辑器 --

    async function loadAppEnv(appId) {
        try {
            const res = await api("GET", "/apps/" + appId + "/env");
            var env = res.runtime_env || "";
            if (!env) {
                env = "# 环境变量 (key=value，每行一个)\n# 示例:\nLOG_LEVEL=DEBUG\nAPI_KEY=\nDB_HOST=\n";
            }
            const textarea = document.getElementById("app-runtime-env");
            if (textarea) textarea.value = env;
            const statusEl = document.getElementById("env-status");
            if (statusEl) statusEl.textContent = "已载入";
        } catch (err) {
            const statusEl = document.getElementById("env-status");
            if (statusEl) statusEl.textContent = "载入失败: " + err.message;
        }
    }

    async function saveAppEnv(appId) {
        const textarea = document.getElementById("app-runtime-env");
        if (!textarea) return;
        const statusEl = document.getElementById("env-status");
        try {
            await api("PUT", "/apps/" + appId + "/env", { runtime_env: textarea.value });
            if (statusEl) {
                statusEl.textContent = "已保存";
                statusEl.style.color = "var(--green-400)";
            }
            toast("环境变量已保存", "success");
        } catch (err) {
            if (statusEl) {
                statusEl.textContent = "保存失败: " + err.message;
                statusEl.style.color = "var(--red-400)";
            }
            toast("保存失败: " + err.message, "error");
        }
    }

    // -- JSON 运行时配置编辑器 --

    async function loadAppConfig(appId) {
        try {
            const res = await api("GET", "/apps/" + appId + "/config");
            var cfg = res.runtime_config || {};
            if (!cfg || Object.keys(cfg).length === 0) {
                cfg = {
                    "api": { "base_url": "", "api_key": "", "timeout": 30 },
                    "database": { "db_type": "", "host": "", "port": 1521, "service": "", "user": "", "password": "" },
                    "custom": {}
                };
            }
            const textarea = document.getElementById("app-runtime-config");
            if (textarea) textarea.value = JSON.stringify(cfg, null, 2);
            const statusEl = document.getElementById("config-status");
            if (statusEl) statusEl.textContent = "已载入";
        } catch (err) {
            const statusEl = document.getElementById("config-status");
            if (statusEl) statusEl.textContent = "载入失败: " + err.message;
        }
    }

    async function saveAppConfig(appId) {
        const textarea = document.getElementById("app-runtime-config");
        if (!textarea) return;
        const statusEl = document.getElementById("config-status");
        try {
            const cfg = JSON.parse(textarea.value);
            await api("PUT", "/apps/" + appId + "/config", { runtime_config: cfg });
            if (statusEl) {
                statusEl.textContent = "已保存";
                statusEl.style.color = "var(--green-400)";
            }
            toast("JSON 配置已保存", "success");
        } catch (err) {
            if (statusEl) {
                statusEl.textContent = "保存失败: " + err.message;
                statusEl.style.color = "var(--red-400)";
            }
            toast("保存失败: " + err.message, "error");
        }
    }

    // ============================================================
    //  平台日志查看器（管理员）
    // ============================================================

    var _logDataCache = null;

    async function loadPlatformLogs() {
        try {
            const res = await api("GET", "/admin/logs?lines=500");
            _logDataCache = res;

            // Populate log file selector
            const select = document.getElementById("platform-log-select");
            if (select) {
                select.innerHTML = '<option value="platform.log">平台日志 (platform.log)</option>';
                if (res.app_logs) {
                    res.app_logs.forEach(function(lf) {
                        var opt = document.createElement("option");
                        opt.value = lf.file;
                        opt.textContent = lf.file + " (" + lf.size_kb + " KB)";
                        select.appendChild(opt);
                    });
                }
                select.onchange = function() {
                    displayLogContent(_logDataCache, select.value);
                };
            }

            displayLogContent(res, "platform.log");
        } catch (err) {
            var output = document.getElementById("platform-log-output");
            if (output) output.innerHTML = "<code>加载失败: " + escapeHtml(err.message) + "</code>";
        }
    }

    function displayLogContent(logData, selectedFile) {
        var output = document.getElementById("platform-log-output");
        if (!output) return;

        if (selectedFile === "platform.log" && logData.platform_log) {
            var pl = logData.platform_log;
            output.innerHTML = "<code>" + escapeHtml(pl.content || "无日志内容") + "</code>" +
                '<div style="margin-top:8px;font-size:11px;color:var(--text-muted);">共 ' +
                (pl.total_lines || 0) + " 行，显示最后 " + (pl.shown_lines || 0) + " 行</div>";
        } else if (logData.app_logs) {
            var found = null;
            logData.app_logs.forEach(function(lf) {
                if (lf.file === selectedFile) found = lf;
            });
            if (found) {
                output.innerHTML = "<code>" + escapeHtml(found.content_tail || "") + "</code>";
            } else {
                output.innerHTML = "<code>未找到日志文件</code>";
            }
        }
    }

    // ============================================================
    //  平台升级
    // ============================================================
    let upgradeFile = null;
    let _upgradeInfo = null;

    async function loadUpgrade() {
        try {
            const info = await api("GET", "/admin/upgrade/info");
            _upgradeInfo = info;
            var vEl = document.getElementById("upgrade-current-version");
            if (vEl) vEl.textContent = "v" + (info.current_version || "-");
            renderUpgradePending(info);
            renderUpgradeBackups(info);
            refreshUpgradeLog();
        } catch (err) {
            toast("加载升级信息失败: " + err.message, "error");
        }
    }

    function renderUpgradePending(info) {
        var box = document.getElementById("upgrade-pending-box");
        if (!box) return;
        var p = info.pending;
        if (!p) {
            box.innerHTML = '<div style="font-size:13px;color:var(--text-muted);padding:8px 0;">暂无待应用的升级包</div>';
            return;
        }
        var html = '';
        html += '<div style="background:var(--navy-800);border:1px solid var(--border-color);border-radius:8px;padding:16px;">';
        html += '<div style="display:flex;flex-wrap:wrap;gap:16px 32px;font-size:13px;margin-bottom:12px;">';
        html += '<div>目标版本：<b style="color:var(--cyan-400);">v' + escapeHtml(String(p.target_version || "未知")) + '</b></div>';
        html += '<div>当前版本：<b>v' + escapeHtml(String(p.current_version || info.current_version || "-")) + '</b></div>';
        html += '<div>包大小：' + escapeHtml(String(p.size_mb || 0)) + ' MB</div>';
        html += '<div>上传时间：' + escapeHtml(String(p.uploaded_at || "-")) + '</div>';
        html += '<div>上传者：' + escapeHtml(String(p.uploaded_by || "-")) + '</div>';
        html += '<div>原始文件：' + escapeHtml(String(p.filename || "-")) + '</div>';
        html += '</div>';
        html += '<div style="display:flex;gap:10px;flex-wrap:wrap;">';
        html += '<button class="btn btn-primary" data-action="upgrade-apply">🚀 应用升级并重启</button>';
        html += '<button class="btn btn-outline" data-action="upgrade-cancel">取消暂存</button>';
        html += '</div>';
        // 手动命令 + systemd 提示
        html += '<div style="margin-top:14px;font-size:12px;color:var(--text-muted);">';
        if (!info.systemd) {
            html += '<div style="color:var(--orange-400);margin-bottom:6px;">⚠️ 未检测到 systemd 服务（' + escapeHtml(String(info.service_name || "microcapsule")) + '），"应用升级"将无法自动重启，请在服务器手动执行下方命令：</div>';
        } else {
            html += '<div style="margin-bottom:6px;">若页面按钮无法自动触发（如权限不足），可在服务器手动执行：</div>';
        }
        html += '<div style="display:flex;gap:8px;align-items:center;">';
        html += '<code id="upgrade-apply-cmd" style="flex:1;background:#0a0f1a;border:1px solid var(--border-color);border-radius:6px;padding:8px 10px;color:var(--cyan-400);font-size:12px;word-break:break-all;">' + escapeHtml(String(info.apply_command || "")) + '</code>';
        html += '<button class="btn btn-sm" id="btn-copy-apply-cmd">📋 复制</button>';
        html += '</div></div>';
        html += '</div>';
        box.innerHTML = html;
        var copyBtn = document.getElementById("btn-copy-apply-cmd");
        if (copyBtn) copyBtn.addEventListener("click", function() {
            _copyText(info.apply_command || "");
        });
    }

    function renderUpgradeBackups(info) {
        var tbody = document.querySelector("#upgrade-backups-table tbody");
        if (!tbody) return;
        var backups = info.backups || [];
        if (backups.length === 0) {
            tbody.innerHTML = "<tr><td colspan='5'><div class='empty-state' style='padding:16px;'><p style='color:var(--text-muted);'>暂无历史备份（首次升级后会自动生成）</p></div></td></tr>";
            return;
        }
        tbody.innerHTML = backups.map(function(b) {
            var row = "<tr>";
            row += "<td style='font-family:monospace;font-size:12px;word-break:break-all;'>" + escapeHtml(b.filename) + "</td>";
            row += "<td>v" + escapeHtml(String(b.version || "-")) + "</td>";
            row += "<td>" + escapeHtml(String(b.size_mb || 0)) + " MB</td>";
            row += "<td>" + escapeHtml(String(b.created_at || "-")) + "</td>";
            row += "<td class='col-actions'><button class='btn btn-sm btn-outline' data-action='upgrade-rollback' data-filename='" + escapeHtml(b.filename) + "'>↩ 回滚</button></td>";
            row += "</tr>";
            return row;
        }).join("");
    }

    function selectUpgradeFile(file) {
        var okExt = file.name.endsWith(".tar.gz") || file.name.endsWith(".tgz");
        if (!okExt) {
            toast("仅支持 .tar.gz / .tgz 平台升级包", "error");
            return;
        }
        upgradeFile = file;
        var info = document.getElementById("upgrade-upload-info");
        var fn = document.getElementById("upgrade-upload-filename");
        var bar = document.getElementById("upgrade-progress-bar");
        var pct = document.getElementById("upgrade-upload-percent");
        var st = document.getElementById("upgrade-upload-status");
        if (info) info.classList.remove("hidden");
        if (fn) fn.textContent = "已选择: " + file.name + " (" + (file.size / (1024*1024)).toFixed(1) + " MB)";
        if (bar) bar.style.width = "0%";
        if (pct) pct.textContent = "0%";
        if (st) st.textContent = "正在上传并校验...";
        startUpgradeUpload();
    }

    async function startUpgradeUpload() {
        if (!upgradeFile) return;
        var bar = document.getElementById("upgrade-progress-bar");
        var pct = document.getElementById("upgrade-upload-percent");
        var st = document.getElementById("upgrade-upload-status");
        try {
            var res = await apiUpload("/admin/upgrade/upload", upgradeFile, function(p) {
                if (bar) bar.style.width = p + "%";
                if (pct) pct.textContent = p + "%";
            });
            if (bar) bar.style.width = "100%";
            if (st) st.textContent = "上传成功：" + (res.message || "");
            toast("升级包已上传并校验通过", "success");
            upgradeFile = null;
            loadUpgrade();
        } catch (err) {
            if (bar) bar.style.width = "0%";
            if (st) st.textContent = "上传失败: " + err.message;
            toast("升级包上传失败", "error");
            upgradeFile = null;
        }
    }

    async function applyUpgrade() {
        if (!confirm("确认应用升级？平台服务将在升级过程中重启，期间短暂不可用。")) return;
        try {
            var res = await api("POST", "/admin/upgrade/apply");
            toast(res.message || "已请求升级", res.triggered ? "success" : "info");
            var box = document.getElementById("upgrade-pending-box");
            if (box) {
                var note = document.createElement("div");
                note.style.cssText = "margin-top:12px;padding:10px 12px;border-radius:6px;background:rgba(34,211,238,0.08);border:1px solid var(--border-color);font-size:13px;color:var(--text-primary);";
                note.innerHTML = escapeHtml(res.detail || "") +
                    (res.triggered ? "" : '<br><br>手动命令：<code style="color:var(--cyan-400);word-break:break-all;">' + escapeHtml(res.command || "") + "</code>");
                box.appendChild(note);
            }
            if (res.triggered) {
                // 服务即将重启，稍后自动刷新日志
                setTimeout(refreshUpgradeLog, 6000);
            }
        } catch (err) {
            toast("应用升级失败: " + err.message, "error");
        }
    }

    async function cancelPending() {
        if (!confirm("确认取消当前暂存的升级包？")) return;
        try {
            await api("DELETE", "/admin/upgrade/pending");
            toast("已取消暂存的升级包", "success");
            loadUpgrade();
        } catch (err) {
            toast("取消失败: " + err.message, "error");
        }
    }

    async function rollbackBackup(filename) {
        if (!filename) return;
        if (!confirm("确认回滚到备份 " + filename + " ？\n注意：回滚仅还原代码与配置，不回退数据库结构。")) return;
        try {
            var res = await api("POST", "/admin/upgrade/rollback", { filename: filename });
            toast(res.message || "已请求回滚", res.triggered ? "success" : "info");
            if (!res.triggered && res.command) {
                _copyText(res.command);
                toast("已复制手动回滚命令到剪贴板", "info");
            }
            if (res.triggered) setTimeout(refreshUpgradeLog, 6000);
        } catch (err) {
            toast("回滚失败: " + err.message, "error");
        }
    }

    async function refreshUpgradeLog() {
        var out = document.getElementById("upgrade-log-output");
        if (!out) return;
        try {
            var res = await api("GET", "/admin/upgrade/apply-log?lines=300");
            out.innerHTML = "<code>" + escapeHtml(res.content || "（暂无升级日志）") + "</code>";
        } catch (err) {
            out.innerHTML = "<code>加载升级日志失败: " + escapeHtml(err.message) + "</code>";
        }
    }

    function _copyText(text) {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).then(function() {
                toast("已复制到剪贴板", "success");
            }).catch(function() { _fallbackCopy(text); });
        } else {
            _fallbackCopy(text);
        }
    }
    function _fallbackCopy(text) {
        var ta = document.createElement("textarea");
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand("copy"); toast("已复制到剪贴板", "success"); } catch (e) {}
        document.body.removeChild(ta);
    }

    function bindUpgradeUI() {
        var zone = document.getElementById("upgrade-upload-zone");
        var input = document.getElementById("upgrade-file-input");
        var selectBtn = document.getElementById("btn-upgrade-select");
        if (input) input.addEventListener("change", function() {
            if (input.files && input.files.length > 0) selectUpgradeFile(input.files[0]);
            input.value = "";
        });
        if (selectBtn) selectBtn.addEventListener("click", function(e) {
            e.stopPropagation();
            if (input) input.click();
        });
        if (zone) {
            zone.addEventListener("click", function(e) {
                if (e.target === zone || e.target.tagName === "P" || e.target.closest(".upload-icon-wrap")) {
                    if (input) input.click();
                }
            });
            zone.addEventListener("dragover", function(e) { e.preventDefault(); zone.classList.add("dragover"); });
            zone.addEventListener("dragleave", function() { zone.classList.remove("dragover"); });
            zone.addEventListener("drop", function(e) {
                e.preventDefault();
                zone.classList.remove("dragover");
                if (e.dataTransfer.files.length > 0) selectUpgradeFile(e.dataTransfer.files[0]);
            });
        }
        var refreshBtn = document.getElementById("btn-refresh-upgrade");
        if (refreshBtn) refreshBtn.addEventListener("click", loadUpgrade);
        var refreshLogBtn = document.getElementById("btn-refresh-upgrade-log");
        if (refreshLogBtn) refreshLogBtn.addEventListener("click", refreshUpgradeLog);
    }

    // ============================================================
    //  上传应用
    // ============================================================
    let uploadFile = null;

    /**
     * 重置文件输入框：用新元素替换旧元素，确保 change 事件每次都触发。
     * 这是处理 <input type="file"> 选择同一文件时 change 不触发的标准方法。
     */
    function resetFileInput() {
        const oldInput = DOM.fileInput;
        const newInput = document.createElement("input");
        newInput.type = "file";
        newInput.id = "file-input";
        newInput.accept = ".zip";
        newInput.hidden = true;
        // 绑定 change 事件到新元素
        newInput.addEventListener("change", onFileChange);
        oldInput.parentNode.replaceChild(newInput, oldInput);
        DOM.fileInput = newInput;  // 更新 DOM 引用
    }

    function onFileChange() {
        if (DOM.fileInput.files.length > 0) selectFile(DOM.fileInput.files[0]);
    }

    // 绑定 change 事件到页面初始的文件输入框
    DOM.fileInput.addEventListener("change", onFileChange);

    // 点击"选择文件"按钮或上传区域 → 打开文件对话框
    DOM.btnSelectFile.addEventListener("click", (e) => { e.stopPropagation(); DOM.fileInput.click(); });
    DOM.uploadZone.addEventListener("click", (e) => { if (e.target === DOM.uploadZone || e.target === DOM.uploadZone.querySelector("p") || e.target.closest(".upload-icon-wrap")) { DOM.fileInput.click(); } });

    // 拖拽上传
    DOM.uploadZone.addEventListener("dragover", (e) => {
        e.preventDefault();
        DOM.uploadZone.classList.add("dragover");
    });
    DOM.uploadZone.addEventListener("dragleave", () => {
        DOM.uploadZone.classList.remove("dragover");
    });
    DOM.uploadZone.addEventListener("drop", (e) => {
        e.preventDefault();
        DOM.uploadZone.classList.remove("dragover");
        const files = e.dataTransfer.files;
        if (files.length > 0) selectFile(files[0]);
    });

    function selectFile(file) {
        if (!file.name.endsWith(".zip")) {
            toast("仅支持 ZIP 格式", "error");
            return;
        }
        if (file.size > 50 * 1024 * 1024) {
            toast("文件大小不能超过 50MB", "error");
            return;
        }
        uploadFile = file;
        DOM.uploadInfo.classList.remove("hidden");
        DOM.uploadFilename.textContent = `已选择: ${file.name} (${(file.size / 1024).toFixed(1)} KB)`;
        DOM.uploadProgressBar.style.width = "0%";
        if (DOM.uploadPercent) DOM.uploadPercent.textContent = "0%";
        DOM.uploadStatus.textContent = "准备上传...";
        startUpload();
    }

    async function startUpload() {
        if (!uploadFile) return;

        try {
            DOM.uploadStatus.textContent = "正在上传...";
            const res = await apiUpload("/apps/upload", uploadFile, (pct) => {
                DOM.uploadProgressBar.style.width = `${pct}%`;
            });

            DOM.uploadProgressBar.style.width = "100%";
            DOM.uploadStatus.textContent = `上传成功: ${res.app?.name || res.message}`;
            toast("应用上传成功", "success");
            uploadFile = null;
            resetFileInput();

            setTimeout(() => {
                DOM.uploadInfo.classList.add("hidden");
                DOM.uploadProgressBar.style.width = "0%";
            }, 3000);
        } catch (err) {
            DOM.uploadStatus.textContent = `上传失败`;
            DOM.uploadProgressBar.style.width = "0%";
            // 如果错误信息包含换行（扫描详情），用 <pre> 显示
            if (err.message.includes("\n")) {
                const lines = err.message.split("\n");
                DOM.uploadStatus.innerHTML = "<strong>" + lines[0] + "</strong><pre style=\"margin-top:8px;font-size:12px;color:var(--red-400);background:rgba(239,68,68,0.05);padding:10px;border-radius:4px;max-height:300px;overflow-y:auto;\">" + lines.slice(1).join("\n") + "</pre>";
            } else {
                DOM.uploadStatus.textContent = `上传失败: ${err.message}`;
            }
            toast("上传失败", "error");
            // 重置文件选择状态，允许重新选择同一文件
            uploadFile = null;
            resetFileInput();
        }
    }

    function addUploadHistory(filename, success) {
        state.uploadHistory.unshift({
            name: filename,
            time: new Date().toLocaleString("zh-CN"),
            success: success,
        });
        if (state.uploadHistory.length > 10) state.uploadHistory = state.uploadHistory.slice(0, 10);
        renderUploadHistory();
    }

    function renderUploadHistory() {
        if (!DOM.uploadHistoryList) return;
        if (state.uploadHistory.length === 0) {
            DOM.uploadHistoryList.innerHTML = '<div style="font-size:12px;color:var(--text-muted);padding:8px 0;">暂无上传记录</div>';
            return;
        }
        DOM.uploadHistoryList.innerHTML = state.uploadHistory.map(function(item) {
            return "<div class=\"upload-history-item\"><span class=\"h-name\">📦 " + escapeHtml(item.name) + "</span><span class=\"h-time\">" + escapeHtml(item.time) + "</span><span class=\"h-status " + (item.success ? "success" : "fail") + "\">" + (item.success ? "✓ 成功" : "✕ 失败") + "</span></div>";
        }).join("");
    }

    renderUploadHistory();

    // ============================================================
    //  系统管理 - 用户管理
    // ============================================================
    var adminUsersData = [];

    async function loadAdminUsers() {
        if (state.user?.role !== "admin") {
            DOM.adminUsersTable.innerHTML = '<tr><td colspan="7" style="text-align:center;color:var(--text-muted)">无权访问</td></tr>';
            return;
        }

        try {
            var res = await api("GET", "/admin/users?page=1&page_size=50");
            adminUsersData = res.items || [];

            var keyword = (DOM.adminUserSearch ? DOM.adminUserSearch.value.trim().toLowerCase() : "");
            var filtered = keyword
                ? adminUsersData.filter(function(u) {
                    return u.username.toLowerCase().indexOf(keyword) !== -1 ||
                        (u.display_name || "").toLowerCase().indexOf(keyword) !== -1;
                  })
                : adminUsersData;

            if (filtered.length === 0) {
                DOM.adminUsersTable.innerHTML = '<tr><td colspan="7" style="text-align:center;color:var(--text-muted);padding:24px;">' + (keyword ? '未找到匹配的用户' : '暂无用户数据') + '</td></tr>';


            } else {
                DOM.adminUsersTable.innerHTML = filtered.map(renderUserRow).join("");
            }
        } catch (err) {
            DOM.adminUsersTable.innerHTML = '<tr><td colspan="7" style="text-align:center;color:var(--red-400)">' + escapeHtml(err.message) + '</td></tr>';
        }
    }

        function renderUserRow(u) {
        var roleLabels = { user: "普通用户", developer: "开发者", admin: "管理员" };
        var roleCls = { user: "badge-role-user", developer: "badge-role-developer", admin: "badge-role-admin" };

        var canDelete = state.user?.id !== u.id ? "<button class=\"btn btn-sm btn-danger\" onclick=\"deleteUser(" + u.id + ")\">删除</button>" : "";

        var label = roleLabels[u.role] || u.role;
        var cls = roleCls[u.role] || "badge-role-user";

        return "<tr>"
            + "<td>" + u.id + "</td>"
            + "<td><strong>" + escapeHtml(u.username) + "</strong></td>"
            + "<td>" + escapeHtml(u.display_name || "-") + "</td>"
            + "<td><span class=\"badge " + cls + "\">" + label + "</span></td>"
            + "<td>" + formatTime(u.created_at) + "</td>"
            + "<td class=\"col-actions\" style=\"white-space:nowrap;\">"
            + (state.user?.id !== u.id
                ? "<button class=\"btn btn-sm\" data-action=\"reset-pwd\" data-uid=\"" + u.id + "\" title=\"重置密码\">🔑 重置</button>"
                : "<span style=\"color:var(--text-muted);font-size:11px;\">-</span>")
            + "</td>"
            + "<td class=\"col-actions\">"
            + "<select class=\"role-select\" data-uid=\"" + u.id + "\" onchange=\"changeUserRole(" + u.id + ", this.value)\" style=\"padding:4px 6px;border-radius:4px;border:1px solid var(--border-color);background:var(--navy-800);color:var(--text-primary);font-size:11px;\">"
            + "<option value=\"user\"" + (u.role === "user" ? " selected" : "") + ">普通用户</option>"
            + "<option value=\"developer\"" + (u.role === "developer" ? " selected" : "") + ">开发者</option>"
            + "<option value=\"admin\"" + (u.role === "admin" ? " selected" : "") + ">管理员</option>"
            + "</select> "
            + canDelete
            + "</td>"
            + "</tr>";
    }

    window.changeUserRole = async function (userId, role) {
        var label = { user: "普通用户", developer: "开发者", admin: "管理员" }[role] || role;
        if (!confirm("确定将用户 #" + userId + " 的角色改为\"" + label + "\"？")) return;
        try {
            await api("PUT", `/admin/users/${userId}`, { role });
            toast("角色已更新", "success");
            loadAdminUsers();
        } catch (err) {
            toast(err.message, "error");
        }
    };

    window.deleteUser = async function (userId) {
        if (!confirm("确定删除用户 #" + userId + "？此操作不可撤销。")) return;
        try {
            await api("DELETE", `/admin/users/${userId}`);
            toast("用户已删除", "success");
            loadAdminUsers();
        } catch (err) {
            toast(err.message, "error");
        }
    };

    // ============================================================
    //  定时任务
    // ============================================================
    var tasksData = [];

    async function loadTasks() {
        if (!["developer", "admin"].includes(state.user?.role)) {
            DOM.tasksTable.innerHTML = "<tr><td colspan='8' style='text-align:center;color:var(--text-muted);padding:24px;'>无权访问</td></tr>";
            return;
        }

        try {
            var res = await api("GET", "/tasks");
            tasksData = res.items || [];

            if (tasksData.length === 0) {
                DOM.tasksTable.innerHTML = "<tr><td colspan='8'><div class='empty-state'><div class='empty-icon'>\u23f0</div><p>暂无定时任务</p><button class='btn btn-primary btn-sm' onclick='showCreateTaskModal()'>+ 新建定时任务</button></div></td></tr>";
            } else {
                DOM.tasksTable.innerHTML = tasksData.map(renderTaskRow).join("");
            }
        } catch (err) {
            DOM.tasksTable.innerHTML = "<tr><td colspan='8' style='text-align:center;color:var(--red-400);'>" + escapeHtml(err.message) + "</td></tr>";
        }
    }

    function renderTaskRow(t) {
        var dowLabels = {
            "*": "\u6bcf\u5929",
            "0,1,2,3,4": "\u5de5\u4f5c\u65e5",
            "5,6": "\u5468\u672b",
            "0": "\u5468\u4e00",
            "1": "\u5468\u4e8c",
            "2": "\u5468\u4e09",
            "3": "\u5468\u56db",
            "4": "\u5468\u4e94",
            "5": "\u5468\u516d",
            "6": "\u5468\u65e5"
        };
        var dowLabel = dowLabels[t.cron_day_of_week] || t.cron_day_of_week;
        var timeLabel = t.cron_hour.padStart(2, "0") + ":" + t.cron_minute.padStart(2, "0");
        var enabledLabel = t.enabled ? "\u542f\u7528" : "\u7981\u7528";
        var enabledCls = t.enabled ? "badge-running" : "badge-stopped";
        var lastRun = t.last_run_at ? formatTime(t.last_run_at) : "-";
        var isOwner = state.user?.id === t.owner_id || state.user?.role === "admin";

        var actions = "";
        if (isOwner) {
            actions = "<button class='btn btn-sm' onclick='editTask(" + t.id + ")' title='\u7f16\u8f91' style='font-size:13px;'>\u270f\ufe0f \u7f16\u8f91</button> "
                + "<button class='btn btn-sm' onclick='toggleTask(" + t.id + ")' title='" + (t.enabled ? "\u7981\u7528" : "\u542f\u7528") + "' style='font-size:13px;'>" + (t.enabled ? "\u23f8" : "\u25b6") + "</button> "
                + "<button class='btn btn-sm btn-danger' onclick='deleteTask(" + t.id + ")' style='font-size:13px;'>\u2716 \u5220\u9664</button>";
        }

        return "<tr>"
            + "<td>" + t.id + "</td>"
            + "<td><code>" + escapeHtml(t.app_id) + "</code></td>"
            + "<td><strong>" + timeLabel + "</strong></td>"
            + "<td>" + escapeHtml(dowLabel) + "</td>"
            + "<td><span class='badge " + enabledCls + "'>" + enabledLabel + "</span></td>"
            + "<td>" + lastRun + "</td>"
            + "<td>" + escapeHtml(t.description || "-") + "</td>"
            + "<td class='col-actions' style='white-space:nowrap;'>" + actions + "</td>"
            + "</tr>";
    }

    // 打开创建定时任务弹窗
    // 填充小时/分钟选择器的下拉选项
    function _populateTimeSelectors() {
        var hourSel = DOM.taskHour;
        var minSel = DOM.taskMinute;
        hourSel.innerHTML = "";
        minSel.innerHTML = "";
        for (var h = 0; h < 24; h++) {
            var hh = h.toString().padStart(2, "0");
            hourSel.innerHTML += "<option value='" + hh + "'>" + hh + "</option>";
        }
        for (var m = 0; m < 60; m++) {
            var mm = m.toString().padStart(2, "0");
            minSel.innerHTML += "<option value='" + mm + "'>" + mm + "</option>";
        }
    }

    window.showCreateTaskModal = async function() {
        DOM.taskModalTitle.textContent = "\u65b0\u5efa\u5b9a\u65f6\u4efb\u52a1";
        DOM.taskForm.reset();
        DOM.taskError.textContent = "";
        document.getElementById("btn-task-save").textContent = "\u521b\u5efa";
        DOM.taskForm.dataset.mode = "create";
        DOM.taskForm.dataset.editId = "";

        // 生成小时/分钟下拉选项（0-23时, 0-59分）
        _populateTimeSelectors();

        // 加载可选的应用列表（开发者仅可见自己的应用，使用scope=market过滤）
        try {
            var apps = await api("GET", "/apps?scope=market&page_size=100");
            var sel = DOM.taskAppId;
            sel.innerHTML = "<option value=''>-- \u8bf7\u9009\u62e9 --</option>";
            if (apps.items && apps.items.length > 0) {
                (apps.items).forEach(function(a) {
                    sel.innerHTML += "<option value='" + escapeHtml(a.app_id) + "'>" + escapeHtml(a.app_id + " - " + a.name) + "</option>";
                });
            } else {
                sel.innerHTML += "<option value='' disabled>\u2014\u2014 \u6682\u65e0\u5e94\u7528\uff0c\u8bf7\u5148\u4e0a\u4f20\u2014\u2014</option>";
            }
        } catch (e) {
            DOM.taskError.textContent = "\u52a0\u8f7d\u5e94\u7528\u5217\u8868\u5931\u8d25";
        }

        DOM.taskModal.classList.remove("hidden");
    };

    // 编辑定时任务
    window.editTask = function(taskId) {
        var task = tasksData.find(function(t) { return t.id === taskId; });
        if (!task) return;

        DOM.taskModalTitle.textContent = "\u7f16\u8f91\u5b9a\u65f6\u4efb\u52a1";
        DOM.taskError.textContent = "";
        document.getElementById("btn-task-save").textContent = "\u4fdd\u5b58";
        DOM.taskForm.dataset.mode = "edit";
        DOM.taskForm.dataset.editId = taskId;

        // 填充表单
        _populateTimeSelectors();
        DOM.taskAppId.innerHTML = "<option value='" + escapeHtml(task.app_id) + "'>" + escapeHtml(task.app_id) + "</option>";
        DOM.taskAppId.value = task.app_id;
        DOM.taskAppId.disabled = true;
        DOM.taskHour.value = task.cron_hour.padStart(2, "0");
        DOM.taskMinute.value = task.cron_minute.padStart(2, "0");
        DOM.taskDow.value = task.cron_day_of_week;
        DOM.taskDesc.value = task.description || "";

        DOM.taskModal.classList.remove("hidden");
    };

    // 切换启用/禁用
    window.toggleTask = async function(taskId) {
        try {
            var res = await api("POST", "/tasks/" + taskId + "/toggle");
            toast(res.message, "success");
            loadTasks();
        } catch (err) {
            toast(err.message, "error");
        }
    };

    // 删除定时任务
    window.deleteTask = async function(taskId) {
        if (!confirm("\u786e\u5b9a\u5220\u9664\u8be5\u5b9a\u65f6\u4efb\u52a1\uff1f")) return;
        try {
            await api("DELETE", "/tasks/" + taskId);
            toast("\u5b9a\u65f6\u4efb\u52a1\u5df2\u5220\u9664", "success");
            loadTasks();
        } catch (err) {
            toast(err.message, "error");
        }
    };


    // ============================================================
    // ============================================================
//  管理员重置用户密码
// ============================================================
window.resetUserPassword = async function (userId, username) {
    if (!confirm("确定要重置用户 \"" + username + "\" 的密码吗？\n\n将自动生成16位随机密码，当前密码将失效。")) return;

    try {
        var res = await api("POST", "/admin/users/" + userId + "/reset-password");
        // Show the new password
        document.getElementById("rp-username").textContent = res.username;
        document.getElementById("rp-new-password").value = res.new_password;
        document.getElementById("rp-error").textContent = "";
        document.getElementById("reset-password-modal").classList.remove("hidden");
        toast("密码已重置: " + res.username, "success");
    } catch (err) {
        toast("重置失败: " + err.message, "error");
    }
};


// 处理管理员重置用户密码（从 data-action 委托调用）
function handleResetPassword(userId) {
    var user = adminUsersData.find(function(u) { return u.id === userId; });
    var username = user ? user.username : ('#' + userId);
    // 将确认和重置逻辑委托给 resetUserPassword
    resetUserPassword(userId, username);
}

function closeResetPwdModal() {
    document.getElementById("reset-password-modal").classList.add("hidden");
}
document.getElementById("btn-rp-close").addEventListener("click", closeResetPwdModal);
document.getElementById("btn-rp-close2").addEventListener("click", closeResetPwdModal);
document.getElementById("btn-rp-copy").addEventListener("click", function() {
    var input = document.getElementById("rp-new-password");
    // 选中密码文本
    input.select();
    input.setSelectionRange(0, 99999);
    // 尝试现代 clipboard API
    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(input.value).then(function() {
            toast("密码已复制到剪贴板", "success");
        }).catch(function() {
            // 降级方案：使用 execCommand
            try {
                document.execCommand("copy");
                toast("密码已复制", "success");
            } catch (e) {
                // 最坏情况：提示用户手动复制
                toast("请手动复制密码", "error");
            }
        });
    } else {
        // 降级方案：直接使用 execCommand
        try {
            document.execCommand("copy");
            toast("密码已复制", "success");
        } catch (e) {
            toast("请手动复制密码", "error");
        }
    }
});
// Close modal when clicking overlay
document.getElementById("reset-password-modal").addEventListener("click", function(e) {
    if (e.target === this) closeResetPwdModal();
});
function formatTime(iso) {
        if (!iso) return "-";
        try {
            const d = new Date(iso);
            return d.toLocaleString("zh-CN", {
                year: "numeric", month: "2-digit", day: "2-digit",
                hour: "2-digit", minute: "2-digit", second: "2-digit",
            });
        } catch {
            return iso;
        }
    }

    function escapeHtml(str) {
        if (!str) return "";
        const div = document.createElement("div");
        div.textContent = str;
        return div.innerHTML;
    }

    // ============================================================
    //  修改密码弹窗
    // ============================================================
    function showChangePasswordModal(forced) {
        var modal = document.getElementById("change-password-modal");
        if (modal) {
            modal.classList.remove("hidden");
            document.getElementById("cp-old").value = "";
            document.getElementById("cp-new").value = "";
            document.getElementById("cp-confirm").value = "";
            document.getElementById("cp-error").textContent = "";
            // forced mode: show warning + no cancel; voluntary mode: hide warning + show cancel
            var warning = document.getElementById("cp-warning");
            var cancelRow = document.getElementById("cp-cancel-row");
            if (forced) {
                warning.classList.remove("hidden");
                if (cancelRow) cancelRow.classList.add("hidden");
            } else {
                warning.classList.add("hidden");
                if (cancelRow) cancelRow.classList.remove("hidden");
            }
        }
    }

    function handleChangePassword(e) {
        e.preventDefault();
        var oldPwd = document.getElementById("cp-old").value;
        var newPwd = document.getElementById("cp-new").value;
        var confirmPwd = document.getElementById("cp-confirm").value;
        var errEl = document.getElementById("cp-error");

        if (!oldPwd || !newPwd || !confirmPwd) {
            errEl.textContent = "请填写所有字段";
            return;
        }
        if (newPwd.length < 6) {
            errEl.textContent = "新密码至少 6 位";
            return;
        }
        if (newPwd !== confirmPwd) {
            errEl.textContent = "两次输入的新密码不一致";
            return;
        }

        api("POST", "/auth/change-password", { old_password: oldPwd, new_password: newPwd })
            .then(function(res) {
                // 更新 token 和用户状态
                state.token = res.access_token;
                state.user = res.user;
                localStorage.setItem("token", state.token);
                localStorage.setItem("user", JSON.stringify(res.user));
                document.getElementById("change-password-modal").classList.add("hidden");
                toast("密码修改成功", "success");
            })
            .catch(function(err) {
                errEl.textContent = err.message;
            });
    }

    // ============================================================
    //  事件绑定
    // ============================================================

    // 导航
    DOM.navItems.forEach((item) => {
        item.addEventListener("click", (e) => {
            e.preventDefault();
            const page = item.dataset.page;
            if (page) navigate(page);
        });
    });

    // 密码修改弹窗
    var cpForm = document.getElementById("change-password-form");
    if (cpForm) cpForm.addEventListener("submit", handleChangePassword);

    // 事件委托：处理 data-action 属性的点击事件（替代内联 onclick，防止 XSS）
    document.addEventListener("click", function(e) {
        var btn = e.target.closest("[data-action]");
        if (!btn) return;
        var action = btn.dataset.action;
        var appId = btn.dataset.appid;

        switch (action) {
            case "start":
            case "stop":
            case "restart":
                actionApp(appId, action, btn);
                break;
            case "delete":
                actionApp(appId, "delete", btn);
                break;
            case "detail":
            case "card-detail":
                navigate("detail", { appId: appId });
                break;
            case "reset-pwd":
                var uid = parseInt(btn.dataset.uid);
                if (uid) handleResetPassword(uid);
                break;
            case "visit":
                var port = btn.dataset.port || 5000;
                var baseUrl = window.location.protocol + "//" + window.location.hostname + ":" + port;
                window.open(baseUrl, "_blank");
                break;
            case "upgrade-apply":
                applyUpgrade();
                break;
            case "upgrade-cancel":
                cancelPending();
                break;
            case "upgrade-rollback":
                rollbackBackup(btn.dataset.filename);
                break;
        }
    });

    // 用户设置下拉菜单
    var userSettingsBtn = document.getElementById("btn-user-settings");
    var userDropdown = document.getElementById("user-dropdown");

    if (userSettingsBtn && userDropdown) {
        userSettingsBtn.addEventListener("click", function(e) {
            e.stopPropagation();
            userDropdown.classList.toggle("hidden");
        });

        // 修改密码
        var dropdownChangePwd = document.getElementById("dropdown-change-pwd");
        if (dropdownChangePwd) {
            dropdownChangePwd.addEventListener("click", function() {
                userDropdown.classList.add("hidden");
                showChangePasswordModal(false);
            });
        }

        // 退出登录（下拉菜单版）
        var dropdownLogout = document.getElementById("dropdown-logout");
        if (dropdownLogout) {
            dropdownLogout.addEventListener("click", function() {
                userDropdown.classList.add("hidden");
                logout();
            });
        }

        // 点击其他地方关闭下拉菜单
        document.addEventListener("click", function() {
            userDropdown.classList.add("hidden");
        });
    }

    // 修改密码弹窗 - 关闭 & 取消
    var cpModalClose = document.getElementById("cp-modal-close");
    if (cpModalClose) {
        cpModalClose.addEventListener("click", function() {
            document.getElementById("change-password-modal").classList.add("hidden");
        });
    }
    var btnCancelChangePwd = document.getElementById("btn-cancel-change-pwd");
    if (btnCancelChangePwd) {
        btnCancelChangePwd.addEventListener("click", function() {
            document.getElementById("change-password-modal").classList.add("hidden");
        });
    }
    // 点击遮罩关闭修改密码弹窗
    document.getElementById("change-password-modal").addEventListener("click", function(e) {
        if (e.target === this) this.classList.add("hidden");
    });

    // 认证
    DOM.loginForm.addEventListener("submit", handleLogin);
    DOM.registerForm.addEventListener("submit", handleRegister);

    DOM.tabs.forEach((tab) => {
        tab.addEventListener("click", () => {
            DOM.tabs.forEach((t) => t.classList.remove("active"));
            tab.classList.add("active");
            const target = tab.dataset.tab;
            DOM.loginForm.classList.toggle("active", target === "login");
            DOM.registerForm.classList.toggle("active", target === "register");
            DOM.loginError.textContent = "";
            DOM.regError.textContent = "";
        });
    });

    DOM.btnLogout.addEventListener("click", logout);

    // 搜索
    DOM.btnSearch.addEventListener("click", () => loadMarket(1));
    DOM.marketSearch.addEventListener("keyup", (e) => {
        if (e.key === "Enter") loadMarket(1);
    });

    // 详情
    DOM.btnBackMarket.addEventListener("click", () => navigate("market"));
    DOM.btnRefreshLogs.addEventListener("click", function() {
        if (state.currentAppId) loadLogs(state.currentAppId);
    });
    DOM.btnClearLogs.addEventListener("click", function() {
        if (state.currentAppId) {
            DOM.logOutput.innerHTML = "<code>暂无日志</code>";
        }
    });
    DOM.btnScan.addEventListener("click", () => {
        if (state.currentAppId) scanApp(state.currentAppId);
    });

    // 创建用户
    DOM.btnCreateUser.addEventListener("click", () => {
        DOM.createUserModal.classList.remove("hidden");
        DOM.cuUsername.value = "";
        DOM.cuPassword.value = "";
        DOM.cuDisplay.value = "";
        DOM.cuError.textContent = "";
    });

    function closeCreateUserModal() {
        DOM.createUserModal.classList.add("hidden");
    }
    DOM.btnCancelCreate.addEventListener("click", closeCreateUserModal);
    if (DOM.btnModalClose) DOM.btnModalClose.addEventListener("click", closeCreateUserModal);

    // 新建定时任务按钮
    DOM.btnCreateTask.addEventListener("click", function() {
        window.showCreateTaskModal();
    });

    // 定时任务 - 弹窗关闭
    function closeTaskModal() {
        DOM.taskModal.classList.add("hidden");
        DOM.taskAppId.disabled = false;
    }
    DOM.btnTaskModalClose.addEventListener("click", closeTaskModal);
    DOM.btnTaskCancel.addEventListener("click", closeTaskModal);
    DOM.taskModal.addEventListener("click", function(e) {
        if (e.target === this) closeTaskModal();
    });

    // 定时任务 - 表单提交
    DOM.taskForm.addEventListener("submit", async function(e) {
        e.preventDefault();
        var mode = DOM.taskForm.dataset.mode || "create";
        var appId = DOM.taskAppId.value;
        var hour = DOM.taskHour.value;
        var minute = DOM.taskMinute.value;
        var dow = DOM.taskDow.value;
        var desc = DOM.taskDesc.value.trim();

        if (!appId) {
            DOM.taskError.textContent = "请选择应用";
            return;
        }

        var data = {
            app_id: appId,
            cron_hour: hour,
            cron_minute: minute,
            cron_day_of_week: dow,
            description: desc,
        };

        try {
            if (mode === "create") {
                var res = await api("POST", "/tasks", data);
                toast("定时任务已创建", "success");
            } else {
                var editId = DOM.taskForm.dataset.editId;
                var res = await api("PUT", "/tasks/" + editId, data);
                toast("定时任务已更新", "success");
            }
            closeTaskModal();
            loadTasks();
        } catch (err) {
            DOM.taskError.textContent = err.message;
        }
    });

    // 用户搜索（实时过滤）
    if (DOM.adminUserSearch) {
        var searchTimer = null;
        DOM.adminUserSearch.addEventListener("input", function() {
            clearTimeout(searchTimer);
            searchTimer = setTimeout(function() { loadAdminUsers(); }, 300);
        });
    }

    DOM.createUserForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const username = DOM.cuUsername.value.trim();
        const password = DOM.cuPassword.value;
        const display = DOM.cuDisplay.value.trim() || username;
        const role = DOM.cuRole.value;
        if (!username || !password) return;

        try {
            const res = await api("POST", "/admin/users", {
                username, password, display_name: display, role,
            });
            toast("用户创建成功: " + username, "success");
            DOM.createUserModal.classList.add("hidden");
            loadAdminUsers();
        } catch (err) {
            DOM.cuError.textContent = err.message;
        }
    });


    // ============================================================
    //  初始化
    // ============================================================
    async function init() {
        // 恢复登录状态
        const savedUser = localStorage.getItem("user");
        if (state.token && savedUser) {
            try {
                state.user = JSON.parse(savedUser);
                // 验证 token 有效性
                const me = await api("GET", "/auth/me");
                state.user = me.user;
                localStorage.setItem("user", JSON.stringify(me.user));
                hideLogin();

                // 检测是否需要修改密码
                if (me.require_password_change) {
                    showChangePasswordModal(true);
                }
            } catch (err) {
                // 如果是密码修改拦截，不清除登录状态
                if (err.message && err.message.includes("修改默认密码")) {
                    state.user = JSON.parse(savedUser);
                    hideLogin();
                    showChangePasswordModal(true);
                } else {
                    // token 失效，清除
                    state.token = null;
                    state.user = null;
                    localStorage.removeItem("token");
                    localStorage.removeItem("user");
                    showLogin();
                }
            }
        } else {
            showLogin();
        }

        updateUserUI();
        updateNav();
        navigate("dashboard");
    }


    // ============================================================
    //  侧边栏时钟实时更新
    // ============================================================
    function _updateClock() {
        var now = new Date();
        var hh = now.getHours().toString().padStart(2, "0");
        var mm = now.getMinutes().toString().padStart(2, "0");
        var ss = now.getSeconds().toString().padStart(2, "0");
        document.getElementById("clock-time").textContent = hh + ":" + mm + ":" + ss;
        var year = now.getFullYear();
        var month = (now.getMonth() + 1).toString().padStart(2, "0");
        var day = now.getDate().toString().padStart(2, "0");
        var weekdays = ["日", "一", "二", "三", "四", "五", "六"];
        var wd = weekdays[now.getDay()];
        document.getElementById("clock-date").textContent = year + "年" + month + "月" + day + "日 星期" + wd;
    }
    // 每秒更新一次时钟
    _updateClock();
    setInterval(_updateClock, 1000);
    // 绑定平台升级页面交互
    bindUpgradeUI();
    init();
})();
