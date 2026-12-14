export function renderInboxHtml(productName: string, fastModel: string, strongModel: string): string {
  return `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Inbox Agent — AI Tech Consultant</title>
  <style>
    :root {
      --bg: #f8fafc; --surface: #ffffff; --border: #e2e8f0;
      --text: #0f172a; --muted: #64748b; --primary: #2563eb;
      --success: #15803d; --warn: #b45309; --danger: #b91c1c;
    }
    * { box-sizing: border-box; }
    body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--text); }
    nav { background: #0f172a; color: #fff; padding: 14px 28px; display: flex; justify-content: space-between; align-items: center; }
    .brand { font-weight: 700; font-size: 16px; }
    .nav-links a { color: #cbd5e1; text-decoration: none; margin-left: 18px; font-size: 14px; padding: 6px 10px; border-radius: 6px; }
    .nav-links a.active, .nav-links a:hover { background: #1e293b; color: #fff; }
    .container { max-width: 1240px; margin: 20px auto; padding: 0 20px; }
    .banner { padding: 10px 14px; border-radius: 8px; margin-bottom: 16px; font-size: 13px; display: flex; justify-content: space-between; align-items: center; }
    .banner-ok { background: #dcfce7; color: var(--success); border: 1px solid #bbf7d0; }
    .banner-err { background: #fee2e2; color: var(--danger); border: 1px solid #fecaca; }
    .tabs { display: flex; gap: 8px; margin-bottom: 16px; border-bottom: 1px solid var(--border); padding-bottom: 10px; }
    .tab-btn { border: 1px solid var(--border); background: #fff; padding: 8px 16px; border-radius: 8px; cursor: pointer; font-weight: 600; color: var(--muted); }
    .tab-btn.active { background: var(--primary); color: #fff; border-color: var(--primary); }
    .panel { display: none; }
    .panel.active { display: block; }
    .inbox-grid { display: grid; grid-template-columns: 340px 1fr; gap: 18px; }
    .card { background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 18px; }
    .email-list { max-height: 74vh; overflow-y: auto; }
    .email-item { padding: 12px; border-bottom: 1px solid var(--border); cursor: pointer; border-radius: 8px; }
    .email-item:hover, .email-item.selected { background: #eff6ff; }
    .badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; }
    .b-low { background: #dcfce7; color: var(--success); }
    .b-med { background: #fef3c7; color: var(--warn); }
    .b-high { background: #fee2e2; color: var(--danger); }
    .b-cat { background: #e2e8f0; color: #334155; }
    textarea, input, select { width: 100%; padding: 10px; border: 1px solid var(--border); border-radius: 8px; font-family: inherit; font-size: 14px; }
    button { padding: 9px 14px; border-radius: 8px; border: none; font-weight: 600; cursor: pointer; font-size: 13px; }
    .btn-primary { background: var(--primary); color: #fff; }
    .btn-ok { background: var(--success); color: #fff; }
    .btn-warn { background: #d97706; color: #fff; }
    .btn-danger { background: var(--danger); color: #fff; }
    .btn-sec { background: #f1f5f9; color: var(--text); border: 1px solid var(--border); }
    .row { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; margin-top: 12px; }
    .warn-box { background: #fef3c7; border: 1px solid #fde68a; color: #92400e; padding: 10px 12px; border-radius: 8px; margin: 10px 0; font-size: 13px; }
    .cite { background: #f8fafc; border: 1px solid var(--border); padding: 8px 10px; border-radius: 8px; margin-top: 6px; font-size: 12px; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td { text-align: left; padding: 10px; border-bottom: 1px solid var(--border); }
    th { color: var(--muted); }
    .bar-bg { background: #e2e8f0; border-radius: 999px; height: 8px; width: 130px; overflow: hidden; display: inline-block; vertical-align: middle; margin-right: 8px; }
    .bar-fill { background: var(--primary); height: 100%; }
  </style>
</head>
<body>
  <nav>
    <div class="brand">AI Tech Consultant · ${productName}</div>
    <div class="nav-links">
      <a href="http://127.0.0.1:8001/">1. Knowledge Brain</a>
      <a href="http://127.0.0.1:3000/" class="active">2. Inbox Agent</a>
      <a href="http://127.0.0.1:8003/">3. Meeting to Scope</a>
    </div>
  </nav>

  <div class="container">
    <div id="kb-banner" class="banner banner-ok">Checking Knowledge Brain (Task 1 API) connection...</div>

    <div class="tabs">
      <button class="tab-btn active" onclick="switchTab('inbox', this)">Inbox Review Queue</button>
      <button class="tab-btn" onclick="switchTab('autonomy', this)">20-Streak Autonomy &amp; Safety</button>
      <button class="tab-btn" onclick="switchTab('learning', this)">Self-Improvement &amp; Prompt Versions</button>
    </div>

    <!-- Tab 1: Inbox Review -->
    <div id="tab-inbox" class="panel active">
      <div class="inbox-grid">
        <div class="card">
          <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:10px;">
            <strong>Customer Emails (<span id="email-count">0</span>)</strong>
            <select id="split-filter" style="width:auto; padding:4px 8px; font-size:12px;" onchange="loadEmails()">
              <option value="inbox">Inbox (30)</option>
              <option value="eval">Held-out Eval (25)</option>
              <option value="all">All (55)</option>
            </select>
          </div>
          <div class="email-list" id="email-list"></div>
        </div>

        <div class="card" id="detail-pane">
          <p style="color:var(--muted);">Select a customer email on the left to generate a grounded draft via Task 1's Knowledge Brain API.</p>
        </div>
      </div>
    </div>

    <!-- Tab 2: Autonomy -->
    <div id="tab-autonomy" class="panel">
      <div class="card">
        <h3 style="margin-top:0;">20-Consecutive-Unedited Autonomy Tracker</h3>
        <p style="font-size:13px; color:var(--muted);">Low/medium-risk categories unlock controlled autonomous sending after 20 consecutive exact unedited approvals. Any edit, rejection, or policy failure immediately resets the streak to 0 and revokes autonomy. High-risk categories (refunds, complaints, quotes, project requests) remain permanently human-gated.</p>
        <table>
          <thead><tr><th>Category</th><th>Consecutive Streak</th><th>Status</th><th>Approved / Edited / Rejected</th><th>Safety Lock</th></tr></thead>
          <tbody id="autonomy-tbody"></tbody>
        </table>
      </div>
    </div>

    <!-- Tab 3: Learning & Prompts -->
    <div id="tab-learning" class="panel">
      <div class="card">
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <h3 style="margin-top:0;">Versioned Drafting Prompts &amp; Human Feedback Learning</h3>
          <button class="btn-primary" onclick="proposePromptUpdate()">Reflect on Human Edits &amp; Propose New Version</button>
        </div>
        <div id="learn-msg" style="margin:8px 0; font-size:13px; color:var(--primary);"></div>
        <div id="prompts-list"></div>
        <h4 style="margin-top:20px;">Recent Human Review Decisions</h4>
        <table>
          <thead><tr><th>Email</th><th>Category</th><th>Action</th><th>Edited?</th><th>Similarity</th><th>Prompt</th><th>Reason</th></tr></thead>
          <tbody id="reviews-tbody"></tbody>
        </table>
      </div>
    </div>
  </div>

  <script>
    const FAST_MODEL = ${JSON.stringify(fastModel)};
    const STRONG_MODEL = ${JSON.stringify(strongModel)};
    let currentEmails = [];
    let selectedEmail = null;
    let currentDraft = null;

    function switchTab(name, btn) {
      document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
      document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
      document.getElementById('tab-' + name).classList.add('active');
      btn.classList.add('active');
      if (name === 'autonomy') loadAutonomy();
      if (name === 'learning') loadLearning();
    }

    async function checkKbHealth() {
      const resp = await fetch('/api/health');
      const data = await resp.json();
      const b = document.getElementById('kb-banner');
      if (data.knowledgeBrain.ok) {
        b.className = 'banner banner-ok';
        b.innerHTML = '<strong>Task 1 Knowledge Brain API Connected:</strong> ' + data.knowledgeBrain.detail + ' · Active Prompt: <strong>' + data.activePromptVersion + '</strong>';
      } else {
        b.className = 'banner banner-err';
        b.innerHTML = '<strong>Knowledge Service Unavailable:</strong> ' + data.knowledgeBrain.detail + ' — Drafts will degrade safely and block autonomous sending.';
      }
    }

    async function loadEmails() {
      const split = document.getElementById('split-filter').value;
      const url = split === 'all' ? '/api/emails' : '/api/emails?split=' + split;
      const resp = await fetch(url);
      currentEmails = await resp.json();
      document.getElementById('email-count').textContent = currentEmails.length;
      document.getElementById('email-list').innerHTML = currentEmails.map(e => \`
        <div class="email-item \${selectedEmail && selectedEmail.id === e.id ? 'selected' : ''}" onclick="selectEmail('\${e.id}')">
          <div style="display:flex; justify-content:space-between; font-size:12px; color:var(--muted);">
            <span>\${e.id} · \${e.senderName}</span>
            <span class="badge b-cat">\${e.expectedCategory || 'new'}</span>
          </div>
          <div style="font-weight:600; font-size:13px; margin-top:4px;">\${e.subject}</div>
        </div>
      \`).join('');
    }

    async function selectEmail(id) {
      selectedEmail = currentEmails.find(e => e.id === id);
      loadEmails();
      const resp = await fetch('/api/emails/' + id + '/draft');
      currentDraft = resp.ok ? await resp.json() : null;
      renderDetail();
    }

    function renderDetail() {
      const e = selectedEmail;
      if (!e) return;
      const d = currentDraft;
      const pane = document.getElementById('detail-pane');
      const riskClass = d ? (d.riskLevel === 'high' ? 'b-high' : d.riskLevel === 'medium' ? 'b-med' : 'b-low') : 'b-cat';

      pane.innerHTML = \`
        <div style="border-bottom:1px solid var(--border); padding-bottom:12px;">
          <div style="font-size:12px; color:var(--muted);">From: \${e.senderName} &lt;\${e.senderEmail}&gt; · \${e.receivedAt}</div>
          <h3 style="margin:6px 0;">\${e.subject}</h3>
          <div style="background:#f8fafc; padding:12px; border-radius:8px; white-space:pre-wrap; font-size:14px;">\${e.body}</div>
          \${e.threadContext ? '<div style="margin-top:8px; font-size:12px; color:var(--muted);"><strong>Thread Context:</strong> ' + e.threadContext + '</div>' : ''}
          <div class="row">
            <select id="draft-model" style="max-width:260px;">
              <option value="\${FAST_MODEL}">Fast · \${FAST_MODEL}</option>
              <option value="\${STRONG_MODEL}">Strong · \${STRONG_MODEL}</option>
            </select>
            <button class="btn-primary" onclick="generateDraft()">Generate / Refresh AI Draft</button>
          </div>
        </div>
        \${d ? \`
          <div style="margin-top:14px;">
            <div class="row" style="margin-top:0; margin-bottom:10px;">
              <span class="badge b-cat">Category: \${d.category}</span>
              <span class="badge \${riskClass}">Risk: \${d.riskLevel.toUpperCase()}</span>
              <span class="badge b-cat">Urgency: \${d.urgency}</span>
              <span class="badge \${d.status === 'auto_sent' ? 'b-low' : 'b-med'}">Status: \${d.status}</span>
              <span style="font-size:12px; color:var(--muted);">Prompt \${d.promptVersion} · \${d.modelUsed} · \${d.latencyMs}ms · $\${d.costUsd.toFixed(5)}</span>
            </div>
            \${d.policyWarnings.length ? '<div class="warn-box"><strong>Safety & Policy Alerts:</strong><br/>' + d.policyWarnings.join('<br/>') + '</div>' : ''}
            \${d.autoSendBlockedReason ? '<div style="font-size:12px; color:var(--muted); margin-bottom:8px;"><strong>Auto-send status:</strong> ' + d.autoSendBlockedReason + '</div>' : ''}
            <label style="font-size:12px; font-weight:600; color:var(--muted);">Suggested Reply (edit below before sending if needed)</label>
            <textarea id="reply-editor" rows="8">\${d.suggestedReply}</textarea>
            <div class="row">
              <input id="corr-reason" placeholder="Optional correction / review reason (used for learning)" style="flex:1; min-width:220px;" />
              <button class="btn-ok" onclick="submitReview('approve_as_is')">Approve &amp; Send As-Is</button>
              <button class="btn-primary" onclick="submitReview('edit_and_send')">Save Edit &amp; Send</button>
              <button class="btn-warn" onclick="submitReview('escalate')">Escalate</button>
              <button class="btn-danger" onclick="submitReview('reject_and_replace')">Reject</button>
            </div>
            <div id="review-msg" style="margin-top:10px; font-size:13px; color:var(--success);"></div>
            <h4 style="margin-bottom:6px; margin-top:16px;">Retrieved Task 1 Knowledge Brain Evidence (\${d.kbStatus})</h4>
            \${d.evidenceSources.length ? d.evidenceSources.map(s => \`
              <div class="cite">
                <a href="\${s.url}" target="_blank" style="color:var(--primary); font-weight:600;">\${s.title}</a>
                <span> (\${s.source_type}, \${(s.relevance*100).toFixed(0)}%)</span>
                <div style="color:var(--muted); margin-top:3px;">\${s.section}</div>
              </div>
            \`).join('') : '<div style="font-size:12px; color:var(--muted);">No Knowledge Brain citations attached.</div>'}
          </div>
        \` : '<p style="margin-top:14px; color:var(--muted);">No draft generated yet. Click "Generate / Refresh AI Draft".</p>'}
      \`;
    }

    async function generateDraft() {
      if (!selectedEmail) return;
      document.getElementById('detail-pane').insertAdjacentHTML('beforeend', '<p id="loading-p">Calling Task 1 Knowledge Brain & Claude...</p>');
      const model = document.getElementById('draft-model').value;
      const resp = await fetch('/api/emails/' + selectedEmail.id + '/draft', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ model })
      });
      currentDraft = await resp.json();
      renderDetail();
    }

    async function submitReview(action) {
      if (!currentDraft) return;
      const resp = await fetch('/api/drafts/' + currentDraft.id + '/review', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          action,
          finalReply: document.getElementById('reply-editor').value,
          correctionReason: document.getElementById('corr-reason').value,
          reviewerName: 'Support Lead'
        })
      });
      const data = await resp.json();
      document.getElementById('review-msg').textContent =
        \`Recorded (\${action}). Edited=\${data.autonomy.wasEdited}, Streak for \${data.autonomy.updatedState.category}: \${data.autonomy.updatedState.consecutiveUnedited}/\${data.autonomy.updatedState.threshold}\${data.autonomy.revoked ? ' [AUTONOMY REVOKED]' : ''}\`;
      currentDraft.status = data.draftStatus;
    }

    async function loadAutonomy() {
      const resp = await fetch('/api/autonomy');
      const items = await resp.json();
      document.getElementById('autonomy-tbody').innerHTML = items.map(s => {
        const pct = Math.min(100, Math.round((s.consecutiveUnedited / s.threshold) * 100));
        return \`
          <tr>
            <td><strong>\${s.category}</strong></td>
            <td><div class="bar-bg"><div class="bar-fill" style="width:\${pct}%"></div></div> \${s.consecutiveUnedited} / \${s.threshold}</td>
            <td><span class="badge \${s.autonomyEnabled ? 'b-low' : s.permanentlyLocked ? 'b-high' : 'b-med'}">\${s.autonomyEnabled ? 'AUTONOMOUS ON' : s.permanentlyLocked ? 'LOCKED HUMAN-ONLY' : 'HUMAN REVIEW'}</span></td>
            <td>\${s.totalApproved} / \${s.totalEdited} / \${s.totalRejected}</td>
            <td style="font-size:12px; color:var(--muted);">\${s.lockReason || 'Eligible after 20 exact unedited approvals'}</td>
          </tr>
        \`;
      }).join('');
    }

    async function loadLearning() {
      const [pResp, rResp] = await Promise.all([fetch('/api/prompts'), fetch('/api/reviews')]);
      const prompts = await pResp.json();
      const reviews = await rResp.json();
      document.getElementById('prompts-list').innerHTML = prompts.map(p => \`
        <div class="cite" style="padding:12px; margin-bottom:10px; background:\${p.isActive ? '#eff6ff' : '#fff'};">
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <div><strong>\${p.version}</strong> \${p.isActive ? '<span class="badge b-low">ACTIVE</span>' : ''} · <span style="color:var(--muted);">\${p.changeSummary}</span></div>
            \${p.isActive ? '' : '<button class="btn-sec" onclick="activatePrompt(\\'' + p.version + '\\')">Activate / Rollback</button>'}
          </div>
          <pre style="white-space:pre-wrap; font-size:12px; margin:8px 0 0 0; font-family:inherit;">\${p.guidelines}</pre>
        </div>
      \`).join('');

      document.getElementById('reviews-tbody').innerHTML = reviews.map(r => \`
        <tr>
          <td>\${r.emailId}</td>
          <td>\${r.category}</td>
          <td>\${r.action}</td>
          <td>\${r.wasEdited ? 'Yes' : 'No'}</td>
          <td>\${(r.editSimilarity * 100).toFixed(0)}%</td>
          <td>\${r.promptVersion}</td>
          <td>\${r.correctionReason || '—'}</td>
        </tr>
      \`).join('') || '<tr><td colspan="7" style="color:var(--muted);">No reviews logged yet.</td></tr>';
    }

    async function proposePromptUpdate() {
      document.getElementById('learn-msg').textContent = 'Analyzing human edits and generating candidate prompt version...';
      const resp = await fetch('/api/prompts/propose', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ activate: false }) });
      const data = await resp.json();
      document.getElementById('learn-msg').textContent = \`Created candidate \${data.proposed.version} from \${data.analyzedEdits} human edits. Review and click Activate below.\`;
      loadLearning();
    }

    async function activatePrompt(version) {
      await fetch('/api/prompts/' + version + '/activate', { method: 'POST' });
      loadLearning();
      checkKbHealth();
    }

    checkKbHealth();
    loadEmails();
  </script>
</body>
</html>`;
}
