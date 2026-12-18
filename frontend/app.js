/* Isaac Sim Workspace - frontend without a build step */
(() => {
  "use strict";
  const CFG = window.APP_CONFIG;
  const $ = (id) => document.getElementById(id);
  const { t } = window.i18n;   // dashboard texts in German / English (i18n.js); server texts stay English

  // ------------------------------------------------------------ Helpers
  const toastEl = $("toast");
  let toastTimer;
  function toast(msg, isError = false) {
    toastEl.textContent = msg;
    toastEl.classList.toggle("error", isError);
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (toastEl.hidden = true), isError ? 7000 : 3500);
  }
  // In-page "click twice" confirmation. Browser confirm() dialogs are blocked inside LMS frames (OLAT),
  // so the first click turns the button into a confirm button for 5 seconds; the second click runs the action.
  function confirmClick(btn, action, hint, label = t("confirm.delete")) {
    if (btn.dataset.armed) {
      disarm(btn);
      action();
      return;
    }
    btn._content = [...btn.childNodes];   // text or icon, restored by disarm()
    btn.dataset.armed = "1";
    btn.textContent = label;
    if (hint) toast(hint);
    btn._disarm = setTimeout(() => disarm(btn), 5000);
  }
  function disarm(btn) {
    clearTimeout(btn._disarm);
    delete btn.dataset.armed;
    btn.replaceChildren(...(btn._content || []));
  }
  const num = (n, digits) => n.toLocaleString(i18n.locale(), { minimumFractionDigits: digits, maximumFractionDigits: digits });
  const fmtSize = (b) => b < 1024 ? `${b} B` : b < 1048576 ? `${num(b / 1024, 1)} KB`
    : b < 1073741824 ? `${num(b / 1048576, 1)} MB` : `${num(b / 1073741824, 2)} GB`;
  const fmtDate = (s) => new Date(s).toLocaleString(i18n.locale(), { dateStyle: "short", timeStyle: "short" });
  const el = (tag, props = {}, ...kids) => {
    const n = Object.assign(document.createElement(tag), props);
    kids.flat().forEach((k) => n.append(k));
    return n;
  };
  // ------------------------------------------------------------ Login (own form + Cognito SRP)
  // Cognito's hosted sign-in pages send "X-Frame-Options: DENY" and cannot be shown inside a frame
  // (e.g. the OLAT course page), so the dashboard signs in through the Cognito API itself.
  // Tokens live in sessionStorage (gone when the tab is closed), like before.
  const Cog = window.AmazonCognitoIdentity;
  const userPool = new Cog.CognitoUserPool({ UserPoolId: CFG.userPoolId, ClientId: CFG.clientId, Storage: sessionStorage });
  let pendingUser = null;   // user in the middle of a challenge (new password / MFA) or a password reset

  // Cognito error code -> text key
  const AUTH_ERRORS = {
    NotAuthorizedException: "auth.wrongCredentials",
    UserNotFoundException: "auth.wrongCredentials",
    PasswordResetRequiredException: "auth.resetRequired",
    InvalidPasswordException: "auth.pwPolicy",
    InvalidParameterException: "auth.checkInput",
    CodeMismatchException: "auth.codeWrong",
    ExpiredCodeException: "auth.codeExpired",
    LimitExceededException: "auth.tooMany",
    TooManyRequestsException: "auth.tooMany",
    TooManyFailedAttemptsException: "auth.tooManyFailed",
  };
  function authError(e) {
    const m = (e && e.message) || "";
    if (e && e.i18n) return t(e.i18n);
    if (/temporary password has expired/i.test(m)) return t("auth.tempExpired");
    if (/disabled/i.test(m)) return t("auth.disabled");
    if (/password.*(policy|conform|long enough)/i.test(m)) return t("auth.pwPolicy");
    const key = AUTH_ERRORS[e && (e.code || e.name)];
    return key ? t(key) : m || t("auth.failed");   // unknown Cognito messages stay as sent (English)
  }
  // error carrying a text key, so authError() shows it in the current language
  const keyError = (key) => Object.assign(new Error(t(key)), { i18n: key });

  function authMsg(text, kind = "error") {
    const m = $("auth-msg");
    m.textContent = text || "";
    m.className = `auth-msg ${kind}`;
    m.hidden = !text;
  }
  function showStep(step) {
    document.querySelectorAll("form.auth").forEach((f) => (f.hidden = f.dataset.step !== step));
    authMsg("");
    const first = document.querySelector(`form.auth[data-step="${step}"] input`);
    if (first) first.focus();
  }
  document.querySelectorAll("form.auth [data-goto]").forEach((b) => (b.onclick = () => {
    if (b.dataset.goto === "forgot") $("fp-email").value = $("si-email").value;
    showStep(b.dataset.goto);
  }));

  // runs a form's async action with its submit button disabled
  function onSubmit(id, fn) {
    $(id).onsubmit = async (e) => {
      e.preventDefault();
      const btn = e.target.querySelector("button[type=submit]");
      btn.disabled = true;
      try { await fn(); } catch (err) { authMsg(authError(err)); } finally { btn.disabled = false; }
    };
  }
  const normEmail = (v) => v.trim().toLowerCase();
  const cognitoUser = (email) => new Cog.CognitoUser({ Username: email, Pool: userPool, Storage: sessionStorage });

  // Callbacks shared by sign-in, new-password and MFA steps
  function authCallbacks(resolve, reject) {
    return {
      onSuccess: (session) => resolve(session),
      onFailure: (err) => reject(err),
      newPasswordRequired: () => { showStep("newpw"); resolve(null); },
      totpRequired: () => { showStep("mfa"); resolve(null); },
      mfaRequired: () => reject(keyError("auth.smsUnsupported")),
      mfaSetup: () => reject(keyError("auth.mfaSetup")),
    };
  }
  const finish = (session) => { if (session) enterApp(session); };

  onSubmit("f-signin", () => new Promise((resolve, reject) => {
    pendingUser = cognitoUser(normEmail($("si-email").value));
    pendingUser.authenticateUser(new Cog.AuthenticationDetails({
      Username: normEmail($("si-email").value), Password: $("si-password").value,
    }), authCallbacks(resolve, reject));
  }).then(finish));

  onSubmit("f-newpw", () => {
    if ($("np-password").value !== $("np-password2").value) throw keyError("auth.pwMismatch");
    return new Promise((resolve, reject) => {
      pendingUser.completeNewPasswordChallenge($("np-password").value, {}, authCallbacks(resolve, reject));
    }).then(finish);
  });

  onSubmit("f-mfa", () => new Promise((resolve, reject) => {
    pendingUser.sendMFACode($("mfa-code").value.trim(), authCallbacks(resolve, reject), "SOFTWARE_TOKEN_MFA");
  }).then(finish));

  let codeDest = null;   // masked email the reset code was sent to
  const renderCodeSent = () => ($("rs-sent").textContent = t("reset.sent", { dest: codeDest || t("reset.yourEmail") }));

  onSubmit("f-forgot", () => new Promise((resolve, reject) => {
    pendingUser = cognitoUser(normEmail($("fp-email").value));
    pendingUser.forgotPassword({
      onSuccess: resolve,
      onFailure: reject,
      inputVerificationCode: (data) => {
        codeDest = (data && data.CodeDeliveryDetails && data.CodeDeliveryDetails.Destination) || null;
        renderCodeSent();
        showStep("reset");
        resolve();
      },
    });
  }));

  onSubmit("f-reset", () => new Promise((resolve, reject) => {
    pendingUser.confirmPassword($("rs-code").value.trim(), $("rs-password").value, {
      onSuccess: () => {
        $("si-email").value = pendingUser.getUsername();
        $("si-password").value = "";
        showStep("signin");
        authMsg(t("reset.done"), "info");
        resolve();
      },
      onFailure: reject,
    });
  }));

  // Current session; the SDK refreshes expired tokens with the refresh token automatically.
  function currentSession() {
    return new Promise((resolve, reject) => {
      const u = userPool.getCurrentUser();
      if (!u) return reject(new Error("not-logged-in"));
      u.getSession((err, session) => (err || !session || !session.isValid()
        ? reject(err || new Error("not-logged-in")) : resolve(session)));
    });
  }

  async function accessToken() {
    try {
      return (await currentSession()).getAccessToken().getJwtToken();
    } catch (e) {
      location.reload();   // session gone (e.g. refresh token expired) -> back to the sign-in form
      throw new Error(t("auth.sessionExpired"));
    }
  }

  function logout() {
    const u = userPool.getCurrentUser();
    if (u) u.signOut();
    sessionStorage.clear();
    location.reload();
  }

  // ------------------------------------------------------------ API
  async function api(method, path, body) {
    const r = await fetch(CFG.apiUrl + path, {
      method,
      headers: { Authorization: `Bearer ${await accessToken()}`, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw Object.assign(new Error(data.error || data.message || t("error.status", { status: r.status })), { status: r.status });
    return data;
  }

  async function busy(btn, fn) {
    btn.disabled = true;
    try { await fn(); } catch (e) { toast(e.message, true); } finally { btn.disabled = false; }
  }

  // ------------------------------------------------------------ Machine
  const PHASES = ["booting", "setup", "pulling", "syncing", "building", "starting", "ready"];
  const STATES = ["none", "requesting", "pending", "running", "stopping", "stopped", "shutting-down"];
  const stateText = (st) => (STATES.includes(st) ? t(`state.${st}`) : st);
  let pollTimer;
  let lastInstance = null;   // last status, re-rendered when the language changes
  let maxHours = 4;          // auto-stop limit shown in the help text

  // s.detail, s.lastError and search.detail come from the server and stay English
  function renderInstance(s) {
    lastInstance = s;
    const st = s.state;
    $("files-sync").hidden = st !== "running";
    let text = stateText(st), dot = "", detail = "";
    if (st === "running") {
      if (s.phase === "ready") { text = t("state.ready"); dot = "ok"; detail = t("detail.ready"); }
      else if (s.phase === "error") { text = t("state.failed"); dot = "err"; detail = s.detail; }
      else {
        text = t("state.settingUp"); dot = "busy"; detail = s.detail;
        const mins = s.phaseSince ? Math.floor((Date.now() / 1000 - s.phaseSince) / 60) : null;
        if (mins != null && mins >= 1) detail += t("detail.minutes", { n: mins });
        // normal durations: pulling ~10-20 min on first start, starting up to ~30 min (shader cache)
        const limit = { pulling: 40, starting: 45 }[s.phase] || 20;
        if (mins != null && mins >= limit) {
          dot = "err";
          detail += t("detail.tooLong");
        }
      }
    } else if (st === "requesting") {
      dot = "busy"; detail = `${s.detail || t("detail.searching")} …`;
    } else if (st === "pending" || st === "stopping" || st === "shutting-down") {
      dot = "busy";
      detail = st === "pending" ? t("detail.pending") : "";
    } else if (st === "stopped") {
      detail = t("detail.stopped");
    } else if (st === "none") {
      detail = t("detail.none");
    }
    if (s.lastError && (st === "none" || st === "stopped")) {
      text = t("state.failed"); dot = "err"; detail = s.lastError;
    }
    $("m-state").textContent = text;
    $("m-dot").className = `dot ${dot}`;
    $("m-detail").textContent = detail || "";
    $("m-type").textContent = [s.instanceType, s.zone].filter(Boolean).join(" · ");
    renderSearch(s);

    const track = $("m-track");
    const showTrack = st === "pending" || st === "requesting" || (st === "running" && s.phase !== "error");
    track.hidden = !showTrack;
    if (showTrack) {
      const idx = st === "pending" || st === "requesting" ? 0 : Math.max(0, PHASES.indexOf(s.phase));
      [...track.children].forEach((li, i) => {
        li.className = i < idx || s.phase === "ready" ? "done" : i === idx ? "now" : "";
      });
    }

    // boot log: available while the machine runs; refreshed with every status poll while open
    const logBox = $("m-log");
    logBox.hidden = st !== "running";
    if (!logBox.hidden && logBox.open) loadLog();

    const open = $("btn-open");
    open.hidden = !s.viewerUrl;
    if (s.viewerUrl) open.href = s.viewerUrl;
    $("btn-start").hidden = !(st === "none" || st === "stopped");
    $("btn-stop").hidden = !(st === "running" || st === "pending");
    $("btn-allow").hidden = st !== "running";
    $("btn-terminate").hidden = !(st === "running" || st === "stopped");

    $("m-facts").hidden = st === "none" || st === "requesting";
    $("f-ip").textContent = s.publicIp || "–";
    $("f-native-ip").textContent = s.publicIp || "–";
    $("f-allowed").textContent = (s.allowedIps || []).join(", ") || "–";
    $("f-hours").textContent = s.runningHours != null ? `${s.runningHours.toLocaleString(i18n.locale())} h` : "–";
    if (s.maxSessionHours) { maxHours = s.maxSessionHours; $("f-max").textContent = maxHours; }

    const transitional = ["requesting", "pending", "stopping", "shutting-down"].includes(st) || (st === "running" && s.phase !== "ready" && s.phase !== "error");
    clearTimeout(pollTimer);
    pollTimer = setTimeout(loadInstance, transitional ? 8000 : 45000);
  }

  // ------------------------------------------------------------ GPU capacity search (type x zone grid)
  // result -> pill style; labels are "result.<result>", tooltips "resultHelp.<result>" in i18n.js
  const RESULT = {
    trying: "busy", launched: "ok", no_capacity: "err", not_offered: "",
    quota: "warn", skipped_quota: "", not_tried: "", error: "err",
  };
  const RESULT_HELP = ["quota", "skipped_quota", "not_offered", "not_tried"];

  function renderSearch(s) {
    const box = $("m-search");
    const search = s.search;
    // Show the search while it runs, when it failed, or for the machine it started.
    // Once that machine is stopped or deleted, the old result is no longer relevant.
    const relevant = search && (search.phase === "requesting" || search.phase === "error"
      || ["pending", "running"].includes(s.state));
    box.hidden = !relevant || !search.types || !search.types.length;
    if (box.hidden) return;
    const running = search.phase === "requesting";
    const zones = search.zones || [];
    $("s-when").textContent = running ? t("search.runningNow")
      : t("search.at", { time: new Date(search.ts * 1000).toLocaleTimeString(i18n.locale(), { timeStyle: "short" }) });

    // summary line: which machine was found and whether it is connected (Isaac Sim stream ready)
    let summary;
    if (running) {
      const tried = Object.values(search.attempts || {}).filter((a) => a.result !== "trying").length;
      summary = t("search.checked", { n: tried, m: search.types.length * zones.length });
    } else if (search.phase === "error") {
      summary = t("search.failed", { detail: search.detail });
    } else {
      const hit = Object.entries(search.attempts || {}).find(([, a]) => a.result === "launched");
      const [type, zone] = hit ? hit[0].split("|") : [s.instanceType, s.zone];
      const conn = s.state === "running" && s.phase === "ready" ? t("search.connReady")
        : s.state === "running" ? t("search.connStarting")
        : s.state === "pending" ? t("search.connBooting")
        : t("search.connNone");
      summary = t("search.started", { type: type || "?", zone: zone || "?", conn });
    }
    $("s-summary").textContent = summary;

    // zone headers: "eu-central-1a" -> "Zone 1a" (full name as tooltip)
    $("s-head").replaceChildren(el("tr", {}, el("th", { textContent: t("search.type") }),
      ...zones.map((z) => el("th", { textContent: t("search.zone", { z: z.split("-").pop() }), title: z }))));
    $("s-body").replaceChildren(...search.types.map((type) => el("tr", {},
      el("td", {}, el("code", { textContent: type })),
      ...zones.map((z) => {
        const a = (search.attempts || {})[`${type}|${z}`];
        const known = a && a.result in RESULT;
        const [label, cls] = a ? (known ? [t(`result.${a.result}`), RESULT[a.result]] : [a.code || a.result, "err"])
          : [running ? t("search.waiting") : t("search.notTried"), ""];
        const help = a && RESULT_HELP.includes(a.result) ? t(`resultHelp.${a.result}`) : "";
        return el("td", {}, el("span", { className: `pill ${cls}`, textContent: label, title: (a && a.code) || help }));
      }),
    )));
  }

  async function loadLog() {
    try {
      const { log, updated } = await api("GET", "/instance/log");
      const pre = $("log-text");
      const atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 20;
      pre.textContent = log || t("log.empty");
      if (atBottom) pre.scrollTop = pre.scrollHeight;
      $("log-when").textContent = updated
        ? t("log.updated", { time: new Date(updated).toLocaleTimeString(i18n.locale(), { timeStyle: "medium" }) }) : "";
    } catch (e) { $("log-text").textContent = e.message; }
  }
  $("m-log").addEventListener("toggle", (e) => { if (e.target.open) loadLog(); });

  async function loadInstance() {
    try { renderInstance(await api("GET", "/instance")); }
    catch (e) { toast(e.message, true); clearTimeout(pollTimer); pollTimer = setTimeout(loadInstance, 30000); }
  }

  $("btn-start").onclick = (e) => busy(e.currentTarget, async () => {
    renderInstance(await api("POST", "/instance/start"));
    toast(t("toast.requested"));
  });
  $("btn-stop").onclick = (e) => busy(e.currentTarget, async () => {
    renderInstance(await api("POST", "/instance/stop"));
    toast(t("toast.stopping"));
  });
  $("btn-allow").onclick = (e) => busy(e.currentTarget, async () => {
    renderInstance(await api("POST", "/instance/allow-ip"));
    toast(t("toast.ipSwitched"));
  });
  $("btn-terminate").onclick = (e) => {
    const btn = e.currentTarget;
    confirmClick(btn, () => busy(btn, async () => {
      await api("POST", "/instance/terminate");
      toast(t("toast.deleting"));
      setTimeout(loadInstance, 2000);
    }), t("confirm.machineHint"), t("confirm.machine"));
  };

  // ------------------------------------------------------------ My files (file manager)
  // Paths are relative to the user's S3 folder, which the machine mirrors to /workspace in Isaac Sim.
  // Folder paths end with "/"; "" is the top folder.
  let listing = null;            // last GET /files answer, re-rendered when the language changes
  let cwd = "";                  // folder shown
  const selected = new Set();    // selected paths in cwd
  let editing = null;            // inline input: { kind: "new" } or { kind: "rename", path }
  let dragged = null;            // paths being dragged onto a folder

  const ICONS = {
    folder: '<path d="M2 4.5A1.5 1.5 0 0 1 3.5 3h3l1.5 1.5h4.5A1.5 1.5 0 0 1 14 6v5.5a1.5 1.5 0 0 1-1.5 1.5h-9A1.5 1.5 0 0 1 2 11.5z"/>',
    file: '<path d="M4 2h5l3 3v8.5a.5.5 0 0 1-.5.5h-7a.5.5 0 0 1-.5-.5v-11A.5.5 0 0 1 4 2z"/><path d="M9 2v3h3"/>',
    download: '<path d="M8 2.5v8M4.5 7 8 10.5 11.5 7M3 13.5h10"/>',
    rename: '<path d="M10.5 2.5 13.5 5.5 6 13H3v-3z"/>',
    trash: '<path d="M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.6 8.5h5.8l.6-8.5"/>',
  };
  const icon = (name) => {
    const span = el("span", { className: "ico" });
    span.innerHTML = `<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">${ICONS[name]}</svg>`;
    return span;
  };
  const isFolder = (p) => p.endsWith("/");
  const baseName = (p) => p.replace(/\/$/, "").split("/").pop();
  const parentOf = (p) => p.replace(/[^/]+\/?$/, "");
  const SYNC_FILE = ".isaac-sync";
  function validName(name) {
    const n = name.trim();
    if (!n || n.includes("/") || n.includes("\\") || n === "." || n === ".." || n === SYNC_FILE) throw new Error(t("files.badName"));
    return n;
  }
  // translated text for the API's "already exists" / "not found" answers, otherwise the server text
  const fileError = (e) => (e.status === 409 ? t("files.exists") : e.status === 404 ? t("files.gone") : e.message);

  async function loadFiles() {
    try {
      listing = await api("GET", "/files");
      while (cwd && !listing.folders.includes(cwd)) cwd = parentOf(cwd);   // folder gone: show its parent
      renderFiles();
    } catch (e) { toast(e.message, true); }
  }

  function children() {
    const inCwd = (p) => p.startsWith(cwd) && p !== cwd && !p.slice(cwd.length).replace(/\/$/, "").includes("/");
    return {
      folders: listing.folders.filter(inCwd).map((path) => {
        const below = listing.files.filter((f) => f.name.startsWith(path));
        return { path, size: below.reduce((a, f) => a + f.size, 0), count: below.length };
      }),
      files: listing.files.filter((f) => inCwd(f.name)),
    };
  }

  function renderFiles() {
    const { folders, files } = children();
    const here = new Set([...folders.map((f) => f.path), ...files.map((f) => f.name)]);
    [...selected].forEach((p) => here.has(p) || selected.delete(p));
    $("files-usage").textContent = t(listing.count === 1 ? "files.usageOne" : "files.usage",
      { size: fmtSize(listing.totalSize), count: num(listing.count, 0) });
    renderCrumbs();
    renderBars();
    const rows = [];
    if (editing && editing.kind === "new") rows.push(editRow("", "folder"));
    folders.forEach((f) => rows.push(editing && editing.path === f.path ? editRow(f.path, "folder") : folderRow(f)));
    files.forEach((f) => rows.push(editing && editing.path === f.name ? editRow(f.name, "file") : fileRow(f)));
    $("file-list").replaceChildren(...rows);
    const empty = !folders.length && !files.length && !editing;
    $("files-empty").hidden = !empty;
    $("files-empty").textContent = t(cwd ? "files.emptyFolder" : "files.empty");
    $("sel-all").checked = here.size > 0 && selected.size === here.size;
    $("sel-all").indeterminate = selected.size > 0 && selected.size < here.size;
    $("sel-all").disabled = here.size === 0;
    const focus = $("file-list").querySelector("input.rename");
    if (focus) { focus.focus(); focus.select(); }
  }

  function renderCrumbs() {
    const parts = cwd ? cwd.slice(0, -1).split("/") : [];
    const crumbs = [el("button", { className: "crumb", type: "button", textContent: "/workspace" })];
    crumbs[0].dataset.path = "";
    parts.forEach((name, i) => {
      const b = el("button", { className: "crumb", type: "button", textContent: name });
      b.dataset.path = parts.slice(0, i + 1).join("/") + "/";
      crumbs.push(el("span", { className: "sep", textContent: "/", ariaHidden: "true" }), b);
    });
    crumbs.forEach((b) => {
      if (!b.dataset || b.dataset.path === undefined) return;
      if (b.dataset.path === cwd) b.setAttribute("aria-current", "location");
      b.onclick = () => openFolder(b.dataset.path);
      dropTarget(b, b.dataset.path);
    });
    $("crumbs").replaceChildren(...crumbs);
  }

  function renderBars() {
    const moving = !$("files-move").hidden;
    $("files-tools").hidden = selected.size > 0;
    $("files-select").hidden = selected.size === 0 || moving;
    if (selected.size === 0) $("files-move").hidden = true;
    $("sel-count").textContent = t("files.selected", { n: selected.size });
  }

  function selectBox(path) {
    const box = el("input", { type: "checkbox", checked: selected.has(path) });
    box.setAttribute("aria-label", t("files.select", { name: baseName(path) }));
    box.onchange = () => { box.checked ? selected.add(path) : selected.delete(path); renderFiles(); };
    return el("td", { className: "sel" }, box);
  }
  function actionBtn(name, label, onclick, extra = "") {
    const b = el("button", { type: "button", className: `icon-btn ${extra}`, title: label, onclick }, icon(name));
    b.setAttribute("aria-label", label);
    return b;
  }
  function draggable(row, path) {
    row.draggable = true;
    row.addEventListener("dragstart", (e) => {
      dragged = selected.has(path) ? [...selected] : [path];
      e.dataTransfer.setData("application/x-isaac-paths", JSON.stringify(dragged));
      e.dataTransfer.effectAllowed = "move";
    });
    row.addEventListener("dragend", () => (dragged = null));
  }
  // folder rows and breadcrumb parts accept rows dragged from the list
  function dropTarget(node, folder) {
    const ok = (e) => dragged && e.dataTransfer.types.includes("application/x-isaac-paths")
      && dragged.every((p) => p !== folder && parentOf(p) !== folder && !(isFolder(p) && folder.startsWith(p)));
    node.addEventListener("dragover", (e) => { if (ok(e)) { e.preventDefault(); node.classList.add("drop-over"); } });
    node.addEventListener("dragleave", () => node.classList.remove("drop-over"));
    node.addEventListener("drop", (e) => {
      node.classList.remove("drop-over");
      if (!ok(e)) return;
      e.preventDefault();
      moveItems(dragged, folder);
    });
  }

  function folderRow(f) {
    const name = baseName(f.path);
    const open = el("button", { type: "button", className: "name-btn", onclick: () => openFolder(f.path) }, icon("folder"), el("span", { textContent: name }));
    const row = el("tr", { className: "folder" },
      selectBox(f.path),
      el("td", { className: "name" }, open),
      el("td", { className: "num", textContent: f.count ? fmtSize(f.size) : "" }),
      el("td", { className: "modified muted", textContent: t(f.count === 1 ? "files.countOne" : "files.count", { n: num(f.count, 0) }) }),
      el("td", { className: "row-actions" },
        actionBtn("rename", t("files.rename"), () => startEdit({ kind: "rename", path: f.path })),
        actionBtn("trash", t("files.delete"), (e) => confirmClick(e.currentTarget, () => removePaths([f.path]),
          t(f.count ? "files.deleteFolderHint" : "files.deleteEmptyFolderHint", { name, n: num(f.count, 0) })), "danger")));
    draggable(row, f.path);
    dropTarget(row, f.path);
    return row;
  }

  function fileRow(f) {
    const name = baseName(f.name);
    const row = el("tr", {},
      selectBox(f.name),
      el("td", { className: "name" }, el("span", { className: "name-text" }, icon("file"), el("span", { textContent: name }))),
      el("td", { className: "num", textContent: fmtSize(f.size) }),
      el("td", { className: "modified", textContent: fmtDate(f.lastModified) }),
      el("td", { className: "row-actions" },
        actionBtn("download", t("files.download"), () => download(f.name)),
        actionBtn("rename", t("files.rename"), () => startEdit({ kind: "rename", path: f.name })),
        actionBtn("trash", t("files.delete"), (e) => confirmClick(e.currentTarget, () => removePaths([f.name]),
          t("files.deleteHint", { name })), "danger")));
    draggable(row, f.name);
    return row;
  }

  // inline input for a new folder or a new name; Enter saves, Esc cancels
  function editRow(path, kind) {
    const input = el("input", { className: "rename", type: "text", value: path ? baseName(path) : "",
      placeholder: t("files.folderName"), maxLength: 255 });
    input.setAttribute("aria-label", path ? t("files.rename") : t("files.folderName"));
    const form = el("form", { className: "inline-edit" }, icon(kind), input,
      el("button", { type: "submit", className: "btn small primary", textContent: t("files.save") }),
      el("button", { type: "button", className: "btn small ghost", textContent: t("files.cancel"), onclick: () => stopEdit() }));
    input.onkeydown = (e) => { if (e.key === "Escape") { e.preventDefault(); stopEdit(); } };
    form.onsubmit = async (e) => {
      e.preventDefault();
      const btn = form.querySelector("button[type=submit]");
      await busy(btn, async () => {
        const name = validName(input.value);
        if (!path) {
          await api("POST", "/files/folder", { path: `${cwd}${name}/` }).catch((err) => { throw new Error(fileError(err)); });
        } else if (name !== baseName(path)) {
          const to = parentOf(path) + name + (isFolder(path) ? "/" : "");
          await runMove([{ from: path, to }]);
        }
        editing = null;
        await loadFiles();
      });
    };
    return el("tr", { className: "editing" }, el("td", { className: "sel" }), el("td", { colSpan: 4 }, form));
  }
  function startEdit(e) { editing = e; renderFiles(); }
  function stopEdit() { editing = null; renderFiles(); }

  function openFolder(path) {
    cwd = path;
    selected.clear();
    editing = null;
    $("files-move").hidden = true;
    renderFiles();
  }

  async function download(name) {
    try {
      const { url } = await api("GET", `/files/download-url?name=${encodeURIComponent(name)}`);
      location.assign(url);
    } catch (e) { toast(fileError(e), true); }
  }

  async function removePaths(paths) {
    try {
      await api("POST", "/files/delete", { paths });
      toast(t(paths.length === 1 ? (isFolder(paths[0]) ? "files.folderDeleted" : "files.deleted") : "files.itemsDeleted", { n: paths.length }));
      paths.forEach((p) => selected.delete(p));
      await loadFiles();
    } catch (e) { toast(fileError(e), true); }
  }

  // The API moves for up to 20 s and then answers remaining=true; repeat with resume=true until done.
  // A gateway timeout (503/504) means the last copy took longer: it continues, so just ask again.
  async function runMove(moves) {
    let resume = false;
    for (let attempt = 0; attempt < 60; attempt++) {
      try {
        const r = await api("POST", "/files/move", { moves, resume });
        if (!r.remaining) return;
      } catch (e) {
        if (e.status !== 503 && e.status !== 504) throw new Error(fileError(e));
        await new Promise((res) => setTimeout(res, 3000));
      }
      resume = true;
    }
    throw new Error(t("files.moveSlow"));
  }

  async function moveItems(paths, target) {
    const moves = paths.filter((p) => parentOf(p) !== target)
      .map((p) => ({ from: p, to: target + baseName(p) + (isFolder(p) ? "/" : "") }));
    if (!moves.length) return;
    toast(t("files.moving"));
    try {
      await runMove(moves);
      selected.clear();
      $("files-move").hidden = true;
      toast(t("files.moved", { n: moves.length }));
    } catch (e) { toast(e.message, true); }
    await loadFiles();
  }

  // ---- toolbar, selection bar, move bar
  $("btn-newfolder").onclick = () => startEdit({ kind: "new" });
  $("btn-refresh").onclick = (e) => busy(e.currentTarget, loadFiles);
  // while the machine runs, files saved in Isaac Sim arrive in S3 within about 30 s: refresh the list
  // then too, unless the user is typing a name, choosing a move target or dragging
  setInterval(() => {
    if (listing && lastInstance && lastInstance.state === "running" && !editing && !dragged
        && $("files-move").hidden && !document.hidden && !document.querySelector(".files [data-armed]")) loadFiles();
  }, 30000);
  $("sel-all").onchange = (e) => {
    const { folders, files } = children();
    selected.clear();
    if (e.target.checked) [...folders.map((f) => f.path), ...files.map((f) => f.name)].forEach((p) => selected.add(p));
    renderFiles();
  };
  $("btn-sel-clear").onclick = () => { selected.clear(); renderFiles(); };
  $("btn-sel-delete").onclick = (e) => confirmClick(e.currentTarget, () => removePaths([...selected]),
    t("files.deleteSelectedHint", { n: selected.size }));
  $("btn-sel-move").onclick = () => {
    // every folder except the selected ones, their subfolders and the current folder
    const blocked = (f) => [...selected].some((p) => isFolder(p) && f.startsWith(p)) || f === cwd;
    const options = ["", ...listing.folders].filter((f) => !blocked(f))
      .map((f) => el("option", { value: f, textContent: `/workspace/${f}` }));
    if (!options.length) { toast(t("files.noTarget"), true); return; }
    $("move-target").replaceChildren(...options);
    $("files-move").hidden = false;
    renderBars();
    $("move-target").focus();
  };
  $("btn-move-cancel").onclick = () => { $("files-move").hidden = true; renderBars(); };
  $("files-move").onsubmit = async (e) => {
    e.preventDefault();
    const btn = e.target.querySelector("button[type=submit]");
    btn.disabled = true;
    await moveItems([...selected], $("move-target").value);
    btn.disabled = false;
  };

  // ---- upload: files, a chosen folder, or files and folders dropped on the drop zone; all into cwd
  function putWithProgress(url, file, onProgress) {
    return new Promise((resolve, reject) => {
      const x = new XMLHttpRequest();
      x.open("PUT", url);
      x.upload.onprogress = (ev) => ev.lengthComputable && onProgress(ev.loaded / ev.total);
      x.onload = () => (x.status < 300 ? resolve() : reject(new Error(t("files.uploadFailed", { status: x.status }))));
      x.onerror = () => reject(new Error(t("files.uploadNetwork")));
      x.send(file);
    });
  }

  // items: [{ file, path }] with path relative to cwd; dirs: folder paths (to keep empty dropped folders)
  async function upload(items, dirs = []) {
    const base = cwd;
    const list = $("uploads");
    const one = async ({ file, path }) => {
      const name = base + path;
      const pct = el("span", { textContent: "0 %" });
      const row = el("li", {}, el("span", { textContent: name }), pct);
      list.append(row);
      try {
        if (file.size > 5 * 1024 ** 3) throw new Error(t("files.tooLarge"));
        const { url } = await api("POST", "/files/upload-url", { name }).catch((e) => { throw new Error(fileError(e)); });
        await putWithProgress(url, file, (p) => (pct.textContent = `${Math.round(p * 100)} %`));
        row.remove();
      } catch (e) {
        pct.textContent = t("files.error");
        toast(`${name}: ${e.message}`, true);
      }
    };
    const queue = [...items];
    await Promise.all(Array.from({ length: Math.min(4, queue.length) }, async () => {
      while (queue.length) await one(queue.shift());
    }));
    for (const d of dirs) {
      if (!items.some((i) => i.path.startsWith(d))) {
        await api("POST", "/files/folder", { path: base + d }).catch((e) => toast(`${base + d}: ${fileError(e)}`, true));
      }
    }
    await loadFiles();
  }

  // reads a dropped folder recursively (File and Directory Entries API)
  async function readEntry(entry, prefix, items, dirs) {
    if (entry.isFile) {
      const file = await new Promise((res, rej) => entry.file(res, rej));
      items.push({ file, path: prefix + entry.name });
    } else if (entry.isDirectory) {
      const dir = `${prefix}${entry.name}/`;
      dirs.push(dir);
      const reader = entry.createReader();
      for (;;) {
        const batch = await new Promise((res, rej) => reader.readEntries(res, rej));   // returns at most ~100 at a time
        if (!batch.length) break;
        for (const child of batch) await readEntry(child, dir, items, dirs);
      }
    }
  }

  $("file-input").onchange = (e) => { upload([...e.target.files].map((file) => ({ file, path: file.name }))); e.target.value = ""; };
  const dz = $("dropzone");
  const externalDrag = (e) => !dragged && e.dataTransfer.types.includes("Files");
  ["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, (e) => { if (externalDrag(e)) { e.preventDefault(); dz.classList.add("over"); } }));
  ["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, () => dz.classList.remove("over")));
  dz.addEventListener("drop", async (e) => {
    if (!externalDrag(e)) return;
    e.preventDefault();
    const entries = [...e.dataTransfer.items].map((i) => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
    if (!entries.length) { upload([...e.dataTransfer.files].map((file) => ({ file, path: file.name }))); return; }
    const items = [], dirs = [];
    try { for (const entry of entries) await readEntry(entry, "", items, dirs); }
    catch (err) { toast(err.message, true); return; }
    upload(items, dirs);
  });

  // ------------------------------------------------------------ Pipeline (3D environment from recordings)
  // Each job runs on its own GPU machine (src/pipeline.py). Messages, hints and warnings written by the
  // pipeline itself are German, as it writes them; the machine's own status details are English.
  const MEDIA_EXT = /\.(mp4|mov|m4v|mkv|jpe?g|png|heic|heif)$/i;
  const PL_ACTIVE = ["starting", "running", "cancelling"];
  const PL_PILL = { starting: "busy", running: "busy", cancelling: "busy", succeeded: "ok", failed: "err" };
  const PL_NAME = /^[\p{L}\p{N}_][\p{L}\p{N}_ .-]{0,63}$/u;
  let plData = null, plTimer, plNameTouched = false;
  const plLogs = new Map();   // job id -> log text, for the logs that are open

  async function loadPipeline() {
    clearTimeout(plTimer);
    try {
      const [data] = await Promise.all([api("GET", "/pipeline/jobs"), loadFiles()]);
      plData = data;
      await Promise.all([...plLogs.keys()].map(loadJobLog));
      renderPipeline();
    } catch (e) { toast(e.message, true); }
    const busyNow = plData && (plData.setup.building || plData.jobs.some((j) => PL_ACTIVE.includes(j.status)));
    if (busyNow && !$("view-pipeline").hidden) plTimer = setTimeout(loadPipeline, 15000);
  }

  function plFolders() {
    if (!listing) return [];
    return listing.folders.map((path) => {
      const media = listing.files.filter((f) => f.name.startsWith(path) && MEDIA_EXT.test(f.name));
      return { path, count: media.length, size: media.reduce((a, f) => a + f.size, 0) };
    }).filter((f) => f.count > 0 && !f.path.startsWith("pipeline/"));
  }

  function renderPipeline() {
    if (!plData) return;
    const { setup, jobs } = plData;
    const running = jobs.some((j) => PL_ACTIVE.includes(j.status));
    const note = !setup.ready ? t(setup.building ? "pl.setupBuilding" : setup.buildFailed ? "pl.setupFailed" : "pl.setupMissing")
      : running ? t("pl.oneJob") : "";
    $("pl-setup").textContent = note;
    $("pl-setup").hidden = !note;

    const sel = $("pl-folder"), keep = sel.value, folders = plFolders();
    const options = folders.map((f) => [f.path,
      `/workspace/${f.path}  (${t(f.count === 1 ? "pl.mediaOne" : "pl.media", { count: num(f.count, 0) })}, ${fmtSize(f.size)})`]);
    if (!folders.length) options.push(["", t("pl.noFolder")]);
    const sig = JSON.stringify(options);
    if (sel.dataset.sig !== sig) {   // rebuilt only when changed, so an open dropdown stays open
      sel.dataset.sig = sig;
      sel.replaceChildren(...options.map(([value, textContent]) => el("option", { value, textContent })));
      if (folders.some((f) => f.path === keep)) sel.value = keep;
    }
    $("pl-folder-info").textContent = folders.length ? t("pl.folderHint") : t("pl.noFolderHint");
    if (!plNameTouched) $("pl-name").value = sel.value ? baseName(sel.value) : "";
    renderResultHint();
    $("pl-start").disabled = !setup.ready || running || !folders.length;

    // not while a "click again" button is armed: the refresh would undo the first click
    if (!$("pl-list").querySelector("[data-armed]")) $("pl-list").replaceChildren(...jobs.map(jobItem));
    $("pl-empty").hidden = jobs.length > 0;
  }

  function renderResultHint() {
    const name = $("pl-name").value.trim();
    $("pl-result-hint").textContent = name ? t("pl.resultHint", { path: `/workspace/pipeline/${name}/` }) : "";
  }

  const tOr = (key, fallback) => { const s = t(key); return s === key ? fallback : s; };   // text or the server's own
  const fmtMinutes = (s) => (s < 90 ? t("pl.lessMinute") : t("pl.minutes", { n: num(Math.round(s / 60), 0) }));

  const PL_OUTPUT = { ply: "PLY", usd: "USD", both: "PLY + USD" };
  const PL_LATE = ["converting", "uploading", "done"];   // the machine's own steps after the pipeline

  function jobItem(j) {
    const active = PL_ACTIVE.includes(j.status);
    const files = j.files || ["scene.ply"];
    const kids = [
      el("div", { className: "pl-job-head" },
        el("strong", { className: "pl-job-name", textContent: j.name }),
        el("span", { className: `pill ${PL_PILL[j.status] || ""}`, textContent: t(`pl.status.${j.status}`) }),
        el("span", { className: "muted pl-when", textContent: j.created ? fmtDate(j.created) : "" })),
      el("p", { className: "muted pl-meta", textContent: t("pl.meta", {
        folder: `/workspace/${j.folder}`, media: t(j.mediaCount === 1 ? "pl.mediaOne" : "pl.media", { count: num(j.mediaCount || 0, 0) }),
        quality: t(j.quality === "quick" ? "pl.qualQuickShort" : "pl.qualStandardShort"),
        output: PL_OUTPUT[j.output] || PL_OUTPUT.ply }) + (j.instanceType ? ` · ${j.instanceType}` : "") }),
    ];
    if (active) {
      // after the pipeline (USD conversion, saving) its last progress line would say "step 4 of 4, 100 %"
      const late = PL_LATE.includes(j.phase);
      const progress = late ? null : j.progress;
      const pct = progress != null ? Math.round(progress * 100) : 0;
      const bar = el("span");
      bar.style.width = `${pct}%`;
      const step = j.stepKey && !late ? t("pl.step", { n: j.stepNumber || "?", name: tOr(`pl.stepName.${j.stepKey}`, j.step || j.stepKey) })
        : tOr(`pl.phase.${j.phase || "starting"}`, j.phase);
      kids.push(
        el("div", { className: `pl-bar${progress == null ? " idle" : ""}`, role: "progressbar",
          ariaValueMin: 0, ariaValueMax: 100, ariaValueNow: pct }, bar),
        el("p", { className: "pl-step" },
          el("span", { textContent: j.status === "cancelling" ? t("pl.cancelling") : step }),
          el("span", { className: "muted", textContent: [progress != null ? `${pct} %` : "",
            j.eta && !late ? t("pl.eta", { time: fmtMinutes(j.eta) }) : ""].filter(Boolean).join(" · ") })),
        el("p", { className: "muted pl-msg", textContent: (late ? j.detail : j.message || j.detail) || "" }));
    }
    if (j.status === "succeeded") {
      const m = j.metrics || {};
      const facts = [j.durationSeconds ? t("pl.took", { time: fmtMinutes(j.durationSeconds) }) : "",
        m.registered_images != null && m.images_for_sfm ? t("pl.registered", { n: num(m.registered_images, 0), of: num(m.images_for_sfm, 0) }) : "",
        m.gaussians ? t("pl.gaussians", { n: num(m.gaussians / 1e6, 1) }) : ""].filter(Boolean);
      kids.push(el("p", { className: "pl-result", innerHTML: t("pl.resultIn", { path: escapeHtml(`/workspace/${j.resultFolder}`) }) }));
      if (files.includes("scene.usd")) {
        kids.push(el("p", { className: "muted pl-meta", innerHTML: t("pl.openInIsaac", { path: escapeHtml(`/workspace/${j.resultFolder}scene.usd`) }) }));
      }
      if (facts.length) kids.push(el("p", { className: "muted pl-meta", textContent: facts.join(" · ") }));
    }
    if (j.error) {
      kids.push(el("div", { className: "pl-error" },
        el("strong", { textContent: j.error.message || t("pl.status.failed") }),
        j.error.hint ? el("p", { textContent: j.error.hint }) : "",
        j.error.code ? el("code", { textContent: j.error.code }) : ""));
    }
    if (j.warnings && j.warnings.length) {
      kids.push(el("ul", { className: "pl-warnings" }, ...j.warnings.map((w) => el("li", { textContent: tOr(`pl.warn.${w.code}`, w.message || w.code) }))));
    }
    const actions = el("div", { className: "pl-actions" });
    if (active && j.status !== "cancelling") {
      actions.append(el("button", { className: "btn small", type: "button", textContent: t("pl.cancel"),
        onclick: (e) => confirmClick(e.currentTarget, () => jobAction("POST", j, "/cancel", "pl.cancelSent"), t("pl.cancelHint"), t("pl.cancelConfirm")) }));
    }
    if (j.status === "succeeded") {
      for (const [file, label] of [["scene.ply", "pl.download"], ["scene.usd", "pl.downloadUsd"]]) {
        if (!files.includes(file)) continue;
        actions.append(el("button", { className: "btn small", type: "button", textContent: t(label),
          onclick: (e) => busy(e.currentTarget, () => jobDownload(j, file)) }));
      }
    }
    if (!active) {
      actions.append(el("button", { className: "btn small ghost danger", type: "button", textContent: t("pl.delete"),
        onclick: (e) => confirmClick(e.currentTarget, () => jobAction("DELETE", j, "", "pl.deleted"), t("pl.deleteHint")) }));
    }
    kids.push(actions);
    const log = el("details", { className: "bootlog", open: plLogs.has(j.id) },
      el("summary", { textContent: t("pl.log") }),
      el("pre", { textContent: plLogs.get(j.id) || t("log.loading") }));
    log.ontoggle = async () => {
      if (!log.open) { plLogs.delete(j.id); return; }
      if (plLogs.has(j.id)) return;
      plLogs.set(j.id, "");
      await loadJobLog(j.id);
      log.querySelector("pre").textContent = plLogs.get(j.id) || t("pl.logEmpty");
    };
    kids.push(log);
    return el("li", { className: `pl-job ${j.status}` }, ...kids);
  }

  const escapeHtml = (s) => s.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

  async function loadJobLog(id) {
    try {
      const { log } = await api("GET", `/pipeline/jobs/${id}/log`);
      plLogs.set(id, log || t("pl.logEmpty"));
    } catch (e) { plLogs.set(id, e.message); }
  }

  async function jobAction(method, j, suffix, doneKey) {
    try {
      await api(method, `/pipeline/jobs/${j.id}${suffix}`);
      if (method === "DELETE") plLogs.delete(j.id);
      toast(t(doneKey));
    } catch (e) { toast(e.message, true); }
    loadPipeline();
  }

  async function jobDownload(j, file) {
    const { url } = await api("GET", `/pipeline/jobs/${j.id}/download-url?file=${encodeURIComponent(file)}`);
    const a = el("a", { href: url, download: file });
    document.body.append(a);
    a.click();
    a.remove();
  }

  $("pl-folder").onchange = () => { if (!plNameTouched) $("pl-name").value = baseName($("pl-folder").value); renderResultHint(); };
  $("pl-name").oninput = () => { plNameTouched = $("pl-name").value.trim() !== ""; renderResultHint(); };
  $("pl-refresh").onclick = (e) => busy(e.currentTarget, loadPipeline);
  $("pl-form").onsubmit = (e) => {
    e.preventDefault();
    const name = $("pl-name").value.trim();
    if (!PL_NAME.test(name)) { toast(t("pl.badName"), true); return; }
    busy($("pl-start"), async () => {
      await api("POST", "/pipeline/jobs", { folder: $("pl-folder").value, name,
        projection: $("pl-projection").value, quality: $("pl-quality").value, output: $("pl-output").value });
      toast(t("pl.started"));
      plNameTouched = false;
      await loadPipeline();
    }).then(renderPipeline);   // busy() enables the button again; a running job disables it
  };

  // ------------------------------------------------------------ Admin
  const INST_PILL = { running: "ok", pending: "busy", stopping: "busy" };

  async function loadAdmin() {
    try {
      const [{ users }, { instances }] = await Promise.all([api("GET", "/admin/users"), api("GET", "/admin/instances")]);
      $("user-list").replaceChildren(...users.map((u) => el("tr", {},
        el("td", { className: "name", textContent: u.email || u.username }),
        el("td", { textContent: t(!u.enabled ? "admin.disabled" : u.status === "FORCE_CHANGE_PASSWORD" ? "admin.invited" : "admin.active") }),
        el("td", { textContent: t(u.admin ? "admin.administrator" : "admin.user") }),
        el("td", {}, el("span", { className: `pill ${INST_PILL[u.instance] || ""}`, textContent: stateText(u.instance) })),
        el("td", { className: "row-actions" },
          el("button", { className: "link", textContent: t(u.admin ? "admin.removeAdmin" : "admin.makeAdmin"),
            onclick: () => adminAction("POST", u, { admin: !u.admin }) }),
          el("button", { className: "link", textContent: t(u.enabled ? "admin.disable" : "admin.enable"),
            onclick: () => adminAction("POST", u, { enabled: !u.enabled }) }),
          el("button", { className: "link danger", textContent: t("admin.delete"), onclick: (e) => confirmClick(e.currentTarget, () => adminAction("DELETE", u),
            t("admin.userHint", { email: u.email || u.username })) })),
      )));
      $("instance-list").replaceChildren(...instances.map((i) => el("tr", {},
        el("td", { className: "name", textContent: i.ownerEmail || i.owner }),
        el("td", {}, el("span", { className: `pill ${INST_PILL[i.state] || ""}`,
          textContent: stateText(i.state) + (i.phase && i.phase !== "ready" ? ` (${i.phase})` : "") })),
        el("td", { textContent: i.role === "pipeline" ? `${i.instanceType} · ${t("nav.pipeline")}` : i.instanceType }),
        el("td", { className: "num", textContent: i.runningHours != null ? i.runningHours.toLocaleString(i18n.locale()) : "–" }),
        el("td", {}, el("code", { textContent: i.publicIp || "–" })),
        el("td", { className: "row-actions" },
          i.state === "running" && i.role !== "pipeline" ? el("button", { className: "link", textContent: t("admin.stop"), onclick: () => instAction(i.instanceId, "stop") }) : "",
          el("button", { className: "link danger", textContent: t("admin.delete"), onclick: (e) => confirmClick(e.currentTarget, () => instAction(i.instanceId, "terminate"),
            t("admin.machineHint")) })),
      )));
      $("inst-empty").hidden = instances.length > 0;
    } catch (e) { toast(e.message, true); }
  }

  async function adminAction(method, u, body) {
    try {
      await api(method, `/admin/users/${encodeURIComponent(u.username)}`, body);
      toast(t("admin.saved"));
      loadAdmin();
    } catch (e) { toast(e.message, true); }
  }
  async function instAction(id, action) {
    try { await api("POST", `/admin/instances/${id}/${action}`); toast(t("admin.done")); loadAdmin(); }
    catch (e) { toast(e.message, true); }
  }

  $("form-user").onsubmit = async (e) => {
    e.preventDefault();
    const btn = e.submitter;
    busy(btn, async () => {
      await api("POST", "/admin/users", { email: $("new-email").value, admin: $("new-admin").checked });
      toast(t("admin.inviteSent"));
      e.target.reset();
      loadAdmin();
    });
  };

  // ------------------------------------------------------------ Navigation
  document.querySelectorAll(".tab").forEach((tab) => (tab.onclick = () => {
    document.querySelectorAll(".tab").forEach((x) => x.setAttribute("aria-selected", x === tab));
    const v = tab.dataset.view;
    $("view-workspace").hidden = v !== "workspace";
    $("view-pipeline").hidden = v !== "pipeline";
    $("view-admin").hidden = v !== "admin";
    if (v === "admin") loadAdmin();
    if (v === "pipeline") loadPipeline();
    else clearTimeout(plTimer);
  }));

  // ------------------------------------------------------------ Theme
  // Light is the default; a dark choice is remembered in the browser and applied by the script in <head>
  // before the first paint. The operating system's light/dark setting is ignored.
  const THEME_KEY = "theme";
  function setTheme(theme, save = true) {
    if (theme === "dark") document.documentElement.dataset.theme = "dark";
    else delete document.documentElement.dataset.theme;
    document.querySelectorAll("[data-theme-set]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.themeSet === theme));
    if (save) { try { localStorage.setItem(THEME_KEY, theme); } catch { /* not remembered, still switched */ } }
  }
  document.querySelectorAll("[data-theme-set]").forEach((b) => (b.onclick = () => setTheme(b.dataset.themeSet)));
  setTheme(document.documentElement.dataset.theme === "dark" ? "dark" : "light", false);   // sync the buttons

  // ------------------------------------------------------------ Language
  // Re-render everything in the new language without a reload.
  function applyLanguage() {
    document.querySelectorAll("[data-armed]").forEach(disarm);   // cancel pending "click again" confirmations
    i18n.applyStatic({ max: maxHours });
    if (!$("rs-sent").closest("form").hidden) renderCodeSent();
    authMsg("");
    if (lastInstance) renderInstance(lastInstance);
    if (listing) renderFiles();
    if ($("m-log").open) loadLog();
    if (!$("view-admin").hidden) loadAdmin();
    if (plData) renderPipeline();
  }
  i18n.onChange = applyLanguage;
  i18n.applyStatic({ max: maxHours });
  $("log-text").textContent = t("log.loading");

  // ------------------------------------------------------------ Start
  $("btn-logout").onclick = logout;

  async function enterApp(session) {
    document.querySelectorAll("form.auth input").forEach((i) => (i.value = ""));
    $("login-view").hidden = true;
    $("app-view").hidden = false;
    $("user-email").textContent = session.getIdToken().payload.email || "";
    try {
      const me = await api("GET", "/me");
      $("tab-admin").hidden = !me.admin;
    } catch (e) { toast(e.message, true); }
    loadInstance();
    loadFiles();
  }

  (async function init() {
    let session;
    try {
      session = await currentSession();
    } catch {
      $("login-view").hidden = false;
      showStep("signin");
      return;
    }
    enterApp(session);
  })();
})();
