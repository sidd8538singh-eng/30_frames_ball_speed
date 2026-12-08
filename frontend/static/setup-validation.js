/**
 * CAMERA SETUP VALIDATION
 * Independent of speed analysis: its own upload control, its own API (/api/setup-validation).
 * Every value shown comes from the backend report; nothing is simulated here.
 */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const API = '/api/setup-validation';
  const VIDEO_EXT = ['.mp4', '.mov', '.avi', '.webm'];
  const el = {
    card: $('modeCardSetup'), view: $('setupModeView'), cardBadge: $('setupCardBadge'),
    pill: $('svPill'), input: $('svFileInput'), choose: $('svChooseBtn'), validate: $('svValidateBtn'),
    filename: $('svFilename'), error: $('svError'), progress: $('svProgress'), progressText: $('svProgressText'),
    progressPct: $('svProgressPct'), progressFill: $('svProgressFill'), result: $('svResult'), banner: $('svBanner'),
    preview: $('svPreview'), checks: $('svChecks'), duration: $('svDuration'), meter: $('svMeterFill'),
    trial: $('svTrialBtn'), facts: $('svFacts')
  };
  if (!el.view) return;

  let selectedFile = null;
  let pollTimer = null;

  // ---- navigation ---------------------------------------------------------
  function showSetup() {
    const live = $('modeCardLive');
    if (live && live.classList.contains('active')) $('modeCardVideo').click(); // app.js stops the camera
    ['modeCardVideo', 'modeCardLive', 'videoModeView', 'liveModeView'].forEach((id) => $(id).classList.remove('active'));
    el.card.classList.add('active');
    el.view.classList.add('active');
    refreshStatus(true);
  }

  function hideSetup() {
    el.card.classList.remove('active');
    el.view.classList.remove('active');
  }

  el.card.addEventListener('click', showSetup);
  $('modeCardVideo').addEventListener('click', hideSetup);
  $('modeCardLive').addEventListener('click', hideSetup);
  el.trial.addEventListener('click', () => {
    $('modeCardVideo').click();
    $('videoModeView').scrollIntoView({ behavior: 'smooth', block: 'start' });
  });

  // ---- upload -------------------------------------------------------------
  el.choose.addEventListener('click', () => el.input.click());
  el.input.addEventListener('change', () => {
    selectedFile = el.input.files[0] || null;
    showError('');
    if (selectedFile && !VIDEO_EXT.some((ext) => selectedFile.name.toLowerCase().endsWith(ext))) {
      showError('Unsupported format. Choose an MP4, MOV, AVI or WEBM video.');
      selectedFile = null;
    }
    el.filename.textContent = selectedFile ? selectedFile.name : '';
    el.validate.disabled = !selectedFile || pollTimer !== null;
  });

  el.validate.addEventListener('click', async () => {
    if (!selectedFile) return;
    showError('');
    setBusy(true);
    el.result.hidden = true;
    showProgress(0, 'Uploading setup test video...');
    const body = new FormData();
    body.append('file', selectedFile);
    try {
      const res = await fetch(API, { method: 'POST', body });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `Upload failed with status ${res.status}`);
      setStatusPill('VALIDATING');
      poll(data.validation_id);
    } catch (e) {
      setBusy(false);
      el.progress.hidden = true;
      showError(e.message);
      refreshStatus(true);
    }
  });

  function poll(validationId) {
    clearTimeout(pollTimer);
    setBusy(true);
    pollTimer = setTimeout(async () => {
      try {
        const report = await getJson(`${API}/${validationId}`);
        if (report.job_status !== 'COMPLETED') {
          // the status call also closes validations interrupted by a server restart
          const status = await getJson(`${API}/status`);
          if (status.setup_status === 'VALIDATING') {
            showProgress(report.progress_pct, report.stage);
            poll(validationId);
            return;
          }
        }
        pollTimer = null;
        setBusy(false);
        const latest = await refreshStatus(true);
        if (latest && latest.validation_id === validationId) warnLowFps(latest);
      } catch (e) {
        showError(`Waiting for the server: ${e.message}`);
        poll(validationId);
      }
    }, 1500);
  }

  // ---- status -------------------------------------------------------------
  async function getJson(url) {
    const res = await fetch(url, { cache: 'no-store' });
    if (!res.ok) throw new Error(`status ${res.status}`);
    return res.json();
  }

  async function refreshStatus(withReport) {
    try {
      const status = await getJson(`${API}/status`);
      setStatusPill(status.setup_status);
      if (status.setup_status === 'VALIDATING') {
        el.result.hidden = true;
        if (pollTimer === null) {
          showProgress(0, 'Validation in progress...');
          poll(status.validation_id);
        }
        return;
      }
      el.progress.hidden = true;
      if (withReport && status.validation_id) {
        const report = await getJson(`${API}/${status.validation_id}`);
        render(report);
        return report;
      }
    } catch (e) {
      // never keep showing an earlier READY when the status cannot be read
      setStatusPill('UNKNOWN');
      el.result.hidden = true;
      showError(`Setup status could not be loaded: ${e.message}`);
    }
  }

  function setStatusPill(status) {
    const text = { READY: 'READY', NOT_READY: 'NOT READY', VALIDATING: 'VALIDATING', NOT_CHECKED: 'NOT CHECKED' }[status] || 'UNKNOWN';
    el.pill.textContent = text;
    el.cardBadge.textContent = text;
    const tone = status === 'READY' ? ' ready' : status === 'NOT_READY' ? ' notready' : '';
    el.pill.className = 'sv-pill' + tone;
    el.cardBadge.className = 'mode-badge' + tone;
  }

  // Only for a validation that has just finished: reopening the tab does not repeat the popup.
  function warnLowFps(report) {
    const video = report.test_video || {};
    if (report.job_status !== 'COMPLETED' || !video.fps_warning) return;
    const check = (report.checks || {}).video_quality;
    let message = video.fps_warning_message;
    if (check && check.status !== 'PASS') message += `\n\nCAMERA SETUP: NOT READY\n${check.reason}`;
    setTimeout(() => window.alert(message), 100); // after the result has been painted
  }

  // ---- rendering ----------------------------------------------------------
  function node(tag, className, text) {
    const n = document.createElement(tag);
    if (className) n.className = className;
    if (text !== undefined) n.textContent = text;
    return n;
  }

  function render(report) {
    if (report.job_status !== 'COMPLETED') return;
    const ready = report.setup_ready === true;
    el.result.hidden = false;
    el.banner.textContent = `CAMERA SETUP: ${ready ? 'READY' : 'NOT READY'}`;
    el.banner.className = `sv-banner ${ready ? 'ready' : 'notready'}`;

    const preview = report.diagnostics && report.diagnostics.preview_image;
    if (preview) {
      const img = node('img');
      img.src = preview;
      img.alt = 'Frame from the setup test video with the detected wickets, creases and pitch axis';
      el.preview.replaceChildren(img);
    } else {
      el.preview.replaceChildren(node('div', 'sv-preview-missing',
        `No diagnostic preview: ${report.error || 'the test video could not be analysed.'}`));
    }

    el.checks.replaceChildren(...Object.values(report.checks || {}).map((check) => {
      const pass = check.status === 'PASS';
      const li = node('li', pass ? 'sv-pass' : 'sv-fail');
      li.append(node('span', 'sv-mark', pass ? '✓' : '✕'), node('span', 'sv-name', check.label),
        node('span', 'sv-state', pass ? 'PASS' : 'FAIL'), node('span', 'sv-reason', check.reason));
      return li;
    }));

    const ver = report.verification || { duration_seconds: 0, required_seconds: 5 };
    const continuous = report.checks && report.checks.continuous_verification;
    el.duration.textContent = `${ver.duration_seconds.toFixed(1)} / ${ver.required_seconds.toFixed(1)} sec`;
    el.meter.style.width = `${Math.min(100, (100 * ver.duration_seconds) / ver.required_seconds)}%`;
    el.meter.className = continuous && continuous.status === 'PASS' ? '' : 'fail';

    el.trial.disabled = !ready;
    el.trial.textContent = ready ? 'START TRIAL — AUTHORISED' : 'START TRIAL — NOT AUTHORISED';
    renderFacts(report);
  }

  function renderFacts(report) {
    const video = report.test_video || {};
    const cal = (report.diagnostics && report.diagnostics.calibration) || null;
    const pose = (cal && cal.camera_position) || {};
    const facts = [
      ['Validated', report.validation_timestamp ? new Date(report.validation_timestamp).toLocaleString() : '—'],
      ['Test video', video.filename || '—'],
      ['Resolution / FPS', video.resolution ? `${video.resolution} @ ${video.fps}` : '—'],
      ['Duration', video.duration_seconds ? `${video.duration_seconds} s` : '—'],
      ['Calibration', cal ? cal.status : 'not performed'],
      ['Reprojection error', cal && cal.reprojection_rms_px !== null ? `${cal.reprojection_rms_px} px (limit ${cal.reprojection_limit_px})` : '—'],
      ['Focal length', cal && cal.focal_length_px ? `${cal.focal_length_px} px (${cal.intrinsics === 'calibrated_file' ? 'camera file' : 'estimated'})` : '—'],
      ['Camera position', pose.height_m !== undefined ? `${pose.height_m} m high, ${pose.behind_near_wicket_m} m behind, ${pose.lateral_offset_m} m sideways` : '—']
    ];
    el.facts.replaceChildren(...facts.map(([label, value]) => {
      const box = node('div', '', label);
      box.append(node('strong', '', value));
      return box;
    }));
  }

  function showProgress(pct, stage) {
    el.progress.hidden = false;
    el.progressText.textContent = stage || 'Validating...';
    el.progressPct.textContent = `${Math.round(pct || 0)}%`;
    el.progressFill.style.width = `${pct || 0}%`;
  }

  function setBusy(busy) {
    el.validate.disabled = busy || !selectedFile;
    el.choose.disabled = busy;
  }

  function showError(message) {
    el.error.hidden = !message;
    el.error.textContent = message;
  }

  refreshStatus(false);
})();
