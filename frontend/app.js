(function () {
  "use strict";

  const STAR_PRESETS = [50, 100, 250, 500, 1000, 2500, 5000, 10000];
  const PREMIUM_PLANS = [
    { months: 3, title: "3 месяца", note: "Попробовать все функции" },
    { months: 6, title: "6 месяцев", note: "Популярный выбор" },
    { months: 12, title: "12 месяцев", note: "Максимальная выгода" },
  ];
  const STATUS_LABELS = {
    pending_payment: "Ожидает оплаты",
    paid: "Оплачен",
    processing: "В работе",
    fulfilled: "Выполнен",
    canceled: "Отменён",
  };

  const state = {
    tab: "stars",
    data: null,
    starsQty: 500,
    starsPromo: "",
    starsPay: "balance",
    premiumMonths: 6,
    premiumPromo: "",
    premiumPay: "balance",
  };

  const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
  if (tg) {
    tg.ready();
    tg.expand();
  }

  function $(id) {
    return document.getElementById(id);
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function fmtNum(n) {
    return Number(n).toLocaleString("ru-RU");
  }

  function fmtUsdt(micro) {
    return "$" + (Math.round(Number(micro) / 10_000 + 1e-9) / 100).toFixed(2);
  }

  function fmtRub(micro, rate) {
    return Math.round((Number(micro) / 1_000_000) * Number(rate || 95)).toLocaleString("ru-RU") + " ₽";
  }

  let toastTimer = null;
  function showToast(msg, isError) {
    const box = $("toast");
    box.textContent = msg;
    box.className = isError ? "toast error" : "toast";
    box.hidden = false;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      box.hidden = true;
    }, 3600);
  }

  async function api(path, options) {
    const headers = { "Content-Type": "application/json" };
    if (tg && tg.initData) {
      headers["X-Telegram-Init-Data"] = tg.initData;
    }
    const resp = await fetch(path, {
      method: (options && options.method) || "GET",
      headers,
      body: options && options.body ? JSON.stringify(options.body) : undefined,
    });
    const json = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(json.detail || "Ошибка запроса");
    }
    return json;
  }

  function switchTab(tab) {
    if (tab === "admin" && !(state.data && state.data.is_admin)) {
      tab = "stars";
    }
    state.tab = tab;
    document.querySelectorAll(".panel").forEach((panel) => {
      panel.hidden = panel.dataset.panel !== tab;
    });
    document.querySelectorAll(".tab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === tab);
    });
  }

  function renderHeader() {
    const d = state.data;
    const handle = d.user.username ? "@" + d.user.username : d.user.first_name;
    $("user-handle").textContent = d.demo_mode ? handle + " · демо-режим" : handle;
    $("header-balance").textContent = "$" + d.user.balance_usdt;
    $("tab-admin-btn").hidden = !d.is_admin;
  }

  function renderStars() {
    const p = state.data.pricing;
    $("stars-rate-line").textContent = "Моментальный расчёт · 100 Stars = $" + p.stars_100_usdt;
    $("stars-qty-label").textContent = fmtNum(state.starsQty) + " Stars";

    const grid = $("stars-presets");
    grid.textContent = "";
    STAR_PRESETS.forEach((qty) => {
      const btn = el("button", "preset-btn" + (state.starsQty === qty ? " active" : ""));
      btn.type = "button";
      btn.appendChild(el("strong", "", fmtNum(qty)));
      btn.appendChild(el("span", "", fmtUsdt(qty * p.star_price_micro)));
      btn.addEventListener("click", () => {
        state.starsQty = qty;
        $("stars-custom").value = String(qty);
        renderStars();
        refreshQuote("stars");
      });
      grid.appendChild(btn);
    });
  }

  function renderPremium() {
    const p = state.data.pricing;
    const prices = { 3: p.premium_3m_micro, 6: p.premium_6m_micro, 12: p.premium_12m_micro };
    const list = $("premium-tiers");
    list.textContent = "";
    PREMIUM_PLANS.forEach((plan) => {
      const micro = prices[plan.months];
      const card = el("button", "tier-card" + (state.premiumMonths === plan.months ? " active" : ""));
      card.type = "button";

      const left = el("div");
      left.appendChild(el("div", "tier-title", "Premium · " + plan.title));
      left.appendChild(el("div", "tier-note", plan.note + " · " + fmtUsdt(Math.round(micro / plan.months)) + "/мес"));

      const right = el("div", "tier-price");
      right.appendChild(el("strong", "", fmtUsdt(micro)));
      right.appendChild(el("span", "", "≈ " + fmtRub(micro, p.usd_rub_rate)));

      card.appendChild(left);
      card.appendChild(right);
      card.addEventListener("click", () => {
        state.premiumMonths = plan.months;
        renderPremium();
        refreshQuote("premium");
      });
      list.appendChild(card);
    });
    $("premium-plan-name").textContent = "Premium · " + state.premiumMonths + " мес.";
  }

  function applyLocalQuote(scope) {
    const p = state.data.pricing;
    const isStars = scope === "stars";
    const qty = isStars ? state.starsQty : state.premiumMonths;
    const gross = isStars
      ? qty * p.star_price_micro
      : { 3: p.premium_3m_micro, 6: p.premium_6m_micro, 12: p.premium_12m_micro }[qty];
    $(scope + "-gross").textContent = fmtUsdt(gross);
    $(scope + "-total").textContent = fmtUsdt(gross);
    $(scope + "-rub").textContent = "≈ " + fmtRub(gross, p.usd_rub_rate);
    $(scope + "-discount-row").hidden = true;
  }

  async function refreshQuote(scope) {
    const isStars = scope === "stars";
    const qty = isStars ? state.starsQty : state.premiumMonths;
    const promo = isStars ? state.starsPromo : state.premiumPromo;
    if (!promo) {
      applyLocalQuote(scope);
      return;
    }
    try {
      const q = await api("/api/quote", {
        method: "POST",
        body: { kind: isStars ? "stars" : "premium", quantity: qty, promo_code: promo },
      });
      $(scope + "-gross").textContent = "$" + q.gross_usdt;
      $(scope + "-total").textContent = "$" + q.total_usdt;
      $(scope + "-rub").textContent = "≈ " + fmtNum(q.total_rub) + " ₽";
      if (q.discount_micro > 0) {
        $(scope + "-discount-row").hidden = false;
        $(scope + "-discount-label").textContent = "Скидка " + q.promo_code + " (-" + q.discount_percent + "%)";
        $(scope + "-discount").textContent = "-$" + q.discount_usdt;
      } else {
        $(scope + "-discount-row").hidden = true;
      }
    } catch (err) {
      applyLocalQuote(scope);
      showToast(err.message, true);
    }
  }

  function renderReferrals() {
    const d = state.data;
    const ref = d.referrals;
    $("ref-subline").textContent = "Получайте " + ref.percent + "% с каждой оплаченной покупки друга";
    $("ref-balance").textContent = "$" + d.user.balance_usdt;
    $("ref-earnings").textContent = "$" + ref.earnings_usdt;
    $("ref-count").textContent = String(ref.invited_count);
    $("ref-percent").textContent = ref.percent + "%";
    $("ref-link").value = ref.link;
    $("withdraw-ref-btn").disabled = ref.earnings_micro <= 0;

    const list = $("ref-payouts");
    list.textContent = "";
    if (!ref.payouts.length) {
      list.appendChild(el("div", "empty", "Пока нет начислений — поделитесь ссылкой с друзьями."));
      return;
    }
    ref.payouts.forEach((p) => {
      const row = el("div", "list-item");
      const top = el("div", "item-top");
      top.appendChild(el("span", "item-title", "@" + String(p.buyer_username).replace(/^@/, "")));
      top.appendChild(el("span", "mono ok-text", "+$" + p.bonus_usdt));
      row.appendChild(top);
      row.appendChild(el("div", "item-sub mono", "Заказ " + p.order_id.slice(0, 12)));
      list.appendChild(row);
    });
  }

  function renderOrders() {
    const list = $("orders-list");
    list.textContent = "";
    const orders = state.data.orders || [];
    if (!orders.length) {
      list.appendChild(el("div", "empty", "У вас пока нет заказов."));
      return;
    }
    orders.forEach((o) => {
      const row = el("div", "list-item");
      const top = el("div", "item-top");
      const title = o.kind === "stars" ? fmtNum(o.quantity) + " Stars" : "Premium " + o.quantity + " мес.";
      top.appendChild(el("span", "item-title", title));
      top.appendChild(el("span", "status-tag status-" + o.status, STATUS_LABELS[o.status] || o.status));
      row.appendChild(top);

      const sub = el("div", "item-sub");
      sub.textContent = "Для @" + o.recipient_username + " · $" + o.total_usdt + " · " + (o.payment_method === "balance" ? "Баланс" : "CryptoBot");
      row.appendChild(sub);
      list.appendChild(row);
    });
  }

  function renderAdmin() {
    if (!state.data.is_admin || !state.data.admin) return;
    const adm = state.data.admin;
    $("adm-revenue").textContent = "$" + adm.stats.revenue_usdt;
    $("adm-users").textContent = String(adm.stats.users_count);
    $("adm-pending").textContent = String(adm.stats.pending_count);
    $("adm-fulfilled").textContent = String(adm.stats.fulfilled_count);

    $("adm-price-star").value = adm.pricing.star_price_usdt;
    $("adm-price-ref").value = String(adm.pricing.referral_percent);
    $("adm-price-p3").value = adm.pricing.premium_3m_usdt;
    $("adm-price-p6").value = adm.pricing.premium_6m_usdt;
    $("adm-price-p12").value = adm.pricing.premium_12m_usdt;
    $("adm-price-rub").value = String(adm.pricing.usd_rub_rate);

    const oList = $("adm-orders");
    oList.textContent = "";
    adm.orders.forEach((o) => {
      const row = el("div", "list-item");
      const top = el("div", "item-top");
      const title = (o.kind === "stars" ? fmtNum(o.quantity) + " Stars" : "Premium " + o.quantity + " мес.") + " · $" + o.total_usdt;
      top.appendChild(el("span", "item-title mono", title));
      top.appendChild(el("span", "status-tag status-" + o.status, STATUS_LABELS[o.status] || o.status));
      row.appendChild(top);
      row.appendChild(el("div", "item-sub", "@" + o.buyer_username + " → @" + o.recipient_username + (o.promo_code ? " · " + o.promo_code : "")));

      if (o.status === "paid" || o.status === "processing") {
        const actions = el("div", "action-row");
        const okBtn = el("button", "btn-xs ok", "Выполнено");
        okBtn.type = "button";
        okBtn.addEventListener("click", () => adminOrderAction(o.id, "fulfill"));
        const cancelBtn = el("button", "btn-xs danger", "Отмена и возврат");
        cancelBtn.type = "button";
        cancelBtn.addEventListener("click", () => adminOrderAction(o.id, "cancel"));
        actions.appendChild(okBtn);
        actions.appendChild(cancelBtn);
        row.appendChild(actions);
      }
      oList.appendChild(row);
    });

    const pList = $("adm-promos");
    pList.textContent = "";
    adm.promos.forEach((p) => {
      const row = el("div", "list-item");
      const top = el("div", "item-top");
      top.appendChild(el("span", "item-title mono gold-text", p.code));
      top.appendChild(el("span", "mono muted", "-" + p.discount_percent + "% · " + p.uses_count + "/" + p.max_uses));
      row.appendChild(top);
      pList.appendChild(row);
    });
  }

  function renderAll() {
    renderHeader();
    renderStars();
    renderPremium();
    applyLocalQuote("stars");
    applyLocalQuote("premium");
    renderReferrals();
    renderOrders();
    renderAdmin();
  }

  async function loadBootstrap() {
    const data = await api("/api/bootstrap");
    state.data = data;
    if (data.user.username) {
      if (!$("stars-recipient").value) $("stars-recipient").value = data.user.username;
      if (!$("premium-recipient").value) $("premium-recipient").value = data.user.username;
    }
    renderAll();
  }

  async function submitOrder(scope) {
    const isStars = scope === "stars";
    const recipient = $(scope + "-recipient").value.trim().replace(/^@/, "");
    const promo = $(scope + "-promo").value.trim().toUpperCase() || null;
    const qty = isStars ? state.starsQty : state.premiumMonths;
    const payMethod = isStars ? state.starsPay : state.premiumPay;
    try {
      const res = await api("/api/orders", {
        method: "POST",
        body: {
          kind: isStars ? "stars" : "premium",
          quantity: qty,
          recipient_username: recipient,
          promo_code: promo,
          payment_method: payMethod,
        },
      });
      if (res.order.pay_url) {
        if (tg && tg.openLink) tg.openLink(res.order.pay_url);
        else window.open(res.order.pay_url, "_blank", "noopener");
      }
      showToast("Заказ оформлен: #" + res.order.id.slice(0, 8), false);
      await loadBootstrap();
      switchTab("orders");
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function adminOrderAction(orderId, action) {
    try {
      await api("/api/admin/orders/" + encodeURIComponent(orderId) + "/" + action, { method: "POST" });
      showToast(action === "fulfill" ? "Заказ отмечен выполненным." : "Заказ отменён, средства возвращены.", false);
      await loadBootstrap();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  function wireEvents() {
    document.querySelectorAll(".tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    document.querySelectorAll(".method").forEach((btn) => {
      btn.addEventListener("click", () => {
        const scope = btn.dataset.scope;
        const pay = btn.dataset.pay;
        if (scope === "stars") state.starsPay = pay;
        else state.premiumPay = pay;
        document.querySelectorAll('.method[data-scope="' + scope + '"]').forEach((x) => {
          x.classList.toggle("active", x === btn);
        });
      });
    });

    $("stars-custom").addEventListener("input", () => {
      const raw = parseInt($("stars-custom").value, 10);
      if (Number.isFinite(raw) && raw >= 50 && raw <= 50000) {
        state.starsQty = raw;
        renderStars();
        refreshQuote("stars");
      }
    });

    $("stars-apply-promo").addEventListener("click", () => {
      state.starsPromo = $("stars-promo").value.trim().toUpperCase();
      refreshQuote("stars");
    });

    $("premium-apply-promo").addEventListener("click", () => {
      state.premiumPromo = $("premium-promo").value.trim().toUpperCase();
      refreshQuote("premium");
    });

    $("stars-buy-btn").addEventListener("click", () => submitOrder("stars"));
    $("premium-buy-btn").addEventListener("click", () => submitOrder("premium"));

    $("copy-ref-btn").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText($("ref-link").value);
        showToast("Ссылка скопирована.", false);
      } catch {
        $("ref-link").select();
        showToast("Выделите и скопируйте ссылку.", false);
      }
    });

    $("withdraw-ref-btn").addEventListener("click", async () => {
      try {
        const res = await api("/api/referrals/withdraw", { method: "POST" });
        showToast("Переведено на баланс: $" + res.withdrawn_usdt, false);
        await loadBootstrap();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("topup-btn").addEventListener("click", async () => {
      try {
        const amount = $("topup-amount").value;
        const res = await api("/api/wallet/topup", { method: "POST", body: { amount_usdt: amount } });
        if (res.pay_url) {
          if (tg && tg.openLink) tg.openLink(res.pay_url);
          else window.open(res.pay_url, "_blank", "noopener");
        }
        showToast("Счёт CryptoBot на $" + res.amount_usdt + " создан.", false);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("adm-bal-btn").addEventListener("click", async () => {
      try {
        const res = await api("/api/admin/balance", {
          method: "POST",
          body: {
            identifier: $("adm-bal-id").value.trim(),
            amount_usdt: $("adm-bal-amount").value,
            mode: $("adm-bal-mode").value,
          },
        });
        showToast("Новый баланс @" + (res.user.username || res.user.tg_id) + ": $" + res.user.balance_usdt, false);
        await loadBootstrap();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("adm-save-pricing").addEventListener("click", async () => {
      try {
        await api("/api/admin/pricing", {
          method: "POST",
          body: {
            star_price_usdt: $("adm-price-star").value,
            referral_percent: parseInt($("adm-price-ref").value, 10),
            premium_3m_usdt: $("adm-price-p3").value,
            premium_6m_usdt: $("adm-price-p6").value,
            premium_12m_usdt: $("adm-price-p12").value,
            usd_rub_rate: $("adm-price-rub").value,
          },
        });
        showToast("Цены и ставка обновлены.", false);
        await loadBootstrap();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("adm-add-promo").addEventListener("click", async () => {
      try {
        await api("/api/admin/promos", {
          method: "POST",
          body: {
            code: $("adm-promo-code").value.trim().toUpperCase(),
            discount_percent: parseInt($("adm-promo-pct").value, 10),
            max_uses: parseInt($("adm-promo-max").value, 10),
          },
        });
        $("adm-promo-code").value = "";
        showToast("Промокод создан.", false);
        await loadBootstrap();
      } catch (err) {
        showToast(err.message, true);
      }
    });
  }

  document.addEventListener("DOMContentLoaded", async () => {
    wireEvents();
    const initialTab = new URLSearchParams(window.location.search).get("tab") || "stars";
    try {
      await loadBootstrap();
      switchTab(initialTab);
    } catch (err) {
      showToast(err.message, true);
    }
  });
})();
