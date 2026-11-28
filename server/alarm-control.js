(() => {
  'use strict';
  const panel = document.getElementById('alarm-control');
  const list = document.getElementById('sounding-alarms');
  const feedback = document.getElementById('alarm-feedback');
  const rows = new Map();
  const latest = new Map();
  const messages = new Map();
  const pending = new Set();
  let requestVersion = 0, loading = false, pollTimer;

  function visibility() {
    panel.hidden = !list.childElementCount && !feedback.childElementCount;
  }

  function message(key, device, text, temporary) {
    if (latest.get(device) !== key) return;
    const entry = messages.get(key) || {node: document.createElement('p')};
    clearTimeout(entry.timer);
    entry.node.textContent = text;
    if (!messages.has(key)) feedback.append(entry.node);
    messages.set(key, entry);
    if (temporary) entry.timer = setTimeout(() => {
      entry.node.remove();
      messages.delete(key);
      visibility();
    }, 12000);
    visibility();
  }

  function remove(key) {
    const row = rows.get(key);
    if (!row) return;
    clearTimeout(row.timer);
    row.node.remove();
    rows.delete(key);
    visibility();
  }

  async function stop(key, alarm) {
    const row = rows.get(key);
    if (!row || pending.has(key)) return;
    if (performance.now() >= row.deadline) { remove(key); refresh(); return; }
    pending.add(key);
    row.button.disabled = true;
    message(key, alarm.device_id, 'Waiting for ' + alarm.device_id + ' to confirm…', false);
    try {
      const response = await fetch('/api/alarms/stop', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({device_id: alarm.device_id, event_id: alarm.event_id, alarm_id: alarm.alarm_id}),
        signal: AbortSignal.timeout(8500)
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok || result.status !== 'stopped') {
        throw Error(typeof result.detail === 'string' ? result.detail : 'The camera did not confirm the stop.');
      }
      // Discard any list response generated before the camera acknowledged.
      requestVersion++;
      remove(key);
      message(key, alarm.device_id, alarm.device_id + ' confirmed its buzzer and red LED are off.', true);
    } catch (error) {
      const detail = error.name === 'TimeoutError' || error instanceof TypeError
        ? 'Camera confirmation was unavailable.' : error.message;
      message(key, alarm.device_id, alarm.device_id + ' — ' + detail, true);
    } finally {
      pending.delete(key);
      if (rows.has(key)) rows.get(key).button.disabled = false;
      refresh();
    }
  }

  function update(alarms, observedAt) {
    const seen = new Set();
    for (const alarm of alarms) {
      const {device_id, event_id, alarm_id, remaining_ms} = alarm;
      if (!(device_id && event_id && alarm_id && Number.isFinite(remaining_ms))) continue;
      const deadline = observedAt + Math.min(remaining_ms, 30000);
      if (deadline <= performance.now()) continue;
      const key = JSON.stringify([device_id, event_id, alarm_id]);
      seen.add(key);
      const previous = latest.get(device_id);
      if (previous !== key) {
        const oldMessage = messages.get(previous);
        if (oldMessage) {
          clearTimeout(oldMessage.timer);
          oldMessage.node.remove();
          messages.delete(previous);
        }
        latest.set(device_id, key);
      }
      let row = rows.get(key);
      if (!row) {
        const node = document.createElement('div');
        node.className = 'sounding-alarm';
        const labels = document.createElement('div');
        const title = document.createElement('strong');
        title.textContent = alarm.kind === 'demo' ? 'Demo alarm sounding' : 'Camera alarm sounding';
        const camera = document.createElement('small');
        camera.textContent = device_id;
        labels.append(title, camera);
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = 'Stop alarm';
        button.setAttribute('aria-label', 'Stop alarm for ' + device_id);
        button.onclick = () => stop(key, alarm);
        node.append(labels, button);
        list.append(node);
        row = {node, button};
        rows.set(key, row);
      }
      row.button.disabled = pending.has(key);
      row.deadline = deadline;
      clearTimeout(row.timer);
      row.timer = setTimeout(() => remove(key), deadline - performance.now());
    }
    for (const key of rows.keys()) if (!seen.has(key)) remove(key);
    visibility();
  }

  async function refresh() {
    clearTimeout(pollTimer);
    if (loading || document.hidden) return;
    loading = true;
    const version = requestVersion;
    const sentAt = performance.now();
    try {
      const response = await fetch('/api/alarms/active', {cache:'no-store', signal:AbortSignal.timeout(5000)});
      if (response.ok) {
        const result = await response.json();
        if (Array.isArray(result.alarms) && version === requestVersion) update(result.alarms, sentAt);
      }
    } catch {
      // Previously reported alarms expire locally even if the connection drops.
    } finally {
      loading = false;
      if (!document.hidden) pollTimer = setTimeout(refresh, 2000);
    }
  }
  document.addEventListener('visibilitychange', refresh);
  window.addEventListener('pageshow', refresh);
  refresh();
})();
