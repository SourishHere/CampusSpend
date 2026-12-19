/* Secret Santa, Sorted — Upgraded Interactive Client */
(() => {
  const $ = (sel) => document.querySelector(sel);
  const esc = (val) =>
    String(val ?? "").replace(/[&<>"']/g, (c) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[c]));

  const state = {
    eventId: null,
    hostToken: null,
    inviteUrl: null,
    hostTab: "overview",
    chatTab: "to_recipient",
    selectedTags: new Set(),
    lastEvent: null,
    lastMe: null,
    concierge: null,
    proofStatus: null,
  };

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = new Error(data.error || "Something went wrong.");
      err.data = data;
      err.status = res.status;
      throw err;
    }
    return data;
  }

  let toastTimer;
  function toast(text) {
    const el = $("#toast");
    el.textContent = text;
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 3600);
  }

  function setMsg(sel, text, isError = false) {
    const el = $(sel);
    if (!el) return;
    el.textContent = text;
    el.className = "form-message" + (isError ? " error" : "");
  }

  function fmtMoney(amount, currency = "₹") {
    const n = Number(amount || 0);
    return `${currency}${n.toLocaleString(currency === "₹" ? "en-IN" : "en-US")}`;
  }

  function fmtTime(iso) {
    if (!iso) return "";
    try {
      return new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
    } catch {
      return iso;
    }
  }

  function daysUntil(dateStr) {
    if (!dateStr) return null;
    const target = new Date(dateStr + "T23:59:59");
    const diff = Math.ceil((target.getTime() - Date.now()) / 86400000);
    if (Number.isNaN(diff)) return null;
    if (diff < 0) return "Passed";
    if (diff === 0) return "Today!";
    return `${diff}d left`;
  }

  function launchConfetti() {
    const canvas = $("#confettiCanvas");
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const w = (canvas.width = window.innerWidth);
    const h = (canvas.height = window.innerHeight);
    const colors = ["#d7b46a", "#f0dba9", "#2c6d4c", "#c25d49", "#ffffff"];
    const pieces = Array.from({ length: 90 }, () => ({
      x: w / 2 + (Math.random() - 0.5) * 140,
      y: h / 2 - 40,
      vx: (Math.random() - 0.5) * 11,
      vy: -Math.random() * 11 - 4,
      size: Math.random() * 7 + 4,
      rot: Math.random() * Math.PI,
      vr: (Math.random() - 0.5) * 0.25,
      color: colors[Math.floor(Math.random() * colors.length)],
      life: 1,
    }));

    function frame() {
      ctx.clearRect(0, 0, w, h);
      let alive = false;
      for (const p of pieces) {
        if (p.life <= 0) continue;
        alive = true;
        p.x += p.vx;
        p.y += p.vy;
        p.vy += 0.3;
        p.rot += p.vr;
        p.life -= 0.014;
        ctx.save();
        ctx.globalAlpha = Math.max(0, p.life);
        ctx.translate(p.x, p.y);
        ctx.rotate(p.rot);
        ctx.fillStyle = p.color;
        ctx.fillRect(-p.size / 2, -p.size / 2, p.size, p.size * 0.65);
        ctx.restore();
      }
      if (alive) requestAnimationFrame(frame);
      else ctx.clearRect(0, 0, w, h);
    }
    requestAnimationFrame(frame);
  }

  async function sha256Hex(text) {
    const data = new TextEncoder().encode(text);
    const digest = await crypto.subtle.digest("SHA-256", data);
    return Array.from(new Uint8Array(digest))
      .map((b) => b.toString(16).padStart(2, "0"))
      .join("");
  }

  function showPanel() {
    $("#eventPanel").classList.remove("hidden");
  }

  function setEventUrl(id) {
    state.eventId = id;
    history.replaceState({}, "", `/join/${id}`);
  }

  async function loadEvent(opts = {}) {
    if (!state.eventId) return;
    try {
      const ev = await api(`/api/events/${encodeURIComponent(state.eventId)}`);
      state.lastEvent = ev;
      state.inviteUrl = ev.invite_url || `${location.origin}/join/${ev.id}`;
      $("#joinCodeInput").value = ev.id;

      // If signed in as participant (and not forcing host view), show private participant space.
      if (!ev.host && !opts.preferPublic) {
        try {
          const me = await api(`/api/events/${encodeURIComponent(ev.id)}/me`);
          state.lastMe = me;
          renderMe(me);
          return;
        } catch {
          // Not signed in as participant — render guest join panel.
        }
      }

      showPanel();
      $("#eventKicker").textContent = ev.host ? "ORGANISER DASHBOARD" : "JOIN EXCHANGE";
      $("#eventName").textContent = ev.name;
      const metaBits = [
        `Code ${ev.id}`,
        `Budget ${fmtMoney(ev.budget, ev.currency)}`,
        `${ev.active_count} active`,
        ev.drawn ? `Draw v${ev.draw_version}` : "Registration open",
      ];
      if (ev.city) metaBits.push(ev.city);
      if (ev.shipping_deadline) metaBits.push(`Ship by ${ev.shipping_deadline}`);
      $("#eventMeta").textContent = metaBits.join(" · ");

      if (ev.host) {
        renderHostView(ev);
      } else {
        renderGuestView(ev);
      }
      if (opts.scroll) {
        $("#eventPanel").scrollIntoView({ behavior: "smooth", block: "start" });
      }
    } catch (err) {
      toast(err.message);
    }
  }

  // ---------------------------------------------------------------------------
  // Host (Organiser) View
  // ---------------------------------------------------------------------------

  function renderFeasibilityCard(feas) {
    if (!feas) return "";
    const statusLabel = {
      healthy: "Healthy",
      balanced: "Balanced",
      tight: "Tight graph",
      impossible: "Impossible",
      need_people: "Waiting for people",
    }[feas.status] || feas.status;

    const hints = (feas.relaxation_hints || []).map((h) => `<li>${esc(h)}</li>`).join("");
    const bots = (feas.bottlenecks || [])
      .map((b) => `<span class="chip">${esc(b.name)}: ${b.can_gift_count} out / ${b.can_receive_from_count} in</span>`)
      .join(" ");

    return `
      <div class="feas-card ${esc(feas.status)}">
        <div class="feas-head">
          <strong>${esc(feas.summary)}</strong>
          <span class="feas-badge">${esc(statusLabel)}</span>
        </div>
        ${bots ? `<div style="margin-top:8px;display:flex;gap:6px;flex-wrap:wrap">${bots}</div>` : ""}
        ${hints ? `<ul class="feas-list">${hints}</ul>` : ""}
      </div>
    `;
  }

  function renderHostView(ev) {
    const active = ev.participants.filter((p) => p.active);
    const total = Math.max(active.length, 1);
    const prog = ev.gift_progress || { not_started: 0, bought: 0, shipped: 0, delivered: 0 };
    const shipLeft = daysUntil(ev.shipping_deadline);
    const exLeft = daysUntil(ev.exchange_date);
    const readyCount = ev.wishlist_ready_count || 0;

    const keyBanner = state.hostToken
      ? `<div class="secret-box">
          <strong>Save your organiser access key (shown once)</strong>
          <code>${esc(state.hostToken)}</code>
          <small>Required to regain organiser control from another browser. Do not share this key.</small>
          <div><button type="button" class="small-button" id="copyHostKeyBtn">Copy organiser key</button></div>
        </div>`
      : "";

    const stats = `
      <div class="stats-grid">
        <div class="stat-card">
          <small>Exchange Code</small>
          <strong style="letter-spacing:2px">${esc(ev.id)}</strong>
          <span>${ev.cities && ev.cities.length ? esc(ev.cities.slice(0, 2).join(", ")) : "Multi-city ready"}</span>
        </div>
        <div class="stat-card">
          <small>Wishlists Ready</small>
          <strong>${readyCount} / ${active.length}</strong>
          <span>${active.length ? Math.round((readyCount / total) * 100) : 0}% filled in</span>
        </div>
        <div class="stat-card">
          <small>Gifts Completed</small>
          <strong>${ev.drawn ? prog.shipped + prog.delivered : 0} / ${ev.drawn ? active.length : 0}</strong>
          <span>${ev.drawn ? `${prog.bought} bought · ${prog.shipped} shipped · ${prog.delivered} delivered` : "Unlocks after draw"}</span>
        </div>
        <div class="stat-card">
          <small>${shipLeft !== null ? "Ship-By Countdown" : "Draw Status"}</small>
          <strong>${shipLeft !== null ? esc(shipLeft) : ev.drawn ? `v${ev.draw_version}` : "Open"}</strong>
          <span>${exLeft !== null ? `Exchange: ${esc(exLeft)}` : ev.drawn ? "Zero-leak locked" : `${(ev.exclusions || []).length} exclusion rule(s)`}</span>
        </div>
      </div>
    `;

    const tabs = `
      <div class="tabs">
        <button type="button" class="tab-btn ${state.hostTab === "overview" ? "active" : ""}" data-host-tab="overview">Overview &amp; People</button>
        <button type="button" class="tab-btn ${state.hostTab === "rules" ? "active" : ""}" data-host-tab="rules">Rules &amp; Solver (${(ev.exclusions || []).length})</button>
        <button type="button" class="tab-btn ${state.hostTab === "proof" ? "active" : ""}" data-host-tab="proof">Proof, Logs &amp; Finale</button>
      </div>
    `;

    let body = "";
    if (state.hostTab === "overview") {
      const progressBar = ev.drawn
        ? `<div class="sub-card">
            <h4>Anonymous Gift Progress</h4>
            <p class="hint">Counts only — never shows who is gifting whom.</p>
            <div class="progress-track">
              <div class="seg-delivered" style="width:${(prog.delivered / total) * 100}%"></div>
              <div class="seg-shipped" style="width:${(prog.shipped / total) * 100}%"></div>
              <div class="seg-bought" style="width:${(prog.bought / total) * 100}%"></div>
            </div>
            <div style="display:flex;gap:14px;flex-wrap:wrap;font-size:11px;margin-top:8px;color:var(--muted)">
              <span>● ${prog.delivered} delivered</span>
              <span>● ${prog.shipped} shipped</span>
              <span>● ${prog.bought} bought</span>
              <span>● ${prog.not_started} not started</span>
            </div>
          </div>`
        : "";

      const peopleRows = ev.participants.length
        ? ev.participants.map((p) => `
            <div class="person ${p.active ? "" : "removed"}">
              <span class="avatar">${esc(p.name.charAt(0).toUpperCase())}</span>
              <strong>${esc(p.name)}</strong>
              ${p.city ? `<span class="chip">${esc(p.city)}</span>` : ""}
              ${p.active && p.wishlist_ready ? `<span class="chip green">Wishlist ready</span>` : ""}
              ${p.active && ev.drawn && p.unwrap_seen ? `<span class="chip gold">Unwrapped</span>` : ""}
              <div class="person-actions">
                ${p.active
                  ? `<button type="button" class="link-danger" data-remove-id="${esc(p.id)}" data-remove-name="${esc(p.name)}">${ev.drawn ? "Dropout repair" : "Remove"}</button>`
                  : `<span class="chip">Removed</span>`}
              </div>
            </div>
          `).join("")
        : `<p class="hint">Nobody has joined yet. Share the invite link or open the QR code above!</p>`;

      const drawAction = ev.drawn
        ? `<div class="sub-card">
            <h4>Zero-Leak Late Joiner</h4>
            <p class="hint">Forgot a friend? Splice them into the existing draw — only 1 existing giver changes when rules allow.</p>
            <form id="lateJoinForm" class="inline-form-3">
              <label>Friend's name<input name="name" placeholder="Name" required></label>
              <label>Temp passphrase<input name="pin" type="password" minlength="6" placeholder="6+ chars" required></label>
              <label>City <span class="opt">(opt)</span><input name="city" placeholder="e.g. Pune"></label>
              <button class="button green" type="submit">Splice in</button>
            </form>
            <div class="form-message" id="lateJoinMessage"></div>
          </div>`
        : `${renderFeasibilityCard(ev.feasibility)}
           <div class="sub-card" style="display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap">
             <div>
               <h4>Ready to lock the draw?</h4>
               <p class="hint" style="margin:0">Uses MRV backtracking with SHA-256 edge commitments. Pairings stay hidden from everyone — including you.</p>
             </div>
             <button class="button gold" id="drawBtn" type="button" ${ev.feasibility && !ev.feasibility.feasible ? "disabled" : ""}>Draw Secret Santa ✨</button>
           </div>`;

      body = `${drawAction}${progressBar}<div class="sub-card"><h4>Participants (${active.length} active)</h4>${peopleRows}</div>`;
    } else if (state.hostTab === "rules") {
      const ruleRows = (ev.exclusions || []).length
        ? ev.exclusions.map((r) => `
            <div class="rule-row">
              <strong>${esc(r.giver_name)}</strong>
              <span style="color:var(--red);font-weight:700">${r.bidirectional ? "↔" : "→"}</span>
              <strong>${esc(r.receiver_name)}</strong>
              <span class="rule-reason">${esc(r.reason || (r.bidirectional ? "Off-limits both ways" : "One-way exclusion"))}</span>
              ${ev.drawn ? "" : `<button type="button" class="link-danger" data-del-rule="${esc(r.id)}">Remove</button>`}
            </div>
          `).join("")
        : `<p class="hint">No exclusion rules yet. Add couples, roommates, or previous-year pairs below.</p>`;

      const opts = active.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("");
      const addRuleForm = ev.drawn
        ? `<p class="hint">Rules are locked after the draw, and are automatically enforced during Dropout Repair &amp; Late Join.</p>`
        : `<form id="exclusionForm">
            <div class="inline-form-3">
              <label>Person A<select name="giver_id" required>${opts}</select></label>
              <label>Cannot gift Person B<select name="receiver_id" required>${opts}</select></label>
              <label>Reason <span class="opt">(opt)</span><input name="reason" maxlength="40" placeholder="e.g. Roommates"></label>
              <button class="button green" type="submit">Add rule</button>
            </div>
            <label class="checkbox-row">
              <input name="bidirectional" type="checkbox" checked>
              <span>Apply both ways (A ↔ B)</span>
            </label>
            <div class="form-message" id="exclusionMessage"></div>
          </form>`;

      const mutualToggle = `
        <label class="checkbox-row" style="margin-bottom:14px">
          <input id="noMutualToggle" type="checkbox" ${ev.no_mutual_swaps ? "checked" : ""} ${ev.drawn ? "disabled" : ""}>
          <span>Prevent mutual 2-person swaps (every cycle has length ≥ 3)</span>
        </label>
      `;

      body = `
        ${renderFeasibilityCard(ev.feasibility)}
        <div class="sub-card">
          <h4>Off-Limits Pairing Rules</h4>
          ${mutualToggle}
          ${ruleRows}
          ${active.length >= 2 ? addRuleForm : `<p class="hint">Add at least 2 participants to configure off-limits rules.</p>`}
        </div>
      `;
    } else {
      const audits = (ev.audit_logs || []).length
        ? ev.audit_logs.map((a) => `
            <div class="audit-item">
              <div><strong>${esc(a.summary)}</strong><div style="font-size:10px;color:var(--muted)">${esc(a.action)}</div></div>
              <time>${esc(fmtTime(a.created))}</time>
            </div>
          `).join("")
        : `<p class="hint">No events logged yet.</p>`;

      const notifs = (ev.notifications || []).length
        ? ev.notifications.map((n) => `
            <div class="audit-item">
              <div>
                <strong>${esc(n.subject)}</strong>
                <div style="font-size:11px;color:var(--muted)">${esc(n.body_preview)}</div>
                <span class="chip ${n.channel === "ses" ? "green" : ""}" style="margin-top:4px;display:inline-block">${n.channel === "ses" ? "Sent via Amazon SES" : "Local Preview Outbox"}</span>
              </div>
              <time>${esc(fmtTime(n.created))}</time>
            </div>
          `).join("")
        : `<p class="hint">Notifications appear here after the draw, dropout repairs, or shipping updates.</p>`;

      const finaleBlock = ev.drawn
        ? `<div class="sub-card">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap">
              <div>
                <h4>Grand Reveal Party</h4>
                <p class="hint" style="margin:0">When everyone has opened their gift, reveal who was whose Santa and score everyone's guesses!</p>
              </div>
              <button class="button ${ev.reveal_party ? "outline" : "gold"}" id="toggleRevealBtn" type="button">
                ${ev.reveal_party ? "Hide reveal chain" : "Open Grand Reveal Party 🎉"}
              </button>
            </div>
            ${ev.reveal_chain ? `<div class="chain-grid">${ev.reveal_chain.map((c) => `<div class="chain-row"><strong>${esc(c.giver_name)}</strong><span class="arrow">→</span><strong>${esc(c.receiver_name)}</strong></div>`).join("")}</div>` : ""}
          </div>`
        : "";

      body = `
        <div class="sub-card">
          <h4>Cryptographic Draw Commitment (SHA-256)</h4>
          <p class="hint">Every edge is salted and hashed. During dropout repair or late join, untouched edges keep their exact commitment hash.</p>
          <div class="hash-box">${esc(ev.draw_commitment || "No draw committed yet.")}</div>
          <div style="display:flex;gap:10px;margin-top:12px;flex-wrap:wrap">
            <a class="small-button" href="/api/events/${encodeURIComponent(ev.id)}/export-summary" style="text-decoration:none">Export spoiler-free CSV</a>
          </div>
        </div>
        ${finaleBlock}
        <div class="sub-card"><h4>Zero-Leak Audit Timeline</h4>${audits}</div>
        <div class="sub-card"><h4>Notification Outbox (SES / Preview)</h4>${notifs}</div>
      `;
    }

    $("#eventContent").innerHTML = `
      ${keyBanner}
      ${stats}
      ${tabs}
      ${body}
      <div style="display:flex;gap:10px;margin-top:14px;flex-wrap:wrap">
        <button class="quiet-button" id="hostLogoutBtn" type="button">Sign out organiser</button>
      </div>
    `;

    // Bind host actions
    const copyKeyBtn = $("#copyHostKeyBtn");
    if (copyKeyBtn) {
      copyKeyBtn.onclick = () =>
        navigator.clipboard.writeText(state.hostToken).then(
          () => toast("Organiser key copied."),
          () => toast("Select and copy the key manually.")
        );
    }

    $("#eventContent").querySelectorAll("[data-host-tab]").forEach((btn) => {
      btn.onclick = () => {
        state.hostTab = btn.dataset.hostTab;
        renderHostView(state.lastEvent);
      };
    });

    const drawBtn = $("#drawBtn");
    if (drawBtn) {
      drawBtn.onclick = async () => {
        if (!confirm("Lock in the Secret Santa draw now? Pairings stay secret from everyone including you.")) return;
        try {
          const res = await api(`/api/events/${encodeURIComponent(ev.id)}/draw`, { method: "POST", body: "{}" });
          toast(res.message);
          launchConfetti();
          await loadEvent();
        } catch (err) {
          toast(err.message);
        }
      };
    }

    $("#eventContent").querySelectorAll("[data-remove-id]").forEach((btn) => {
      btn.onclick = async () => {
        const name = btn.dataset.removeName;
        const msg = ev.drawn
          ? `Run zero-leak dropout repair for ${name}? Only affected giver(s) will be silently updated — nobody else changes or is revealed.`
          : `Remove ${name} before the draw?`;
        if (!confirm(msg)) return;
        try {
          const res = await api(`/api/events/${encodeURIComponent(ev.id)}/participants/${encodeURIComponent(btn.dataset.removeId)}/remove`, {
            method: "POST",
          });
          toast(res.message || `${name} removed.`);
          if (res.mode === "post_draw_repair") {
            state.hostTab = "proof";
          }
          await loadEvent();
        } catch (err) {
          toast(err.message);
        }
      };
    });

    const lateJoinForm = $("#lateJoinForm");
    if (lateJoinForm) {
      lateJoinForm.onsubmit = async (e) => {
        e.preventDefault();
        const data = Object.fromEntries(new FormData(lateJoinForm));
        try {
          const res = await api(`/api/events/${encodeURIComponent(ev.id)}/late-join`, {
            method: "POST",
            body: JSON.stringify(data),
          });
          toast(res.message);
          state.hostTab = "proof";
          await loadEvent();
        } catch (err) {
          setMsg("#lateJoinMessage", err.message, true);
        }
      };
    }

    const exclForm = $("#exclusionForm");
    if (exclForm) {
      exclForm.onsubmit = async (e) => {
        e.preventDefault();
        const fd = new FormData(exclForm);
        const data = {
          giver_id: fd.get("giver_id"),
          receiver_id: fd.get("receiver_id"),
          reason: fd.get("reason"),
          bidirectional: fd.get("bidirectional") === "on",
        };
        try {
          await api(`/api/events/${encodeURIComponent(ev.id)}/exclusions`, {
            method: "POST",
            body: JSON.stringify(data),
          });
          toast("Exclusion rule saved & solver checked.");
          await loadEvent();
        } catch (err) {
          setMsg("#exclusionMessage", err.message, true);
        }
      };
    }

    $("#eventContent").querySelectorAll("[data-del-rule]").forEach((btn) => {
      btn.onclick = async () => {
        try {
          await api(`/api/events/${encodeURIComponent(ev.id)}/exclusions/${encodeURIComponent(btn.dataset.delRule)}`, {
            method: "DELETE",
          });
          toast("Rule removed.");
          await loadEvent();
        } catch (err) {
          toast(err.message);
        }
      };
    });

    const mutualToggle = $("#noMutualToggle");
    if (mutualToggle) {
      mutualToggle.onchange = async () => {
        try {
          await api(`/api/events/${encodeURIComponent(ev.id)}`, {
            method: "PATCH",
            body: JSON.stringify({ no_mutual_swaps: mutualToggle.checked }),
          });
          toast("Mutual-swap setting updated.");
          await loadEvent();
        } catch (err) {
          toast(err.message);
        }
      };
    }

    const revealBtn = $("#toggleRevealBtn");
    if (revealBtn) {
      revealBtn.onclick = async () => {
        try {
          await api(`/api/events/${encodeURIComponent(ev.id)}/reveal-party`, {
            method: "POST",
            body: JSON.stringify({ enabled: !ev.reveal_party }),
          });
          if (!ev.reveal_party) launchConfetti();
          await loadEvent();
        } catch (err) {
          toast(err.message);
        }
      };
    }

    const logoutBtn = $("#hostLogoutBtn");
    if (logoutBtn) {
      logoutBtn.onclick = async () => {
        await api(`/api/logout/${encodeURIComponent(ev.id)}`, {
          method: "POST",
          body: JSON.stringify({ role: "host" }),
        });
        state.hostToken = null;
        await loadEvent();
      };
    }
  }

  // ---------------------------------------------------------------------------
  // Guest (Join / Re-enter) View
  // ---------------------------------------------------------------------------

  function renderGuestView(ev) {
    const activeCount = ev.participants.filter((p) => p.active).length;
    $("#eventContent").innerHTML = `
      <div class="sub-card" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px">
        <div>
          <h4>${activeCount} ${activeCount === 1 ? "person is" : "people are"} in</h4>
          <p class="hint" style="margin:0">Event code <strong>${esc(ev.id)}</strong> · Budget ${fmtMoney(ev.budget, ev.currency)}${ev.shipping_deadline ? ` · Ship by ${esc(ev.shipping_deadline)}` : ""}</p>
        </div>
        <span class="chip ${ev.drawn ? "gold" : "green"}">${ev.drawn ? "Draw complete" : "Registration open"}</span>
      </div>

      ${ev.drawn
        ? `<div class="banner banner-warn">The draw is already complete. Already joined? Sign in using the form below. Need to join late? Ask the organiser to splice you in!</div>`
        : `<form id="participantJoinForm" class="sub-card">
            <h4>Join this exchange</h4>
            <div class="form-row-2">
              <label>Your name<input name="name" maxlength="40" placeholder="e.g. Aarav" required></label>
              <label>Create a passphrase<input name="pin" type="password" minlength="6" placeholder="At least 6 characters" required></label>
            </div>
            <div class="form-row-2">
              <label>Your city <span class="opt">(for shipping)</span><input name="city" maxlength="60" placeholder="e.g. Bengaluru"></label>
              <label>Email <span class="opt">(optional alerts)</span><input name="email" type="email" placeholder="you@example.com"></label>
            </div>
            <button class="button green" type="submit">Join exchange →</button>
            <div class="form-message" id="participantJoinMessage"></div>
          </form>`}

      <div class="join-divider"><span>ORGANISER?</span></div>
      <form id="hostLoginInlineForm" class="inline-form-2">
        <label>Organiser access key
          <input name="token" type="password" autocomplete="off" placeholder="Paste your saved organiser key" required>
        </label>
        <span></span>
        <button class="button outline" type="submit">Unlock organiser view</button>
      </form>
      <div class="form-message" id="hostLoginMessage"></div>
    `;

    const pf = $("#participantJoinForm");
    if (pf) {
      pf.onsubmit = async (e) => {
        e.preventDefault();
        const data = Object.fromEntries(new FormData(pf));
        try {
          await api(`/api/events/${encodeURIComponent(ev.id)}/join`, {
            method: "POST",
            body: JSON.stringify(data),
          });
          toast("You're in! Add your wishlist hints.");
          await loadEvent({ scroll: true });
        } catch (err) {
          setMsg("#participantJoinMessage", err.message, true);
        }
      };
    }

    const hf = $("#hostLoginInlineForm");
    if (hf) {
      hf.onsubmit = async (e) => {
        e.preventDefault();
        const token = new FormData(hf).get("token");
        try {
          await api(`/api/events/${encodeURIComponent(ev.id)}/host-login`, {
            method: "POST",
            body: JSON.stringify({ token }),
          });
          toast("Organiser dashboard unlocked.");
          await loadEvent();
        } catch (err) {
          setMsg("#hostLoginMessage", err.message, true);
        }
      };
    }
  }

  // ---------------------------------------------------------------------------
  // Private Participant View
  // ---------------------------------------------------------------------------

  async function loadChatThread(channel) {
    const box = $("#chatBox");
    if (!box || !state.eventId) return;
    try {
      const data = await api(`/api/events/${encodeURIComponent(state.eventId)}/messages/${channel}`);
      if (!data.messages.length) {
        box.innerHTML = `<div class="chat-empty">${channel === "to_recipient" ? "Ask your recipient anonymously — e.g. shoe size, favourite snack, hostel gate time." : "No notes from your Secret Santa yet!"}</div>`;
        return;
      }
      box.innerHTML = data.messages.map((m) => {
        const mine = m.sender_role === data.my_role;
        const label = mine ? "You" : m.sender_role === "santa" ? "Your Secret Santa 🎅" : "Your Recipient 🎁";
        return `<div class="chat-msg ${mine ? "mine" : "theirs"}"><small>${esc(label)} · ${esc(fmtTime(m.created))}</small>${esc(m.body)}</div>`;
      }).join("");
      box.scrollTop = box.scrollHeight;
    } catch (err) {
      box.innerHTML = `<div class="chat-empty">${esc(err.message)}</div>`;
    }
  }

  function renderMe(me) {
    showPanel();
    state.selectedTags = new Set(me.wishlist_tags || []);
    $("#eventKicker").textContent = "YOUR PRIVATE SPACE";
    $("#eventName").textContent = `Welcome, ${me.name}!`;
    const meta = [me.event_name, `Budget ${fmtMoney(me.budget, me.currency)}`];
    if (me.shipping_deadline) meta.push(`Ship by ${me.shipping_deadline}`);
    $("#eventMeta").textContent = meta.join(" · ");

    const reassignBanner = me.reassigned_notice
      ? `<div class="banner banner-notice">
          <div><strong>Quiet update:</strong> Someone dropped out or joined late, so your assignment was privately updated. Tap the gift below to unwrap your new match!</div>
          <button type="button" class="small-button" id="ackNoticeBtn">Got it</button>
        </div>`
      : "";

    let matchSection = "";
    if (!me.drawn) {
      matchSection = `<div class="sub-card"><h4>Waiting for the draw</h4><p class="hint" style="margin:0">Add your wishlist hints, allergies, and city below so your Santa is ready once the organiser locks the draw.</p></div>`;
    } else if (me.recipient) {
      const r = me.recipient;
      const tagsHtml = (r.wishlist_tags || []).map((t) => `<span class="chip gold">${esc(t)}</span>`).join(" ");
      const revealed = me.unwrap_seen;

      matchSection = `
        <div class="reveal-card">
          <div class="kicker">YOUR SECRET SANTA MISSION</div>
          ${revealed
            ? `
              <h2 style="font:600 18px 'Playfair Display',serif;margin:10px 0 0">You are gifting to…</h2>
              <div class="recipient-name">${esc(r.name)}</div>
              <div class="recipient-meta">
                ${r.city ? `📍 ${esc(r.city)}` : "City not set"}
                ${me.cross_city ? " · ✈️ Cross-city shipping" : ""}
              </div>
              <div class="recipient-detail">
                <b>THEIR WISHLIST &amp; HINTS</b>
                ${tagsHtml ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px">${tagsHtml}</div>` : ""}
                <p>${esc(r.wishlist || "No wishlist added yet — send an anonymous nudge in Elf Q&A below!")}</p>
                ${r.wishlist_link ? `<div style="margin-top:8px">🔗 <a href="${esc(r.wishlist_link)}" target="_blank" rel="noopener noreferrer">${esc(r.wishlist_link)}</a></div>` : ""}
                ${r.shipping_note ? `<div style="margin-top:8px;color:#d8e5da"><strong>Shipping note:</strong> ${esc(r.shipping_note)}</div>` : ""}
              </div>
              ${r.avoid ? `<div class="avoid-alert">⚠️ <strong>Avoid / Allergies:</strong> ${esc(r.avoid)}</div>` : ""}
              <p style="font-size:11px;color:#e5d3a7;margin:16px 0 0">Keep it secret — even from the organiser! 🤫</p>
            `
            : `
              <div class="unwrap-box" id="unwrapBox" role="button" tabindex="0">
                <div class="unwrap-emoji">🎁</div>
                <div style="font:700 22px 'Playfair Display',serif;color:var(--gold-2);margin-top:6px">Tap to unwrap your match</div>
                <p style="font-size:12px;color:#d5e0d6;margin:6px 0 0">Make sure nobody is peeking at your screen!</p>
              </div>
            `}
        </div>
      `;
    }

    const statusOptions = [
      ["not_started", "Not started"],
      ["bought", "Bought 🛍️"],
      ["shipped", "Shipped 📦"],
      ["delivered", "Delivered 🎁"],
    ];
    const trackingSection = me.drawn
      ? `<div class="sub-card">
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
            <h4 style="margin:0">Gift Progress Tracker</h4>
            ${me.incoming_gift_status ? `<span class="chip green">Your secret gift: ${esc(me.incoming_gift_status.replace("_", " "))}</span>` : ""}
          </div>
          <p class="hint" style="margin:6px 0 0">Marking "Shipped" or "Delivered" anonymously lets your recipient know it's on the way.</p>
          <div class="status-stepper">
            ${statusOptions.map(([val, label]) => `<button type="button" class="step-btn ${me.gift_status === val ? "active" : ""}" data-status="${val}">${label}</button>`).join("")}
          </div>
        </div>`
      : "";

    const conciergeIdeas = state.concierge
      ? `<div class="hint" style="margin:8px 0 4px"><strong>${esc(state.concierge.provider_label)}</strong> · ${esc(state.concierge.cross_city_tip)}</div>
         <div class="idea-grid">
           ${state.concierge.suggestions.map((s) => `
             <div class="idea-card">
               <div class="idea-card-head">
                 <strong>${esc(s.title)}</strong>
                 <span class="chip gold">${esc(s.estimated_range)}</span>
               </div>
               <p>${esc(s.reason)}</p>
             </div>
           `).join("")}
         </div>`
      : "";

    const conciergeSection = me.drawn && me.recipient
      ? `<div class="sub-card">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
            <div>
              <h4 style="margin:0">Gift Idea Concierge</h4>
              <p class="hint" style="margin:4px 0 0">Budget-aware ideas that honor their tags, city, and allergy/avoid list.</p>
            </div>
            <button type="button" class="button gold" id="getIdeasBtn">Suggest 5 ideas ✨</button>
          </div>
          <div id="conciergeOut">${conciergeIdeas}</div>
        </div>`
      : "";

    const chatSection = me.drawn
      ? `<div class="sub-card">
          <h4>Anonymous Elf Q&amp;A</h4>
          <p class="hint">Message privately without revealing identities.</p>
          <div class="tabs" style="margin-bottom:12px">
            <button type="button" class="tab-btn ${state.chatTab === "to_recipient" ? "active" : ""}" data-chat-tab="to_recipient">Ask my Recipient (${me.msg_to_recipient_count})</button>
            <button type="button" class="tab-btn ${state.chatTab === "from_santa" ? "active" : ""}" data-chat-tab="from_santa">From my Santa (${me.msg_from_santa_count})</button>
          </div>
          <div class="chat-box" id="chatBox"><div class="chat-empty">Loading messages…</div></div>
          <form id="chatForm" class="inline-form-2" style="grid-template-columns:1fr auto">
            <input name="body" maxlength="500" placeholder="Write an anonymous note…" required>
            <button class="button green" type="submit">Send</button>
          </form>
        </div>`
      : "";

    const tagButtons = (me.available_tags || []).map((t) =>
      `<button type="button" class="tag-chip ${state.selectedTags.has(t) ? "selected" : ""}" data-tag="${esc(t)}">${esc(t)}</button>`
    ).join("");

    const wishlistSection = `
      <div class="sub-card">
        <h4>Your Private Wishlist &amp; Shipping Info</h4>
        <p class="hint">Visible only to your assigned Secret Santa.</p>
        <form id="wishlistForm">
          <div class="tag-cloud" id="tagCloud">${tagButtons}</div>
          <label>Gift hints &amp; favourites
            <textarea name="wishlist" maxlength="1500" placeholder="Books you've wanted to read, favourite snacks, sizes, desk gear, hobbies…">${esc(me.wishlist)}</textarea>
          </label>
          <div class="form-row-2">
            <label>Allergies / avoid <span class="opt">(shown as alert to Santa)</span>
              <input name="avoid" maxlength="300" placeholder="e.g. peanuts, strong perfumes, coffee" value="${esc(me.avoid)}">
            </label>
            <label>Optional wishlist / product link
              <input name="wishlist_link" type="url" placeholder="https://…" value="${esc(me.wishlist_link)}">
            </label>
          </div>
          <div class="form-row-2">
            <label>Your city
              <input name="city" maxlength="60" placeholder="e.g. Delhi" value="${esc(me.city)}">
            </label>
            <label>Email <span class="opt">(optional draw/gift alerts)</span>
              <input name="email" type="email" placeholder="you@example.com" value="${esc(me.email)}">
            </label>
          </div>
          <label>Delivery / hostel note <span class="opt">(don't share sensitive info)</span>
            <input name="shipping_note" maxlength="220" placeholder="e.g. Hostel gate pickup or preferred evening slot" value="${esc(me.shipping_note)}">
          </label>
          <button class="button green" type="submit">Save my wishlist</button>
          <div class="form-message" id="wishlistMessage"></div>
        </form>
      </div>
    `;

    const guessOptions = (me.guess_candidates || [])
      .map((c) => `<option value="${esc(c.id)}" ${me.santa_guess_id === c.id ? "selected" : ""}>${esc(c.name)}</option>`)
      .join("");
    const revealSection = me.drawn
      ? `<div class="sub-card">
          <h4>Guess Your Secret Santa</h4>
          ${me.santa_guess_result
            ? `<div class="feas-card ${me.santa_guess_result.correct ? "healthy" : "tight"}">
                 <strong>${me.santa_guess_result.correct ? "You nailed it! 🎉" : "Nice try!"}</strong>
                 <p style="margin:6px 0 0;font-size:12px">You guessed <b>${esc(me.santa_guess_result.guessed_name)}</b>. Your actual Secret Santa was <b>${esc(me.santa_guess_result.actual_santa_name)}</b>.</p>
               </div>`
            : `<form id="guessForm" class="inline-form-2" style="grid-template-columns:1fr auto">
                 <label>Who do you think gifted you?<select name="santa_id" required><option value="">Pick someone…</option>${guessOptions}</select></label>
                 <button class="button outline" type="submit">Lock guess</button>
               </form>
               <p class="hint" style="margin:8px 0 0">${me.reveal_party ? "Reveal Party is open! Lock your guess to see if you were right." : "Results unlock once the organiser opens Grand Reveal Party."}</p>`}
          ${me.reveal_chain
            ? `<h4 style="margin-top:16px">Full Gift Chain 🎉</h4><div class="chain-grid">${me.reveal_chain.map((c) => `<div class="chain-row"><strong>${esc(c.giver_name)}</strong><span class="arrow">→</span><strong>${esc(c.receiver_name)}</strong></div>`).join("")}</div>`
            : ""}
        </div>`
      : "";

    const proofSection = me.proof
      ? `<div class="sub-card">
          <h4>Verify Draw Fairness (SHA-256)</h4>
          <p class="hint">Check right in your browser that your match matches the locked cryptographic commitment.</p>
          <div style="display:grid;gap:8px">
            <div style="font-size:11px;font-weight:700">Draw Commitment Root (v${me.proof.draw_version})</div>
            <div class="hash-box">${esc(me.proof.draw_commitment)}</div>
            <button type="button" class="small-button" id="verifyProofBtn" style="justify-self:start">Verify my edge locally</button>
            <div class="form-message" id="proofMessage">${esc(state.proofStatus || "")}</div>
          </div>
        </div>`
      : "";

    $("#eventContent").innerHTML = `
      ${reassignBanner}
      ${matchSection}
      ${trackingSection}
      ${conciergeSection}
      ${chatSection}
      ${wishlistSection}
      ${revealSection}
      ${proofSection}
      <button class="quiet-button" id="participantLogoutBtn" type="button">Sign out</button>
    `;

    // Bind participant interactions
    const unwrapBox = $("#unwrapBox");
    if (unwrapBox) {
      const doUnwrap = async () => {
        try {
          await api(`/api/events/${encodeURIComponent(me.event_id)}/unwrap`, { method: "POST" });
          launchConfetti();
          await loadEvent();
        } catch (err) {
          toast(err.message);
        }
      };
      unwrapBox.onclick = doUnwrap;
      unwrapBox.onkeydown = (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          doUnwrap();
        }
      };
    }

    const ackBtn = $("#ackNoticeBtn");
    if (ackBtn) {
      ackBtn.onclick = async () => {
        await api(`/api/events/${encodeURIComponent(me.event_id)}/unwrap`, { method: "POST" });
        await loadEvent();
      };
    }

    $("#eventContent").querySelectorAll("[data-status]").forEach((btn) => {
      btn.onclick = async () => {
        try {
          await api(`/api/events/${encodeURIComponent(me.event_id)}/gift-status`, {
            method: "PUT",
            body: JSON.stringify({ status: btn.dataset.status }),
          });
          toast(`Gift marked as ${btn.dataset.status.replace("_", " ")}.`);
          await loadEvent();
        } catch (err) {
          toast(err.message);
        }
      };
    });

    const ideasBtn = $("#getIdeasBtn");
    if (ideasBtn) {
      ideasBtn.onclick = async () => {
        ideasBtn.disabled = true;
        ideasBtn.textContent = "Thinking…";
        try {
          state.concierge = await api(`/api/events/${encodeURIComponent(me.event_id)}/concierge`);
          renderMe(me);
        } catch (err) {
          toast(err.message);
          ideasBtn.disabled = false;
          ideasBtn.textContent = "Suggest 5 ideas ✨";
        }
      };
    }

    $("#eventContent").querySelectorAll("[data-chat-tab]").forEach((btn) => {
      btn.onclick = () => {
        state.chatTab = btn.dataset.chatTab;
        $("#eventContent").querySelectorAll("[data-chat-tab]").forEach((b) =>
          b.classList.toggle("active", b.dataset.chatTab === state.chatTab)
        );
        loadChatThread(state.chatTab);
      };
    });
    if (me.drawn) loadChatThread(state.chatTab);

    const chatForm = $("#chatForm");
    if (chatForm) {
      chatForm.onsubmit = async (e) => {
        e.preventDefault();
        const input = chatForm.querySelector("input[name='body']");
        try {
          await api(`/api/events/${encodeURIComponent(me.event_id)}/messages/${state.chatTab}`, {
            method: "POST",
            body: JSON.stringify({ body: input.value }),
          });
          input.value = "";
          await loadChatThread(state.chatTab);
        } catch (err) {
          toast(err.message);
        }
      };
    }

    $("#eventContent").querySelectorAll("[data-tag]").forEach((btn) => {
      btn.onclick = () => {
        const tag = btn.dataset.tag;
        if (state.selectedTags.has(tag)) state.selectedTags.delete(tag);
        else if (state.selectedTags.size < 6) state.selectedTags.add(tag);
        btn.classList.toggle("selected", state.selectedTags.has(tag));
      };
    });

    const wf = $("#wishlistForm");
    if (wf) {
      wf.onsubmit = async (e) => {
        e.preventDefault();
        const fd = new FormData(wf);
        const payload = {
          wishlist: fd.get("wishlist"),
          avoid: fd.get("avoid"),
          wishlist_link: fd.get("wishlist_link"),
          city: fd.get("city"),
          email: fd.get("email"),
          shipping_note: fd.get("shipping_note"),
          wishlist_tags: Array.from(state.selectedTags),
        };
        try {
          await api(`/api/events/${encodeURIComponent(me.event_id)}/wishlist`, {
            method: "PUT",
            body: JSON.stringify(payload),
          });
          setMsg("#wishlistMessage", "Saved privately — only your Santa can see this.");
          toast("Wishlist saved!");
        } catch (err) {
          setMsg("#wishlistMessage", err.message, true);
        }
      };
    }

    const gf = $("#guessForm");
    if (gf) {
      gf.onsubmit = async (e) => {
        e.preventDefault();
        const santaId = new FormData(gf).get("santa_id");
        try {
          await api(`/api/events/${encodeURIComponent(me.event_id)}/guess-santa`, {
            method: "POST",
            body: JSON.stringify({ santa_id: santaId }),
          });
          toast("Guess locked in!");
          await loadEvent();
        } catch (err) {
          toast(err.message);
        }
      };
    }

    const verifyBtn = $("#verifyProofBtn");
    if (verifyBtn && me.proof) {
      verifyBtn.onclick = async () => {
        const p = me.proof;
        const computed = await sha256Hex(`${p.event_id}:${p.giver_id}:${p.receiver_id}:${p.salt}`);
        const ok = computed === p.edge_commitment;
        state.proofStatus = ok
          ? `Verified! SHA-256 edge hash matches (${computed.slice(0, 16)}…).`
          : "Mismatch detected — contact the organiser.";
        setMsg("#proofMessage", state.proofStatus, !ok);
      };
    }

    const logoutBtn = $("#participantLogoutBtn");
    if (logoutBtn) {
      logoutBtn.onclick = async () => {
        await api(`/api/logout/${encodeURIComponent(me.event_id)}`, {
          method: "POST",
          body: JSON.stringify({ role: "participant" }),
        });
        state.concierge = null;
        state.proofStatus = null;
        await loadEvent();
      };
    }
  }

  // ---------------------------------------------------------------------------
  // Global forms & modals
  // ---------------------------------------------------------------------------

  $("#createForm").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.currentTarget);
    const payload = {
      name: fd.get("name"),
      host: fd.get("host"),
      budget: Number(fd.get("budget")),
      currency: fd.get("currency"),
      city: fd.get("city"),
      shipping_deadline: fd.get("shipping_deadline"),
      exchange_date: fd.get("exchange_date"),
      host_email: fd.get("host_email"),
      no_mutual_swaps: fd.get("no_mutual_swaps") === "on",
    };
    try {
      const res = await api("/api/events", { method: "POST", body: JSON.stringify(payload) });
      state.hostToken = res.host_token;
      state.hostTab = "overview";
      setEventUrl(res.id);
      setMsg("#createMessage", `Created! Code ${res.id} — save the organiser key shown above.`);
      toast("Exchange created! Share the code or QR.");
      await loadEvent({ scroll: true });
    } catch (err) {
      setMsg("#createMessage", err.message, true);
    }
  };

  $("#joinForm").onsubmit = async (e) => {
    e.preventDefault();
    const code = String(new FormData(e.currentTarget).get("code") || "").trim().toUpperCase();
    try {
      const ev = await api(`/api/events/${encodeURIComponent(code)}`);
      setEventUrl(ev.id);
      setMsg("#joinMessage", `Opened ${ev.name}. Sign in or join above.`);
      await loadEvent({ scroll: true });
    } catch (err) {
      setMsg("#joinMessage", err.message, true);
    }
  };

  $("#loginForm").onsubmit = async (e) => {
    e.preventDefault();
    const code = state.eventId || $("#joinCodeInput").value.trim().toUpperCase();
    if (!code) {
      setMsg("#loginMessage", "Enter your exchange code above first.", true);
      return;
    }
    const fd = new FormData(e.currentTarget);
    try {
      await api(`/api/events/${encodeURIComponent(code)}/participant-login`, {
        method: "POST",
        body: JSON.stringify({ name: fd.get("name"), pin: fd.get("pin") }),
      });
      setEventUrl(code);
      setMsg("#loginMessage", "Signed in!");
      await loadEvent({ scroll: true });
    } catch (err) {
      setMsg("#loginMessage", err.message, true);
    }
  };

  $("#copyInvite").onclick = () => {
    if (!state.inviteUrl) return;
    navigator.clipboard.writeText(state.inviteUrl).then(
      () => toast("Invite link copied!"),
      () => toast(state.inviteUrl)
    );
  };
  $("#copyInviteModalBtn").onclick = $("#copyInvite").onclick;

  $("#refreshEventBtn").onclick = () => loadEvent();

  $("#showQrBtn").onclick = async () => {
    if (!state.eventId) return;
    $("#qrFrame").innerHTML = `<div style="padding:80px 0;font-size:12px;color:var(--muted)">Generating…</div>`;
    $("#qrCodeLabel").textContent = state.eventId;
    $("#qrModal").classList.remove("hidden");
    try {
      const res = await fetch(`/api/events/${encodeURIComponent(state.eventId)}/qr`);
      if (!res.ok) throw new Error("Could not generate QR.");
      $("#qrFrame").innerHTML = await res.text();
    } catch (err) {
      $("#qrFrame").innerHTML = `<div style="padding:60px 10px;font-size:12px;color:var(--red)">${esc(err.message)}</div>`;
    }
  };

  document.querySelectorAll("[data-close-modal]").forEach((el) => {
    el.onclick = () => $("#" + el.dataset.closeModal).classList.add("hidden");
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") $("#qrModal").classList.add("hidden");
  });

  // Boot
  (async () => {
    try {
      const s = await api("/api/status");
      $("#awsModeText").textContent = s.mode;
      const a = s.aws || {};
      const badges = [
        `<span class="chip ${a.active_backend === "dynamodb" ? "green" : ""}">Store: ${esc(a.active_backend)}</span>`,
        `<span class="chip ${a.dynamodb_configured ? "green" : ""}">DynamoDB ${a.dynamodb_configured ? "✓" : "ready"}</span>`,
        `<span class="chip ${a.ses_configured ? "green" : ""}">SES ${a.ses_configured ? "✓" : "preview"}</span>`,
        `<span class="chip ${a.bedrock_configured ? "green" : ""}">Bedrock ${a.bedrock_configured ? "✓" : "local"}</span>`,
      ];
      $("#awsBadges").innerHTML = badges.join("");
    } catch {
      $("#awsModeText").textContent = "Ready for local preview.";
    }

    const bodyJoin = document.body.dataset.joinEvent;
    const isMissing = document.body.dataset.missingEvent === "1";
    const pathMatch = location.pathname.match(/^\/join\/([A-Za-z0-9]+)/);
    const initialCode = bodyJoin || (pathMatch ? pathMatch[1].toUpperCase() : "");
    if (initialCode && !isMissing) {
      state.eventId = initialCode;
      $("#joinCodeInput").value = initialCode;
      await loadEvent();
    }
  })();
})();
