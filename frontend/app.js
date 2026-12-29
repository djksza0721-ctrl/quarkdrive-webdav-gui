(() => {
  const state = {
    data: null,
    logs: [],
    sse: null,
    credsLoaded: false,
    accountFormDirty: false,
    settingsFormDirty: false,
    revealed: { quark_password: null, webdav_auth_password: null },
  };

  const $ = (id) => document.getElementById(id);

  function showToast(level, text) {
    const container = $("toast-container");
    const el = document.createElement("div");
    el.className = `toast ${level || "info"}`;
    el.textContent = text;
    container.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 0.25s ease";
      setTimeout(() => el.remove(), 260);
    }, 4200);
  }

  async function api(path, options = {}) {
    const res = await fetch(path, {
      method: options.method || "GET",
      headers: { "Content-Type": "application/json", "X-Quark-GUI": "1" },
      body: options.body ? JSON.stringify(options.body) : undefined,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok && data.ok !== true) {
      throw new Error(data.message || `请求失败 (${res.status})`);
    }
    return data;
  }

  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return "0 B";
    const units = ["B", "KB", "MB", "GB", "TB", "PB"];
    let val = bytes;
    let idx = 0;
    while (val >= 1024 && idx < units.length - 1) {
      val /= 1024;
      idx++;
    }
    return `${val.toFixed(val >= 100 ? 0 : val >= 10 ? 1 : 2)} ${units[idx]}`;
  }

  function formatMemberType(type) {
    const t = (type || "").toUpperCase();
    if (t.includes("SUPER") || t.includes("SVIP")) return "SVIP 超级会员";
    if (t.includes("VIP")) return "VIP 会员";
    if (t === "NORMAL") return "普通用户";
    return t || "已登录";
  }

  function switchTab(tabName) {
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === tabName);
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `tab-${tabName}`);
    });
    if (tabName === "logs") {
      const vp = $("log-viewport");
      vp.scrollTop = vp.scrollHeight;
    }
  }

  function applyTheme(theme) {
    const mode = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", mode);
    $("theme-label").textContent = mode === "dark" ? "浅色模式" : "深色模式";
  }

  function renderState(data) {
    state.data = data;
    const { config, credentials, account, webdav, login, drive } = data;

    applyTheme(config.theme);

    // Sidebar status
    $("sb-webdav-dot").className = `dot ${webdav.running ? "ok" : ""}`;
    $("sb-webdav-text").textContent = webdav.running ? `运行中 :${webdav.port}` : "已停止";
    $("sb-cookie-dot").className = `dot ${account.valid ? "ok" : credentials.has_cookie ? "warn" : ""}`;
    $("sb-cookie-text").textContent = account.valid ? "有效" : credentials.has_cookie ? "待验证/失效" : "未登录";

    // Hero account card
    const avatarEl = $("account-avatar");
    if (account.avatar_url?.startsWith("https://")) {
      const avatar = new Image();
      avatar.src = account.avatar_url;
      avatar.alt = "头像";
      avatarEl.replaceChildren(avatar);
    } else {
      avatarEl.textContent = (account.nickname || "夸").slice(0, 1);
    }
    $("account-name").textContent = account.nickname || "尚未登录夸克网盘";

    const vipBadge = $("account-vip-badge");
    if (account.valid) {
      vipBadge.className = "badge badge-info";
      vipBadge.textContent = formatMemberType(account.member_type);
    } else {
      vipBadge.className = "badge badge-neutral";
      vipBadge.textContent = "未登录";
    }

    const cookieBadge = $("account-cookie-badge");
    if (account.valid) {
      cookieBadge.className = "badge badge-success";
      cookieBadge.textContent = "Cookie 有效";
    } else if (credentials.has_cookie) {
      cookieBadge.className = "badge badge-warn";
      cookieBadge.textContent = account.checked_at ? "校验未通过" : "待校验";
    } else {
      cookieBadge.className = "badge badge-neutral";
      cookieBadge.textContent = "无 Cookie";
    }

    $("account-message").textContent = account.valid
      ? `状态正常 · 最近校验 ${account.checked_at || "刚刚"} · 已启用 DPAPI 加密会话持久化`
      : account.message || "点击右侧“弹出登录并自动挂载”，登录完成后将自动捕获 Cookie 并启动 WebDAV";

    if (account.total_bytes > 0) {
      const pct = Math.min(100, (account.used_bytes / account.total_bytes) * 100);
      $("quota-fill").style.width = `${pct.toFixed(1)}%`;
      $("quota-used").textContent = `已用 ${formatBytes(account.used_bytes)} (${pct.toFixed(1)}%)`;
      $("quota-total").textContent = `总空间 ${formatBytes(account.total_bytes)}`;
    } else {
      $("quota-fill").style.width = "0%";
      $("quota-used").textContent = "已用 --";
      $("quota-total").textContent = "总空间 --";
    }

    // Login & WebDAV buttons
    $("login-spinner").classList.toggle("hidden", !login.in_progress);
    $("btn-popup-login").disabled = login.in_progress;
    $("btn-popup-login-text").textContent = login.in_progress
      ? "等待在弹窗中完成登录..."
      : account.valid
        ? "重新登录 / 切换账号并挂载"
        : "弹出登录并自动挂载";
    $("btn-cancel-login").classList.toggle("hidden", !login.in_progress);

    $("btn-start-webdav").classList.toggle("hidden", webdav.running);
    $("btn-stop-webdav").classList.toggle("hidden", !webdav.running);

    // WebDAV Service Card
    const wdBadge = $("webdav-status-badge");
    wdBadge.className = `badge ${webdav.running ? "badge-success" : "badge-neutral"}`;
    wdBadge.textContent = webdav.running ? "运行中" : "已停止";
    $("webdav-local-url").textContent = webdav.local_url;
    $("webdav-lan-url").textContent = webdav.lan_url;
    document.querySelector('[data-copy-target="webdav-lan-url"]').disabled = webdav.host !== "0.0.0.0";
    $("webdav-auth-summary").textContent = credentials.webdav_auth_enabled
      ? `已开启（用户: ${credentials.webdav_auth_user || "未设"}）`
      : "未开启（免密访问）";
    $("webdav-pid-info").textContent = webdav.running
      ? `PID ${webdav.pid} · 监听 ${webdav.host}:${webdav.port}`
      : "未运行";

    const errBox = $("webdav-error-box");
    if (webdav.last_error && !webdav.running) {
      errBox.style.display = "block";
      errBox.className = "tip-box error";
      errBox.textContent = `上次错误：${webdav.last_error}`;
    } else {
      errBox.style.display = "none";
    }

    // Drive mapping card
    const driveBadge = $("drive-mount-badge");
    driveBadge.className = `badge ${drive.target_mounted ? "badge-success" : "badge-neutral"}`;
    const modeTag = drive.active_mount_mode === "winfsp" ? "WinFsp" : drive.active_mount_mode === "webclient" ? "WebClient" : "";
    driveBadge.textContent = drive.target_mounted
      ? `已映射 ${drive.target_drive}${modeTag ? ` (${modeTag})` : ""}`
      : "未映射";
    if (drive.target_mounted && webdav.read_only) driveBadge.textContent += " · 只读";

    const sel = $("select-drive-letter");
    const letters = Array.from(new Set([drive.target_drive, ...(drive.available || [])])).filter(Boolean);
    const selection = sel.value;
    sel.replaceChildren(...letters.map(l => new Option(l, l)));
    sel.value = !drive.target_mounted && letters.includes(selection) ? selection : drive.target_drive;
    sel.disabled = drive.target_mounted;
    $("btn-mount-drive").disabled = drive.target_mounted || !webdav.running;

    $("select-mount-mode").value = config.mount_mode || "winfsp";
    $("btn-mount-drive").textContent = drive.target_mounted ? "已映射" : "映射磁盘";
    $("btn-open-drive").classList.toggle("hidden", !drive.target_mounted);
    $("btn-unmount-drive").classList.toggle("hidden", !drive.target_mounted);
    $("dash-auto-mount-drive").checked = !!config.auto_mount_drive;

    const wc = drive.webclient || {};
    const dWf = $("diag-winfsp");
    dWf.className = `pill ${wc.winfsp_installed ? "ok" : "warn"}`;
    dWf.textContent = `WinFsp: ${wc.winfsp_installed ? "已就绪" : "未安装"}`;

    const dRc = $("diag-rclone");
    dRc.className = `pill ${wc.rclone_available ? "ok" : "warn"}`;
    dRc.textContent = `Rclone: ${wc.rclone_available ? "已就绪" : "缺失"}`;

    const dSvc = $("diag-service");
    dSvc.className = `pill ${wc.service_status === "Running" ? "ok" : "warn"}`;
    dSvc.textContent = `WebClient: ${wc.service_status === "Running" ? "已运行" : "未启动"}`;

    const dAuth = $("diag-auth");
    dAuth.className = `pill ${wc.http_basic_auth_ok ? "ok" : "warn"}`;
    dAuth.textContent = `HTTP认证: ${wc.http_basic_auth_ok ? "允许(2)" : `受限(${wc.basic_auth_level})`}`;

    const dFs = $("diag-filesize");
    dFs.className = `pill ${wc.large_file_ok ? "ok" : "warn"}`;
    dFs.textContent = `单文件上限: ${wc.large_file_ok ? "4GB" : "默认50MB"}`;

    // Account & Credentials tab (never clobber unsaved edits during background SSE updates)
    if (!state.credsLoaded || !state.accountFormDirty) {
      if (!state.credsLoaded) {
        $("input-quark-account").value = credentials.quark_account || "";
        $("input-webdav-user").value = credentials.webdav_auth_user || "";
      }
      $("input-quark-password").placeholder = credentials.has_quark_password
        ? "已加密保存（留空则保持不变，点眼睛查看）"
        : "留空或输入以保存";
      $("input-webdav-password").placeholder = credentials.has_webdav_auth_password
        ? "已加密保存（留空则保持不变，点眼睛查看）"
        : "请输入访问密码";
      $("select-preferred-login-tab").value = config.preferred_login_tab || "qr";
      $("cfg-auto-login-on-start").checked = !!config.auto_login_on_start;
      $("cfg-auto-refresh-cookie").checked = !!config.auto_refresh_cookie;
      $("cfg-auto-fill-login").checked = !!config.auto_fill_login;
      $("cfg-windows-autostart").checked = !!config.windows_autostart;
      $("cfg-webdav-auth-enabled").checked = !!config.webdav_auth_enabled;
      state.credsLoaded = true;
    }

    $("cookie-masked-preview").textContent = credentials.has_cookie
      ? credentials.cookie_masked
      : "尚未保存 Cookie";
    $("cookie-checked-at").textContent = account.checked_at ? `校验于 ${account.checked_at}` : "";

    // Settings tab (never clobber unsaved edits during background SSE updates)
    const exeBadge = $("exe-exists-badge");
    exeBadge.className = `badge ${webdav.exe_exists ? "badge-success" : "badge-danger"}`;
    exeBadge.textContent = webdav.exe_exists ? "程序就绪" : "文件不存在";

    if (!state.settingsFormDirty) {
      $("cfg-exe-path").value = config.exe_path || "";
      $("cfg-host").value = config.host || "0.0.0.0";
      $("cfg-port").value = config.port ?? 8080;
      $("cfg-root").value = config.root || "/";
      $("cfg-cookie-interval").value = config.cookie_check_interval_min ?? 30;
      $("cfg-chunk-cache-mb").value = config.chunk_cache_mb ?? 128;
      $("cfg-read-buffer-mb").value = config.read_buffer_mb ?? 10;
      $("cfg-upload-buffer-mb").value = config.upload_buffer_mb ?? 16;
      $("cfg-cache-size").value = config.cache_size ?? 1000;
      $("cfg-cache-ttl").value = config.cache_ttl ?? 600;
      $("cfg-upload-wait-timeout").value = config.upload_wait_timeout ?? 280;
      $("cfg-auto-index").checked = !!config.auto_index;
      $("cfg-read-only").checked = !!config.read_only;
      $("cfg-redirect").checked = !!config.redirect;
      $("cfg-no-trash").checked = !!config.no_trash;
      $("cfg-prefer-http").checked = !!config.prefer_http_download;
      $("cfg-skip-same-size").checked = !!config.skip_upload_same_size;
      $("cfg-no-self-upgrade").checked = !!config.no_self_upgrade;
      $("cfg-debug").checked = !!config.debug;
    }
  }

  function renderLogs() {
    const filter = $("log-filter").value;
    const vp = $("log-viewport");
    const nearBottom = vp.scrollHeight - vp.scrollTop - vp.clientHeight < 60;

    const filtered = state.logs.filter((entry) => {
      if (filter === "all") return true;
      if (filter === "error") return entry.level === "error" || entry.level === "warn";
      return entry.source === filter;
    });

    vp.innerHTML = filtered
      .map(
        (e) =>
          `<div class="log-line log-lvl-${e.level}"><span class="log-ts">${e.ts}</span><span class="log-src">[${e.source}]</span><span class="log-msg">${escapeHtml(e.message)}</span></div>`
      )
      .join("");

    $("log-count-badge").textContent = String(state.logs.length);
    if (nearBottom) {
      vp.scrollTop = vp.scrollHeight;
    }
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function connectEvents() {
    if (state.sse) {
      try { state.sse.close(); } catch (_) {}
    }
    const es = new EventSource("/api/events");
    state.sse = es;

    es.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "init") {
          state.logs = msg.logs || [];
          renderState(msg.state);
          renderLogs();
        } else if (msg.type === "state") {
          renderState(msg.data);
        } else if (msg.type === "log") {
          state.logs.push(msg.entry);
          if (state.logs.length > 600) state.logs.shift();
          renderLogs();
        } else if (msg.type === "toast") {
          showToast(msg.level, msg.text);
        }
      } catch (_) {}
    };

    es.onerror = () => {
      // Browser EventSource automatically reconnects; fallback state poll if closed
      if (es.readyState === EventSource.CLOSED) {
        setTimeout(connectEvents, 1800);
      }
    };
  }

  async function collectAndSaveSettings(restartAfter) {
    for (const input of document.querySelectorAll('#tab-settings input[type="number"]')) {
      input.required = true;
      if (!input.reportValidity()) return;
    }
    const payload = {
      exe_path: $("cfg-exe-path").value.trim(),
      host: $("cfg-host").value,
      port: Number($("cfg-port").value) || 8080,
      root: $("cfg-root").value.trim() || "/",
      cookie_check_interval_min: Number($("cfg-cookie-interval").value) || 30,
      chunk_cache_mb: Number($("cfg-chunk-cache-mb").value) || 128,
      read_buffer_mb: Number($("cfg-read-buffer-mb").value) || 10,
      upload_buffer_mb: Number($("cfg-upload-buffer-mb").value) || 16,
      cache_size: Number($("cfg-cache-size").value) || 1000,
      cache_ttl: Number($("cfg-cache-ttl").value) || 600,
      upload_wait_timeout: Number($("cfg-upload-wait-timeout").value),
      auto_index: $("cfg-auto-index").checked,
      read_only: $("cfg-read-only").checked,
      redirect: $("cfg-redirect").checked,
      no_trash: $("cfg-no-trash").checked,
      prefer_http_download: $("cfg-prefer-http").checked,
      skip_upload_same_size: $("cfg-skip-same-size").checked,
      no_self_upgrade: $("cfg-no-self-upgrade").checked,
      debug: $("cfg-debug").checked,
    };
    const res = await api("/api/config", { method: "POST", body: payload });
    state.settingsFormDirty = false;
    showToast("success", res.message || "参数已保存");
    if (restartAfter) {
      const r = await api("/api/webdav/restart", { method: "POST" });
      showToast("success", r.message);
    }
  }

  function bindEvents() {
    // Sidebar navigation
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });
    document.querySelectorAll("[data-goto-tab]").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.gotoTab));
    });

    // Copy buttons
    document.querySelectorAll("[data-copy-target]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const text = $(btn.dataset.copyTarget).textContent;
        await navigator.clipboard.writeText(text);
        showToast("success", `已复制：${text}`);
      });
    });

    // Theme toggle
    $("btn-theme-toggle").addEventListener("click", async () => {
      const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      applyTheme(next);
      try {
        await api("/api/config", { method: "POST", body: { theme: next } });
      } catch (_) {}
    });

    // Quit app
    $("btn-quit-app").addEventListener("click", async () => {
      if (!confirm("确定要停止 WebDAV 服务并彻底退出后台程序吗？")) return;
      try {
        await api("/api/app/quit", { method: "POST" });
        showToast("info", "正在安全退出...");
        setTimeout(() => window.close(), 500);
      } catch (e) {
        showToast("error", e.message);
      }
    });

    // Dashboard primary actions
    $("btn-popup-login").addEventListener("click", async () => {
      try {
        const res = await api("/api/login/popup", { method: "POST", body: { auto_start: true } });
        showToast("info", res.message);
      } catch (e) {
        showToast("error", e.message);
      }
    });

    $("btn-cancel-login").addEventListener("click", async () => {
      try {
        const res = await api("/api/login/cancel", { method: "POST" });
        showToast("warn", res.message);
      } catch (e) {
        showToast("error", e.message);
      }
    });

    $("btn-verify-cookie").addEventListener("click", async () => {
      try {
        const res = await api("/api/login/verify", { method: "POST" });
        showToast(res.ok ? "success" : "warn", res.message);
      } catch (e) {
        showToast("error", e.message);
      }
    });

    $("btn-silent-refresh").addEventListener("click", async () => {
      showToast("info", "正在后台尝试静默续期 Cookie，请稍候...");
      try {
        const res = await api("/api/login/refresh", { method: "POST" });
        showToast("success", res.message);
      } catch (e) {
        showToast("warn", e.message);
      }
    });

    $("btn-start-webdav").addEventListener("click", async () => {
      try {
        const res = await api("/api/webdav/start", { method: "POST" });
        showToast("success", res.message);
      } catch (e) {
        showToast("warn", e.message);
      }
    });

    $("btn-stop-webdav").addEventListener("click", async () => {
      try {
        const res = await api("/api/webdav/stop", { method: "POST" });
        showToast("info", res.message);
      } catch (e) {
        showToast("error", e.message);
      }
    });

    $("btn-restart-webdav").addEventListener("click", async () => {
      try {
        const res = await api("/api/webdav/restart", { method: "POST" });
        showToast("success", res.message);
      } catch (e) {
        showToast("error", e.message);
      }
    });

    $("btn-open-webdav-url").addEventListener("click", async () => {
      const url = $("webdav-local-url").textContent;
      try {
        await api("/api/open-url", { method: "POST", body: { url } });
      } catch (e) {
        showToast("error", e.message);
      }
    });

    // Drive mapping
    $("btn-mount-drive").addEventListener("click", async () => {
      const letter = $("select-drive-letter").value;
      const mode = $("select-mount-mode").value;
      showToast("info", mode === "winfsp" ? `正在通过 WinFsp 流式挂载到 ${letter}...` : `正在映射磁盘 ${letter}...`);
      try {
        const res = await api("/api/drive/mount", { method: "POST", body: { drive_letter: letter, mount_mode: mode } });
        showToast("success", res.message);
      } catch (e) {
        showToast("error", e.message);
      }
    });

    $("select-mount-mode").addEventListener("change", async (e) => {
      try {
        await api("/api/config", { method: "POST", body: { mount_mode: e.target.value } });
        showToast("info", e.target.value === "winfsp" ? "已切换为 WinFsp 流式挂载引擎（点击“映射磁盘”生效）" : "已切换为 Windows 内置 WebClient 引擎");
      } catch (err) {
        showToast("error", err.message);
      }
    });

    $("btn-unmount-drive").addEventListener("click", async () => {
      const letter = $("select-drive-letter").value;
      try {
        const res = await api("/api/drive/unmount", { method: "POST", body: { drive_letter: letter } });
        showToast("info", res.message);
      } catch (e) {
        showToast("error", e.message);
      }
    });

    $("btn-open-drive").addEventListener("click", async () => {
      const letter = $("select-drive-letter").value;
      try {
        await api("/api/drive/open", { method: "POST", body: { drive_letter: letter } });
      } catch (e) {
        showToast("error", e.message);
      }
    });

    $("btn-repair-webclient").addEventListener("click", async () => {
      try {
        if (!confirm("此操作会在系统范围启用 HTTP 基本认证、提高文件大小限制并重启 WebClient。仅在可信网络使用。继续吗？")) return;
        const res = await api("/api/drive/repair-webclient", { method: "POST" });
        showToast("info", res.message);
        setTimeout(() => api("/api/state").then(renderState).catch(() => {}), 3000);
      } catch (e) {
        showToast("error", e.message);
      }
    });

    $("dash-auto-mount-drive").addEventListener("change", async (e) => {
      try {
        await api("/api/config", {
          method: "POST",
          body: {
            auto_mount_drive: e.target.checked,
            drive_letter: $("select-drive-letter").value || "Q:",
          },
        });
        showToast("success", e.target.checked ? "已开启自动映射本地磁盘" : "已关闭自动映射本地磁盘");
      } catch (err) {
        showToast("error", err.message);
      }
    });

    // Password reveal buttons
    document.querySelectorAll("[data-reveal-target]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const targetId = btn.dataset.revealTarget;
        const input = $(targetId);
        if (input.type === "password") {
          if (!input.value) {
            try {
              const field = targetId === "input-quark-password" ? "quark_password" : "webdav_auth_password";
              const revealed = await api("/api/credentials/reveal", { method: "POST", body: { field } });
              if (targetId === "input-quark-password") input.value = revealed.quark_password || "";
              if (targetId === "input-webdav-password") input.value = revealed.webdav_auth_password || "";
            } catch (e) {
              showToast("error", e.message);
              return;
            }
          }
          input.type = "text";
        } else {
          input.type = "password";
        }
      });
    });

    $("btn-gen-pwd").addEventListener("click", () => {
      const chars = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789";
      let out = "";
      for (const n of crypto.getRandomValues(new Uint32Array(18))) out += chars[n % chars.length];
      const input = $("input-webdav-password");
      input.type = "text";
      input.value = out;
    });

    // Track dirty state on Account & Settings tabs so SSE updates never reset unsaved toggles
    $("tab-account").addEventListener("input", () => { state.accountFormDirty = true; });
    $("tab-account").addEventListener("change", () => { state.accountFormDirty = true; });
    $("tab-settings").addEventListener("input", () => { state.settingsFormDirty = true; });
    $("tab-settings").addEventListener("change", () => { state.settingsFormDirty = true; });

    // Account & auto-login save (capture all values synchronously BEFORE any await!)
    $("btn-save-quark-autologin").addEventListener("click", async () => {
      const credBody = { quark_account: $("input-quark-account").value.trim() };
      const qPwd = $("input-quark-password").value;
      if (qPwd) credBody.quark_password = qPwd;

      const cfgBody = {
        preferred_login_tab: $("select-preferred-login-tab").value,
        auto_login_on_start: $("cfg-auto-login-on-start").checked,
        auto_refresh_cookie: $("cfg-auto-refresh-cookie").checked,
        auto_fill_login: $("cfg-auto-fill-login").checked,
        windows_autostart: $("cfg-windows-autostart").checked,
      };

      try {
        await api("/api/credentials", { method: "POST", body: credBody });
        const cfgRes = await api("/api/config", { method: "POST", body: cfgBody });
        state.accountFormDirty = false;
        showToast("success", cfgRes.message || "夸克账号与自动登录设置已保存");
      } catch (e) {
        showToast("error", e.message);
      }
    });

    $("btn-logout-account").addEventListener("click", async () => {
      if (!confirm("将停止当前 WebDAV 并清除已保存的夸克 Cookie 和浏览器持久化会话，确定继续？")) return;
      try {
        const res = await api("/api/login/logout", { method: "POST" });
        showToast("info", res.message);
      } catch (e) {
        showToast("error", e.message);
      }
    });

    async function saveWebdavCreds(restart) {
      const body = {
        webdav_auth_enabled: $("cfg-webdav-auth-enabled").checked,
        webdav_auth_user: $("input-webdav-user").value.trim(),
      };
      const pwd = $("input-webdav-password").value;
      if (pwd) body.webdav_auth_password = pwd;
      const res = await api("/api/credentials", { method: "POST", body });
      state.accountFormDirty = false;
      showToast("success", res.message);
      if (restart) {
        const r = await api("/api/webdav/restart", { method: "POST" });
        showToast("success", r.message);
      }
    }

    $("btn-save-webdav-creds").addEventListener("click", () => saveWebdavCreds(false).catch((e) => showToast("error", e.message)));
    $("btn-save-webdav-creds-restart").addEventListener("click", () => saveWebdavCreds(true).catch((e) => showToast("error", e.message)));

    // Manual cookie import
    async function importCookie(autoStart) {
      const cookie = $("input-manual-cookie").value.trim();
      if (!cookie) return showToast("warn", "请先粘贴 Cookie 内容");
      const res = await api("/api/cookie/manual", { method: "POST", body: { cookie, auto_start: autoStart } });
      $("input-manual-cookie").value = "";
      showToast("success", res.message);
    }
    $("btn-import-cookie").addEventListener("click", () => importCookie(false).catch((e) => showToast("error", e.message)));
    $("btn-import-cookie-mount").addEventListener("click", () => importCookie(true).catch((e) => showToast("error", e.message)));

    // Settings save
    $("btn-save-settings").addEventListener("click", () => collectAndSaveSettings(false).catch((e) => showToast("error", e.message)));
    $("btn-save-settings-restart").addEventListener("click", () => collectAndSaveSettings(true).catch((e) => showToast("error", e.message)));

    // Logs
    $("log-filter").addEventListener("change", renderLogs);
    $("btn-clear-logs").addEventListener("click", async () => {
      await api("/api/logs/clear", { method: "POST" });
      state.logs = [];
      renderLogs();
    });
    $("btn-copy-logs").addEventListener("click", async () => {
      const text = state.logs.map((e) => `${e.ts} [${e.source}] [${e.level}] ${e.message}`).join("\n");
      await navigator.clipboard.writeText(text);
      showToast("success", "已复制全部日志到剪贴板");
    });
  }

  bindEvents();
  connectEvents();
})();
