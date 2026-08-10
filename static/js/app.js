/**

    // 取消上传按钮
    if (DOM.uploadCancelBtn) {
        DOM.uploadCancelBtn.addEventListener("click", function() {
            if (window._currentUploadXhr) {
                window._currentUploadXhr.abort();
                DOM.uploadCancelBtn.classList.add("hidden");
                DOM.uploadStatus.textContent = "\u4e0a\u4f20\u5df2\u53d6\u6d88";
                DOM.uploadProgressBar.style.width = "0%";
                if (DOM.uploadPercent) DOM.uploadPercent.textContent = "0%";
                uploadFile = null;
            }
        });
    }

    // 上传记录筛选
    // 上传记录搜索（300ms 防抖）
    var _uploadSearchTimer = null;
    if (DOM.uploadFilterInput) {
        DOM.uploadFilterInput.addEventListener("input", function() {
            clearTimeout(_uploadSearchTimer);
            var val = this.value.trim();
            _uploadSearchTimer = setTimeout(function() {
                loadUploadHistory(val);
            }, 300);
        });
    }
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

        navAdminLogs: $("#nav-admin-logs"),
        navAdminUpgrade: $("#nav-admin-upgrade"),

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
        pageAdminUpgrade: $("#page-admin-upgrade"),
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
        uploadCancelBtn: $("#upload-cancel-btn"),
        uploadFilterInput: $("#upload-filter-input"),
        uploadHistoryList: $("#upload-history-list"),
        upgradeHistoryTable: $("#upgrade-history-table tbody"),
        upgradeUploadZone: $("#upgrade-upload-zone"),
        upgradeFileInput: $("#upgrade-file-input"),
        upgradeVersion: $("#upgrade-version"),
        upgradeDesc: $("#upgrade-description"),
        upgradeFileInfo: $("#upgrade-file-info"),
        upgradeUploadStatus: $("#upgrade-upload-status"),
        btnSelectUpgrade: $("#btn-select-upgrade"),
        btnUploadUpgrade: $("#btn-upload-upgrade"),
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
            window._currentUploadXhr = xhr;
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
                    const _respPreview = xhr.responseText ? xhr.responseText.substring(0, 200) : "(empty)";
                    const _statusInfo = "HTTP " + xhr.status;
                    reject(new Error("服务器返回了非 JSON 响应 (" + _statusInfo + "): " + _respPreview));
                }
            };
            xhr.onerror = () => reject(new Error("网络错误"));
            xhr.onabort = () => reject(new Error("上传已取消"));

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
        var navGroupEl = document.getElementById("nav-admin-group");
        if (navGroupEl) navGroupEl.classList.toggle("hidden", role !== "admin");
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

        // Expand nav group for sub-pages
        const navGroup = document.getElementById("nav-admin-group");
        if (navGroup && (page.startsWith("admin-"))) {
            navGroup.classList.add("expanded");
        }



        state.currentPage = page;

        // 离开内存统计页时停止自动刷新
        if (memoryRefreshTimer && page !== "admin-memory") {
            clearInterval(memoryRefreshTimer);
            memoryRefreshTimer = null;
        }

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
                loadUploadHistory();
                break;
            case "admin-dashboard":
                loadAdminDashboard();
                break;
            case "admin-users":
                loadAdminUsers();
                break;
            case "tasks":
                loadTasks();
                break;
            case "admin-upgrade":
                loadUpgradeHistory();
                loadRollbackVersions();
                break;
            case "admin-logs":
                loadPlatformLogs();
                break;
            case "admin-memory":
                loadMemoryStats();
                startMemoryAutoRefresh();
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

    async function loadAdminDashboard() {
        if (state.user?.role !== "admin") return;
        try {
            var res = await api("GET", "/admin/stats");
            document.getElementById("adm-stat-users").textContent = res.total_users || "-";
            document.getElementById("adm-stat-apps").textContent = res.total_apps || "-";
            document.getElementById("adm-stat-running").textContent = res.running_apps || "-";
            document.getElementById("adm-stat-logs").textContent = res.total_logs || "-";

            // 磁盘使用率 + 进度条
            var disk = res.disk_usage || {};
            var diskEl = document.getElementById("adm-stat-disk");
            var fillEl = document.getElementById("adm-disk-fill");
            var cardEl = document.getElementById("adm-disk-card");
            if (disk.usage_pct !== undefined) {
                diskEl.textContent = disk.usage_pct + "%";
                if (fillEl) {
                    fillEl.style.width = disk.usage_pct + "%";
                    fillEl.style.background = disk.usage_pct > 85 ? "var(--red-400)" : (disk.usage_pct > 70 ? "var(--orange-400)" : "var(--green-400)");
                }
                if (cardEl) cardEl.title = "已用 " + disk.used_gb + " GB / 共 " + disk.total_gb + " GB";
            } else {
                diskEl.textContent = "-";
                if (fillEl) fillEl.style.width = "0%";
            }

            // 运行时间 + 启动时间点
            var uptimeEl = document.getElementById("adm-stat-uptime");
            var uptimeCard = document.getElementById("adm-uptime-card");
            uptimeEl.textContent = res.uptime || "-";
            if (uptimeCard && res.started_at) {
                uptimeCard.title = "启动时间点: " + res.started_at;
            }

            // 最近审计日志
            var auditEl = document.getElementById("adm-recent-audit");
            if (auditEl && res.recent_audit && res.recent_audit.length > 0) {
                auditEl.innerHTML = "<code>" + res.recent_audit.map(function(l) { return escapeHtml(l); }).join("\n") + "</code>";
            } else if (auditEl) {
                auditEl.innerHTML = "<code>暂无审计日志</code>";
            }
        } catch (err) {
            toast(err.message, "error");
        }
    }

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
                <div class="info-item"><div class="info-label">应用 ID</div><div class="info-value"><code>${escapeHtml(app.app_id)}</code></div></div>
                <div class="info-item"><div class="info-label">版本</div><div class="info-value">${escapeHtml(app.version)}</div></div>
                <div class="info-item"><div class="info-label">状态</div><div class="info-value"><span class="badge ${statusCls[app.status] || "badge-stopped"}">${escapeHtml(statusLabels[app.status] || app.status)}</span></div></div>
                <div class="info-item"><div class="info-label">内存限制</div><div class="info-value">${app.max_memory_mb} MB</div></div>
                <div class="info-item"><div class="info-label">CPU 时间预算</div><div class="info-value">${app.max_cpu_time_s || 300} 秒</div></div>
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
                    actionsHtml += `<button class="btn btn-sm" onclick="visitApp('${app.app_id}', ${app.port || 5000})">↗ 访问</button>`;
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

    // 在浏览器新标签页中打开微应用
    window.visitApp = function(appId, port) {
        var token = state.token || localStorage.getItem("token") || "";
        var baseUrl = window.location.origin + "/app/" + appId + "/";
        if (token) {
            baseUrl += "?token=" + encodeURIComponent(token);
        }
        window.open(baseUrl, "_blank");
    };


    async function loadLogs(appId) {
        try {
            const logs = await api("GET", `/apps/${appId}/logs?limit=1000`);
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
            DOM.logOutput.innerHTML = `<code style="color:var(--red-400)">加载日志失败: ${escapeHtml(err.message)}</code>`;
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

    // 当前日志视图类型: platform / audit
    var _currentLogType = "platform";

    async function loadPlatformLogs() {
        // Check which log tab is active
        var logTypeEl = document.querySelector(".log-tab.active");
        _currentLogType = logTypeEl ? logTypeEl.dataset.logType : "platform";

        if (_currentLogType === "audit") {
            try {
                var output = document.getElementById("platform-log-output");
                var info = document.getElementById("log-file-info");
                if (output) output.innerHTML = "<code>加载审计日志...</code>";

                var res = await api("GET", "/admin/audit-logs?lines=500");
                if (output) output.innerHTML = "<code>" + escapeHtml(res.content || "暂无审计日志") + "</code>";
                if (info) info.textContent = "审计日志: 共 " + (res.total_lines || 0) + " 行 | 文件: " + (res.history && res.history.length > 0 ? res.history[0].file : "audit.*.log");
                _logDataCache = res;
            } catch (err) {
                var output = document.getElementById("platform-log-output");
                if (output) output.innerHTML = "<code>加载失败: " + escapeHtml(err.message) + "</code>";
            }
            return;
        }

        try {
            const res = await api("GET", "/admin/logs?lines=500");
            _logDataCache = res;

           // Populate log file selector
           const select = document.getElementById("platform-log-select");
           var info = document.getElementById("log-file-info");
           if (select) {
                var today = new Date().toISOString().slice(0, 10);
                var defaultKey = 'platform.' + today + '.log';
                select.innerHTML = '<option value="' + defaultKey + '">平台日志 (' + defaultKey + ')</option>';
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

            displayLogContent(res, defaultKey);
            if (info) {
                var pl = res.platform_log || {};
                info.textContent = "运行日志: 共 " + (pl.total_lines || 0) + " 行" + (pl.shown_lines ? " (显示 " + pl.shown_lines + " 行)" : "");
            }
        } catch (err) {
            var output = document.getElementById("platform-log-output");
            if (output) output.innerHTML = "<code>加载失败: " + escapeHtml(err.message) + "</code>";
        }
    }

    function displayLogContent(logData, selectedFile) {
        var output = document.getElementById("platform-log-output");
        if (!output) return;

        if (selectedFile.startsWith("platform.") && selectedFile.endsWith(".log") && logData.platform_log) {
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
        if (files.length > 0) {
            const f = files[0];
            if (!f.name.endsWith(".zip")) {
                DOM.uploadZone.classList.add("drag-invalid");
                setTimeout(function(){ DOM.uploadZone.classList.remove("drag-invalid"); }, 600);
                toast("仅支持 ZIP 格式，已拒绝“" + f.name + "”", "error");
                return;
            }
            selectFile(f);
        }
    });

    function selectFile(file) {
        if (!file.name.endsWith(".zip")) {
            toast("仅支持 ZIP 格式", "error");
            return;
        }
        if (file.size > 100 * 1024 * 1024) {
            toast("文件大小不能超过 100MB", "error");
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
                if (DOM.uploadPercent) DOM.uploadPercent.textContent = `${pct}%`;
           });

           DOM.uploadProgressBar.style.width = "100%";
            if (DOM.uploadPercent) DOM.uploadPercent.textContent = "100%";
           DOM.uploadStatus.textContent = `上传成功: ${res.app?.name || res.message}`;
            DOM.uploadCancelBtn.classList.add("hidden");
           toast("应用上传成功", "success");
            window._uploadPage = 1; // 新记录在最前，回到第一页展示
            loadUploadHistory(window._uploadFilter || "");
           uploadFile = null;
           resetFileInput();
            setTimeout(function(){
                var el = document.getElementById("upload-history");
                if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
            }, 300);

           setTimeout(function() {
               DOM.uploadInfo.classList.add("hidden");
               DOM.uploadProgressBar.style.width = "0%";
                if (DOM.uploadPercent) DOM.uploadPercent.textContent = "0%";
           }, 3000);
        } catch (err) {
            DOM.uploadCancelBtn.classList.add("hidden");
            DOM.uploadStatus.textContent = `上传失败`;
            DOM.uploadProgressBar.style.width = "0%";
            // 如果错误信息包含换行（扫描详情），用 <pre> 显示
            if (err.message.includes("\n")) {
                const lines = err.message.split("\n");
                DOM.uploadStatus.innerHTML = "<strong>" + escapeHtml(lines[0]) + "</strong><pre style=\"margin-top:8px;font-size:12px;color:var(--red-400);background:rgba(239,68,68,0.05);padding:10px;border-radius:4px;max-height:300px;overflow-y:auto;\">" + escapeHtml(lines.slice(1).join("\n")) + "</pre>";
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
            var roleFilter = document.getElementById("admin-role-filter");
            var selectedRole = roleFilter ? roleFilter.value : "all";

            var filtered = adminUsersData;
            if (keyword) {
                filtered = filtered.filter(function(u) {
                    return u.username.toLowerCase().indexOf(keyword) !== -1 ||
                        (u.display_name || "").toLowerCase().indexOf(keyword) !== -1;
                  });
            }
            if (selectedRole !== "all") {
                filtered = filtered.filter(function(u) { return u.role === selectedRole; });
            }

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
    //  上传记录
    const UPLOAD_PAGE_SIZE = 10;

    async function loadUploadHistory(search) {
        search = search || "";
        if (search !== window._uploadFilter) {
            window._uploadPage = 1; // 搜索条件变化时回到第一页
        }
        window._uploadFilter = search;
        const page = window._uploadPage || 1;
        try {
            const url = "/apps/upload/history?page=" + page + "&page_size=" + UPLOAD_PAGE_SIZE;
            if (search) url += "&app_id=" + encodeURIComponent(search);
            const res = await api("GET", url);
            let html = "";
            if (!res.items || res.items.length === 0) {
                html = '<p style="color:var(--text-muted);font-size:13px;padding:8px 0;">暂无上传记录</p>';
            } else {
                html = '<table class="data-table"><thead><tr><th class="upload-app-id">应用ID</th><th>版本</th><th>文件名</th><th>大小</th><th class="upload-time">时间</th><th>状态</th></tr></thead><tbody>';
                res.items.forEach(function(r) {
                    const statusCls = r.status === "success" ? "badge-running" : "badge-error";
                    const statusLabel = r.status === "success" ? "成功" : (r.status === "failed" ? "失败" : r.status);
                    const fileSize = r.file_size ? (r.file_size > 1024*1024 ? (r.file_size/1024/1024).toFixed(1)+"MB" : (r.file_size/1024).toFixed(1)+"KB") : "-";
                    html += "<tr>"
                        + "<td class=\"upload-app-id\"><code>" + escapeHtml(r.app_id) + "</code></td>"
                        + "<td>" + escapeHtml(r.version) + "</td>"
                        + "<td style='max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;'>" + escapeHtml(r.file_name || "-") + "</td>"
                        + "<td>" + fileSize + "</td>"
                        + "<td class=\"upload-time\">" + formatTime(r.created_at) + "</td>"
                        + "<td><span class='badge " + statusCls + "'>" + statusLabel + "</span></td>"
                        + "</tr>";
                });
                html += "</tbody></table>";
            }
            document.getElementById("upload-history-list").innerHTML = html;
            renderUploadPagination(res.total, page);
        } catch (err) {
            document.getElementById("upload-history-list").innerHTML = '<p style="color:var(--text-muted);font-size:13px;padding:8px 0;">加载上传记录失败: ' + escapeHtml(err.message) + '</p>';
            const pag = document.getElementById("upload-history-pagination");
            if (pag) pag.innerHTML = "";
        }
    }

    function renderUploadPagination(total, currentPage) {
        const pag = document.getElementById("upload-history-pagination");
        if (!pag) return;
        const totalPages = Math.max(1, Math.ceil((total || 0) / UPLOAD_PAGE_SIZE));
        if (totalPages <= 1) {
            pag.innerHTML = "";
            return;
        }
        pag.innerHTML =
            '<div class="upload-pagination-inner">'
            + '<span class="pagination-info">共 ' + (total || 0) + ' 条，第 ' + currentPage + ' / ' + totalPages + ' 页</span>'
            + '<button class="btn btn-sm" ' + (currentPage <= 1 ? 'disabled' : '') + ' onclick="uploadHistoryPage(' + (currentPage - 1) + ')">上一页</button>'
            + '<button class="btn btn-sm" ' + (currentPage >= totalPages ? 'disabled' : '') + ' onclick="uploadHistoryPage(' + (currentPage + 1) + ')">下一页</button>'
            + '</div>';
    }

    window.uploadHistoryPage = function(page) {
        window._uploadPage = page;
        loadUploadHistory(window._uploadFilter || "");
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
//  平台升级管理
// ============================================================
var _selectedUpgradeFile = null;

async function loadUpgradeHistory() {
    if (DOM.upgradeHistoryTable) {
        DOM.upgradeHistoryTable.innerHTML = '<tr><td colspan="7" style="text-align:center;color:var(--text-muted);padding:24px;">加载中...</td></tr>';
    }
    try {
        var res = await api("GET", "/admin/upgrade/list");
        var items = res.items || [];
        if (!DOM.upgradeHistoryTable) return;
        if (items.length === 0) {
            DOM.upgradeHistoryTable.innerHTML = '<tr><td colspan="7"><div class="empty-state"><p>暂无升级记录</p></div></td></tr>';
        } else {
            DOM.upgradeHistoryTable.innerHTML = items.map(function(u, idx) {
                var statusCls = { pending: "badge-stopped", applied: "badge-running", failed: "badge-error" }[u.status] || "badge-stopped";
                var statusLabel = { pending: "待应用", applied: "已应用", failed: "失败" }[u.status] || u.status;
                var fileSize = u.file_size > 1024*1024 ? (u.file_size/1024/1024).toFixed(1)+"MB" : (u.file_size/1024).toFixed(1)+"KB";
                return '<tr>'
                    + '<td>' + (idx + 1) + '</td>'
                    + '<td><strong>' + escapeHtml(u.version) + '</strong></td>'
                    + '<td style="max-width:200px;overflow:hidden;text-overflow:ellipsis;">' + escapeHtml(u.file_name) + '</td>'
                    + '<td>' + fileSize + '</td>'
                    + '<td>' + escapeHtml(u.description || "-") + '</td>'
                    + '<td><span class="badge ' + statusCls + '">' + statusLabel + '</span></td>'
                    + '<td>' + formatTime(u.created_at) + '</td>'
                    + '</tr>';
            }).join("");
        }
    } catch (err) {
        if (DOM.upgradeHistoryTable) {
            DOM.upgradeHistoryTable.innerHTML = '<tr><td colspan="7" style="text-align:center;color:var(--red-400);">加载失败: ' + escapeHtml(err.message) + '</td></tr>';
        }
    }
}

// 版本回滚
async function loadRollbackVersions() {
    try {
        var res = await api("GET", "/admin/upgrade/rollback/versions");
        var snapshots = res.snapshots || [];
        var tbody = document.querySelector("#rollback-table tbody");
        if (!tbody) return;
        if (snapshots.length === 0) {
            tbody.innerHTML = '<tr><td colspan="4" style="text-align:center;color:var(--text-muted);padding:24px;">\u6682\u65e0\u53ef\u7528\u5feb\u7167\uff0c\u4e0a\u4f20\u5347\u7ea7\u5305\u540e\u4f1a\u81ea\u52a8\u521b\u5efa</td></tr>';
            return;
        }
        tbody.innerHTML = snapshots.map(function(s, idx) {
            var ts = s.full_timestamp || "";
            var fmtted = ts.length === 14
                ? ts.slice(0,4) + "-" + ts.slice(4,6) + "-" + ts.slice(6,8) + " " + ts.slice(8,10) + ":" + ts.slice(10,12) + ":" + ts.slice(12,14)
                : ts;
            var displayVersion = ts.length === 14
                ? escapeHtml(s.version) + "_" + ts
                : escapeHtml(s.version);
            return "<tr>"
                + "<td style='text-align:center;color:var(--text-muted);font-size:12px;'>" + (idx + 1) + "</td>"
                + "<td><strong>" + displayVersion + "</strong></td>"
                + "<td>" + fmtted + "</td>"
                + "<td>" + s.size_kb + " KB</td>"
                + '<td><button class="btn btn-sm btn-danger" onclick="handleRollback(\'' + s.file + '\')">\u21a9 \u56de\u6eda\u5230\u6b64\u7248\u672c</button></td>'
                + "</tr>";
        }).join("");
    } catch (err) {
        toast(err.message, "error");
    }
}

async function handleManualBackup() {
    var btn = document.getElementById("btn-manual-backup");
    if (btn) { btn.disabled = true; btn.textContent = "\u23f3 \u5907\u4efd\u4e2d..."; }
    try {
        var res = await api("POST", "/admin/upgrade/backup");
        toast("\u5907\u4efd\u6210\u529f: " + res.snapshot.file, "success");
        loadRollbackVersions();
    } catch (err) {
        toast("\u5907\u4efd\u5931\u8d25: " + err.message, "error");
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = "\ud83d\udcbe \u4e00\u952e\u5907\u4efd"; }
    }
}

function handleRollback(snapshotFile) {
    if (!confirm("\u786e\u5b9a\u8981\u56de\u6eda\u5230 " + snapshotFile + " \u5417\uff1f\n\n\u56de\u6eda\u5c06\u8986\u76d6\u9879\u76ee\u6587\u4ef6\uff0c\u4f46\u4e0d\u4f1a\u5f71\u54cd\u6570\u636e\u5e93\u548c\u65e5\u5fd7\u3002\n\u56de\u6eda\u524d\u4f1a\u81ea\u52a8\u5907\u4efd\u5f53\u524d\u6587\u4ef6\uff0c\u4ee5\u4fbf\u518d\u6b21\u6062\u590d\u3002")) {
        return;
    }
    var statusEl = document.getElementById("rollback-status");
    if (statusEl) statusEl.innerHTML = '<span style="color:var(--text-muted);">\u23f3 \u56de\u6eda\u4e2d\uff0c\u8bf7\u7a0d\u5019...</span>';
    api("POST", "/admin/upgrade/rollback", { file: snapshotFile })
        .then(function(res) {
            toast("\u56de\u6eda\u6210\u529f", "success");
            if (statusEl) statusEl.innerHTML = '<span style="color:var(--green-400);">\u2705 ' + escapeHtml(res.message) + ' \uff08\u53cd\u5411\u5907\u4efd: ' + res.reverse_backup + '\uff09</span>';
            setTimeout(function() {
                confirmRestart("\u5df2\u4ece\u5feb\u7167\u6062\u590d");
            }, 500);
        })
        .catch(function(err) {
            toast("\u56de\u6eda\u5931\u8d25: " + err.message, "error");
            if (statusEl) statusEl.innerHTML = '<span style="color:var(--red-400);">\u274c \u56de\u6eda\u5931\u8d25: ' + escapeHtml(err.message) + '</span>';
        });
}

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
    //  内存统计
    // ============================================================
    var memoryRefreshTimer = null;

    function startMemoryAutoRefresh() {
        if (memoryRefreshTimer) clearInterval(memoryRefreshTimer);
        memoryRefreshTimer = setInterval(function() {
            if (state.currentPage === "admin-memory") loadMemoryStats();
        }, 10000);
    }

    async function loadMemoryStats() {
        try {
            const res = await api("GET", "/admin/memory-stats");
            renderMemoryStats(res);
        } catch (err) {
            const el = document.getElementById("memory-stats-content");
            if (el) el.innerHTML = '<p style="color:var(--red-400);">加载失败: ' + escapeHtml(err.message) + '</p>';
        }
    }

    function fmtMemMB(mb) {
        if (!mb || mb <= 0) return "-";
        if (mb >= 1024) return (mb / 1024).toFixed(2) + " GB";
        return mb + " MB";
    }

    function renderMemoryStats(res) {
        const el = document.getElementById("memory-stats-content");
        if (!el) return;
        const sys = res.system || {};
        const plat = res.platform || {};
        const usedRatio = sys.total_mb > 0 ? sys.used_mb / sys.total_mb : 0;

        let html = '<div class="memory-cards">';
        html += memoryCardHtml("系统总内存", fmtMemMB(sys.total_mb), "var(--text-primary)");
        html += memoryCardHtml("系统已用", fmtMemMB(sys.used_mb), usedRatio > 0.9 ? "var(--red-400)" : "var(--text-primary)");
        html += memoryCardHtml("系统可用", fmtMemMB(sys.available_mb), "var(--green-400)");
        html += memoryCardHtml("平台进程", fmtMemMB(plat.rss_mb), "var(--text-primary)");
        html += '</div>';

        const apps = res.apps || [];
        if (apps.length === 0) {
            html += '<p style="color:var(--text-muted);margin-top:16px;">暂无微应用</p>';
        } else {
            const statusLabels = { running: "运行中", stopped: "已停止", error: "异常" };
            const statusCls = { running: "badge-running", stopped: "badge-stopped", error: "badge-error" };
            html += '<table class="data-table" style="margin-top:16px;"><thead><tr>'
                + '<th>应用</th><th>状态</th><th>PID</th><th>端口</th><th>当前内存</th><th>内存上限</th><th>占用率</th>'
                + '</tr></thead><tbody>';
            apps.forEach(function(a) {
                const pct = Math.min(100, a.usage_pct || 0);
                const pctColor = pct >= 90 ? "var(--red-400)" : (pct >= 70 ? "var(--yellow-400)" : "var(--green-400)");
                html += "<tr>"
                    + "<td><code>" + escapeHtml(a.app_id) + "</code><div style='font-size:12px;color:var(--text-muted);'>" + escapeHtml(a.name) + "</div></td>"
                    + "<td><span class='badge " + (statusCls[a.status] || "badge-stopped") + "'>" + (statusLabels[a.status] || a.status) + "</span></td>"
                    + "<td>" + (a.pid > 0 ? a.pid : "-") + "</td>"
                    + "<td>" + (a.port > 0 ? a.port : "-") + "</td>"
                    + "<td>" + fmtMemMB(a.rss_mb) + "</td>"
                    + "<td>" + fmtMemMB(a.max_memory_mb) + "</td>"
                    + "<td><div style='display:flex;align-items:center;gap:8px;min-width:120px;'><div style='flex:1;height:6px;background:var(--navy-800);border-radius:3px;'><div style='width:" + pct + "%;height:100%;background:" + pctColor + ";border-radius:3px;'></div></div><span style='font-size:12px;color:" + pctColor + ";width:44px;text-align:right;'>" + pct + "%</span></div></td>"
                    + "</tr>";
            });
            html += "</tbody></table>";
        }
        el.innerHTML = html;
    }

    function memoryCardHtml(label, value, color) {
        return '<div class="memory-card"><div class="memory-card-label">' + escapeHtml(label) + '</div>'
            + '<div class="memory-card-value" style="color:' + color + ';">' + escapeHtml(value) + '</div></div>';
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

    // 内存统计手动刷新
    var btnMemory = document.getElementById("btn-refresh-memory");
    if (btnMemory) btnMemory.addEventListener("click", loadMemoryStats);

    // 系统管理分组展开/收起（无箭头，点击父项切换）
    var adminGroup = document.getElementById("nav-admin-group");
    if (adminGroup) {
        var parent = adminGroup.querySelector(".nav-parent");
        if (parent) {
            parent.addEventListener("click", function(e) {
                e.preventDefault();
                adminGroup.classList.toggle("expanded");
            });
        }
    }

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
                var appId = btn.dataset.appid || "";
                var token = state.token || localStorage.getItem("token") || "";
                var baseUrl = window.location.origin + "/app/" + appId + "/";
                if (token) {
                    baseUrl += "?token=" + encodeURIComponent(token);
                }
                window.open(baseUrl, "_blank");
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

    // 日志标签切换（运行日志 / 审计日志）
    document.addEventListener("click", function(e) {
        var tab = e.target.closest(".log-tab");
        if (!tab) return;
        document.querySelectorAll(".log-tab").forEach(function(t) {
            t.classList.remove("active");
            t.style.background = "transparent";
            t.style.color = "var(--text-muted)";
        });
        tab.classList.add("active");
        tab.style.background = "var(--navy-600)";
        tab.style.color = "var(--text-primary)";
        loadPlatformLogs();
    });

    // 用户角色筛选
    document.addEventListener("change", function(e) {
        if (e.target.id === "admin-role-filter") {
            loadAdminUsers();
        }
    });

    // 平台升级 - 选择文件
    if (DOM.btnSelectUpgrade) {
        DOM.btnSelectUpgrade.addEventListener("click", function() {
            DOM.upgradeFileInput.click();
        });
    }
    if (DOM.upgradeFileInput) {
        DOM.upgradeFileInput.addEventListener("change", function() {
            _selectedUpgradeFile = this.files[0];
            if (_selectedUpgradeFile) {
                DOM.upgradeFileInfo.textContent = "已选择: " + _selectedUpgradeFile.name + " (" + (_selectedUpgradeFile.size/1024).toFixed(1) + "KB)";
                DOM.btnUploadUpgrade.disabled = false;
            } else {
                DOM.upgradeFileInfo.textContent = "";
                DOM.btnUploadUpgrade.disabled = true;
            }
        });
    }
    // 平台升级 - 上传
    if (DOM.btnUploadUpgrade) {
        DOM.btnUploadUpgrade.addEventListener("click", function() {
            var version = DOM.upgradeVersion.value.trim();
            var desc = DOM.upgradeDesc.value.trim();
            if (!version) { toast("请输入版本号", "error"); return; }
            if (!_selectedUpgradeFile) { toast("请选择升级包文件", "error"); return; }

            DOM.btnUploadUpgrade.disabled = true;
            DOM.btnUploadUpgrade.textContent = "⏳ 上传中...";
            DOM.upgradeUploadStatus.textContent = "上传中...";
            DOM.upgradeUploadStatus.style.color = "var(--text-muted)";

            var xhr = new XMLHttpRequest();
            xhr.open("POST", API_BASE + "/admin/upgrade/upload");
            if (state.token) xhr.setRequestHeader("Authorization", "Bearer " + state.token);

            xhr.upload.onprogress = function(e) {
                if (e.lengthComputable) {
                    var pct = Math.round((e.loaded / e.total) * 100);
                    DOM.upgradeUploadStatus.textContent = "上传中 " + pct + "%";
                }
            };

            xhr.onload = function() {
                try {
                    var body = JSON.parse(xhr.responseText);
                    if (xhr.status >= 400) {
                        throw new Error(body.detail || "上传失败");
                    }
                    toast("升级包上传成功: v" + version, "success");
                    DOM.upgradeUploadStatus.textContent = "上传成功";
                    DOM.upgradeUploadStatus.style.color = "var(--green-400)";
                    DOM.upgradeVersion.value = "";
                    DOM.upgradeDesc.value = "";
                    DOM.upgradeFileInfo.textContent = "";
                    _selectedUpgradeFile = null;
                    DOM.upgradeFileInput.value = "";
                    DOM.upgradeFileInfo.textContent = "";
                    DOM.btnUploadUpgrade.disabled = true;
                    loadUpgradeHistory();
                    loadRollbackVersions();
                    setTimeout(function() {
                        confirmRestart("\u5347\u7ea7\u5305\u5df2\u5e94\u7528");
                    }, 500);
                } catch(e) {
                    toast(e.message, "error");
                    DOM.upgradeUploadStatus.textContent = "上传失败: " + e.message;
                    DOM.upgradeUploadStatus.style.color = "var(--red-400)";
                }
                DOM.btnUploadUpgrade.textContent = "⬆ 上传";
            };
            xhr.onerror = function() {
                toast("网络错误", "error");
                DOM.btnUploadUpgrade.disabled = false;
                DOM.btnUploadUpgrade.textContent = "⬆ 上传";
            };

            var fd = new FormData();
            fd.append("file", _selectedUpgradeFile);
            fd.append("version", version);
            fd.append("description", desc);
            xhr.send(fd);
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
    // 暴露回滚函数到全局（供 onclick 调用）
    window.loadRollbackVersions = loadRollbackVersions;
    window.handleManualBackup = handleManualBackup;
    window.handleRollback = handleRollback;

    // 重启服务确认弹窗
    window.confirmRestart = function(message) {
        if (confirm(message + "\n\n\u662f\u5426\u7acb\u5373\u91cd\u542f\u670d\u52a1\uff1f")) {
            api("POST", "/admin/restart")
                .then(function(res) { toast(res.message, "info"); })
                .catch(function(err) { toast("\u91cd\u542f\u5931\u8d25: " + err.message, "error"); });
        }
    };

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
    init();
})();

// 15分钟无操作自动登出
(function() {
    var INACTIVITY_TIMEOUT = 15 * 60 * 1000;
    var _inactivityTimer = null;

    function resetInactivityTimer() {
        if (_inactivityTimer) clearTimeout(_inactivityTimer);
        if (!state.token) return;
        _inactivityTimer = setTimeout(function() {
            state.token = null;
            state.user = null;
            localStorage.removeItem("token");
            localStorage.removeItem("user");
            document.querySelectorAll(".page").forEach(function(p) { p.classList.remove("active"); });
            document.querySelectorAll(".nav-item").forEach(function(n) { n.classList.remove("active"); });
            var loginModal = document.getElementById("login-modal");
            if (loginModal) loginModal.classList.remove("hidden");
            var loginError = document.getElementById("login-error");
            if (loginError) loginError.textContent = "\u957f\u65f6\u95f4\u672a\u64cd\u4f5c\uff0c\u8bf7\u91cd\u65b0\u767b\u5f55";
        }, INACTIVITY_TIMEOUT);
    }

    var events = ["mousedown", "mousemove", "keydown", "scroll", "touchstart", "click"];
    events.forEach(function(evt) {
        document.addEventListener(evt, resetInactivityTimer, { passive: true });
    });
    resetInactivityTimer();
})();
