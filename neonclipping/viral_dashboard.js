// AI Viral Optimization Dashboard
(() => {
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  async function renderDashboard() {
    const host = document.getElementById('dashboard-body');
    if (!host) return;
    host.innerHTML = '<p class="muted">Loading optimization analytics…</p>';
    let d;
    try {
      d = await request('/viral/dashboard');
    } catch (e) {
      host.innerHTML = '<p class="muted">Could not load dashboard: ' + esc(e.message) + '</p>';
      return;
    }
    const lp = d.learning_progress || {};
    const weights = lp.weights || {};
    const kpi = (label, val, sub = '') =>
      '<div class="au-card" style="min-width:140px;flex:1"><small>' + esc(label) + '</small><div style="font-size:1.5rem;font-weight:700">' + esc(val) + '</div>' + (sub ? '<small class="muted">' + esc(sub) + '</small>' : '') + '</div>';

    const topRows = (d.top_clips || []).map(c =>
      '<tr><td>' + esc(c.clip_id?.slice(0, 8) || '-') + '</td><td>' + esc(c.platform) + '</td><td>' + esc(c.viral_score) + '</td><td>' + esc(c.views) + '</td><td>' + esc(c.likes) + '</td><td>' + esc(c.comments) + '</td><td>' + esc(c.shares) + '</td><td>' + (c.avg_pct_viewed != null ? esc(c.avg_pct_viewed) + '%' : '–') + '</td></tr>'
    ).join('') || '<tr><td colspan="8" class="muted">No published metrics synced yet.</td></tr>';

    const platRows = (d.platform_comparison || []).map(p =>
      '<tr><td>' + esc(p.platform) + '</td><td>' + esc(p.videos) + '</td><td>' + esc(p.views) + '</td><td>' + esc(p.likes) + '</td><td>' + esc(p.comments) + '</td><td>' + esc(p.shares) + '</td><td>' + (p.avg_pct_viewed != null ? esc(p.avg_pct_viewed) + '%' : '–') + '</td></tr>'
    ).join('') || '<tr><td colspan="7" class="muted">No platform data yet.</td></tr>';

    const weightBars = Object.entries(weights).map(([k, w]) =>
      '<div style="display:flex;align-items:center;gap:8px;margin:4px 0"><span style="width:170px;font-size:.85rem">' + esc(k.replace(/_/g, ' ')) + '</span>' +
      '<div style="flex:1;height:8px;background:rgba(255,255,255,.1);border-radius:4px;overflow:hidden"><div style="width:' + Math.round(w * 100) + '%;height:100%;background:#4be3a8"></div></div>' +
      '<small style="width:42px;text-align:right">' + Math.round(w * 100) + '%</small></div>'
    ).join('');

    const insights = [];
    if (lp.optimal_duration) insights.push('Best duration: ' + lp.optimal_duration.bucket + ' (' + lp.optimal_duration.avg_perf + ' perf)');
    if ((lp.top_categories || []).length) insights.push('Top category: ' + lp.top_categories[0].name);
    if ((lp.top_hooks || []).length) insights.push('Best hook style: ' + lp.top_hooks[0].name);
    if ((lp.top_styles || []).length) insights.push('Best layout: ' + lp.top_styles[0].name);

    host.innerHTML =
      '<div class="kd-row" style="gap:10px;flex-wrap:wrap;margin-bottom:12px">' +
      kpi('Total Clips', d.total_clips) +
      kpi('Avg Viral Score', d.avg_viral_score + '/100', lp.calibrated ? 'Calibrated ML' : 'Heuristic') +
      kpi('Quality Approved', d.approved_clips) +
      kpi('Quality Rejected', d.rejected_clips) +
      kpi('Published Videos', d.published_videos) +
      kpi('AI Learning', (lp.samples || 0) + '/' + (lp.min_samples || 5) + ' samples', lp.calibrated ? 'Weights calibrated' : 'Collecting data') +
      '</div>' +
      '<div class="au-card"><b>🧠 AI Learning & Scoring Weights</b>' +
      '<small>' + (insights.length ? esc(insights.join(' · ')) : 'Sync analytics after publishing clips to calibrate weights automatically.') + '</small>' +
      weightBars + '</div>' +
      '<div class="au-card"><b>📊 Platform Comparison</b>' +
      '<div style="overflow-x:auto"><table style="width:100%;text-align:left;border-collapse:collapse;font-size:.88rem"><thead><tr><th>Platform</th><th>Videos</th><th>Views</th><th>Likes</th><th>Comments</th><th>Shares</th><th>Avg Retention</th></tr></thead><tbody>' + platRows + '</tbody></table></div></div>' +
      '<div class="au-card"><b>🏆 Top-Performing Clips</b>' +
      '<div style="overflow-x:auto"><table style="width:100%;text-align:left;border-collapse:collapse;font-size:.88rem"><thead><tr><th>Clip</th><th>Platform</th><th>Viral</th><th>Views</th><th>Likes</th><th>Comments</th><th>Shares</th><th>Retention</th></tr></thead><tbody>' + topRows + '</tbody></table></div></div>';
  }

  window.refreshViralDashboard = renderDashboard;

  document.addEventListener('click', async e => {
    const syncBtn = e.target.closest('#dashboard-sync');
    if (syncBtn) {
      syncBtn.disabled = true;
      syncBtn.textContent = 'Syncing…';
      try {
        await request('/viral/analytics/sync', {});
        await renderDashboard();
      } catch (err) {
        const host = document.getElementById('dashboard-body');
        if (host) host.insertAdjacentHTML('afterbegin', '<p class="muted">Sync error: ' + esc(err.message) + '</p>');
      } finally {
        syncBtn.disabled = false;
        syncBtn.textContent = '↻ Sync Analytics & Calibrate AI';
      }
    }
  });
})();
