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
        token: null,
        user: null,
        sessionId: null,
        currentPage: "dashboard",
        navigationGeneration: 0,
        marketPage: 1,
        currentAppId: null,
        marketFilter: "all",
        marketView: "card",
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
        marketViewButtons: $$(".market-view-btn"),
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
        detailRuntime: $("#detail-runtime"),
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

    async function api(method, path, data, signal, token = state.token) {
        const generation = state.navigationGeneration;
        const user = state.user;
        const headers = { "Content-Type": "application/json" };
        if (token) headers["Authorization"] = `Bearer ${token}`;

        const opts = { method, headers, signal };
        if (data && method !== "GET") opts.body = JSON.stringify(data);

        const res = await fetch(`${API_BASE}${path}`, opts);
        const body = await res.json().catch(() => ({}));

        if (!res.ok) {
            if (res.status === 401 && token && token === state.token && user && user === state.user) {
                const rejected = {token, user, sessionId: state.sessionId};
                rejectedSession = rejected;
                clearSession();
                invalidateUnauthorizedSession(rejected);
            }
            // 检测密码修改拦截（后端返回 X-Require-Password-Change 头）
            if (res.status === 403 && res.headers.get("X-Require-Password-Change")) {
                if (!signal?.aborted && user && user === state.user && token === state.token &&
                    generation === state.navigationGeneration && !passwordChangePending) {
                    showChangePasswordModal(true);
                }
                throw Object.assign(new Error("请先修改默认密码后再使用平台"), {status: 403});
            }
            const msg =
                typeof body.detail === "string"
                    ? body.detail
                    : body.detail?.message || `请求失败 (${res.status})`;
            throw Object.assign(new Error(msg), {status: res.status});
        }
        return body;
    }

    async function apiUpload(path, file, onProgress, fields = {}) {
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
                    reject(new Error("服务器未返回有效响应 (HTTP " + xhr.status + ")"));
                }
            };
            xhr.onerror = () => reject(new Error("网络错误"));
            xhr.onabort = () => reject(new Error("上传已取消"));

            const fd = new FormData();
            fd.append("file", file);
            Object.entries(fields).forEach(([key, value]) => fd.append(key, value));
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
    function applyRegistrationVisibility(enabled) {
        const tab = $('#auth-register-tab');
        tab.hidden = !enabled;
        DOM.registerForm.hidden = !enabled;
        if (!enabled) {
            tab.classList.remove('active');
            DOM.registerForm.classList.remove('active');
            $('#auth-login-tab').classList.add('active');
            DOM.loginForm.classList.add('active');
        }
    }

    let registrationVisibilityVersion = 0;

    async function refreshRegistrationVisibility() {
        const version = ++registrationVisibilityVersion;
        try {
            const {enabled} = await api('GET', '/auth/registration', null, undefined, null);
            if (version === registrationVisibilityVersion && typeof enabled === 'boolean') {
                applyRegistrationVisibility(enabled);
            }
        } catch { /* The server-rendered setting remains valid if the request fails. */ }
    }

    function showLogin() {
        clearCredentialForms();
        DOM.loginModal.classList.remove("hidden");
        refreshRegistrationVisibility();
    }

    function hideLogin() {
        clearCredentialForms();
        DOM.loginModal.classList.add("hidden");
    }

    function newSessionId() {
        return Array.from(crypto.getRandomValues(new Uint32Array(4)), part => part.toString(16).padStart(8, "0")).join("");
    }

    async function withCredentialLock(operation) {
        // Web Locks serializes cooperating tabs. Older browsers still compare storage ownership at each write.
        const locks = globalThis.navigator?.locks;
        if (locks) return locks.request("mc-credentials", () => operation(true));
        return operation(false);
    }

    const TAB_LOGOUT_KEY = "mc-explicit-logout";
    let explicitLogoutLocked = false;

    function tabLogoutLocked() {
        if (explicitLogoutLocked) return true;
        try { return sessionStorage.getItem(TAB_LOGOUT_KEY) === "1"; }
        catch { return false; }
    }

    function setTabLogoutLock(locked) {
        explicitLogoutLocked = locked;
        try {
            if (locked) sessionStorage.setItem(TAB_LOGOUT_KEY, "1");
            else sessionStorage.removeItem(TAB_LOGOUT_KEY);
        } catch { /* The in-memory session is still cleared even when tab storage is unavailable. */ }
    }

    function saveAuthenticatedUser(token, user) {
        const now = Date.now();
        const sessionId = newSessionId();
        const values = {
            user: JSON.stringify({...user, _mcSession: sessionId}),
            [ACTIVITY_KEY]: JSON.stringify({userId: user.id, time: now}),
            token,
        };
        const before = {}, expected = {}, written = [];
        const ownsPair = () => localStorage.getItem("user") === expected.user && localStorage.getItem("token") === expected.token;
        try {
            for (const key of Object.keys(values)) before[key] = localStorage.getItem(key);
            Object.assign(expected, before);
            for (const [key, value] of Object.entries(values)) {
                if (!ownsPair()) throw new Error("登录状态已变更");
                localStorage.setItem(key, value);
                written.push(key);
                expected[key] = value;
            }
            if (!ownsPair()) throw new Error("登录状态已变更");
        } catch {
            clearSession();
            try {
                for (const key of written.reverse()) {
                    if (!ownsPair()) break;
                    if (localStorage.getItem(key) !== values[key]) continue;
                    if (before[key] == null) localStorage.removeItem(key);
                    else localStorage.setItem(key, before[key]);
                    expected[key] = before[key];
                }
            } catch { /* A read-only store may also refuse rollback. The document stays locked. */ }
            rejectedSession = storedSession() || {token, user};
            DOM.loginError.textContent = "无法保存登录状态，请检查浏览器存储后重新登录";
            return false;
        }
        adoptAuthenticatedUser(token, user, sessionId);
        setTabLogoutLock(false);
        lastActivity = lastPublishedActivity = now;
        resetInactivityTimer();
        return true;
    }

    function adoptAuthenticatedUser(token, user, sessionId) {
        cancelPasswordChange();
        state.token = token;
        state.user = user;
        state.sessionId = sessionId;
        pendingRestore = null;
        rejectedSession = null;
    }

    function clearCredentialForms() {
        DOM.loginForm.reset();
        DOM.registerForm.reset();
        DOM.loginError.textContent = "";
        DOM.regError.textContent = "";
        closeCreateUserModal();
        closeChangePasswordModal();
        closeResetPwdModal();
    }

    function storedSession() {
        try {
            const session = readStoredCredentials();
            return session && !logoutRequested(session.sessionId) ? session : null;
        } catch {
            return null;
        }
    }

    function readStoredCredentials() {
        const token = localStorage.getItem("token");
        if (!token) return null;
        const user = JSON.parse(localStorage.getItem("user"));
        if (user?.id == null) return null;
        return {token, user, sessionId: user._mcSession || "legacy-" + user.id};
    }

    function logoutRequested(sessionId) {
        const key = logoutMarker(sessionId);
        return localStorage.getItem(key) || (typeof sessionStorage !== "undefined" && sessionStorage.getItem(key));
    }

    function matchesSession(session, token, user, sessionId) {
        return !!session && session.token === token && session.user.id === user?.id &&
            (sessionId == null || session.sessionId === sessionId);
    }

    function logoutMarker(sessionId) {
        return "mc-logout-" + sessionId;
    }

    function markSharedLogout(session) {
        const key = logoutMarker(session.sessionId);
        try {
            localStorage.setItem(key, String(Date.now()));
            return !!localStorage.getItem(key);
        } catch { return false; }
    }

    function sharedLogoutRequested(sessionId) {
        try { return !!localStorage.getItem(logoutMarker(sessionId)); }
        catch { return false; }
    }

    function removeStoredCredentials(session) {
        try {
            const token = localStorage.getItem("token");
            const rawUser = localStorage.getItem("user");
            const user = JSON.parse(rawUser || "null");
            if (token !== session.token || user?.id !== session.user.id ||
                (user._mcSession || "legacy-" + user.id) !== session.sessionId) return true;
            const activity = localStorage.getItem(ACTIVITY_KEY);
            if (localStorage.getItem("token") !== token || localStorage.getItem("user") !== rawUser) return false;
            localStorage.removeItem("token");
            if (localStorage.getItem("token") === token && localStorage.getItem("user") === rawUser) return false;
            if (!localStorage.getItem("token") && localStorage.getItem("user") === rawUser)
                localStorage.removeItem("user");
            if (!localStorage.getItem("token") && !localStorage.getItem("user") &&
                localStorage.getItem(ACTIVITY_KEY) === activity && JSON.parse(activity || "null")?.userId === user.id)
                localStorage.removeItem(ACTIVITY_KEY);
            return true;
        } catch { return false; }
    }

    let authAttempt = 0;
    let pendingRestore = null;
    let rejectedSession = null;

    function reconcileSession() {
        if (tabLogoutLocked()) return false;
        const session = storedSession();
        if (matchesSession(session, state.token, state.user, state.sessionId)) return true;
        if (!session && !state.token && !pendingRestore) return false;
        if (pendingRestore && matchesSession(session, pendingRestore.token, pendingRestore.user, pendingRestore.sessionId)) return false;
        if (rejectedSession && matchesSession(session, rejectedSession.token, rejectedSession.user, rejectedSession.sessionId)) return false;

        // 同一令牌不能同时代表两个账号。等待其他标签页完成写入或重新登录。
        if (session && state.user && session.token === state.token && session.user.id !== state.user.id)
            rejectedSession = session;
        clearSession();
        if (session && !matchesSession(session, rejectedSession?.token, rejectedSession?.user, rejectedSession?.sessionId)) init(session);
        return false;
    }

    async function handleLogin(e) {
        e.preventDefault();
        const username = $("#login-username").value.trim();
        const password = $("#login-password").value;
        if (!username || !password) return;

        const attempt = ++authAttempt;
        try {
            const res = await api("POST", "/auth/login", { username, password });
            if (attempt !== authAttempt) return;
            if (!await withCredentialLock(() => attempt === authAttempt && saveAuthenticatedUser(res.access_token, res.user))) return;
            if (attempt !== authAttempt || state.user !== res.user) return;
            hideLogin();
            updateUserUI();
            updateNav();
            toast(`欢迎回来，${state.user.display_name || state.user.username}`, "success");
            navigate("dashboard");

            // 首次登录强制修改密码
            if (res.require_password_change) {
                showChangePasswordModal(true);
            }
        } catch (err) {
            if (attempt !== authAttempt) return;
            DOM.loginError.textContent = err.message;
        }
    }

    async function handleRegister(e) {
        e.preventDefault();
        if (DOM.registerForm.hidden) return;
        const username = $("#reg-username").value.trim();
        const password = $("#reg-password").value;
        const display = $("#reg-display").value.trim();

        if (!username || !password) return;

        const attempt = ++authAttempt;
        try {
            const res = await api("POST", "/auth/register", {
                username,
                password,
                display_name: display || username,
                role: "user",
            });
            if (attempt !== authAttempt) return;
            if (!await withCredentialLock(() => attempt === authAttempt && saveAuthenticatedUser(res.access_token, res.user))) return;
            if (attempt !== authAttempt || state.user !== res.user) return;
            hideLogin();
            updateUserUI();
            updateNav();
            toast("注册成功", "success");
            navigate("dashboard");
        } catch (err) {
            if (attempt !== authAttempt) return;
            DOM.regError.textContent = err.message;
        }
    }

    async function logout() {
        const session = pendingRestore || (state.token ? {token:state.token, user:state.user, sessionId:state.sessionId} : rejectedSession);
        if (logout.pending) return;
        const returnPage = state.currentPage;
        if (session?.token && session.user && session.sessionId && !String(session.sessionId).startsWith('legacy-')) {
            logout.pending = true;
            // Scrub the document immediately, but keep browser credentials until
            // the server confirms revocation. A transient failure can restore them.
            setTabLogoutLock(true);
            clearSession();
            try {
                await api('POST', '/auth/logout', null, undefined, session.token);
            } catch (err) {
                if (err.status !== 401) {
                    if (matchesSession(storedSession(), session.token, session.user, session.sessionId)) {
                        adoptAuthenticatedUser(session.token, session.user, session.sessionId);
                        setTabLogoutLock(false); hideLogin(); updateUserUI(); updateNav(); navigate(returnPage || 'dashboard');
                    }
                    toast('服务器退出失败：' + err.message + '。登录状态已保留，请重试。', 'error');
                    return;
                }
            } finally { logout.pending = false; }
        } else {
            setTabLogoutLock(true);
            clearSession();
        }
        if (!session?.token || !session.user) return;
        rejectedSession = session;
        const key = logoutMarker(session.sessionId);
        const sharedRevoked = markSharedLogout(session);
        try { sessionStorage.setItem(key, "1"); } catch { /* Session storage is an independent fallback on reload. */ }
        await finishLogout(session, sharedRevoked);
    }

    async function finishLogout(session, sharedRevoked = sharedLogoutRequested(session.sessionId)) {
        // Without Web Locks a compare-then-remove sequence can delete a newer login from another tab.
        // The exact-session tombstone is authoritative; physical cleanup is only safe while holding the lock.
        const confirmed = await withCredentialLock(exclusive => {
            if (exclusive) return removeStoredCredentials(session);
            return sharedRevoked;
        }).catch(() => false);
        if (state.token || rejectedSession !== session) return;
        if (!confirmed) {
            if (DOM.loginError) DOM.loginError.textContent = "本页已锁定，无法确认其他标签页已退出。请检查浏览器存储后刷新重试。共用设备请清除本站数据。";
            return;
        }
        toast("已退出登录", "info");
    }

    function clearSession() {
        authAttempt++;
        pendingRestore = null;
        clearTimeout(_inactivityTimer);
        lastActivity = 0;
        cancelPasswordChange();
        state.token = null;
        state.user = null;
        state.sessionId = null;
        if (typeof closeSessionDialog === 'function') closeSessionDialog();
        if (typeof closeAdminSessionDialog === 'function') closeAdminSessionDialog();
        if (typeof policyRequestVersion !== 'undefined') policyRequestVersion++;
        if (typeof policyController !== 'undefined') { policyController?.abort(); policyController=null; }
        navigate("dashboard");
        updateUserUI();
        updateNav();
        showLogin();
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
        // 应用市场: 所有登录用户按有效权限查看应用
        var navMarket = document.getElementById("nav-market");
        if (navMarket) navMarket.classList.toggle("hidden", role === "guest");
        // 上传应用: developer / admin
        DOM.navUpload.classList.toggle("hidden", !["developer", "admin"].includes(role));
        // 定时任务: developer / admin
        DOM.navTasks.classList.toggle("hidden", !["developer", "admin"].includes(role));
        const reportNav = document.getElementById("nav-reports");
        if (reportNav) {
            reportNav.classList.add("hidden");
            if (state.token && role !== "guest") {
                const checkedToken = state.token;
                api("GET", "/reports/access").then(result => {
                    if (state.token === checkedToken) reportNav.classList.toggle("hidden", !result.allowed);
                }).catch(() => {});
            }
        }
        const managedNav = document.getElementById('nav-managed-apis');
        if (managedNav) {
            managedNav.classList.add('hidden');
            if (role === 'admin' || role === 'developer') managedNav.classList.remove('hidden');
            else if (state.token && role === 'user') {
                const checkedToken = state.token;
                api('GET', '/managed/access').then(result => {
                    if (state.token === checkedToken) managedNav.classList.toggle('hidden', !result.allowed);
                }).catch(() => {});
            }
        }
        // 系统管理: admin only
        var navGroupEl = document.getElementById("nav-admin-group");
        if (navGroupEl) navGroupEl.classList.toggle("hidden", role !== "admin");
    }

    // ============================================================
    //  路由 / 页面切换
    // ============================================================
    const pendingLaunchWindows = new Set();

    function currentView() {
        const generation = state.navigationGeneration;
        const token = state.token;
        const userId = state.user?.id;
        return () => generation === state.navigationGeneration && !!token
            && state.token === token && state.user?.id === userId;
    }

    const detailTabGroups = {
        main: {info:'app-info-panel', preflight:'app-preflight-panel', policy:'app-policy-panel'},
        secondary: {env:'app-env-panel', config:'app-config-panel', logs:'app-logs-panel', scan:'app-scan-panel'},
    };
    const detailTabSelection = {main:'info', secondary:'env'};
    function setDetailTab(group, selected) {
        const panels = detailTabGroups[group];
        if (!panels || !panels[selected] || $(`#detail-tab-${selected}`).hidden) return;
        detailTabSelection[group] = selected;
        for (const [name, id] of Object.entries(panels)) {
            const button = $(`#detail-tab-${name}`);
            const active = name === selected && !button.hidden;
            button.setAttribute('aria-selected', String(active));
            button.tabIndex = active ? 0 : -1;
            $(`#${id}`).hidden = !active;
        }
    }
    function syncDetailTabs(canManage, policyAvailable) {
        $('#detail-tab-preflight').hidden = !canManage;
        $('#detail-tab-policy').hidden = !policyAvailable;
        $('#detail-secondary').hidden = !canManage;
        setDetailTab('main', !canManage || (detailTabSelection.main === 'policy' && !policyAvailable)
            ? 'info' : detailTabSelection.main);
        if (canManage) setDetailTab('secondary', detailTabSelection.secondary);
    }

    let detailResourceTimer = null;
    let detailResourceRequest = null;
    let detailResourceApp = null;
    function stopDetailResources() {
        if (detailResourceTimer !== null) clearInterval(detailResourceTimer);
        detailResourceTimer = null;
        detailResourceRequest?.abort();
        detailResourceRequest = null;
    }
    async function refreshDetailResources(appId, isCurrent) {
        if (!isCurrent() || state.currentPage !== 'detail' || state.currentAppId !== appId || detailResourceRequest) return;
        const controller = new AbortController();
        detailResourceRequest = controller;
        const timeout = setTimeout(() => controller.abort(), 20000);
        const cpu = $('#detail-resource-cpu');
        const memory = $('#detail-resource-memory');
        const disk = $('#detail-resource-disk');
        const sampled = $('#detail-resource-time');
        try {
            const data = await api('GET', `/apps/${encodeURIComponent(appId)}/resource-summary`, null, controller.signal);
            if (!isCurrent() || state.currentAppId !== appId) return;
            const usage = data.usage || {};
            const valid = value => typeof value === 'number' && Number.isFinite(value) && value >= 0;
            const format = value => String(Math.round(value * 10) / 10);
            cpu.textContent = usage.state === 'stopped' ? '未运行' : valid(usage.cpu_percent) ? format(usage.cpu_percent) + '%' : '—';
            memory.textContent = usage.state === 'stopped' ? '未运行' : valid(usage.memory_mb) ? format(usage.memory_mb) + ' MB' : '—';
            disk.textContent = valid(data.disk_mb) ? format(data.disk_mb) + ' MB' : '—';
            if (valid(data.disk_limit_mb)) disk.textContent += ' / ' + format(data.disk_limit_mb) + ' MB';
            sampled.textContent = '最近采样：' + (usage.sampled_at ? formatHealthTime(usage.sampled_at) : '刚刚')
                + (data.disk_mb === null ? ' · 目录用量暂不可用' : '');
            if (detailResourceApp?.app_id === appId && data.health_monitor) {
                DOM.detailRuntime.innerHTML = runtimeRailHtml({...detailResourceApp, health_monitor:data.health_monitor});
            }
        } catch (error) {
            if (isCurrent() && state.currentAppId === appId && !controller.signal.aborted) {
                if (!detailFailed(isCurrent, error)) sampled.textContent = '资源数据暂不可用';
            }
        } finally {
            clearTimeout(timeout);
            if (detailResourceRequest === controller) detailResourceRequest = null;
        }
    }
    function startDetailResources(appId, isCurrent, app) {
        stopDetailResources();
        detailResourceApp = app;
        refreshDetailResources(appId, isCurrent);
        detailResourceTimer = setInterval(() => refreshDetailResources(appId, isCurrent), 15000);
    }

    function clearDetail() {
        stopDetailResources();
        detailResourceApp = null;
        _configLoadVersion++;
        state.currentAppId = null;
        for (const node of [DOM.detailName, DOM.detailDesc, DOM.detailRuntime, DOM.detailInfo,
                            DOM.detailActions, DOM.logOutput, DOM.scanResults]) node.textContent = '';
        for (const id of ['detail-meta','detail-more-actions']) $(`#${id}`).textContent = '';
        $('#detail-actions-panel').hidden = true;
        $('#detail-more-panel').hidden = true;
        $('#detail-aside').hidden = true;
        $('#detail-secondary').hidden = true;
        for (const id of ['detail-resource-cpu','detail-resource-memory','detail-resource-disk']) $(`#${id}`).textContent = '—';
        $('#detail-resource-time').textContent = '';
        detailTabSelection.main = 'info';
        detailTabSelection.secondary = 'env';
        for (const id of ['app-env-panel','app-config-panel','app-logs-panel','app-scan-panel'])
            document.getElementById(id).classList.add('hidden');
        for (const id of ['app-runtime-env','app-runtime-config']) {
            const editor = document.getElementById(id);
            editor.value = '';
            delete editor.dataset.appId;
        }
        const policy = document.getElementById('app-policy-panel');
        policy.hidden = true;
        for (const id of ['policy-health-path','policy-restart-limit','policy-max-memory-mb',
                          'policy-max-disk-mb','policy-max-cpu-time']) document.getElementById(id).value = '';
        document.getElementById('app-policy-status').textContent = '';
        document.getElementById('app-policy-form').onsubmit = null;
        document.getElementById('btn-check-app-health').onclick = null;
        for (const id of ['env-status','config-status']) document.getElementById(id).textContent = '';
        for (const id of ['btn-load-env','btn-save-env','btn-load-config','btn-save-config'])
            document.getElementById(id).onclick = null;
        const history = document.getElementById('app-log-history');
        history.checked = false;
        history.onchange = null;
    }

    function invalidateView() {
        state.navigationGeneration++;
        if (typeof stopAdminDashboard === "function") stopAdminDashboard();
        for (const child of pendingLaunchWindows) child.close();
        pendingLaunchWindows.clear();
        clearDetail();
        DOM.recentApps.textContent = '';
        for (const node of [DOM.statApps, DOM.statRunning, DOM.statUsers, DOM.statLogs]) node.textContent = '—';
        $('#task-run-panel').hidden = true;
        $('#task-run-items').textContent = '';
        adminUsersData = [];
        DOM.adminUsersTable.textContent = '';
        _logDataCache = null;
        for (const id of ['platform-log-output','log-file-info','platform-log-select','memory-stats-content',
                          'adm-recent-audit','adm-health-summary','adm-health-current','adm-health-events','adm-resource-meters',
                          'adm-backup-status','scheduled-backup-message','performance-history',
                          'managed-api-endpoint','managed-api-grants','managed-api-audit','managed-api-status','managed-api-preview']) document.getElementById(id).textContent = '';
        for (const id of ['managed-api-records-status','managed-api-my-list','managed-api-my-status',
                          'managed-app-count','managed-grant-count','managed-audit-count']) document.getElementById(id).textContent = '';
        document.getElementById('managed-api-grant-form')?.reset?.();
        document.getElementById('platform-log-select').onchange = null;
        document.getElementById('platform-log-history').checked = false;
    }

    function detailFailed(isCurrent, error) {
        if (!isCurrent()) return true;
        if (error.status !== 403 && error.status !== 401) return false;
        navigate('market');
        toast(error.message, 'error');
        return true;
    }

    function navigate(page, params) {
        const appId = params?.appId || state.currentAppId;
        invalidateView();
        invalidateMarket();
        stopDashboardResources();
        closePermissionEditor();
        if (typeof closeSessionDialog === 'function') closeSessionDialog();
        if (typeof closeAdminSessionDialog === 'function') closeAdminSessionDialog();
        if (typeof policyRequestVersion !== 'undefined') policyRequestVersion++;
        if (typeof policyController !== 'undefined') { policyController?.abort(); policyController=null; }
        // 检查登录
        if (page === "reports" && document.getElementById("nav-reports")?.classList.contains("hidden")) {
            page = "dashboard";
        }
        if (page === "admin-storage" && state.user?.role !== "admin") page = "dashboard";
        if (page === "admin-reports" && state.user?.role !== "admin") page = "dashboard";
        if (page === 'admin-api-records' && state.user?.role !== 'admin') page = 'dashboard';
        if (page === 'managed-apis' && document.getElementById('nav-managed-apis')?.classList.contains('hidden')) page = 'dashboard';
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

        // 离开系统性能统计页时停止自动刷新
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
                if (appId) {
                    state.currentAppId = appId;
                    loadDetail(appId);
                }
                break;
            case "upload":
                loadUploadHistory();
                break;
            case "admin-dashboard":
                loadScheduledBackup();
                startAdminDashboard();
                break;
            case "admin-storage": loadStorage(); break;
            case "admin-users":
                loadAdminUsers();
                break;
            case "managed-apis":
                $('#managed-api-admin-form').hidden = state.user?.role !== 'admin';
                $('#managed-api-my-access').hidden = state.user?.role === 'admin';
                if (state.user?.role === 'admin') loadManagedApis();
                else loadMyManagedAccess();
                break;
            case "admin-api-records":
                loadManagedApis();
                break;
            case "admin-reports":
                loadReportGrants();
                break;
            case "admin-security":
                loadSecurityPolicy();
                loadRegistrationSetting();
                loadLoginAccess();
                break;
            case "reports":
                loadReports();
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
                loadPerformanceHistory();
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
    // Permission and resource presentation
    function resourceCell(usage) {
        if (usage?.state === 'stopped') return '未运行';
        if (usage?.state !== 'running') return '获取失败';
        const valid = value => typeof value === 'number' && Number.isFinite(value) && value >= 0;
        if (!valid(usage.memory_mb) || (usage.cpu_percent !== null && !valid(usage.cpu_percent))) return '获取失败';
        const number = value => String(Math.round(value * 10) / 10);
        return 'CPU ' + (usage.cpu_percent === null ? '—' : number(usage.cpu_percent) + '%')
            + ' · 内存 ' + number(usage.memory_mb) + ' MB';
    }

    function marketActionHtml(app) {
        const id = escapeHtml(app.app_id);
        const running = app.status === 'running';
        const button = (action, label, disabled, title) => '<button class="btn btn-sm" data-action="' + action
            + '" data-appid="' + id + '"' + (disabled ? ' disabled' : '')
            + (title ? ' title="' + title + '"' : '') + '>' + label + '</button>';
        return (app.can_manage ? button('start', '启动', running) + button('stop', '停止', !running) : '')
            + (app.web_ui === false
                ? button('nonweb', '⋯', false, '查看无网页界面应用的提示')
                : button('visit', '访问', !running, running ? '访问应用' : '应用未运行'))
            + (app.can_manage ? button('detail', '详情', false) : '')
            + (!running ? '<span class="market-availability">应用未运行</span>' : '');
    }

    function permissionRowHtml(item, index) {
        const locked = !!item.locked_reason;
        const level = locked ? item.effective_permission : item.permission;
        const reason = item.locked_reason === 'admin' ? '管理员固有权限，始终可管理'
            : item.locked_reason === 'owner' ? '所有者固有权限，始终可管理' : '';
        const controlId = 'permission-level-' + index;
        return '<div class="permission-row">'
            + '<div class="permission-app"><label for="' + controlId + '">' + escapeHtml(item.name) + '</label>'
            + '<span>' + escapeHtml(item.app_id) + ' · 所有者 #' + escapeHtml(item.owner_id ?? '—') + '</span></div>'
            + '<div class="permission-control"><select id="' + controlId + '" data-app-id="' + escapeHtml(item.app_id)
            + '" data-initial="' + level + '" class="permission-select"' + (locked ? ' disabled aria-describedby="permission-lock-' + index + '"' : '') + '>'
            + [['none','无权限'],['access','仅访问'],['manage','可管理']].map(([value,label]) =>
                '<option value="' + value + '"' + (level === value ? ' selected' : '') + '>' + label + '</option>').join('')
            + '</select>' + (reason ? '<p id="permission-lock-' + index + '" class="permission-lock">' + reason + '</p>' : '')
            + '</div></div>';
    }

    function serializePermissions(controls, revision) {
        return {revision, permissions: Array.from(controls).filter(control =>
            !control.disabled && control.value !== control.dataset.initial).map(control => ({
            app_id: control.dataset.appId, permission: control.value,
        }))};
    }

    function canHandleAction(button) {
        if (!button || button.disabled || button.getAttribute('aria-disabled') === 'true'
            || button.closest('[hidden], .hidden, [inert], [aria-hidden="true"]')) return false;
        if (typeof getComputedStyle === 'function') {
            for (let node = button; node; node = node.parentElement) {
                const style = getComputedStyle(node);
                if (style.display === 'none' || style.visibility === 'hidden') return false;
            }
        }
        return true;
    }
    // End permission and resource presentation

    let dashboardRefreshTimer = null;
    let dashboardGeneration = 0;
    let dashboardResourceInFlight = null;

    function stopDashboardResources() {
        if (dashboardRefreshTimer !== null) clearInterval(dashboardRefreshTimer);
        dashboardRefreshTimer = null;
        dashboardGeneration++;
        dashboardResourceInFlight?.controller.abort();
    }

    function dashboardIsCurrent(generation, session) {
        return generation === dashboardGeneration && state.currentPage === 'dashboard' && !!state.token && !!state.user
            && (!session || (session.token === state.token && session.userId === state.user.id));
    }

    async function refreshDashboardResources(generation = dashboardGeneration) {
        if (!dashboardIsCurrent(generation) || dashboardResourceInFlight) return;
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 20000);
        const request = {token:state.token, userId:state.user.id, controller};
        dashboardResourceInFlight = request;
        try {
            let resources = {};
            try {
                const result = await api('GET', '/apps/resources', null, controller.signal);
                resources = result.items || {};
            } catch (_) { /* Each cell communicates unavailable samples without toast spam. */ }
            if (!dashboardIsCurrent(generation, request)) return;
            DOM.recentApps.querySelectorAll('[data-resource-appid]').forEach(cell => {
                cell.textContent = resourceCell(resources[cell.dataset.resourceAppid]);
            });
        } finally {
            clearTimeout(timeout);
            if (dashboardResourceInFlight === request) dashboardResourceInFlight = null;
        }
    }

    function startDashboardResources(generation = dashboardGeneration) {
        if (!dashboardIsCurrent(generation)) return;
        if (dashboardRefreshTimer !== null) clearInterval(dashboardRefreshTimer);
        refreshDashboardResources(generation);
        dashboardRefreshTimer = setInterval(() => refreshDashboardResources(generation), 5000);
    }

    async function loadDashboard() {
        stopDashboardResources();
        const generation = dashboardGeneration;
        const session = {token:state.token, userId:state.user?.id};
        if (!dashboardIsCurrent(generation, session)) return;
        try {
            const apps = await api('GET', '/apps?page=1&page_size=20');
            if (!dashboardIsCurrent(generation, session)) return;
            const items = apps.items || [];
            DOM.recentApps.innerHTML = items.length ? items.map(app => renderAppRow(app)).join('')
                : '<tr><td colspan="5"><div class="empty-state"><p>暂无应用数据</p></div></td></tr>';
            DOM.statApps.textContent = apps.total || 0;
            DOM.statRunning.textContent = items.filter(app => app.status === 'running').length;
            DOM.statUsers.textContent = '-';
            DOM.statLogs.textContent = '-';
            startDashboardResources(generation);

            const btnMarket = document.getElementById('btn-dash-market');
            const btnUpload = document.getElementById('btn-dash-upload');
            if (btnMarket) btnMarket.style.display = '';
            if (btnUpload) btnUpload.style.display = ['developer','admin'].includes(state.user.role) ? '' : 'none';
            if (state.user.role === 'admin') {
                try {
                    const stats = await api('GET', '/admin/stats');
                    if (!dashboardIsCurrent(generation, session)) return;
                    DOM.statUsers.textContent = stats.total_users || '-';
                    DOM.statLogs.textContent = stats.total_logs || '-';
                } catch (_) { /* Global counts remain unavailable. */ }
            }
        } catch (err) {
            if (dashboardIsCurrent(generation, session)) toast(err.message, 'error');
        }
    }

    function renderAppRow(app, usage) {
        const statusLabels = {running:'运行中',stopped:'已停止',error:'异常'};
        const statusCls = {running:'badge-running',stopped:'badge-stopped',error:'badge-error'};
        return '<tr><td><code>' + escapeHtml(app.app_id) + '</code></td>'
            + '<td>' + escapeHtml(app.name) + '</td><td>' + escapeHtml(app.version) + '</td>'
            + '<td><span class="badge ' + (statusCls[app.status] || 'badge-stopped') + '">'
            + escapeHtml(statusLabels[app.status] || app.status) + '</span></td>'
            + '<td class="resource-cell" data-resource-appid="' + escapeHtml(app.app_id)
            + '" aria-live="polite" aria-atomic="true">' + resourceCell(usage) + '</td></tr>';
    }

    // ============================================================
    //  应用市场
    // ============================================================
    let marketData = { items: [], total: 0 };
    let marketGeneration = 0;
    let marketRequestVersion = 0;
    let marketSession = null;
    let marketRenderedContext = null;

    function marketViewStorageKey(user) {
        return user?.id == null ? null : "mc-market-view-" + user.id;
    }

    function readMarketView(user) {
        const key = marketViewStorageKey(user);
        if (!key) return "card";
        try { return localStorage.getItem(key) === "list" ? "list" : "card"; }
        catch { return "card"; }
    }

    function updateMarketViewControls() {
        const listMode = state.marketView === "list";
        DOM.appGrid.classList.toggle("market-list-mode", listMode);
        (DOM.marketViewButtons || []).forEach(button => {
            const active = button.dataset.view === state.marketView;
            button.classList.toggle("active", active);
            button.setAttribute("aria-pressed", String(active));
        });
    }

    function setMarketView(view) {
        if (view !== "card" && view !== "list") return;
        state.marketView = view;
        const key = marketViewStorageKey(state.user);
        if (key) try { localStorage.setItem(key, view); } catch { /* The selected view still applies to this tab. */ }
        updateMarketViewControls();
        const items = marketData.items || [];
        if (items.length && marketRequestCurrent(marketRenderedContext))
            DOM.appGrid.innerHTML = view === "list" ? renderAppList(items) : items.map(renderAppCard).join("");
    }

    function invalidateMarket() {
        marketGeneration++;
        marketRequestVersion++;
        marketRenderedContext = null;
        marketData = {items:[], total:0};
        DOM.appGrid.innerHTML = '';
        DOM.marketPagination.innerHTML = '';
        DOM.appGrid.setAttribute('aria-busy', 'false');
    }

    function marketRequestCurrent(context) {
        return context && context.generation === marketGeneration && context.version === marketRequestVersion
            && state.currentPage === 'market' && !!state.token && !!state.user
            && context.token === state.token && context.userId === state.user.id;
    }

    function marketActionAllowed(appId, action) {
        if (!marketRequestCurrent(marketRenderedContext)) return false;
        const app = marketData.items.find(item => item.app_id === appId);
        if (!app) return false;
        if (action === 'visit') return app.web_ui !== false && app.status === 'running';
        if (action === 'nonweb') return app.web_ui === false;
        if (!app.can_manage) return false;
        return action === 'detail' || (action === 'start' && app.status !== 'running')
            || (action === 'stop' && app.status === 'running');
    }


    let adminDashboardTimer;
    let adminDashboardRequest;

    function stopAdminDashboard() {
        clearInterval(adminDashboardTimer);
        adminDashboardTimer = null;
        adminDashboardRequest?.abort();
        adminDashboardRequest = null;
    }

    function startAdminDashboard() {
        if (state.user?.role !== 'admin' || adminDashboardTimer) return;
        loadAdminDashboard();
        adminDashboardTimer = setInterval(loadAdminDashboard, 15000);
    }

    function dashboardPercent(value) {
        return typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 100
            ? value : null;
    }

    function dashboardMetric(label, value, detail = '') {
        const reading = dashboardPercent(value);
        return '<div><div class="adm-panel-heading"><strong>' + label + '</strong><span>'
            + (reading === null ? '暂无数据' : reading.toFixed(1) + '%') + '</span></div>'
            + '<progress max="100"' + (reading === null ? ' value="0" aria-valuetext="暂无数据"' : ' value="' + reading + '"')
            + ' aria-label="' + label + '"></progress>'
            + (detail ? '<p class="adm-resource-detail">' + escapeHtml(detail) + '</p>' : '') + '</div>';
    }

    function dashboardRows(rows, columns, empty) {
        return rows.join('') || '<tr><td colspan="' + columns + '">' + empty + '</td></tr>';
    }

    function dashboardCells(values) {
        return values.map(value => '<td>' + escapeHtml(value) + '</td>').join('');
    }

    function dashboardAuditRow(line) {
        const login = /^\[([^\]]+)\] 登录(成功|失败) \| 账号: (\S+) \| 来源 IP: (\S+)$/.exec(line);
        if (login) return [login[1], login[3], login[4], '登录', login[2]];
        const generic = /^\[([^\]]+)\] (.+)$/.exec(line);
        return [generic ? generic[1] : '—', '—', '—', generic ? generic[2] : line, '—'];
    }

    async function loadAdminDashboard() {
        const isCurrent = currentView();
        if (!isCurrent() || state.user.role !== 'admin' || state.currentPage !== 'admin-dashboard' || adminDashboardRequest) return;
        const request = new AbortController();
        adminDashboardRequest = request;
        const deadline = setTimeout(() => request.abort(), 10000);
        const status = $('#adm-updated');
        try {
            const data = await api('GET', '/admin/stats', null, request.signal);
            if (!isCurrent() || request.signal.aborted) return;
            const alerts = data.unhealthy_apps || [];
            $('#adm-stat-running').textContent = `${data.running_apps ?? '—'} / ${data.total_apps ?? '—'}`;
            $('#adm-stat-unhealthy').textContent = alerts.length;
            $('#adm-alert-card').classList.toggle('has-alerts', alerts.length > 0);
            $('#adm-stat-sessions').textContent = data.online_sessions ?? '—';
            const disk = data.disk_usage || {};
            const diskPercent = dashboardPercent(disk.usage_pct);
            $('#adm-stat-disk').textContent = diskPercent === null ? '—' : diskPercent + '%';
            $('#adm-started').textContent = data.uptime ? '系统已运行 ' + data.uptime : '运行时间暂不可用';
            $('#adm-health-summary').textContent = alerts.length ? alerts.length + ' 个异常' : '';
            $('#adm-health-current').innerHTML = dashboardRows(alerts.map(app =>
                '<tr>' + dashboardCells([
                    app.name + ' (' + app.app_id + ')', formatHealthTime(app.checked_at),
                    app.restart_limit ? '已尝试 ' + app.restart_count + ' / ' + app.restart_limit : '只告警',
                ]) + '<td><button type="button" class="btn btn-sm" data-action="detail" data-appid="'
                + escapeHtml(app.app_id) + '">应用详情</button>'
                + (app.acknowledged ? ' <span class="badge">已确认</span>' : app.alert_id
                    ? ' <button type="button" class="btn btn-sm" data-action="ack-health" data-uid="'
                        + escapeHtml(app.alert_id) + '">确认告警</button>' : '')
                + '</td></tr>'), 4, '当前没有巡检告警');
            const backup = data.backup_status || {};
            $('#adm-backup-status').textContent = backup.day
                ? backup.day + ' · ' + (backup.state === 'verified' ? '恢复校验通过' : '备份失败')
                : '暂无备份记录';
            const overall = $('#adm-overall-status');
            const diskHigh = diskPercent !== null && diskPercent >= 90;
            const backupFailed = backup.day && backup.state !== 'verified';
            const needsAttention = alerts.length > 0 || diskHigh || backupFailed;
            overall.classList.toggle('adm-overall-status--attention', !!needsAttention);
            $('#adm-overall-label').textContent = needsAttention ? '有事项需要处理' : '平台运行正常';
            $('#adm-overall-detail').textContent = needsAttention
                ? [alerts.length ? alerts.length + ' 个微应用告警' : '', diskHigh ? '磁盘空间偏紧' : '', backupFailed ? '最近备份异常' : ''].filter(Boolean).join(' · ')
                : '微应用巡检、磁盘与备份状态已更新';
            $('#adm-health-events').innerHTML = dashboardRows((data.health_events || []).map(event =>
                '<tr>' + dashboardCells([formatHealthTime(event.created_at), event.app_id, event.message]) + '</tr>'),
                3, '暂无巡检事件');
            $('#adm-recent-audit').innerHTML = dashboardRows((data.recent_audit || []).map(entry =>
                '<tr>' + dashboardCells(typeof entry === 'string' ? [
                    ...dashboardAuditRow(entry).slice(0, 3), '—', ...dashboardAuditRow(entry).slice(3),
                ] : [entry.time, entry.account, entry.ip, entry.app, entry.action, entry.result]) + '</tr>'),
                6, '暂无审计记录');
            const memory = data.system_memory || {};
            $('#adm-resource-meters').innerHTML = dashboardMetric('CPU 使用率', data.cpu_percent)
                + dashboardMetric('内存使用率', memory.total_mb > 0 ? memory.used_mb / memory.total_mb * 100 : null,
                    memory.total_mb > 0 ? fmtMemMB(memory.used_mb) + ' / ' + fmtMemMB(memory.total_mb) : '')
                + dashboardMetric('磁盘使用率', diskPercent,
                    diskPercent === null ? '' : disk.used_gb + ' GB / ' + disk.total_gb + ' GB');
            status.dataset.lastSuccess = new Date().toLocaleTimeString('zh-CN', {hour12: false});
            status.textContent = '更新于 ' + status.dataset.lastSuccess;
        } catch (error) {
            if (!isCurrent()) return;
            status.textContent = status.dataset.lastSuccess
                ? '刷新失败，上次成功于 ' + status.dataset.lastSuccess : '暂时无法获取数据';
        } finally {
            clearTimeout(deadline);
            if (adminDashboardRequest === request) adminDashboardRequest = null;
        }
    }

    async function acknowledgeHealthAlert(button) {
        if (state.currentPage !== 'admin-dashboard' || state.user?.role !== 'admin') return;
        const isCurrent = currentView();
        button.disabled = true;
        try {
            await api('POST', '/admin/health-alerts/' + encodeURIComponent(button.dataset.uid) + '/acknowledge');
            if (isCurrent()) {
                button.textContent = '已确认';
                loadAdminDashboard();
            }
        } catch (error) {
            if (isCurrent()) {
                button.disabled = false;
                toast(error.message, 'error');
            }
        }
    }

    async function loadScheduledBackup() {
        if (state.user?.role !== 'admin' || state.currentPage !== 'admin-dashboard') return;
        const isCurrent = currentView();
        const form = $('#scheduled-backup-form');
        const save = $('#btn-save-backup-plan');
        save.disabled = true;
        try {
            const data = await api('GET', '/admin/scheduled-backup');
            if (!isCurrent()) return;
            form.elements.namedItem('enabled').checked = data.enabled;
            form.elements.namedItem('hour').value = data.hour;
            form.elements.namedItem('retention_days').value = data.retention_days;
            save.disabled = false;
        } catch (error) {
            if (isCurrent()) $('#scheduled-backup-message').textContent = error.message;
        }
    }

    async function saveScheduledBackup(event) {
        event.preventDefault();
        if (state.user?.role !== 'admin' || state.currentPage !== 'admin-dashboard') return;
        const isCurrent = currentView();
        const fields = event.currentTarget.elements;
        const save = $('#btn-save-backup-plan');
        if (save.disabled) return;
        save.disabled = true;
        try {
            await api('PUT', '/admin/scheduled-backup', {
                enabled:fields.namedItem('enabled').checked, hour:Number(fields.namedItem('hour').value),
                retention_days:Number(fields.namedItem('retention_days').value),
            });
            if (isCurrent()) $('#scheduled-backup-message').textContent = '备份计划已保存';
        } catch (error) {
            if (isCurrent()) $('#scheduled-backup-message').textContent = error.message;
        } finally {
            if (isCurrent()) save.disabled = false;
        }
    }

    async function loadPerformanceHistory() {
        if (state.user?.role !== 'admin' || state.currentPage !== 'admin-memory') return;
        const isCurrent = currentView();
        const panel = $('#performance-history');
        panel.textContent = '正在加载…';
        try {
            const {items} = await api('GET', '/admin/performance-history');
            if (!isCurrent()) return;
            if (!items.some(item => item.cpu != null || item.memory != null)) {
                panel.textContent = '暂无样本，平台将每分钟采样';
                return;
            }
            panel.innerHTML = [['cpu', 'CPU'], ['memory', '内存']].map(([metric, label]) =>
                '<div class="performance-trend"><strong>' + label + '</strong><div class="performance-trend-bars">'
                + items.map(item => {
                    const value = dashboardPercent(item[metric]);
                    const title = formatHealthTime(item.start) + ' · ' + (value === null ? '无数据' : value + '%');
                    return '<span title="' + escapeHtml(title) + '" style="--sample:' + (value === null ? 0 : value) + '%"></span>';
                }).join('') + '</div></div>').join('');
        } catch (error) {
            if (isCurrent()) panel.textContent = error.message;
        }
    }

    async function loadMarket(page, filter) {
        if (!state.token || !state.user || state.currentPage !== 'market') {
            invalidateMarket();
            return;
        }
        if (marketSession && (marketSession.token !== state.token || marketSession.userId !== state.user.id)) {
            state.marketPage = 1;
            state.marketFilter = 'all';
            DOM.marketSearch.value = '';
            page = 1;
            filter = 'all';
        }
        if (!marketSession || marketSession.token !== state.token || marketSession.userId !== state.user.id)
            state.marketView = readMarketView(state.user);
        marketSession = {token:state.token, userId:state.user.id};
        const context = {...marketSession, generation:marketGeneration, version:++marketRequestVersion};
        page = page || state.marketPage || 1;
        filter = filter || state.marketFilter || 'all';
        state.marketPage = page;
        state.marketFilter = filter;
        marketRenderedContext = null;
        marketData = {items:[], total:0};
        DOM.appGrid.innerHTML = '';
        DOM.marketPagination.innerHTML = '';
        DOM.appGrid.setAttribute('aria-busy', 'true');
        updateMarketViewControls();
        DOM.filterTabs.forEach(tab => tab.classList.toggle('active', tab.dataset.filter === filter));
        const keyword = DOM.marketSearch.value.trim();
        try {
            let url = `/apps?page=${page}&page_size=12&scope=market`;
            if (keyword) url += `&keyword=${encodeURIComponent(keyword)}`;
            if (filter && filter !== 'all') url += `&status_filter=${encodeURIComponent(filter)}`;
            const result = await api('GET', url);
            if (!marketRequestCurrent(context)) return;
            marketData = result;
            const items = marketData.items || [];
            marketRenderedContext = context;
            if (items.length === 0) {
                const emptyCopy = keyword ? '未找到匹配的应用'
                    : filter !== 'all' || page > 1 ? '当前筛选或分页暂无应用' : '暂无已授权应用，请联系管理员';
                DOM.appGrid.innerHTML = '<div style="grid-column:1/-1;"><div class="empty-state"><div class="empty-icon">🔍</div><p>' + emptyCopy + '</p></div></div>';
            } else {
                DOM.appGrid.innerHTML = state.marketView === "list" ? renderAppList(items) : items.map(renderAppCard).join('');
            }
            renderPagination(Math.ceil((marketData.total || 0) / 12), page);
        } catch (err) {
            if (marketRequestCurrent(context)) toast(err.message, 'error');
        } finally {
            if (marketRequestCurrent(context)) DOM.appGrid.setAttribute('aria-busy', 'false');
        }
    }

    function renderAppCard(app) {
        const statusLabels = { running: "运行中", stopped: "已停止", error: "异常" };
        const statusCls = { running: "badge-running", stopped: "badge-stopped", error: "badge-error" };
        const statusCardCls = { running: "status-running", stopped: "status-stopped", error: "status-error" };
        const visibleStatus = app.can_manage ? app.status : (app.status === "running" ? "running" : "stopped");
        const cardAction = app.web_ui === false ? 'nonweb' : app.status === 'running' ? 'visit' : '';
        const visitAction = cardAction
            ? ' data-action="' + cardAction + '" data-appid="' + escapeHtml(app.app_id) + '"' : '';
        return '<div class="app-card ' + (statusCardCls[visibleStatus] || "status-stopped") + '"' + visitAction + '>'
            + '<div class="app-card-header">'
            + '<div>'
            + '<div class="app-card-title">' + escapeHtml(app.name) + '</div>'
            + '<div class="app-card-id">' + escapeHtml(app.app_id) + '</div>'
            + '<span class="market-interface-tag">' + (app.web_ui === false ? '无网页界面' : '网页应用') + '</span>'
            + '</div>'
            + '<span class="badge ' + (statusCls[visibleStatus] || "badge-stopped") + '">' + escapeHtml(statusLabels[visibleStatus] || visibleStatus) + '</span>'
            + '</div>'
            + '<div class="app-card-desc">' + escapeHtml(app.description || "暂无描述") + '</div>'
            + '<div class="app-card-footer">'
            + '<span class="app-card-version">v' + escapeHtml(app.version) + '</span>'
            + '<div class="market-actions">' + marketActionHtml(app) + '</div>'
            + '</div>'
            + '</div>';
    }

    function renderAppList(items) {
        const statusLabels = { running: "运行中", stopped: "已停止", error: "异常" };
        const statusCls = { running: "badge-running", stopped: "badge-stopped", error: "badge-error" };
        const rows = items.map(app => {
            const visibleStatus = app.can_manage ? app.status : (app.status === "running" ? "running" : "stopped");
            const name = escapeHtml(app.name);
            const nameAction = app.web_ui === false ? 'nonweb' : app.status === 'running' ? 'visit' : '';
            const nameCell = nameAction
                ? '<button type="button" class="market-app-name" data-action="' + nameAction + '" data-appid="'
                    + escapeHtml(app.app_id) + '">' + name + '</button>'
                : '<strong>' + name + '</strong>';
            return '<tr><td>' + nameCell + '<code>' + escapeHtml(app.app_id) + '</code></td>'
                + '<td>v' + escapeHtml(app.version) + '<span class="market-interface-tag">'
                + (app.web_ui === false ? '无网页界面' : '网页应用') + '</span></td>'
                + '<td><span class="badge ' + (statusCls[visibleStatus] || "badge-stopped") + '">'
                + escapeHtml(statusLabels[visibleStatus] || visibleStatus) + '</span></td>'
                + '<td class="market-list-description">' + escapeHtml(app.description || "暂无描述") + '</td>'
                + '<td><div class="market-actions">' + marketActionHtml(app) + '</div></td></tr>';
        }).join('');
        return '<div class="market-list-wrap"><table class="market-list"><thead><tr>'
            + '<th>应用</th><th>版本</th><th>状态</th><th>描述</th><th>操作</th>'
            + '</tr></thead><tbody>' + rows + '</tbody></table></div>';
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
    function formatHealthTime(value) {
        const date = new Date(value || '');
        return Number.isFinite(date.getTime()) ? date.toLocaleString("zh-CN", { hour12: false }) : "—";
    }

    function runtimeRailHtml(app) {
        if (app.can_manage !== true) return "";
        const backends = {docker: "Docker", podman: "Podman", native: "Python"};
        const backend = backends[app.runtime_backend] || "运行环境";
        const healthLabels = {healthy: "健康", unhealthy: "不健康", unknown: "未报告健康检查",
            stopped: "已停止", unavailable: "暂不可用", not_applicable: "本机进程"};
        const monitor = app.health_monitor;
        const monitorLabels = { healthy: "健康", unhealthy: "检查失败", checking: "发现失败，继续观察",
            paused: "巡检已暂停", pending: "等待首次巡检" };
        const monitored = monitor && Object.hasOwn(monitorLabels, monitor.state);
        const health = monitored ? monitor.state
            : Object.hasOwn(healthLabels, app.container_health) ? app.container_health : "unknown";
        const label = monitored ? monitorLabels[health] : healthLabels[health];
        const lastCheck = monitored && monitor.checked_at
            ? '<span class="runtime-identity">最近巡检 ' + escapeHtml(formatHealthTime(monitor.checked_at)) + '</span>' : "";
        const identity = /^[a-f0-9]{12}$/.test(app.runtime_id_summary || "") ? app.runtime_id_summary : "";
        const identityHtml = app.runtime_backend === "native" ? "" :
            `<span class="runtime-identity"><span>容器 ID 摘要</span><code>${identity || "尚未分配"}</code></span>`;
        return `<span class="runtime-backend">${backend}</span>` +
            `<span class="runtime-health" data-health="${health}"><i class="runtime-dot" aria-hidden="true"></i>${label}</span>` + lastCheck + identityHtml;
    }

    function configureAppPolicy(app) {
        const panel = $('#app-policy-panel');
        panel.hidden = app.can_manage !== true || app.runtime_backend !== 'native' || app.runtime_type !== 'python';
        if (panel.hidden) return;

        const fields = {
            health_path: $('#policy-health-path'),
            restart_limit: $('#policy-restart-limit'),
            max_memory_mb: $('#policy-max-memory-mb'),
            max_disk_mb: $('#policy-max-disk-mb'),
            max_cpu_time_s: $('#policy-max-cpu-time'),
        };
        const locked = app.status === 'stopping';
        const service = app.execution_mode === 'service';
        const form = $('#app-policy-form');
        const save = $('#btn-save-app-policy');
        const check = $('#btn-check-app-health');
        const status = $('#app-policy-status');
        const isCurrent = currentView();
        const path = '/apps/' + encodeURIComponent(app.app_id);

        $('#policy-cpu-field').hidden = service;
        $('#app-policy-hint').textContent = locked
            ? '应用正在停止，请等待状态更新后再保存。'
            : app.status === 'running'
                ? '可直接保存；内存和 CPU 限制在下次启动后生效。自动重启上限为 0 时仅告警。'
                : '自动重启上限为 0 时仅告警。保存后可重新启动应用。';
        status.textContent = '';
        for (const [field, input] of Object.entries(fields)) {
            input.value = app[field] ?? '';
            input.disabled = locked || (service && field === 'max_cpu_time_s')
                || (!service && (field === 'restart_limit' || field === 'health_path'));
        }

        save.disabled = locked;
        check.disabled = app.status !== 'running' || !service || !app.health_path;
        form.onsubmit = async event => {
            event.preventDefault();
            if (!isCurrent() || save.disabled) return;
            save.disabled = true;
            status.textContent = '正在保存…';
            const data = Object.fromEntries(Object.entries(fields).filter(([, input]) => !input.disabled)
                .map(([field, input]) => [field, field === 'health_path' ? input.value.trim() : Number(input.value)]));
            try {
                await api('PUT', path + '/policy', data);
                if (!isCurrent()) return;
                await loadDetail(app.app_id);
                if (isCurrent()) status.textContent = app.status === 'running'
                    ? '运行策略已保存；内存和 CPU 限制将在下次启动后生效'
                    : '运行策略已保存';
            } catch (error) {
                if (isCurrent() && !detailFailed(isCurrent, error)) {
                    status.textContent = error.message;
                    save.disabled = false;
                }
            }
        };
        check.onclick = async () => {
            if (!isCurrent() || check.disabled) return;
            check.disabled = true;
            status.textContent = '正在检查…';
            try {
                const data = await api('POST', path + '/health-check');
                if (isCurrent()) status.textContent = (data.healthy ? '检查通过' : '检查未通过')
                    + ' · ' + formatHealthTime(data.checked_at);
            } catch (error) {
                if (isCurrent() && !detailFailed(isCurrent, error)) status.textContent = error.message;
            } finally {
                if (isCurrent()) check.disabled = false;
            }
        };
    }

    async function loadDetail(appId) {
        const isCurrent = currentView();
        try {
            const app = await api("GET", `/apps/${encodeURIComponent(appId)}/detail`);
            if (!isCurrent() || state.currentAppId !== appId) return;
            DOM.detailName.textContent = app.name;
            DOM.detailDesc.textContent = app.description || '暂无描述';

            const canManage = app.can_manage === true;
            const canAdminister = app.can_administer === true;
            const statusLabels = canManage ? { running: "运行中", stopped: "已停止", stopping: "停止中", error: "异常" } :
                {running: "可访问", stopped: "暂不可用"};
            const statusCls = { running: "badge-running", stopped: "badge-stopped", stopping: "badge-stopped", error: "badge-error" };
            $('#detail-meta').innerHTML = `<span class="badge ${statusCls[app.status] || 'badge-stopped'}">${escapeHtml(statusLabels[app.status] || app.status)}</span>`
                + `<span>v${escapeHtml(app.version)}</span>`
                + `<span>${app.execution_mode === 'task' ? '限时任务' : '常驻服务'}</span>`
                + (app.last_error ? '<span class="detail-fault">最近运行异常，请查看日志</span>' : '');
            if (DOM.detailRuntime) {
                DOM.detailRuntime.innerHTML = runtimeRailHtml(app);
                DOM.detailRuntime.classList.toggle("hidden", !canManage);
            }

            DOM.detailInfo.innerHTML = `
                <div class="info-item"><div class="info-label">应用 ID</div><div class="info-value"><code>${escapeHtml(app.app_id)}</code></div></div>
                <div class="info-item"><div class="info-label">界面</div><div class="info-value">${app.web_ui === false ? "无网页界面" : "网页应用"}</div></div>
                ${canManage ? `
                <div class="info-item"><div class="info-label">自动重启次数</div><div class="info-value">${Number(app.restart_count || 0)} / ${Number(app.restart_limit || 0)}</div></div>
                <div class="info-item"><div class="info-label">进程 PID</div><div class="info-value">${app.pid > 0 ? app.pid : "-"}</div></div>
                ` : ''}
                <div class="info-item"><div class="info-label">所属者 ID</div><div class="info-value">${app.owner_id}</div></div>
                <div class="info-item"><div class="info-label">创建时间</div><div class="info-value">${formatTime(app.created_at)}</div></div>
                <div class="info-item"><div class="info-label">更新时间</div><div class="info-value">${formatTime(app.updated_at)}</div></div>
            `;

            const id = escapeHtml(app.app_id);
            const button = (action, label, style = '') => `<button class="btn btn-sm ${style}" data-action="${action}" data-appid="${id}">${label}</button>`;
            const actions = [];
            const moreActions = [];
            if (canManage) {
                if (app.status === 'running') {
                    actions.push(button('stop', '⏹ 停止', 'btn-danger'), button('restart', '⟳ 重启'));
                    if (app.web_ui !== false) actions.push(button('visit', '↗ 访问'));
                    else actions.push(button('nonweb', '⋯ 无网页界面'));
                } else if (app.status !== 'stopping') {
                    actions.push(button('start', '▶ 启动', 'btn-primary'));
                }
                if (canAdminister && app.status === 'stopped' && app.previous_version) {
                    moreActions.push(button('rollback-app', '回滚到 v' + escapeHtml(app.previous_version)));
                }
                if (canAdminister) moreActions.push(button('delete', '✕ 删除', 'btn-danger'));
            }
            DOM.detailActions.innerHTML = actions.join('');
            $('#detail-more-actions').innerHTML = moreActions.join('');
            $('#detail-more-panel').hidden = !moreActions.length;
            $('#detail-actions-panel').hidden = !canManage;
            $('#detail-aside').hidden = !canManage;
            const preflightPanel = $('#app-preflight-panel');
            preflightPanel.hidden = !canManage;
            if (canManage) {
                const refreshPreflight = async () => {
                    const summary = $('#app-preflight-summary');
                    const list = $('#app-preflight-list');
                    summary.textContent = '正在检查…';
                    summary.dataset.state = 'checking';
                    list.replaceChildren();
                    try {
                        const result = await api('GET', '/apps/' + encodeURIComponent(appId) + '/preflight');
                        if (!isCurrent() || state.currentAppId !== appId) return;
                        summary.textContent = result.ready === null ? '该运行模式将在启动时检查依赖'
                            : result.ready ? '检查完成，可以尝试启动' : '检查发现问题，请先处理标记项';
                        summary.dataset.state = result.ready === null ? 'checking' : result.ready ? 'ready' : 'error';
                        for (const item of result.checks || []) {
                            const row = document.createElement('div');
                            row.className = 'preflight-check';
                            row.dataset.state = item.status === 'error' ? 'error' : item.status === 'ok' ? 'ok' : 'neutral';
                            const label = document.createElement('div');
                            label.className = 'info-label';
                            label.textContent = item.name + (item.status === 'error' ? ' · 需处理' : '');
                            const message = document.createElement('div');
                            message.className = 'info-value';
                            message.textContent = item.message;
                            row.append(label, message);
                            list.append(row);
                        }
                    } catch (error) {
                        if (isCurrent() && state.currentAppId === appId) {
                            summary.textContent = error.message;
                            summary.dataset.state = 'error';
                        }
                    }
                };
                $('#btn-app-preflight').onclick = refreshPreflight;
                refreshPreflight();
            }
            configureAppPolicy(app);
            ['app-env-panel','app-config-panel','app-logs-panel','app-scan-panel'].forEach(function(id) {
                const panel = document.getElementById(id);
                if (panel) panel.classList.toggle('hidden', !canManage);
            });
            syncDetailTabs(canManage, canManage && app.runtime_backend === 'native' && app.runtime_type === 'python');
            if (canManage) startDetailResources(appId, isCurrent, app);
            // 加载日志
            if (canManage) loadLogs(appId);
            DOM.scanResults.innerHTML = "";
            if (canManage) {
                for (const [id, handler] of [['btn-load-env',loadAppEnv], ['btn-save-env',saveAppEnv],
                                             ['btn-load-config',loadAppConfig], ['btn-save-config',saveAppConfig]]) {
                    document.getElementById(id).onclick = () => { if (isCurrent()) handler(appId); };
                }
                loadAppEnv(appId);
                loadAppConfig(appId);
            }
        } catch (err) {
            if (!isCurrent()) return;
            navigate('market');
            toast(err.message, 'error');
        }
    }

    async function rollbackMicroapp(appId, button) {
        if (state.currentPage !== 'detail' || state.currentAppId !== appId) return;
        if (!confirm('回滚会恢复上一版应用目录，应用将保持停止。数据库和平台保存的运行配置继续保留。继续？')) return;
        const isCurrent = currentView();
        button.disabled = true;
        try {
            const result = await api('POST', '/apps/' + encodeURIComponent(appId) + '/rollback');
            if (isCurrent()) {
                toast('已回滚到 v' + result.version, 'success');
                loadDetail(appId);
            }
        } catch (error) {
            if (isCurrent() && !detailFailed(isCurrent, error)) {
                button.disabled = false;
                toast(error.message, 'error');
            }
        }
    }

    async function actionApp(appId, action, btn) {
        const isCurrent = currentView();
        if (!isCurrent()) return;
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
                if (isCurrent()) navigate('market');
            } else {
                await api("POST", "/apps/" + appId + "/" + action);
                if (isCurrent()) refreshCurrentPage();
            }
        } catch (err) {
            if (!isCurrent() || (state.currentPage === "detail" && detailFailed(isCurrent, err))) return;
            toast(err.message, "error");
            if (btn) { btn.disabled = false; btn.textContent = originalText; }
        }
    }

    window.actionApp = actionApp;

    // 在浏览器新标签页中打开微应用
    window.visitApp = async function(appId) {
        // Open synchronously to preserve browser popup permission; never place a
        // platform bearer token in a URL or a microapp browsing context.
        const isCurrent = currentView();
        if (!isCurrent()) return;
        const child = window.open('about:blank', '_blank');
        if (child) {
            child.opener = null;
            pendingLaunchWindows.add(child);
        }
        try {
            const result = await api('POST', '/apps/' + encodeURIComponent(appId) + '/launch');
            if (!isCurrent()) {
                if (child && !child.closed) child.close();
                return;
            }
            const target = new URL(result.url);
            if (!['http:', 'https:'].includes(target.protocol) || target.origin === location.origin) {
                throw new Error('微应用访问地址必须与平台隔离');
            }
            if (child) child.location.replace(target.href);
            else toast('浏览器阻止了新窗口，请允许本站弹出窗口后重试', 'error');
        } catch (err) {
            if (child) child.close();
            if (!isCurrent() || (state.currentPage === 'detail' && detailFailed(isCurrent, err))) return;
            toast(err.message, 'error');
        } finally {
            pendingLaunchWindows.delete(child);
        }
    };

    let permissionEditor = {userId:null, version:0, returnFocus:null, saving:false};

    function permissionEditorCurrent(userId, version) {
        return permissionEditor.userId === userId && permissionEditor.version === version
            && document.getElementById('permission-dialog').open && state.user?.role === 'admin';
    }

    function closePermissionEditor() {
        const dialog = document.getElementById('permission-dialog');
        permissionEditor.version++;
        permissionEditor.userId = null;
        permissionEditor.revision = null;
        permissionEditor.saving = false;
        if (dialog?.open) {
            dialog.close();
            document.getElementById('permission-list').innerHTML = '';
            if (permissionEditor.returnFocus?.isConnected !== false) permissionEditor.returnFocus?.focus();
        }
    }

    async function openPermissionEditor(userId) {
        if (state.user?.role !== 'admin' || !Number.isInteger(userId) || userId <= 0) return;
        permissionEditor.returnFocus = document.activeElement;
        permissionEditor.userId = userId;
        permissionEditor.saving = false;
        const dialog = document.getElementById('permission-dialog');
        document.getElementById('permission-title').textContent = '应用权限 · 用户 #' + userId;
        if (!dialog.open) dialog.showModal();
        document.getElementById('btn-permission-close').focus();
        await loadUserPermissions();
    }

    async function loadUserPermissions(savedMessage = '') {
        if (permissionEditor.saving || permissionEditor.userId === null || state.user?.role !== 'admin') return;
        const userId = permissionEditor.userId;
        const version = ++permissionEditor.version;
        const list = document.getElementById('permission-list');
        const status = document.getElementById('permission-status');
        const save = document.getElementById('btn-permission-save');
        const reload = document.getElementById('btn-permission-reload');
        list.innerHTML = '';
        list.inert = true;
        list.setAttribute('aria-busy', 'true');
        save.disabled = true;
        save.textContent = '保存权限';
        reload.disabled = true;
        status.textContent = savedMessage ? savedMessage + ' 正在重新加载…' : '正在加载应用权限…';
        try {
            const result = await api('GET', '/admin/users/' + userId + '/app-permissions');
            if (!permissionEditorCurrent(userId, version)) return;
            document.getElementById('permission-title').textContent = '应用权限 · ' + (result.user.display_name || result.user.username);
            permissionEditor.revision = result.revision;
            const items = result.items || [];
            list.innerHTML = items.length ? items.map(permissionRowHtml).join('') : '<p class="permission-empty">暂无应用可授权</p>';
            save.disabled = !items.some(item => !item.locked_reason);
            status.textContent = savedMessage || '选择权限后保存；管理员与应用所有者的固有权限不可撤销。';
        } catch (err) {
            if (permissionEditorCurrent(userId, version)) status.textContent = (savedMessage ? savedMessage + ' 重新加载失败：' : '加载失败：') + err.message;
        } finally {
            if (permissionEditorCurrent(userId, version)) {
                reload.disabled = false;
                list.inert = false;
                list.setAttribute('aria-busy', 'false');
            }
        }
    }

    async function saveUserPermissions() {
        const userId = permissionEditor.userId;
        const version = permissionEditor.version;
        const save = document.getElementById('btn-permission-save');
        if (permissionEditor.saving || save.disabled || userId === null || !permissionEditorCurrent(userId, version)) return;
        const list = document.getElementById('permission-list');
        const reload = document.getElementById('btn-permission-reload');
        const status = document.getElementById('permission-status');
        const payload = serializePermissions(list.querySelectorAll('select[data-app-id]'), permissionEditor.revision);
        if (!payload.permissions.length) {
            status.textContent = '权限没有变化';
            return;
        }
        if (payload.permissions.length > 256) {
            status.textContent = '每次最多修改 256 个应用，请分批保存。';
            return;
        }
        permissionEditor.saving = true;
        list.inert = true;
        save.disabled = true;
        reload.disabled = true;
        save.textContent = '保存中…';
        status.textContent = '正在保存应用权限…';
        try {
            await api('PUT', '/admin/users/' + userId + '/app-permissions', payload);
            if (!permissionEditorCurrent(userId, version)) return;
            permissionEditor.saving = false;
            save.textContent = '保存权限';
            await loadUserPermissions('权限已保存，撤销权限即时生效。');
        } catch (err) {
            if (permissionEditorCurrent(userId, version)) {
                if (err.status === 409) {
                    permissionEditor.saving = false;
                    await loadUserPermissions('授权已变更，已放弃过期编辑，请核对最新权限。');
                    return;
                }
                status.textContent = '保存失败：' + err.message;
                save.disabled = false;
            }
        } finally {
            if (permissionEditorCurrent(userId, version)) {
                permissionEditor.saving = false;
                list.inert = false;
                reload.disabled = false;
                save.textContent = '保存权限';
            }
        }
    }

    async function loadLogs(appId) {
        const isCurrent = currentView();
        if (!isCurrent() || state.currentAppId !== appId) return;
        const historyToggle = document.getElementById("app-log-history");
        if (historyToggle) historyToggle.onchange = function() { if (isCurrent()) loadLogs(appId); };
        try {
            const logs = await api("GET", `/apps/${appId}/logs?limit=1000&include_history=${!!document.getElementById("app-log-history")?.checked}`);
            if (!isCurrent()) return;
            if (!logs.items || logs.items.length === 0) {
                DOM.logOutput.innerHTML = "<code>当前范围暂无日志</code>";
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
            if (detailFailed(isCurrent, err)) return;
            DOM.logOutput.innerHTML = `<code style="color:var(--red-400)">加载日志失败: ${escapeHtml(err.message)}</code>`;
        }
    }

    async function scanApp(appId) {
        const isCurrent = currentView();
        if (!isCurrent() || state.currentAppId !== appId) return;
        DOM.scanResults.innerHTML = '<p style="color:var(--text-muted)">扫描中...</p>';
        try {
            const res = await api("POST", `/apps/${appId}/scan`);
            if (!isCurrent()) return;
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
            if (detailFailed(isCurrent, err)) return;
            DOM.scanResults.innerHTML = '<p style="color:var(--red-400)">扫描失败: ' + escapeHtml(err.message) + '</p>';
        }
    }

    // ============================================================
    //  运行时配置编辑器
    // ============================================================

    // -- ENV 环境变量编辑器 --

    async function loadAppEnv(appId) {
        const isCurrent = currentView();
        if (!isCurrent() || state.currentAppId !== appId) return;
        try {
            const res = await api("GET", "/apps/" + appId + "/env");
            if (!isCurrent()) return;
            var env = res.runtime_env || "";
            if (!env) {
                env = "# 环境变量 (key=value，每行一个)\n# 示例:\nLOG_LEVEL=DEBUG\nAPI_KEY=\nDB_HOST=\n";
            }
            const textarea = document.getElementById("app-runtime-env");
            if (textarea) textarea.value = env;
            const statusEl = document.getElementById("env-status");
            if (statusEl) statusEl.textContent = "已载入";
        } catch (err) {
            if (detailFailed(isCurrent, err)) return;
            const statusEl = document.getElementById("env-status");
            if (statusEl) statusEl.textContent = "载入失败: " + err.message;
        }
    }

    async function saveAppEnv(appId) {
        const isCurrent = currentView();
        if (!isCurrent() || state.currentAppId !== appId) return;
        const textarea = document.getElementById("app-runtime-env");
        if (!textarea) return;
        const statusEl = document.getElementById("env-status");
        try {
            await api("PUT", "/apps/" + appId + "/env", { runtime_env: textarea.value });
            if (!isCurrent()) return;
            if (statusEl) {
                statusEl.textContent = "已保存";
                statusEl.style.color = "var(--green-400)";
            }
            toast("环境变量已保存", "success");
        } catch (err) {
            if (detailFailed(isCurrent, err)) return;
            if (statusEl) {
                statusEl.textContent = "保存失败: " + err.message;
                statusEl.style.color = "var(--red-400)";
            }
            toast("保存失败: " + err.message, "error");
        }
    }

    // -- JSON 运行时配置编辑器 --

    var _configLoadVersion = 0;
    async function loadAppConfig(appId) {
        const version = ++_configLoadVersion;
        const token = state.token;
        const userId = state.user?.id;
        const isCurrent = () => state.currentAppId === appId && version === _configLoadVersion
            && token === state.token && userId === state.user?.id;
        const textarea = document.getElementById("app-runtime-config");
        if (textarea && textarea.dataset.appId !== appId) {
            textarea.value = "";
            textarea.dataset.appId = appId;
        }
        try {
            const res = await api("GET", "/apps/" + appId + "/config");
            if (!isCurrent()) return;
            if (textarea) textarea.value = JSON.stringify(res.runtime_config || {}, null, 2);
            const statusEl = document.getElementById("config-status");
            if (statusEl) statusEl.textContent = "已从 runtime_config.json 加载；需点击保存才能同步到平台";
        } catch (err) {
            if (!isCurrent()) return;
            if (err.status === 403 || err.status === 401) {
                detailFailed(isCurrent, err);
                return;
            }
            const statusEl = document.getElementById("config-status");
            if (statusEl) statusEl.textContent = "载入失败: " + err.message;
        }
    }

    async function saveAppConfig(appId) {
        const isCurrent = currentView();
        if (!isCurrent() || state.currentAppId !== appId) return;
        const textarea = document.getElementById("app-runtime-config");
        if (!textarea || textarea.dataset.appId !== appId) return;
        const statusEl = document.getElementById("config-status");
        try {
            const cfg = JSON.parse(textarea.value);
            await api("PUT", "/apps/" + appId + "/config", { runtime_config: cfg });
            if (!isCurrent()) return;
            if (statusEl) {
                statusEl.textContent = "已保存到平台，重启微应用后写入 runtime_config.json";
                statusEl.style.color = "var(--green-400)";
            }
            toast("JSON 配置已保存", "success");
        } catch (err) {
            if (detailFailed(isCurrent, err)) return;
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
        const isCurrent = currentView();
        if (!isCurrent() || state.user.role !== "admin") return;
        const historyToggle = document.getElementById("platform-log-history");
        if (historyToggle) historyToggle.onchange = loadPlatformLogs;
        // Check which log tab is active
        var logTypeEl = document.querySelector(".log-tab.active");
        _currentLogType = logTypeEl ? logTypeEl.dataset.logType : "platform";

        if (_currentLogType === "audit") {
            try {
                var output = document.getElementById("platform-log-output");
                var info = document.getElementById("log-file-info");
                if (output) output.innerHTML = "<code>加载审计日志...</code>";

                var res = await api("GET", "/admin/audit-logs?lines=500&include_history=" + !!document.getElementById("platform-log-history")?.checked);
                if (!isCurrent()) return;
                if (output) output.innerHTML = "<code>" + escapeHtml(res.content || "暂无审计日志") + "</code>";
                if (info) info.textContent = "审计日志: 共 " + (res.total_lines || 0) + " 条 | 存储: " + (res.file || "PostgreSQL");
                _logDataCache = res;
            } catch (err) {
                if (!isCurrent()) return;
                var output = document.getElementById("platform-log-output");
                if (output) output.innerHTML = "<code>加载失败: " + escapeHtml(err.message) + "</code>";
            }
            return;
        }

        try {
            const res = await api("GET", "/admin/logs?lines=500&include_history=" + !!document.getElementById("platform-log-history")?.checked);
            if (!isCurrent()) return;
            _logDataCache = res;

           // Populate log file selector
           const select = document.getElementById("platform-log-select");
           var info = document.getElementById("log-file-info");
           if (select) {
                var defaultKey = res.platform_log_file || ('platform.' + res.date + '.log');
                select.innerHTML = '<option value="' + defaultKey + '">平台日志（数据库' + (historyToggle && historyToggle.checked ? "，含历史" : "") + '）</option>';
                if (res.app_logs) {
                    res.app_logs.forEach(function(lf) {
                        var opt = document.createElement("option");
                        opt.value = lf.file;
                        opt.textContent = lf.file + " (" + lf.size_kb + " KB)";
                        select.appendChild(opt);
                    });
                }
                select.onchange = function() {
                    if (isCurrent()) displayLogContent(_logDataCache, select.value);
                };
            }

            displayLogContent(res, defaultKey);
            if (info) {
                var pl = res.platform_log || {};
                info.textContent = "运行日志: 共 " + (pl.total_lines || 0) + " 条" + (pl.shown_lines ? " (显示 " + pl.shown_lines + " 条)" : "");
            }
        } catch (err) {
            if (!isCurrent()) return;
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
                (pl.total_lines || 0) + " 条，显示最后 " + (pl.shown_lines || 0) + " 条</div>";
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
    const uploadRuntimeChoice = document.getElementById("upload-runtime-choice");
    if (uploadRuntimeChoice) uploadRuntimeChoice.addEventListener("change", function () {
        const oci = document.getElementById("upload-runtime-oci").checked;
        document.getElementById("upload-python-requirements").classList.toggle("hidden", oci);
        document.getElementById("upload-oci-requirements").classList.toggle("hidden", !oci);
    });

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
        const file = uploadFile;
        const isCurrent = currentView();
        const selectedRuntime = document.getElementById("upload-runtime-oci")?.checked ? "oci" : "python";
        if (uploadRuntimeChoice) uploadRuntimeChoice.disabled = true;
        try {
            DOM.uploadStatus.textContent = "正在预检应用包…";
            const preflight = await apiUpload('/apps/upload/preflight', file, pct => {
                if (isCurrent()) DOM.uploadProgressBar.style.width = `${pct}%`;
            }, {runtime_type:selectedRuntime});
            if (!isCurrent() || uploadFile !== file) return;
            DOM.uploadStatus.textContent = `预检通过：${preflight.name} v${preflight.version}，正在上传并准备运行环境...`;
           const res = await apiUpload("/apps/upload", file, (pct) => {
               DOM.uploadProgressBar.style.width = `${pct}%`;
                if (DOM.uploadPercent) DOM.uploadPercent.textContent = `${pct}%`;
                if (pct === 100) DOM.uploadStatus.textContent = "上传完成，正在校验并准备运行环境...";
           }, {runtime_type: selectedRuntime});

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
                if (el) el.scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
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
        } finally {
            if (uploadRuntimeChoice) uploadRuntimeChoice.disabled = false;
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

    let adminUserPage = 1;
    let adminUserRequest = 0;

    async function loadAdminUsers(page = 1) {
        if (state.user?.role !== 'admin' || state.currentPage !== 'admin-users') return;
        const isCurrent = currentView();
        const version = ++adminUserRequest;
        const keyword = DOM.adminUserSearch.value.trim();
        const role = document.getElementById('admin-role-filter').value;
        const params = new URLSearchParams({page, page_size: 50});
        if (keyword) params.set('keyword', keyword);
        if (role && role !== 'all') params.set('role', role);
        const previous = document.getElementById('admin-users-prev');
        const next = document.getElementById('admin-users-next');
        previous.disabled = next.disabled = true;
        DOM.adminUsersTable.textContent = '';
        try {
            const res = await api('GET', '/admin/users?' + params);
            if (!isCurrent() || version !== adminUserRequest) return;
            adminUsersData = res.items;
            adminUserPage = page;
            document.getElementById('admin-users-count').textContent = '匹配 ' + res.total + ' 个账号';
            previous.disabled = page <= 1;
            next.disabled = page * 50 >= res.total;
            document.getElementById('admin-users-page').textContent = page + ' / ' + Math.max(1, Math.ceil(res.total / 50));
            DOM.adminUsersTable.innerHTML = res.items.length ? res.items.map(renderUserRow).join('')
                : '<tr><td colspan="8">未找到匹配的用户</td></tr>';
        } catch (err) {
            if (isCurrent() && version === adminUserRequest) {
                document.getElementById('admin-users-count').textContent = '账号加载失败';
                DOM.adminUsersTable.innerHTML = '<tr><td colspan="8">' + escapeHtml(err.message) + '</td></tr>';
            }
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
            + "<td>" + (u.last_login_at ? formatTime(u.last_login_at) : "—") + "</td>"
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
            + "<button class=\"btn btn-sm\" data-action=\"user-permissions\" data-uid=\"" + u.id + "\">应用权限</button> "
            + "<button class=\"btn btn-sm\" data-action=\"user-sessions\" data-uid=\"" + u.id + "\">登录会话</button> "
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
    let reportUserSearchSerial = 0;
    let reportUserActiveIndex = -1;
    function closeReportUserOptions() {
        const options = document.getElementById("report-grant-user-options");
        options.hidden = true;
        document.getElementById("report-grant-user-search").setAttribute("aria-expanded", "false");
        reportUserActiveIndex = -1;
    }
    function selectReportGrantUser(user) {
        document.getElementById("report-grant-user").value = String(user.id);
        document.getElementById("report-grant-user-search").value = user.username + (user.display_name ? "（" + user.display_name + "）" : "");
        ++reportUserSearchSerial;
        closeReportUserOptions();
    }
    async function searchReportGrantUsers() {
        const serial = ++reportUserSearchSerial;
        const input = document.getElementById("report-grant-user-search");
        const keyword = input.value.trim();
        const users = await api("GET", "/admin/users?page_size=100&keyword=" + encodeURIComponent(keyword));
        if (serial !== reportUserSearchSerial || document.activeElement !== input) return;
        const options = document.getElementById("report-grant-user-options");
        options.replaceChildren();
        (users.items || []).forEach(user => {
            const option = document.createElement("button");
            option.type = "button";
            option.setAttribute("role", "option");
            option.textContent = user.username + (user.display_name ? "（" + user.display_name + "）" : "");
            option.addEventListener("mousedown", event => event.preventDefault());
            option.addEventListener("click", () => selectReportGrantUser(user));
            options.append(option);
        });
        if (!users.items?.length || users.total > 100) {
            const hint = document.createElement("div");
            hint.className = "reports-user-empty";
            hint.textContent = users.total > 100 ? "结果较多，请继续输入以缩小范围" : "没有匹配的账号";
            options.append(hint);
        }
        reportUserActiveIndex = -1;
        options.hidden = false;
        input.setAttribute("aria-expanded", "true");
    }
    let reportUserSearchTimer;
    const reportUserInput = document.getElementById("report-grant-user-search");
    reportUserInput.addEventListener("input", () => {
        ++reportUserSearchSerial;
        document.getElementById("report-grant-user").value = "";
        closeReportUserOptions();
        clearTimeout(reportUserSearchTimer);
        reportUserSearchTimer = setTimeout(() => searchReportGrantUsers().catch(error => {
            document.getElementById("report-grant-message").textContent = error.message;
        }), 250);
    });
    reportUserInput.addEventListener("focus", () => {
        if (!document.getElementById("report-grant-user").value) searchReportGrantUsers().catch(() => {});
    });
    reportUserInput.addEventListener("keydown", event => {
        const options = document.getElementById("report-grant-user-options");
        const entries = [...options.querySelectorAll('[role="option"]')];
        if (event.key === "Escape") { closeReportUserOptions(); return; }
        if (options.hidden || !entries.length) return;
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            reportUserActiveIndex = (reportUserActiveIndex + (event.key === "ArrowDown" ? 1 : -1) + entries.length) % entries.length;
            entries.forEach((option, index) => option.classList.toggle("active", index === reportUserActiveIndex));
            entries[reportUserActiveIndex].scrollIntoView({block:"nearest"});
        } else if (event.key === "Enter" && reportUserActiveIndex >= 0) {
            event.preventDefault();
            entries[reportUserActiveIndex].click();
        }
    });
    reportUserInput.addEventListener("blur", () => setTimeout(closeReportUserOptions, 150));

    let reportHistoryPage = 1;
    let reportHistoryRequest = 0;
    async function loadReportGrants() {
        const message = document.getElementById("report-grant-message");
        const grantApp = document.getElementById("report-grant-app");
        try {
            const catalog = await api("GET", "/reports/catalog");
            if (state.currentPage !== "admin-reports") return;
            grantApp.replaceChildren(new Option("选择应用", ""));
            catalog.forEach(app => grantApp.add(new Option(app.name, app.app_id)));
            message.textContent = catalog.length ? "" : "暂无支持生成报表的应用";
        } catch (error) { message.textContent = error.message; }
    }

    async function loadReports() {
        const request = ++reportHistoryRequest;
        const message = document.getElementById("report-message");
        const body = document.getElementById("report-list");
        try {
            const [catalog, history] = await Promise.all([api("GET", "/reports/catalog"), api("GET", "/reports?page=" + reportHistoryPage + "&page_size=20")]);
            if (request !== reportHistoryRequest || state.currentPage !== "reports") return;
            const reports = history.items || [];
            const totalPages = Math.max(1, Math.ceil(history.total / 20));
            if (reportHistoryPage > totalPages) { reportHistoryPage = totalPages; return loadReports(); }
            const pagination = document.getElementById("report-pagination");
            pagination.hidden = totalPages <= 1;
            document.getElementById("report-page-info").textContent = `共 ${history.total} 条 · 第 ${reportHistoryPage} / ${totalPages} 页`;
            document.getElementById("report-prev").disabled = reportHistoryPage <= 1;
            document.getElementById("report-next").disabled = reportHistoryPage >= totalPages;
            const appSelect = document.getElementById("report-app");
            appSelect.replaceChildren(new Option("选择报表应用", ""));
            catalog.forEach(app => appSelect.add(new Option(app.name + (app.running ? "" : "（未运行）"), app.app_id)));
            body.replaceChildren();
            if (!reports.length) {
                const row = document.createElement("tr");
                const cell = row.insertCell();
                cell.colSpan = 5;
                cell.className = "reports-empty";
                cell.textContent = "暂无报表记录。选择应用并生成第一份报表。";
                body.append(row);
            }
            reports.forEach(report => {
                const row = document.createElement("tr");
                const date = report.created_at ? new Date(report.created_at + (report.created_at.endsWith("Z") ? "" : "Z")) : null;
                const time = date && !Number.isNaN(date.getTime()) ? date.toLocaleString("zh-CN", {hour12: false}) : "—";
                [report.title, report.app_id, time].forEach(value => {
                    const cell = row.insertCell(); cell.textContent = value || "—";
                });
                const stateCell = row.insertCell();
                const state = document.createElement("span");
                const labels = {generating: "生成中", completed: "已完成", failed: "生成失败"};
                state.className = "report-state report-state--" + (labels[report.status] ? report.status : "failed");
                state.textContent = labels[report.status] || "状态未知";
                stateCell.append(state);
                const cell = row.insertCell();
                cell.className = "col-actions";
                if (report.status === "completed") {
                    const button = document.createElement("button");
                    button.className = "btn btn-sm";
                    button.textContent = "下载 Excel";
                    button.onclick = () => downloadReport(report.id);
                    cell.append(button);
                } else {
                    cell.textContent = "—";
                }
                body.append(row);
            });
            message.textContent = reports.some(report => report.status === "generating") ? "报表正在后台生成，完成后可下载" : "";
            if (reports.some(report => report.status === "generating")) {
                setTimeout(() => { if (state.currentPage === "reports") loadReports(); }, 5000);
            }
        } catch (error) { message.textContent = error.message; }
    }

    async function downloadReport(id) {
        const response = await fetch("/api/reports/" + id + "/download", {headers: {Authorization: "Bearer " + state.token}});
        if (!response.ok) { document.getElementById("report-message").textContent = "下载失败"; return; }
        const blob = await response.blob();
        const link = document.createElement("a");
        link.href = URL.createObjectURL(blob);
        link.download = "report-" + id + ".xlsx";
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 60000);
    }

    document.getElementById("report-refresh").addEventListener("click", loadReports);
    document.getElementById("report-prev").addEventListener("click", () => { if (reportHistoryPage > 1) { reportHistoryPage--; loadReports(); } });
    document.getElementById("report-next").addEventListener("click", () => { reportHistoryPage++; loadReports(); });
    document.getElementById("report-generate-form").addEventListener("submit", async event => {
        event.preventDefault();
        const message = document.getElementById("report-message");
        message.textContent = "正在生成报表…";
        try {
            await api("POST", "/reports", {app_id: document.getElementById("report-app").value, title: document.getElementById("report-title").value});
            reportHistoryPage = 1;
            await loadReports();
        } catch (error) { message.textContent = error.message; }
    });
    document.getElementById("report-grant-form").addEventListener("submit", async event => {
        event.preventDefault();
        const message = document.getElementById("report-grant-message");
        try {
            if (!document.getElementById("report-grant-user").value) {
                message.textContent = "请先从搜索结果中选择账号";
                reportUserInput.focus();
                return;
            }
            await api("PUT", "/reports/grants", {app_id: document.getElementById("report-grant-app").value, user_id: Number(document.getElementById("report-grant-user").value), can_generate: document.getElementById("report-can-generate").checked, can_download: document.getElementById("report-can-download").checked});
            message.textContent = "权限已保存";
        } catch (error) { message.textContent = error.message; }
    });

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

    let taskHistoryVersion = 0;

    async function loadTaskRuns(taskId) {
        if (state.currentPage !== 'tasks' || !['admin', 'developer'].includes(state.user?.role)) return;
        const isCurrent = currentView();
        const revision = ++taskHistoryVersion;
        const table = $('#task-run-items');
        $('#task-run-panel').hidden = false;
        $('#task-run-title').textContent = '任务 #' + taskId + ' 的最近执行记录';
        table.innerHTML = dashboardRows([], 5, '正在加载…');
        try {
            const data = await api('GET', '/tasks/' + encodeURIComponent(taskId) + '/runs');
            if (!isCurrent() || revision !== taskHistoryVersion) return;
            const labels = {running:'运行中', started:'启动成功', completed:'执行完成',
                interrupted:'中断', failed:'失败'};
            table.innerHTML = dashboardRows(data.items.map(run => '<tr>' + dashboardCells([
                formatTime(run.started_at), run.finished_at ? formatTime(run.finished_at) : '—',
                run.duration_seconds == null ? '—' : run.duration_seconds + ' 秒',
                labels[run.status] || run.status, run.detail || '—',
            ]) + '</tr>'), 5, '暂无执行记录');
        } catch (error) {
            if (isCurrent() && revision === taskHistoryVersion) table.textContent = error.message;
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
            actions = '<button type="button" class="btn btn-sm" data-action="task-runs" data-uid="'
                + escapeHtml(t.id) + '">执行记录</button> '
                + "<button class='btn btn-sm' onclick='editTask(" + t.id + ")' title='\u7f16\u8f91' style='font-size:13px;'>\u270f\ufe0f \u7f16\u8f91</button> "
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

const upgradePhaseLabels = {
    preflight: "预检中", queued: "已排队", claiming: "接收任务",
    verifying: "验签中", backing_up: "备份中", stopping: "停止服务",
    switching: "切换版本", migrating: "数据库迁移", starting: "启动服务",
    health_check: "健康检查", rolling_back: "正在回滚", succeeded: "升级成功",
    failed: "失败", rolled_back: "已自动回滚", canceled: "已取消",
    manual_database_recovery_required: "需要人工恢复数据库",
    status_unavailable: "状态暂不可用",
};
const terminalUpgradePhases = new Set([
    "succeeded", "failed", "rolled_back", "canceled", "manual_database_recovery_required",
]);
let upgradeHistoryPoll;
let upgradeHistoryVersion = 0;
let upgradeUploadTaskId = null;

async function loadUpgradeHistory(quiet = false, deadline = Date.now() + 30 * 60 * 1000) {
    clearTimeout(upgradeHistoryPoll);
    const requestVersion = ++upgradeHistoryVersion;
    const view = currentView();
    const isCurrent = () => view() && requestVersion === upgradeHistoryVersion;
    const poll = () => {
        if (isCurrent() && Date.now() < deadline) {
            upgradeHistoryPoll = setTimeout(() => {
                if (isCurrent()) loadUpgradeHistory(true, deadline);
            }, 4000);
        }
    };
    if (DOM.upgradeHistoryTable && !quiet) {
        DOM.upgradeHistoryTable.innerHTML = '<tr><td colspan="7" style="text-align:center;color:var(--text-muted);padding:24px;">加载中...</td></tr>';
    }
    try {
        var res = await api("GET", "/admin/upgrade/list");
        var items = res.items || [];
        if (!isCurrent() || !DOM.upgradeHistoryTable) return;
        const submitted = items.find(item => item.task_id && item.task_id === upgradeUploadTaskId);
        if (submitted && DOM.upgradeUploadStatus) {
            const phase = submitted.phase;
            const label = Object.hasOwn(upgradePhaseLabels, phase) ? upgradePhaseLabels[phase] : "状态未知";
            DOM.upgradeUploadStatus.textContent = label + " · 任务编号 " + submitted.task_id;
            DOM.upgradeUploadStatus.style.color = phase === "succeeded" ? "var(--green-400)"
                : phase === "failed" || phase === "manual_database_recovery_required"
                    ? "var(--red-400)" : "var(--text-muted)";
        }
        if (items.length === 0) {
            DOM.upgradeHistoryTable.innerHTML = '<tr><td colspan="7"><div class="empty-state"><p>暂无升级记录</p></div></td></tr>';
        } else {
            DOM.upgradeHistoryTable.innerHTML = items.map(function(u, idx) {
                const phase = u.task_id ? u.phase : u.status;
                const statusCls = ["applied", "succeeded"].includes(phase) ? "badge-running"
                    : ["failed", "manual_database_recovery_required"].includes(phase) ? "badge-error" : "badge-stopped";
                const statusLabel = (u.task_id ? upgradePhaseLabels[phase]
                    : { pending: "待应用", applied: "已应用", failed: "失败" }[phase]) || "状态未知";
                var fileSize = u.file_size > 1024*1024 ? (u.file_size/1024/1024).toFixed(1)+"MB" : (u.file_size/1024).toFixed(1)+"KB";
                return '<tr>'
                    + '<td>' + (idx + 1) + '</td>'
                    + '<td><strong>' + escapeHtml(u.version) + '</strong></td>'
                    + '<td style="max-width:200px;overflow:hidden;text-overflow:ellipsis;">' + escapeHtml(u.file_name) + '</td>'
                    + '<td>' + fileSize + '</td>'
                    + '<td>' + escapeHtml(u.description || "-") + '</td>'
                    + '<td><span class="badge ' + statusCls + '">' + escapeHtml(statusLabel) + '</span></td>'
                    + '<td>' + formatTime(u.created_at) + '</td>'
                    + '</tr>';
            }).join("");
        }
        if (items.some(item => item.task_id && !terminalUpgradePhases.has(item.phase))) poll();
    } catch (err) {
        if (!isCurrent()) return;
        if (quiet && err.status !== 401 && err.status !== 403) poll();
        if (DOM.upgradeHistoryTable && !quiet) {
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


// ============================================================
//  管理员重置用户密码
// ============================================================
window.resetUserPassword = async function (userId, username) {
    const isCurrent = currentView();
    const version = resetPasswordVersion;
    const canShowResult = () => isCurrent() && version === resetPasswordVersion
        && matchesSession(storedSession(), state.token, state.user, state.sessionId);
    if (state.user?.role !== "admin" || !canShowResult()) return;
    if (!confirm("确定要重置用户 \"" + username + "\" 的密码吗？\n\n将自动生成16位随机密码，当前密码将失效。")) return;

    try {
        var res = await api("POST", "/admin/users/" + userId + "/reset-password");
        if (!canShowResult()) return;
        // Show the new password
        document.getElementById("rp-username").textContent = res.username;
        document.getElementById("rp-new-password").value = res.new_password;
        document.getElementById("rp-error").textContent = "";
        document.getElementById("reset-password-modal").classList.remove("hidden");
        toast("密码已重置: " + res.username, "success");
    } catch (err) {
        if (canShowResult()) toast("重置失败: " + err.message, "error");
    }
};


// 处理管理员重置用户密码（从 data-action 委托调用）
function handleResetPassword(userId) {
    var user = adminUsersData.find(function(u) { return u.id === userId; });
    var username = user ? user.username : ('#' + userId);
    // 将确认和重置逻辑委托给 resetUserPassword
    resetUserPassword(userId, username);
}

let resetPasswordVersion = 0;
function closeResetPwdModal() {
    resetPasswordVersion++;
    document.getElementById("reset-password-modal").classList.add("hidden");
    document.getElementById("rp-username").textContent = "";
    document.getElementById("rp-new-password").value = "";
    document.getElementById("rp-error").textContent = "";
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

    // Session management presentation
    let sessionUiVersion = 0;
    let adminSessionUiVersion = 0;
    let sessionUiController = null;
    let adminSessionUiController = null;
    let adminSessionUserId = null;
    let sessionUiReturnFocus = null;
    let adminSessionUiReturnFocus = null;

    function sessionState(item) {
        if (item.current) return 'current';
        return item.revoked_at ? 'revoked' : 'active';
    }

    function appendSessionMeta(parent, label, value) {
        const node = document.createElement('span');
        node.textContent = label + '：' + (value || '—');
        parent.appendChild(node);
    }

    function renderSessionLedger(container, items, options = {}) {
        container.textContent = '';
        if (!items.length) {
            const empty = document.createElement('p');
            empty.className = 'session-help';
            empty.textContent = '暂无登录会话';
            container.appendChild(empty);
            return;
        }
        for (const item of items) {
            const row = document.createElement('article');
            row.className = 'session-ledger-row';
            row.dataset.sessionState = sessionState(item);
            const rail = document.createElement('span');
            rail.className = 'session-status-rail';
            rail.setAttribute('aria-hidden', 'true');
            const content = document.createElement('div');
            const heading = document.createElement('div');
            heading.className = 'session-device';
            const name = document.createElement('span');
            name.textContent = item.device_label || item.user_agent || '未知设备';
            heading.appendChild(name);
            if (item.current) {
                const current = document.createElement('span');
                current.className = 'session-current';
                current.textContent = '当前设备';
                heading.appendChild(current);
            }
            const meta = document.createElement('div');
            meta.className = 'session-meta';
            appendSessionMeta(meta, 'IP', item.client_ip);
            appendSessionMeta(meta, '最近活动', formatTime(item.last_seen_at));
            appendSessionMeta(meta, '登录时间', formatTime(item.created_at));
            appendSessionMeta(meta, '到期时间', formatTime(item.expires_at));
            if (item.revoked_at) appendSessionMeta(meta, '已撤销', formatTime(item.revoked_at));
            content.appendChild(heading); content.appendChild(meta);
            row.appendChild(rail); row.appendChild(content);
            if (!item.revoked_at && (!item.current || options.admin)) {
                const revoke = document.createElement('button');
                revoke.type = 'button'; revoke.className = 'btn btn-sm btn-danger';
                revoke.textContent = item.current ? '强制退出' : (options.admin ? '强制退出' : '退出此设备');
                revoke.addEventListener('click', () => options.onRevoke?.(item.session_id, revoke));
                row.appendChild(revoke);
            }
            container.appendChild(row);
        }
    }

    function sessionRequestCurrent(version, token, userId) {
        return version === sessionUiVersion && token === state.token && userId === state.user?.id
            && document.getElementById('session-dialog').open;
    }

    function closeSessionDialog() {
        sessionUiVersion++;
        sessionUiController?.abort(); sessionUiController = null;
        const dialog = document.getElementById('session-dialog');
        dialog.close();
        document.getElementById('session-list').textContent = '';
        document.getElementById('session-status').textContent = '';
        if (sessionUiReturnFocus?.isConnected !== false) sessionUiReturnFocus?.focus();
        sessionUiReturnFocus = null;
    }

    async function openSessionDialog() {
        if (!state.token || !state.user) return;
        sessionUiReturnFocus = document.activeElement;
        const dialog = document.getElementById('session-dialog');
        if (!dialog.open) dialog.showModal();
        document.getElementById('btn-session-close').focus();
        await loadOwnSessions();
    }

    async function loadOwnSessions(message = '') {
        const token = state.token, userId = state.user?.id, version = ++sessionUiVersion;
        sessionUiController?.abort(); sessionUiController = new AbortController();
        const list = document.getElementById('session-list'), status = document.getElementById('session-status');
        list.textContent = ''; list.setAttribute('aria-busy', 'true'); status.textContent = message || '正在读取登录设备…';
        try {
            const result = await api('GET', '/auth/sessions', null, sessionUiController.signal, token);
            if (!sessionRequestCurrent(version, token, userId)) return;
            renderSessionLedger(list, result.items || [], {onRevoke: revokeOwnSession});
            status.textContent = message || '会话列表已更新';
        } catch (err) {
            if (sessionRequestCurrent(version, token, userId) && err.name !== 'AbortError') status.textContent = '加载失败：' + err.message;
        } finally { if (sessionRequestCurrent(version, token, userId)) list.setAttribute('aria-busy', 'false'); }
    }

    async function revokeOwnSession(sessionId, button) {
        if (!confirm('确定退出这个设备？该设备需要重新登录。')) return;
        const token=state.token,userId=state.user?.id,version=sessionUiVersion;
        button.disabled = true;
        try { await api('DELETE', '/auth/sessions/' + encodeURIComponent(sessionId),null,undefined,token);if(sessionRequestCurrent(version,token,userId))await loadOwnSessions('设备已退出'); }
        catch (err) { if(sessionRequestCurrent(version,token,userId)){button.disabled = false; document.getElementById('session-status').textContent = '退出失败：' + err.message;} }
    }

    function adminSessionRequestCurrent(version, token, userId) {
        return version === adminSessionUiVersion && token === state.token && state.user?.role === 'admin'
            && userId === adminSessionUserId && document.getElementById('admin-session-dialog').open;
    }

    function closeAdminSessionDialog() {
        adminSessionUiVersion++;
        adminSessionUiController?.abort(); adminSessionUiController = null; adminSessionUserId = null;
        document.getElementById('admin-session-dialog').close();
        document.getElementById('admin-session-list').textContent = '';
        document.getElementById('admin-session-status').textContent = '';
        if (adminSessionUiReturnFocus?.isConnected !== false) adminSessionUiReturnFocus?.focus();
        adminSessionUiReturnFocus = null;
    }

    async function openAdminSessionDialog(userId) {
        if (state.user?.role !== 'admin' || !Number.isInteger(userId)) return;
        adminSessionUiReturnFocus = document.activeElement; adminSessionUserId = userId;
        const dialog = document.getElementById('admin-session-dialog'); if (!dialog.open) dialog.showModal();
        document.getElementById('admin-session-title').textContent = '用户 #' + userId + ' · 登录会话';
        document.getElementById('btn-admin-session-close').focus();
        await loadAdminSessions();
    }

    function openUserSessionManager(userId) {
        if (state.user?.id === userId) return openSessionDialog();
        return openAdminSessionDialog(userId);
    }

    async function loadAdminSessions(message = '') {
        const userId = adminSessionUserId, token = state.token, version = ++adminSessionUiVersion;
        if (state.user?.role !== 'admin' || userId === null) return;
        adminSessionUiController?.abort(); adminSessionUiController = new AbortController();
        const list = document.getElementById('admin-session-list'), status = document.getElementById('admin-session-status');
        list.textContent = ''; list.setAttribute('aria-busy', 'true'); status.textContent = message || '正在读取用户会话…';
        try {
            const result = await api('GET', '/admin/users/' + userId + '/sessions', null, adminSessionUiController.signal, token);
            if (!adminSessionRequestCurrent(version, token, userId)) return;
            renderSessionLedger(list, result.items || [], {admin:true,onRevoke:(sid,button)=>revokeAdminSession(userId,sid,button)});
            status.textContent = message || '会话列表已更新';
        } catch (err) { if (adminSessionRequestCurrent(version, token, userId) && err.name !== 'AbortError') status.textContent = '加载失败：' + err.message; }
        finally { if (adminSessionRequestCurrent(version, token, userId)) list.setAttribute('aria-busy', 'false'); }
    }

    async function revokeAdminSession(userId, sessionId, button) {
        if (!confirm('确定强制退出这个设备？')) return;
        const token=state.token,actorId=state.user?.id,version=adminSessionUiVersion;
        button.disabled = true;
        try { await api('DELETE','/admin/users/' + userId + '/sessions/' + encodeURIComponent(sessionId),null,undefined,token);if(adminSessionRequestCurrent(version,token,userId)&&actorId===state.user?.id)await loadAdminSessions('设备已强制退出'); }
        catch (err) { if(adminSessionRequestCurrent(version,token,userId)&&actorId===state.user?.id){button.disabled=false; document.getElementById('admin-session-status').textContent='操作失败：'+err.message;} }
    }

    const POLICY_FIELDS = ['account_failure_limit','account_lock_seconds','ip_attempt_limit','ip_window_seconds',
        'session_lifetime_seconds','session_idle_seconds','session_touch_seconds','retention_seconds','prune_batch_size'];
    let policyRequestVersion = 0;
    let policyController = null;
    function policyForm() { return document.getElementById('security-policy-form'); }
    function setPolicyForm(policy) { for (const key of POLICY_FIELDS) { const input=policyForm().elements.namedItem(key);input.value=String(policy[key]/Number(input.dataset.multiplier||1)); } }
    function readPolicyForm() {
        const policy = {}; for (const key of POLICY_FIELDS) { const input=policyForm().elements.namedItem(key);policy[key]=Number(input.value)*Number(input.dataset.multiplier||1); }
        const bounds={account_failure_limit:[3,20],account_lock_seconds:[60,86400],ip_attempt_limit:[3,100],ip_window_seconds:[10,3600],session_lifetime_seconds:[3600,604800],session_idle_seconds:[300,86400],session_touch_seconds:[10,3600],retention_seconds:[3600,31536000],prune_batch_size:[1,5000]};
        for (const key of POLICY_FIELDS) if (!Number.isInteger(policy[key]) || policy[key]<bounds[key][0] || policy[key]>bounds[key][1]) throw new Error('请检查“'+policyForm().elements.namedItem(key).parentElement.textContent.trim()+'”的范围');
        if (policy.session_idle_seconds >= policy.session_lifetime_seconds) throw new Error('空闲期限必须小于会话期限');
        if (policy.session_touch_seconds >= policy.session_idle_seconds) throw new Error('活动写入间隔必须小于空闲期限');
        return policy;
    }
    async function loadSecurityPolicy() {
        if (state.user?.role !== 'admin' || state.currentPage !== 'admin-security') return;
        const token=state.token,userId=state.user.id,version=++policyRequestVersion,status=document.getElementById('security-policy-status');
        const button = document.getElementById('btn-security-policy-save');
        policyController?.abort();policyController=new AbortController();
        button.disabled = true;
        status.textContent='正在加载安全策略…';
        try { const result=await api('GET','/admin/security-policy',null,policyController.signal,token); if(version!==policyRequestVersion||token!==state.token||userId!==state.user?.id)return; setPolicyForm(result);button.disabled=false;status.textContent='安全策略已加载'; }
        catch(err){if(version===policyRequestVersion&&token===state.token)status.textContent='加载失败：'+err.message;}
    }
    async function saveSecurityPolicy(event) {
        event.preventDefault(); if(state.user?.role!=='admin'||state.currentPage!=='admin-security')return;
        const button=document.getElementById('btn-security-policy-save'),status=document.getElementById('security-policy-status'); let payload;
        if (button.disabled) return;
        try{payload=readPolicyForm();}catch(err){status.textContent=err.message;return;}
        const token=state.token,userId=state.user.id,version=++policyRequestVersion;policyController?.abort();policyController=new AbortController();
        button.disabled=true;status.textContent='正在保存安全策略…';
        try{const result=await api('PUT','/admin/security-policy',payload,policyController.signal,token);if(version!==policyRequestVersion||token!==state.token||userId!==state.user?.id)return;setPolicyForm(result);status.textContent='安全策略已保存并立即生效';}
        catch(err){if(version===policyRequestVersion&&token===state.token&&err.name!=='AbortError')status.textContent='保存失败：'+err.message;}finally{if(version===policyRequestVersion)button.disabled=false;}
    }

    async function loadRegistrationSetting() {
        await changeRegistrationSetting(false);
    }

    async function changeRegistrationSetting(saving) {
        if (state.user?.role !== 'admin' || state.currentPage !== 'admin-security') return;
        const isCurrent = currentView();
        const control = $('#registration-setting');
        const status = $('#registration-setting-status');
        if (saving && control.disabled) return;
        const desired = control.checked;
        control.disabled = true;
        status.textContent = saving ? '正在保存…' : '正在加载…';
        let loaded = false;
        try {
            const {enabled} = await api(saving ? 'PUT' : 'GET', '/admin/registration',
                saving ? {enabled: desired} : null);
            if (!isCurrent()) return;
            control.checked = enabled;
            registrationVisibilityVersion++;
            applyRegistrationVisibility(enabled);
            loaded = true;
            status.textContent = enabled ? '访客可以自行注册' : '访客注册已关闭';
        } catch (error) {
            if (!isCurrent()) return;
            if (saving) control.checked = !desired;
            status.textContent = '设置失败：' + error.message;
        } finally {
            if (isCurrent()) control.disabled = !(loaded || saving);
        }
    }

    const LOGIN_ACCESS_FIELDS = ['ip_blacklist', 'ip_whitelist', 'account_blacklist', 'account_whitelist'];

    async function editLoginAccess(event) {
        event?.preventDefault();
        if (state.user?.role !== 'admin' || state.currentPage !== 'admin-security') return;
        const isCurrent = currentView();
        const form = document.getElementById('login-access-form');
        const save = document.getElementById('btn-login-access-save');
        const reload = document.getElementById('btn-login-access-reload');
        const status = document.getElementById('login-access-status');
        const saving = event?.type === 'submit';
        if (saving && save.disabled) return;

        let payload = null;
        if (saving) {
            payload = Object.fromEntries(LOGIN_ACCESS_FIELDS.map(key => [
                key, form.elements.namedItem(key).value.split(/\r?\n/).map(value => value.trim()).filter(Boolean),
            ]));
            if (Object.values(payload).some(values => values.length > 100)) {
                status.textContent = '每份名单最多填写 100 条';
                return;
            }
        }

        save.disabled = true;
        reload.disabled = true;
        status.textContent = saving ? '正在保存登录名单…' : '正在加载登录名单…';
        let allowSave = saving;
        try {
            const rules = await api(saving ? 'PUT' : 'GET', '/admin/login-access', payload);
            if (!isCurrent()) return;
            for (const key of LOGIN_ACCESS_FIELDS) {
                form.elements.namedItem(key).value = rules[key].join('\n');
            }
            allowSave = true;
            status.textContent = saving ? '登录名单已保存并立即生效' : '';
        } catch (error) {
            if (isCurrent()) status.textContent = (saving ? '保存失败：' : '加载失败：') + error.message;
        } finally {
            if (isCurrent()) {
                save.disabled = !allowSave;
                reload.disabled = false;
            }
        }
    }

    function loadLoginAccess() {
        return editLoginAccess();
    }
    // End session management

    let managedApps = [];
    const managedGrantPath = (appId, operation, userId) => '/admin/managed-apis/'
        + [appId, operation, 'grants', userId].map(encodeURIComponent).join('/');

    function currentManagedOperation() {
        const app = managedApps.find(item => item.app_id === $('#managed-api-app').value);
        return app?.operations.find(item => item.operation === $('#managed-api-operation').value);
    }

    function updateManagedOperation() {
        const endpoint = currentManagedOperation();
        const scoped = endpoint?.scope_mode === 'rows';
        for (const field of $('#managed-api-grant-form').querySelectorAll('[data-managed-scope]')) {
            field.classList.toggle('hidden', !scoped);
        }
        $('.managed-grant-scope').classList.toggle('is-fixed-scope', !!endpoint && !scoped);
        $('#managed-api-endpoint').textContent = endpoint
            ? 'GET ' + endpoint.path
            : '所选微应用尚未登记只读接口';
        $('#managed-scope-hint').textContent = !endpoint
            ? '先选择接口以查看可配置的数据范围。'
            : scoped ? '可限定数据表、字段和行过滤；留空的条件按接口规则处理。'
                : '此接口的数据范围由微应用预先定义，仅需设置有效期。';
        $('#btn-save-managed-grant').disabled = !endpoint;
    }

    function updateManagedApp(preferredOperation) {
        const select = $('#managed-api-operation');
        const app = managedApps.find(item => item.app_id === $('#managed-api-app').value);
        const operations = app?.operations || [];
        select.innerHTML = '<option value="">选择接口</option>' + operations.map(op =>
            '<option value="' + escapeHtml(op.operation) + '">' + escapeHtml(op.label) + '</option>').join('');
        select.value = typeof preferredOperation === 'string' ? preferredOperation : '';
        select.disabled = operations.length === 0;
        updateManagedOperation();
    }

    function renderManagedApis(data) {
        const appSelect = $('#managed-api-app');
        const priorApp = appSelect.value;
        const priorOperation = $('#managed-api-operation').value;
        managedApps = data.apps || [];
        $('#managed-app-count').textContent = managedApps.filter(app => app.operations?.length).length;
        $('#managed-grant-count').textContent = (data.grants || []).length;
        $('#managed-audit-count').textContent = (data.audit || []).length;
        $('#managed-grants-count').textContent = '共 ' + (data.grants || []).length + ' 条授权';
        appSelect.innerHTML = '<option value="">选择微应用</option>' + managedApps.map(app =>
            '<option value="' + escapeHtml(app.app_id) + '">' + escapeHtml(app.name)
            + ' (' + escapeHtml(app.app_id) + ')</option>').join('');
        appSelect.value = priorApp;
        updateManagedApp(priorOperation);
        $('#managed-api-grants').innerHTML = data.grants.map(grant => {
            const scope = grant.scope.table
                ? grant.scope.table + ' · ' + grant.scope.columns.join('、')
                    + (grant.scope.filters.length ? ' · ' + grant.scope.filters.map(rule => rule.column + '=' + rule.value).join('、') : '')
                : '接口固定范围';
            const values = [grant.username + ' (#' + grant.user_id + ')', grant.app_id + ' / ' + grant.operation,
                scope, grant.expires_at ? formatHealthTime(grant.expires_at) : '长期'];
            return '<tr>' + values.map(value => '<td>' + escapeHtml(value) + '</td>').join('')
                + '<td><button type="button" class="btn btn-sm" data-action="revoke-managed-api" data-uid="'
                + escapeHtml(grant.user_id) + '" data-appid="' + escapeHtml(grant.app_id)
                + '" data-operation="' + escapeHtml(grant.operation) + '">撤销</button></td></tr>';
        }).join('') || '<tr><td colspan="5">暂无授权</td></tr>';
        const actions = {grant:'授权', revoke:'撤销', invoke:'调用'};
        const results = {success:'成功', failure:'失败', denied:'拒绝'};
        $('#managed-api-audit').innerHTML = data.audit.map(entry => '<tr>' + [
            formatHealthTime(entry.created_at), entry.target_user_id ? entry.user_id + ' → ' + entry.target_user_id : entry.user_id, entry.app_id + ' / ' + entry.operation,
            actions[entry.action] || entry.action, results[entry.result] || entry.result,
        ].map(value => '<td>' + escapeHtml(value) + '</td>').join('') + '</tr>').join('')
            || '<tr><td colspan="5">暂无接口审计记录</td></tr>';
    }

    async function loadMyManagedAccess() {
        if (state.currentPage !== 'managed-apis' || state.user?.role === 'admin') return;
        const isCurrent = currentView();
        const body = $('#managed-api-my-list');
        const status = $('#managed-api-my-status');
        body.replaceChildren();
        status.textContent = '正在加载接口';
        try {
            const data = await api('GET', '/managed/access');
            if (!isCurrent() || state.currentPage !== 'managed-apis') return;
            if (!data.allowed) { navigate('dashboard'); return; }
            (data.items || []).forEach(item => {
                const row = body.insertRow();
                [item.app_name, item.label, item.path,
                 item.permission === 'granted' ? '已授权调用' : '应用开发者（调用需授权）',
                 item.expires_at ? formatHealthTime(item.expires_at) : item.permission === 'granted' ? '长期' : '—',
                ].forEach(value => { const cell = row.insertCell(); cell.textContent = value || '—'; });
            });
            if (!data.items?.length) {
                const row = body.insertRow();
                const cell = row.insertCell(); cell.colSpan = 5;
                cell.textContent = '暂无可查看的接口。应用开发者可在上传应用时登记只读接口。';
            }
            status.textContent = '';
        } catch (error) { if (isCurrent()) status.textContent = error.message; }
    }

    async function loadManagedApis(message = '') {
        if (state.user?.role !== 'admin' || !['managed-apis', 'admin-api-records'].includes(state.currentPage)) return;
        const isCurrent = currentView();
        $('#btn-save-managed-grant').disabled = true;
        try {
            const data = await api('GET', '/admin/managed-apis');
            if (!isCurrent()) return;
            renderManagedApis(data);
            $(state.currentPage === 'managed-apis' ? '#managed-api-status' : '#managed-api-records-status').textContent = message;
        } catch (error) {
            if (isCurrent()) $(state.currentPage === 'managed-apis' ? '#managed-api-status' : '#managed-api-records-status').textContent = error.message;
        }
    }

    let managedUserSearchVersion = 0;
    let managedUserSearchTimer;
    let managedUserActiveIndex = -1;

    function closeManagedUserOptions() {
        $('#managed-user-options').hidden = true;
        $('#managed-user-search').setAttribute('aria-expanded', 'false');
        managedUserActiveIndex = -1;
    }

    function selectManagedUser(user) {
        $('#managed-api-user').value = String(user.id);
        $('#managed-user-search').value = user.username + (user.display_name ? ' · ' + user.display_name : '');
        ++managedUserSearchVersion;
        closeManagedUserOptions();
    }

    async function loadManagedUsers() {
        if (state.user?.role !== 'admin' || state.currentPage !== 'managed-apis') return;
        const revision = ++managedUserSearchVersion;
        const isCurrent = currentView();
        const input = $('#managed-user-search');
        try {
            const keyword = input.value.trim();
            const data = await api('GET', '/admin/users?page_size=25&keyword=' + encodeURIComponent(keyword));
            if (!isCurrent() || revision !== managedUserSearchVersion || document.activeElement !== input) return;
            const options = $('#managed-user-options');
            options.replaceChildren();
            (data.items || []).forEach(user => {
                const option = document.createElement('button');
                option.type = 'button';
                option.setAttribute('role', 'option');
                option.textContent = user.username + (user.display_name ? ' · ' + user.display_name : '');
                option.addEventListener('mousedown', event => event.preventDefault());
                option.addEventListener('click', () => selectManagedUser(user));
                options.append(option);
            });
            if (!data.items?.length || data.total > 25) {
                const hint = document.createElement('div');
                hint.className = 'reports-user-empty';
                hint.textContent = data.total > 25 ? '结果较多，请继续输入以缩小范围' : '没有匹配的用户';
                options.append(hint);
            }
            managedUserActiveIndex = -1;
            options.hidden = false;
            input.setAttribute('aria-expanded', 'true');
        } catch (error) {
            if (isCurrent() && revision === managedUserSearchVersion) $('#managed-api-status').textContent = error.message;
        }
    }

    async function saveManagedGrant(event, preview = false) {
        event.preventDefault();
        if (state.user?.role !== 'admin' || state.currentPage !== 'managed-apis') return;
        const isCurrent = currentView();
        const save = $('#btn-save-managed-grant');
        const endpoint = currentManagedOperation();
        if (save.disabled || !endpoint) return;
        const scoped = endpoint.scope_mode === 'rows';
        const form = $('#managed-api-grant-form');
        if (!form.reportValidity()) return;
        if (!$('#managed-api-user').value) {
            $('#managed-api-status').textContent = '请从搜索结果中选择授权用户';
            $('#managed-user-search').focus();
            return;
        }
        const value = key => form.elements.namedItem(key).value.trim();
        const lines = key => value(key).split(/\r?\n/).map(line => line.trim()).filter(Boolean);
        const filters = [];
        for (const line of scoped ? lines('filters') : []) {
            const index = line.indexOf('=');
            if (index <= 0) {
                $('#managed-api-status').textContent = '行过滤格式为 字段=值';
                return;
            }
            filters.push({column: line.slice(0, index).trim(), op:'eq', value:line.slice(index + 1).trim()});
        }
        save.disabled = true;
        try {
            const path = managedGrantPath(value('app_id'), value('operation'), value('user_id'));
            const body = {scope:scoped ? {table:value('table'), columns:lines('columns'), filters} : {},
                valid_days:value('valid_days') ? Number(value('valid_days')) : null};
            const result = await api(preview ? 'POST' : 'PUT', path + (preview ? '/preview' : ''), body);
            if (!isCurrent()) return;
            if (preview) {
                const range = result.scope.table
                    ? [result.scope.table, result.scope.columns.join('、'),
                        result.scope.filters.map(rule => rule.column + '=' + rule.value).join('、') || '无行过滤'].join(' · ')
                    : '接口固定范围';
                $('#managed-api-preview').textContent = [
                    result.username + ' → ' + result.app_name + ' / ' + result.operation_label,
                    range,
                    result.valid_days ? '有效期 ' + result.valid_days + ' 天' : '长期有效',
                    '校验通过。尚未保存授权，未读取业务数据。',
                ].join('\n');
                save.disabled = !currentManagedOperation();
            } else {
                $('#managed-api-preview').textContent = '';
                await loadManagedApis('授权已保存');
            }
        } catch (error) {
            if (isCurrent()) {
                save.disabled = false;
                $('#managed-api-status').textContent = error.message;
            }
        }
    }

    async function revokeManagedGrant(button) {
        if (state.user?.role !== 'admin' || state.currentPage !== 'admin-api-records') return;
        if (!confirm('撤销该用户的接口授权？')) return;
        const isCurrent = currentView();
        button.disabled = true;
        try {
            await api('DELETE', managedGrantPath(button.dataset.appid, button.dataset.operation, button.dataset.uid));
            if (isCurrent()) await loadManagedApis('授权已撤销');
        } catch (error) {
            if (isCurrent()) {
                button.disabled = false;
                $('#managed-api-records-status').textContent = error.message;
            }
        }
    }

    function escapeHtml(str) {
        return String(str ?? '').replace(/[&<>"']/g, char => ({
            '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'
        })[char]);
    }

    // ============================================================
    //  修改密码弹窗
    // ============================================================
    let changePasswordVersion = 0;
    let passwordChangePending = null;
    const PASSWORD_DEADLINE = 15000;
    const ROTATION_KEY = "mc-password-rotation";

    function cancelPasswordChange() {
        const request = passwordChangePending;
        if (!request) return;
        passwordChangePending = null;
        clearTimeout(request.deadline);
        request.controller.abort();
        // clearSession must scrub the document before accessing browser storage.
        Promise.resolve().then(() => {
            try {
                if (localStorage.getItem(ROTATION_KEY) === request.lease) localStorage.removeItem(ROTATION_KEY);
            } catch { /* The lease expires independently of its writer. */ }
        });
    }

    function invalidateUnauthorizedSession(session) {
        const invalidate = () => {
            const sharedRevoked = markSharedLogout(session);
            return withCredentialLock(exclusive => {
                if (exclusive) return removeStoredCredentials(session);
                return sharedRevoked;
            }).catch(() => false);
        };
        try {
            const lease = JSON.parse(localStorage.getItem(ROTATION_KEY) || "null");
            const remaining = lease?.expires - Date.now();
            if (lease?.sessionId === session.sessionId && remaining > 0 && remaining <= PASSWORD_DEADLINE) {
                // Password rotation invalidates the old token before its HTTP success reaches the submitter.
                setTimeout(invalidate, remaining);
                return;
            }
        } catch { /* No readable rotation lease. Compare ownership before cleanup. */ }
        invalidate();
    }

    function closeChangePasswordModal() {
        cancelPasswordChange();
        changePasswordVersion++;
        document.getElementById("change-password-modal").classList.add("hidden");
        document.getElementById("change-password-form").reset();
        document.getElementById("cp-error").textContent = "";
    }

    function showChangePasswordModal(forced) {
        var modal = document.getElementById("change-password-modal");
        if (modal) {
            if (forced && !modal.classList.contains("hidden") &&
                !document.getElementById("cp-warning").classList.contains("hidden")) return;
            cancelPasswordChange();
            changePasswordVersion++;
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

        const token = state.token;
        const user = state.user;
        const sessionId = state.sessionId;
        const sameSession = () => {
            if (!token || state.token !== token || state.user !== user || state.sessionId !== sessionId) return false;
            if (matchesSession(storedSession(), token, user, sessionId)) return true;
            clearSession();
            return false;
        };
        if (!sameSession() || passwordChangePending) return;
        const isCurrent = currentView();
        const version = changePasswordVersion;
        const sameDialog = () => version === changePasswordVersion && isCurrent();
        const request = {
            controller: new AbortController(),
            lease: JSON.stringify({sessionId, operation: newSessionId(), expires: Date.now() + PASSWORD_DEADLINE}),
        };
        passwordChangePending = request;
        try { localStorage.setItem(ROTATION_KEY, request.lease); } catch { /* Local cancellation still works. */ }
        request.deadline = setTimeout(() => {
            if (passwordChangePending !== request) return;
            cancelPasswordChange();
            if (version === changePasswordVersion)
                errEl.textContent = "请求超时，修改结果尚未确认。可以重试，或使用新密码重新登录。";
        }, PASSWORD_DEADLINE);
        api("POST", "/auth/change-password", { old_password: oldPwd, new_password: newPwd }, request.controller.signal)
            .then(async function(res) {
                if (passwordChangePending !== request || !sameSession()) return;
                const closeDialog = sameDialog() || (version === changePasswordVersion &&
                    !document.getElementById("cp-warning").classList.contains("hidden"));
                if (!await withCredentialLock(() => passwordChangePending === request && sameSession() &&
                    res.user?.id === user.id && saveAuthenticatedUser(res.access_token, res.user))) return;
                if (state.user !== res.user) return;
                if (closeDialog && version === changePasswordVersion) {
                    closeChangePasswordModal();
                    toast("密码修改成功", "success");
                }
                refreshCurrentPage();
            })
            .catch(function(err) {
                if (passwordChangePending === request && sameSession() && sameDialog()) errEl.textContent = err.message;
            })
            .finally(function() {
                if (passwordChangePending === request) cancelPasswordChange();
            });
    }

    // ============================================================
    //  系统性能统计
    // ============================================================
    var memoryRefreshTimer = null;

    function startMemoryAutoRefresh() {
        if (memoryRefreshTimer) clearInterval(memoryRefreshTimer);
        memoryRefreshTimer = setInterval(function() {
            if (state.currentPage === "admin-memory") loadMemoryStats();
        }, 10000);
    }

    async function loadMemoryStats() {
        const isCurrent = currentView();
        if (!isCurrent() || state.user.role !== "admin") return;
        try {
            const res = await api("GET", "/admin/system-performance");
            if (!isCurrent()) return;
            renderMemoryStats(res);
        } catch (err) {
            if (!isCurrent()) return;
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
        let html = performanceOverviewHtml(sys, plat);

        const apps = res.apps || [];
        if (apps.length === 0) {
            html += '<p style="color:var(--text-muted);margin-top:16px;">暂无微应用</p>';
        } else {
            const statusLabels = { running: "运行中", stopped: "已停止", error: "异常" };
            const statusCls = { running: "badge-running", stopped: "badge-stopped", error: "badge-error" };
            html += '<table class="data-table" style="margin-top:16px;"><thead><tr>'
                + '<th>应用</th><th>状态</th><th>PID</th><th>端口</th><th>当前内存</th><th>内存上限</th><th>内存占用率</th>'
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

    function performanceOverviewHtml(sys, plat) {
        const valid = value => typeof value === "number" && Number.isFinite(value) && value >= 0;
        const total = valid(sys.total_mb) ? sys.total_mb : 0;
        const ratio = value => total > 0 && valid(value) ? Math.min(100, Math.max(0, value / total * 100)) : null;
        const used = ratio(sys.used_mb);
        const available = ratio(sys.available_mb);
        const platform = ratio(plat.rss_mb);
        const cpu = valid(sys.cpu_percent) && sys.cpu_percent <= 100 ? sys.cpu_percent : null;
        const percent = value => value === null ? "—" : value.toFixed(1) + "%";
        const meter = (label, value) => '<div class="memory-capacity"><div class="memory-capacity-head"><span>'
            + label + '</span><strong>' + percent(value) + '</strong></div>'
            + '<div class="memory-capacity-track" role="meter" aria-label="' + label
            + '" aria-valuemin="0" aria-valuemax="100" '
            + (value === null ? 'aria-valuetext="暂无数据"' : 'aria-valuenow="' + value.toFixed(1) + '"')
            + '><span class="memory-capacity-fill' + (value !== null && value >= 90 ? ' is-high' : '')
            + '" style="width:' + (value === null ? 0 : value.toFixed(1)) + '%"></span></div></div>';
        const icon = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><rect x="5" y="5" width="14" height="14" rx="3"/><path d="M9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3M19 9h3m-3 6h3"/></svg>';
        const valueHtml = value => {
            if (!valid(value)) return '<span class="memory-number">—</span>';
            const number = value >= 1024 ? (value / 1024).toFixed(2) : String(Math.round(value));
            return '<span class="memory-number">' + number + '</span><span class="memory-unit">' + (value >= 1024 ? 'GB' : 'MB') + '</span>';
        };
        const card = (label, value, tone, detail, tag) => '<article class="memory-card memory-card--' + tone + '">'
            + '<div class="memory-card-top"><span class="memory-card-label">' + label + '</span><span class="memory-card-icon">' + icon + '</span></div>'
            + '<div class="memory-card-value">' + valueHtml(value) + '</div>'
            + '<div class="memory-card-foot"><span>' + detail + '</span><span class="memory-card-tag">' + tag + '</span></div></article>';
        let html = '<section class="memory-overview" aria-label="系统性能概览"><div class="performance-meters">'
            + meter('系统 CPU 使用率', cpu) + meter('系统内存使用率', used)
            + '</div><div class="memory-cards">';
        html += card('系统总内存', sys.total_mb, 'total', '服务器内存容量', 'TOTAL');
        html += card('系统已用', sys.used_mb, used !== null && used >= 90 ? 'warning' : 'used', '占总内存 ' + percent(used), 'USED');
        html += card('系统可用', sys.available_mb, 'available', '占总内存 ' + percent(available), 'AVAILABLE');
        html += card('平台进程', plat.rss_mb, 'platform', '占总内存 ' + percent(platform), 'RSS');
        html += '</div></section>';
        return html;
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

    // 系统性能统计手动刷新
    var btnMemory = document.getElementById("btn-refresh-memory");
    if (btnMemory) btnMemory.addEventListener("click", () => { loadMemoryStats(); loadPerformanceHistory(); });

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

    document.getElementById('btn-permission-close').addEventListener('click', closePermissionEditor);
    document.getElementById('btn-permission-reload').addEventListener('click', () => loadUserPermissions());
    document.getElementById('btn-permission-save').addEventListener('click', saveUserPermissions);
    document.getElementById('permission-dialog').addEventListener('cancel', event => {
        event.preventDefault();
        closePermissionEditor();
    });
    document.getElementById('btn-session-close').addEventListener('click', closeSessionDialog);
    document.getElementById('btn-session-reload').addEventListener('click', () => loadOwnSessions());
    document.getElementById('btn-session-logout-others').addEventListener('click', async function () {
        if (!confirm('确定退出除当前设备外的所有登录设备？')) return;
        const token=state.token,userId=state.user?.id,version=sessionUiVersion;
        this.disabled = true;
        try { const result = await api('POST','/auth/logout-others',null,undefined,token);if(sessionRequestCurrent(version,token,userId))await loadOwnSessions('已退出其他设备（' + result.revoked_count + '）'); }
        catch (err) { if(sessionRequestCurrent(version,token,userId))document.getElementById('session-status').textContent='操作失败：'+err.message; }
        finally { if(token===state.token)this.disabled=false; }
    });
    document.getElementById('session-dialog').addEventListener('cancel', event => { event.preventDefault(); closeSessionDialog(); });
    document.getElementById('btn-admin-session-close').addEventListener('click', closeAdminSessionDialog);
    document.getElementById('btn-admin-session-reload').addEventListener('click', () => loadAdminSessions());
    document.getElementById('btn-admin-session-revoke-all').addEventListener('click', async function () {
        const userId=adminSessionUserId;if(userId===null||!confirm('确定强制退出该用户的全部设备？'))return;
        const token=state.token,actorId=state.user?.id,version=adminSessionUiVersion;
        this.disabled=true;try{const result=await api('POST','/admin/users/'+userId+'/sessions/revoke-all',null,undefined,token);if(adminSessionRequestCurrent(version,token,userId)&&actorId===state.user?.id)await loadAdminSessions('已强制退出 '+result.revoked_count+' 个设备');}
        catch(err){if(adminSessionRequestCurrent(version,token,userId)&&actorId===state.user?.id)document.getElementById('admin-session-status').textContent='操作失败：'+err.message;}finally{if(token===state.token)this.disabled=false;}
    });
    document.getElementById('admin-session-dialog').addEventListener('cancel', event => { event.preventDefault(); closeAdminSessionDialog(); });
    document.getElementById('managed-api-app').addEventListener('change', () => updateManagedApp());
    document.getElementById('managed-api-operation').addEventListener('change', updateManagedOperation);
    $('#managed-user-search').addEventListener('input', () => {
        ++managedUserSearchVersion;
        $('#managed-api-user').value = '';
        closeManagedUserOptions();
        clearTimeout(managedUserSearchTimer);
        managedUserSearchTimer = setTimeout(loadManagedUsers, 250);
    });
    $('#managed-user-search').addEventListener('focus', () => {
        if (!$('#managed-api-user').value) loadManagedUsers();
    });
    $('#managed-user-search').addEventListener('keydown', event => {
        const options = $('#managed-user-options');
        const entries = [...options.querySelectorAll('[role="option"]')];
        if (event.key === 'Escape') { closeManagedUserOptions(); return; }
        if (options.hidden || !entries.length) return;
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
            event.preventDefault();
            managedUserActiveIndex = (managedUserActiveIndex + (event.key === 'ArrowDown' ? 1 : -1) + entries.length) % entries.length;
            entries.forEach((option, index) => option.classList.toggle('active', index === managedUserActiveIndex));
            entries[managedUserActiveIndex].scrollIntoView({block:'nearest'});
        } else if (event.key === 'Enter' && managedUserActiveIndex >= 0) {
            event.preventDefault();
            entries[managedUserActiveIndex].click();
        }
    });
    $('#managed-user-search').addEventListener('blur', () => setTimeout(closeManagedUserOptions, 150));
    $('#managed-api-grant-form').addEventListener('input', () => { $('#managed-api-preview').textContent = ''; });
    $('#btn-preview-managed-grant').addEventListener('click', event => saveManagedGrant(event, true));
    document.getElementById('managed-api-grant-form').addEventListener('submit', saveManagedGrant);
    document.getElementById('registration-setting').addEventListener('change', () => changeRegistrationSetting(true));
    document.getElementById('security-policy-form').addEventListener('submit', saveSecurityPolicy);
    document.getElementById('btn-security-policy-reload').addEventListener('click', loadSecurityPolicy);
    document.getElementById('login-access-form').addEventListener('submit', editLoginAccess);
    document.getElementById('btn-login-access-reload').addEventListener('click', loadLoginAccess);
    $('#scheduled-backup-form').addEventListener('submit', saveScheduledBackup);
    $('#adm-refresh-button').addEventListener('click', loadAdminDashboard);
    $('#adm-open-audit').addEventListener('click', () => {
        document.querySelectorAll('.log-tab').forEach(tab => tab.classList.toggle('active', tab.dataset.logType === 'audit'));
        navigate('admin-logs');
    });
    window.addEventListener('pagehide', stopDashboardResources);
    window.addEventListener('pagehide', stopAdminDashboard);
    window.addEventListener('pageshow', event => {
        if (!event.persisted || !reconcileSession() || !checkIdleDeadline()) return;
        if (dashboardIsCurrent(dashboardGeneration)) loadDashboard();
        if (state.currentPage === 'admin-dashboard') startAdminDashboard();
    });
    window.addEventListener('storage', event => {
        if (event.key === null || event.key === 'token' || event.key === 'user' ||
            event.key === logoutMarker(state.sessionId)) reconcileSession();
    });

    // 事件委托：处理 data-action 属性的点击事件（替代内联 onclick，防止 XSS）
    document.addEventListener("click", function(e) {
        var btn = e.target.closest("[data-action]");
        if (!canHandleAction(btn)) return;
        var action = btn.dataset.action;
        var appId = btn.dataset.appid;
        if (btn.closest('#app-grid') && !marketActionAllowed(appId, action)) return;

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
                navigate("detail", { appId: appId });
                break;
            case "rollback-app":
                rollbackMicroapp(appId, btn);
                break;
            case "ack-health":
                acknowledgeHealthAlert(btn);
                break;
            case "task-runs":
                loadTaskRuns(btn.dataset.uid);
                break;
            case "revoke-managed-api":
                revokeManagedGrant(btn);
                break;
            case "user-permissions":
                openPermissionEditor(parseInt(btn.dataset.uid, 10));
                break;
            case "user-sessions":
                openUserSessionManager(parseInt(btn.dataset.uid, 10));
                break;
            case "reset-pwd":
                var uid = parseInt(btn.dataset.uid);
                if (uid) handleResetPassword(uid);
                break;
            case "nonweb":
                toast("此微应用没有网页界面，请查看应用说明或联系管理员了解使用方式。", "info");
                break;
            case "visit":
                window.visitApp(btn.dataset.appid || '');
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

        var dropdownSessions = document.getElementById('dropdown-sessions');
        if (dropdownSessions) dropdownSessions.addEventListener('click', function() {
            userDropdown.classList.add('hidden');
            openSessionDialog();
        });

        // 退出登录（下拉菜单版）
        var dropdownLogout = document.getElementById("dropdown-logout");
        if (dropdownLogout) {
            dropdownLogout.addEventListener("click", function() {
                userDropdown.classList.add("hidden");
                return logout();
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
        cpModalClose.addEventListener("click", closeChangePasswordModal);
    }
    var btnCancelChangePwd = document.getElementById("btn-cancel-change-pwd");
    if (btnCancelChangePwd) {
        btnCancelChangePwd.addEventListener("click", closeChangePasswordModal);
    }
    // 点击遮罩关闭修改密码弹窗
    document.getElementById("change-password-modal").addEventListener("click", function(e) {
        if (e.target === this) closeChangePasswordModal();
    });

    // 认证
    DOM.loginForm.addEventListener("submit", handleLogin);
    DOM.registerForm.addEventListener("submit", handleRegister);

    DOM.tabs.forEach((tab) => {
        tab.addEventListener("click", () => {
            if (tab.hidden) return;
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
    DOM.filterTabs.forEach(tab => tab.addEventListener("click", () => loadMarket(1, tab.dataset.filter)));
    DOM.marketViewButtons.forEach(button => button.addEventListener("click", () => setMarketView(button.dataset.view)));
    DOM.btnSearch.addEventListener("click", () => loadMarket(1));
    DOM.marketSearch.addEventListener("keyup", (e) => {
        if (e.key === "Enter") loadMarket(1);
    });

    // 详情
    DOM.btnBackMarket.addEventListener("click", () => navigate("market"));
    for (const [group, panels] of Object.entries(detailTabGroups)) {
        const names = Object.keys(panels);
        for (const name of names) {
            const tab = $(`#detail-tab-${name}`);
            tab.addEventListener('click', () => setDetailTab(group, name));
            tab.addEventListener('keydown', event => {
                if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
                const visible = names.filter(item => !$(`#detail-tab-${item}`).hidden);
                const index = visible.indexOf(name);
                const next = event.key === 'Home' ? visible[0]
                    : event.key === 'End' ? visible.at(-1)
                    : visible[(index + (event.key === 'ArrowRight' ? 1 : -1) + visible.length) % visible.length];
                event.preventDefault();
                setDetailTab(group, next);
                $(`#detail-tab-${next}`).focus();
            });
        }
    }
    DOM.btnRefreshLogs.addEventListener("click", function() {
        if (state.currentAppId) loadLogs(state.currentAppId);
    });
    DOM.btnClearLogs.addEventListener("click", function() {
        if (state.currentAppId) {
            DOM.logOutput.innerHTML = "<code>当前范围暂无日志</code>";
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
        DOM.createUserForm.reset();
        DOM.cuError.textContent = "";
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

    document.getElementById('admin-users-prev').addEventListener('click', () => loadAdminUsers(adminUserPage - 1));
    document.getElementById('admin-users-next').addEventListener('click', () => loadAdminUsers(adminUserPage + 1));

    // 用户搜索（实时过滤）
    if (DOM.adminUserSearch) {
        var searchTimer = null;
        DOM.adminUserSearch.addEventListener("input", function() {
            clearTimeout(searchTimer);
            const isCurrent = currentView();
            searchTimer = setTimeout(function() { if (isCurrent()) loadAdminUsers(); }, 300);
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
            const isCurrent = currentView();

            DOM.btnUploadUpgrade.disabled = true;
            upgradeUploadTaskId = null;
            DOM.btnUploadUpgrade.textContent = "⏳ 上传中...";
            DOM.upgradeUploadStatus.textContent = "上传中...";
            DOM.upgradeUploadStatus.style.color = "var(--text-muted)";

            var xhr = new XMLHttpRequest();
            xhr.open("POST", API_BASE + "/admin/upgrade/upload");
            if (state.token) xhr.setRequestHeader("Authorization", "Bearer " + state.token);

            xhr.upload.onprogress = function(e) {
                if (isCurrent() && e.lengthComputable) {
                    var pct = Math.round((e.loaded / e.total) * 100);
                    DOM.upgradeUploadStatus.textContent = "上传中 " + pct + "%";
                }
            };

            xhr.onload = function() {
                if (!isCurrent()) return;
                try {
                    var body = JSON.parse(xhr.responseText);
                    if (xhr.status !== 202 || !/^[0-9a-f]{32}$/.test(body.task_id || "")) {
                        throw new Error(typeof body.detail === "string" ? body.detail : "未收到有效的升级任务编号");
                    }
                    toast("升级任务已排队: v" + version, "success");
                    upgradeUploadTaskId = body.task_id;
                    DOM.upgradeUploadStatus.textContent = "已排队，等待独立更新器处理。任务编号 " + body.task_id;
                    DOM.upgradeUploadStatus.style.color = "var(--green-400)";
                    DOM.upgradeVersion.value = "";
                    DOM.upgradeDesc.value = "";
                    DOM.upgradeFileInfo.textContent = "";
                    _selectedUpgradeFile = null;
                    DOM.upgradeFileInput.value = "";
                    DOM.upgradeFileInfo.textContent = "";
                    DOM.btnUploadUpgrade.disabled = true;
                    loadUpgradeHistory();
                } catch(e) {
                    DOM.btnUploadUpgrade.disabled = !_selectedUpgradeFile;
                    toast(e.message, "error");
                    DOM.upgradeUploadStatus.textContent = "上传失败: " + e.message;
                    DOM.upgradeUploadStatus.style.color = "var(--red-400)";
                }
                DOM.btnUploadUpgrade.textContent = "⬆ 上传";
            };
            xhr.onerror = function() {
                if (!isCurrent()) return;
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

        const isCurrent = currentView();
        try {
            const res = await api("POST", "/admin/users", {
                username, password, display_name: display, role,
            });
            if (!isCurrent()) return;
            toast("用户创建成功: " + username, "success");
            closeCreateUserModal();
            loadAdminUsers();
        } catch (err) {
            if (isCurrent()) DOM.cuError.textContent = err.message;
        }
    });


    // ============================================================
    //  初始化
    // ============================================================
    // 暴露回滚函数到全局（供 onclick 调用）
    window.loadRollbackVersions = loadRollbackVersions;
    window.handleManualBackup = handleManualBackup;

    // 重启服务确认弹窗
    window.confirmRestart = function(message) {
        if (confirm(message + "\n\n\u662f\u5426\u7acb\u5373\u91cd\u542f\u670d\u52a1\uff1f")) {
            api("POST", "/admin/restart")
                .then(function(res) { toast(res.message, "info"); })
                .catch(function(err) { toast("\u91cd\u542f\u5931\u8d25: " + err.message, "error"); });
        }
    };

    async function init(session = tabLogoutLocked() ? null : storedSession()) {
        if (!session) {
            clearSession();
            try {
                const saved = readStoredCredentials();
                if (saved && logoutRequested(saved.sessionId)) {
                    rejectedSession = saved;
                    await finishLogout(saved, markSharedLogout(saved));
                }
            } catch { /* Without readable credentials a fresh document stays locked. */ }
            return;
        }
        // Opening or thawing a document does not constitute user activity.
        const storedActivity = sharedActivityTime(session.user);
        const restoreActivity = storedActivity ?? Date.now();
        if (Date.now() - restoreActivity >= INACTIVITY_TIMEOUT) {
            lockIdleSession(session);
            return;
        }
        pendingRestore = session;
        const attempt = authAttempt;
        const restoring = () => pendingRestore === session && authAttempt === attempt
            && matchesSession(storedSession(), session.token, session.user, session.sessionId);
        let user, requirePasswordChange;
        const controller = new AbortController();
        const deadline = setTimeout(() => controller.abort(), 15000);
        try {
            const me = await api("GET", "/auth/me", null, controller.signal, session.token);
            if (!restoring()) return;
            if (me.user.id !== session.user.id) {
                rejectedSession = session;
                clearSession();
                return;
            }
            user = me.user;
            requirePasswordChange = me.require_password_change;
        } catch (err) {
            if (!restoring()) return;
            clearSession();
            if (err.status === 401 && matchesSession(storedSession(), session.token, session.user, session.sessionId)) {
                rejectedSession = session;
                invalidateUnauthorizedSession(session);
            }
            return;
        } finally {
            clearTimeout(deadline);
            if (pendingRestore === session) pendingRestore = null;
        }
        if (storedActivity === null && sharedActivityTime(user) === null) {
            try {
                writeActivity(user, restoreActivity);
            } catch {
                clearSession();
                DOM.loginError.textContent = "无法保存登录状态，请检查浏览器存储后重新登录";
                return;
            }
        }
        adoptAuthenticatedUser(session.token, user, session.sessionId);
        lastActivity = restoreActivity;
        if (!checkIdleDeadline()) return;
        hideLogin();
        if (requirePasswordChange) showChangePasswordModal(true);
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
    const INACTIVITY_TIMEOUT = 15 * 60 * 1000;
    const ACTIVITY_KEY = "mc-session-activity";
    var _inactivityTimer = null;
    let lastActivity = 0;
    let lastPublishedActivity = 0;

    function sharedActivityTime(user) {
        try {
            const raw = localStorage.getItem(ACTIVITY_KEY);
            if (raw == null) return null; // A login saved before activity tracking.
            const activity = JSON.parse(raw);
            if (activity.userId !== user.id) return null;
            return Number.isFinite(activity.time) && activity.time <= Date.now() ? activity.time : 0;
        } catch {
            // A suspended tab can still use its own deadline. A fresh tab has no such evidence.
            return 0;
        }
    }

    function writeActivity(user, now) {
        lastPublishedActivity = now;
        localStorage.setItem(ACTIVITY_KEY, JSON.stringify({userId: user.id, time: now}));
    }

    function resetInactivityTimer() {
        if (!state.token || !state.user) return;
        const now = Date.now();
        if (lastActivity && now - lastActivity >= INACTIVITY_TIMEOUT && !checkIdleDeadline()) return;
        if (now - lastPublishedActivity >= 1000 && matchesSession(storedSession(), state.token, state.user, state.sessionId)) {
            try {
                writeActivity(state.user, now);
            } catch {
                // This tab keeps tracking input even when another tab cannot observe it.
            }
        }
        lastActivity = now;
        clearTimeout(_inactivityTimer);
        _inactivityTimer = setTimeout(checkIdleDeadline, INACTIVITY_TIMEOUT);
    }

    function lockIdleSession(session) {
        rejectedSession = session;
        clearSession();
        DOM.loginError.textContent = "长时间未操作，请重新登录";
    }

    function checkIdleDeadline() {
        clearTimeout(_inactivityTimer);
        if (!state.token || !state.user) return false;
        lastActivity = Math.max(lastActivity, sharedActivityTime(state.user) ?? 0);
        const remaining = lastActivity + INACTIVITY_TIMEOUT - Date.now();
        if (remaining <= 0) {
            // An active peer may be unable to publish input. Only lock this document.
            lockIdleSession({token: state.token, user: state.user, sessionId: state.sessionId});
            return false;
        }
        _inactivityTimer = setTimeout(checkIdleDeadline, remaining);
        return true;
    }
    var events = ["mousedown", "mousemove", "keydown", "scroll", "touchstart", "click"];
    events.forEach(function(evt) {
        document.addEventListener(evt, resetInactivityTimer, { passive: true });
    });
    resetInactivityTimer();

    // 每秒更新一次时钟
    _updateClock();
    setInterval(_updateClock, 1000);
    const nasForm = $('#nas-form');
    const nasResult = $('#nas-result');
    const nasSaveButton = $('#nas-save-button');
    function nasPrivateHttp() {
        if (location.protocol !== 'http:') return false;
        const parts = location.hostname.split('.').map(Number);
        if (parts.length !== 4 || parts.some((part, index) =>
            !/^\d{1,3}$/.test(location.hostname.split('.')[index]) || part > 255)) return false;
        return parts[0] === 10 || parts[0] === 127 ||
            (parts[0] === 192 && parts[1] === 168) ||
            (parts[0] === 172 && parts[1] >= 16 && parts[1] <= 31);
    }
    function nasProtocol() {
        const smb = nasForm.elements.protocol.value === 'smb';
        const warning = $('#nas-transport-warning');
        warning.hidden = !smb || location.protocol === 'https:';
        if (!warning.hidden) warning.textContent = nasPrivateHttp()
            ? '当前通过局域网 HTTP 提交，SMB 密码在传输中未加密。请仅在可信局域网操作。'
            : 'SMB 密码需要通过 HTTPS 或私有地址局域网直连提交。';
        for (const field of ['username','password']) {
            const input = nasForm.elements[field];
            input.disabled = !smb;
            input.required = !input.disabled;
            if (input.disabled) input.value = '';
        }
    }
    nasForm.elements.app_id.onchange = () => { nasForm.elements.password.value = ""; };
    async function loadStorage() {
        nasForm.elements.password.value = "";
        if (state.user?.role !== 'admin') return;
        const owner = state.user;
        try {
            const data = await api('GET','/admin/storage');
            if (state.user !== owner || state.currentPage !== 'admin-storage') return;
            const componentsNote = $('#nas-components-status');
            componentsNote.classList.toggle('is-warning', !!data.missing_components?.length);
            componentsNote.textContent = data.missing_components?.length
                ? '服务器缺少 NAS 组件：' + data.missing_components.join('、')
                : 'NAS 系统组件已就绪；状态每 60 秒巡检一次，点击“刷新状态”查看最新结果。';
            const select = nasForm.elements.app_id;
            const chosen = select.value;
            select.replaceChildren(...data.apps.map(id => new Option(id,id)));
            if (data.apps.includes(chosen)) select.value = chosen;
            nasSaveButton.disabled = !data.apps.length || !!nasForm.dataset.busy;
            const rows = $('#nas-rows');
            rows.replaceChildren();
            const counts = {mounted:0, waiting:0, error:0, stopped:0};
            for (const item of data.items) {
                const tr = rows.insertRow();
                const stateName = item.last_error ? 'error'
                    : item.mounted ? 'mounted' : item.enabled ? 'waiting' : 'stopped';
                counts[stateName] += 1;
                const appCell = tr.insertCell();
                const appName = document.createElement('strong');
                appName.className = 'nas-row-app';
                appName.textContent = item.app_id;
                appCell.append(appName);
                const locationCell = tr.insertCell();
                const location = document.createElement('span');
                location.className = 'nas-row-location';
                location.textContent = item.host + '/' + item.share;
                location.title = location.textContent;
                const protocol = document.createElement('small');
                protocol.className = 'nas-row-secondary';
                protocol.textContent = item.protocol.toUpperCase();
                locationCell.append(location, protocol);
                const modeCell = tr.insertCell();
                modeCell.textContent = item.readonly ? '只读' : '读写';
                const statusCell = tr.insertCell();
                const badge = document.createElement('span');
                badge.className = 'nas-status-badge nas-status-badge--' + stateName;
                badge.textContent = {mounted:'已挂载', waiting:'待重连', error:'异常', stopped:'已卸载'}[stateName];
                statusCell.append(badge);
                if (item.last_error) {
                    const detail = document.createElement('small');
                    detail.className = 'nas-status-detail';
                    detail.textContent = item.last_error;
                    detail.title = item.last_error;
                    statusCell.append(detail);
                }
                const timeCell = tr.insertCell();
                for (const [label, value] of [['检查',item.last_checked_at], ['恢复',item.last_recovered_at]]) {
                    const line = document.createElement('span');
                    line.className = 'nas-row-time';
                    const caption = document.createElement('small');
                    caption.textContent = label;
                    line.append(caption, document.createTextNode(formatHealthTime(value)));
                    timeCell.append(line);
                }
                const cell = tr.insertCell();
                cell.className = 'nas-actions-cell';
                const actions = document.createElement('div');
                actions.className = 'nas-row-actions';
                cell.append(actions);
                function button(label, run, kind = '') {
                    const b = document.createElement('button');
                    b.className = 'btn nas-action-btn' + (kind ? ' nas-action-btn--' + kind : '');
                    b.textContent = label;
                    b.onclick = run;
                    actions.append(b);
                }
                if (!item.mounted && !item.enabled) button('编辑', () => {
                    for (const k of ['app_id','host','share','username','protocol']) nasForm.elements[k].value = item[k];
                    nasForm.elements.password.value = '';
                    nasForm.elements.readonly.checked = item.readonly;
                    nasProtocol();
                });
                for (const [action,label] of Object.entries({mount:'挂载',check:'检测容量',unmount:'卸载',delete:'删除'})) {
                    if ((action==='mount' && item.mounted) || (action==='check' && !item.mounted)
                        || (action==='unmount' && !item.mounted && !item.enabled)) continue;
                    button(label, () => {
                        if (action==='check' || confirm('确认'+label+' '+item.app_id+' 的 NAS 配置？'))
                            changeStorage({action,app_id:item.app_id});
                    }, action === 'delete' ? 'danger' : action === 'mount' ? 'primary' : '');
                }
            }
            for (const [name, count] of Object.entries(counts)) $('#nas-count-' + name).textContent = String(count);
            if (!data.items.length) {
                const empty = rows.insertRow().insertCell();
                empty.colSpan = 6;
                empty.className = 'nas-empty-state';
                empty.textContent = '暂无 NAS 配置。请先在上方选择微应用并保存连接。';
            }
            if (!data.apps.length) nasResult.textContent = '暂无可分配的 Bubblewrap Python 应用';
        } catch (e) { nasResult.textContent = e.message; }
    }
    async function changeStorage(data) {
        if (nasForm.dataset.busy) return;
        nasForm.dataset.busy = '1';
        const saving = data.action === 'save';
        nasSaveButton.disabled = true;
        if (saving) {
            nasSaveButton.textContent = '正在保存并挂载…';
        }
        nasResult.textContent = '正在处理…';
        try { nasResult.textContent = (await api('POST','/admin/storage',data)).message; }
        catch (e) { nasResult.textContent = e.message; }
        finally {
            delete nasForm.dataset.busy;
            nasSaveButton.textContent = '保存并挂载';
            nasSaveButton.disabled = false;
            await loadStorage();
        }
    }
    nasForm.elements.protocol.onchange = nasProtocol;
    nasForm.onsubmit = event => {
        event.preventDefault();
        if (nasForm.elements.protocol.value === 'smb' && location.protocol !== 'https:' && !nasPrivateHttp()) {
            nasResult.textContent = '请通过 HTTPS 或私有地址局域网直连设置 SMB 凭据';
            return;
        }
        const data = Object.fromEntries(new FormData(nasForm));
        nasForm.elements.password.value = '';
        changeStorage({...data,action:'save',readonly:nasForm.elements.readonly.checked});
    };
    $('#nas-refresh').onclick = loadStorage;
    nasProtocol();
    init();
})();
