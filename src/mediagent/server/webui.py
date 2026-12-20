"""Self-contained, calm, visually-guided WebUI for Mediagent."""

from __future__ import annotations

WEBUI_HTML = """<!doctype html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Mediagent</title>
  <style>
    :root {
      --bg: #f4f5f7;
      --surface: #ffffff;
      --well: #eef0f4;
      --well-hover: #e5e8ef;
      --line: #e6e8ec;
      --ink: #17191c;
      --muted: #6b7280;
      --accent: #2563eb;
      --accent-soft: #eff6ff;
      --accent-hover: #1d4ed8;
      --ok: #10b981;
      --warn: #f59e0b;
      --err: #ef4444;
      --radius-lg: 16px;
      --radius-md: 12px;
      --radius-sm: 8px;
      --shadow-sm: 0 1px 2px rgba(15, 23, 42, 0.04);
      --shadow-md: 0 8px 24px rgba(15, 23, 42, 0.06);
    }
    * { box-sizing: border-box; }
    html, body { height: 100%; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", "Noto Sans TC", sans-serif;
      background: var(--bg);
      color: var(--ink);
      line-height: 1.45;
      -webkit-font-smoothing: antialiased;
    }

    /* App Shell */
    .shell {
      display: grid;
      grid-template-columns: 232px 1fr;
      min-height: 100vh;
    }
    .sidebar {
      background: var(--surface);
      border-right: 1px solid var(--line);
      padding: 22px 14px;
      display: flex;
      flex-direction: column;
      gap: 20px;
      position: sticky;
      top: 0;
      height: 100vh;
    }
    .brand {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 4px 10px;
    }
    .brand-left {
      display: flex;
      align-items: center;
      gap: 10px;
      font-weight: 650;
      font-size: 1rem;
      letter-spacing: -0.02em;
    }
    .brand-mark {
      width: 28px;
      height: 28px;
      border-radius: 8px;
      background: var(--ink);
      color: #fff;
      display: grid;
      place-items: center;
    }
    .dot {
      width: 8px;
      height: 8px;
      border-radius: 999px;
      display: inline-block;
      flex-shrink: 0;
    }
    .dot.ok { background: var(--ok); }
    .dot.warn { background: var(--warn); }
    .dot.err { background: var(--err); }
    .dot.idle { background: #cbd5e1; }

    .nav {
      display: flex;
      flex-direction: column;
      gap: 4px;
    }
    .nav-btn {
      display: flex;
      align-items: center;
      gap: 10px;
      width: 100%;
      border: none;
      background: transparent;
      color: var(--muted);
      padding: 10px 12px;
      border-radius: var(--radius-md);
      font: inherit;
      font-size: 0.92rem;
      font-weight: 500;
      cursor: pointer;
      transition: background 0.12s ease, color 0.12s ease;
    }
    .nav-btn:hover { background: var(--well); color: var(--ink); }
    .nav-btn.active { background: var(--accent-soft); color: var(--accent); font-weight: 600; }
    .nav-btn svg { width: 18px; height: 18px; flex-shrink: 0; }
    .nav-count {
      margin-left: auto;
      font-size: 0.76rem;
      font-variant-numeric: tabular-nums;
      padding: 1px 7px;
      border-radius: 999px;
      background: var(--well);
      color: var(--muted);
    }
    .nav-btn.active .nav-count { background: rgba(37, 99, 235, 0.12); color: var(--accent); }

    .sidebar-footer {
      margin-top: auto;
      padding-top: 12px;
      border-top: 1px solid var(--line);
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .meta-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 4px 10px;
      font-size: 0.78rem;
      color: var(--muted);
      font-variant-numeric: tabular-nums;
    }
    .setup-trigger {
      display: flex;
      align-items: center;
      gap: 9px;
      width: 100%;
      border: 1px solid var(--line);
      background: var(--surface);
      color: var(--ink);
      padding: 9px 12px;
      border-radius: var(--radius-md);
      font: inherit;
      font-size: 0.86rem;
      font-weight: 500;
      cursor: pointer;
    }
    .setup-trigger:hover { background: var(--well); }
    .setup-badge {
      margin-left: auto;
      width: 8px;
      height: 8px;
      border-radius: 999px;
      background: var(--accent);
      display: none;
    }
    .setup-trigger.needs-setup .setup-badge { display: inline-block; }

    /* Main Stage */
    .stage {
      padding: 32px 36px 56px;
      max-width: 920px;
      width: 100%;
      margin: 0 auto;
    }
    .view { display: none; }
    .view.active { display: block; }

    .stage-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 20px;
    }
    .stage-head h1 {
      margin: 0;
      font-size: 1.35rem;
      font-weight: 650;
      letter-spacing: -0.02em;
    }

    /* Command Intake Bar */
    .intake-box {
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: var(--radius-lg);
      padding: 8px 10px 8px 16px;
      box-shadow: var(--shadow-md);
      margin-bottom: 24px;
    }
    .intake-row {
      display: flex;
      align-items: center;
      gap: 10px;
    }
    .intake-row svg { width: 18px; height: 18px; color: var(--muted); flex-shrink: 0; }
    .intake-input {
      flex: 1;
      border: none;
      outline: none;
      background: transparent;
      font: inherit;
      font-size: 0.96rem;
      color: var(--ink);
      padding: 8px 0;
    }
    .intake-multi {
      display: none;
      width: 100%;
      border: none;
      outline: none;
      resize: vertical;
      min-height: 88px;
      background: transparent;
      font: inherit;
      font-size: 0.92rem;
      color: var(--ink);
      padding: 8px 0 4px;
    }
    .intake-box.multi .intake-input { display: none; }
    .intake-box.multi .intake-multi { display: block; }
    .intake-box.multi .intake-row { align-items: flex-start; padding-top: 4px; }

    /* Buttons & Inputs */
    .btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      border: none;
      background: var(--well);
      color: var(--ink);
      padding: 8px 14px;
      border-radius: var(--radius-sm);
      font: inherit;
      font-size: 0.86rem;
      font-weight: 550;
      cursor: pointer;
      transition: background 0.12s ease;
      white-space: nowrap;
    }
    .btn:hover { background: var(--well-hover); }
    .btn.primary { background: var(--accent); color: #fff; }
    .btn.primary:hover { background: var(--accent-hover); }
    .btn.ghost { background: transparent; color: var(--muted); padding: 6px 10px; }
    .btn.ghost:hover { background: var(--well); color: var(--ink); }
    .btn.icon-only { width: 32px; height: 32px; padding: 0; border-radius: 8px; }
    .btn.danger-icon:hover { background: #fee2e2; color: var(--err); }

    .field {
      border: 1px solid transparent;
      background: var(--well);
      color: var(--ink);
      border-radius: var(--radius-sm);
      padding: 8px 12px;
      font: inherit;
      font-size: 0.88rem;
      outline: none;
      transition: background 0.12s ease, border-color 0.12s ease;
    }
    .field:focus { background: var(--surface); border-color: var(--accent); }

    /* Segmented Filter */
    .seg {
      display: inline-flex;
      background: var(--well);
      padding: 3px;
      border-radius: 10px;
      gap: 2px;
    }
    .seg button {
      border: none;
      background: transparent;
      color: var(--muted);
      padding: 5px 11px;
      border-radius: 7px;
      font: inherit;
      font-size: 0.82rem;
      font-weight: 500;
      cursor: pointer;
    }
    .seg button.active {
      background: var(--surface);
      color: var(--ink);
      box-shadow: var(--shadow-sm);
    }

    /* Clean List Surface */
    .list-card {
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: var(--radius-lg);
      overflow: hidden;
      box-shadow: var(--shadow-sm);
    }
    .list-row {
      display: flex;
      align-items: center;
      gap: 14px;
      padding: 13px 18px;
      border-bottom: 1px solid var(--line);
    }
    .list-row:last-child { border-bottom: none; }
    .row-main { flex: 1; min-width: 0; }
    .row-title {
      font-size: 0.92rem;
      font-weight: 500;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .row-sub {
      font-size: 0.78rem;
      color: var(--muted);
      display: flex;
      align-items: center;
      gap: 8px;
      margin-top: 2px;
      font-variant-numeric: tabular-nums;
    }
    .row-actions { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }

    .tag-chip {
      font-size: 0.74rem;
      font-weight: 600;
      padding: 3px 8px;
      border-radius: 6px;
      background: var(--well);
      color: var(--muted);
      flex-shrink: 0;
    }
    .tag-chip.accent { background: var(--accent-soft); color: var(--accent); }
    .tag-chip.err { background: #fef2f2; color: var(--err); }

    /* Empty State */
    .empty {
      padding: 48px 20px;
      text-align: center;
      color: var(--muted);
      font-size: 0.9rem;
    }
    .empty svg { width: 32px; height: 32px; opacity: 0.35; margin-bottom: 10px; }

    /* Add Subscription Bar */
    .toolbar-card {
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: var(--radius-lg);
      padding: 14px 16px;
      margin-bottom: 16px;
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
      box-shadow: var(--shadow-sm);
    }
    .toolbar-card .grow { flex: 1; min-width: 160px; }

    /* Providers Grid */
    .provider-grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(250px, 1fr));
      gap: 12px;
    }
    .provider-tile {
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: var(--radius-lg);
      padding: 16px 18px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      box-shadow: var(--shadow-sm);
    }
    .provider-info { display: flex; align-items: center; gap: 12px; min-width: 0; }
    .provider-avatar {
      width: 38px;
      height: 38px;
      border-radius: 10px;
      background: var(--well);
      color: var(--ink);
      display: grid;
      place-items: center;
      font-weight: 700;
      font-size: 0.85rem;
      flex-shrink: 0;
    }
    .provider-name { font-weight: 600; font-size: 0.94rem; }
    .provider-state { display: flex; align-items: center; gap: 6px; font-size: 0.78rem; color: var(--muted); margin-top: 2px; }

    /* iOS-style Toggle Switch */
    .switch {
      position: relative;
      width: 42px;
      height: 24px;
      flex-shrink: 0;
    }
    .switch input { opacity: 0; width: 0; height: 0; }
    .slider {
      position: absolute;
      inset: 0;
      background: #d1d5db;
      border-radius: 999px;
      cursor: pointer;
      transition: background 0.16s ease;
    }
    .slider::before {
      content: "";
      position: absolute;
      width: 18px;
      height: 18px;
      left: 3px;
      top: 3px;
      background: #fff;
      border-radius: 999px;
      box-shadow: 0 1px 3px rgba(0,0,0,0.18);
      transition: transform 0.16s ease;
    }
    .switch input:checked + .slider { background: var(--accent); }
    .switch input:checked + .slider::before { transform: translateX(18px); }

    /* Setup Modal */
    .modal-backdrop {
      position: fixed;
      inset: 0;
      background: rgba(15, 23, 42, 0.36);
      backdrop-filter: blur(4px);
      display: none;
      place-items: center;
      z-index: 40;
      padding: 20px;
    }
    .modal-backdrop.open { display: grid; }
    .modal {
      background: var(--surface);
      border-radius: 20px;
      max-width: 520px;
      width: 100%;
      padding: 24px;
      box-shadow: 0 24px 48px rgba(15, 23, 42, 0.18);
    }
    .modal-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 18px;
    }
    .modal-head h2 { margin: 0; font-size: 1.15rem; }
    .check-pills {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin: 14px 0 20px;
    }
    .check-pill {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 8px 13px;
      border-radius: 999px;
      background: var(--well);
      font-size: 0.86rem;
      font-weight: 500;
      cursor: pointer;
      user-select: none;
    }
    .check-pill input { accent-color: var(--accent); }
    .storage-chips { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 14px; }

    /* Asset Library Grid & Filters */
    .filter-bar {
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: var(--radius-lg);
      padding: 12px 14px;
      margin-bottom: 14px;
      display: flex;
      flex-direction: column;
      gap: 10px;
      box-shadow: var(--shadow-sm);
    }
    .filter-row {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
    }
    .batch-bar {
      display: none;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
      background: var(--accent-soft);
      border: 1px solid rgba(37, 99, 235, 0.22);
      border-radius: var(--radius-md);
      padding: 10px 14px;
      margin-bottom: 14px;
    }
    .batch-bar.open { display: flex; }
    .asset-grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(172px, 1fr));
      gap: 14px;
    }
    .asset-card {
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: var(--radius-lg);
      overflow: hidden;
      cursor: pointer;
      transition: transform 0.12s ease, box-shadow 0.12s ease, border-color 0.12s ease;
      box-shadow: var(--shadow-sm);
      position: relative;
    }
    .asset-card:hover { box-shadow: var(--shadow-md); }
    .asset-card.selected { border-color: var(--accent); box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.18); }
    .asset-thumb-wrap {
      aspect-ratio: 1 / 1;
      background: var(--well);
      display: grid;
      place-items: center;
      position: relative;
      overflow: hidden;
    }
    .asset-thumb-wrap img {
      width: 100%;
      height: 100%;
      object-fit: cover;
      display: block;
    }
    .asset-fallback {
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 6px;
      color: var(--muted);
      font-size: 0.78rem;
    }
    .asset-fallback svg { width: 32px; height: 32px; opacity: 0.6; }
    .asset-badge {
      position: absolute;
      top: 8px;
      left: 8px;
      background: rgba(23, 25, 28, 0.72);
      color: #fff;
      font-size: 0.7rem;
      font-weight: 600;
      padding: 2px 7px;
      border-radius: 6px;
      backdrop-filter: blur(4px);
    }
    .asset-select-box {
      position: absolute;
      top: 8px;
      right: 8px;
      width: 22px;
      height: 22px;
      border-radius: 999px;
      background: rgba(255, 255, 255, 0.92);
      border: 1.5px solid #cbd5e1;
      display: none;
      place-items: center;
      font-size: 0.75rem;
      font-weight: 700;
      color: #fff;
    }
    .select-mode .asset-select-box { display: grid; }
    .asset-card.selected .asset-select-box { background: var(--accent); border-color: var(--accent); }
    .asset-card-foot { padding: 10px 12px; }
    .asset-card-name {
      font-size: 0.84rem;
      font-weight: 550;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .asset-card-meta {
      font-size: 0.74rem;
      color: var(--muted);
      margin-top: 2px;
      display: flex;
      justify-content: space-between;
      font-variant-numeric: tabular-nums;
    }
    .list-thumb {
      width: 44px;
      height: 44px;
      border-radius: 8px;
      background: var(--well);
      overflow: hidden;
      display: grid;
      place-items: center;
      flex-shrink: 0;
      color: var(--muted);
    }
    .list-thumb img { width: 100%; height: 100%; object-fit: cover; }
    .load-more-wrap { display: flex; justify-content: center; margin-top: 18px; }

    /* Lightbox */
    .lightbox {
      background: var(--surface);
      border-radius: 20px;
      max-width: 960px;
      width: 100%;
      max-height: 88vh;
      display: grid;
      grid-template-columns: 1fr 300px;
      overflow: hidden;
      box-shadow: 0 28px 64px rgba(15, 23, 42, 0.28);
    }
    .lightbox-stage {
      background: #121418;
      display: grid;
      place-items: center;
      position: relative;
      min-height: 360px;
      max-height: 88vh;
      padding: 20px;
    }
    .lightbox-stage img, .lightbox-stage video {
      max-width: 100%;
      max-height: 78vh;
      border-radius: 10px;
      object-fit: contain;
    }
    .lightbox-stage audio { width: min(360px, 90%); }
    .lightbox-nav {
      position: absolute;
      top: 50%;
      transform: translateY(-50%);
      width: 36px;
      height: 36px;
      border-radius: 999px;
      border: none;
      background: rgba(255, 255, 255, 0.16);
      color: #fff;
      font-size: 1.2rem;
      cursor: pointer;
    }
    .lightbox-nav:hover { background: rgba(255, 255, 255, 0.28); }
    .lightbox-nav.prev { left: 12px; }
    .lightbox-nav.next { right: 12px; }
    .lightbox-side {
      padding: 20px;
      display: flex;
      flex-direction: column;
      gap: 14px;
      overflow-y: auto;
      border-left: 1px solid var(--line);
    }
    .lb-tags { display: flex; flex-wrap: wrap; gap: 6px; }
    .lb-tag {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 3px 8px;
      border-radius: 999px;
      background: var(--well);
      font-size: 0.78rem;
    }
    .lb-tag button {
      border: none;
      background: transparent;
      color: var(--muted);
      cursor: pointer;
      padding: 0 2px;
      font-size: 0.82rem;
    }
    .lb-kv { font-size: 0.82rem; color: var(--muted); display: flex; flex-direction: column; gap: 4px; }
    .lb-actions { margin-top: auto; display: flex; flex-direction: column; gap: 8px; }
    @media (max-width: 780px) {
      .lightbox { grid-template-columns: 1fr; max-height: 92vh; overflow-y: auto; }
      .lightbox-stage { min-height: 260px; }
      .lightbox-side { border-left: none; border-top: 1px solid var(--line); }
    }

    /* Toast */
    .toast {
      position: fixed;
      left: 50%;
      bottom: 24px;
      transform: translateX(-50%);
      background: var(--ink);
      color: #fff;
      padding: 9px 16px;
      border-radius: 999px;
      font-size: 0.85rem;
      box-shadow: var(--shadow-md);
      display: none;
      z-index: 60;
    }

    @media (max-width: 780px) {
      .shell { grid-template-columns: 1fr; }
      .sidebar {
        position: static;
        height: auto;
        border-right: none;
        border-bottom: 1px solid var(--line);
        padding: 14px 16px;
        gap: 12px;
      }
      .nav { flex-direction: row; overflow-x: auto; }
      .nav-btn { width: auto; padding: 8px 12px; }
      .sidebar-footer { display: none; }
      .stage { padding: 20px 16px 40px; }
    }
  </style>
</head>
<body>
  <div class="shell">
    <aside class="sidebar">
      <div class="brand">
        <div class="brand-left">
          <span class="brand-mark">
            <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M12 3v12m0 0-4-4m4 4 4-4"/><path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>
            </svg>
          </span>
          <span>Mediagent</span>
        </div>
        <span class="dot idle" id="worker-dot" title="Worker 狀態"></span>
      </div>

      <nav class="nav" aria-label="主導覽">
        <button class="nav-btn active" data-view="queue" type="button">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>
          </svg>
          <span>下載佇列</span>
          <span class="nav-count" id="count-queue">0</span>
        </button>
        <button class="nav-btn" data-view="subscriptions" type="button">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
            <path d="M4 11a9 9 0 0 1 9 9"/><path d="M4 4a16 16 0 0 1 16 16"/><circle cx="5" cy="19" r="1"/>
          </svg>
          <span>追蹤訂閱</span>
          <span class="nav-count" id="count-subs">0</span>
        </button>
        <button class="nav-btn" data-view="library" type="button">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
            <rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m21 15-5-5L5 21"/>
          </svg>
          <span>媒體庫</span>
        </button>
        <button class="nav-btn" data-view="providers" type="button">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
            <line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="2" y1="14" x2="6" y2="14"/><line x1="10" y1="8" x2="14" y2="8"/><line x1="18" y1="16" x2="22" y2="16"/>
          </svg>
          <span>來源模組</span>
        </button>
      </nav>

      <div class="sidebar-footer">
        <div class="meta-row">
          <span id="worker-label">待機中</span>
          <span id="policy-label">16 GB</span>
        </div>
        <button class="setup-trigger" id="open-setup-btn" type="button">
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
            <circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.6.85 1 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>
          </svg>
          <span>快速設定</span>
          <span class="setup-badge"></span>
        </button>
        <button class="setup-trigger" id="logout-btn" type="button" style="display:none; margin-top:6px;">
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
            <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/>
          </svg>
          <span>登出</span>
        </button>
      </div>
    </aside>

    <main class="stage">
      <!-- Queue View -->
      <section class="view active" id="view-queue">
        <div class="intake-box" id="intake-box">
          <div class="intake-row">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/>
              <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>
            </svg>
            <input class="intake-input" id="submit-single" type="text" placeholder="貼上網址" />
            <textarea class="intake-multi" id="submit-multi" placeholder="每行一個網址"></textarea>
            <button class="btn ghost" id="toggle-multi-btn" type="button">多筆</button>
            <button class="btn primary" id="submit-jobs-btn" type="button">加入</button>
          </div>
        </div>

        <div class="stage-head">
          <h1>下載佇列</h1>
          <div class="seg" id="job-filter-seg">
            <button class="active" data-status="" type="button">全部</button>
            <button data-status="pending" type="button">等待中</button>
            <button data-status="succeeded" type="button">完成</button>
            <button data-status="failed" type="button">失敗</button>
          </div>
        </div>
        <div class="list-card" id="jobs-list"></div>
      </section>

      <!-- Subscriptions View -->
      <section class="view" id="view-subscriptions">
        <div class="stage-head">
          <h1>追蹤訂閱</h1>
        </div>
        <div class="toolbar-card">
          <select class="field" id="sub-provider">
            <option value="instagram">Instagram</option>
            <option value="jmcomic">JMComic</option>
          </select>
          <select class="field" id="sub-kind">
            <option value="account">帳號</option>
            <option value="comic">作品</option>
            <option value="favorites">收藏</option>
          </select>
          <input class="field grow" id="sub-target" type="text" placeholder="@帳號或編號" />
          <select class="field" id="sub-interval">
            <option value="1800">30 分鐘</option>
            <option value="3600" selected>1 小時</option>
            <option value="21600">6 小時</option>
            <option value="86400">24 小時</option>
          </select>
          <button class="btn primary" id="add-sub-btn" type="button">新增</button>
        </div>
        <div class="list-card" id="subs-list"></div>
      </section>

      <!-- Library View -->
      <section class="view" id="view-library">
        <div class="stage-head">
          <div style="display:flex; align-items:center; gap:10px;">
            <h1>媒體庫</h1>
            <span class="tag-chip" id="asset-total-chip">0</span>
          </div>
          <div style="display:flex; align-items:center; gap:8px;">
            <button class="btn" id="toggle-select-btn" type="button">多選</button>
            <div class="seg" id="asset-layout-seg">
              <button class="active" data-layout="grid" type="button">網格</button>
              <button data-layout="list" type="button">清單</button>
            </div>
          </div>
        </div>

        <div class="filter-bar">
          <div class="filter-row">
            <input class="field" style="flex:1; min-width:160px;" id="asset-query" type="text" placeholder="搜尋檔名或標籤" />
            <select class="field" id="asset-platform-filter">
              <option value="">全部來源</option>
            </select>
            <select class="field" id="asset-sort">
              <option value="newest">最新</option>
              <option value="oldest">最舊</option>
              <option value="largest">最大</option>
              <option value="name">檔名</option>
            </select>
            <button class="btn" id="refresh-assets-btn" type="button">搜尋</button>
          </div>
          <div class="filter-row" style="justify-content:space-between;">
            <div class="seg" id="asset-type-seg">
              <button class="active" data-type="" type="button">全部</button>
              <button data-type="image" type="button">圖片</button>
              <button data-type="video" type="button">影片</button>
              <button data-type="comic" type="button">漫畫</button>
              <button data-type="audio" type="button">音訊</button>
            </div>
            <div class="seg" id="asset-filter-seg">
              <button class="active" data-state="active" type="button">現存</button>
              <button data-state="removed" type="button">已移除</button>
            </div>
          </div>
        </div>

        <div class="batch-bar" id="batch-bar">
          <strong id="batch-count" style="font-size:0.86rem;">已選 0 筆</strong>
          <input class="field" id="batch-tag-input" type="text" placeholder="輸入標籤" style="width:140px; background:#fff;" />
          <button class="btn primary" id="batch-tag-btn" type="button">加標籤</button>
          <button class="btn danger-icon" id="batch-remove-btn" type="button">移除</button>
          <button class="btn ghost" id="batch-clear-btn" type="button" style="margin-left:auto;">取消</button>
        </div>

        <div id="assets-container"></div>
        <div class="load-more-wrap" id="assets-load-more-wrap" style="display:none;">
          <button class="btn" id="assets-load-more-btn" type="button">載入更多</button>
        </div>
      </section>

      <!-- Providers View -->
      <section class="view" id="view-providers">
        <div class="stage-head">
          <h1>來源模組</h1>
        </div>
        <div class="provider-grid" id="providers-grid"></div>
      </section>
    </main>
  </div>

  <!-- Auth Modal -->
  <div class="modal-backdrop" id="auth-modal">
    <div class="modal" role="dialog" aria-modal="true" aria-label="存取驗證" style="max-width:360px;">
      <div class="modal-head">
        <h2>存取驗證</h2>
      </div>
      <div style="display:flex; flex-direction:column; gap:12px;">
        <input class="field" id="auth-token-input" type="password" placeholder="輸入存取權杖" autocomplete="current-password" />
        <button class="btn primary" id="auth-submit-btn" type="button">登入</button>
      </div>
    </div>
  </div>

  <!-- Setup Modal -->
  <div class="modal-backdrop" id="setup-modal">
    <div class="modal" role="dialog" aria-modal="true" aria-label="快速設定">
      <div class="modal-head">
        <h2>快速設定</h2>
        <button class="btn icon-only ghost" id="close-setup-btn" type="button" aria-label="關閉">✕</button>
      </div>
      <div class="storage-chips" id="setup-storage-chips"></div>
      <div class="check-pills" id="setup-provider-pills"></div>
      <div style="display:flex; justify-content:flex-end; gap:8px;">
        <button class="btn" id="cancel-setup-btn" type="button">稍後</button>
        <button class="btn primary" id="complete-setup-btn" type="button">完成設定</button>
      </div>
    </div>
  </div>

  <!-- Asset Lightbox -->
  <div class="modal-backdrop" id="asset-lightbox">
    <div class="lightbox" role="dialog" aria-modal="true" aria-label="資產預覽">
      <div class="lightbox-stage">
        <button class="lightbox-nav prev" id="lb-prev-btn" type="button" aria-label="上一筆">‹</button>
        <div id="lb-media-slot" style="width:100%; display:grid; place-items:center;"></div>
        <button class="lightbox-nav next" id="lb-next-btn" type="button" aria-label="下一筆">›</button>
      </div>
      <div class="lightbox-side">
        <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:8px;">
          <div id="lb-title" style="font-weight:650; font-size:0.95rem; word-break:break-all;"></div>
          <button class="btn icon-only ghost" id="lb-close-btn" type="button" aria-label="關閉">✕</button>
        </div>
        <div class="lb-kv" id="lb-meta"></div>
        <div>
          <div class="lb-tags" id="lb-tags"></div>
          <div style="display:flex; gap:6px; margin-top:8px;">
            <input class="field" id="lb-tag-input" type="text" placeholder="新增標籤" style="flex:1;" />
            <button class="btn" id="lb-tag-add-btn" type="button">加入</button>
          </div>
        </div>
        <div class="lb-actions" id="lb-actions"></div>
      </div>
    </div>
  </div>

  <div class="toast" id="toast"></div>

  <script>
    const state = {
      jobStatus: "",
      multiMode: false,
      assetState: "active",
      assetType: "",
      assetPlatform: "",
      assetSort: "newest",
      assetLayout: "grid",
      assetOffset: 0,
      assetHasMore: false,
      assets: [],
      selectMode: false,
      selectedIds: new Set(),
      lightboxIndex: -1,
    };

    function formatBytes(n) {
      const b = Number(n || 0);
      if (!b) return "—";
      if (b < 1024) return `${b} B`;
      if (b < 1024 ** 2) return `${(b / 1024).toFixed(1)} KB`;
      if (b < 1024 ** 3) return `${(b / (1024 ** 2)).toFixed(1)} MB`;
      return `${(b / (1024 ** 3)).toFixed(2)} GB`;
    }

    function typeLabel(t) {
      return { image: "圖片", video: "影片", comic: "漫畫", audio: "音訊" }[t] || "檔案";
    }

    function typeSvg(t) {
      if (t === "video") return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><polygon points="5 3 19 12 5 21 5 3"/></svg>`;
      if (t === "comic") return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>`;
      if (t === "audio") return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>`;
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m21 15-5-5L5 21"/></svg>`;
    }

    function toast(msg) {
      const el = document.getElementById("toast");
      el.textContent = msg;
      el.style.display = "block";
      clearTimeout(toast._t);
      toast._t = setTimeout(() => { el.style.display = "none"; }, 2600);
    }

    const authModal = document.getElementById("auth-modal");
    const authInput = document.getElementById("auth-token-input");
    const logoutBtn = document.getElementById("logout-btn");
    let pollTimer = null;

    function openAuthModal() {
      authModal.classList.add("open");
      setTimeout(() => authInput.focus(), 50);
    }

    async function api(path, opts = {}) {
      const res = await fetch(path, {
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
        ...opts,
      });
      const data = await res.json().catch(() => ({}));
      if (res.status === 401 && path !== "/api/auth/session") {
        openAuthModal();
      }
      if (!res.ok) {
        const msg = (data.detail && (data.detail.message || data.detail.code)) || res.statusText;
        throw new Error(msg);
      }
      return data;
    }

    function esc(s) {
      return String(s ?? "").replace(/[&<>"']/g, c => (
        { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
      ));
    }

    function detectBadge(url) {
      const u = String(url || "").toLowerCase();
      if (u.includes("instagram.com")) return "IG";
      if (u.includes("x.com") || u.includes("twitter.com")) return "X";
      if (u.includes("pixiv.net")) return "Pixiv";
      if (u.includes("reddit.com")) return "Reddit";
      if (u.includes("18comic") || u.includes("jmcomic")) return "JM";
      if (u.includes("nhentai")) return "NH";
      if (u.includes("pornhub")) return "PH";
      return "URL";
    }

    function switchView(name) {
      document.querySelectorAll(".nav-btn").forEach(b => b.classList.toggle("active", b.dataset.view === name));
      document.querySelectorAll(".view").forEach(v => v.classList.toggle("active", v.id === `view-${name}`));
    }
    document.querySelectorAll(".nav-btn").forEach(btn => {
      btn.addEventListener("click", () => switchView(btn.dataset.view));
    });

    const setupModal = document.getElementById("setup-modal");
    document.getElementById("open-setup-btn").addEventListener("click", () => setupModal.classList.add("open"));
    document.getElementById("close-setup-btn").addEventListener("click", () => setupModal.classList.remove("open"));
    document.getElementById("cancel-setup-btn").addEventListener("click", () => setupModal.classList.remove("open"));

    document.getElementById("toggle-multi-btn").addEventListener("click", () => {
      state.multiMode = !state.multiMode;
      document.getElementById("intake-box").classList.toggle("multi", state.multiMode);
      document.getElementById("toggle-multi-btn").textContent = state.multiMode ? "單筆" : "多筆";
    });

    async function loadHealth() {
      const h = await api("/api/health");
      logoutBtn.style.display = (h.auth_required && h.authenticated) ? "" : "none";
      const dot = document.getElementById("worker-dot");
      dot.className = `dot ${h.worker_running ? "ok" : "warn"}`;
      document.getElementById("worker-label").textContent = h.worker_running ? "運行中" : "待機中";
      const gib = Math.round(h.download_policy.video_max_bytes / (1024 ** 3));
      document.getElementById("policy-label").textContent = `${gib} GB`;
      document.getElementById("count-queue").textContent = h.jobs.pending + h.jobs.running;
      document.getElementById("count-subs").textContent = h.subscriptions;
      document.getElementById("open-setup-btn").classList.toggle("needs-setup", !h.setup.completed);

      document.getElementById("setup-storage-chips").innerHTML = `
        <span class="tag-chip ${h.setup.data_dir_writable ? "accent" : "err"}">${h.setup.data_dir_writable ? "✓" : "✕"} data</span>
        <span class="tag-chip ${h.setup.library_dir_writable ? "accent" : "err"}">${h.setup.library_dir_writable ? "✓" : "✕"} library</span>
        <span class="tag-chip">v${esc(h.schema_version)}</span>
      `;
      return h;
    }

    async function loadJobs() {
      const qs = state.jobStatus ? `?status=${encodeURIComponent(state.jobStatus)}` : "";
      const data = await api(`/api/jobs${qs}`);
      const el = document.getElementById("jobs-list");
      if (!data.jobs.length) {
        el.innerHTML = `
          <div class="empty">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
            <div>目前沒有任務</div>
          </div>`;
        return;
      }
      el.innerHTML = data.jobs.map(j => {
        const dotCls = j.status === "succeeded" ? "ok" : (j.status === "failed" ? "err" : (j.status === "cancelled" ? "idle" : "warn"));
        const sum = (j.result && j.result.summary) || {};
        const fileCount = Number(sum.files_downloaded || 0) + Number(sum.files_deduplicated || 0);
        const sub = j.error_message
          ? `<span style="color:var(--err);">${esc(j.error_message)}</span>`
          : (fileCount > 0
              ? `已入庫 ${fileCount} 個檔案`
              : (j.asset_ids.length ? `已入庫 ${j.asset_ids.length} 筆` : `嘗試 ${j.attempts}/${j.max_attempts}`));
        return `
          <div class="list-row">
            <span class="dot ${dotCls}"></span>
            <span class="tag-chip">${detectBadge(j.input_url)}</span>
            <div class="row-main">
              <div class="row-title">${esc(j.input_url)}</div>
              <div class="row-sub">${sub}</div>
            </div>
            <div class="row-actions">
              ${j.status !== "running" ? `<button class="btn icon-only" title="重試" data-retry="${esc(j.id)}">↻</button>` : ""}
              ${(j.status === "pending" || j.status === "running") ? `<button class="btn icon-only danger-icon" title="取消" data-cancel="${esc(j.id)}">✕</button>` : ""}
            </div>
          </div>`;
      }).join("");
      el.querySelectorAll("[data-retry]").forEach(b => b.addEventListener("click", async () => {
        await api(`/api/jobs/${b.dataset.retry}/retry`, { method: "POST" });
        toast("已重新排程");
        await refreshAll();
      }));
      el.querySelectorAll("[data-cancel]").forEach(b => b.addEventListener("click", async () => {
        await api(`/api/jobs/${b.dataset.cancel}/cancel`, { method: "POST" });
        toast("已取消");
        await refreshAll();
      }));
    }

    async function loadSubscriptions() {
      const data = await api("/api/subscriptions");
      const el = document.getElementById("subs-list");
      if (!data.subscriptions.length) {
        el.innerHTML = `
          <div class="empty">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M4 11a9 9 0 0 1 9 9"/><path d="M4 4a16 16 0 0 1 16 16"/><circle cx="5" cy="19" r="1"/></svg>
            <div>尚未建立訂閱</div>
          </div>`;
        return;
      }
      el.innerHTML = data.subscriptions.map(s => `
        <div class="list-row">
          <span class="dot ${s.enabled ? "ok" : "idle"}"></span>
          <span class="tag-chip accent">${esc(s.provider === "instagram" ? "IG" : "JM")}</span>
          <div class="row-main">
            <div class="row-title">${esc(s.display_name || s.target_id)}</div>
            <div class="row-sub">
              <span>${esc(s.target_kind)}</span>
              <span>每 ${Math.round(s.interval_seconds / 60)} 分</span>
              <span>${esc(s.last_status || "未執行")}</span>
            </div>
          </div>
          <div class="row-actions">
            <button class="btn icon-only" title="立即執行" data-run-sub="${esc(s.id)}">▶</button>
            <label class="switch" title="啟用／暫停">
              <input type="checkbox" data-toggle-sub="${esc(s.id)}" ${s.enabled ? "checked" : ""} />
              <span class="slider"></span>
            </label>
            <button class="btn icon-only danger-icon" title="刪除" data-del-sub="${esc(s.id)}">✕</button>
          </div>
        </div>
      `).join("");
      el.querySelectorAll("[data-run-sub]").forEach(b => b.addEventListener("click", async () => {
        try {
          await api(`/api/subscriptions/${b.dataset.runSub}/run`, { method: "POST" });
          toast("已觸發同步");
        } catch (e) { toast(e.message); }
        await loadSubscriptions();
      }));
      el.querySelectorAll("[data-toggle-sub]").forEach(cb => cb.addEventListener("change", async () => {
        await api(`/api/subscriptions/${cb.dataset.toggleSub}`, {
          method: "PATCH",
          body: JSON.stringify({ enabled: cb.checked }),
        });
        toast(cb.checked ? "已啟用" : "已暫停");
        await loadSubscriptions();
      }));
      el.querySelectorAll("[data-del-sub]").forEach(b => b.addEventListener("click", async () => {
        await api(`/api/subscriptions/${b.dataset.delSub}`, { method: "DELETE" });
        toast("已刪除訂閱");
        await refreshAll();
      }));
    }

    async function loadProviders() {
      const data = await api("/api/providers");
      const grid = document.getElementById("providers-grid");
      grid.innerHTML = data.providers.map(p => `
        <div class="provider-tile">
          <div class="provider-info">
            <div class="provider-avatar">${esc(p.display_name.slice(0, 2).toUpperCase())}</div>
            <div>
              <div class="provider-name">${esc(p.display_name)}</div>
              <div class="provider-state">
                <span class="dot ${p.dependencies_available ? "ok" : "warn"}"></span>
                <span>${p.dependencies_available ? "就緒" : "缺套件"}</span>
              </div>
            </div>
          </div>
          <label class="switch">
            <input type="checkbox" data-toggle-provider="${esc(p.provider_id)}" ${p.enabled ? "checked" : ""} />
            <span class="slider"></span>
          </label>
        </div>
      `).join("");
      grid.querySelectorAll("[data-toggle-provider]").forEach(cb => cb.addEventListener("change", async () => {
        await api(`/api/providers/${cb.dataset.toggleProvider}`, {
          method: "PATCH",
          body: JSON.stringify({ enabled: cb.checked }),
        });
        toast(cb.checked ? "已開啟模組" : "已停用模組");
        await loadProviders();
      }));

      document.getElementById("setup-provider-pills").innerHTML = data.providers.map(p => `
        <label class="check-pill">
          <input type="checkbox" class="wizard-provider-cb" value="${esc(p.provider_id)}" ${p.enabled ? "checked" : ""} />
          <span>${esc(p.display_name)}</span>
        </label>
      `).join("");
    }

    function updateBatchBar() {
      const bar = document.getElementById("batch-bar");
      const n = state.selectedIds.size;
      document.getElementById("batch-count").textContent = `已選 ${n} 筆`;
      bar.classList.toggle("open", state.selectMode && n > 0);
      document.getElementById("toggle-select-btn").classList.toggle("primary", state.selectMode);
    }

    function renderAssets() {
      const container = document.getElementById("assets-container");
      const items = state.assets;
      if (!items.length) {
        container.innerHTML = `
          <div class="list-card">
            <div class="empty">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m21 15-5-5L5 21"/></svg>
              <div>尚無符合的項目</div>
            </div>
          </div>`;
        return;
      }

      if (state.assetLayout === "grid") {
        container.innerHTML = `<div class="asset-grid ${state.selectMode ? "select-mode" : ""}">${items.map((a, idx) => {
          const itemKey = a.item_key || a.asset_id;
          const sel = state.selectedIds.has(itemKey);
          const badge = a.media_type !== "image" ? `<span class="asset-badge">${typeLabel(a.media_type)}</span>` : "";
          const thumbHtml = a.thumbnail_url
            ? `<img loading="lazy" src="${esc(a.thumbnail_url)}" alt="" onerror="this.style.display='none'; this.nextElementSibling.style.display='flex';" />
               <div class="asset-fallback" style="display:none;">${typeSvg(a.media_type)}<span>${typeLabel(a.media_type)}</span></div>`
            : `<div class="asset-fallback">${typeSvg(a.media_type)}<span>${typeLabel(a.media_type)}</span></div>`;
          return `
            <div class="asset-card ${sel ? "selected" : ""}" data-asset-idx="${idx}" data-item-key="${esc(itemKey)}">
              <div class="asset-thumb-wrap">
                ${thumbHtml}
                ${badge}
                <span class="asset-select-box">${sel ? "✓" : ""}</span>
              </div>
              <div class="asset-card-foot">
                <div class="asset-card-name" title="${esc(a.filename)}">${esc(a.filename)}</div>
              </div>
            </div>`;
        }).join("")}</div>`;
      } else {
        container.innerHTML = `<div class="list-card">${items.map((a, idx) => {
          const itemKey = a.item_key || a.asset_id;
          const sel = state.selectedIds.has(itemKey);
          const thumbHtml = a.thumbnail_url
            ? `<img loading="lazy" src="${esc(a.thumbnail_url)}" alt="" onerror="this.remove();" />`
            : typeSvg(a.media_type);
          return `
            <div class="list-row" data-asset-idx="${idx}" data-item-key="${esc(itemKey)}" style="cursor:pointer;">
              ${state.selectMode ? `<input type="checkbox" ${sel ? "checked" : ""} />` : ""}
              <div class="list-thumb">${thumbHtml}</div>
              <div class="row-main">
                <div class="row-title">${esc(a.filename)}</div>
                <div class="row-sub">
                  <span>${typeLabel(a.media_type)}</span>
                  <span>${esc(a.platform)}</span>
                  <span>${formatBytes(a.size_bytes)}</span>
                  ${a.tags.length ? `<span>${esc(a.tags.slice(0, 3).join(" · "))}</span>` : ""}
                </div>
              </div>
              <div class="row-actions">
                ${a.lifecycle_state === "removed"
                  ? `<button class="btn" data-quick-restore="${esc(a.asset_id)}" data-entry-id="${esc(a.media_type === "comic" ? "" : (a.entry_id || ""))}">還原</button>`
                  : `<button class="btn danger-icon" data-quick-remove="${esc(a.asset_id)}" data-entry-id="${esc(a.media_type === "comic" ? "" : (a.entry_id || ""))}">移除</button>`
                }
              </div>
            </div>`;
        }).join("")}</div>`;
      }

      container.querySelectorAll("[data-asset-idx]").forEach(el => {
        el.addEventListener("click", ev => {
          if (ev.target.closest("[data-quick-remove]") || ev.target.closest("[data-quick-restore]")) return;
          const idx = Number(el.dataset.assetIdx);
          const key = el.dataset.itemKey;
          if (state.selectMode) {
            if (state.selectedIds.has(key)) state.selectedIds.delete(key);
            else state.selectedIds.add(key);
            updateBatchBar();
            renderAssets();
          } else {
            openLightbox(idx);
          }
        });
      });

      container.querySelectorAll("[data-quick-remove]").forEach(b => b.addEventListener("click", async ev => {
        ev.stopPropagation();
        if (!confirm("確定移除此檔案？之後不會重複抓回。")) return;
        const body = { reason: "webui_remove" };
        if (b.dataset.entryId) body.entry_id = b.dataset.entryId;
        await api(`/api/assets/${b.dataset.quickRemove}/remove`, {
          method: "POST",
          body: JSON.stringify(body),
        });
        toast("已移除");
        await loadAssets(false);
      }));
      container.querySelectorAll("[data-quick-restore]").forEach(b => b.addEventListener("click", async ev => {
        ev.stopPropagation();
        const opts = b.dataset.entryId
          ? { method: "POST", body: JSON.stringify({ entry_id: b.dataset.entryId }) }
          : { method: "POST" };
        await api(`/api/assets/${b.dataset.quickRestore}/restore`, opts);
        toast("已還原");
        await loadAssets(false);
      }));
    }

    async function loadAssets(append = false) {
      if (!append) state.assetOffset = 0;
      const q = document.getElementById("asset-query").value.trim();
      const qs = new URLSearchParams({
        state: state.assetState,
        sort: state.assetSort,
        limit: "48",
        offset: String(state.assetOffset),
      });
      if (q) qs.set("query", q);
      if (state.assetType) qs.set("media_type", state.assetType);
      if (state.assetPlatform) qs.set("platform", state.assetPlatform);
      const data = await api(`/api/assets?${qs.toString()}`);

      const pfSelect = document.getElementById("asset-platform-filter");
      const currentPf = state.assetPlatform;
      const platforms = (data.facets && data.facets.platforms) || [];
      pfSelect.innerHTML = `<option value="">全部來源</option>` + platforms.map(
        p => `<option value="${esc(p)}" ${p === currentPf ? "selected" : ""}>${esc(p)}</option>`
      ).join("");

      state.assets = append ? state.assets.concat(data.assets || []) : (data.assets || []);
      state.assetOffset = state.assets.length;
      state.assetHasMore = Boolean(data.has_more);
      document.getElementById("asset-total-chip").textContent = String(data.total ?? state.assets.length);
      document.getElementById("assets-load-more-wrap").style.display = state.assetHasMore ? "flex" : "none";
      renderAssets();
    }

    function openLightbox(idx) {
      if (idx < 0 || idx >= state.assets.length) return;
      state.lightboxIndex = idx;
      const a = state.assets[idx];
      const slot = document.getElementById("lb-media-slot");
      if (a.lifecycle_state === "removed") {
        slot.innerHTML = `<div class="asset-fallback" style="color:#cbd5e1;">${typeSvg(a.media_type)}<span>已移除</span></div>`;
      } else if (a.preview_kind === "image" && a.media_url) {
        slot.innerHTML = `<img src="${esc(a.media_url)}" alt="${esc(a.filename)}" />`;
      } else if (a.preview_kind === "video" && a.media_url) {
        slot.innerHTML = `<video controls playsinline src="${esc(a.media_url)}"></video>`;
      } else if (a.preview_kind === "audio" && a.media_url) {
        slot.innerHTML = `<div style="display:flex;flex-direction:column;align-items:center;gap:14px;width:100%;color:#cbd5e1;">${typeSvg("audio")}<audio controls src="${esc(a.media_url)}"></audio></div>`;
      } else if (a.preview_kind === "comic") {
        slot.innerHTML = a.thumbnail_url
          ? `<div style="display:flex;flex-direction:column;align-items:center;gap:10px;"><img src="${esc(a.thumbnail_url)}" alt="" onerror="this.remove();" /><span class="tag-chip">漫畫封面 (.cbz)</span></div>`
          : `<div class="asset-fallback" style="color:#cbd5e1;">${typeSvg("comic")}<span>漫畫封存 (.cbz)</span></div>`;
      } else {
        slot.innerHTML = `<div class="asset-fallback" style="color:#cbd5e1;">${typeSvg(a.media_type)}<span>此格式不支援線上預覽</span></div>`;
      }

      document.getElementById("lb-title").textContent = a.filename;
      document.getElementById("lb-meta").innerHTML = `
        <div>類型：${typeLabel(a.media_type)} · 來源：${esc(a.platform)}</div>
        <div>大小：${formatBytes(a.size_bytes)}</div>
        ${a.author_name ? `<div>作者：${esc(a.author_name)}</div>` : ""}
        ${a.source_url ? `<div><a href="${esc(a.source_url)}" target="_blank" rel="noreferrer" style="color:var(--accent);">開啟原始連結</a></div>` : ""}
      `;

      const curKey = a.item_key || a.asset_id;
      const tagsEl = document.getElementById("lb-tags");
      tagsEl.innerHTML = (a.tags || []).map(t => `
        <span class="lb-tag">${esc(t)}<button type="button" data-rm-tag="${esc(t)}">×</button></span>
      `).join("") || `<span style="font-size:0.8rem; color:var(--muted);">尚無標籤</span>`;
      tagsEl.querySelectorAll("[data-rm-tag]").forEach(btn => btn.addEventListener("click", async () => {
        await api(`/api/assets/${a.asset_id}/tags`, {
          method: "PATCH",
          body: JSON.stringify({ remove: [btn.dataset.rmTag] }),
        });
        toast("已移除標籤");
        await loadAssets(false);
        const nextIdx = state.assets.findIndex(item => (item.item_key || item.asset_id) === curKey);
        if (nextIdx >= 0) openLightbox(nextIdx);
      }));

      const dlHref = a.media_url ? `${a.media_url}${a.media_url.includes("?") ? "&" : "?"}download=1` : "";
      const actionsEl = document.getElementById("lb-actions");
      actionsEl.innerHTML = `
        ${dlHref ? `<a class="btn" href="${esc(dlHref)}" style="text-decoration:none;">下載原檔</a>` : ""}
        ${a.lifecycle_state === "removed"
          ? `<button class="btn primary" id="lb-restore-btn" type="button">還原</button>`
          : `<button class="btn danger-icon" id="lb-remove-btn" type="button">移除</button>`
        }
      `;
      const targetEntryId = a.media_type === "comic" ? "" : (a.entry_id || "");
      const rmBtn = document.getElementById("lb-remove-btn");
      if (rmBtn) rmBtn.addEventListener("click", async () => {
        if (!confirm("確定移除此檔案？之後不會重複抓回。")) return;
        const body = { reason: "webui_remove" };
        if (targetEntryId) body.entry_id = targetEntryId;
        await api(`/api/assets/${a.asset_id}/remove`, {
          method: "POST",
          body: JSON.stringify(body),
        });
        closeLightbox();
        toast("已移除");
        await loadAssets(false);
      });
      const rstBtn = document.getElementById("lb-restore-btn");
      if (rstBtn) rstBtn.addEventListener("click", async () => {
        const opts = targetEntryId
          ? { method: "POST", body: JSON.stringify({ entry_id: targetEntryId }) }
          : { method: "POST" };
        await api(`/api/assets/${a.asset_id}/restore`, opts);
        closeLightbox();
        toast("已還原");
        await loadAssets(false);
      });

      document.getElementById("asset-lightbox").classList.add("open");
    }

    function closeLightbox() {
      document.getElementById("asset-lightbox").classList.remove("open");
      document.getElementById("lb-media-slot").innerHTML = "";
      state.lightboxIndex = -1;
    }

    document.getElementById("lb-close-btn").addEventListener("click", closeLightbox);
    document.getElementById("asset-lightbox").addEventListener("click", ev => {
      if (ev.target.id === "asset-lightbox") closeLightbox();
    });
    document.getElementById("lb-prev-btn").addEventListener("click", () => {
      if (state.lightboxIndex > 0) openLightbox(state.lightboxIndex - 1);
    });
    document.getElementById("lb-next-btn").addEventListener("click", () => {
      if (state.lightboxIndex >= 0 && state.lightboxIndex < state.assets.length - 1) openLightbox(state.lightboxIndex + 1);
    });
    document.addEventListener("keydown", ev => {
      if (state.lightboxIndex < 0) return;
      if (ev.key === "Escape") closeLightbox();
      if (ev.key === "ArrowLeft" && state.lightboxIndex > 0) openLightbox(state.lightboxIndex - 1);
      if (ev.key === "ArrowRight" && state.lightboxIndex < state.assets.length - 1) openLightbox(state.lightboxIndex + 1);
    });

    async function addLightboxTag() {
      if (state.lightboxIndex < 0) return;
      const input = document.getElementById("lb-tag-input");
      const val = input.value.trim();
      if (!val) return;
      const a = state.assets[state.lightboxIndex];
      const curKey = a.item_key || a.asset_id;
      await api(`/api/assets/${a.asset_id}/tags`, {
        method: "PATCH",
        body: JSON.stringify({ add: [val] }),
      });
      input.value = "";
      toast("已新增標籤");
      await loadAssets(false);
      const nextIdx = state.assets.findIndex(item => (item.item_key || item.asset_id) === curKey);
      if (nextIdx >= 0) openLightbox(nextIdx);
    }
    document.getElementById("lb-tag-add-btn").addEventListener("click", addLightboxTag);
    document.getElementById("lb-tag-input").addEventListener("keydown", ev => {
      if (ev.key === "Enter") addLightboxTag();
    });

    async function submitJobs() {
      const raw = state.multiMode
        ? document.getElementById("submit-multi").value
        : document.getElementById("submit-single").value;
      const urls = raw.split(/\\r?\\n/).map(s => s.trim()).filter(Boolean);
      if (!urls.length) return toast("請貼上網址");
      try {
        await api("/api/jobs", { method: "POST", body: JSON.stringify({ urls }) });
        document.getElementById("submit-single").value = "";
        document.getElementById("submit-multi").value = "";
        toast(`已加入 ${urls.length} 筆`);
        await refreshAll();
      } catch (e) { toast(e.message); }
    }
    document.getElementById("submit-jobs-btn").addEventListener("click", submitJobs);
    document.getElementById("submit-single").addEventListener("keydown", e => {
      if (e.key === "Enter") submitJobs();
    });

    document.getElementById("job-filter-seg").querySelectorAll("button").forEach(btn => {
      btn.addEventListener("click", () => {
        state.jobStatus = btn.dataset.status;
        document.querySelectorAll("#job-filter-seg button").forEach(b => b.classList.toggle("active", b === btn));
        loadJobs();
      });
    });

    document.getElementById("asset-filter-seg").querySelectorAll("button").forEach(btn => {
      btn.addEventListener("click", () => {
        state.assetState = btn.dataset.state;
        document.querySelectorAll("#asset-filter-seg button").forEach(b => b.classList.toggle("active", b === btn));
        loadAssets(false);
      });
    });

    document.getElementById("asset-type-seg").querySelectorAll("button").forEach(btn => {
      btn.addEventListener("click", () => {
        state.assetType = btn.dataset.type;
        document.querySelectorAll("#asset-type-seg button").forEach(b => b.classList.toggle("active", b === btn));
        loadAssets(false);
      });
    });

    document.getElementById("asset-layout-seg").querySelectorAll("button").forEach(btn => {
      btn.addEventListener("click", () => {
        state.assetLayout = btn.dataset.layout;
        document.querySelectorAll("#asset-layout-seg button").forEach(b => b.classList.toggle("active", b === btn));
        renderAssets();
      });
    });

    document.getElementById("asset-platform-filter").addEventListener("change", ev => {
      state.assetPlatform = ev.target.value;
      loadAssets(false);
    });
    document.getElementById("asset-sort").addEventListener("change", ev => {
      state.assetSort = ev.target.value;
      loadAssets(false);
    });
    document.getElementById("assets-load-more-btn").addEventListener("click", () => loadAssets(true));

    document.getElementById("toggle-select-btn").addEventListener("click", () => {
      state.selectMode = !state.selectMode;
      if (!state.selectMode) state.selectedIds.clear();
      updateBatchBar();
      renderAssets();
    });
    document.getElementById("batch-clear-btn").addEventListener("click", () => {
      state.selectedIds.clear();
      state.selectMode = false;
      updateBatchBar();
      renderAssets();
    });
    function selectedAssetIds() {
      const ids = new Set();
      for (const key of state.selectedIds) {
        ids.add(String(key).split(":")[0]);
      }
      return Array.from(ids);
    }

    document.getElementById("batch-tag-btn").addEventListener("click", async () => {
      const tag = document.getElementById("batch-tag-input").value.trim();
      const assetIds = selectedAssetIds();
      if (!tag || !assetIds.length) return;
      await api("/api/assets/batch", {
        method: "POST",
        body: JSON.stringify({ action: "tag", asset_ids: assetIds, add_tags: [tag] }),
      });
      document.getElementById("batch-tag-input").value = "";
      toast("已批次加標籤");
      await loadAssets(false);
    });
    function selectedTargets() {
      const entryIds = new Set();
      const assetIds = new Set();
      for (const key of state.selectedIds) {
        const raw = String(key);
        const idx = raw.indexOf(":");
        if (idx > 0 && idx < raw.length - 1) {
          entryIds.add(raw.slice(idx + 1));
        } else {
          assetIds.add(raw);
        }
      }
      return { entryIds: Array.from(entryIds), assetIds: Array.from(assetIds) };
    }

    document.getElementById("batch-remove-btn").addEventListener("click", async () => {
      const { entryIds, assetIds } = selectedTargets();
      const count = entryIds.length + assetIds.length;
      if (!count) return;
      if (!confirm(`確定移除 ${count} 個檔案？之後不會重複抓回。`)) return;
      await api("/api/assets/batch", {
        method: "POST",
        body: JSON.stringify({
          action: "remove",
          entry_ids: entryIds,
          asset_ids: assetIds,
          reason: "webui_batch_remove",
        }),
      });
      state.selectedIds.clear();
      state.selectMode = false;
      updateBatchBar();
      toast("已批次移除");
      await loadAssets(false);
    });

    document.getElementById("add-sub-btn").addEventListener("click", async () => {
      try {
        await api("/api/subscriptions", {
          method: "POST",
          body: JSON.stringify({
            provider: document.getElementById("sub-provider").value,
            target_kind: document.getElementById("sub-kind").value,
            target: document.getElementById("sub-target").value,
            interval_seconds: Number(document.getElementById("sub-interval").value || 3600),
          }),
        });
        document.getElementById("sub-target").value = "";
        toast("已新增訂閱");
        await refreshAll();
      } catch (e) { toast(e.message); }
    });

    document.getElementById("refresh-assets-btn").addEventListener("click", () => loadAssets(false));
    document.getElementById("asset-query").addEventListener("keydown", e => {
      if (e.key === "Enter") loadAssets(false);
    });

    document.getElementById("complete-setup-btn").addEventListener("click", async () => {
      const enabled = Array.from(document.querySelectorAll(".wizard-provider-cb"))
        .filter(cb => cb.checked).map(cb => cb.value);
      await api("/api/setup", { method: "POST", body: JSON.stringify({ enabled_providers: enabled }) });
      setupModal.classList.remove("open");
      toast("設定已儲存");
      await refreshAll();
    });

    async function refreshAll() {
      const h = await loadHealth();
      if (h.auth_required && !h.authenticated) {
        if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
        openAuthModal();
        return;
      }
      authModal.classList.remove("open");
      await Promise.all([loadJobs(), loadSubscriptions(), loadProviders(), loadAssets()]);
      if (!pollTimer) {
        pollTimer = setInterval(() => { loadHealth(); loadJobs(); }, 5000);
      }
    }

    async function submitAuthToken() {
      const token = authInput.value.trim();
      if (!token) return;
      try {
        await api("/api/auth/session", { method: "POST", body: JSON.stringify({ token }) });
        authInput.value = "";
        authModal.classList.remove("open");
        toast("已登入");
        await refreshAll();
      } catch (err) {
        toast(err.message || "權杖無效", true);
      }
    }
    document.getElementById("auth-submit-btn").addEventListener("click", submitAuthToken);
    authInput.addEventListener("keydown", e => { if (e.key === "Enter") submitAuthToken(); });
    logoutBtn.addEventListener("click", async () => {
      await api("/api/auth/session", { method: "DELETE" });
      if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
      toast("已登出");
      await refreshAll();
    });

    refreshAll();
  </script>
</body>
</html>
"""


def render_webui_html() -> str:
    """Return the self-contained WebUI HTML document."""

    return WEBUI_HTML
