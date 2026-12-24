/**
 * App.js — Covvalent ELN Intelligence Dashboard v3.1
 * Brand: Inter font, #000B36 navy, #0E2673 blue, #9DD1F1 cyan, #DEEBF7 soft ice
 * SWA built-in Entra ID auth — no MSAL — user info via /.auth/me
 */

import React, { useState, useEffect, useCallback, useRef } from 'react';
import AIChatPanel from './AIChatPanel';

const API_BASE = process.env.REACT_APP_API_URL ||
  'https://eln-api-covvalent-asfhf0abbvh2bphd.southindia-01.azurewebsites.net';

async function getSWAUser() {
  try {
    const res = await fetch('/.auth/me');
    const data = await res.json();
    return data?.clientPrincipal || null;
  } catch { return null; }
}

async function apiFetch(path, opts = {}) {
  const res = await fetch(`${API_BASE}${path}`, opts);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

// ── Covvalent brand tokens ────────────────────────────────────────────────────
const C = {
  navy:     '#000B36',   // dark navy — sidebar bg, headings
  blue:     '#0E2673',   // brand blue — text, buttons, borders
  cyan:     '#9DD1F1',   // accent cyan — highlights, active states
  ice:      '#DEEBF7',   // soft ice — card/row backgrounds
  white:    '#FFFFFF',   // page background, text on dark
  textBody: '#0E2673',   // body text on light
  textDim:  '#4a6194',   // muted text (blue tinted)
  textSub:  '#6b82b8',   // captions
  border:   '#9DD1F1',   // borders use cyan
  borderMid:'#DEEBF7',   // lighter borders
  danger:   '#c0392b',   // errors only
};

const FONT = "Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif";

// ── Google Fonts import ───────────────────────────────────────────────────────
const fontStyle = document.createElement('link');
fontStyle.rel = 'stylesheet';
fontStyle.href = 'https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap';
document.head.appendChild(fontStyle);

// ── Sidebar ───────────────────────────────────────────────────────────────────
function Sidebar({ active, onNav, user }) {
  const items = [
    { key: 'summary',     icon: '◈', label: 'Summary',     sub: 'Efficiency & KPIs' },
    { key: 'projects',    icon: '⬡', label: 'Projects',    sub: 'All campaigns' },
    { key: 'experiments', icon: '⚗', label: 'Experiments', sub: 'Recent ELN entries' },
    { key: 'askai',       icon: '⚗', label: 'Ask AI',        sub: 'Chemistry agent' },
    { key: 'reports',  icon: '⬒', label: 'Reports',         sub: 'Analysis & meeting docs' },
    { key: 'meeting',  icon: '⏺', label: 'Meeting Copilot', sub: 'Voice to report' },
    { key: 'review',   icon: '☑', label: 'Stage-gate', sub: 'Review, checks, process data' },
  ];
  return (
    <div style={{ width: '210px', minHeight: '100vh', background: C.navy, display: 'flex', flexDirection: 'column', flexShrink: 0 }}>
      {/* Logo */}
      <div style={{ padding: '22px 18px 18px', borderBottom: `1px solid rgba(157,209,241,0.2)` }}>
        <div style={{ color: C.white, fontFamily: FONT, fontWeight: 800, fontSize: '15px', letterSpacing: '1px' }}>COVVALENT</div>
        <div style={{ color: C.cyan, fontFamily: FONT, fontSize: '10px', letterSpacing: '1.5px', marginTop: '3px', fontWeight: 500 }}>ELN INTELLIGENCE</div>
      </div>

      {/* Nav */}
      <nav style={{ flex: 1, padding: '14px 0' }}>
        {items.map(item => {
          const on = active === item.key;
          return (
            <button key={item.key} onClick={() => onNav(item.key)} style={{
              width: '100%', background: on ? 'rgba(157,209,241,0.15)' : 'transparent',
              border: 'none', borderLeft: `3px solid ${on ? C.cyan : 'transparent'}`,
              color: on ? C.white : C.cyan,
              padding: '11px 18px', textAlign: 'left', cursor: 'pointer',
              display: 'flex', alignItems: 'center', gap: '12px',
              fontFamily: FONT, transition: 'all 0.15s'
            }}>
              <span style={{ fontSize: '15px', width: '20px', textAlign: 'center', opacity: on ? 1 : 0.7 }}>{item.icon}</span>
              <div>
                <div style={{ fontSize: '13px', fontWeight: on ? 700 : 500 }}>{item.label}</div>
                <div style={{ fontSize: '10px', color: on ? 'rgba(157,209,241,0.8)' : 'rgba(157,209,241,0.5)', marginTop: '1px' }}>{item.sub}</div>
              </div>
            </button>
          );
        })}
      </nav>

      {/* User */}
      {user && (
        <div style={{ padding: '14px 18px', borderTop: `1px solid rgba(157,209,241,0.2)`, fontFamily: FONT }}>
          <div style={{ color: C.white, fontWeight: 600, fontSize: '12px', marginBottom: '2px' }}>{user.userDetails?.split('@')[0] || 'User'}</div>
          <div style={{ color: 'rgba(157,209,241,0.6)', fontSize: '10px', marginBottom: '8px', wordBreak: 'break-all' }}>{user.userDetails}</div>
          <a href="/.auth/logout" style={{ color: C.cyan, textDecoration: 'none', fontSize: '11px', opacity: 0.7 }}>Sign out</a>
        </div>
      )}
    </div>
  );
}

// ── Page header ───────────────────────────────────────────────────────────────
function PageHeader({ title, sub }) {
  return (
    <div style={{ padding: '24px 28px 0', borderBottom: `2px solid ${C.ice}`, paddingBottom: '16px', marginBottom: '24px' }}>
      <h2 style={{ color: C.navy, fontFamily: FONT, fontSize: '22px', fontWeight: 800, margin: 0 }}>{title}</h2>
      {sub && <div style={{ color: C.textDim, fontFamily: FONT, fontSize: '13px', marginTop: '4px', fontWeight: 500 }}>{sub}</div>}
    </div>
  );
}

// ── Stat card ─────────────────────────────────────────────────────────────────
function StatCard({ label, value, sub, highlight }) {
  return (
    <div style={{
      background: highlight ? C.navy : C.white,
      border: `1.5px solid ${highlight ? C.navy : C.border}`,
      borderRadius: '10px', padding: '18px 22px', flex: 1, minWidth: '148px',
      boxShadow: highlight ? '0 2px 12px rgba(0,11,54,0.15)' : '0 1px 4px rgba(14,38,115,0.08)'
    }}>
      <div style={{ color: highlight ? C.cyan : C.textSub, fontFamily: FONT, fontSize: '10px', fontWeight: 600, letterSpacing: '0.8px', marginBottom: '8px', textTransform: 'uppercase' }}>{label}</div>
      <div style={{ color: highlight ? C.white : C.navy, fontFamily: FONT, fontSize: '30px', fontWeight: 800, lineHeight: 1 }}>{value ?? '—'}</div>
      {sub && <div style={{ color: highlight ? 'rgba(157,209,241,0.7)' : C.textSub, fontFamily: FONT, fontSize: '11px', marginTop: '5px', fontWeight: 500 }}>{sub}</div>}
    </div>
  );
}

// ── Summary view ──────────────────────────────────────────────────────────────
function SummaryView() {
  const [liveStats, setLiveStats]   = useState(null);
  const [efficiency, setEfficiency] = useState(null);
  const [period, setPeriod]         = useState('last_full_year');
  const [liveError, setLiveError]   = useState(null);
  const [effError, setEffError]     = useState(null);
  const [loading, setLoading]       = useState(true);

  useEffect(() => {
    Promise.all([
      apiFetch('/api/dashboard/summary').catch(e => { setLiveError(e.message); return null; }),
      apiFetch('/api/dashboard/efficiency').catch(e => { setEffError(e.message); return null; }),
    ]).then(([live, eff]) => { setLiveStats(live); setEfficiency(eff); setLoading(false); });
  }, []);

  const periods = [
    { key: 'last_full_year', label: 'Last Full Year' },
    { key: 'last_quarter',   label: 'Last Quarter'   },
    { key: 'last_month',     label: 'Last Month'     },
  ];

  const eff = efficiency?.[period];

  return (
    <div style={{ flex: 1, overflowY: 'auto', padding: '0 28px 28px', background: C.white }}>
      <PageHeader title="Summary" sub="Live metrics · R&D efficiency analysis" />

      {/* Live stats */}
      <div style={{ color: C.blue, fontFamily: FONT, fontSize: '10px', fontWeight: 700, letterSpacing: '1.5px', marginBottom: '12px' }}>LIVE — ELNANALYTICS</div>
      {loading ? (
        <div style={{ color: C.textDim, fontFamily: FONT, fontSize: '13px', marginBottom: '28px' }}>Loading…</div>
      ) : liveError ? (
        <div style={{ color: C.danger, fontFamily: FONT, fontSize: '13px', marginBottom: '28px' }}>Live stats unavailable: {liveError}</div>
      ) : (
        <div style={{ display: 'flex', gap: '14px', flexWrap: 'wrap', marginBottom: '32px' }}>
          <StatCard label="Total Projects"     value={liveStats?.total_projects}     sub="All campaigns" />
          <StatCard label="Total Experiments"  value={liveStats?.total_experiments}  sub="All ELN entries" />
          <StatCard label="New in Last 7 Days" value={liveStats?.new_last_7_days}    sub="Recent activity" highlight />
          <StatCard label="Active Projects"    value={liveStats?.active_last_7_days} sub="Last 7 days" />
        </div>
      )}

      {/* Period toggle */}
      <div style={{ display: 'flex', alignItems: 'center', gap: '12px', marginBottom: '16px', flexWrap: 'wrap' }}>
        <div style={{ color: C.blue, fontFamily: FONT, fontSize: '10px', fontWeight: 700, letterSpacing: '1.5px' }}>EFFICIENCY ANALYSIS</div>
        <div style={{ display: 'flex', gap: '6px' }}>
          {periods.map(p => (
            <button key={p.key} onClick={() => setPeriod(p.key)} style={{
              background: period === p.key ? C.navy : C.white,
              border: `1.5px solid ${period === p.key ? C.navy : C.border}`,
              color: period === p.key ? C.white : C.blue,
              borderRadius: '6px', padding: '5px 14px',
              fontFamily: FONT, fontSize: '12px', cursor: 'pointer',
              fontWeight: period === p.key ? 700 : 500,
              transition: 'all 0.15s'
            }}>{p.label}</button>
          ))}
        </div>
        {eff && <div style={{ color: C.textSub, fontFamily: FONT, fontSize: '12px' }}>{eff.period}</div>}
      </div>

      {effError ? (
        <div style={{ color: C.danger, fontFamily: FONT, fontSize: '13px', marginBottom: '24px' }}>Efficiency data unavailable: {effError}</div>
      ) : !eff && !loading ? (
        <div style={{ color: C.textDim, fontFamily: FONT, fontSize: '13px', marginBottom: '24px' }}>Loading efficiency data…</div>
      ) : eff ? (
        <div style={{ display: 'flex', gap: '14px', flexWrap: 'wrap', marginBottom: '32px' }}>
          <StatCard label="Experiments"       value={eff.experiment_count}         sub="ELN entries logged" />
          <StatCard label="Active Scientists" value={eff.active_scientists}        sub="Distinct authors" />
          <StatCard label="Active Projects"   value={eff.active_projects}          sub="With activity" />
          <StatCard label="Avg Exp/Sci/Week"  value={eff.avg_exp_per_sci_per_week} sub="Trimmed mean" />
        </div>
      ) : null}

      <div style={{ background: C.ice, border: `1.5px solid ${C.border}`, borderLeft: `4px solid ${C.blue}`, borderRadius: '8px', padding: '14px 18px', fontFamily: FONT, fontSize: '13px', color: C.blue, lineHeight: '1.7', maxWidth: '700px' }}>
        <strong style={{ color: C.navy }}>Note:</strong> Efficiency metrics calculated live from ELNAnalytics
        using <code style={{ color: C.navy, background: 'rgba(0,11,54,0.06)', padding: '1px 5px', borderRadius: '3px' }}>created_date</code> on{' '}
        <code style={{ color: C.navy, background: 'rgba(0,11,54,0.06)', padding: '1px 5px', borderRadius: '3px' }}>eln_experiments</code>.
        Author attribution via <code style={{ color: C.navy, background: 'rgba(0,11,54,0.06)', padding: '1px 5px', borderRadius: '3px' }}>author</code> field — backfilled nightly at 02:15 IST by ELN_Patch_Author task.
      </div>
    </div>
  );
}

// ── Table header cell with sort ───────────────────────────────────────────────
function SortTh({ field, label, sortField, sortAsc, onSort }) {
  const active = sortField === field;
  return (
    <th onClick={() => onSort(field)} style={{
      padding: '10px 14px', textAlign: 'left', background: C.navy,
      color: active ? C.cyan : C.white,
      fontFamily: FONT, fontSize: '11px', fontWeight: 700,
      letterSpacing: '0.6px', cursor: 'pointer', userSelect: 'none',
      whiteSpace: 'nowrap', position: 'sticky', top: 0
    }}>
      {label}{active ? (sortAsc ? ' ↑' : ' ↓') : ''}
    </th>
  );
}

// ── Projects view ─────────────────────────────────────────────────────────────
function ProjectsView({ onSelectProject }) {
  const [projects, setProjects]   = useState([]);
  const [loading, setLoading]     = useState(true);
  const [error, setError]         = useState(null);
  const [filter, setFilter]       = useState('');
  const [showGantt, setShowGantt] = useState(false);
  const [sortField, setSortField] = useState('project_code');
  const [sortAsc, setSortAsc]     = useState(true);
  const [generateReport, setGenerateReport] = useState({});
  const [toast, setToast]                   = useState(null);

  const showToast = (msg) => { setToast(msg); setTimeout(() => setToast(null), 4000); };

  const triggerReport = async (e, projectCode) => {
    e.stopPropagation();
    setGenerateReport(s => ({ ...s, [projectCode]: 'generating' }));
    try {
      await apiFetch('/api/ai/report', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ project_code: projectCode, triggered_by: 'manual' }) });
      setGenerateReport(s => ({ ...s, [projectCode]: 'done' }));
      showToast(`Report generating for ${projectCode}`);
    } catch (err) {
      setGenerateReport(s => { const n = { ...s }; delete n[projectCode]; return n; });
      showToast(`Error: ${err.message}`);
    }
  };

  useEffect(() => {
    apiFetch('/api/projects').then(setProjects).catch(e => setError(e.message)).finally(() => setLoading(false));
  }, []);

  const toggleSort = f => { if (sortField === f) setSortAsc(a => !a); else { setSortField(f); setSortAsc(true); } };

  const filtered = projects
    .filter(p => !filter || [p.project_code, p.project_title, p.cas_number, p.generic_name].some(v => v?.toLowerCase().includes(filter.toLowerCase())))
    .sort((a, b) => { const va = a[sortField] ?? '', vb = b[sortField] ?? ''; return sortAsc ? String(va).localeCompare(String(vb)) : String(vb).localeCompare(String(va)); });

  return (
    <div style={{ flex: 1, display: 'flex', flexDirection: 'column', overflow: 'hidden', background: C.white }}>
      {toast && (
        <div style={{ position: 'fixed', bottom: '80px', right: '28px', background: C.navy, color: C.white, fontFamily: FONT, fontSize: '13px', fontWeight: 600, padding: '12px 20px', borderRadius: '8px', boxShadow: '0 4px 18px rgba(0,11,54,0.3)', zIndex: 9999, borderLeft: `4px solid ${C.cyan}`, maxWidth: '360px' }}>{toast}</div>
      )}
      <div style={{ padding: '24px 28px 0', borderBottom: `2px solid ${C.ice}`, paddingBottom: '16px' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '12px' }}>
          <div>
            <h2 style={{ color: C.navy, fontFamily: FONT, fontSize: '22px', fontWeight: 800, margin: 0 }}>Projects</h2>
            <div style={{ color: C.textDim, fontFamily: FONT, fontSize: '13px', marginTop: '4px' }}>{projects.length} campaigns · click any row for experiments</div>
          </div>
          <input value={filter} onChange={e => setFilter(e.target.value)} placeholder="Filter by code, name, CAS…" style={{ background: C.ice, border: `1.5px solid ${C.border}`, borderRadius: '6px', padding: '8px 14px', color: C.blue, fontFamily: FONT, fontSize: '13px', width: '260px', outline: 'none' }} />
        </div>

        <button onClick={() => setShowGantt(s => !s)} style={{ marginTop: '14px', background: 'transparent', border: `1.5px solid ${C.border}`, color: C.blue, borderRadius: '6px', padding: '6px 14px', fontFamily: FONT, fontSize: '12px', cursor: 'pointer', fontWeight: 600 }}>
          {showGantt ? '▲' : '▼'} Project Timeline
        </button>
      </div>

      {showGantt && (
        <div style={{ background: C.ice, borderBottom: `1.5px solid ${C.border}`, padding: '16px 28px', maxHeight: '180px', overflowY: 'auto', flexShrink: 0 }}>
          {filtered.map((p, i) => {
            const barW = 20 + ((p.project_code?.charCodeAt(3) || 0) % 60);
            return (
              <div key={p.project_code} style={{ display: 'flex', alignItems: 'center', gap: '12px', marginBottom: '6px' }}>
                <div style={{ width: '80px', color: C.navy, flexShrink: 0, fontFamily: FONT, fontSize: '11px', fontWeight: 700 }}>{p.project_code}</div>
                <div style={{ height: '12px', borderRadius: '3px', minWidth: '20px', width: `${barW}%`, background: i % 2 === 0 ? C.navy : C.blue, opacity: 0.8 }} />
                <div style={{ color: C.textDim, fontFamily: FONT, fontSize: '11px' }}>{p.project_title}</div>
              </div>
            );
          })}
        </div>
      )}

      {loading ? <div style={{ padding: '24px 28px', color: C.textDim, fontFamily: FONT }}>Loading projects…</div>
       : error ? <div style={{ padding: '24px 28px', color: C.danger, fontFamily: FONT }}>Error: {error}</div>
       : (
        <div style={{ flex: 1, overflowY: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontFamily: FONT, fontSize: '13px' }}>
            <thead>
              <tr>
                <SortTh field="project_code"   label="CODE"         sortField={sortField} sortAsc={sortAsc} onSort={toggleSort} />
                <SortTh field="project_title"  label="COMPOUND"     sortField={sortField} sortAsc={sortAsc} onSort={toggleSort} />
                <SortTh field="cas_number"     label="CAS"          sortField={sortField} sortAsc={sortAsc} onSort={toggleSort} />
                <SortTh field="generic_name"   label="GENERIC NAME" sortField={sortField} sortAsc={sortAsc} onSort={toggleSort} />
                <SortTh field="project_status" label="STATUS"       sortField={sortField} sortAsc={sortAsc} onSort={toggleSort} />
                <th style={{ padding: '10px 14px', background: C.navy, color: C.white, fontSize: '11px', fontWeight: 700, letterSpacing: '0.6px', position: 'sticky', top: 0 }}>REPORT</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((p, i) => (
                <tr key={p.project_id || p.project_code}
                  onClick={() => onSelectProject(p)}
                  style={{ borderBottom: `1px solid ${C.ice}`, cursor: 'pointer', background: i % 2 === 0 ? C.white : C.ice }}
                  onMouseEnter={e => e.currentTarget.style.background = '#DEEBF7'}
                  onMouseLeave={e => e.currentTarget.style.background = i % 2 === 0 ? C.white : C.ice}
                >
                  <td style={{ padding: '11px 14px', color: C.navy, fontWeight: 700, fontFamily: 'monospace', fontSize: '12px' }}>{p.project_code}</td>
                  <td style={{ padding: '11px 14px', color: C.blue, fontWeight: 500 }}>{p.project_title || '—'}</td>
                  <td style={{ padding: '11px 14px', color: C.textDim, fontFamily: 'monospace', fontSize: '12px' }}>{p.cas_number || '—'}</td>
                  <td style={{ padding: '11px 14px', color: C.textDim }}>{p.generic_name || '—'}</td>
                  <td style={{ padding: '11px 14px' }}>
                    <span style={{ background: p.project_status === 1 ? C.navy : C.ice, color: p.project_status === 1 ? C.white : C.textDim, borderRadius: '10px', padding: '3px 12px', fontSize: '11px', fontWeight: 700 }}>
                      {p.project_status === 1 ? 'Active' : 'Closed'}
                    </span>
                  </td>
                  <td style={{ padding: '11px 14px' }} onClick={e => e.stopPropagation()}>
                    <button
                      onClick={e => triggerReport(e, p.project_code)}
                      disabled={generateReport[p.project_code] === 'generating'}
                      style={{ background: generateReport[p.project_code] === 'done' ? C.ice : C.navy, color: generateReport[p.project_code] === 'done' ? C.blue : C.white, border: 'none', borderRadius: '6px', padding: '5px 12px', fontSize: '11px', fontWeight: 700, cursor: generateReport[p.project_code] === 'generating' ? 'default' : 'pointer', fontFamily: FONT, whiteSpace: 'nowrap' }}
                    >
                      {generateReport[p.project_code] === 'generating' ? '…' : generateReport[p.project_code] === 'done' ? '✓ Report' : '⬒ Report'}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

// ── Project experiments view ──────────────────────────────────────────────────
function ProjectExperimentsView({ project, user, onBack, onSelectExperiment }) {
  const [data, setData]       = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError]     = useState(null);
  const [filter, setFilter]   = useState('');
  const [page, setPage]       = useState(0);
  const [showReview, setShowReview] = useState(false);
  const PAGE_SIZE = 50;

  useEffect(() => {
    apiFetch('/api/ai/fetch', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ project_code: project.project_code }) })
      .then(setData).catch(e => setError(e.message)).finally(() => setLoading(false));
  }, [project.project_code]);

  const experiments = data?.experiments || [];
  const filtered    = experiments.filter(e => !filter || [e.exp_number_full, e.title, e.author].some(v => v?.toLowerCase().includes(filter.toLowerCase())));
  const paged       = filtered.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE);
  const totalPages  = Math.ceil(filtered.length / PAGE_SIZE);

  return (
    <div style={{ flex: 1, display: 'flex', flexDirection: 'column', overflow: 'hidden', background: C.white }}>
      <div style={{ padding: '24px 28px 16px', borderBottom: `2px solid ${C.ice}`, flexShrink: 0 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '14px', flexWrap: 'wrap' }}>
          <button onClick={onBack} style={{ background: C.ice, border: `1.5px solid ${C.border}`, color: C.blue, borderRadius: '6px', padding: '6px 14px', fontFamily: FONT, fontSize: '12px', cursor: 'pointer', fontWeight: 600 }}>← Projects</button>
          <div>
            <h2 style={{ color: C.navy, fontFamily: FONT, fontSize: '20px', fontWeight: 800, margin: 0 }}>{project.project_code} — {data?.project?.project_title || project.project_title}</h2>
            <div style={{ color: C.textDim, fontFamily: FONT, fontSize: '12px', marginTop: '3px' }}>
              {data?.project?.cas_number && <span style={{ color: C.navy, fontFamily: 'monospace', fontWeight: 700, marginRight: '14px' }}>{data.project.cas_number}</span>}
              {experiments.length} experiments · click any row for detail
            </div>
          </div>
          {!showReview && <input value={filter} onChange={e => { setFilter(e.target.value); setPage(0); }} placeholder="Filter by exp no., title, author…" style={{ background: C.ice, border: `1.5px solid ${C.border}`, borderRadius: '6px', padding: '8px 14px', color: C.blue, fontFamily: FONT, fontSize: '13px', width: '260px', outline: 'none', marginLeft: 'auto' }} />}
          <button onClick={() => setShowReview(v => !v)} style={{ background: showReview ? C.ice : C.navy, border: `1.5px solid ${showReview ? C.border : C.navy}`, color: showReview ? C.blue : C.white, borderRadius: '6px', padding: '7px 14px', fontFamily: FONT, fontSize: '12px', cursor: 'pointer', fontWeight: 600, marginLeft: showReview ? 'auto' : 0 }}>
            {showReview ? '← Experiments' : 'Stage-gate'}
          </button>
        </div>
      </div>

      {showReview ? <div style={{ flex: 1, overflowY: 'auto' }}><StageGateTabs projectCode={project.project_code} user={user} /></div>
       : loading ? <div style={{ padding: '24px 28px', color: C.textDim, fontFamily: FONT }}>Loading experiments…</div>
       : error ? <div style={{ padding: '24px 28px', color: C.danger, fontFamily: FONT }}>Error: {error}</div>
       : (
        <>
          <div style={{ flex: 1, overflowY: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontFamily: FONT, fontSize: '13px' }}>
              <thead>
                <tr style={{ background: C.navy }}>
                  {['EXP NUMBER','TITLE','AUTHOR','DATE','STATUS'].map(h => (
                    <th key={h} style={{ padding: '10px 14px', textAlign: 'left', color: C.white, fontSize: '11px', fontWeight: 700, letterSpacing: '0.6px', position: 'sticky', top: 0 }}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {paged.map((e, i) => (
                  <tr key={e.experiment_id}
                    onClick={() => onSelectExperiment(e)}
                    style={{ borderBottom: `1px solid ${C.ice}`, cursor: 'pointer', background: i % 2 === 0 ? C.white : C.ice }}
                    onMouseEnter={ev => ev.currentTarget.style.background = C.ice}
                    onMouseLeave={ev => ev.currentTarget.style.background = i % 2 === 0 ? C.white : C.ice}
                  >
                    <td style={{ padding: '10px 14px', color: C.navy, fontWeight: 700, fontFamily: 'monospace', fontSize: '12px' }}>{e.exp_number_full}</td>
                    <td style={{ padding: '10px 14px', color: C.blue, maxWidth: '300px' }}><div style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{e.title || '—'}</div></td>
                    <td style={{ padding: '10px 14px', color: C.textDim }}>{e.author || '—'}</td>
                    <td style={{ padding: '10px 14px', color: C.textDim, whiteSpace: 'nowrap' }}>{e.created_date ? e.created_date.slice(0,10) : '—'}</td>
                    <td style={{ padding: '10px 14px' }}>
                      <span style={{ background: e.experiment_status === 2 ? C.navy : C.ice, color: e.experiment_status === 2 ? C.white : C.textDim, borderRadius: '10px', padding: '3px 12px', fontSize: '11px', fontWeight: 700 }}>
                        {e.experiment_status === 2 ? 'DONE' : e.experiment_status === 1 ? 'ACTIVE' : e.experiment_status || '—'}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {totalPages > 1 && (
            <div style={{ display: 'flex', gap: '8px', alignItems: 'center', padding: '12px 28px', borderTop: `1px solid ${C.ice}`, flexShrink: 0, background: C.white }}>
              <button disabled={page===0} onClick={() => setPage(p=>p-1)} style={{ background: C.ice, border: `1.5px solid ${C.border}`, color: C.blue, borderRadius: '6px', padding: '5px 14px', cursor: page===0?'default':'pointer', fontFamily: FONT, fontSize: '12px', fontWeight: 600 }}>← Prev</button>
              <span style={{ color: C.textDim, fontFamily: FONT, fontSize: '12px' }}>Page {page+1} of {totalPages} · {filtered.length} results</span>
              <button disabled={page>=totalPages-1} onClick={() => setPage(p=>p+1)} style={{ background: C.ice, border: `1.5px solid ${C.border}`, color: C.blue, borderRadius: '6px', padding: '5px 14px', cursor: page>=totalPages-1?'default':'pointer', fontFamily: FONT, fontSize: '12px', fontWeight: 600 }}>Next →</button>
            </div>
          )}
        </>
      )}
    </div>
  );
}

// ── Stage-gate review log (B7) ────────────────────────────────────────────────
// PDR queries and demo-batch observations; R&D responds, the raiser closes. The open/closed counts
// feed stage-gate items P-4 (PDR queries) and P-5 (demo batch) (read by the stage-gate script via /api/review/summary).
const REVIEW_CODE_RE = /^[A-Z0-9]{4,12}$/;
const EMPTY_REVIEW_FORM = { source: 'PDR', pdr_revision: '', step_no: '', step_text: '', entry: '', deviation: false, comments: '', next_step: '' };
const EMPTY_RESPOND_FORM = { rd_response: '', change_made: '', rd_change_needed: false };
const reviewInput = { background: C.white, border: `1.5px solid ${C.border}`, borderRadius: '6px', padding: '7px 10px', color: C.blue, fontFamily: FONT, fontSize: '13px', outline: 'none', boxSizing: 'border-box' };
const reviewLabel = { color: C.textDim, fontFamily: FONT, fontSize: '11px', fontWeight: 600, display: 'block', marginBottom: '3px' };
const reviewBtn = (primary) => ({ background: primary ? C.navy : C.ice, border: `1.5px solid ${primary ? C.navy : C.border}`, color: primary ? C.white : C.blue, borderRadius: '6px', padding: '5px 12px', fontFamily: FONT, fontSize: '12px', fontWeight: 600, cursor: 'pointer' });

function reviewJson(method, body) {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

function intOrNull(v) {
  const s = String(v ?? '').trim();
  return s === '' ? null : parseInt(s, 10);
}

function ReviewLogPanel({ projectCode, user }) {
  const [data, setData]           = useState(null);
  const [loading, setLoading]     = useState(true);
  const [error, setError]         = useState(null);
  const [actionError, setActionError] = useState(null);
  const [busy, setBusy]           = useState(false);
  const [showForm, setShowForm]   = useState(false);
  const [form, setForm]           = useState(EMPTY_REVIEW_FORM);
  const [respondId, setRespondId] = useState(null);
  const [respondForm, setRespondForm] = useState(EMPTY_RESPOND_FORM);
  const me = user?.userDetails || '';

  const load = useCallback(() => {
    setLoading(true);
    apiFetch(`/api/review/${encodeURIComponent(projectCode)}`)
      .then(d => { setData(d); setError(null); })
      .catch(e => setError(e.message))
      .finally(() => setLoading(false));
  }, [projectCode]);

  useEffect(() => { load(); }, [load]);

  const run = async (what, call) => {
    setBusy(true); setActionError(null);
    try { await call(); load(); return true; }
    catch (e) { setActionError(`${what} failed (${e.message})`); return false; }
    finally { setBusy(false); }
  };

  const addEntry = async () => {
    if (!form.entry.trim()) { setActionError('Entry is required.'); return; }
    const ok = await run('Add entry', () => apiFetch('/api/review', reviewJson('POST', {
      project_code: projectCode, source: form.source,
      pdr_revision: intOrNull(form.pdr_revision), step_no: intOrNull(form.step_no),
      step_text: form.step_text, entry: form.entry, deviation: form.deviation,
      comments: form.comments, next_step: form.next_step, raised_by: me,
    })));
    if (ok) { setForm(f => ({ ...EMPTY_REVIEW_FORM, source: f.source, pdr_revision: f.pdr_revision })); setShowForm(false); }
  };

  const openRespond = (e) => {
    setRespondId(e.review_id);
    setRespondForm({ rd_response: e.rd_response || '', change_made: e.change_made || '', rd_change_needed: !!e.rd_change_needed });
  };

  const submitRespond = async (id) => {
    if (!respondForm.rd_response.trim()) { setActionError('R&D response is required.'); return; }
    const ok = await run('Respond', () => apiFetch(`/api/review/${id}`, reviewJson('PATCH', { action: 'respond', ...respondForm, answered_by: me })));
    if (ok) setRespondId(null);
  };

  const closeEntry  = (id) => run('Close', () => apiFetch(`/api/review/${id}`, reviewJson('PATCH', { action: 'close', closed_by: me })));
  const reopenEntry = (id) => run('Reopen', () => apiFetch(`/api/review/${id}`, reviewJson('PATCH', { action: 'reopen' })));

  const entries = data?.entries || [];
  const counts  = data?.counts || { open: 0, closed: 0, rd_change_open: 0 };
  const groups  = [['PDR queries', 'PDR'], ['Demo batch', 'Demo batch']];
  const field   = (key, label, width, type = 'text') => (
    <div style={{ width }}>
      <label style={reviewLabel}>{label}</label>
      <input type={type} value={form[key]} onChange={e => setForm(f => ({ ...f, [key]: e.target.value }))} style={{ ...reviewInput, width: '100%' }} />
    </div>
  );
  const cell = { padding: '9px 12px', color: C.blue, verticalAlign: 'top', whiteSpace: 'pre-wrap', wordBreak: 'break-word' };

  return (
    <div style={{ padding: '20px 28px', fontFamily: FONT }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: '14px', flexWrap: 'wrap', marginBottom: '14px' }}>
        <div style={{ color: C.navy, fontSize: '16px', fontWeight: 800 }}>Review log — {projectCode}</div>
        <div style={{ color: C.blue, fontSize: '13px', fontWeight: 600 }}>
          Open {counts.open} · Closed {counts.closed} · R&amp;D change open {counts.rd_change_open}
        </div>
        <button onClick={() => setShowForm(v => !v)} style={{ ...reviewBtn(!showForm), marginLeft: 'auto' }}>{showForm ? 'Cancel' : '+ Add entry'}</button>
      </div>

      {actionError && <div style={{ color: C.danger, fontSize: '12px', marginBottom: '10px' }}>{actionError}</div>}

      {showForm && (
        <div style={{ background: C.ice, border: `1.5px solid ${C.border}`, borderRadius: '8px', padding: '14px', marginBottom: '18px', display: 'flex', flexWrap: 'wrap', gap: '12px', alignItems: 'flex-end' }}>
          <div style={{ width: '140px' }}>
            <label style={reviewLabel}>Source</label>
            <select value={form.source} onChange={e => setForm(f => ({ ...f, source: e.target.value }))} style={{ ...reviewInput, width: '100%' }}>
              <option value="PDR">PDR</option>
              <option value="Demo batch">Demo batch</option>
            </select>
          </div>
          {field('pdr_revision', 'PDR revision', '100px', 'number')}
          {field('step_no', 'Step no', '80px', 'number')}
          {field('step_text', 'Step text', '320px')}
          <div style={{ width: '100%' }}>
            <label style={reviewLabel}>{form.source === 'PDR' ? 'Query' : 'Observation'} (required)</label>
            <textarea value={form.entry} onChange={e => setForm(f => ({ ...f, entry: e.target.value }))} rows={3} style={{ ...reviewInput, width: '100%', resize: 'vertical' }} />
          </div>
          <label style={{ ...reviewLabel, display: 'flex', alignItems: 'center', gap: '6px', marginBottom: '8px' }}>
            <input type="checkbox" checked={form.deviation} onChange={e => setForm(f => ({ ...f, deviation: e.target.checked }))} /> Deviation
          </label>
          {field('comments', 'Comments', '300px')}
          {field('next_step', 'Next step', '300px')}
          <button disabled={busy} onClick={addEntry} style={reviewBtn(true)}>Save entry</button>
        </div>
      )}

      {loading && !data ? <div style={{ color: C.textDim }}>Loading review log…</div>
       : error ? <div style={{ color: C.danger }}>Error: {error}</div>
       : groups.map(([title, source]) => {
          const rows = entries.filter(e => e.source === source);
          return (
            <div key={source} style={{ marginBottom: '22px' }}>
              <div style={{ color: C.navy, fontSize: '13px', fontWeight: 700, margin: '6px 0 8px' }}>{title} ({rows.length})</div>
              {rows.length === 0 ? <div style={{ color: C.textSub, fontSize: '12px' }}>No entries yet.</div> : (
                <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px' }}>
                  <thead>
                    <tr style={{ background: C.navy }}>
                      {['STEP', 'STEP TEXT', 'ENTRY', 'DEVIATION', 'NEXT STEP', 'R&D CHANGE', 'R&D RESPONSE', 'STATUS', ''].map(h => (
                        <th key={h} style={{ padding: '8px 12px', textAlign: 'left', color: C.white, fontSize: '10px', fontWeight: 700, letterSpacing: '0.5px' }}>{h}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((e, i) => (
                      <React.Fragment key={e.review_id}>
                        <tr style={{ borderBottom: `1px solid ${C.ice}`, background: i % 2 === 0 ? C.white : C.ice }}>
                          <td style={{ ...cell, fontFamily: 'monospace', fontWeight: 700 }}>{e.step_no ?? '—'}{e.pdr_revision != null && <div style={{ color: C.textSub, fontWeight: 400 }}>rev {e.pdr_revision}</div>}</td>
                          <td style={{ ...cell, maxWidth: '180px' }}>{e.step_text || '—'}</td>
                          <td style={{ ...cell, maxWidth: '260px' }}>{e.entry}{e.comments && <div style={{ color: C.textSub, marginTop: '4px' }}>{e.comments}</div>}</td>
                          <td style={cell}>{e.deviation ? 'Yes' : 'No'}</td>
                          <td style={{ ...cell, maxWidth: '180px' }}>{e.next_step || '—'}</td>
                          <td style={cell}>{e.rd_change_needed ? 'Yes' : 'No'}</td>
                          <td style={{ ...cell, maxWidth: '240px' }}>
                            {e.rd_response || <span style={{ color: C.textSub }}>awaiting R&amp;D</span>}
                            {e.change_made && <div style={{ color: C.textSub, marginTop: '4px' }}>Change: {e.change_made}</div>}
                            {e.answered_by && <div style={{ color: C.textSub, marginTop: '2px', fontSize: '11px' }}>{e.answered_by}</div>}
                          </td>
                          <td style={cell}>
                            <span style={{ background: e.status === 'Closed' ? C.navy : C.cyan, color: e.status === 'Closed' ? C.white : C.navy, borderRadius: '10px', padding: '2px 10px', fontSize: '11px', fontWeight: 700 }}>{e.status}</span>
                          </td>
                          <td style={{ ...cell, whiteSpace: 'nowrap' }}>
                            {e.status === 'Open' ? (
                              <>
                                <button disabled={busy} onClick={() => openRespond(e)} style={{ ...reviewBtn(false), marginRight: '6px' }}>Respond</button>
                                <button disabled={busy || !e.rd_response} title={e.rd_response ? '' : 'R&D must respond before the entry can be closed'} onClick={() => closeEntry(e.review_id)} style={{ ...reviewBtn(true), opacity: e.rd_response ? 1 : 0.4, cursor: e.rd_response ? 'pointer' : 'default' }}>Close</button>
                              </>
                            ) : (
                              <button disabled={busy} onClick={() => reopenEntry(e.review_id)} style={reviewBtn(false)}>Reopen</button>
                            )}
                          </td>
                        </tr>
                        {respondId === e.review_id && (
                          <tr style={{ background: C.ice }}>
                            <td colSpan={9} style={{ padding: '10px 12px' }}>
                              <div style={{ display: 'flex', flexWrap: 'wrap', gap: '12px', alignItems: 'flex-end' }}>
                                <div style={{ flex: '1 1 320px' }}>
                                  <label style={reviewLabel}>R&amp;D response (required)</label>
                                  <textarea rows={2} value={respondForm.rd_response} onChange={ev => setRespondForm(f => ({ ...f, rd_response: ev.target.value }))} style={{ ...reviewInput, width: '100%', resize: 'vertical' }} />
                                </div>
                                <div style={{ flex: '1 1 240px' }}>
                                  <label style={reviewLabel}>Change made</label>
                                  <input value={respondForm.change_made} onChange={ev => setRespondForm(f => ({ ...f, change_made: ev.target.value }))} style={{ ...reviewInput, width: '100%' }} />
                                </div>
                                <label style={{ ...reviewLabel, display: 'flex', alignItems: 'center', gap: '6px', marginBottom: '8px' }}>
                                  <input type="checkbox" checked={respondForm.rd_change_needed} onChange={ev => setRespondForm(f => ({ ...f, rd_change_needed: ev.target.checked }))} /> R&amp;D change needed
                                </label>
                                <button disabled={busy} onClick={() => submitRespond(e.review_id)} style={reviewBtn(true)}>Save response</button>
                                <button onClick={() => setRespondId(null)} style={reviewBtn(false)}>Cancel</button>
                              </div>
                            </td>
                          </tr>
                        )}
                      </React.Fragment>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          );
        })}
    </div>
  );
}

// Sidebar "Stage-gate": open the tabs by project code (O459E7 is not an ELN project).
function ReviewView({ user }) {
  const [code, setCode]     = useState('');
  const [active, setActive] = useState('');
  const valid = REVIEW_CODE_RE.test(code);
  return (
    <div style={{ flex: 1, display: 'flex', flexDirection: 'column', overflow: 'hidden', background: C.white }}>
      <div style={{ padding: '24px 28px 16px', borderBottom: `2px solid ${C.ice}`, flexShrink: 0 }}>
        <h2 style={{ color: C.navy, fontFamily: FONT, fontSize: '20px', fontWeight: 800, margin: 0 }}>Stage-gate</h2>
        <div style={{ color: C.textDim, fontFamily: FONT, fontSize: '12px', marginTop: '3px', marginBottom: '12px' }}>Review log (P-4, P-5), development check, norms check (P-3) and process data per project</div>
        <form onSubmit={e => { e.preventDefault(); if (valid) setActive(code); }} style={{ display: 'flex', gap: '10px', alignItems: 'center' }}>
          <input value={code} onChange={e => setCode(e.target.value.toUpperCase().trim())} placeholder="Project code, e.g. O459E7" maxLength={12}
            style={{ background: C.ice, border: `1.5px solid ${C.border}`, borderRadius: '6px', padding: '8px 14px', color: C.blue, fontFamily: FONT, fontSize: '13px', width: '220px', outline: 'none' }} />
          <button type="submit" disabled={!valid} style={{ ...reviewBtn(true), padding: '8px 16px', opacity: valid ? 1 : 0.4, cursor: valid ? 'pointer' : 'default' }}>Open</button>
          {code && !valid && <span style={{ color: C.textSub, fontFamily: FONT, fontSize: '12px' }}>4–12 capital letters or digits</span>}
        </form>
      </div>
      <div style={{ flex: 1, overflowY: 'auto' }}>
        {active ? <StageGateTabs key={active} projectCode={active} user={user} />
                : <div style={{ padding: '24px 28px', color: C.textSub, fontFamily: FONT, fontSize: '13px' }}>Enter a project code to open its stage-gate pages.</div>}
      </div>
    </div>
  );
}

// ── Stage-gate checks (B8) ────────────────────────────────────────────────────
// The dashboard writes only ELNAnalytics (routers/sgchecks.py); the stage-gate script writes Clappia (V7).
const SG_TABS = [['review', 'Review log'], ['dev', 'Development check'], ['norms', 'Norms check'], ['process', 'Process data']];
const sgCell = { padding: '7px 10px', color: C.blue, verticalAlign: 'top', fontSize: '12px' };
const sgTh = { padding: '8px 10px', textAlign: 'left', color: C.white, fontSize: '10px', fontWeight: 700, letterSpacing: '0.5px', whiteSpace: 'nowrap' };
const sgMissing = { background: '#fdecea', border: `1.5px solid ${C.danger}` };

// apiFetch, but a refusal keeps the server's reason ("cannot finalise: 2 incomplete line(s)")
async function sgFetch(path, opts = {}) {
  const res = await fetch(`${API_BASE}${path}`, opts);
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try { const j = await res.json(); if (j?.detail) detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not JSON */ }
    throw new Error(detail);
  }
  return res.json();
}

function numOrNull(v) {
  const s = String(v ?? '').trim();
  if (s === '') return null;
  const n = parseFloat(s);
  return Number.isFinite(n) ? n : null;
}

function listOf(text) {
  return String(text || '').split(',').map(s => s.trim()).filter(Boolean);
}

function fmt(v, digits = 4) {
  if (v === null || v === undefined || v === '') return '—';
  const n = Number(v);
  return Number.isFinite(n) ? String(parseFloat(n.toFixed(digits))) : String(v);
}

function StageGateTabs({ projectCode, user }) {
  const [tab, setTab] = useState('review');
  return (
    <div style={{ fontFamily: FONT }}>
      <div style={{ display: 'flex', gap: '6px', padding: '14px 28px 0', borderBottom: `2px solid ${C.ice}` }}>
        {SG_TABS.map(([key, label]) => (
          <button key={key} onClick={() => setTab(key)} style={{ background: tab === key ? C.navy : C.white, color: tab === key ? C.white : C.blue, border: `1.5px solid ${tab === key ? C.navy : C.border}`, borderBottom: 'none', borderRadius: '6px 6px 0 0', padding: '7px 14px', fontFamily: FONT, fontSize: '12px', fontWeight: 600, cursor: 'pointer' }}>{label}</button>
        ))}
      </div>
      {tab === 'review'  && <ReviewLogPanel projectCode={projectCode} user={user} />}
      {tab === 'dev'     && <DevCheckPanel projectCode={projectCode} user={user} />}
      {tab === 'norms'   && <NormsCheckPanel projectCode={projectCode} user={user} />}
      {tab === 'process' && <ProcessDataPanel projectCode={projectCode} />}
    </div>
  );
}

const EMPTY_DEV_FORM = { product_name: '', cas_number: '', key_cas: '', reaction_terms: '', route_text: '' };

function DevProjectList({ projects, extra }) {
  if (!projects?.length) return <div style={{ color: C.textSub, fontSize: '12px' }}>No hits.</div>;
  return (
    <table style={{ width: '100%', borderCollapse: 'collapse', marginBottom: '6px' }}>
      <tbody>
        {projects.map(p => (
          <tr key={p.project_code} style={{ borderBottom: `1px solid ${C.ice}` }}>
            <td style={{ ...sgCell, fontFamily: 'monospace', fontWeight: 700, width: '90px' }}>{p.project_code}</td>
            <td style={sgCell}>{p.project_title || '—'}</td>
            <td style={{ ...sgCell, color: C.textDim }}>{extra ? extra(p) : null}</td>
            <td style={{ ...sgCell, color: C.textDim, fontFamily: 'monospace', fontSize: '11px' }}>{(p.experiments || []).join(', ')}{p.experiment_count > (p.experiments || []).length ? ` … (${p.experiment_count})` : ''}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function DevCheckPanel({ projectCode, user }) {
  const [form, setForm]       = useState(EMPTY_DEV_FORM);
  const [inEln, setInEln]     = useState(null);
  const [result, setResult]   = useState(null);
  const [checks, setChecks]   = useState(null);
  const [note, setNote]       = useState('');
  const [busy, setBusy]       = useState(false);
  const [error, setError]     = useState(null);
  const me = user?.userDetails || '';

  const loadChecks = useCallback(() => {
    sgFetch(`/api/sg/dev-check/${encodeURIComponent(projectCode)}`).then(setChecks).catch(e => setError(e.message));
  }, [projectCode]);

  useEffect(() => {
    loadChecks();
    sgFetch(`/api/sg/dev-check/prefill/${encodeURIComponent(projectCode)}`).then(p => {
      setInEln(p.in_eln);
      setForm(f => ({ ...f, product_name: f.product_name || p.product_name || '', cas_number: f.cas_number || p.cas_number || '', key_cas: f.key_cas || (p.key_cas || []).join(', ') }));
    }).catch(e => setError(e.message));
  }, [projectCode, loadChecks]);

  const body = () => ({ project_code: projectCode, product_name: form.product_name, cas_number: form.cas_number,
    key_cas: listOf(form.key_cas), reaction_terms: listOf(form.reaction_terms), route_text: form.route_text });
  const act = async (what, call) => {
    setBusy(true); setError(null);
    try { return await call(); } catch (e) { setError(`${what} failed: ${e.message}`); return null; } finally { setBusy(false); }
  };
  const runCheck = () => act('Run check', async () => setResult(await sgFetch('/api/sg/dev-check/run', reviewJson('POST', body()))));
  const save = () => act('Save', async () => { const c = await sgFetch('/api/sg/dev-check', reviewJson('POST', { ...body(), created_by: me })); setResult(c.evidence); loadChecks(); });
  const confirm = (id, type) => act('Confirm', async () => { await sgFetch(`/api/sg/dev-check/${id}`, reviewJson('PATCH', { action: 'confirm', confirmed_type: type, confirmed_by: me, note })); setNote(''); loadChecks(); });
  const reopen = (id) => act('Reopen', async () => { await sgFetch(`/api/sg/dev-check/${id}`, reviewJson('PATCH', { action: 'reopen' })); loadChecks(); });

  const input = (key, label, width, area) => (
    <div style={{ width }}>
      <label style={reviewLabel}>{label}</label>
      {area ? <textarea rows={2} value={form[key]} onChange={e => setForm(f => ({ ...f, [key]: e.target.value }))} style={{ ...reviewInput, width: '100%', resize: 'vertical' }} />
            : <input value={form[key]} onChange={e => setForm(f => ({ ...f, [key]: e.target.value }))} style={{ ...reviewInput, width: '100%' }} />}
    </div>
  );
  const latest = checks?.latest;
  const ev = result;
  const sem = ev?.same_reaction_type?.semantic;

  return (
    <div style={{ padding: '20px 28px' }}>
      <div style={{ color: C.navy, fontSize: '16px', fontWeight: 800, marginBottom: '4px' }}>Development check — {projectCode}</div>
      <div style={{ color: C.textDim, fontSize: '12px', marginBottom: '12px' }}>
        Familiarization is suggested when the same product was made before; the R&amp;D lead confirms the type.
        {inEln === false && ' This code has no ELN data: type the inputs.'}
      </div>
      {error && <div style={{ color: C.danger, fontSize: '12px', marginBottom: '10px' }}>{error}</div>}
      <div style={{ background: C.ice, border: `1.5px solid ${C.border}`, borderRadius: '8px', padding: '14px', marginBottom: '16px', display: 'flex', flexWrap: 'wrap', gap: '12px', alignItems: 'flex-end' }}>
        {input('product_name', 'Product name', '240px')}
        {input('cas_number', 'Product CAS', '140px')}
        {input('key_cas', 'Key starting-material CAS (comma separated)', '320px')}
        {input('reaction_terms', 'Reaction terms (comma separated, e.g. nitration, Suzuki)', '360px')}
        {input('route_text', 'Route (free text)', '100%', true)}
        <button disabled={busy} onClick={runCheck} style={reviewBtn(true)}>Run check</button>
        <button disabled={busy || !ev} onClick={save} style={reviewBtn(false)}>Save</button>
      </div>

      {ev && (
        <div style={{ marginBottom: '18px' }}>
          <div style={{ color: C.navy, fontSize: '14px', fontWeight: 800, marginBottom: '8px' }}>
            Suggestion: {ev.suggestion} <span style={{ color: C.textDim, fontWeight: 600, fontSize: '12px' }}>· similar chemistry in {ev.similar_chemistry} project(s)</span>
          </div>
          <div style={{ color: C.navy, fontSize: '13px', fontWeight: 700, margin: '10px 0 4px' }}>1. Same product ({ev.same_product.count})</div>
          {ev.same_product.note && <div style={{ color: C.textSub, fontSize: '12px' }}>{ev.same_product.note}</div>}
          <DevProjectList projects={ev.same_product.projects} extra={p => (p.matched_by || []).join(', ')} />
          <div style={{ color: C.navy, fontSize: '13px', fontWeight: 700, margin: '10px 0 4px' }}>2. Shared starting materials ({ev.shared_starting_materials.count})</div>
          <DevProjectList projects={ev.shared_starting_materials.projects} extra={p => (p.cas_matched || []).join(', ')} />
          {(ev.shared_starting_materials.common || []).map(c => (
            <div key={c.cas_number} style={{ color: C.textSub, fontSize: '12px' }}>{c.cas_number}: common, not counted (used in {c.projects_using} of {c.total_projects} ELN projects, {c.share_pct}%)</div>
          ))}
          <div style={{ color: C.navy, fontSize: '13px', fontWeight: 700, margin: '10px 0 4px' }}>3a. Same reaction type: keywords</div>
          {(ev.same_reaction_type.keywords || []).length === 0 && <div style={{ color: C.textSub, fontSize: '12px' }}>No reaction terms given.</div>}
          {(ev.same_reaction_type.keywords || []).map(k => (
            <div key={k.term}><div style={{ color: C.blue, fontSize: '12px', fontWeight: 600 }}>“{k.term}” ({k.count})</div><DevProjectList projects={k.projects} /></div>
          ))}
          <div style={{ color: C.navy, fontSize: '13px', fontWeight: 700, margin: '10px 0 4px' }}>3b. Same reaction type: AI Search ({sem?.strong_count || 0} strong)</div>
          {sem?.error && <div style={{ color: C.danger, fontSize: '12px' }}>{sem.error}</div>}
          {sem?.note && <div style={{ color: C.textSub, fontSize: '12px' }}>{sem.note}</div>}
          {(sem?.hits || []).map((h, i) => (
            <div key={i} style={{ fontSize: '12px', color: h.strong ? C.navy : C.textDim, fontWeight: h.strong ? 700 : 400 }}>
              {h.project_code} · <span style={{ fontFamily: 'monospace' }}>{h.exp_number_full}</span> · score {fmt(h.reranker_score, 2)}{h.strong ? ' (strong)' : ''} — {h.title || ''}
            </div>
          ))}
        </div>
      )}

      <div style={{ color: C.navy, fontSize: '14px', fontWeight: 800, margin: '14px 0 8px' }}>Saved checks</div>
      {!latest ? <div style={{ color: C.textSub, fontSize: '12px' }}>No saved check yet.</div> : (
        <div style={{ border: `1.5px solid ${C.border}`, borderRadius: '8px', padding: '12px', marginBottom: '12px' }}>
          <div style={{ fontSize: '13px', color: C.blue }}>
            #{latest.check_id} · suggestion <b>{latest.suggestion}</b> · saved by {latest.created_by} {latest.created_at?.slice(0, 10)}
          </div>
          {latest.confirmed_type ? (
            <div style={{ marginTop: '8px', fontSize: '13px', color: C.navy }}>
              Confirmed as <b>{latest.confirmed_type}</b> by {latest.confirmed_by} {latest.confirmed_at?.slice(0, 10)}{latest.note ? ` — ${latest.note}` : ''}
              <button disabled={busy} onClick={() => reopen(latest.check_id)} style={{ ...reviewBtn(false), marginLeft: '12px' }}>Reopen</button>
            </div>
          ) : (
            <div style={{ marginTop: '8px', display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
              <input value={note} onChange={e => setNote(e.target.value)} placeholder="Note (optional)" style={{ ...reviewInput, width: '320px' }} />
              <button disabled={busy} onClick={() => confirm(latest.check_id, 'Development')} style={reviewBtn(true)}>Confirm as Development</button>
              <button disabled={busy} onClick={() => confirm(latest.check_id, 'Familiarization')} style={reviewBtn(true)}>Confirm as Familiarization</button>
            </div>
          )}
        </div>
      )}
      {(checks?.history || []).map(h => (
        <div key={h.check_id} style={{ fontSize: '12px', color: C.textDim, marginBottom: '3px' }}>
          #{h.check_id} · {h.created_at?.slice(0, 10)} · suggestion {h.suggestion}{h.confirmed_type ? ` · confirmed ${h.confirmed_type} by ${h.confirmed_by}` : ' · not confirmed'}
        </div>
      ))}
    </div>
  );
}

const EMPTY_NORMS_LINE = { rm_name: '', cas_number: '', final_norm_kg_per_kg: '', eln_mass_mg: '', eln_volume_ml: '', density_g_per_ml: '', actual_kg: '', actual_kg_source: null };

// the inputs a line still needs (the server decides; this only highlights cells before a save)
function normsLineMissing(l, productKg) {
  const m = [];
  const typed = l.actual_kg_source === 'typed' && numOrNull(l.actual_kg) !== null;
  if (!typed && numOrNull(l.eln_mass_mg) === null && !(numOrNull(l.eln_volume_ml) !== null && numOrNull(l.density_g_per_ml) !== null)) {
    m.push(numOrNull(l.eln_volume_ml) !== null ? 'density' : 'actual');
  }
  if (!numOrNull(l.final_norm_kg_per_kg)) m.push('norm');
  if (!numOrNull(productKg)) m.push('product');
  return m;
}

function NormsCheckPanel({ projectCode, user }) {
  const [experiments, setExperiments] = useState([]);
  const [selected, setSelected]       = useState([]);
  const [check, setCheck]             = useState(null);       // the saved check (server figures)
  const [history, setHistory]         = useState([]);
  const [lines, setLines]             = useState([]);
  const [productKg, setProductKg]     = useState('');
  const [productSrc, setProductSrc]   = useState(null);
  const [tolerance, setTolerance]     = useState('10');
  const [otherUnits, setOtherUnits]   = useState([]);
  const [dirty, setDirty]             = useState(false);
  const [busy, setBusy]               = useState(false);
  const [error, setError]             = useState(null);
  const me = user?.userDetails || '';

  const fromCheck = useCallback((c) => {
    setCheck(c);
    if (!c) return;
    setSelected(c.experiment_ids || []);
    setProductKg(c.product_kg ?? ''); setProductSrc(c.product_kg_source); setTolerance(String(c.tolerance_pct ?? 10));
    setLines((c.lines || []).map(l => ({ ...EMPTY_NORMS_LINE, ...Object.fromEntries(Object.entries(l).map(([k, v]) => [k, v ?? ''])), actual_kg_source: l.actual_kg_source })));
    setDirty(false);
  }, []);
  const load = useCallback(() => {
    sgFetch(`/api/sg/norms/${encodeURIComponent(projectCode)}`).then(d => { fromCheck(d.latest); setHistory(d.history || []); }).catch(e => setError(e.message));
  }, [projectCode, fromCheck]);
  useEffect(() => {
    load();
    apiFetch(`/api/experiments?project_code=${encodeURIComponent(projectCode)}&limit=500`).then(setExperiments).catch(() => setExperiments([]));
  }, [projectCode, load]);

  const act = async (what, call) => {
    setBusy(true); setError(null);
    try { await call(); } catch (e) { setError(`${what} failed: ${e.message}`); } finally { setBusy(false); }
  };
  const loadFromEln = () => act('Load from ELN', async () => {
    const d = await sgFetch(`/api/sg/norms/candidates/${encodeURIComponent(projectCode)}?experiments=${selected.join(',')}`);
    setLines(d.materials.filter(m => m.eln_mass_mg !== null || m.eln_volume_ml !== null || m.other_units).map(m => ({
      ...EMPTY_NORMS_LINE, rm_name: m.rm_name || '', cas_number: m.cas_number || '',
      eln_mass_mg: m.eln_mass_mg ?? '', eln_volume_ml: m.eln_volume_ml ?? '' })));
    setOtherUnits(d.materials.filter(m => m.other_units).map(m => `${m.rm_name || m.cas_number}: ${Object.entries(m.other_units).map(([u, v]) => `${v} (${u})`).join(', ')}`));
    setProductKg(d.product_kg ?? ''); setProductSrc(d.product_kg !== null ? 'ELN' : null);
    setDirty(true);
  });
  const payload = () => ({
    experiment_ids: selected, tolerance_pct: numOrNull(tolerance) ?? 10, product_kg: numOrNull(productKg), product_kg_source: numOrNull(productKg) === null ? null : (productSrc || 'typed'),
    lines: lines.map(l => ({ rm_name: l.rm_name, cas_number: l.cas_number, final_norm_kg_per_kg: numOrNull(l.final_norm_kg_per_kg),
      eln_mass_mg: numOrNull(l.eln_mass_mg), eln_volume_ml: numOrNull(l.eln_volume_ml), density_g_per_ml: numOrNull(l.density_g_per_ml),
      actual_kg: l.actual_kg_source === 'typed' ? numOrNull(l.actual_kg) : null, actual_kg_source: l.actual_kg_source === 'typed' ? 'typed' : null })),
  });
  const saveDraft = () => act('Save draft', async () => {
    const c = check && check.status === 'Draft'
      ? await sgFetch(`/api/sg/norms/${check.check_id}`, reviewJson('PUT', payload()))
      : await sgFetch('/api/sg/norms', reviewJson('POST', { ...payload(), project_code: projectCode, created_by: me }));
    fromCheck(c); load();
  });
  const finalise = () => act('Finalise', async () => { fromCheck(await sgFetch(`/api/sg/norms/${check.check_id}`, reviewJson('PATCH', { action: 'finalise', finalised_by: me }))); load(); });
  const reopen = () => act('Reopen', async () => { fromCheck(await sgFetch(`/api/sg/norms/${check.check_id}`, reviewJson('PATCH', { action: 'reopen' }))); load(); });
  const newCheck = () => { setCheck(null); setLines([]); setProductKg(''); setProductSrc(null); setOtherUnits([]); setDirty(false); };

  const edit = (i, key, v) => {
    setLines(ls => ls.map((l, j) => j !== i ? l : (key === 'actual_kg' ? { ...l, actual_kg: v, actual_kg_source: String(v).trim() === '' ? null : 'typed' } : { ...l, [key]: v })));
    setDirty(true);
  };
  const final = check?.status === 'Final';
  const server = (i) => (!dirty && check?.lines?.[i]) || null;
  const toggle = (id) => { setSelected(s => s.includes(id) ? s.filter(x => x !== id) : [...s, id]); setDirty(true); };
  const cellInput = (i, key, width, bad) => (
    <input disabled={final} value={lines[i][key] ?? ''} onChange={e => edit(i, key, e.target.value)} style={{ ...reviewInput, width, padding: '4px 6px', fontSize: '12px', ...(bad ? sgMissing : {}) }} />
  );

  return (
    <div style={{ padding: '20px 28px' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: '12px', flexWrap: 'wrap', marginBottom: '6px' }}>
        <div style={{ color: C.navy, fontSize: '16px', fontWeight: 800 }}>Norms check — {projectCode}</div>
        {check && <span style={{ background: final ? C.navy : C.cyan, color: final ? C.white : C.navy, borderRadius: '10px', padding: '2px 10px', fontSize: '11px', fontWeight: 700 }}>
          #{check.check_id} {check.status}{check.result ? ` · ${check.result}` : ''}</span>}
        {check && <button onClick={newCheck} disabled={busy} style={{ ...reviewBtn(false), marginLeft: 'auto' }}>New check</button>}
      </div>
      <div style={{ color: C.textDim, fontSize: '12px', marginBottom: '12px' }}>
        Pick the final-condition experiments, load RM quantities from ELN, type the final norms and anything missing. Every value stays editable until the check is finalised. Within ±{tolerance}% passes.
      </div>
      {error && <div style={{ color: C.danger, fontSize: '12px', marginBottom: '10px' }}>{error}</div>}

      <div style={{ background: C.ice, border: `1.5px solid ${C.border}`, borderRadius: '8px', padding: '12px', marginBottom: '14px' }}>
        <div style={{ ...reviewLabel, marginBottom: '6px' }}>Experiments ({selected.length} chosen)</div>
        {experiments.length === 0 ? <div style={{ color: C.textSub, fontSize: '12px' }}>No ELN experiments for this code: add lines by hand.</div> : (
          <div style={{ maxHeight: '150px', overflowY: 'auto', display: 'flex', flexWrap: 'wrap', gap: '4px 14px' }}>
            {experiments.map(e => (
              <label key={e.experiment_id} style={{ fontSize: '12px', color: C.blue, display: 'flex', gap: '4px', alignItems: 'center', fontFamily: 'monospace' }}>
                <input type="checkbox" disabled={final} checked={selected.includes(e.experiment_id)} onChange={() => toggle(e.experiment_id)} />{e.exp_number_full}
              </label>
            ))}
          </div>
        )}
        <button disabled={busy || final || selected.length === 0} onClick={loadFromEln} style={{ ...reviewBtn(true), marginTop: '8px' }}>Load from ELN</button>
      </div>

      <div style={{ display: 'flex', gap: '14px', alignItems: 'flex-end', flexWrap: 'wrap', marginBottom: '10px' }}>
        <div>
          <label style={reviewLabel}>Product kg {productSrc ? `(${productSrc})` : ''}</label>
          <input disabled={final} value={productKg} onChange={e => { setProductKg(e.target.value); setProductSrc('typed'); setDirty(true); }} style={{ ...reviewInput, width: '120px', ...(!numOrNull(productKg) ? sgMissing : {}) }} />
        </div>
        <div>
          <label style={reviewLabel}>Tolerance ±%</label>
          <input disabled={final} value={tolerance} onChange={e => { setTolerance(e.target.value); setDirty(true); }} style={{ ...reviewInput, width: '70px' }} />
        </div>
        <button disabled={busy || final} onClick={() => { setLines(ls => [...ls, { ...EMPTY_NORMS_LINE }]); setDirty(true); }} style={reviewBtn(false)}>+ Add line</button>
        <button disabled={busy || final} onClick={saveDraft} style={reviewBtn(true)}>Save draft</button>
        <button disabled={busy || final || !check || dirty} title={dirty ? 'Save the draft first' : ''} onClick={finalise} style={reviewBtn(true)}>Finalise</button>
        <button disabled={busy || !final} onClick={reopen} style={reviewBtn(false)}>Reopen</button>
        {dirty && <span style={{ color: C.textSub, fontSize: '12px' }}>Unsaved changes: Save draft to recompute.</span>}
      </div>
      {otherUnits.length > 0 && <div style={{ color: C.textSub, fontSize: '12px', marginBottom: '8px' }}>Other ELN units (type actual kg): {otherUnits.join('; ')}</div>}

      <div style={{ overflowX: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <thead>
            <tr style={{ background: C.navy }}>
              {['RM', 'CAS', 'FINAL NORM KG/KG', 'ELN MASS (MG)'].map(h => <th key={h} style={sgTh}>{h}</th>)}
              <th style={sgTh} title="ELN stores µL; shown ÷1000">ELN VOLUME (ML)</th>
              {['DENSITY G/ML', 'ACTUAL KG', 'ACTUAL KG/KG', 'DEVIATION %', `WITHIN ±${tolerance}%`, ''].map(h => <th key={h} style={sgTh}>{h}</th>)}
            </tr>
          </thead>
          <tbody>
            {lines.length === 0 && <tr><td colSpan={11} style={{ ...sgCell, color: C.textSub }}>No lines yet.</td></tr>}
            {lines.map((l, i) => {
              const miss = normsLineMissing(l, productKg);
              const s = server(i);
              const typed = l.actual_kg_source === 'typed';
              return (
                <tr key={i} style={{ borderBottom: `1px solid ${C.ice}`, background: i % 2 === 0 ? C.white : C.ice }}>
                  <td style={sgCell}>{cellInput(i, 'rm_name', '170px', !l.rm_name && !l.cas_number)}</td>
                  <td style={sgCell}>{cellInput(i, 'cas_number', '95px')}</td>
                  <td style={sgCell}>{cellInput(i, 'final_norm_kg_per_kg', '80px', miss.includes('norm'))}</td>
                  <td style={sgCell}>{cellInput(i, 'eln_mass_mg', '95px', miss.includes('actual'))}</td>
                  <td style={sgCell} title="ELN stores µL; shown ÷1000">{cellInput(i, 'eln_volume_ml', '80px', miss.includes('actual'))}</td>
                  <td style={sgCell}>{cellInput(i, 'density_g_per_ml', '65px', miss.includes('density'))}</td>
                  <td style={sgCell}>
                    {cellInput(i, 'actual_kg', '85px', miss.includes('actual'))}
                    <div style={{ color: C.textSub, fontSize: '10px', marginTop: '2px' }}>{typed ? 'typed' : s?.actual_kg != null ? `ELN: ${fmt(s.actual_kg, 6)}` : 'from ELN on save'}</div>
                  </td>
                  <td style={sgCell}>{fmt(s?.actual_kg_per_kg, 6)}</td>
                  <td style={sgCell}>{s?.deviation_pct != null ? `${s.deviation_pct > 0 ? '+' : ''}${fmt(s.deviation_pct, 2)}` : '—'}</td>
                  <td style={{ ...sgCell, fontWeight: 700, color: s?.within_tolerance === false ? C.danger : C.navy }}>
                    {s ? (s.incomplete ? 'incomplete' : s.within_tolerance ? 'Yes' : 'No') : miss.length ? 'incomplete' : '—'}
                  </td>
                  <td style={sgCell}>{!final && <button onClick={() => { setLines(ls => ls.filter((_, j) => j !== i)); setDirty(true); }} style={reviewBtn(false)} title="Delete line">✕</button>}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {check?.result && <div style={{ marginTop: '12px', fontSize: '14px', fontWeight: 800, color: check.result === 'Pass' ? C.navy : C.danger }}>Result: {check.result} — finalised by {check.finalised_by} {check.finalised_at?.slice(0, 10)}</div>}
      {history.length > 0 && <div style={{ marginTop: '14px' }}>
        {history.map(h => <div key={h.check_id} style={{ fontSize: '12px', color: C.textDim }}>#{h.check_id} · {h.created_at?.slice(0, 10)} · {h.status}{h.result ? ` · ${h.result}` : ''}</div>)}
      </div>}
    </div>
  );
}

function ProcessDataPanel({ projectCode }) {
  const [data, setData]   = useState(null);
  const [error, setError] = useState(null);
  useEffect(() => {
    sgFetch(`/api/sg/process-data/${encodeURIComponent(projectCode)}`).then(setData).catch(e => setError(e.message));
  }, [projectCode]);
  if (error) return <div style={{ padding: '20px 28px', color: C.danger }}>Error: {error}</div>;
  if (!data) return <div style={{ padding: '20px 28px', color: C.textDim }}>Loading process data…</div>;
  const c = data.completeness;
  const n = c.experiments;
  return (
    <div style={{ padding: '20px 28px' }}>
      <div style={{ color: C.navy, fontSize: '16px', fontWeight: 800, marginBottom: '6px' }}>Process data — {projectCode}</div>
      <div style={{ color: C.blue, fontSize: '13px', fontWeight: 600, marginBottom: '12px' }}>
        Dry weight in {c.with_dry_weight} of {n} experiments · yield in {c.with_yield} of {n} · purity in {c.with_purity} of {n} · procedure steps in {c.with_procedure_steps} of {n}
        {c.truncated && <span style={{ color: C.textSub, fontWeight: 400 }}> (newest {n} of {c.total_experiments})</span>}
      </div>
      {n === 0 ? <div style={{ color: C.textSub, fontSize: '12px' }}>No ELN experiments for this code.</div> : (
        <div style={{ overflowX: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse' }}>
            <thead>
              <tr style={{ background: C.navy }}>
                {['EXPERIMENT', 'DATE', 'STATUS', 'PRODUCT', 'DRY WT (G)', 'CRUDE %', 'PURIFIED %', 'PURITY %', 'E-FACTOR', 'ATOM ECON.', 'STEPS', 'MAX °C'].map(h => <th key={h} style={sgTh}>{h}</th>)}
              </tr>
            </thead>
            <tbody>
              {data.experiments.map((e, i) => (
                <tr key={e.experiment_id} style={{ borderBottom: `1px solid ${C.ice}`, background: i % 2 === 0 ? C.white : C.ice }}>
                  <td style={{ ...sgCell, fontFamily: 'monospace', fontWeight: 700 }}>{e.exp_number_full}</td>
                  <td style={{ ...sgCell, whiteSpace: 'nowrap' }}>{e.date ? String(e.date).slice(0, 10) : '—'}</td>
                  <td style={sgCell}>{e.status === 2 ? 'DONE' : e.status === 1 ? 'ACTIVE' : e.status ?? '—'}</td>
                  <td style={sgCell}>{e.product_name || '—'}</td>
                  <td style={sgCell}>{e.dry_wt_mg != null ? fmt(e.dry_wt_mg / 1000, 3) : '—'}</td>
                  <td style={sgCell}>{fmt(e.crude_yield, 2)}</td>
                  <td style={sgCell}>{fmt(e.purified_yield, 2)}</td>
                  <td style={sgCell}>{fmt(e.purity, 2)}</td>
                  <td style={sgCell}>{fmt(e.e_factor, 2)}</td>
                  <td style={sgCell}>{fmt(e.atom_economy, 2)}</td>
                  <td style={sgCell}>{e.procedure_steps || '—'}</td>
                  <td style={sgCell}>{fmt(e.max_temperature, 1)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

// ── Experiment detail panel ───────────────────────────────────────────────────
function ExperimentDetailPanel({ experiment, onClose }) {
  const [detail, setDetail] = useState(null);
  const [loading, setLoading] = useState(true);
  const [tab, setTab] = useState('materials');

  useEffect(() => {
    apiFetch(`/api/experiments/${experiment.experiment_id}`)
      .then(setDetail).catch(() => setDetail(null)).finally(() => setLoading(false));
  }, [experiment.experiment_id]);

  const tabs = ['materials','products','procedure','tlc'];

  return (
    <div style={{ position: 'fixed', top: 0, right: 0, width: '580px', height: '100vh', background: C.white, borderLeft: `2px solid ${C.border}`, boxShadow: '-8px 0 32px rgba(0,11,54,0.15)', display: 'flex', flexDirection: 'column', zIndex: 1000, fontFamily: FONT }}>
      {/* Header */}
      <div style={{ padding: '18px 22px', borderBottom: `2px solid ${C.ice}`, background: C.navy, flexShrink: 0 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
          <div>
            <div style={{ color: C.cyan, fontSize: '10px', letterSpacing: '1.2px', fontWeight: 600, marginBottom: '5px' }}>EXPERIMENT DETAIL</div>
            <div style={{ color: C.white, fontWeight: 800, fontSize: '15px', fontFamily: 'monospace' }}>{experiment.exp_number_full}</div>
            <div style={{ color: 'rgba(157,209,241,0.8)', fontSize: '12px', marginTop: '3px', fontWeight: 500 }}>{experiment.title}</div>
          </div>
          <button onClick={onClose} style={{ background: 'rgba(157,209,241,0.15)', border: `1px solid rgba(157,209,241,0.3)`, color: C.cyan, fontSize: '18px', cursor: 'pointer', lineHeight: 1, padding: '4px 8px', borderRadius: '4px' }}>×</button>
        </div>
        {detail?.objective && (
          <div style={{ marginTop: '12px', background: 'rgba(157,209,241,0.1)', border: `1px solid rgba(157,209,241,0.3)`, borderLeft: `3px solid ${C.cyan}`, borderRadius: '4px', padding: '8px 12px', fontSize: '12px', color: C.cyan, lineHeight: '1.5' }}>
            <strong>Objective:</strong> {detail.objective}
          </div>
        )}
      </div>

      {/* Tabs */}
      <div style={{ display: 'flex', borderBottom: `2px solid ${C.ice}`, flexShrink: 0, background: C.white }}>
        {tabs.map(t => (
          <button key={t} onClick={() => setTab(t)} style={{ background: 'transparent', border: 'none', borderBottom: `3px solid ${tab===t?C.navy:'transparent'}`, color: tab===t?C.navy:C.textDim, padding: '11px 18px', fontSize: '12px', cursor: 'pointer', fontWeight: tab===t?700:500, textTransform: 'uppercase', letterSpacing: '0.5px', fontFamily: FONT, transition: 'all 0.15s' }}>{t}</button>
        ))}
      </div>

      {/* Content */}
      <div style={{ flex: 1, overflowY: 'auto', padding: '18px 22px' }}>
        {loading ? <div style={{ color: C.textDim }}>Loading…</div>
         : !detail ? <div style={{ color: C.danger }}>Could not load detail.</div>
         : (
          <>
            {tab === 'materials' && (
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px' }}>
                <thead><tr style={{ background: C.navy }}>{['NAME','CAS','QTY','MOLES','RATIO','KSM'].map(h=><th key={h} style={{padding:'7px 10px',color:C.white,textAlign:'left',fontSize:'10px',fontWeight:700,letterSpacing:'0.5px'}}>{h}</th>)}</tr></thead>
                <tbody>{(detail.materials||[]).map((m,i)=>(
                  <tr key={i} style={{borderBottom:`1px solid ${C.ice}`,background:i%2===0?C.white:C.ice}}>
                    <td style={{padding:'8px 10px',color:C.blue,fontWeight:500}}>{m.raw_material_name}</td>
                    <td style={{padding:'8px 10px',color:C.textDim,fontFamily:'monospace',fontSize:'11px'}}>{m.cas_number||'—'}</td>
                    <td style={{padding:'8px 10px',color:C.textDim}}>{m.quantity||'—'}</td>
                    <td style={{padding:'8px 10px',color:C.textDim}}>{m.moles||'—'}</td>
                    <td style={{padding:'8px 10px',color:C.textDim}}>{m.ratio||'—'}</td>
                    <td style={{padding:'8px 10px'}}>{m.is_limiting_agent?<span style={{background:C.navy,color:C.white,borderRadius:'8px',padding:'2px 8px',fontSize:'10px',fontWeight:700}}>KSM</span>:''}</td>
                  </tr>
                ))}</tbody>
              </table>
            )}
            {tab === 'products' && (
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px' }}>
                <thead><tr style={{ background: C.navy }}>{['NAME','DRY WT','CRUDE YIELD','PURITY','E-FACTOR'].map(h=><th key={h} style={{padding:'7px 10px',color:C.white,textAlign:'left',fontSize:'10px',fontWeight:700,letterSpacing:'0.5px'}}>{h}</th>)}</tr></thead>
                <tbody>{(detail.products||[]).map((p,i)=>(
                  <tr key={i} style={{borderBottom:`1px solid ${C.ice}`,background:i%2===0?C.white:C.ice}}>
                    <td style={{padding:'8px 10px',color:C.blue,fontWeight:500}}>{p.product_name}</td>
                    <td style={{padding:'8px 10px',color:C.textDim}}>{p.dry_wt?`${p.dry_wt} g`:'—'}</td>
                    <td style={{padding:'8px 10px',color:C.textDim}}>{p.crude_yield?`${p.crude_yield}%`:'—'}</td>
                    <td style={{padding:'8px 10px',color:C.textDim}}>{p.purity?`${p.purity}%`:'—'}</td>
                    <td style={{padding:'8px 10px',color:C.textDim}}>{p.e_factor_actual||'—'}</td>
                  </tr>
                ))}</tbody>
              </table>
            )}
            {tab === 'procedure' && (
              <div>{(detail.procedure||[]).map((s,i)=>(
                <div key={i} style={{marginBottom:'10px',padding:'12px 14px',background:C.ice,borderRadius:'6px',border:`1px solid ${C.border}`,fontSize:'13px',color:C.blue,lineHeight:'1.6'}}>
                  <div style={{color:C.navy,fontSize:'10px',fontWeight:700,letterSpacing:'0.5px',marginBottom:'5px'}}>STEP {s.step_order||i+1}{s.operation?` — ${s.operation}`:''}</div>
                  {s.observations && <div>{s.observations}</div>}
                  {(s.temperature||s.time_value||s.quantity) && (
                    <div style={{display:'flex',gap:'16px',marginTop:'6px',fontSize:'11px',color:C.textDim}}>
                      {s.temperature && <span>🌡 {s.temperature}</span>}
                      {s.time_value  && <span>⏱ {s.time_value}</span>}
                      {s.quantity    && <span>⚖ {s.quantity}</span>}
                    </div>
                  )}
                </div>
              ))}</div>
            )}
            {tab === 'tlc' && (
              <div>{(detail.tlc||[]).map((t,i)=>(
                <div key={i} style={{marginBottom:'12px',padding:'12px 14px',background:C.ice,borderRadius:'6px',border:`1px solid ${C.border}`}}>
                  <div style={{color:C.navy,fontWeight:700,fontSize:'13px',marginBottom:'6px'}}>{t.plate_title||`Plate ${i+1}`}</div>
                  {t.plate_notes && <div style={{color:C.textDim,fontSize:'12px',marginBottom:'8px'}}>{t.plate_notes}</div>}
                  <div style={{display:'flex',gap:'12px',flexWrap:'wrap'}}>
                    {[['A',t.spot_a_notes,t.rf1],['B',t.spot_b_notes,t.rf2],['C',t.spot_c_notes,t.rf3],['D',t.spot_d_notes,t.rf4]]
                      .filter(([,notes,rf]) => notes || rf)
                      .map(([label,notes,rf]) => (
                        <div key={label} style={{background:C.white,border:`1px solid ${C.border}`,borderRadius:'6px',padding:'8px 12px',minWidth:'80px'}}>
                          <div style={{color:C.navy,fontWeight:700,fontSize:'11px'}}>Spot {label}</div>
                          {rf && <div style={{color:C.blue,fontWeight:600,fontSize:'14px',margin:'3px 0'}}>Rf {rf}</div>}
                          {notes && <div style={{color:C.textDim,fontSize:'11px'}}>{notes}</div>}
                        </div>
                      ))
                    }
                  </div>
                </div>
              ))}</div>
            )}
          </>
        )}
      </div>
    </div>
  );
}

// ── Experiments view ──────────────────────────────────────────────────────────
function ExperimentsView({ onSelectExperiment }) {
  const [experiments, setExperiments] = useState([]);
  const [loading, setLoading]         = useState(true);
  const [filter, setFilter]           = useState('');
  const [page, setPage]               = useState(0);
  const PAGE_SIZE = 50;

  useEffect(() => {
    apiFetch('/api/experiments?limit=500')
      .then(data => setExperiments(Array.isArray(data) ? data : data.experiments || []))
      .catch(() => setExperiments([]))
      .finally(() => setLoading(false));
  }, []);

  const filtered   = experiments.filter(e => !filter || [e.exp_number_full, e.title, e.author].some(v => v?.toLowerCase().includes(filter.toLowerCase())));
  const paged      = filtered.slice(page * PAGE_SIZE, (page+1) * PAGE_SIZE);
  const totalPages = Math.ceil(filtered.length / PAGE_SIZE);

  return (
    <div style={{ flex: 1, display: 'flex', flexDirection: 'column', overflow: 'hidden', background: C.white }}>
      <div style={{ padding: '24px 28px 16px', borderBottom: `2px solid ${C.ice}`, flexShrink: 0 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '12px' }}>
          <div>
            <h2 style={{ color: C.navy, fontFamily: FONT, fontSize: '22px', fontWeight: 800, margin: 0 }}>Experiments</h2>
            <div style={{ color: C.textDim, fontFamily: FONT, fontSize: '13px', marginTop: '4px' }}>Recent ELN entries · click any row for detail</div>
          </div>
          <input value={filter} onChange={e => { setFilter(e.target.value); setPage(0); }} placeholder="Filter by exp no., title, author…" style={{ background: C.ice, border: `1.5px solid ${C.border}`, borderRadius: '6px', padding: '8px 14px', color: C.blue, fontFamily: FONT, fontSize: '13px', width: '260px', outline: 'none' }} />
        </div>
      </div>

      {loading ? <div style={{ padding: '24px 28px', color: C.textDim, fontFamily: FONT }}>Loading…</div> : (
        <>
          <div style={{ flex: 1, overflowY: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontFamily: FONT, fontSize: '13px' }}>
              <thead>
                <tr style={{ background: C.navy }}>
                  {['EXP NUMBER','TITLE','AUTHOR','DATE','STATUS'].map(h=>(
                    <th key={h} style={{ padding: '10px 14px', textAlign: 'left', color: C.white, fontSize: '11px', fontWeight: 700, letterSpacing: '0.6px', position: 'sticky', top: 0 }}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {paged.map((e, i) => (
                  <tr key={e.experiment_id}
                    onClick={() => onSelectExperiment(e)}
                    style={{ borderBottom: `1px solid ${C.ice}`, cursor: 'pointer', background: i%2===0?C.white:C.ice }}
                    onMouseEnter={ev => ev.currentTarget.style.background = C.ice}
                    onMouseLeave={ev => ev.currentTarget.style.background = i%2===0?C.white:C.ice}
                  >
                    <td style={{ padding: '10px 14px', color: C.navy, fontWeight: 700, fontFamily: 'monospace', fontSize: '12px' }}>{e.exp_number_full}</td>
                    <td style={{ padding: '10px 14px', color: C.blue, maxWidth: '320px' }}><div style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{e.title||'—'}</div></td>
                    <td style={{ padding: '10px 14px', color: C.textDim }}>{e.author||'—'}</td>
                    <td style={{ padding: '10px 14px', color: C.textDim, whiteSpace: 'nowrap' }}>{e.created_date?e.created_date.slice(0,10):'—'}</td>
                    <td style={{ padding: '10px 14px' }}>
                      <span style={{ background: e.experiment_status===2?C.navy:C.ice, color: e.experiment_status===2?C.white:C.textDim, borderRadius: '10px', padding: '3px 12px', fontSize: '11px', fontWeight: 700 }}>
                        {e.experiment_status===2?'DONE':e.experiment_status===1?'ACTIVE':e.experiment_status||'—'}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {totalPages > 1 && (
            <div style={{ display: 'flex', gap: '8px', alignItems: 'center', padding: '12px 28px', borderTop: `1px solid ${C.ice}`, flexShrink: 0, background: C.white }}>
              <button disabled={page===0} onClick={() => setPage(p=>p-1)} style={{ background: C.ice, border: `1.5px solid ${C.border}`, color: C.blue, borderRadius: '6px', padding: '5px 14px', cursor: page===0?'default':'pointer', fontFamily: FONT, fontSize: '12px', fontWeight: 600 }}>← Prev</button>
              <span style={{ color: C.textDim, fontFamily: FONT, fontSize: '12px' }}>Page {page+1} of {totalPages} · {filtered.length} results</span>
              <button disabled={page>=totalPages-1} onClick={() => setPage(p=>p+1)} style={{ background: C.ice, border: `1.5px solid ${C.border}`, color: C.blue, borderRadius: '6px', padding: '5px 14px', cursor: page>=totalPages-1?'default':'pointer', fontFamily: FONT, fontSize: '12px', fontWeight: 600 }}>Next →</button>
            </div>
          )}
        </>
      )}
    </div>
  );
}

// ── Reports view ─────────────────────────────────────────────────────────────
function ReportsView() {
  const [reports, setReports]       = useState([]);
  const [loading, setLoading]       = useState(true);
  const [filter, setFilter]         = useState('');
  const [showGenForm, setShowGenForm] = useState(false);
  const [genCode, setGenCode]       = useState('');
  const [genBusy, setGenBusy]       = useState(false);
  const [toast, setToast]           = useState(null);

  const reload = () =>
    apiFetch('/api/ai/reports')
      .then(data => setReports(data.reports || []))
      .catch(() => setReports([]))
      .finally(() => setLoading(false));

  useEffect(() => { reload(); }, []);

  const showToast = (msg) => { setToast(msg); setTimeout(() => setToast(null), 4000); };

  const submitGenerate = async () => {
    if (!genCode.trim()) return;
    setGenBusy(true);
    try {
      await apiFetch('/api/ai/report', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ project_code: genCode.trim().toUpperCase(), triggered_by: 'manual' }),
      });
      showToast(`Generating report for ${genCode.trim().toUpperCase()}…`);
      setShowGenForm(false);
      setGenCode('');
      setTimeout(reload, 3000);
    } catch (e) {
      showToast(`Error: ${e.message}`);
    } finally {
      setGenBusy(false);
    }
  };

  const STATUS_STYLE = {
    complete: { background: C.cyan,    color: C.navy   },
    failed:   { background: C.danger,  color: C.white  },
    pending:  { background: C.ice,     color: C.textDim },
  };

  const filtered = reports.filter(r =>
    !filter ||
    [r.project_code, r.generated_by, r.topic].some(v => v?.toLowerCase().includes(filter.toLowerCase()))
  );

  return (
    <div style={{ flex: 1, display: 'flex', flexDirection: 'column', overflow: 'hidden', background: C.white }}>
      {toast && (
        <div style={{ position: 'fixed', bottom: '80px', right: '28px', background: C.navy, color: C.white, fontFamily: FONT, fontSize: '13px', fontWeight: 600, padding: '12px 20px', borderRadius: '8px', boxShadow: '0 4px 18px rgba(0,11,54,0.3)', zIndex: 9999, borderLeft: `4px solid ${C.cyan}`, maxWidth: '360px' }}>{toast}</div>
      )}
      <div style={{ padding: '24px 28px 16px', borderBottom: `2px solid ${C.ice}`, flexShrink: 0 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '12px' }}>
          <div>
            <h2 style={{ color: C.navy, fontFamily: FONT, fontSize: '22px', fontWeight: 800, margin: 0 }}>Reports</h2>
            <div style={{ color: C.textDim, fontFamily: FONT, fontSize: '13px', marginTop: '4px' }}>{reports.length} reports · analysis & meeting documents</div>
          </div>
          <div style={{ display: 'flex', gap: '10px', alignItems: 'center', flexWrap: 'wrap' }}>
            <input value={filter} onChange={e => setFilter(e.target.value)} placeholder="Filter by project code" style={{ background: C.ice, border: `1.5px solid ${C.border}`, borderRadius: '6px', padding: '8px 14px', color: C.blue, fontFamily: FONT, fontSize: '13px', width: '200px', outline: 'none' }} />
            {showGenForm ? (
              <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                <input autoFocus value={genCode} onChange={e => setGenCode(e.target.value.toUpperCase())} onKeyDown={e => e.key === 'Enter' && submitGenerate()} placeholder="Project code…" style={{ background: C.white, border: `1.5px solid ${C.border}`, borderRadius: '6px', padding: '8px 12px', color: C.blue, fontFamily: 'monospace', fontSize: '13px', width: '160px', outline: 'none' }} />
                <button onClick={submitGenerate} disabled={genBusy || !genCode.trim()} style={{ background: C.navy, border: 'none', color: C.white, borderRadius: '6px', padding: '8px 14px', fontFamily: FONT, fontSize: '12px', fontWeight: 700, cursor: genBusy ? 'default' : 'pointer' }}>{genBusy ? '…' : 'Go'}</button>
                <button onClick={() => { setShowGenForm(false); setGenCode(''); }} style={{ background: 'transparent', border: `1.5px solid ${C.border}`, color: C.textDim, borderRadius: '6px', padding: '8px 12px', fontFamily: FONT, fontSize: '12px', cursor: 'pointer' }}>✕</button>
              </div>
            ) : (
              <button onClick={() => setShowGenForm(true)} style={{ background: C.navy, border: 'none', color: C.white, borderRadius: '6px', padding: '8px 16px', fontFamily: FONT, fontSize: '13px', fontWeight: 700, cursor: 'pointer', whiteSpace: 'nowrap' }}>⬒ Generate Report</button>
            )}
          </div>
        </div>
      </div>
      {loading ? <div style={{ padding: '24px 28px', color: C.textDim, fontFamily: FONT }}>Loading reports…</div> : (
        <div style={{ flex: 1, overflowY: 'auto' }}>
          {filtered.length === 0 ? (
            <div style={{ padding: '32px 28px', color: C.textDim, fontFamily: FONT, fontSize: '14px' }}>
              No reports yet. Click <strong>⬒ Generate Report</strong> above or use the <strong>⬒ Report</strong> button on any project row.
            </div>
          ) : (
            <table style={{ width: '100%', borderCollapse: 'collapse', fontFamily: FONT, fontSize: '13px' }}>
              <thead>
                <tr style={{ background: C.navy }}>
                  {['PROJECT', 'TYPE', 'DATE', 'GENERATED BY', 'STATUS', 'DOWNLOAD'].map(h => (
                    <th key={h} style={{ padding: '10px 14px', textAlign: 'left', color: C.white, fontSize: '11px', fontWeight: 700, letterSpacing: '0.6px', position: 'sticky', top: 0 }}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {filtered.map((r, i) => {
                  const st = STATUS_STYLE[r.status] || STATUS_STYLE.pending;
                  return (
                    <tr key={r.report_id} style={{ borderBottom: `1px solid ${C.ice}`, background: i % 2 === 0 ? C.white : C.ice }}>
                      <td style={{ padding: '11px 14px', color: C.navy, fontWeight: 700, fontFamily: 'monospace', fontSize: '12px' }}>{r.project_code || '—'}</td>
                      <td style={{ padding: '11px 14px', color: C.textDim }}>{r.topic ? 'Meeting' : 'Analysis'}</td>
                      <td style={{ padding: '11px 14px', color: C.textDim, whiteSpace: 'nowrap' }}>{r.generated_date ? r.generated_date.slice(0, 10) : '—'}</td>
                      <td style={{ padding: '11px 14px', color: C.textDim }}>{r.generated_by || r.author || '—'}</td>
                      <td style={{ padding: '11px 14px' }}>
                        <span style={{ ...st, borderRadius: '10px', padding: '3px 12px', fontSize: '11px', fontWeight: 700 }}>{r.status || 'pending'}</span>
                      </td>
                      <td style={{ padding: '11px 14px' }}>
                        {r.blob_url && r.status === 'complete'
                          ? <a href={`${API_BASE}/api/ai/report/download/${r.report_id}`} target="_blank" rel="noreferrer" style={{ color: C.blue, fontWeight: 600, fontSize: '12px', textDecoration: 'none' }}>↓ Download</a>
                          : <span style={{ color: C.textSub, fontSize: '12px' }}>—</span>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      )}
    </div>
  );
}

// ── Meeting Copilot view ──────────────────────────────────────────────────────
function NoteCandidateCard({ item, onToggle, onTextChange, onProjectCodeChange }) {
  const [focused, setFocused] = useState(false);
  const edited = item.note_text !== item.originalText;
  const unresolved = item.needsProjectCode && !(item.project_code && item.project_code.trim());

  return (
    <div
      style={{
        background: C.white,
        border: `1.5px solid ${focused ? C.blue : C.border}`,
        borderRadius: '8px',
        padding: '12px 14px',
        marginBottom: '10px',
        opacity: item.included ? 1 : 0.55,
        transition: 'border-color 0.15s, opacity 0.15s',
      }}
      onMouseEnter={e => { if (!focused) e.currentTarget.style.borderColor = C.cyan; }}
      onMouseLeave={e => { if (!focused) e.currentTarget.style.borderColor = C.border; }}
    >
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: '10px' }}>
        <input
          type="checkbox"
          checked={item.included}
          onChange={onToggle}
          style={{ marginTop: '3px', width: '16px', height: '16px', cursor: 'pointer', accentColor: C.navy, flexShrink: 0 }}
        />
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '6px', flexWrap: 'wrap' }}>
            <span style={{
              background: item.note_type === 'data_point' ? '#fff4e5' : C.ice,
              color: item.note_type === 'data_point' ? '#8a5a00' : C.blue,
              fontSize: '10px', fontWeight: 700, letterSpacing: '0.5px',
              padding: '2px 8px', borderRadius: '10px', textTransform: 'uppercase',
              fontFamily: FONT,
            }}>
              {item.note_type === 'data_point' ? 'Data Point' : 'Decision'}
            </span>
            {item.exp_number_full && (
              <span style={{ fontSize: '11px', color: C.textSub, fontFamily: 'monospace' }}>{item.exp_number_full}</span>
            )}
            {item.needsProjectCode ? (
              <input
                type="text"
                value={item.project_code || ''}
                onChange={e => onProjectCodeChange(e.target.value.toUpperCase())}
                placeholder="Project code needed"
                style={{
                  fontSize: '11px', fontFamily: 'monospace', fontWeight: 600,
                  color: unresolved ? C.danger : C.blue,
                  background: unresolved ? '#fdf2f2' : C.ice,
                  border: `1.2px solid ${unresolved ? '#e57373' : C.border}`,
                  borderRadius: '4px', padding: '2px 6px', outline: 'none', width: '150px',
                }}
              />
            ) : (
              item.project_code && (
                <span style={{ fontSize: '11px', color: C.textSub, fontFamily: FONT }}>{item.project_code}</span>
              )
            )}
            {edited && (
              <span style={{ fontSize: '10px', color: C.blue, fontWeight: 700, background: C.ice, padding: '1px 6px', borderRadius: '8px', fontFamily: FONT }}>Edited</span>
            )}
          </div>
          <textarea
            value={item.note_text}
            onChange={e => onTextChange(e.target.value)}
            onFocus={() => setFocused(true)}
            onBlur={() => setFocused(false)}
            onInput={e => { e.target.style.height = 'auto'; e.target.style.height = `${e.target.scrollHeight}px`; }}
            rows={2}
            style={{
              width: '100%', boxSizing: 'border-box', background: 'transparent',
              border: 'none', outline: focused ? `1.5px solid ${C.cyan}` : 'none',
              borderRadius: '4px', padding: '4px',
              color: C.blue, fontFamily: FONT, fontSize: '13px', lineHeight: '1.6',
              resize: 'none', overflow: 'hidden',
            }}
          />
          {item.included && unresolved && (
            <div style={{ fontSize: '10px', color: C.danger, marginTop: '2px', fontFamily: FONT }}>
              Add a project code to include this note when saving.
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

// MediaRecorder mime-type selection — works across Chromium, Firefox, and
// Safari (14.1+), unlike the old Web Speech API path which was Chrome/Edge
// only. Falls back to the browser's default if none of these are supported.
function pickSupportedMimeType() {
  if (typeof MediaRecorder === 'undefined' || typeof MediaRecorder.isTypeSupported !== 'function') {
    return '';
  }
  const candidates = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/aac', 'audio/ogg;codecs=opus'];
  return candidates.find(t => MediaRecorder.isTypeSupported(t)) || '';
}

const CHUNK_ROTATION_MS = 4 * 60 * 1000; // 4 minutes

function MeetingCopilotView({ user }) {
  const [isRecording, setIsRecording]         = useState(false);
  const [transcript, setTranscript]           = useState('');
  const [projectCode, setProjectCode]         = useState('');
  const [audioFile, setAudioFile]             = useState(null);
  const [isGenerating, setIsGenerating]       = useState(false);
  const [processingReportId, setProcessingReportId] = useState(null);
  const [reportUrl, setReportUrl]             = useState(null);
  const [reportMeta, setReportMeta]           = useState(null);
  const [error, setError]                     = useState(null);
  const [chunkWarning, setChunkWarning]       = useState(null);
  const [lastDetectedLocale, setLastDetectedLocale] = useState(null);
  const [noteItems, setNoteItems]             = useState([]);
  const [emailSubject, setEmailSubject]       = useState('');
  const [emailBody, setEmailBody]             = useState('');
  const [savingNotes, setSavingNotes]         = useState(false);
  const [saveResult, setSaveResult]           = useState(null);
  const [copySuccess, setCopySuccess]         = useState(false);
  const transcriptRef      = useRef(null);
  const streamRef          = useRef(null);
  const recorderRef        = useRef(null);
  const rotationTimerRef   = useRef(null);
  const sessionIdRef       = useRef(null);
  const chunkIndexRef      = useRef(0);
  const pollTimerRef       = useRef(null);

  // Auto-scroll transcript
  useEffect(() => {
    if (transcriptRef.current) transcriptRef.current.scrollTop = transcriptRef.current.scrollHeight;
  }, [transcript]);

  // Stop any in-flight recording/polling if the component unmounts mid-meeting.
  useEffect(() => {
    return () => {
      if (rotationTimerRef.current) clearInterval(rotationTimerRef.current);
      if (pollTimerRef.current) clearTimeout(pollTimerRef.current);
      if (recorderRef.current && recorderRef.current.state !== 'inactive') recorderRef.current.stop();
      if (streamRef.current) streamRef.current.getTracks().forEach(t => t.stop());
    };
  }, []);

  const uploadChunk = useCallback(async (blob, index) => {
    if (!blob || blob.size === 0) return;
    const fd = new FormData();
    fd.append('audio', blob, `chunk-${index}${blob.type.includes('mp4') ? '.mp4' : '.webm'}`);
    fd.append('session_id', sessionIdRef.current);
    fd.append('chunk_index', String(index));
    fd.append('author', user?.userDetails || '');
    try {
      const res = await fetch(`${API_BASE}/api/ai/meeting/chunk`, { method: 'POST', body: fd });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (data.text) setTranscript(t => (t ? `${t} ${data.text}` : data.text));
      if (data.locale) setLastDetectedLocale(data.locale);
      setChunkWarning(null);
    } catch (e) {
      setChunkWarning(`Segment ${index + 1} failed to transcribe (${e.message}) — recording continues.`);
    }
  }, [user]);

  // Starts a BRAND-NEW MediaRecorder instance on the existing mic stream.
  // Only the first blob from a single continuous MediaRecorder's
  // dataavailable events is independently decodable — so each ~4-minute
  // segment must be its own complete recorder instance (start, then one
  // stop() with no timeslice), not one recorder sliced with a timeslice.
  const startNewSegment = useCallback(() => {
    const stream = streamRef.current;
    if (!stream) return;
    const mimeType = pickSupportedMimeType();
    const recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
    const currentIndex = chunkIndexRef.current;
    recorder.ondataavailable = (e) => {
      if (e.data && e.data.size > 0) uploadChunk(e.data, currentIndex);
    };
    recorder.start();
    recorderRef.current = recorder;
  }, [uploadChunk]);

  const rotateSegment = useCallback(() => {
    const old = recorderRef.current;
    chunkIndexRef.current += 1;
    if (old && old.state !== 'inactive') old.stop();
    startNewSegment();
  }, [startNewSegment]);

  const startRecording = async () => {
    setError(null);
    if (typeof navigator.mediaDevices?.getUserMedia !== 'function' || typeof MediaRecorder === 'undefined') {
      setError('Microphone recording is not supported in this browser.');
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      sessionIdRef.current = (crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`);
      chunkIndexRef.current = 0;
      startNewSegment();
      rotationTimerRef.current = setInterval(rotateSegment, CHUNK_ROTATION_MS);
      setIsRecording(true);
    } catch (e) {
      setError(`Could not access microphone: ${e.message}`);
    }
  };

  const stopRecording = () => {
    if (rotationTimerRef.current) { clearInterval(rotationTimerRef.current); rotationTimerRef.current = null; }
    const recorder = recorderRef.current;
    if (recorder && recorder.state !== 'inactive') recorder.stop();
    recorderRef.current = null;
    const stream = streamRef.current;
    if (stream) { stream.getTracks().forEach(t => t.stop()); streamRef.current = null; }
    setIsRecording(false);
  };

  const clearAll = () => {
    stopRecording();
    if (pollTimerRef.current) { clearTimeout(pollTimerRef.current); pollTimerRef.current = null; }
    setTranscript(''); setProjectCode('');
    setAudioFile(null); setReportUrl(null); setReportMeta(null); setError(null);
    setChunkWarning(null); setLastDetectedLocale(null); setProcessingReportId(null);
    setNoteItems([]); setEmailSubject(''); setEmailBody('');
    setSaveResult(null); setCopySuccess(false);
  };

  const applyReportResult = (data) => {
    setReportUrl(`${API_BASE}/api/ai/report/download/${data.report_id}?source=meeting`);
    setReportMeta(data);
    setNoteItems((data.candidate_notes || []).map(n => ({
      included:         true,
      note_type:        n.note_type === 'data_point' ? 'data_point' : 'decision',
      note_text:        n.note_text || '',
      originalText:     n.note_text || '',
      exp_number_full:  n.exp_number_full || null,
      project_code:     n.project_code || null,
      needsProjectCode: !n.project_code,
      source_report_id: n.source_report_id ?? data.report_id,
    })));
    setEmailSubject(data.email_draft?.subject || '');
    setEmailBody(data.email_draft?.body || '');
    setSaveResult(null);
    setCopySuccess(false);
  };

  // Poll target for the pre-recorded upload path — replaces the old
  // upload-and-wait flow so a long file's transcription never has to
  // complete inside one HTTP request/response cycle.
  const pollMeetingStatus = (reportId) => new Promise((resolve, reject) => {
    const poll = async () => {
      try {
        const data = await apiFetch(`/api/ai/meeting/status/${reportId}`);
        if (data.status === 'processing') {
          pollTimerRef.current = setTimeout(poll, 5000);
        } else if (data.status === 'complete') {
          applyReportResult(data);
          resolve();
        } else {
          reject(new Error(`Report generation failed (status: ${data.status})`));
        }
      } catch (e) {
        reject(e);
      }
    };
    poll();
  });

  const generateReport = async () => {
    if (!transcript.trim() && !audioFile) {
      setError('Record a meeting, upload audio, or paste a transcript first.');
      return;
    }
    setIsGenerating(true); setError(null); setReportUrl(null); setReportMeta(null); setProcessingReportId(null);
    try {
      if (audioFile && !transcript.trim()) {
        // Pre-recorded file — upload then poll; never blocks on transcription.
        const fd = new FormData();
        fd.append('audio', audioFile);
        if (projectCode) fd.append('project_code', projectCode);
        fd.append('author', user?.userDetails || '');
        const res = await fetch(`${API_BASE}/api/ai/meeting/upload`, { method: 'POST', body: fd });
        if (!res.ok) throw new Error(`Upload failed (HTTP ${res.status})`);
        const { report_id } = await res.json();
        setProcessingReportId(report_id);
        await pollMeetingStatus(report_id);
      } else {
        // Live-recorded (already transcribed via /api/ai/meeting/chunk) or
        // pasted transcript — same synchronous /api/ai/meeting contract as always.
        const data = await apiFetch('/api/ai/meeting', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ transcript, project_code: projectCode || null, author: user?.userDetails || '' }),
        });
        applyReportResult(data);
      }
    } catch (e) {
      setError(e.message);
    } finally {
      setIsGenerating(false);
    }
  };

  const toggleNoteIncluded = (idx) => {
    setNoteItems(items => items.map((it, i) => i === idx ? { ...it, included: !it.included } : it));
  };

  const updateNoteText = (idx, text) => {
    setNoteItems(items => items.map((it, i) => i === idx ? { ...it, note_text: text } : it));
  };

  const updateNoteProjectCode = (idx, code) => {
    setNoteItems(items => items.map((it, i) => i === idx ? { ...it, project_code: code } : it));
  };

  const isSavable = (n) => n.included && n.project_code && n.project_code.trim();

  const saveNotesToMemory = async () => {
    const toSave = noteItems.filter(isSavable);
    if (!toSave.length) return;
    setSavingNotes(true); setSaveResult(null);
    try {
      for (const item of toSave) {
        await apiFetch('/api/ai/notes', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            project_code:     item.project_code || projectCode || '',
            exp_number_full:  item.exp_number_full,
            note_text:        item.note_text,
            note_type:        item.note_type,
            source_report_id: item.source_report_id,
            author:           user?.userDetails || '',
          }),
        });
      }
      setSaveResult({ ok: true, count: toSave.length });
    } catch (e) {
      setSaveResult({ ok: false, message: e.message });
    } finally {
      setSavingNotes(false);
    }
  };

  const emailWordCount = emailBody.trim() ? emailBody.trim().split(/\s+/).length : 0;
  const emailReadMins  = Math.max(1, Math.round(emailWordCount / 180));
  const mailtoHref     = `mailto:?subject=${encodeURIComponent(emailSubject)}&body=${encodeURIComponent(emailBody)}`;

  const copyEmailToClipboard = async () => {
    const text = `Subject: ${emailSubject}\n\n${emailBody}`;
    try {
      await navigator.clipboard.writeText(text);
      setCopySuccess(true);
      setTimeout(() => setCopySuccess(false), 2000);
    } catch (e) {
      setError('Could not copy to clipboard: ' + e.message);
    }
  };

  return (
    <div style={{ flex: 1, overflowY: 'auto', padding: '0 28px 28px', background: C.white }}>
      <PageHeader title="Meeting Copilot" sub="Speak your R&D meeting — get a chemistry analysis report" />

      <div style={{ display: 'flex', gap: '28px', flexWrap: 'wrap', maxWidth: '960px' }}>

        {/* LEFT — recording + live transcript */}
        <div style={{ flex: 1, minWidth: '340px' }}>
          {/* Mic button */}
          <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '12px', marginBottom: '22px' }}>
            <button
              onClick={isRecording ? stopRecording : startRecording}
              style={{
                width: '80px', height: '80px', borderRadius: '50%',
                background: isRecording ? '#c0392b' : C.navy,
                border: `3px solid ${isRecording ? '#e74c3c' : C.cyan}`,
                color: C.white,
                fontSize: '28px', cursor: 'pointer',
                boxShadow: isRecording ? '0 0 0 10px rgba(192,57,43,0.2)' : '0 4px 18px rgba(0,11,54,0.25)',
                transition: 'all 0.2s',
                display: 'flex', alignItems: 'center', justifyContent: 'center',
              }}
            >
              {isRecording ? '⏹' : '⏺'}
            </button>
            <div style={{ color: isRecording ? '#c0392b' : C.textDim, fontFamily: FONT, fontSize: '12px', fontWeight: 600 }}>
              {isRecording ? '● Recording — click to stop' : 'Click to record'}
            </div>
            {isRecording && lastDetectedLocale && (
              <div style={{ color: C.textSub, fontFamily: FONT, fontSize: '11px' }}>Detected language: <strong style={{ color: C.blue }}>{lastDetectedLocale}</strong></div>
            )}
            {chunkWarning && (
              <div style={{ color: C.danger, fontFamily: FONT, fontSize: '11px', textAlign: 'center', maxWidth: '280px' }}>{chunkWarning}</div>
            )}
          </div>

          {/* Upload audio */}
          <div style={{ color: C.blue, fontFamily: FONT, fontSize: '11px', fontWeight: 700, letterSpacing: '1px', marginBottom: '6px' }}>OR UPLOAD AUDIO FILE</div>
          <label style={{ display: 'block', background: C.ice, border: `1.5px dashed ${C.border}`, borderRadius: '6px', padding: '10px 14px', cursor: 'pointer', textAlign: 'center', fontFamily: FONT, fontSize: '12px', color: C.textDim, marginBottom: '18px' }}>
            <input type="file" accept=".wav,.webm,.mp4,.m4a,.ogg,audio/*" onChange={e => setAudioFile(e.target.files[0])} style={{ display: 'none' }} />
            {audioFile ? <span style={{ color: C.blue, fontWeight: 600 }}>{audioFile.name}</span> : '📎 .wav  .webm  .mp4  .m4a  .ogg'}
          </label>

          {/* Live transcript */}
          <div style={{ color: C.blue, fontFamily: FONT, fontSize: '11px', fontWeight: 700, letterSpacing: '1px', marginBottom: '6px' }}>TRANSCRIPT <span style={{ fontWeight: 400, color: C.textSub }}>({transcript.length} chars)</span></div>
          <div
            ref={transcriptRef}
            style={{ background: C.ice, border: `1.5px solid ${C.border}`, borderRadius: '8px', padding: '12px 14px', minHeight: '200px', maxHeight: '400px', overflowY: 'auto', fontFamily: FONT, fontSize: '13px', lineHeight: '1.7', color: C.blue }}
          >
            {transcript && <span style={{ color: C.navy }}>{transcript}</span>}
            {!transcript && (
              <span style={{ color: C.textSub, fontStyle: 'italic' }}>Transcript appears here as you speak (in ~4-minute segments), or paste directly…</span>
            )}
          </div>
          {/* Allow manual edit */}
          <textarea
            value={transcript}
            onChange={e => setTranscript(e.target.value)}
            placeholder="Paste or edit transcript here…"
            rows={3}
            style={{ width: '100%', boxSizing: 'border-box', marginTop: '8px', background: C.white, border: `1.5px solid ${C.borderMid}`, borderRadius: '6px', padding: '10px 14px', color: C.blue, fontFamily: FONT, fontSize: '12px', lineHeight: '1.5', resize: 'vertical', outline: 'none' }}
          />
        </div>

        {/* RIGHT — config + generate */}
        <div style={{ width: '240px', flexShrink: 0 }}>
          <div style={{ color: C.blue, fontFamily: FONT, fontSize: '11px', fontWeight: 700, letterSpacing: '1px', marginBottom: '6px' }}>PROJECT CODE (optional)</div>
          <input
            value={projectCode}
            onChange={e => setProjectCode(e.target.value.toUpperCase())}
            placeholder="e.g. P013E00"
            style={{ width: '100%', boxSizing: 'border-box', background: C.ice, border: `1.5px solid ${C.border}`, borderRadius: '6px', padding: '8px 14px', color: C.blue, fontFamily: 'monospace', fontSize: '13px', outline: 'none', marginBottom: '20px' }}
          />

          <button
            onClick={generateReport}
            disabled={isGenerating || (!transcript.trim() && !audioFile)}
            style={{
              width: '100%', background: isGenerating ? C.ice : C.navy,
              border: 'none', color: isGenerating ? C.textDim : C.white,
              borderRadius: '8px', padding: '13px', fontFamily: FONT, fontSize: '14px',
              fontWeight: 700, cursor: isGenerating || (!transcript.trim() && !audioFile) ? 'default' : 'pointer',
              boxShadow: isGenerating ? 'none' : '0 3px 12px rgba(0,11,54,0.2)',
              transition: 'all 0.15s', marginBottom: '10px',
            }}
          >
            {isGenerating
              ? (processingReportId ? `⏳ Transcribing in background… (#${processingReportId})` : '⏳ Generating…')
              : '⚗ Generate Report'}
          </button>

          <button
            onClick={clearAll}
            style={{ width: '100%', background: 'transparent', border: `1.5px solid ${C.border}`, color: C.textDim, borderRadius: '8px', padding: '10px', fontFamily: FONT, fontSize: '13px', fontWeight: 600, cursor: 'pointer', marginBottom: '20px' }}
          >
            Clear
          </button>

          {error && (
            <div style={{ background: '#fdf2f2', border: `1.5px solid #e57373`, borderRadius: '6px', padding: '10px 14px', color: C.danger, fontFamily: FONT, fontSize: '12px', marginBottom: '14px' }}>{error}</div>
          )}

          {reportUrl && reportMeta && (
            <div style={{ background: C.ice, border: `1.5px solid ${C.border}`, borderLeft: `4px solid ${C.navy}`, borderRadius: '8px', padding: '14px 16px', fontFamily: FONT, marginBottom: '20px' }}>
              <div style={{ color: C.navy, fontSize: '12px', fontWeight: 700, marginBottom: '8px' }}>Report ready</div>
              <div style={{ color: C.textDim, fontSize: '11px', marginBottom: '4px' }}>{reportMeta.topic}</div>
              <div style={{ color: C.textSub, fontSize: '11px', marginBottom: '12px' }}>{reportMeta.generated_date}</div>
              <a href={reportUrl} target="_blank" rel="noreferrer" style={{ display: 'inline-block', background: C.navy, color: C.white, borderRadius: '6px', padding: '8px 16px', fontSize: '12px', fontWeight: 700, textDecoration: 'none', marginRight: '8px' }}>
                ↓ Download
              </a>
              <a href={reportUrl} target="_blank" rel="noreferrer" style={{ display: 'inline-block', background: 'transparent', border: `1.5px solid ${C.border}`, color: C.blue, borderRadius: '6px', padding: '8px 14px', fontSize: '12px', fontWeight: 600, textDecoration: 'none' }}>
                View Report
              </a>
            </div>
          )}

          {/* Instructions */}
          <div style={{ background: C.ice, border: `1.5px solid ${C.border}`, borderRadius: '8px', padding: '14px 16px', fontFamily: FONT, fontSize: '12px', color: C.blue, lineHeight: '1.7' }}>
            <div style={{ color: C.navy, fontWeight: 700, marginBottom: '6px', fontSize: '11px', letterSpacing: '0.5px' }}>HOW TO USE</div>
            Start recording and speak naturally — English, Hindi, or Hinglish all work, and each ~4-minute segment is transcribed as you go, so long meetings are never lost. Describe the problem, hypotheses, and what experiments you want to run. Stop recording when done, then click Generate Report. For a pre-recorded file, upload and click Generate — long files transcribe in the background, so this page will show progress while it works.
          </div>
        </div>
      </div>

      {reportMeta && (
        <div style={{ maxWidth: '960px', marginTop: '32px' }}>

          {/* ── Update Project Memory ──────────────────────────────────────── */}
          <div style={{ marginBottom: '32px' }}>
            <div style={{ color: C.navy, fontFamily: FONT, fontSize: '15px', fontWeight: 800, marginBottom: '4px' }}>Update Project Memory</div>
            <div style={{ color: C.textSub, fontFamily: FONT, fontSize: '12px', marginBottom: '14px' }}>
              Decisions and data points detected in this meeting. Review, edit, and save the ones worth keeping.
            </div>

            {noteItems.length === 0 ? (
              <div style={{ color: C.textSub, fontFamily: FONT, fontSize: '12px', fontStyle: 'italic' }}>
                No project-memory candidates found in this transcript.
              </div>
            ) : (
              <>
                {noteItems.map((item, idx) => (
                  <NoteCandidateCard
                    key={idx}
                    item={item}
                    onToggle={() => toggleNoteIncluded(idx)}
                    onTextChange={(text) => updateNoteText(idx, text)}
                    onProjectCodeChange={(code) => updateNoteProjectCode(idx, code)}
                  />
                ))}
                <button
                  onClick={saveNotesToMemory}
                  disabled={savingNotes || !noteItems.some(isSavable)}
                  style={{
                    background: savingNotes ? C.ice : C.navy,
                    color: savingNotes ? C.textDim : C.white,
                    border: 'none', borderRadius: '8px', padding: '10px 18px',
                    fontFamily: FONT, fontSize: '13px', fontWeight: 700,
                    cursor: savingNotes || !noteItems.some(isSavable) ? 'default' : 'pointer',
                    marginTop: '4px',
                  }}
                >
                  {savingNotes ? '⏳ Saving…' : `Save ${noteItems.filter(isSavable).length} to Project Memory`}
                </button>
                {saveResult && (
                  <div style={{ marginTop: '10px', fontFamily: FONT, fontSize: '12px', color: saveResult.ok ? C.blue : C.danger }}>
                    {saveResult.ok
                      ? `✓ Saved ${saveResult.count} note${saveResult.count === 1 ? '' : 's'} to project memory.`
                      : `Failed to save: ${saveResult.message}`}
                  </div>
                )}
              </>
            )}
          </div>

          {/* ── Email Summary ──────────────────────────────────────────────── */}
          <div>
            <div style={{ color: C.navy, fontFamily: FONT, fontSize: '15px', fontWeight: 800, marginBottom: '4px' }}>Email Summary</div>
            <div style={{ color: C.textSub, fontFamily: FONT, fontSize: '12px', marginBottom: '14px' }}>
              Editable draft — review before sending.
            </div>

            <div style={{ color: C.blue, fontFamily: FONT, fontSize: '11px', fontWeight: 700, letterSpacing: '1px', marginBottom: '6px' }}>SUBJECT</div>
            <input
              value={emailSubject}
              onChange={e => setEmailSubject(e.target.value)}
              style={{ width: '100%', boxSizing: 'border-box', background: C.ice, border: `1.5px solid ${C.border}`, borderRadius: '6px', padding: '10px 14px', color: C.blue, fontFamily: FONT, fontSize: '13px', outline: 'none', marginBottom: '14px' }}
            />

            <div style={{ color: C.blue, fontFamily: FONT, fontSize: '11px', fontWeight: 700, letterSpacing: '1px', marginBottom: '6px' }}>BODY</div>
            <textarea
              value={emailBody}
              onChange={e => setEmailBody(e.target.value)}
              rows={10}
              style={{ width: '100%', boxSizing: 'border-box', background: C.ice, border: `1.5px solid ${C.border}`, borderRadius: '6px', padding: '10px 14px', color: C.blue, fontFamily: FONT, fontSize: '13px', lineHeight: '1.6', resize: 'vertical', outline: 'none' }}
            />

            <div style={{ color: C.textSub, fontFamily: FONT, fontSize: '11px', margin: '6px 0 14px' }}>
              {emailWordCount} words · ~{emailReadMins} min read
            </div>

            <div style={{ display: 'flex', gap: '10px', flexWrap: 'wrap' }}>
              <a
                href={mailtoHref}
                style={{ display: 'inline-block', background: C.navy, color: C.white, borderRadius: '6px', padding: '9px 16px', fontFamily: FONT, fontSize: '12px', fontWeight: 700, textDecoration: 'none' }}
              >
                ✉ Open in Outlook
              </a>
              <button
                onClick={copyEmailToClipboard}
                style={{ background: 'transparent', border: `1.5px solid ${C.border}`, color: C.blue, borderRadius: '6px', padding: '9px 16px', fontFamily: FONT, fontSize: '12px', fontWeight: 600, cursor: 'pointer' }}
              >
                {copySuccess ? '✓ Copied' : '⧉ Copy to clipboard'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

// ── Root App ──────────────────────────────────────────────────────────────────
export default function App() {
  const [user, setUser]               = useState(null);
  const [authChecked, setAuthChecked] = useState(false);
  const [view, setView]               = useState('summary');
  const [selectedProject, setSelectedProject]       = useState(null);
  const [selectedExperiment, setSelectedExperiment] = useState(null);
  const [showChat, setShowChat]       = useState(false);

  useEffect(() => { getSWAUser().then(u => { setUser(u); setAuthChecked(true); }); }, []);
  useEffect(() => { if (authChecked && !user) window.location.href = '/.auth/login/aad'; }, [authChecked, user]);

  const handleNav = useCallback((key) => {
    if (key === 'askai') { setShowChat(prev => !prev); return; }
    setShowChat(false);
    setView(key);
    if (key !== 'project_experiments') { setSelectedProject(null); }
    setSelectedExperiment(null);
  }, []);

  if (!authChecked) return <div style={{ background: C.white, minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center', color: C.blue, fontFamily: FONT, fontSize: '14px' }}>Authenticating…</div>;
  if (!user) return null;

  const activeNavKey = showChat ? 'askai' : (view === 'project_experiments' ? 'projects' : view);


  return (
    <div style={{ display: 'flex', minHeight: '100vh', background: C.white, fontFamily: FONT }}>
      <Sidebar active={activeNavKey} onNav={handleNav} user={user} />

      <div style={{ flex: 1, display: 'flex', flexDirection: 'column', overflow: 'hidden', position: 'relative' }}>
        {view === 'summary'             && <SummaryView />}
        {view === 'projects'            && <ProjectsView onSelectProject={p => { setSelectedProject(p); setView('project_experiments'); }} />}
        {view === 'project_experiments' && selectedProject && <ProjectExperimentsView project={selectedProject} user={user} onBack={() => { setView('projects'); setSelectedProject(null); }} onSelectExperiment={setSelectedExperiment} />}
        {view === 'experiments'         && <ExperimentsView onSelectExperiment={setSelectedExperiment} />}
        {view === 'reports'             && <ReportsView />}
        {view === 'meeting'             && <MeetingCopilotView user={user} />}
        {view === 'review'              && <ReviewView user={user} />}
        {selectedExperiment && <ExperimentDetailPanel experiment={selectedExperiment} onClose={() => setSelectedExperiment(null)} />}
      </div>

      {/* Ask AI button */}
      {!showChat && (
        <button onClick={() => setShowChat(true)} style={{ position: 'fixed', bottom: '28px', right: '28px', background: C.navy, border: `2px solid ${C.cyan}`, color: C.white, borderRadius: '28px', padding: '13px 22px', fontFamily: FONT, fontSize: '14px', fontWeight: 700, cursor: 'pointer', boxShadow: '0 4px 20px rgba(0,11,54,0.3)', display: 'flex', alignItems: 'center', gap: '8px', zIndex: 999, letterSpacing: '0.3px' }}>
          ⚗ Ask AI
        </button>
      )}

      {showChat && <AIChatPanel onClose={() => setShowChat(false)} user={user} />}
    </div>
  );
}
