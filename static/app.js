/**
 * GIGABYTE EIS 營運情蒐戰情系統 — Mobile-first PWA 前端邏輯
 * 四大分頁：戰情儀表板 / 語音與文字多輪 AI 助手 / 異常監控與主管推播 / 建議報告生成
 */

(() => {
  'use strict';

  const state = {
    activeTab: 'dashboard',
    year: 2026,
    quarter: 4,
    sessionId: `eis_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`,
    managerRole: '',
    includeAcked: true,
    charts: {
      productRev: null,
      trend: null,
      competitors: null,
    },
    currentReport: null,
    recognition: null,
    isListening: false,
    mockVoiceIndex: 0,
    lastVoiceSource: 'mock',
    sendingChat: false,
  };

  const MOCK_VOICE_SCRIPTS = [
    '去年第四季 AI 伺服器出貨比前年同期多多少？',
    '那營收呢？',
    '技嘉伺服器用什麼散熱技術？',
    '目前顯示卡庫存安全嗎？',
  ];

  // ---------------------------------------------------------------------------
  // Utility Helpers
  // ---------------------------------------------------------------------------

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function escHtml(str) {
    if (str === null || str === undefined) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatNum(val, digits = 2) {
    const n = Number(val);
    if (!Number.isFinite(n)) return '--';
    return n.toLocaleString('zh-TW', {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
  }

  function formatSignedPct(val) {
    const n = Number(val);
    if (!Number.isFinite(n)) return '--';
    const sign = n > 0 ? '+' : '';
    return `${sign}${n.toFixed(1)}%`;
  }

  function showPushToast(title, body, durationMs = 4200) {
    const container = $('#push-toast-container');
    if (!container) return;
    const toast = document.createElement('div');
    toast.className = 'push-toast';
    toast.innerHTML = `
      <div class="push-toast-head">
        <span>🔔 ${escHtml(title)}</span>
        <span>剛剛</span>
      </div>
      <div class="push-toast-body">${escHtml(body)}</div>
    `;
    container.prepend(toast);
    while (container.children.length > 3) {
      container.lastElementChild.remove();
    }
    setTimeout(() => {
      toast.style.opacity = '0';
      toast.style.transition = 'opacity 0.25s ease';
      setTimeout(() => toast.remove(), 260);
    }, durationMs);
  }

  async function apiFetch(url, options = {}) {
    const customKey = (localStorage.getItem('eis_custom_gemini_key') || '').trim();
    const extraHeaders = customKey ? { 'X-Gemini-Api-Key': customKey } : {};
    const res = await fetch(url, {
      headers: {
        'Content-Type': 'application/json',
        ...extraHeaders,
        ...(options.headers || {}),
      },
      ...options,
    });
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        const err = await res.json();
        detail = err.detail || detail;
      } catch (_) {
        // ignore JSON parse error
      }
      throw new Error(detail);
    }
    return res.json();
  }

  function updateAlertBadge(count) {
    const badge = $('#nav-alert-badge');
    if (!badge) return;
    const n = Number(count) || 0;
    badge.textContent = n > 99 ? '99+' : String(n);
    badge.classList.toggle('hidden', n <= 0);
  }

  // ---------------------------------------------------------------------------
  // Navigation & Health
  // ---------------------------------------------------------------------------

  function switchTab(tabName) {
    state.activeTab = tabName;
    $$('.tab-panel').forEach((panel) => {
      panel.classList.toggle('active', panel.id === `tab-${tabName}`);
    });
    $$('.nav-item').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.tab === tabName);
    });
    if (tabName === 'dashboard') {
      loadDashboard();
    } else if (tabName === 'alerts') {
      loadAlerts();
    }
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  async function loadHealth() {
    const badge = $('#mode-badge');
    try {
      const data = await apiFetch('/api/health');
      const isGemini = String(data.mode || '').toLowerCase() === 'gemini';
      badge.textContent = isGemini ? 'Gemini AI' : 'Demo 模式';
      badge.className = `mode-badge ${isGemini ? 'mode-gemini' : 'mode-demo'}`;
      if (typeof data.unread_alerts === 'number') {
        updateAlertBadge(data.unread_alerts);
      }
    } catch (_) {
      badge.textContent = '離線';
      badge.className = 'mode-badge mode-loading';
    }
  }

  // ---------------------------------------------------------------------------
  // Tab 1: Dashboard & Chart.js (with Offline Fallback)
  // ---------------------------------------------------------------------------

  async function loadDashboard() {
    try {
      const data = await apiFetch(`/api/dashboard?year=${state.year}&quarter=${state.quarter}`);
      if (data.data_disclaimer) {
        $('#global-disclaimer').textContent = data.data_disclaimer;
      }
      renderKPIs(data);
      renderProductRevenueChart(data.products || []);
      renderTrendChart(data.trend || []);
      renderCompetitorChart(data.competitors || [], data.kpis || {});
      renderInventoryHealth(data.products || []);
      renderAnnualAnchor(data.annual_anchor);
    } catch (err) {
      showPushToast('戰情載入失敗', err.message);
    }
  }

  function renderKPIs(data) {
    const kpis = data.kpis || {};
    const products = data.products || [];

    const totalRev =
      kpis.total_revenue_bn ??
      kpis.revenue_bn ??
      products.reduce((acc, p) => acc + (Number(p.revenue_bn) || 0), 0);
    const revYoy = kpis.revenue_yoy_pct ?? kpis.yoy_pct ?? null;

    const totalShip =
      kpis.total_shipments_k ??
      kpis.shipments_k ??
      products.reduce((acc, p) => acc + (Number(p.shipments_k) || 0), 0);
    const totalTargetShip =
      kpis.target_shipments_k ??
      products.reduce((acc, p) => acc + (Number(p.target_shipments_k) || 0), 0);
    const achievePct =
      kpis.shipment_achievement_pct ??
      kpis.target_achievement_pct ??
      kpis.revenue_achievement_pct ??
      (totalTargetShip > 0 ? (totalShip / totalTargetShip) * 100 : null);

    const avgShare =
      kpis.avg_market_share_pct ??
      kpis.market_share_pct ??
      (products.length
        ? products.reduce((a, p) => a + (Number(p.market_share_pct) || 0), 0) / products.length
        : 0);

    const invAnomalies =
      kpis.inventory_anomalies_count ??
      kpis.inventory_anomaly_count ??
      kpis.anomaly_count ??
      products.filter(
        (p) => Number(p.inventory_k) > Number(p.inv_max_k) || Number(p.inventory_k) < Number(p.inv_min_k)
      ).length;

    $('#kpi-revenue').textContent = `${formatNum(totalRev, 1)} 億`;
    const yoyEl = $('#kpi-revenue-yoy');
    if (revYoy !== null && revYoy !== undefined) {
      yoyEl.textContent = `YoY ${formatSignedPct(revYoy)}`;
      yoyEl.className = `kpi-meta ${Number(revYoy) >= 0 ? 'kpi-up' : 'kpi-down'}`;
    } else {
      yoyEl.textContent = `${state.year} Q${state.quarter} 營收`;
      yoyEl.className = 'kpi-meta';
    }

    $('#kpi-shipments').textContent = `${formatNum(totalShip, 0)} K`;
    const achEl = $('#kpi-achievement');
    if (achievePct !== null && achievePct !== undefined) {
      achEl.textContent = `達成率 ${Number(achievePct).toFixed(1)}%`;
      achEl.className = `kpi-meta ${Number(achievePct) >= 98 ? 'kpi-up' : 'kpi-warn'}`;
    } else {
      achEl.textContent = '出貨量總計';
      achEl.className = 'kpi-meta';
    }

    $('#kpi-share').textContent = `${Number(avgShare).toFixed(1)}%`;
    const topProd = [...products].sort((a, b) => (b.market_share_pct || 0) - (a.market_share_pct || 0))[0];
    $('#kpi-share-sub').textContent = topProd
      ? `領先：${topProd.product} ${Number(topProd.market_share_pct).toFixed(1)}%`
      : '五大產品線均值';

    $('#kpi-anomalies').textContent = `${invAnomalies} 項`;
    const activeAlerts = kpis.active_alerts_count;
    const anomSub = $('#kpi-anomalies-sub');
    if (invAnomalies > 0 || (activeAlerts && activeAlerts > 0)) {
      anomSub.textContent =
        activeAlerts && activeAlerts > 0
          ? `⚠ 共 ${activeAlerts} 筆待處理警示 →`
          : '⚠ 需主管關注 · 點擊檢視';
      anomSub.className = 'kpi-meta kpi-down';
    } else {
      anomSub.textContent = '✓ 庫存水位皆正常';
      anomSub.className = 'kpi-meta kpi-up';
    }
  }

  function destroyChart(key) {
    if (state.charts[key]) {
      state.charts[key].destroy();
      state.charts[key] = null;
    }
  }

  function renderFallbackBars(containerId, items) {
    const el = $(containerId);
    if (!el) return;
    const maxVal = Math.max(...items.map((i) => Math.max(i.value || 0, i.target || 0)), 1);
    el.innerHTML = items
      .map((item) => {
        const pct = Math.min(100, Math.max(4, ((item.value || 0) / maxVal) * 100));
        return `
          <div class="fb-row">
            <div class="fb-label-row">
              <span>${escHtml(item.label)}</span>
              <strong>${escHtml(item.text)}</strong>
            </div>
            <div class="fb-track">
              <div class="fb-bar" style="width:${pct.toFixed(1)}%"></div>
            </div>
          </div>
        `;
      })
      .join('');
    el.classList.remove('hidden');
  }

  function renderProductRevenueChart(products) {
    const canvas = $('#chart-product-rev');
    const fallback = $('#fallback-product-rev');
    if (!window.Chart) {
      canvas.classList.add('hidden');
      renderFallbackBars(
        '#fallback-product-rev',
        products.map((p) => ({
          label: p.product,
          value: Number(p.revenue_bn),
          target: Number(p.target_revenue_bn),
          text: `${formatNum(p.revenue_bn, 1)} / 目標 ${formatNum(p.target_revenue_bn, 1)} 億`,
        }))
      );
      return;
    }
    canvas.classList.remove('hidden');
    fallback.classList.add('hidden');
    destroyChart('productRev');

    const labels = products.map((p) => p.product);
    const actuals = products.map((p) => Number(p.revenue_bn) || 0);
    const targets = products.map((p) => Number(p.target_revenue_bn) || 0);

    state.charts.productRev = new Chart(canvas.getContext('2d'), {
      type: 'bar',
      data: {
        labels,
        datasets: [
          {
            label: '實際營收',
            data: actuals,
            backgroundColor: '#FF6B00',
            borderRadius: 6,
            barPercentage: 0.72,
          },
          {
            label: '目標營收',
            data: targets,
            backgroundColor: 'rgba(148, 163, 184, 0.35)',
            borderColor: 'rgba(148, 163, 184, 0.65)',
            borderWidth: 1,
            borderRadius: 6,
            barPercentage: 0.72,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: {
            labels: { color: '#CBD5E1', boxWidth: 11, font: { size: 11 } },
          },
        },
        scales: {
          x: {
            ticks: { color: '#94A3B8', font: { size: 10.5 } },
            grid: { display: false },
          },
          y: {
            ticks: { color: '#94A3B8', font: { size: 10.5 } },
            grid: { color: 'rgba(148, 163, 184, 0.12)' },
          },
        },
      },
    });
  }

  function renderTrendChart(trend) {
    const canvas = $('#chart-trend');
    const fallback = $('#fallback-trend');
    const labels = trend.map((t) => t.label || t.period || `${t.year} Q${t.quarter}`);
    const values = trend.map((t) => Number(t.total_revenue_bn ?? t.revenue_bn ?? 0));
    const aiServerValues = trend.map((t) => Number(t.ai_server_revenue_bn ?? 0));
    const hasAiLine = aiServerValues.some((v) => v > 0);

    if (!window.Chart) {
      canvas.classList.add('hidden');
      renderFallbackBars(
        '#fallback-trend',
        trend.slice(-6).map((t, i) => ({
          label: labels[trend.length - 6 + i] || t.label,
          value: Number(t.total_revenue_bn ?? t.revenue_bn ?? 0),
          text: `${formatNum(t.total_revenue_bn ?? t.revenue_bn, 1)} 億`,
        }))
      );
      return;
    }
    canvas.classList.remove('hidden');
    fallback.classList.add('hidden');
    destroyChart('trend');

    const ctx = canvas.getContext('2d');
    const grad = ctx.createLinearGradient(0, 0, 0, 200);
    grad.addColorStop(0, 'rgba(255, 107, 0, 0.36)');
    grad.addColorStop(1, 'rgba(255, 107, 0, 0.02)');

    const datasets = [
      {
        label: '總營收 (億)',
        data: values,
        borderColor: '#FF6B00',
        backgroundColor: grad,
        fill: true,
        tension: 0.32,
        pointRadius: 3,
        pointBackgroundColor: '#FF6B00',
      },
    ];
    if (hasAiLine) {
      datasets.push({
        label: 'AI伺服器 (億)',
        data: aiServerValues,
        borderColor: '#38BDF8',
        backgroundColor: 'transparent',
        borderDash: [4, 3],
        fill: false,
        tension: 0.32,
        pointRadius: 2.5,
        pointBackgroundColor: '#38BDF8',
      });
    }

    state.charts.trend = new Chart(ctx, {
      type: 'line',
      data: { labels, datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: {
            display: hasAiLine,
            labels: { color: '#CBD5E1', boxWidth: 11, font: { size: 10.5 } },
          },
        },
        scales: {
          x: {
            ticks: { color: '#94A3B8', font: { size: 9.5 }, maxRotation: 45 },
            grid: { display: false },
          },
          y: {
            ticks: { color: '#94A3B8', font: { size: 10.5 } },
            grid: { color: 'rgba(148, 163, 184, 0.12)' },
          },
        },
      },
    });
  }

  function renderCompetitorChart(competitors, kpis) {
    const canvas = $('#chart-competitors');
    const fallback = $('#fallback-competitors');
    const notesEl = $('#competitor-notes');

    const gigabyteRev = Number(kpis.total_revenue_bn ?? kpis.revenue_bn ?? 0);
    const items = [
      {
        name: '技嘉 GIGABYTE',
        rev: gigabyteRev,
        yoy: kpis.revenue_yoy_pct ?? kpis.yoy_pct ?? null,
        isSelf: true,
      },
      ...competitors.map((c) => ({
        name: c.competitor || c.name,
        rev: Number(c.revenue_bn) || 0,
        yoy: c.yoy_pct,
        isSelf: false,
      })),
    ];

    notesEl.innerHTML = competitors
      .map(
        (c) =>
          `<span class="comp-chip" ${
            c.is_surge ? 'style="border-color:rgba(239,68,68,0.55);color:#FCA5A5"' : ''
          }>${c.is_surge ? '⚠ ' : ''}${escHtml(c.competitor)} · YoY ${formatSignedPct(c.yoy_pct)}</span>`
      )
      .join('');

    if (!window.Chart) {
      canvas.classList.add('hidden');
      renderFallbackBars(
        '#fallback-competitors',
        items.map((it) => ({
          label: it.name,
          value: it.rev,
          text: `${formatNum(it.rev, 1)} 億`,
        }))
      );
      return;
    }
    canvas.classList.remove('hidden');
    fallback.classList.add('hidden');
    destroyChart('competitors');

    state.charts.competitors = new Chart(canvas.getContext('2d'), {
      type: 'bar',
      data: {
        labels: items.map((i) => i.name.replace(/\s+/g, '\n')),
        datasets: [
          {
            label: '季度營收 (億)',
            data: items.map((i) => i.rev),
            backgroundColor: items.map((i) =>
              i.isSelf ? '#FF6B00' : 'rgba(56, 189, 248, 0.62)'
            ),
            borderRadius: 6,
            barPercentage: 0.62,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
        },
        scales: {
          x: {
            ticks: { color: '#CBD5E1', font: { size: 10.5 } },
            grid: { display: false },
          },
          y: {
            ticks: { color: '#94A3B8', font: { size: 10.5 } },
            grid: { color: 'rgba(148, 163, 184, 0.12)' },
          },
        },
      },
    });
  }

  function renderInventoryHealth(products) {
    const list = $('#inventory-health-list');
    if (!products.length) {
      list.innerHTML = '<div class="empty-hint">尚無庫存資料</div>';
      return;
    }
    list.innerHTML = products
      .map((p) => {
        const inv = Number(p.inventory_k) || 0;
        const min = Number(p.inv_min_k) || 0;
        const max = Number(p.inv_max_k) || 1;
        const scaleMax = Math.max(max * 1.35, inv * 1.12, 10);

        const safeLeft = Math.min(100, (min / scaleMax) * 100);
        const safeWidth = Math.max(6, Math.min(100 - safeLeft, ((max - min) / scaleMax) * 100));
        const markerPos = Math.min(97, Math.max(3, (inv / scaleMax) * 100));

        let itemClass = '';
        let statusClass = 'inv-status-ok';
        let statusText = '水位正常';
        let markerClass = 'inv-marker-ok';

        if (inv > max) {
          itemClass = 'inv-alert';
          statusClass = 'inv-status-high';
          statusText = '🔴 超出上限警示';
          markerClass = 'inv-marker-high';
        } else if (inv < min) {
          itemClass = 'inv-low';
          statusClass = 'inv-status-low';
          statusText = '🟡 低於安全下限';
          markerClass = 'inv-marker-low';
        }

        return `
          <div class="inv-item ${itemClass}">
            <div class="inv-top">
              <span class="inv-name">${escHtml(p.product)}</span>
              <span class="inv-status ${statusClass}">${statusText}</span>
            </div>
            <div class="inv-track">
              <div class="inv-safe-zone" style="left:${safeLeft.toFixed(1)}%;width:${safeWidth.toFixed(1)}%"></div>
              <div class="inv-marker ${markerClass}" style="left:${markerPos.toFixed(1)}%"></div>
            </div>
            <div class="inv-nums">
              <span>下限 ${formatNum(min, 0)}K</span>
              <strong>目前 ${formatNum(inv, 0)}K</strong>
              <span>上限 ${formatNum(max, 0)}K</span>
            </div>
          </div>
        `;
      })
      .join('');
  }

  function renderAnnualAnchor(anchor) {
    if (!anchor) return;
    const rows = Array.isArray(anchor)
      ? anchor
      : anchor.rows || anchor.years || Object.values(anchor).filter((v) => v && typeof v === 'object' && 'year' in v);

    const y2025 = rows.find((r) => Number(r.year) === 2025) || anchor['2025'] || anchor.y2025;
    const y2024 = rows.find((r) => Number(r.year) === 2024) || anchor['2024'] || anchor.y2024;
    if (!y2025 || !y2024) return;

    $('#annual-anchor-grid').innerHTML = `
      <div class="anchor-item">
        <span class="anchor-metric">2025 合併營收</span>
        <strong class="anchor-num">${formatNum(y2025.revenue_bn, 2)} 億</strong>
        <span class="anchor-cmp">2024：${formatNum(y2024.revenue_bn, 2)} 億</span>
      </div>
      <div class="anchor-item">
        <span class="anchor-metric">2025 每股盈餘 EPS</span>
        <strong class="anchor-num">${formatNum(y2025.eps, 2)} 元</strong>
        <span class="anchor-cmp">2024：${formatNum(y2024.eps, 2)} 元</span>
      </div>
      <div class="anchor-item">
        <span class="anchor-metric">2025 ROE</span>
        <strong class="anchor-num">${formatNum(y2025.roe, 2)}%</strong>
        <span class="anchor-cmp">2024：${formatNum(y2024.roe, 2)}%</span>
      </div>
      <div class="anchor-item">
        <span class="anchor-metric">2025 負債比率</span>
        <strong class="anchor-num">${formatNum(y2025.debt_ratio, 2)}%</strong>
        <span class="anchor-cmp">2024：${formatNum(y2024.debt_ratio, 2)}%</span>
      </div>
    `;
  }

  // ---------------------------------------------------------------------------
  // Tab 2: Hybrid RAG Chat + Voice Confirmation Flow
  // ---------------------------------------------------------------------------

  function routeBadgeInfo(route) {
    const r = String(route || '').toUpperCase();
    if (r === 'SQL') return { cls: 'route-sql', label: '📊 SQL 精算' };
    if (r === 'PDF_RAG') return { cls: 'route-pdf', label: '📄 PDF 文件' };
    if (r === 'HYBRID') return { cls: 'route-hybrid', label: '⚡ 混合分析 (SQL+PDF)' };
    if (r === 'OUT_OF_SCOPE') return { cls: 'route-oos', label: '🛡️ 範圍外拒答' };
    return { cls: 'route-hybrid', label: r || 'AI 分析' };
  }

  function formatAnswerHtml(text) {
    const safe = escHtml(text || '');
    return safe
      .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
      .split(/\n{2,}/)
      .map((para) => `<p>${para.replace(/\n/g, '<br />')}</p>`)
      .join('');
  }

  function buildDataTableHtml(dataTable) {
    if (!dataTable) return '';
    let rows = [];
    if (Array.isArray(dataTable)) {
      rows = dataTable;
    } else if (Array.isArray(dataTable.rows)) {
      rows = dataTable.rows;
    } else if (typeof dataTable === 'object') {
      rows = [dataTable];
    }
    if (!rows.length) return '';

    const first = rows[0];
    if (typeof first !== 'object' || first === null) return '';
    const cols = Object.keys(first);
    if (!cols.length) return '';

    return `
      <div class="mini-table-wrap">
        <table class="mini-table">
          <thead><tr>${cols.map((c) => `<th>${escHtml(c)}</th>`).join('')}</tr></thead>
          <tbody>
            ${rows
              .slice(0, 10)
              .map(
                (r) =>
                  `<tr>${cols.map((c) => `<td>${escHtml(r[c] ?? '')}</td>`).join('')}</tr>`
              )
              .join('')}
          </tbody>
        </table>
      </div>
    `;
  }

  function appendUserBubble(message, inputMode) {
    const wrap = $('#chat-messages');
    const row = document.createElement('div');
    row.className = 'msg-row msg-user';
    row.innerHTML = `
      <div class="msg-bubble">
        ${inputMode === 'voice' ? '<div class="voice-tag">🎙️ 語音辨識已確認</div>' : ''}
        <div>${escHtml(message)}</div>
      </div>
    `;
    wrap.appendChild(row);
    wrap.scrollTop = wrap.scrollHeight;
  }

  function appendAssistantBubble(res) {
    const wrap = $('#chat-messages');
    const row = document.createElement('div');
    row.className = 'msg-row msg-assistant';

    const badge = routeBadgeInfo(res.route);
    const contextBanner = res.context_used
      ? `<div class="context-resolved-banner">🔗 已結合上下文還原為：<strong>${escHtml(
          res.resolved_question || res.original_question
        )}</strong></div>`
      : '';

    const citations = Array.isArray(res.pdf_citations) ? res.pdf_citations : [];
    const tableHtml = buildDataTableHtml(res.data_table);
    const hasEvidence = Boolean(res.sql_used || tableHtml || citations.length);

    let evidenceHtml = '';
    if (hasEvidence) {
      const sqlBlock = res.sql_used
        ? `<pre class="sql-code">${escHtml(res.sql_used)}</pre>`
        : '';
      const citeBlock = citations
        .map(
          (c) => `
            <div class="pdf-cite-item">
              <span class="pdf-page-tag">[第${escHtml(c.page)}頁]</span>
              <span>${escHtml(c.snippet)}</span>
            </div>
          `
        )
        .join('');
      const evidenceLabel =
        res.sql_used && citations.length
          ? `自動執行的 SQL 語法、數據與 PDF 引用 ${citations.length} 則`
          : res.sql_used
            ? '自動執行的 SQL 語法與數據'
            : citations.length
              ? `PDF 財報原文引用 ${citations.length} 則`
              : 'SQL 查詢數據';
      evidenceHtml = `
        <details class="evidence-details">
          <summary>🔍 展開檢視${evidenceLabel}</summary>
          <div class="evidence-content">
            ${sqlBlock}
            ${tableHtml}
            ${citeBlock}
          </div>
        </details>
      `;
    }

    const followUps = Array.isArray(res.follow_up_suggestions) ? res.follow_up_suggestions : [];
    const followUpHtml = followUps.length
      ? `
        <div class="followup-wrap">
          ${followUps
            .map(
              (q) =>
                `<button class="followup-btn" type="button" data-q="${escHtml(q)}">↳ ${escHtml(q)}</button>`
            )
            .join('')}
        </div>
      `
      : '';

    const latencyText =
      res.latency_sec !== undefined && res.latency_sec !== null
        ? `${Number(res.latency_sec).toFixed(2)}s`
        : '';

    row.innerHTML = `
      <div class="msg-bubble">
        ${contextBanner}
        <div class="msg-meta-row">
          <span class="route-badge ${badge.cls}">${badge.label}</span>
          <span class="msg-latency">${escHtml(latencyText)}</span>
        </div>
        <div class="msg-body">${formatAnswerHtml(res.answer)}</div>
        ${evidenceHtml}
        ${followUpHtml}
      </div>
    `;

    row.querySelectorAll('.followup-btn').forEach((btn) => {
      btn.addEventListener('click', () => sendChatMessage(btn.dataset.q, 'text'));
    });

    wrap.appendChild(row);
    row.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }

  async function sendChatMessage(message, inputMode = 'text') {
    const clean = (message || '').trim();
    if (!clean || state.sendingChat) return;

    state.sendingChat = true;
    $('#btn-send').disabled = true;
    appendUserBubble(clean, inputMode);

    const wrap = $('#chat-messages');
    const loadingRow = document.createElement('div');
    loadingRow.className = 'msg-row msg-assistant';
    loadingRow.innerHTML = `
      <div class="msg-bubble">
        <div class="msg-body" style="color:#94A3B8">⏳ 正在檢索 SQL 戰情資料庫與財報文件…</div>
      </div>
    `;
    wrap.appendChild(loadingRow);

    try {
      const data = await apiFetch('/api/chat', {
        method: 'POST',
        body: JSON.stringify({
          session_id: state.sessionId,
          message: clean,
          input_mode: inputMode,
        }),
      });
      loadingRow.remove();
      appendAssistantBubble(data);
    } catch (err) {
      loadingRow.remove();
      appendAssistantBubble({
        route: 'OUT_OF_SCOPE',
        answer: `查詢發生錯誤：${err.message}`,
      });
    } finally {
      state.sendingChat = false;
      $('#btn-send').disabled = false;
    }
  }

  // Voice Recognition & Confirmation Card
  function openVoiceConfirmCard(transcript, statusText = '辨識完成 · 請確認或編修後送出') {
    const card = $('#voice-confirm-card');
    const input = $('#voice-confirm-input');
    const status = $('#voice-confirm-status');
    input.value = transcript || '';
    status.textContent = statusText;
    card.classList.remove('hidden');
    input.focus();
    card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  function closeVoiceConfirmCard() {
    $('#voice-confirm-card').classList.add('hidden');
    $('#voice-confirm-input').value = '';
  }

  function triggerMockVoice() {
    state.lastVoiceSource = 'mock';
    const phrase = MOCK_VOICE_SCRIPTS[state.mockVoiceIndex % MOCK_VOICE_SCRIPTS.length];
    state.mockVoiceIndex += 1;

    const btn = $('#btn-mock-voice');
    btn.disabled = true;
    btn.textContent = '🎙️ 辨識語音中…';
    setTimeout(() => {
      btn.disabled = false;
      btn.textContent = '🎙️ 模擬語音';
      openVoiceConfirmCard(phrase, '模擬語音辨識完成 · 請確認後送出');
    }, 350);
  }

  function startRealVoiceRecognition() {
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRec) {
      showPushToast('瀏覽器不支援麥克風 API', '已自動切換為「模擬語音」示範語音辨識確認流程');
      triggerMockVoice();
      return;
    }

    if (state.isListening && state.recognition) {
      state.recognition.stop();
      return;
    }

    state.lastVoiceSource = 'mic';
    const recognition = new SpeechRec();
    recognition.lang = 'zh-TW';
    recognition.interimResults = true;
    recognition.continuous = false;
    state.recognition = recognition;

    const micBtn = $('#btn-mic');
    const micLabel = $('#mic-label');
    let finalTranscript = '';

    recognition.onstart = () => {
      state.isListening = true;
      micBtn.classList.add('listening');
      micLabel.textContent = '聆聽中…點擊停止';
      openVoiceConfirmCard('', '🎙️ 正在即時辨識中文語音…');
    };

    recognition.onresult = (event) => {
      let combined = '';
      for (let i = 0; i < event.results.length; i += 1) {
        combined += event.results[i][0].transcript;
      }
      finalTranscript = combined.trim();
      $('#voice-confirm-input').value = finalTranscript;
    };

    recognition.onerror = (event) => {
      state.isListening = false;
      micBtn.classList.remove('listening');
      micLabel.textContent = '語音輸入';
      showPushToast('麥克風無法使用', `原因：${event.error}，可使用「模擬語音」按鈕體驗確認流程`);
      if (!finalTranscript) {
        closeVoiceConfirmCard();
      }
    };

    recognition.onend = () => {
      state.isListening = false;
      micBtn.classList.remove('listening');
      micLabel.textContent = '語音輸入';
      if (finalTranscript) {
        openVoiceConfirmCard(finalTranscript, '語音辨識完成 · 請確認無誤再送出');
      } else {
        $('#voice-confirm-status').textContent = '未偵測到語音，請重錄或手動編輯';
      }
    };

    try {
      recognition.start();
    } catch (_) {
      triggerMockVoice();
    }
  }

  // ---------------------------------------------------------------------------
  // Tab 3: Monitoring Alerts & Manager Push Center
  // ---------------------------------------------------------------------------

  async function loadAlerts() {
    const params = new URLSearchParams();
    if (state.managerRole) params.set('manager_role', state.managerRole);
    params.set('include_acked', String(state.includeAcked));

    try {
      const data = await apiFetch(`/api/alerts?${params.toString()}`);
      updateAlertBadge(data.total_unread_count ?? data.unread_count ?? 0);
      renderAlerts(data);
    } catch (err) {
      showPushToast('警示載入失敗', err.message);
    }
  }

  function renderAlerts(data) {
    const list = $('#alerts-list');
    const alerts = Array.isArray(data.alerts) ? data.alerts : [];
    const unread = data.unread_count ?? alerts.filter((a) => !a.acknowledged && !a.is_acked).length;

    $('#alerts-count-label').textContent = `共 ${alerts.length} 筆警示（未讀 ${unread} 筆）`;

    if (!alerts.length) {
      list.innerHTML = '<div class="empty-hint">目前篩選條件下無異常警示 ✅</div>';
      return;
    }

    list.innerHTML = alerts
      .map((a) => {
        const sev = String(a.severity || 'WARNING').toUpperCase();
        const isHigh = sev === 'CRITICAL' || sev === 'HIGH';
        const isAcked = Boolean(a.acknowledged ?? a.is_acked ?? a.status === 'acknowledged');
        const managerTitle = a.manager_title || a.manager_role || '營運主管';
        const managerName = a.manager_name || '';
        const managerDisplay = managerName ? `${managerTitle} ${managerName}` : managerTitle;

        const targetDisplay =
          a.threshold_label ||
          a.threshold_display ||
          (a.threshold_value !== undefined && a.threshold_value !== null ? String(a.threshold_value) : '核定門檻');
        const actualDisplay =
          a.actual_display ||
          (a.actual_value !== undefined && a.actual_value !== null
            ? `${a.actual_value}${a.metric_label && a.metric_label.includes('%') ? '%' : ''}`
            : '--');
        const pushStatus = a.push_status || '已送達行動端推播中心';
        const entityLabel = a.target_name || a.product || a.entity || '';
        const periodLabel = a.period || (a.year ? `${a.year} Q${a.quarter}` : '');

        return `
          <article class="alert-card ${isHigh ? 'sev-high' : ''} ${isAcked ? 'is-acked' : ''}">
            <div class="alert-top">
              <span class="sev-pill ${isHigh ? 'sev-pill-high' : 'sev-pill-warn'}">${
                sev === 'CRITICAL' ? '🚨 緊急' : isHigh ? '🔴 高警戒' : '🟠 異常'
              } · ${escHtml(sev)}</span>
              <span class="alert-entity">${escHtml(entityLabel)} ${escHtml(periodLabel)}</span>
            </div>
            <h3 class="alert-title">${escHtml(a.title || a.rule_name || a.rule_code || '營運異常警示')}</h3>
            <p class="alert-desc">${escHtml(a.message || a.description || '')}</p>
            <div class="alert-metrics-box">
              <div>
                <span class="alert-metric-label">核定目標 / 上下限</span>
                <span class="alert-metric-val">${escHtml(targetDisplay)}</span>
              </div>
              <div>
                <span class="alert-metric-label">${escHtml(a.metric_label || '監測實際數值')}</span>
                <span class="alert-metric-val">${escHtml(actualDisplay)}</span>
              </div>
            </div>
            <div class="alert-manager-row">
              <div>
                <span class="manager-pill">👤 通知主管：${escHtml(managerDisplay)}</span>
                <div class="push-status-tag" style="margin-top:4px">📲 ${escHtml(pushStatus)}</div>
              </div>
              ${
                isAcked
                  ? '<span class="push-status-tag">✓ 已讀</span>'
                  : `<button class="btn-ack" type="button" data-id="${escHtml(a.id)}">✓ 標記已讀</button>`
              }
            </div>
          </article>
        `;
      })
      .join('');

    list.querySelectorAll('.btn-ack').forEach((btn) => {
      btn.addEventListener('click', async () => {
        btn.disabled = true;
        try {
          await apiFetch(`/api/alerts/${btn.dataset.id}/ack`, { method: 'POST' });
          await loadAlerts();
        } catch (err) {
          showPushToast('操作失敗', err.message);
          btn.disabled = false;
        }
      });
    });
  }

  async function triggerSimulateScenario(scenario) {
    try {
      const res = await apiFetch('/api/alerts/simulate', {
        method: 'POST',
        body: JSON.stringify({ scenario }),
      });
      const triggered = Array.isArray(res.triggered_alerts) ? res.triggered_alerts : [];
      const first = triggered[0];
      const mgr = first
        ? `${first.manager_role || ''} ${first.manager_name || ''}`.trim()
        : '指定主管';
      const title = first ? first.title || res.description : res.description || '新異常推播';
      showPushToast(`推播已送達 ${mgr}`, title, 5000);
      await loadAlerts();
      loadDashboard();
    } catch (err) {
      showPushToast('模擬觸發失敗', err.message);
    }
  }

  // ---------------------------------------------------------------------------
  // Tab 4: Executive Report Generator
  // ---------------------------------------------------------------------------

  async function generateExecutiveReport() {
    const btn = $('#btn-generate-report');
    btn.disabled = true;
    btn.textContent = '⏳ 正在彙整戰情並生成報告…';

    try {
      const year = Number($('#rep-year').value);
      const quarter = Number($('#rep-quarter').value);
      const focus = $('#rep-focus-preset').value;

      const report = await apiFetch('/api/reports/generate', {
        method: 'POST',
        body: JSON.stringify({
          year,
          quarter,
          focus,
          session_id: state.sessionId,
        }),
      });
      state.currentReport = report;
      renderReportPreview(report);
      showPushToast('營運建議報告已生成', `已完成 ${report.period_label || `${year} Q${quarter}`} 結構化報告`);
    } catch (err) {
      showPushToast('報告生成失敗', err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = '📄 生成營運建議報告';
    }
  }

  function renderReportPreview(report) {
    const exportBar = $('#report-export-bar');
    const preview = $('#report-preview');
    const rid = report.report_id;

    if (rid) {
      const y = Number($('#rep-year')?.value) || state.year;
      const q = Number($('#rep-quarter')?.value) || state.quarter;
      const f = encodeURIComponent($('#rep-focus-preset')?.value || '綜合營運與異常診斷');
      $('#btn-dl-docx').href = `/api/reports/${encodeURIComponent(rid)}/download?fmt=docx&year=${y}&quarter=${q}&focus=${f}`;
      $('#btn-dl-md').href = `/api/reports/${encodeURIComponent(rid)}/download?fmt=md&year=${y}&quarter=${q}&focus=${f}`;
      exportBar.classList.remove('hidden');
    }

    const sectionsHtml = (report.sections || [])
      .map(
        (sec) => `
          <section class="report-section">
            <h3>${escHtml(sec.heading)}</h3>
            ${sec.body ? `<p>${escHtml(sec.body)}</p>` : ''}
            ${
              Array.isArray(sec.bullets) && sec.bullets.length
                ? `<ul>${sec.bullets.map((b) => `<li>${escHtml(b)}</li>`).join('')}</ul>`
                : ''
            }
          </section>
        `
      )
      .join('');

    const kpiTableHtml = buildDataTableHtml(report.kpi_table);

    preview.innerHTML = `
      <div class="report-header-box">
        <h2 class="report-title">${escHtml(report.title || '技嘉科技營運情蒐建議報告')}</h2>
        <div class="report-meta">
          期別：${escHtml(report.period_label || '')} · 生成時間：${escHtml(
            report.generated_at || ''
          )} · 引擎：${escHtml(report.mode || 'demo')}
        </div>
      </div>
      ${sectionsHtml}
      ${
        kpiTableHtml
          ? `<section class="report-section"><h3>關鍵營運指標總覽表</h3>${kpiTableHtml}</section>`
          : ''
      }
      ${
        report.disclaimer
          ? `<div class="report-disclaimer">${escHtml(report.disclaimer)}</div>`
          : ''
      }
    `;
  }

  // ---------------------------------------------------------------------------
  // Event Binding & Boot
  // ---------------------------------------------------------------------------

  function bindEvents() {
    // Bottom Navigation
    $$('.nav-item').forEach((btn) => {
      btn.addEventListener('click', () => switchTab(btn.dataset.tab));
    });

    // Dashboard controls
    $('#dash-year').addEventListener('change', (e) => {
      state.year = Number(e.target.value);
      loadDashboard();
    });
    $('#dash-quarter').addEventListener('change', (e) => {
      state.quarter = Number(e.target.value);
      loadDashboard();
    });
    $('#btn-refresh-dash').addEventListener('click', () => loadDashboard());
    $('#kpi-alerts-card').addEventListener('click', () => switchTab('alerts'));

    // Chat controls
    $$('.prompt-chip').forEach((chip) => {
      chip.addEventListener('click', () => sendChatMessage(chip.dataset.q, 'text'));
    });

    $('#chat-form').addEventListener('submit', (e) => {
      e.preventDefault();
      const input = $('#chat-input');
      const val = input.value.trim();
      if (!val) return;
      input.value = '';
      sendChatMessage(val, 'text');
    });

    $('#btn-clear-chat').addEventListener('click', async () => {
      try {
        await apiFetch(`/api/chat/${encodeURIComponent(state.sessionId)}`, { method: 'DELETE' });
      } catch (_) {
        // ignore
      }
      $('#chat-messages').innerHTML = `
        <div class="msg-row msg-assistant">
          <div class="msg-bubble">
            <div class="msg-body">對話上下文已清除，請開始新的提問！</div>
          </div>
        </div>
      `;
    });

    // Voice & Confirmation Card controls
    $('#btn-mic').addEventListener('click', startRealVoiceRecognition);
    $('#btn-mock-voice').addEventListener('click', triggerMockVoice);
    $('#btn-voice-confirm').addEventListener('click', () => {
      const text = $('#voice-confirm-input').value.trim();
      if (!text) return;
      closeVoiceConfirmCard();
      sendChatMessage(text, 'voice');
    });
    $('#btn-voice-retry').addEventListener('click', () => {
      if (state.lastVoiceSource === 'mic' && (window.SpeechRecognition || window.webkitSpeechRecognition)) {
        startRealVoiceRecognition();
      } else {
        triggerMockVoice();
      }
    });
    $('#btn-voice-cancel').addEventListener('click', closeVoiceConfirmCard);

    // Alerts controls
    $$('#manager-filter-bar .filter-chip').forEach((chip) => {
      chip.addEventListener('click', () => {
        $$('#manager-filter-bar .filter-chip').forEach((c) => c.classList.remove('active'));
        chip.classList.add('active');
        state.managerRole = chip.dataset.role || '';
        loadAlerts();
      });
    });

    $('#chk-include-acked').addEventListener('change', (e) => {
      state.includeAcked = e.target.checked;
      loadAlerts();
    });

    $('#btn-scan-alerts').addEventListener('click', async () => {
      try {
        const res = await apiFetch('/api/alerts/scan', {
          method: 'POST',
          body: JSON.stringify({ year: state.year, quarter: state.quarter }),
        });
        showPushToast(
          '即時掃描完成',
          `掃描 ${res.scanned_period || `${state.year} Q${state.quarter}`}：新增 ${
            (res.new_alerts || []).length
          } 筆，有效警示 ${res.total_active ?? '--'} 筆`
        );
        await loadAlerts();
      } catch (err) {
        showPushToast('掃描失敗', err.message);
      }
    });

    $('#btn-reset-demo').addEventListener('click', async () => {
      try {
        await apiFetch('/api/alerts/reset', { method: 'POST' });
        showPushToast('測試資料已重設', '已恢復 2026 Q4 基準營運資料與預設監控警示');
        await loadAlerts();
        loadDashboard();
      } catch (err) {
        showPushToast('重設失敗', err.message);
      }
    });

    $$('.sim-btn').forEach((btn) => {
      btn.addEventListener('click', () => triggerSimulateScenario(btn.dataset.scenario));
    });

    // Report controls
    $('#btn-generate-report').addEventListener('click', generateExecutiveReport);
    $('#btn-print-pdf').addEventListener('click', () => window.print());

    // Guide & Settings Modals (for public sharing & self-service)
    const openModal = (id) => {
      const el = $(`#${id}`);
      if (el) el.classList.remove('hidden');
    };
    const closeModal = (id) => {
      const el = $(`#${id}`);
      if (el) el.classList.add('hidden');
    };

    $('#btn-open-guide')?.addEventListener('click', () => openModal('modal-guide'));
    $('#btn-open-settings')?.addEventListener('click', () => {
      const keyInput = $('#input-custom-api-key');
      if (keyInput) keyInput.value = localStorage.getItem('eis_custom_gemini_key') || '';
      const urlInput = $('#input-share-url');
      if (urlInput) urlInput.value = window.location.href;
      openModal('modal-settings');
    });

    $$('[data-close-modal]').forEach((btn) => {
      btn.addEventListener('click', () => closeModal(btn.dataset.closeModal));
    });
    $$('.modal-backdrop').forEach((backdrop) => {
      backdrop.addEventListener('click', (e) => {
        if (e.target === backdrop) backdrop.classList.add('hidden');
      });
    });

    $('#btn-save-api-key')?.addEventListener('click', () => {
      const val = ($('#input-custom-api-key')?.value || '').trim();
      if (val) {
        localStorage.setItem('eis_custom_gemini_key', val);
        showPushToast('已儲存個人金鑰', '僅存於你的瀏覽器，查詢時會自動啟用 Gemini AI');
      } else {
        localStorage.removeItem('eis_custom_gemini_key');
        showPushToast('已切換為預設模式', '將使用系統預設設定或免費 Demo 模式');
      }
      closeModal('modal-settings');
      loadHealth();
    });

    $('#btn-clear-api-key')?.addEventListener('click', () => {
      localStorage.removeItem('eis_custom_gemini_key');
      if ($('#input-custom-api-key')) $('#input-custom-api-key').value = '';
      showPushToast('已清除個人金鑰', '系統將使用預設或免費 Demo 模式');
      loadHealth();
    });

    $('#btn-copy-url')?.addEventListener('click', async () => {
      const url = window.location.href;
      try {
        await navigator.clipboard.writeText(url);
        showPushToast('已複製網址', '可以直接貼給朋友、同學或審查官打開使用');
      } catch (_) {
        $('#input-share-url')?.select();
        document.execCommand('copy');
        showPushToast('已選取網址', '請按 Ctrl+C 複製連結');
      }
    });
  }

  document.addEventListener('DOMContentLoaded', () => {
    bindEvents();
    loadHealth();
    loadDashboard();
    loadAlerts();
  });
})();
