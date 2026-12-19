"use strict";

(() => {
  const state = {
    overview: null,
    formsDirty: {
      sim: false,
      quota: false,
      wifi: false,
      wifiAdv: false,
      mac: false,
      net: false,
      apn: false,
      lan: false,
      mtu: false,
      bands: false,
      celllock: false,
      powerPolicy: false,
    },
    showIds: false,
    showEsimIds: false,
    smsPage: 1,
    smsTotalPages: 1,
    smsLoaded: false,
    esimLoaded: false,
    esimStatus: null,
    pendingConfirm: null,
    pendingNickIccid: null,
    pendingRateLimitMac: null,
    autoPromptedLogin: false,
    overviewSeq: 0,
    mutationInFlight: 0,
    simPolicySaving: false,
    benchPollTimer: null,
    refreshTimer: null,
    toastTimer: null,
  };

  const $ = (id) => document.getElementById(id);

  function showToast(msg, kind = "ok") {
    const el = $("status-toast");
    el.textContent = msg;
    el.className = `toast ${kind}`;
    el.hidden = false;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => {
      el.hidden = true;
    }, 3400);
  }

  function formatBytes(num) {
    if (!Number.isFinite(num)) return "--";
    if (num < 1024) return `${num} B`;
    if (num < 1024 * 1024) return `${(num / 1024).toFixed(1)} KB`;
    if (num < 1024 * 1024 * 1024) return `${(num / (1024 * 1024)).toFixed(1)} MB`;
    return `${(num / (1024 * 1024 * 1024)).toFixed(2)} GB`;
  }

  function formatSpeedText(raw) {
    const s = String(raw || "").trim();
    if (!s) return "--";
    const m = s.match(/^([0-9]+(?:\.[0-9]+)?)\s*([KMG]?)(B?\/s)$/i);
    if (!m) return s;
    const val = Number(m[1]);
    if (!Number.isFinite(val)) return s;
    const unit = `${m[2].toUpperCase()}B/s`;
    return `${val >= 100 ? val.toFixed(0) : val.toFixed(1)} ${unit}`;
  }

  function computePoolCount(startIp, endIp) {
    const s = parseLanIp(startIp || "");
    const e = parseLanIp(endIp || "");
    if (!s || !e || s[2] !== e[2] || e[3] < s[3]) return "--";
    return `${e[3] - s[3] + 1} 个地址`;
  }

  async function apiGet(path) {
    const resp = await fetch(path, { cache: "no-store" });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.error || `请求失败 (${resp.status})`);
    }
    return data;
  }

  async function apiPost(path, payload) {
    state.mutationInFlight += 1;
    state.overviewSeq += 1;
    try {
      const resp = await fetch(path, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-MiFi-Panel": "1",
        },
        body: JSON.stringify(payload || {}),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || data.ok === false) {
        const msg = data.error || `操作失败 (${resp.status})`;
        if (path !== "/api/auth/login" && (msg.includes("未配置后台密码") || msg.includes("后台登录密码错误"))) {
          openLoginDialog();
        }
        throw new Error(msg);
      }
      return data;
    } finally {
      state.mutationInFlight = Math.max(0, state.mutationInFlight - 1);
    }
  }

  // ---- Sidebar Pane Navigation & Hash Sync ----
  const navItems = Array.from(document.querySelectorAll(".nav-item"));
  const panes = Array.from(document.querySelectorAll(".pane"));

  function selectPane(item, updateHash = true) {
    for (const nav of navItems) {
      const active = nav === item;
      if (active) {
        nav.setAttribute("aria-current", "page");
      } else {
        nav.removeAttribute("aria-current");
      }
      const pane = $(nav.dataset.panel);
      if (pane) pane.hidden = !active;
    }
    try {
      item.scrollIntoView({ behavior: updateHash ? "smooth" : "instant", block: "nearest", inline: "center" });
    } catch (_) {
      item.scrollIntoView({ block: "nearest", inline: "center" });
    }
    if (updateHash && item.dataset.hash) {
      try {
        history.replaceState(null, "", `#${item.dataset.hash}`);
      } catch (_) {}
    }
    if (item.id === "tab-sms" && !state.smsLoaded) {
      loadSms(1);
    }
    if (item.id === "tab-esim" && !state.esimLoaded) {
      loadEsimStatus(false);
    }
  }

  for (const item of navItems) {
    item.addEventListener("click", () => selectPane(item, true));
  }

  const initHash = (location.hash || "").replace(/^#/, "").trim();
  if (initHash) {
    const matched = navItems.find((n) => n.dataset.hash === initHash);
    if (matched) selectPane(matched, false);
  }

  // ---- Theme Switcher (Auto / Light / Dark) ----
  const themeBtns = Array.from(document.querySelectorAll(".theme-segmented button[data-theme-val]"));

  const darkMql = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function notifyAndroidTheme(mode) {
    try {
      const isDark = mode === "dark" || (mode === "auto" && Boolean(darkMql && darkMql.matches));
      if (window.AndroidBridge && typeof window.AndroidBridge.onThemeChanged === "function") {
        window.AndroidBridge.onThemeChanged(isDark);
      }
    } catch (_) {}
  }

  function applyTheme(val, persist = true) {
    const mode = (val === "light" || val === "dark") ? val : "auto";
    if (mode === "auto") {
      delete document.documentElement.dataset.theme;
    } else {
      document.documentElement.dataset.theme = mode;
    }
    for (const btn of themeBtns) {
      btn.setAttribute("aria-pressed", btn.dataset.themeVal === mode ? "true" : "false");
    }
    if (persist) {
      try { localStorage.setItem("mifi_theme", mode); } catch (_) {}
    }
    notifyAndroidTheme(mode);
  }

  for (const btn of themeBtns) {
    btn.addEventListener("click", () => applyTheme(btn.dataset.themeVal, true));
  }

  if (darkMql && typeof darkMql.addEventListener === "function") {
    darkMql.addEventListener("change", () => {
      if (!document.documentElement.dataset.theme) {
        notifyAndroidTheme("auto");
      }
    });
  }

  let savedTheme = "auto";
  try { savedTheme = localStorage.getItem("mifi_theme") || "auto"; } catch (_) {}
  applyTheme(savedTheme, false);

  const DEFAULT_AUTOSWITCH_SUB = "关闭可锁死外置 eSIM 与弱信号频段，防止约 35 秒无网自动切回内置卡";

  function syncSimControls(sim) {
    if (!sim) return;
    const disCmhk = Boolean(sim.disable_cmhk);
    const disExt = Boolean(sim.disable_external);
    if (!state.simPolicySaving) {
      $("sim-disable-cmhk").checked = disCmhk;
      $("sim-disable-ext").checked = disExt;
    }
    const r1 = document.querySelector('input[name="sim_slot"][value="1"]');
    const r2 = document.querySelector('input[name="sim_slot"][value="2"]');
    if (r1) r1.disabled = disCmhk;
    if (r2) r2.disabled = disExt;

    const checked = document.querySelector('input[name="sim_slot"]:checked');
    if (checked && checked.disabled) {
      const fallbackSlot = (sim.sim_slot != null && !((sim.sim_slot === 1 && disCmhk) || (sim.sim_slot === 2 && disExt)))
        ? sim.sim_slot
        : 0;
      const fb = document.querySelector(`input[name="sim_slot"][value="${fallbackSlot}"]`);
      if (fb) fb.checked = true;
    }

    const asEl = $("sim-autoswitch");
    const asSub = $("sim-autoswitch-sub");
    if (disCmhk || disExt) {
      asEl.checked = false;
      asEl.disabled = true;
      asSub.textContent = "已因启用卡槽禁用保护而自动锁定关闭，防止固件误跳入被禁卡槽";
    } else {
      asEl.disabled = false;
      asSub.textContent = DEFAULT_AUTOSWITCH_SUB;
    }
    syncSimApplyDisabled();
  }

  function syncSimApplyDisabled() {
    const checked = document.querySelector('input[name="sim_slot"]:checked');
    const curSlot = state.overview && state.overview.sim ? state.overview.sim.sim_slot : null;
    const curAs = Boolean(state.overview && state.overview.sim && state.overview.sim.auto_switch);
    const asLocked = Boolean(state.overview && state.overview.sim && state.overview.sim.auto_switch_locked);
    const nextAs = Boolean($("sim-autoswitch").checked);
    const slotSame = checked != null && curSlot != null && Number(checked.value) === Number(curSlot);
    const slotDis = Boolean(checked && checked.disabled);
    const asSame = asLocked || (nextAs === curAs);
    const btn = $("btn-sim-apply");
    btn.disabled = slotDis || (slotSame && asSame);
    btn.textContent = (!slotSame) ? "切换" : "保存";
  }

  async function applySimPolicy() {
    const elCmhk = $("sim-disable-cmhk");
    const elExt = $("sim-disable-ext");
    const prevCmhk = Boolean(state.overview && state.overview.sim && state.overview.sim.disable_cmhk);
    const prevExt = Boolean(state.overview && state.overview.sim && state.overview.sim.disable_external);
    state.simPolicySaving = true;
    elCmhk.disabled = true;
    elExt.disabled = true;
    try {
      const res = await apiPost("/api/sim/policy", {
        disable_cmhk: Boolean(elCmhk.checked),
        disable_external: Boolean(elExt.checked),
      });
      state.formsDirty.sim = false;
      state.simPolicySaving = false;
      showToast(res.message || "卡槽禁用策略已更新", "ok");
      await refreshOverview(true, true);
      if (state.esimLoaded || res.evacuated_to != null) {
        loadEsimStatus(false);
      }
    } catch (err) {
      elCmhk.checked = prevCmhk;
      elExt.checked = prevExt;
      showToast(err.message, "err");
    } finally {
      state.simPolicySaving = false;
      elCmhk.disabled = false;
      elExt.disabled = false;
    }
  }

  for (const radio of document.querySelectorAll('input[name="sim_slot"]')) {
    radio.addEventListener("change", syncSimApplyDisabled);
  }
  $("sim-autoswitch").addEventListener("change", syncSimApplyDisabled);
  $("sim-disable-cmhk").addEventListener("change", applySimPolicy);
  $("sim-disable-ext").addEventListener("change", applySimPolicy);

  // ---- Populate static max station options ----
  const maxSel = $("wifi-max");
  for (let i = 1; i <= 32; i++) {
    const opt = document.createElement("option");
    opt.value = String(i);
    opt.textContent = `${i} 台`;
    maxSel.appendChild(opt);
  }

  // ---- Toggle password visibility buttons ----
  for (const btn of document.querySelectorAll(".toggle-secret")) {
    btn.addEventListener("click", () => {
      const input = $(btn.dataset.target);
      if (!input) return;
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      btn.setAttribute("aria-pressed", show ? "true" : "false");
      btn.textContent = show ? "隐藏" : "显示";
    });
  }

  // ---- Dirty tracking ----
  function bindDirty(formId, key) {
    const form = $(formId);
    if (!form) return;
    form.addEventListener("input", () => { state.formsDirty[key] = true; });
    form.addEventListener("change", () => { state.formsDirty[key] = true; });
  }
  bindDirty("form-sim", "sim");
  bindDirty("form-quota", "quota");
  bindDirty("form-wifi", "wifi");
  bindDirty("form-wifi-adv", "wifiAdv");
  bindDirty("form-mac", "mac");
  bindDirty("form-network", "net");
  bindDirty("form-apn", "apn");
  bindDirty("form-dhcp", "lan");
  bindDirty("form-mtu", "mtu");
  bindDirty("form-bands", "bands");
  bindDirty("form-celllock", "celllock");
  bindDirty("form-power-policy", "powerPolicy");

  function clearErr(id) {
    const el = $(id);
    if (el) el.textContent = "";
  }

  // ---- Renderers ----
  function renderIdentityFields(dash) {
    const mask = (v) => (v ? (state.showIds ? v : "••••••••") : "--");
    $("sys-imei").textContent = mask(dash.imei);
    $("sys-imsi").textContent = mask(dash.imsi);
    $("sys-iccid").textContent = mask(dash.iccid);
    $("sys-sn").textContent = mask(dash.sn);
  }

  function renderBackups(backups) {
    const ul = $("backup-list");
    ul.textContent = "";
    if (!Array.isArray(backups) || backups.length === 0) {
      const li = document.createElement("li");
      li.className = "empty-block";
      li.textContent = "暂无本地备份记录";
      ul.appendChild(li);
      return;
    }
    for (const b of backups) {
      const li = document.createElement("li");
      li.className = "backup-item";
      const name = document.createElement("span");
      name.className = "backup-name";
      name.textContent = b.name;
      const meta = document.createElement("span");
      meta.className = "backup-meta";
      meta.textContent = `${formatBytes(b.size_bytes)} · ${b.created_at}`;
      li.appendChild(name);
      if (window.AndroidBridge && typeof window.AndroidBridge.shareBackup === "function") {
        const right = document.createElement("div");
        right.className = "inline-actions";
        right.appendChild(meta);
        const btnShare = document.createElement("button");
        btnShare.type = "button";
        btnShare.className = "btn btn-ghost btn-xs";
        btnShare.textContent = "分享";
        btnShare.addEventListener("click", () => window.AndroidBridge.shareBackup(b.name));
        right.appendChild(btnShare);
        li.appendChild(right);
      } else {
        li.appendChild(meta);
      }
      ul.appendChild(li);
    }
  }

  function renderCells(eng) {
    const tbody = $("cells-tbody");
    tbody.textContent = "";
    const banner = $("rf-unavailable-banner");
    const avail = Boolean(eng && eng.available && !eng.busy);
    $("btn-bands-apply").disabled = !avail;
    $("btn-bands-reset").disabled = !avail;
    $("btn-cell-lock").disabled = !avail;
    $("btn-cell-unlock").disabled = !avail;
    $("btn-wifi-adv-save").disabled = !avail;
    $("btn-ussd-send").disabled = !avail;
    $("btn-netscan").disabled = !avail;
    $("btn-bench-start").disabled = !avail;
    $("btn-mtu-save").disabled = !avail;
    $("btn-mtu-1420").disabled = !avail;
    $("btn-power-policy-save").disabled = !avail;
    $("fw-ipv6-shield").disabled = !avail;
    $("btn-fw-add").disabled = !avail;
    $("wifi-adv-badge").textContent = avail ? "USB 已就绪" : "需连接 USB";
    $("ussd-avail-badge").textContent = avail ? "USB 已就绪" : "需连接 USB";
    $("power-policy-badge").textContent = avail ? "USB 已就绪" : "需连接 USB";

    if (avail && (eng.cpu_temp_c != null || eng.board_temp_c != null)) {
      const tParts = [];
      if (eng.cpu_temp_c != null) tParts.push(`CPU ${eng.cpu_temp_c}°C`);
      if (eng.board_temp_c != null) tParts.push(`主板 ${eng.board_temp_c}°C`);
      $("rf-temp-badge").textContent = tParts.join(" · ");
    } else {
      $("rf-temp-badge").textContent = "温度 --";
    }

    const canGrantUsb = Boolean(window.AndroidBridge && typeof window.AndroidBridge.requestUsbPermission === "function");
    const needsUsbPerm = Boolean(eng && eng.usb_needs_permission);
    $("btn-rf-usb-grant").hidden = !(canGrantUsb && needsUsbPerm);

    if (!eng || !eng.available) {
      banner.hidden = false;
      $("rf-unavailable-text").textContent = (eng && eng.reason) || "插上 USB 数据线后自动解锁锁频段、邻区扫描与锁基站。";
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 8;
      td.className = "empty-cell";
      td.textContent = "未检测到 USB DIAG 端口";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    if (eng.busy) {
      banner.hidden = false;
      $("rf-unavailable-text").textContent = eng.reason || "DIAG 通道正忙。";
      return;
    }
    banner.hidden = true;

    const lock = eng.cell_lock || {};
    const lockBadge = $("rf-cell-lock-badge");
    if (lock.locked) {
      lockBadge.textContent = `已锁定 EARFCN ${lock.earfcn}`;
      lockBadge.className = "metric-badge";
    } else {
      lockBadge.textContent = "未锁定";
      lockBadge.className = "metric-badge muted";
    }

    const srv = eng.serving_cell || {};
    const rows = [];
    if (srv.earfcn) {
      const extraBits = [];
      if (srv.dl_bw_mhz) extraBits.push(srv.dl_bw_mhz);
      if (srv.tac || srv.cell_id) extraBits.push(`${srv.tac || "--"}/${srv.cell_id || "--"}`);
      rows.push({
        role: "主小区",
        band: srv.band || "--",
        earfcn: srv.earfcn,
        pci: srv.pci,
        rsrp: srv.rsrp_dbm,
        rsrq: srv.rsrq_db,
        extra: extraBits.length > 0 ? extraBits.join(" · ") : "--",
      });
    }
    for (const n of eng.neighbors || []) {
      rows.push({
        role: "邻区",
        band: srv.band || "--",
        earfcn: n.earfcn,
        pci: n.pci,
        rsrp: n.rsrp_dbm,
        rsrq: n.rsrq_db,
        extra: "--",
      });
    }

    if (rows.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 8;
      td.className = "empty-cell";
      td.textContent = "暂未读取到小区信息";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const r of rows) {
      const tr = document.createElement("tr");
      const th = document.createElement("th");
      th.scope = "row";
      const roleBadge = document.createElement("span");
      roleBadge.className = `metric-badge ${r.role === "主小区" ? "" : "muted"}`;
      roleBadge.textContent = r.role;
      th.appendChild(roleBadge);
      tr.appendChild(th);

      const vals = [
        r.band,
        String(r.earfcn ?? "--"),
        String(r.pci ?? "--"),
        r.rsrp != null ? `${r.rsrp} dBm` : "--",
        r.rsrq != null ? `${r.rsrq} dB` : "--",
        r.extra,
      ];
      vals.forEach((txt, i) => {
        const td = document.createElement("td");
        td.className = i >= 1 ? "mono" : "";
        td.textContent = txt;
        tr.appendChild(td);
      });

      const tdAct = document.createElement("td");
      tdAct.className = "col-actions";
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-ghost btn-sm";
      btn.textContent = "填入锁小区";
      btn.addEventListener("click", () => {
        $("lock-earfcn").value = String(r.earfcn || "");
        $("lock-pci").value = r.pci != null ? String(r.pci) : "";
        state.formsDirty.celllock = true;
        $("lock-earfcn").focus();
      });
      tdAct.appendChild(btn);
      tr.appendChild(tdAct);
      tbody.appendChild(tr);
    }

    // Sync bands
    const bl = eng.band_lock || {};
    $("band-state-badge").textContent = bl.is_default ? "全频段默认" : "已自定义锁频";
    $("band-state-badge").className = `metric-badge ${bl.is_default ? "muted" : ""}`;
    if (!state.formsDirty.bands && Array.isArray(bl.enabled_bands)) {
      const enabledSet = new Set(bl.enabled_bands.map(Number));
      for (const cb of document.querySelectorAll('input[name="band"]')) {
        cb.checked = enabledSet.has(Number(cb.value));
      }
    }

    if (!state.formsDirty.celllock && lock.locked && lock.earfcn != null) {
      $("lock-earfcn").value = String(lock.earfcn);
    }

    // Sync Wi-Fi advanced settings
    const wa = eng.wifi_adv || {};
    if (!state.formsDirty.wifiAdv && wa.channel != null) {
      $("wifi-channel").value = String(wa.channel);
      $("wifi-autooff").value = String(wa.auto_off_sec ?? 0);
      $("wifi-dns1").value = wa.dns1 || "192.168.0.1";
      $("wifi-dns2").value = wa.dns2 || "192.168.0.1";
      $("wifi-iso").checked = Boolean(wa.ap_isolation);
      if (wa.country_code) $("wifi-country").value = wa.country_code;
    }

    // Sync power policy (Feature 2)
    const pp = eng.power_policy || {};
    if (!state.formsDirty.powerPolicy && pp.auto_power_on != null) {
      $("sys-autopoweron").checked = Boolean(pp.auto_power_on);
      $("sys-sleep").checked = Boolean(pp.sleep_enabled);
    }

    if (eng.platform) {
      $("sys-platform").textContent = `${eng.platform.soc || "UIS8310"} · ${eng.platform.os || "Mocor RTOS"}`;
    }
  }

  function renderDevices(devices, macList) {
    const list = Array.isArray(devices) ? devices : [];
    const blockedSet = new Set((macList || []).map((m) => m.toLowerCase()));
    $("devices-count-badge").textContent = `${list.length} 台`;
    const tbody = $("devices-tbody");
    tbody.textContent = "";
    if (list.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 5;
      td.className = "empty-cell";
      td.textContent = "暂无在线终端";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    const engAvail = Boolean(state.overview && state.overview.engineering && state.overview.engineering.available && !state.overview.engineering.busy);
    for (const d of list) {
      const tr = document.createElement("tr");
      const th = document.createElement("th");
      th.scope = "row";
      const ipWrap = document.createElement("div");
      ipWrap.className = "dev-meta-line";
      const ipSpan = document.createElement("span");
      ipSpan.className = "mono";
      ipSpan.textContent = d.ip || "--";
      ipWrap.appendChild(ipSpan);
      const isBlocked = d.blocked || blockedSet.has((d.mac || "").toLowerCase());
      const tag = document.createElement("span");
      tag.className = `metric-badge ${isBlocked ? "danger" : (d.conn_type === "USB" ? "" : "muted")}`;
      tag.textContent = isBlocked ? "黑名单" : (d.conn_type || "Wi-Fi");
      ipWrap.appendChild(tag);
      th.appendChild(ipWrap);
      tr.appendChild(th);

      const tdMac = document.createElement("td");
      tdMac.className = "mono";
      tdMac.textContent = d.mac || "--";
      tr.appendChild(tdMac);

      const tdVol = document.createElement("td");
      tdVol.className = "mono";
      const dn = Number(d.down_bytes || 0);
      const up = Number(d.up_bytes || 0);
      tdVol.textContent = (dn > 0 || up > 0) ? `↓${formatBytes(dn)} / ↑${formatBytes(up)}` : "--";
      tr.appendChild(tdVol);

      const tdLim = document.createElement("td");
      tdLim.className = "mono";
      const ul = d.up_limit ? `↑${d.up_limit}` : "";
      const dl = d.down_limit ? `↓${d.down_limit}` : "";
      tdLim.textContent = (ul || dl) ? `${dl} ${ul}`.trim() : "不限";
      tr.appendChild(tdLim);

      const tdAct = document.createElement("td");
      tdAct.className = "col-actions";
      const actWrap = document.createElement("div");
      actWrap.className = "cell-actions";
      if (d.mac && d.mac !== "--" && engAvail) {
        const btnRl = document.createElement("button");
        btnRl.type = "button";
        btnRl.className = "btn btn-ghost btn-xs";
        btnRl.textContent = "限速";
        btnRl.addEventListener("click", () => openRateLimitDialog(d));
        actWrap.appendChild(btnRl);
      }
      if (d.mac && d.mac !== "--" && !isBlocked && !d.is_self) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn btn-danger-ghost btn-xs";
        btn.textContent = "拉黑";
        btn.addEventListener("click", () => quickBlockMac(d.mac));
        actWrap.appendChild(btn);
      }
      if (!actWrap.hasChildNodes()) actWrap.textContent = "--";
      tdAct.appendChild(actWrap);
      tr.appendChild(tdAct);
      tbody.appendChild(tr);
    }
  }

  function renderOverview(data) {
    state.overview = data;
    const conn = data.connection || {};
    const dash = data.dashboard || {};
    const traffic = data.traffic || {};
    const sim = data.sim || {};
    const net = data.mobile_net || {};
    const apn = data.apn || {};
    const wifi = data.wifi || {};
    const macf = data.mac_filter || {};
    const lan = data.lan || {};
    const eng = data.engineering || {};

    const canGrantUsb = Boolean(window.AndroidBridge && typeof window.AndroidBridge.requestUsbPermission === "function");
    const esimNeedsUsb = Boolean(state.esimStatus && state.esimStatus.usb_needs_permission);
    $("btn-banner-usb").hidden = !(canGrantUsb && (eng.usb_needs_permission || esimNeedsUsb));

    const banner = $("conn-banner");
    if (!conn.reachable) {
      banner.hidden = false;
      $("conn-banner-text").textContent = data.error || "当前未连接到随身 WiFi（192.168.0.1），请检查 USB 或 Wi-Fi 连接。";
      $("header-dot").className = "status-dot offline";
      $("header-pill-text").textContent = "未连接设备";
      updateAuthStatusLabel(data);
      return;
    }
    if (data.auth_error) {
      banner.hidden = false;
      $("conn-banner-text").textContent = `只读数据已加载，但后台鉴权失败：${data.auth_error}`;
      if (!state.autoPromptedLogin && !data.has_saved_password) {
        state.autoPromptedLogin = true;
        openLoginDialog();
      }
    } else if (canGrantUsb && eng.usb_needs_permission) {
      banner.hidden = false;
      $("conn-banner-text").textContent = "已检测到随身 WiFi USB 工程口，授权后可解锁锁频、温度与实体 eSIM 管理。";
    } else {
      banner.hidden = true;
    }
    updateAuthStatusLabel(data);

    // Sidebar status line
    const dotClass = dash.rsrp_dbm == null ? "warn" : (dash.rsrp_dbm >= -88 ? "online" : "warn");
    $("header-dot").className = `status-dot ${dotClass}`;
    const pillParts = [
      dash.network_label || "--",
      dash.band && dash.band !== "--" ? dash.band : null,
      dash.rsrp_dbm != null ? `${dash.rsrp_dbm} dBm` : null,
    ].filter(Boolean);
    $("header-pill-text").textContent = pillParts.join(" · ");

    // Compact stat tiles
    const qBadge = $("ov-signal-quality");
    qBadge.textContent = dash.signal_quality || "--";
    qBadge.className = "badge";
    if (dash.rsrp_dbm == null) qBadge.classList.add("muted");
    else if (dash.rsrp_dbm < -98) qBadge.classList.add("danger");
    else if (dash.rsrp_dbm < -88) qBadge.classList.add("warn");

    $("ov-rsrp").textContent = dash.rsrp_dbm != null ? String(dash.rsrp_dbm) : "--";
    const srv = eng.serving_cell || {};
    const sigParts = [`${dash.band || "--"}`, `SINR ${dash.sinr_db != null ? dash.sinr_db : "--"}`];
    if (srv.pci != null) sigParts.push(`PCI ${srv.pci}`);
    $("ov-signal-meta").textContent = sigParts.join(" · ");

    $("ov-traffic-total").textContent = traffic.mifi_total || "--";
    $("ov-speed").textContent = formatSpeedText(traffic.device_speed);
    const compactVol = (s) => String(s || "--").replace(/\s*([KMG])B$/i, "$1");
    let splitText = `有线 ${compactVol(traffic.lan_used)} · 无线 ${compactVol(traffic.wifi_used)}`;
    if (traffic.quota_limit_enabled && traffic.quota_pct != null) {
      splitText += ` · 额 ${Number(traffic.quota_pct).toFixed(1)}%`;
    }
    $("ov-traffic-split").textContent = splitText;

    $("ov-battery").textContent = dash.battery_pct != null ? String(dash.battery_pct) : "--";
    const chargeEl = $("ov-charge-state");
    chargeEl.textContent = dash.is_charging ? "充电中" : "电池";
    chargeEl.className = `badge ${dash.is_charging ? "" : "muted"}`;
    const batParts = [];
    if (eng.cpu_temp_c != null) batParts.push(`CPU ${eng.cpu_temp_c}°C`);
    if (eng.board_temp_c != null) batParts.push(`主板 ${eng.board_temp_c}°C`);
    if (eng.battery_mv != null) batParts.push(`${(eng.battery_mv / 1000).toFixed(2)}V`);
    $("ov-battery-sub").textContent = batParts.length > 0
      ? batParts.join(" · ")
      : (dash.is_charging ? "USB 供电" : "未接电源");

    $("ov-clients").textContent = dash.client_count != null ? String(dash.client_count) : "--";
    $("ov-conn-mode").textContent = conn.mode === "usb" ? "USB" : (conn.mode === "wifi" ? "Wi-Fi" : "--");
    $("ov-uptime").textContent = `运行 ${dash.uptime_str || "--"}`;

    // Overview KV list
    $("ov-network").textContent = `${dash.network_label || "--"}${dash.band && dash.band !== "--" ? " · " + dash.band : ""}`;
    $("ov-conn-detail").textContent = conn.mode === "usb"
      ? `USB 有线 (${conn.active_iface || "--"})`
      : (conn.mode === "wifi" ? `Wi-Fi (${conn.active_iface || "--"})` : "--");
    $("ov-wan-ip").textContent = dash.wan_ip || "--";
    $("ov-gw-ip").textContent = conn.gateway || "--";
    $("ov-local-v4").textContent = conn.ipv4 || "--";
    $("ov-local-v6").textContent = conn.ipv6 || "无";
    $("ov-ssid").textContent = dash.ssid || "--";

    // Sync forms only when not dirty
    if (!state.formsDirty.sim && sim.sim_slot != null) {
      const radio = document.querySelector(`input[name="sim_slot"][value="${sim.sim_slot}"]`);
      if (radio) radio.checked = true;
      $("sim-autoswitch").checked = Boolean(sim.auto_switch);
    }
    syncSimControls(sim);

    // Sync monthly quota (Feature 3)
    const qPct = Number(traffic.quota_pct || 0);
    const quotaBadge = $("quota-pct-badge");
    quotaBadge.textContent = `${qPct.toFixed(1)}%`;
    quotaBadge.className = `badge ${qPct >= 95 ? "danger" : (qPct >= 80 ? "warn" : "muted")}`;
    $("quota-summary-text").textContent = `已用 ${traffic.quota_used_str || "--"} / 总额 ${traffic.quota_allowance_str || "--"}`;
    $("quota-remaining-text").textContent = `剩余 ${traffic.quota_remaining_str || "--"}`;
    const qFill = $("quota-progress-fill");
    qFill.style.inlineSize = `${Math.min(100, Math.max(0, qPct))}%`;
    qFill.className = `quota-bar-fill${qPct >= 95 ? " danger" : (qPct >= 80 ? " warn" : "")}`;
    if (!state.formsDirty.quota) {
      $("quota-enabled").checked = Boolean(traffic.quota_limit_enabled);
      $("quota-amount").value = String(traffic.quota_value ?? 1500);
      $("quota-unit").value = traffic.quota_unit || "GB";
    }

    if (!state.formsDirty.wifi && wifi.ssid != null) {
      $("wifi-ssid").value = wifi.ssid || "";
      $("wifi-password").value = wifi.password || "";
      $("wifi-max").value = String(wifi.max_clients || 10);
      $("wifi-enabled").checked = wifi.wifi_enabled !== false;
      $("wifi-hide").checked = Boolean(wifi.hide_ssid);
    }

    if (!state.formsDirty.mac) {
      const mRadio = document.querySelector(`input[name="mac_status"][value="${macf.status === 2 ? 2 : 0}"]`);
      if (mRadio) mRadio.checked = true;
      $("mac-list").value = (macf.macs || []).join("\n");
    }

    renderDevices(data.devices, macf.macs);
    renderCells(eng);

    if (!state.formsDirty.net) {
      $("net-data-open").checked = net.data_open !== false;
      $("net-roaming").checked = Boolean(net.roaming);
      const ntRadio = document.querySelector(`input[name="net_type"][value="${net.net_type === 1 ? 1 : 2}"]`);
      if (ntRadio) ntRadio.checked = true;
    }

    if (!state.formsDirty.apn && apn.apn != null) {
      $("apn-name").value = apn.name || "";
      $("apn-apn").value = apn.apn || "";
      $("apn-user").value = apn.user || "";
      $("apn-pass").value = apn.password || "";
      $("apn-auth").value = apn.auth_type || "0";
      $("apn-protocol").value = apn.protocol || "IPV4V6";
      $("apn-mcc").value = apn.mcc || "";
      $("apn-mnc").value = apn.mnc || "";
    }

    if (!state.formsDirty.lan && lan.gateway_ip) {
      $("lan-gw").value = lan.gateway_ip;
      $("lan-start").value = lan.dhcp_start || "";
      $("lan-end").value = lan.dhcp_end || "";
    }
    $("lan-cur-mode").textContent = conn.mode === "usb"
      ? `USB 有线 (${conn.active_iface || "--"})`
      : (conn.mode === "wifi" ? `Wi-Fi (${conn.active_iface || "--"})` : "--");
    $("lan-cur-ip").textContent = conn.ipv4 || "--";
    $("lan-pool-count").textContent = computePoolCount(lan.dhcp_start, lan.dhcp_end);

    // Sync MTU & Firewall (Feature 5)
    const nt = data.net_tuning || {};
    if (!state.formsDirty.mtu) {
      $("mtu-v4").value = String(nt.mtu_v4 ?? 1500);
      $("mtu-v6").value = String(nt.mtu_v6 ?? 1500);
    }
    $("mtu-live-badge").textContent = `V4 ${nt.mtu_v4 ?? 1500} · V6 ${nt.mtu_v6 ?? 1500}`;

    const fw = data.firewall || {};
    $("fw-ipv6-addr").textContent = conn.ipv6 || "无";
    $("fw-chain-badge").textContent = `${fw.total || 0} 条规则`;
    $("fw-chain-badge").className = `badge ${(fw.total || 0) > 0 ? "" : "muted"}`;
    if (!$("fw-ipv6-shield").disabled) {
      $("fw-ipv6-shield").checked = Boolean(fw.shield_enabled);
    }
    renderFirewallRules(fw.rules || []);

    $("sys-sw").textContent = dash.sw_version || "--";
    $("sys-hw").textContent = dash.hw_version || "--";
    $("sys-dev").textContent = dash.dev_version || "--";
    $("sys-mac").textContent = dash.mac_address || "--";
    renderIdentityFields(dash);
    renderBackups(data.backups);
  }

  async function refreshOverview(silent = false, full = false) {
    const reqSeq = ++state.overviewSeq;
    try {
      const data = await apiGet(full ? "/api/overview?full=1" : "/api/overview");
      if (reqSeq !== state.overviewSeq || state.mutationInFlight > 0) return;
      renderOverview(data);
    } catch (err) {
      if (reqSeq !== state.overviewSeq) return;
      if (!silent) showToast(err.message, "err");
      $("header-dot").className = "status-dot offline";
      $("header-pill-text").textContent = "本地服务不可达";
    }
  }

  // ---- eSIM Manager ----
  function renderEsimStatus(data) {
    state.esimStatus = data;
    $("esim-slot-badge").textContent = `当前卡槽：${data.sim_slot_label || "--"}`;
    const canGrantUsb = Boolean(window.AndroidBridge && typeof window.AndroidBridge.requestUsbPermission === "function");
    $("btn-esim-usb-grant").hidden = !(canGrantUsb && data.usb_needs_permission);
    $("btn-esim-switch-ext").hidden = !(data.needs_external_slot && data.usb_diag && !data.external_disabled);
    $("btn-esim-force").hidden = (data.sim_slot === 2);
    $("btn-esim-force").disabled = Boolean(data.external_disabled && data.sim_slot === 2);
    $("btn-esim-download").disabled = !data.is_euicc;

    const statusMsg = $("esim-status-msg");
    const workspace = $("esim-workspace");
    const listEl = $("esim-profiles-list");

    if (!data.is_euicc) {
      workspace.hidden = true;
      statusMsg.hidden = false;
      statusMsg.textContent = data.message || "未检测到可管理的 eUICC 芯片";
      $("esim-prof-count").textContent = "0 个";
      listEl.textContent = "";
      return;
    }

    statusMsg.hidden = false;
    statusMsg.textContent = "已连接 eUICC 芯片，可免拔卡启停或写入套餐";
    workspace.hidden = false;
    const chip = data.chip || {};
    $("esim-eid").textContent = chip.eid ? (state.showEsimIds ? chip.eid : "••••••••") : "--";
    $("esim-free-nvm").textContent = chip.free_nvm_bytes != null
      ? formatBytes(chip.free_nvm_bytes)
      : (chip.fw_ver ? `FW ${chip.fw_ver}` : "标准 eUICC");
    $("esim-driver").textContent = data.driver === "at" ? "USB DIAG · AT (SSYS 1)" : (data.driver || "at");

    const profs = (Array.isArray(data.profiles) ? data.profiles.slice() : [])
      .sort((a, b) => (b.state === "enabled" ? 1 : 0) - (a.state === "enabled" ? 1 : 0));
    $("esim-prof-count").textContent = `${profs.length} 个`;
    $("esim-dl-details").open = (profs.length === 0);
    listEl.textContent = "";
    if (profs.length === 0) {
      const empty = document.createElement("div");
      empty.className = "empty-block";
      empty.textContent = data.profile_error ? `读取套餐失败：${data.profile_error}` : "卡片内暂无 eSIM 套餐";
      listEl.appendChild(empty);
      return;
    }

    for (const p of profs) {
      const isEn = p.state === "enabled";
      const row = document.createElement("div");
      row.className = `profile-row${isEn ? " is-enabled" : ""}`;

      const main = document.createElement("div");
      main.className = "profile-main";

      const head = document.createElement("div");
      head.className = "profile-head";
      const title = document.createElement("span");
      title.className = "profile-title";
      const hasNick = Boolean((p.nickname || "").trim());
      title.textContent = hasNick ? p.nickname : (p.name || p.provider || "未命名套餐");
      const badge = document.createElement("span");
      badge.className = `badge ${isEn ? "" : "muted"}`;
      badge.textContent = isEn ? "已启用" : "未启用";
      head.appendChild(title);
      head.appendChild(badge);
      main.appendChild(head);

      const meta = document.createElement("div");
      meta.className = "profile-meta mono";
      const maskedIccid = state.showEsimIds ? p.iccid : (p.iccid ? `••••${p.iccid.slice(-6)}` : "--");
      const providerLabel = hasNick ? (p.provider || p.name || "--") : (p.provider || "--");
      meta.textContent = `${providerLabel} · ICCID ${maskedIccid}`;
      main.appendChild(meta);
      row.appendChild(main);

      const actions = document.createElement("div");
      actions.className = "profile-actions";
      const btnToggle = document.createElement("button");
      btnToggle.type = "button";
      btnToggle.className = `btn btn-xs ${isEn ? "btn-secondary" : "btn-primary"}`;
      btnToggle.textContent = isEn ? "禁用" : "启用";
      btnToggle.addEventListener("click", () => esimAction(isEn ? "disable" : "enable", p.iccid));
      actions.appendChild(btnToggle);

      const btnNick = document.createElement("button");
      btnNick.type = "button";
      btnNick.className = "btn btn-ghost btn-xs";
      btnNick.textContent = "备注";
      btnNick.addEventListener("click", () => openNicknameDialog(p.iccid, p.nickname || p.name || ""));
      actions.appendChild(btnNick);

      const btnDel = document.createElement("button");
      btnDel.type = "button";
      btnDel.className = "btn btn-danger-ghost btn-xs";
      btnDel.textContent = "删除";
      btnDel.addEventListener("click", () => {
        openConfirmDialog(
          "确认删除该 eSIM 套餐？",
          `将永久删除 ${p.nickname || p.name || p.provider || "此套餐"}，删除后通常无法重新下载。`,
          "确认删除",
          () => esimAction("delete", p.iccid)
        );
      });
      actions.appendChild(btnDel);

      row.appendChild(actions);
      listEl.appendChild(row);
    }
  }

  async function loadEsimStatus(force = false) {
    if (state.overview && state.overview.sim && state.overview.sim.sim_slot_label && state.overview.sim.sim_slot_label !== "--") {
      $("esim-slot-badge").textContent = `当前卡槽：${state.overview.sim.sim_slot_label}`;
    }
    $("esim-status-msg").hidden = false;
    $("esim-status-msg").textContent = force ? "正在读取 eUICC 芯片信息…" : "正在检查卡槽状态…";
    try {
      const data = await apiGet(`/api/esim/status${force ? "?force=1" : ""}`);
      state.esimLoaded = true;
      renderEsimStatus(data);
    } catch (err) {
      $("esim-status-msg").textContent = `检测失败：${err.message}`;
    }
  }

  async function esimAction(action, iccid, extra = {}) {
    try {
      const res = await apiPost("/api/esim/action", { action, iccid, ...extra });
      showToast(res.message || "eSIM 操作完成", "ok");
      loadEsimStatus(true);
    } catch (err) {
      showToast(err.message, "err");
    }
  }

  $("btn-esim-refresh").addEventListener("click", () => loadEsimStatus(false));
  $("btn-esim-force").addEventListener("click", () => loadEsimStatus(true));
  $("btn-esim-switch-ext").addEventListener("click", async () => {
    const btn = $("btn-esim-switch-ext");
    btn.disabled = true;
    const statusMsg = $("esim-status-msg");
    statusMsg.hidden = false;
    statusMsg.textContent = "正在切换至外置插拔卡并初始化芯片（约 5–10 秒）…";
    try {
      await apiPost("/api/sim/switch", { slot: 2 });
      showToast("已切换至外置插拔卡，正在等待芯片就绪…", "ok");
      await new Promise((resolve) => setTimeout(resolve, 1000));
      await Promise.all([refreshOverview(true), loadEsimStatus(false)]);
    } catch (err) {
      statusMsg.textContent = `切卡失败：${err.message}`;
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });
  $("btn-esim-toggle-id").addEventListener("click", () => {
    state.showEsimIds = !state.showEsimIds;
    const btn = $("btn-esim-toggle-id");
    btn.setAttribute("aria-pressed", state.showEsimIds ? "true" : "false");
    btn.textContent = state.showEsimIds ? "隐藏" : "显示";
    if (state.esimStatus) renderEsimStatus(state.esimStatus);
  });

  $("esim-lpa-code").addEventListener("input", () => {
    const val = $("esim-lpa-code").value.trim();
    if (val.toUpperCase().startsWith("LPA:1$")) {
      const parts = val.split("$");
      if (parts[1]) $("esim-smdp").value = parts[1];
      if (parts[2]) $("esim-mid").value = parts[2];
    }
  });

  $("form-esim-download").addEventListener("submit", async (e) => {
    e.preventDefault();
    const smdp = $("esim-smdp").value.trim();
    const activation = $("esim-lpa-code").value.trim();
    if (!smdp && !activation) {
      showToast("请粘贴 LPA 激活码或填写 SM-DP+ 地址", "err");
      $("esim-lpa-code").focus();
      return;
    }
    const btn = $("btn-esim-download");
    btn.disabled = true;
    const oldTxt = btn.textContent;
    btn.textContent = "正在下载写入…";
    try {
      const res = await apiPost("/api/esim/action", {
        action: "download",
        activation_code: activation,
        smdp,
        matching_id: $("esim-mid").value.trim(),
        confirm_code: $("esim-cc").value.trim(),
      });
      showToast(res.message || "新套餐已写入", "ok");
      $("form-esim-download").reset();
      loadEsimStatus(true);
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = oldTxt;
    }
  });

  function renderFirewallRules(rules) {
    const ul = $("fw-rules-list");
    ul.textContent = "";
    if (!Array.isArray(rules) || rules.length === 0) {
      const li = document.createElement("li");
      li.className = "empty-block";
      li.textContent = "暂无已登记的硬件防火墙规则";
      ul.appendChild(li);
      return;
    }
    for (const r of rules) {
      const li = document.createElement("li");
      li.className = "backup-item";
      const left = document.createElement("div");
      left.className = "dev-meta-line";
      const badge = document.createElement("span");
      badge.className = `badge ${r.action === "deny" ? "danger" : ""}`;
      badge.textContent = r.action === "deny" ? "拦截" : "放行";
      const name = document.createElement("span");
      name.className = "backup-name";
      name.textContent = `${r.label || `${r.family} ${r.port_start}-${r.port_end}`} · ${r.chain || "RX"}`;
      left.appendChild(badge);
      left.appendChild(name);
      li.appendChild(left);

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-danger-ghost btn-xs";
      btn.textContent = "删除";
      btn.addEventListener("click", async () => {
        try {
          const res = await apiPost("/api/eng/firewall", { action: "delete_rule", id: r.id });
          showToast(res.message || "规则已删除", "ok");
          refreshOverview(true);
        } catch (err) {
          showToast(err.message, "err");
        }
      });
      li.appendChild(btn);
      ul.appendChild(li);
    }
  }

  // ---- Form Submissions ----
  $("form-sim").addEventListener("submit", async (e) => {
    e.preventDefault();
    const checked = document.querySelector('input[name="sim_slot"]:checked');
    if (!checked) return;
    const btn = $("btn-sim-apply");
    btn.disabled = true;
    try {
      const res = await apiPost("/api/sim/switch", {
        slot: Number(checked.value),
        auto_switch: Boolean($("sim-autoswitch").checked),
      });
      state.formsDirty.sim = false;
      showToast(res.message || "切卡指令已发送", "ok");
      const targetSlot = Number(checked.value);
      setTimeout(() => {
        refreshOverview(true);
        if (targetSlot === 2 || state.esimLoaded) {
          loadEsimStatus(false);
        }
      }, 2200);
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
      syncSimApplyDisabled();
    }
  });

  $("btn-quota-1500").addEventListener("click", () => {
    $("quota-enabled").checked = true;
    $("quota-amount").value = "1500";
    $("quota-unit").value = "GB";
    state.formsDirty.quota = true;
  });

  $("form-quota").addEventListener("submit", async (e) => {
    e.preventDefault();
    const amount = Number($("quota-amount").value.trim());
    if (!Number.isFinite(amount) || amount < 0.1) {
      showToast("请输入有效的套餐额度（≥ 0.1）", "err");
      $("quota-amount").focus();
      return;
    }
    const btn = $("btn-quota-save");
    btn.disabled = true;
    try {
      const res = await apiPost("/api/quota", {
        enabled: Boolean($("quota-enabled").checked),
        amount,
        unit: $("quota-unit").value,
      });
      state.formsDirty.quota = false;
      showToast(res.message || "配额已保存", "ok");
      refreshOverview(true);
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  $("form-bands").addEventListener("submit", async (e) => {
    e.preventDefault();
    const bands = Array.from(document.querySelectorAll('input[name="band"]:checked')).map((el) => Number(el.value));
    if (bands.length === 0) {
      showToast("至少勾选一个 LTE 频段", "err");
      return;
    }
    const btn = $("btn-bands-apply");
    btn.disabled = true;
    try {
      const res = await apiPost("/api/eng/bands", { bands });
      state.formsDirty.bands = false;
      showToast(res.message || "频段锁定已应用", "ok");
      setTimeout(() => refreshOverview(true), 2600);
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  $("btn-bands-reset").addEventListener("click", async () => {
    const btn = $("btn-bands-reset");
    btn.disabled = true;
    try {
      const res = await apiPost("/api/eng/bands", { reset: true });
      state.formsDirty.bands = false;
      showToast(res.message || "已恢复全频段默认", "ok");
      setTimeout(() => refreshOverview(true), 2600);
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  $("lock-earfcn").addEventListener("input", () => clearErr("celllock-err"));
  $("lock-pci").addEventListener("input", () => clearErr("celllock-err"));

  $("form-celllock").addEventListener("submit", async (e) => {
    e.preventDefault();
    const earfcnRaw = $("lock-earfcn").value.trim();
    const pciRaw = $("lock-pci").value.trim();
    if (!/^\d+$/.test(earfcnRaw)) {
      $("celllock-err").textContent = "请输入有效的 EARFCN 正整数。";
      $("lock-earfcn").focus();
      return;
    }
    if (pciRaw && (!/^\d+$/.test(pciRaw) || Number(pciRaw) > 503)) {
      $("celllock-err").textContent = "PCI 需在 0–503 之间。";
      $("lock-pci").focus();
      return;
    }
    const btn = $("btn-cell-lock");
    btn.disabled = true;
    try {
      const res = await apiPost("/api/eng/celllock", {
        earfcn: Number(earfcnRaw),
        pci: pciRaw ? Number(pciRaw) : null,
      });
      state.formsDirty.celllock = false;
      showToast(res.message || "小区锁定已应用", "ok");
      setTimeout(() => refreshOverview(true), 2600);
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  $("btn-cell-unlock").addEventListener("click", async () => {
    const btn = $("btn-cell-unlock");
    btn.disabled = true;
    try {
      const res = await apiPost("/api/eng/celllock", { unlock: true });
      state.formsDirty.celllock = false;
      $("lock-earfcn").value = "";
      $("lock-pci").value = "";
      showToast(res.message || "已解除锁定", "ok");
      setTimeout(() => refreshOverview(true), 2600);
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  $("wifi-ssid").addEventListener("input", () => {
    clearErr("wifi-ssid-err");
    $("wifi-ssid").removeAttribute("aria-invalid");
  });
  $("wifi-password").addEventListener("input", () => {
    clearErr("wifi-pwd-err");
    $("wifi-password").removeAttribute("aria-invalid");
  });

  $("form-wifi").addEventListener("submit", async (e) => {
    e.preventDefault();
    const ssid = $("wifi-ssid").value.trim();
    const password = $("wifi-password").value;
    const badChars = /[`~!@#$^&*()=|{}':;,\[\].<>/?~！@#￥\\…&*（）——|{}【】‘；：”’。，、？"']/;
    if (!ssid || ssid.length > 31 || ssid.includes(" ") || badChars.test(ssid)) {
      $("wifi-ssid-err").textContent = "SSID 需为 1–31 个字符，不能含空格或特殊符号。";
      $("wifi-ssid").setAttribute("aria-invalid", "true");
      $("wifi-ssid").focus();
      return;
    }
    if (password.length < 8 || password.length > 60 || /[\s"']/.test(password)) {
      $("wifi-pwd-err").textContent = "密码需为 8–60 个字符，不能含空格或引号。";
      $("wifi-password").setAttribute("aria-invalid", "true");
      $("wifi-password").focus();
      return;
    }
    const btn = $("btn-wifi-save");
    btn.disabled = true;
    try {
      const res = await apiPost("/api/wifi", {
        ssid,
        password,
        max_clients: Number($("wifi-max").value),
        wifi_enabled: $("wifi-enabled").checked,
        hide_ssid: $("wifi-hide").checked,
      });
      state.formsDirty.wifi = false;
      showToast(res.message || "Wi-Fi 设置已保存", "ok");
      setTimeout(() => refreshOverview(true), 2200);
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  $("form-wifi-adv").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = $("btn-wifi-adv-save");
    btn.disabled = true;
    try {
      const res = await apiPost("/api/eng/wifi_adv", {
        channel: Number($("wifi-channel").value),
        auto_off_sec: Number($("wifi-autooff").value || 0),
        dns1: $("wifi-dns1").value.trim(),
        dns2: $("wifi-dns2").value.trim(),
        ap_isolation: $("wifi-iso").checked,
        country_code: $("wifi-country").value,
      });
      state.formsDirty.wifiAdv = false;
      showToast(res.message || "Wi-Fi 硬件调优已下发", "ok");
      refreshOverview(true);
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  // ---- Band Benchmark & NETSCAN (Feature 4) ----
  function renderBenchResults(data) {
    const running = Boolean(data.running);
    const badge = $("bench-status-badge");
    badge.textContent = running ? `测速中 ${data.completed || 0}/${data.total || 0}` : (data.finished_at ? `已完成 (${data.finished_at})` : "空闲");
    badge.className = `badge ${running ? "" : "muted"}`;
    $("btn-bench-start").hidden = running;
    $("btn-bench-stop").hidden = !running;
    if (running) {
      $("bench-progress-text").textContent = data.phase || "测速进行中…";
    } else if (data.summary) {
      $("bench-progress-text").textContent = data.summary;
    } else {
      $("bench-progress-text").textContent = "勾选上方 LTE 频段后点击开始，防 35 秒看门狗自动回滚";
    }

    const tbody = $("bench-tbody");
    tbody.textContent = "";
    const rows = Array.isArray(data.results) ? data.results : [];
    if (rows.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 6;
      td.className = "empty-cell";
      td.textContent = running ? "正在切换频段并测量…" : "尚未运行测速";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    const maxDl = Math.max(...rows.map((r) => Number(r.dl_mbps || 0)));
    for (const r of rows) {
      const tr = document.createElement("tr");
      const th = document.createElement("th");
      th.scope = "row";
      const bBadge = document.createElement("span");
      const isBest = maxDl > 0 && Number(r.dl_mbps) === maxDl;
      bBadge.className = `metric-badge ${r.status !== "正常" ? "danger" : (isBest ? "" : "muted")}`;
      bBadge.textContent = r.band_label || `B${r.band}`;
      th.appendChild(bBadge);
      tr.appendChild(th);

      const cellInfo = r.earfcn ? `${r.dl_bw_mhz || "--"} · PCI ${r.pci ?? "--"}` : r.status;
      const rfInfo = r.rsrp_dbm != null ? `${r.rsrp_dbm} dBm / ${r.rsrq_db ?? "--"}` : "--";
      const pingInfo = r.ping_ms != null ? `${r.ping_ms} ms` : "--";
      const dlInfo = r.status === "正常" ? `${Number(r.dl_mbps || 0).toFixed(2)} Mbps` : "无服务";
      [cellInfo, rfInfo, pingInfo, dlInfo].forEach((txt) => {
        const td = document.createElement("td");
        td.className = "mono";
        td.textContent = txt;
        tr.appendChild(td);
      });

      const tdAct = document.createElement("td");
      tdAct.className = "col-actions";
      if (r.status === "正常") {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn btn-ghost btn-xs";
        btn.textContent = "锁定";
        btn.addEventListener("click", async () => {
          try {
            const res = await apiPost("/api/eng/bands", { bands: [Number(r.band)] });
            state.formsDirty.bands = false;
            showToast(res.message || `已锁定 ${r.band_label}`, "ok");
            setTimeout(() => refreshOverview(true), 2400);
          } catch (err) {
            showToast(err.message, "err");
          }
        });
        tdAct.appendChild(btn);
      } else {
        tdAct.textContent = "--";
      }
      tr.appendChild(tdAct);
      tbody.appendChild(tr);
    }
  }

  async function pollBenchStatus() {
    try {
      const data = await apiGet("/api/eng/band_benchmark/status");
      renderBenchResults(data);
      if (data.running) {
        clearTimeout(state.benchPollTimer);
        state.benchPollTimer = setTimeout(pollBenchStatus, 1800);
      } else {
        clearTimeout(state.benchPollTimer);
        state.benchPollTimer = null;
        if (data.finished_at) refreshOverview(true);
      }
    } catch (_) {}
  }

  $("btn-bench-start").addEventListener("click", async () => {
    const bands = Array.from(document.querySelectorAll('input[name="band"]:checked')).map((el) => Number(el.value));
    if (bands.length === 0) {
      showToast("请至少勾选一个要测速的 LTE 频段", "err");
      return;
    }
    $("btn-bench-start").disabled = true;
    try {
      const res = await apiPost("/api/eng/band_benchmark/start", {
        bands,
        auto_lock_best: Boolean($("bench-autolock").checked),
      });
      showToast(res.message || "已开始自动测速", "ok");
      pollBenchStatus();
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      $("btn-bench-start").disabled = false;
    }
  });

  $("btn-bench-stop").addEventListener("click", async () => {
    try {
      const res = await apiPost("/api/eng/band_benchmark/stop", {});
      showToast(res.message || "正在停止测速…", "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  $("btn-netscan").addEventListener("click", async () => {
    const btn = $("btn-netscan");
    btn.disabled = true;
    const oldTxt = btn.textContent;
    btn.textContent = "正在扫频…";
    try {
      const res = await apiPost("/api/eng/netscan", { max_cells: 12, min_rssi: -120 });
      $("netscan-note-row").hidden = !res.note;
      $("netscan-note").textContent = res.note || "";
      const tbody = $("netscan-tbody");
      tbody.textContent = "";
      const cells = Array.isArray(res.cells) ? res.cells : [];
      if (cells.length === 0) {
        const tr = document.createElement("tr");
        const td = document.createElement("td");
        td.colSpan = 7;
        td.className = "empty-cell";
        td.textContent = "未扫描到可用 LTE 小区";
        tr.appendChild(td);
        tbody.appendChild(tr);
      } else {
        for (const c of cells) {
          const tr = document.createElement("tr");
          const th = document.createElement("th");
          th.scope = "row";
          const bd = document.createElement("span");
          bd.className = `metric-badge ${c.role === "主小区" ? "" : "muted"}`;
          bd.textContent = c.role || "邻区";
          th.appendChild(bd);
          tr.appendChild(th);
          [
            c.band || "--",
            String(c.earfcn ?? "--"),
            String(c.pci ?? "--"),
            c.rsrp_dbm != null ? `${c.rsrp_dbm} dBm` : "--",
            c.extra || "--",
          ].forEach((txt, i) => {
            const td = document.createElement("td");
            td.className = i >= 1 ? "mono" : "";
            td.textContent = txt;
            tr.appendChild(td);
          });
          const tdAct = document.createElement("td");
          tdAct.className = "col-actions";
          if (c.earfcn) {
            const fBtn = document.createElement("button");
            fBtn.type = "button";
            fBtn.className = "btn btn-ghost btn-xs";
            fBtn.textContent = "填入锁小区";
            fBtn.addEventListener("click", () => {
              $("lock-earfcn").value = String(c.earfcn);
              $("lock-pci").value = c.pci != null ? String(c.pci) : "";
              state.formsDirty.celllock = true;
              $("lock-earfcn").focus();
            });
            tdAct.appendChild(fBtn);
          } else {
            tdAct.textContent = "--";
          }
          tr.appendChild(tdAct);
          tbody.appendChild(tr);
        }
      }
      showToast(`扫频完成：发现 ${cells.length} 个小区记录`, "ok");
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = oldTxt;
    }
  });

  $("mac-list").addEventListener("input", () => clearErr("mac-list-err"));

  $("form-mac").addEventListener("submit", async (e) => {
    e.preventDefault();
    const status = Number((document.querySelector('input[name="mac_status"]:checked') || {}).value || 0);
    const macs = $("mac-list").value
      .split(/[\n,;\s]+/)
      .map((s) => s.trim().toLowerCase())
      .filter(Boolean);
    const reMac = /^[0-9a-f]{2}(?::[0-9a-f]{2}){5}$/;
    const invalid = macs.find((m) => !reMac.test(m));
    if (invalid) {
      $("mac-list-err").textContent = `无效的 MAC 地址：${invalid}`;
      $("mac-list").focus();
      return;
    }
    const btn = $("btn-mac-save");
    btn.disabled = true;
    try {
      const res = await apiPost("/api/macfilter", { status, macs: macs.slice(0, 10) });
      state.formsDirty.mac = false;
      showToast(res.message || "MAC 规则已保存", "ok");
      refreshOverview(true);
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  async function quickBlockMac(mac) {
    const curMacs = ((state.overview && state.overview.mac_filter && state.overview.mac_filter.macs) || []).slice();
    const lower = mac.toLowerCase();
    if (!curMacs.includes(lower)) curMacs.push(lower);
    try {
      await apiPost("/api/macfilter", { status: 2, macs: curMacs.slice(0, 10) });
      state.formsDirty.mac = false;
      showToast(`已将 ${lower} 加入黑名单`, "ok");
      refreshOverview(true);
    } catch (err) {
      showToast(err.message, "err");
    }
  }

  $("form-network").addEventListener("submit", async (e) => {
    e.preventDefault();
    const nt = Number((document.querySelector('input[name="net_type"]:checked') || {}).value || 2);
    const btn = $("btn-net-save");
    btn.disabled = true;
    try {
      const res = await apiPost("/api/network", {
        net_type: nt,
        roaming: $("net-roaming").checked,
        data_open: $("net-data-open").checked,
      });
      state.formsDirty.net = false;
      showToast(res.message || "移动网络设置已保存", "ok");
      setTimeout(() => refreshOverview(true), 1200);
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  $("apn-apn").addEventListener("input", () => clearErr("apn-err"));

  $("form-apn").addEventListener("submit", async (e) => {
    e.preventDefault();
    const apnVal = $("apn-apn").value.trim();
    if (!apnVal) {
      $("apn-err").textContent = "APN 不能为空。";
      $("apn-apn").focus();
      return;
    }
    const btn = $("btn-apn-save");
    btn.disabled = true;
    try {
      const res = await apiPost("/api/apn", {
        name: $("apn-name").value.trim(),
        apn: apnVal,
        user: $("apn-user").value.trim(),
        password: $("apn-pass").value,
        auth_type: $("apn-auth").value,
        protocol: $("apn-protocol").value,
        mcc: $("apn-mcc").value.trim(),
        mnc: $("apn-mnc").value.trim(),
      });
      state.formsDirty.apn = false;
      showToast(res.message || "APN 已保存", "ok");
      refreshOverview(true);
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  // ---- SMS & USSD ----
  function updateSmsDeleteBtn() {
    const checked = document.querySelectorAll(".sms-check:checked");
    $("btn-sms-delete").disabled = checked.length === 0;
  }

  async function loadSms(page = 1) {
    const listEl = $("sms-list");
    listEl.textContent = "";
    const loading = document.createElement("div");
    loading.className = "empty-block";
    loading.textContent = "正在读取短信…";
    listEl.appendChild(loading);
    try {
      const data = await apiGet(`/api/sms?page=${page}`);
      state.smsLoaded = true;
      state.smsPage = data.cur_page || 1;
      state.smsTotalPages = Math.max(1, data.total_page || 1);
      $("sms-count-badge").textContent = `${data.total_records || 0} 条`;
      $("sms-page-info").textContent = `第 ${state.smsPage} / ${state.smsTotalPages} 页`;
      $("btn-sms-prev").disabled = state.smsPage <= 1;
      $("btn-sms-next").disabled = state.smsPage >= state.smsTotalPages;

      listEl.textContent = "";
      const items = data.items || [];
      if (items.length === 0) {
        const empty = document.createElement("div");
        empty.className = "empty-block";
        empty.textContent = "收件箱为空（接口正常响应）";
        listEl.appendChild(empty);
      } else {
        for (const msg of items) {
          const row = document.createElement("div");
          row.className = "sms-item";
          const cb = document.createElement("input");
          cb.type = "checkbox";
          cb.className = "sms-check";
          cb.value = String(msg.id ?? "");
          cb.setAttribute("aria-label", `选择来自 ${msg.phone} 的短信`);
          cb.addEventListener("change", updateSmsDeleteBtn);
          row.appendChild(cb);

          const body = document.createElement("div");
          body.className = "sms-item-body";
          const head = document.createElement("div");
          head.className = "sms-item-head";
          const phone = document.createElement("span");
          phone.className = "sms-phone";
          phone.textContent = msg.phone || "未知号码";
          const date = document.createElement("span");
          date.className = "sms-date";
          date.textContent = msg.date || "";
          head.appendChild(phone);
          head.appendChild(date);

          const content = document.createElement("p");
          content.className = "sms-content";
          content.textContent = msg.content || "";
          body.appendChild(head);
          body.appendChild(content);
          row.appendChild(body);
          listEl.appendChild(row);
        }
      }
      updateSmsDeleteBtn();
    } catch (err) {
      listEl.textContent = "";
      const errEl = document.createElement("div");
      errEl.className = "empty-block";
      errEl.textContent = `加载失败：${err.message}`;
      listEl.appendChild(errEl);
    }
  }

  $("btn-sms-refresh").addEventListener("click", () => loadSms(state.smsPage));
  $("btn-sms-prev").addEventListener("click", () => loadSms(Math.max(1, state.smsPage - 1)));
  $("btn-sms-next").addEventListener("click", () => loadSms(Math.min(state.smsTotalPages, state.smsPage + 1)));

  $("btn-sms-delete").addEventListener("click", async () => {
    const ids = Array.from(document.querySelectorAll(".sms-check:checked"))
      .map((el) => Number(el.value))
      .filter((n) => Number.isFinite(n));
    if (ids.length === 0) return;
    try {
      await apiPost("/api/sms/delete", { ids, page: state.smsPage });
      showToast("已删除选中短信", "ok");
      loadSms(state.smsPage);
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  $("form-sms-send").addEventListener("submit", async (e) => {
    e.preventDefault();
    const phone = $("sms-phone").value.trim();
    const content = $("sms-content").value.trim();
    if (!phone || !content) {
      showToast("请填写收件号码和短信内容", "err");
      return;
    }
    const btn = $("btn-sms-send");
    btn.disabled = true;
    try {
      const res = await apiPost("/api/sms/send", { phone, content });
      showToast(res.message || "短信已发送", "ok");
      $("sms-content").value = "";
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  $("form-ussd").addEventListener("submit", async (e) => {
    e.preventDefault();
    const code = $("ussd-code").value.trim();
    if (!code) return;
    const btn = $("btn-ussd-send");
    const out = $("ussd-response");
    btn.disabled = true;
    out.hidden = false;
    out.textContent = "正在等待运营商返回…";
    try {
      const res = await apiPost("/api/eng/ussd", { code });
      out.textContent = res.response || "无返回文本";
    } catch (err) {
      out.textContent = `发送失败：${err.message}`;
    } finally {
      btn.disabled = false;
    }
  });

  // ---- DHCP / LAN ----
  function parseLanIp(str) {
    const parts = str.trim().split(".");
    if (parts.length !== 4) return null;
    const nums = parts.map((p) => (/^\d+$/.test(p) ? Number(p) : -1));
    if (nums[0] !== 192 || nums[1] !== 168) return null;
    if (nums[2] < 0 || nums[2] > 255 || nums[3] < 1 || nums[3] > 254) return null;
    return nums;
  }

  for (const id of ["lan-gw", "lan-start", "lan-end"]) {
    $(id).addEventListener("input", () => clearErr("lan-err"));
  }

  $("form-dhcp").addEventListener("submit", async (e) => {
    e.preventDefault();
    const gwIp = $("lan-gw").value.trim();
    const startIp = $("lan-start").value.trim();
    const endIp = $("lan-end").value.trim();
    const pg = parseLanIp(gwIp);
    const ps = parseLanIp(startIp);
    const pe = parseLanIp(endIp);
    if (!(pg && ps && pe)) {
      $("lan-err").textContent = "仅支持 192.168.x.y 网段，末位范围为 1–254。";
      $("lan-gw").focus();
      return;
    }
    if (!(pg[2] === ps[2] && ps[2] === pe[2])) {
      $("lan-err").textContent = "网关与 DHCP 地址池必须处于同一网段。";
      $("lan-start").focus();
      return;
    }
    if (ps[3] > pe[3]) {
      $("lan-err").textContent = "起始地址不能大于结束地址。";
      $("lan-start").focus();
      return;
    }
    if (pg[3] >= ps[3] && pg[3] <= pe[3]) {
      $("lan-err").textContent = "网关地址不能落在 DHCP 分配范围之内。";
      $("lan-gw").focus();
      return;
    }
    const btn = $("btn-lan-save");
    btn.disabled = true;
    try {
      const res = await apiPost("/api/dhcp", {
        gateway_ip: gwIp,
        dhcp_start: startIp,
        dhcp_end: endIp,
      });
      state.formsDirty.lan = false;
      showToast(res.message || "局域网设置已保存", "ok");
      refreshOverview(true);
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  // ---- MTU & Hardware Firewall (Feature 5) ----
  $("btn-mtu-1420").addEventListener("click", () => {
    $("mtu-v4").value = "1420";
    $("mtu-v6").value = "1420";
    state.formsDirty.mtu = true;
  });

  $("form-mtu").addEventListener("submit", async (e) => {
    e.preventDefault();
    const v4 = Number($("mtu-v4").value.trim());
    const v6 = Number($("mtu-v6").value.trim());
    if (!(v4 >= 1280 && v4 <= 1500 && v6 >= 1280 && v6 <= 1500)) {
      showToast("MTU 需在 1280–1500 之间", "err");
      return;
    }
    const btn = $("btn-mtu-save");
    btn.disabled = true;
    try {
      const res = await apiPost("/api/eng/mtu", { mtu_v4: v4, mtu_v6: v6 });
      state.formsDirty.mtu = false;
      showToast(res.message || "MTU 已应用", "ok");
      refreshOverview(true);
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  $("fw-ipv6-shield").addEventListener("change", async () => {
    const sw = $("fw-ipv6-shield");
    const want = Boolean(sw.checked);
    sw.disabled = true;
    try {
      const res = await apiPost("/api/eng/firewall", { action: "toggle_ipv6_shield", enabled: want });
      showToast(res.message || "防火墙已更新", "ok");
      refreshOverview(true);
    } catch (err) {
      sw.checked = !want;
      showToast(err.message, "err");
    } finally {
      sw.disabled = false;
    }
  });

  $("form-fw-rule").addEventListener("submit", async (e) => {
    e.preventDefault();
    const pstart = Number($("fw-pstart").value.trim());
    const pend = Number(($("fw-pend").value.trim() || $("fw-pstart").value.trim()));
    if (!Number.isFinite(pstart) || !Number.isFinite(pend) || pstart < 0 || pend > 65535 || pstart > pend) {
      showToast("请输入有效的端口范围（0–65535）", "err");
      return;
    }
    const btn = $("btn-fw-add");
    btn.disabled = true;
    try {
      const res = await apiPost("/api/eng/firewall", {
        action: "add_rule",
        family: $("fw-family").value,
        proto: Number($("fw-proto").value),
        port_start: pstart,
        port_end: pend,
        rule_action: $("fw-action").value,
        chain: "RX",
      });
      $("fw-pstart").value = "";
      $("fw-pend").value = "";
      showToast(res.message || "规则已添加", "ok");
      refreshOverview(true);
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  // ---- Power Policy (Feature 2) ----
  $("form-power-policy").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = $("btn-power-policy-save");
    btn.disabled = true;
    try {
      const res = await apiPost("/api/eng/power_policy", {
        auto_power_on: Boolean($("sys-autopoweron").checked),
        sleep_enabled: Boolean($("sys-sleep").checked),
      });
      state.formsDirty.powerPolicy = false;
      showToast(res.message || "电源策略已保存", "ok");
      refreshOverview(true);
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  // ---- System: IDs, Backup, Password, Power & Generic Confirm Dialogs ----
  $("btn-toggle-ids").addEventListener("click", () => {
    state.showIds = !state.showIds;
    const btn = $("btn-toggle-ids");
    btn.setAttribute("aria-pressed", state.showIds ? "true" : "false");
    btn.textContent = state.showIds ? "隐藏标识" : "显示完整标识";
    if (state.overview && state.overview.dashboard) {
      renderIdentityFields(state.overview.dashboard);
    }
  });

  $("btn-run-backup").addEventListener("click", async () => {
    const btn = $("btn-run-backup");
    btn.disabled = true;
    const prevText = btn.textContent;
    btn.textContent = "正在备份…";
    try {
      const res = await apiPost("/api/backup", {});
      showToast(`备份完成：共 ${res.file_count} 个文件 (${formatBytes(res.archive_size_bytes)})`, "ok");
      refreshOverview(true);
    } catch (err) {
      showToast(`备份失败：${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = prevText;
    }
  });

  for (const id of ["pwd-old", "pwd-new", "pwd-confirm"]) {
    $(id).addEventListener("input", () => clearErr("pwd-err"));
  }

  $("form-password").addEventListener("submit", async (e) => {
    e.preventDefault();
    const oldPw = $("pwd-old").value.trim();
    const newPw = $("pwd-new").value.trim();
    const confirmPw = $("pwd-confirm").value.trim();
    if (!/^[A-Za-z0-9]{4,20}$/.test(newPw)) {
      $("pwd-err").textContent = "新密码需为 4–20 位英文字母或数字。";
      $("pwd-new").focus();
      return;
    }
    if (newPw !== confirmPw) {
      $("pwd-err").textContent = "两次输入的新密码不一致。";
      $("pwd-confirm").focus();
      return;
    }
    const btn = $("btn-pwd-save");
    btn.disabled = true;
    try {
      const res = await apiPost("/api/password", { old_password: oldPw, new_password: newPw });
      showToast(res.message || "密码已更新", "ok");
      $("form-password").reset();
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  // Native <dialog> helpers
  const confirmDialog = $("confirm-dialog");
  const nickDialog = $("nickname-dialog");
  const rlDialog = $("ratelimit-dialog");
  const loginDialog = $("login-dialog");
  for (const dlg of [confirmDialog, nickDialog, rlDialog, loginDialog]) {
    if (!("closedBy" in HTMLDialogElement.prototype)) {
      const outside = (e) => {
        const r = dlg.getBoundingClientRect();
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
      };
      let pressedOutside = false;
      dlg.addEventListener("pointerdown", (e) => { pressedOutside = outside(e); });
      dlg.addEventListener("pointerup", (e) => {
        if (pressedOutside && outside(e)) dlg.close("cancel");
      });
    }
  }

  function updateAuthStatusLabel(data) {
    const el = $("sys-auth-status");
    if (!el || !data) return;
    const saved = data.has_saved_password ? `已保存账号 ${data.admin_user || "admin"}` : "未保存本地凭据";
    const gwLabel = data.custom_gateway ? `指定网关 ${data.custom_gateway}` : "网关自动检测";
    el.textContent = `${saved} · ${gwLabel}`;
  }

  function openLoginDialog() {
    clearErr("login-err");
    $("login-user").value = (state.overview && state.overview.admin_user) || "admin";
    $("login-gw").value = (state.overview && state.overview.custom_gateway) || "";
    $("login-pass").value = "";
    if (!loginDialog.open) loginDialog.showModal();
  }

  $("btn-banner-login").addEventListener("click", openLoginDialog);
  $("btn-open-login").addEventListener("click", openLoginDialog);
  $("btn-login-cancel").addEventListener("click", () => loginDialog.close("cancel"));
  $("login-pass").addEventListener("input", () => clearErr("login-err"));
  $("login-gw").addEventListener("input", () => clearErr("login-err"));

  $("form-login").addEventListener("submit", async (e) => {
    e.preventDefault();
    clearErr("login-err");
    const username = $("login-user").value.trim() || "admin";
    const password = $("login-pass").value.trim();
    const gateway = $("login-gw").value.trim();
    if (!password) {
      $("login-err").textContent = "请输入后台管理密码。";
      $("login-pass").focus();
      return;
    }
    const btn = $("btn-login-submit");
    btn.disabled = true;
    try {
      const res = await apiPost("/api/auth/login", { username, password, gateway });
      loginDialog.close("ok");
      showToast(res.message || "凭据已保存", "ok");
      refreshOverview(true);
    } catch (err) {
      $("login-err").textContent = err.message;
    } finally {
      btn.disabled = false;
    }
  });

  function requestUsbOtgPermission() {
    try {
      if (window.AndroidBridge && typeof window.AndroidBridge.requestUsbPermission === "function") {
        window.AndroidBridge.requestUsbPermission();
      }
    } catch (_) {}
  }

  $("btn-banner-usb").addEventListener("click", requestUsbOtgPermission);
  $("btn-rf-usb-grant").addEventListener("click", requestUsbOtgPermission);
  $("btn-esim-usb-grant").addEventListener("click", requestUsbOtgPermission);

  window.__onUsbPermissionResult = (granted) => {
    if (granted) {
      showToast("已授权 USB OTG 工程口", "ok");
    } else {
      showToast("未授予 USB OTG 权限，工程功能暂不可用", "err");
    }
    refreshOverview(true);
    if ($("tab-esim").getAttribute("aria-current") === "page" || state.esimLoaded) {
      loadEsimStatus(false);
    }
  };

  window.__handleAndroidBack = () => {
    const openDlg = document.querySelector("dialog[open]");
    if (openDlg) {
      openDlg.close("cancel");
      return true;
    }
    const tabOv = $("tab-overview");
    if (tabOv && tabOv.getAttribute("aria-current") !== "page") {
      selectPane(tabOv, true);
      return true;
    }
    return false;
  };

  function openConfirmDialog(title, desc, confirmLabel, onConfirm) {
    state.pendingConfirm = onConfirm;
    $("confirm-title").textContent = title;
    $("confirm-desc").textContent = desc;
    $("confirm-submit-btn").textContent = confirmLabel;
    confirmDialog.showModal();
  }

  confirmDialog.addEventListener("close", async () => {
    const val = confirmDialog.returnValue;
    confirmDialog.returnValue = "";
    const fn = state.pendingConfirm;
    state.pendingConfirm = null;
    if (val === "confirm" && typeof fn === "function") {
      await fn();
    }
  });

  function openNicknameDialog(iccid, current) {
    state.pendingNickIccid = iccid;
    $("nick-input").value = current;
    nickDialog.showModal();
  }

  nickDialog.addEventListener("close", async () => {
    const val = nickDialog.returnValue;
    nickDialog.returnValue = "";
    const iccid = state.pendingNickIccid;
    state.pendingNickIccid = null;
    if (val === "save" && iccid) {
      await esimAction("nickname", iccid, { nickname: $("nick-input").value.trim() });
    }
  });

  function openRateLimitDialog(dev) {
    state.pendingRateLimitMac = dev.mac;
    $("rl-target-desc").textContent = `${dev.ip || "--"} · ${dev.mac}`;
    $("rl-up").value = dev.up_limit ? String(dev.up_limit) : "";
    $("rl-down").value = dev.down_limit ? String(dev.down_limit) : "";
    rlDialog.showModal();
  }

  rlDialog.addEventListener("close", async () => {
    const val = rlDialog.returnValue;
    rlDialog.returnValue = "";
    const mac = state.pendingRateLimitMac;
    state.pendingRateLimitMac = null;
    if (!mac || (val !== "save" && val !== "clear")) return;
    try {
      const payload = val === "clear"
        ? { mac, up_limit: 0, down_limit: 0 }
        : {
          mac,
          up_limit: Number($("rl-up").value.trim() || 0),
          down_limit: Number($("rl-down").value.trim() || 0),
        };
      const res = await apiPost("/api/eng/ratelimit", payload);
      showToast(res.message || "限速已更新", "ok");
      refreshOverview(true);
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  $("btn-reboot").addEventListener("click", () => {
    openConfirmDialog(
      "确认重启随身 WiFi？",
      "设备重启期间将断开网络约 20–30 秒，随后自动恢复。",
      "确认重启",
      async () => {
        try {
          const res = await apiPost("/api/device/power", { action: "reboot" });
          showToast(res.message || "指令已发送", "ok");
        } catch (err) {
          showToast(err.message, "err");
        }
      }
    );
  });

  $("btn-poweroff").addEventListener("click", () => {
    openConfirmDialog(
      "确认关闭随身 WiFi？",
      "关机后所有连接将断开，需要长按机身电源键重新开机。",
      "确认关机",
      async () => {
        try {
          const res = await apiPost("/api/device/power", { action: "poweroff" });
          showToast(res.message || "指令已发送", "ok");
        } catch (err) {
          showToast(err.message, "err");
        }
      }
    );
  });

  // ---- Refresh controls ----
  function syncAutoRefresh() {
    clearInterval(state.refreshTimer);
    if ($("auto-refresh-toggle").checked) {
      state.refreshTimer = setInterval(() => {
        if (!document.hidden) refreshOverview(true);
      }, 5000);
    }
  }

  // ---- Mobile topbar popover & refresh ----
  const mobilePrefsBtn = $("btn-mobile-prefs");
  const mobileRefreshBtn = $("btn-mobile-refresh");
  const sidebarFooter = $("sidebar-footer");

  function setMobilePrefsOpen(open) {
    if (!sidebarFooter || !mobilePrefsBtn) return;
    sidebarFooter.classList.toggle("is-open", open);
    mobilePrefsBtn.setAttribute("aria-expanded", open ? "true" : "false");
  }

  if (mobilePrefsBtn) {
    mobilePrefsBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      setMobilePrefsOpen(!sidebarFooter.classList.contains("is-open"));
    });
  }

  if (mobileRefreshBtn) {
    mobileRefreshBtn.addEventListener("click", () => {
      mobileRefreshBtn.classList.remove("is-spinning");
      void mobileRefreshBtn.offsetWidth;
      mobileRefreshBtn.classList.add("is-spinning");
      $("btn-refresh").click();
    });
  }

  document.addEventListener("pointerdown", (e) => {
    if (!sidebarFooter || !sidebarFooter.classList.contains("is-open")) return;
    if (!sidebarFooter.contains(e.target) && !mobilePrefsBtn.contains(e.target)) {
      setMobilePrefsOpen(false);
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && sidebarFooter && sidebarFooter.classList.contains("is-open")) {
      setMobilePrefsOpen(false);
    }
  });

  $("auto-refresh-toggle").addEventListener("change", syncAutoRefresh);
  $("btn-refresh").addEventListener("click", () => {
    refreshOverview(false, true);
    if ($("tab-sms").getAttribute("aria-current") === "page") {
      loadSms(state.smsPage);
    }
    if ($("tab-esim").getAttribute("aria-current") === "page") {
      loadEsimStatus(false);
    }
  });

  refreshOverview(false, true);
  pollBenchStatus();
  syncAutoRefresh();
})();
