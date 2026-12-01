import { html, nothing, render as renderTemplate } from './lit-core.min.js';
import { $, active, action, text, showError, agentName } from './ui.js';
import { api, downloadTopic, read, write, uid } from './client.js';
import { openEvidence, moreEvidence, switchEvidence } from './evidence.js';
import { createSettings } from './settings.js';
import { SolaApp } from './app.js';
import { imageThumbnail } from './artifact.js';
import { closeResult, openResult, setImageReuse } from './result.js';
import './turn.js';

const outbox = read('sola.outbox', []);
const topics = new Map(),
  topicIds = new Set(),
  pinnedIds = new Set(),
  messages = new Map(),
  runs = new Map(),
  records = new Map(),
  turns = new Map();
let selected = null,
  generation = 0,
  source = null,
  polling = null,
  retryable = null,
  retryStream = null;
let loggedIn = false,
  topicGeneration = 0,
  topicCursor = null,
  olderMessages = 0,
  olderRuns = 0;
let messagesDone = false,
  runsDone = false,
  following = true,
  refreshTimer = null;
let creatingTopic = false;
let followUpTopic = null;
let backgroundTimezone = '';
let importBatch = [];
let draftImage = null;
let draftDocuments = [];
let imageInputs = false, documentConversion = false, attachmentUpload = null, dragDepth = 0;
const imageTypes = { png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', webp: 'image/webp' };
const imageMediaTypes = Object.values(imageTypes);
const documentTypes = ['.pdf', '.docx', '.pptx'];
let refreshChain = Promise.resolve(),
  cursor = null;
const pendingRuns = new Set();

const settings = createSettings({
  topics,
  selected: () => selected,
  refreshRuns: () => queueRefresh([...runs.keys()]),
  selectTopic: async (id) => {
    if (!topics.has(id)) topics.set(id, await api(`/sessions/${id}`));
    await selectTopic(id);
  }
});
const { loadProfiles, openSettings } = settings;

const connectionLabels = {
  connecting: ['Connecting', 'Connecting to Solakit.'],
  connected: ['Connected', 'Connected to the live event stream.'],
  ready: ['Connected', 'Connected. Create a topic to begin.'],
  polling: ['Polling', 'Polling · checking for updates every 5 seconds'],
  reconnecting: ['Reconnecting', 'Reconnecting · checking for updates every 5 seconds'],
  offline: ['Offline', 'Offline · drafts are kept in this tab'],
  signedOut: ['Sign in', 'Sign in to reconnect. Drafts and pending submissions are retained in this tab.']
};

function setConnection(state) {
  const [label, detail] = connectionLabels[state];
  const status = $('connection');
  status.dataset.state = state;
  status.title = detail;
  text(status, label);
  text($('transport-detail'), detail);
}

function requireLogin() {
  loggedIn = false;
  closeResult(false);
  attachmentUpload = null;
  resetFileDrop();
  updateComposer();
  stopTransport();
  $('topics-drawer').close();
  if (!$('login-dialog').open) {
    $('login-dialog').showModal();
    $('password').focus();
  }
  setConnection('signedOut');
}
function preserveScroll(action, prepend = false) {
  const history = $('history');
  const anchor = prepend
    ? [...$('turns').children].find(
        (el) => el.getBoundingClientRect().bottom > history.getBoundingClientRect().top
      )
    : null;
  const top = anchor?.getBoundingClientRect().top;
  const height = history.scrollHeight;
  action();
  if (anchor?.isConnected) history.scrollTop += anchor.getBoundingClientRect().top - top;
  else if (following) history.scrollTop = history.scrollHeight;
  else if (history.scrollHeight > height) $('latest').classList.add('unseen');
  $('latest').hidden = following;
}
function merge(kind, rows) {
  const map = kind === 'message' ? messages : runs;
  for (const row of rows) {
    const old = map.get(row.record.id);
    if (JSON.stringify(old) !== JSON.stringify(row)) map.set(row.record.id, row);
    const key = kind === 'run' ? row.record.request_id : row.record.steering_request_id;
    if (key) {
      const index = outbox.findIndex((item) => item.key === key);
      if (index !== -1) {
        outbox.splice(index, 1);
        write('sola.outbox', outbox);
        renderOutbox();
      }
    }
  }
}
// Linked attempts share one turn, keyed by the oldest loaded one.
function rootOf(id) {
  let previous;
  while ((previous = runs.get(id)?.record.retry_of) && runs.has(previous)) id = previous;
  return id;
}
async function loadAttempts(token) {
  const tried = new Set();
  while (token === generation) {
    const missing = [...runs.values()]
      .map((row) => row.record.retry_of)
      .filter((id) => id && !runs.has(id) && !tried.has(id));
    if (!missing.length) return;
    for (const id of missing) tried.add(id);
    await Promise.all(missing.map((id) => loadRecords(id, token)));
  }
}
function turnFor(id) {
  if (!turns.has(id)) {
    const turn = document.createElement('sola-turn');
    turn.className = 'turn';
    turn.dataset.runId = id;
    turn.cancelRun = async () => {
      const latest = turn.run.id;
      const result = await api(`/runs/${latest}/cancel`, { method: 'POST' });
      merge('run', [{ ...runs.get(latest), record: result }]);
      render();
    };
    turn.retryRun = async () => {
      turn.retrying = true;
      try {
        const result = await api(`/runs/${turn.run.id}/retry`, { method: 'POST' });
        if (!turn.isConnected) return;
        merge('run', [{ record: result.run, sequence: Number.MAX_SAFE_INTEGER }]);
        render();
        queueRefresh(result.run.id);
      } catch (error) {
        // The server may have accepted it even though the response was lost.
        queueRefresh();
        throw error;
      } finally {
        turn.retrying = false;
      }
    };
    turn.refreshRun = queueRefresh;
    turns.set(id, turn);
  }
  return turns.get(id);
}
function render() {
  preserveScroll(() => {
    const ids = new Set([
      ...runs.keys(),
      ...[...messages.values()].map((row) => row.record.run_id)
    ]);
    const position = new Map();
    for (const row of messages.values())
      position.set(
        row.record.run_id,
        Math.min(position.get(row.record.run_id) ?? Infinity, row.sequence)
      );
    for (const [id, row] of runs) position.set(id, row.sequence ?? position.get(id));
    const attempts = new Map();
    for (const id of [...ids].sort((a, b) => position.get(a) - position.get(b))) {
      const root = rootOf(id);
      attempts.set(root, [...(attempts.get(root) || []), id]);
    }
    for (const [id, turn] of turns)
      if (!attempts.has(id)) {
        turn.remove();
        turns.delete(id);
      }
    const sorted = [...attempts.keys()];
    let next = null;
    for (let index = sorted.length - 1; index >= 0; index--) {
      const id = sorted[index],
        turn = turnFor(id),
        linked = attempts.get(id),
        run = runs.get(linked.at(-1))?.record;
      // Move only misplaced turns so settled ones keep focus and selections.
      if (!turn.isConnected || turn.nextElementSibling !== next)
        $('turns').insertBefore(turn, next);
      next = turn;
      turn.messageRows = [...messages.values()]
        .filter((row) => linked.includes(row.record.run_id) && row.record.role !== 'tool')
        .sort((a, b) => a.sequence - b.sequence);
      turn.run = run;
      if (run && !active(run)) turn.preview = '';
      turn.attempts = linked;
      turn.setRecords(new Map(linked.flatMap((attempt) => [...(records.get(attempt) || [])])), runs);
      // Flush Lit before measuring scroll anchors and following the latest content.
      turn.performUpdate();
    }
    $('empty').hidden = ids.size > 0;
  });
  updateTimers();
  updateComposer();
}
function updateTimers() {
  for (const turn of turns.values()) {
    const r = runs.get(turn.run?.id)?.record;
    if (!r?.started_at) {
      turn.elapsed = '';
      turn.performUpdate();
      continue;
    }
    const seconds = Math.max(
      0,
      Math.floor(
        ((r.ended_at ? Date.parse(r.ended_at) : Date.now()) - Date.parse(r.started_at)) / 1000
      )
    );
    turn.elapsed = `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
    turn.performUpdate();
  }
}
async function loadRecords(id, token) {
  const items = [];
  const lastSequence = [...(records.get(id)?.values() || [])]
    .reduce((latest, row) => Math.max(latest, row.sequence), 0);
  let before = 0;
  // Catch up across as many pages as arrived while the tab was disconnected.
  while (true) {
    const result = await api(`/runs/${id}/records?before=${before}&limit=50`);
    if (token !== generation) return;
    items.push(...result.items);
    if (!result.items.length || result.next <= lastSequence) break;
    before = result.next;
  }
  if (!records.has(id)) records.set(id, new Map());
  for (const row of items) {
    records.get(id).set(`${row.kind}:${row.record.id}`, row);
    if (row.kind === 'run') merge('run', [row]);
  }
  const delivered = new Set(
    [...records.get(id).values()]
      .filter((row) => row.kind === 'delivery' && row.record.state === 'delivered')
      .map((row) => row.record.message_id)
  );
  for (const row of records.get(id).values()) {
    if (
      row.kind === 'message' &&
      (!['scheduled', 'proactive'].includes(row.record.origin) ||
        (row.record.role === 'assistant' && delivered.has(row.record.id)))
    )
      merge('message', [row]);
  }
}
async function refresh(ids = []) {
  if (!selected || !loggedIn) return;
  const token = generation,
    topic = selected,
    lastSequence = [...messages.values()].reduce((last, row) => Math.max(last, row.sequence), 0);
  const [messagePage, runPage, session] = await Promise.all([
    api(`/sessions/${topic}/messages?before=0&limit=25`),
    api(`/sessions/${topic}/runs?before=0&limit=25`),
    // Session changes emit no events: this picks up the automatic title and last-message time.
    api(`/sessions/${topic}`)
  ]);
  if (token !== generation) return;
  if (JSON.stringify(session) !== JSON.stringify(topics.get(topic))) {
    mergeTopic(session);
    renderTopics(false);
    setTopicHeading();
  }
  const latestRuns = new Set(runPage.items.map((row) => row.record.id));
  const changed = runPage.items
    .filter((row) => JSON.stringify(row.record) !== JSON.stringify(runs.get(row.record.id)?.record))
    .map((row) => row.record.id);
  merge('message', messagePage.items);
  merge('run', runPage.items);
  const missing = new Set(
    messagePage.items.map((row) => row.record.run_id).filter((id) => !runs.has(id))
  );
  const inspect = new Set([
    ...ids,
    ...changed,
    ...runPage.items
      .filter((row) => !records.has(row.record.id) || active(row.record))
      .map((row) => row.record.id),
    ...missing
  ]);
  retryable = runPage.retryable;
  await Promise.all(
    [...inspect].map(async (id) => {
      if (!latestRuns.has(id)) {
        const run = await api(`/runs/${id}`);
        if (token !== generation || run.session_id !== topic) return;
        // A first records load supplies the run's original sequence.
        if (runs.has(id)) merge('run', [{ ...runs.get(id), record: run }]);
      }
      await loadRecords(id, token);
    })
  );
  await loadAttempts(token);
  if (token !== generation) return;
  render();
  const replies = [...messages.values()]
    .filter(({ sequence, record }) =>
      sequence > lastSequence && record.role === 'assistant' &&
      !turns.get(rootOf(record.run_id))?.summaryIds.has(record.id)
    )
    .sort((a, b) => a.sequence - b.sequence);
  // Replacing the text also announces a new reply identical to the previous one.
  if (replies.length)
    $('reply-status').textContent = replies.map((row) => `${agentName}: ${row.record.content}`).join('\n\n');
}
function queueRefresh(id) {
  for (const identity of Array.isArray(id) ? id : id ? [id] : []) pendingRuns.add(identity);
  if (refreshTimer) return;
  refreshTimer = setTimeout(() => {
    refreshTimer = null;
    const ids = [...pendingRuns];
    pendingRuns.clear();
    const token = generation;
    refreshChain = refreshChain
      .catch(() => {})
      .then(() => (token === generation ? refresh(ids) : null))
      .catch(showError);
  }, 100);
}
async function older() {
  const token = generation,
    topic = selected;
  const [mp, rp] = await Promise.all([
    messagesDone
      ? { items: [] }
      : api(`/sessions/${topic}/messages?before=${olderMessages}&limit=25`),
    runsDone ? { items: [] } : api(`/sessions/${topic}/runs?before=${olderRuns}&limit=25`)
  ]);
  if (token !== generation) return;
  messagesDone ||= !mp.items.length;
  runsDone ||= !rp.items.length;
  if (mp.items.length) olderMessages = mp.next;
  if (rp.items.length) olderRuns = rp.next;
  merge('message', mp.items);
  merge('run', rp.items);
  const inspect = new Set([
    ...rp.items.map((row) => row.record.id),
    ...mp.items.map((row) => row.record.run_id)
  ]);
  await Promise.all([...inspect].map((id) => loadRecords(id, token)));
  await loadAttempts(token);
  if (token !== generation) return;
  const follow = following;
  following = false;
  preserveScroll(render, true);
  following = follow;
  $('older').hidden = messagesDone && runsDone;
}
function stopTransport() {
  source?.close();
  source = null;
  clearInterval(polling);
  polling = null;
  clearTimeout(retryStream);
}
function startPolling(state = navigator.onLine ? 'reconnecting' : 'offline') {
  setConnection(state);
  if (polling) return;
  for (const turn of turns.values()) {
    turn.preview = '';
    turn.performUpdate();
  }
  polling = setInterval(() => queueRefresh([...runs.keys()]), 5000);
}
function connect() {
  stopTransport();
  if (!loggedIn) return;
  if (!selected) {
    setConnection(navigator.onLine ? 'ready' : 'offline');
    return;
  }
  if ($('poll-only').checked) {
    startPolling(navigator.onLine ? 'polling' : 'offline');
    return;
  }
  if ($('connection').dataset.state !== 'reconnecting')
    setConnection(navigator.onLine ? 'connecting' : 'offline');
  const token = generation;
  const stream = new EventSource(
    `/api/v1/sessions/${selected}/events${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ''}`
  );
  source = stream;
  stream.onopen = () => {
    if (token !== generation) return;
    clearInterval(polling);
    polling = null;
    setConnection('connected');
  };
  const snapshot = (event) => {
    if (token !== generation) return;
    const data = JSON.parse(event.data);
    cursor = event.lastEventId || data.cursor;
    for (const turn of turns.values()) {
      turn.preview = '';
      turn.performUpdate();
    }
    mergeTopic(data.session);
    renderTopics();
    setTopicHeading();
    queueRefresh([...runs.keys(), ...data.runs.filter(active).map((run) => run.id)]);
  };
  stream.addEventListener('snapshot', snapshot);
  stream.addEventListener('reset', snapshot);
  for (const type of [
    'run.admitted',
    'run.started',
    'run.terminal',
    'message.appended',
    'model.requested',
    'model.recorded',
    'tool.intent',
    'tool.receipt',
    'memory.changed',
    'delivery.changed',
    'compaction.recorded',
    'recovery.noted',
    'image.changed',
    'delegation.admitted'
  ]) {
    stream.addEventListener(type, (event) => {
      if (token !== generation) return;
      const data = JSON.parse(event.data);
      if (cursor && data.sequence <= Number(cursor.split(':')[1])) return;
      cursor = event.lastEventId;
      if (['model.recorded', 'run.terminal'].includes(type)) {
        const turn = turns.get(rootOf(data.run_id));
        if (turn) {
          turn.preview = '';
          turn.performUpdate();
        }
      }
      queueRefresh(data.run_id);
    });
  }
  stream.addEventListener('preview', (event) => {
    if (token !== generation) return;
    const p = JSON.parse(event.data),
      run = runs.get(p.run_id)?.record;
    if (!run || !active(run)) return;
    const turn = turnFor(rootOf(p.run_id));
    preserveScroll(() => {
      turn.preview = `${p.truncated ? '…' : ''}${p.text}`;
      turn.performUpdate();
    });
  });
  stream.addEventListener('auth.expired', requireLogin);
  stream.onerror = () => {
    if (token !== generation || !loggedIn) return;
    stream.close();
    startPolling();
    api('/auth/session')
      .then(() => {
        retryStream = setTimeout(connect, 10000);
      })
      .catch((error) => {
        if (loggedIn) {
          showError(error);
          retryStream = setTimeout(connect, 10000);
        }
      });
  };
}
function saveDraft() {
  if (selected)
    write(`sola.draft.${selected}`, {
      content: $('draft').value,
      profile: $('profile').value,
      image: draftImage,
      documents: draftDocuments
    });
  updateComposer();
}
function updateComposer() {
  const uploading = attachmentUpload?.generation === generation;
  const staged = draftImage?.upload_id &&
    `/sessions/${selected}/image-uploads/${draftImage.upload_id}`;
  const saved = draftImage?.artifact_id &&
    `/runs/${draftImage.run_id}/artifacts/${draftImage.artifact_id}`;
  renderTemplate(staged || saved ? html`
      ${imageThumbnail(`/api/v1${staged || `${saved}?thumbnail=true`}`,
        'your draft', ({ currentTarget }) => openResult(currentTarget, {
          title: 'Draft image', imageLabel: 'Image attached to the draft',
          previewPath: staged || `${saved}?preview=true`
        }))}
      <button type="button" @click=${() => { draftImage = null; saveDraft(); }}>
        <sola-icon name="X"></sola-icon> Remove image
      </button>` : nothing, $('draft-image'));
  renderTemplate(html`
    ${draftDocuments.map((file) => html`<div class="document-attachment">
      <sola-icon name="FileText"></sola-icon>
      <span>${file.name}</span>
      <button type="button" aria-label=${`Remove ${file.name}`}
        @click=${() => {
          draftDocuments = draftDocuments.filter((item) => item !== file);
          saveDraft();
        }}><sola-icon name="X"></sola-icon></button>
    </div>`)}
    ${uploading ? html`<span role="status">Preparing attachments…</span>` : nothing}
  `, $('draft-documents'));
  const topic = topics.get(selected);
  for (const turn of turns.values())
    turn.retryable = !topic?.archived && !!turn.run && turn.run.id === retryable;
  const delegated = !!topic?.parent_session_id;
  const used =
    topic?.mode === 'ephemeral' &&
    (runs.size > 0 || outbox.some((item) => item.session_id === selected));
  $('draft').disabled = !topic || delegated;
  const unavailable = !loggedIn || !topic || delegated || topic.archived || used || uploading;
  $('attach-files').disabled = unavailable;
  setImageReuse(!unavailable && imageInputs);
  $('send').disabled = unavailable || !$('draft').value.trim();
  $('compose-hint').classList.toggle('explanation', !!(delegated || topic?.archived || used));
  text(
    $('compose-hint'),
    delegated
      ? 'This topic contains the delegated worker’s transcript.'
      : topic?.archived
      ? 'Restore this topic in Topic details to send a message.'
      : used
        ? 'This topic allows one run. Start a new topic to continue.'
        : 'Drop files here or use Attach files · Enter to send'
  );
}
function pickFiles(event) {
  const input = event.target;
  const files = Array.from(input.files);
  input.value = '';
  return attachFiles(files);
}
const isFileDrag = (event) => event.dataTransfer?.types.includes('Files');

function resetFileDrop() {
  dragDepth = 0;
  $('drop-files').hidden = true;
}

function dragFiles(event) {
  if (event.type === 'dragleave') {
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) resetFileDrop();
    return;
  }
  if (!isFileDrag(event)) return;
  event.preventDefault();
  const enabled = !$('attach-files').disabled;
  if (event.type === 'dragenter') dragDepth++;
  event.dataTransfer.dropEffect = enabled ? 'copy' : 'none';
  $('drop-files').hidden = !enabled;
}

function dropFiles(event) {
  resetFileDrop();
  if (!isFileDrag(event)) return;
  event.preventDefault();
  return attachFiles(Array.from(event.dataTransfer.files));
}

async function attachFiles(files) {
  if (!files.length || $('attach-files').disabled) return;
  const pending = { generation };
  attachmentUpload = pending;
  updateComposer();
  const current = () => attachmentUpload === pending && generation === pending.generation;
  const path = `/sessions/${selected}`;
  const errors = [];
  let attachedImage = false;
  try {
    for (const file of files) {
      if (!current()) return;
      const dot = file.name.lastIndexOf('.');
      const extension = dot > 0 ? file.name.slice(dot + 1).toLowerCase() : '';
      const imageType = Object.hasOwn(imageTypes, extension) ? imageTypes[extension] : file.type;
      try {
        if (imageMediaTypes.includes(imageType)) {
          if (!imageInputs) throw new Error('Image inputs are disabled for this model.');
          if (attachedImage) throw new Error('Attach one image per message.');
          const result = await api(`${path}/image-uploads`, {
            method: 'POST', body: file.slice(0, file.size, imageType)
          });
          if (!current()) return;
          draftImage = result;
          attachedImage = true;
        } else {
          if (!documentConversion && documentTypes.includes(`.${extension}`))
            throw new Error('Document conversion is disabled on the model API.');
          if (draftDocuments.length >= 4) throw new Error('Attach up to four documents.');
          const query = new URLSearchParams({ filename: file.name });
          const result = await api(`${path}/document-uploads?${query}`, {
            method: 'POST', body: file.slice(0, file.size, 'application/octet-stream')
          });
          if (!current()) return;
          const size = draftDocuments.reduce((bytes, item) => bytes + item.text_bytes, 0);
          if (size + result.text_bytes > 24 * 1024)
            throw new Error('Attached document text must fit within 24 KiB per message.');
          draftDocuments = [...draftDocuments, { ...result, name: file.name }];
        }
        saveDraft();
      } catch (error) {
        errors.push(`${file.name}: ${error.message}`);
      }
    }
    if (!current()) return;
    if (errors.length) showError(new Error(errors.join('\n')));
    else $('draft').focus({ preventScroll: true });
  } finally {
    if (attachmentUpload === pending) {
      attachmentUpload = null;
      updateComposer();
    }
  }
}
function setTopicHeading() {
  const topic = topics.get(selected);
  const title = topic ? topic.title || 'Untitled topic' : 'Conversation';
  text($('topic-title'), title);
  $('topic-title').title = title;
  document.title = `${agentName} · ${title}`;
  const modes = {
    shared: 'Shared memory',
    isolated: 'Isolated memory',
    ephemeral: 'One run · evidence retained'
  };
  text(
    $('topic-mode'),
    topic ? `${modes[topic.mode]}${topic.archived ? ' · archived' : ''}` : ''
  );
  $('topic-mode').hidden = !topic;
  text(
    $('empty-hint'),
    topic
      ? 'Send a message to start this conversation.'
      : `Start a topic, then send ${agentName} a message.`
  );
  $('empty-new-topic').hidden = !!topic;
  $('topic-edit').hidden = !topic;
  updateComposer();
}
async function selectTopic(id) {
  saveDraft();
  stopTransport();
  const fromDrawer = $('topics-drawer').open;
  if (fromDrawer) $('topics-drawer').close();
  setConnection(navigator.onLine ? 'connecting' : 'offline');
  const url = new URL(window.location.href);
  if (url.searchParams.has('session') && url.searchParams.get('session') !== id) {
    url.searchParams.delete('session');
    history.replaceState(null, '', url);
  }
  generation++;
  resetFileDrop();
  const token = generation;
  selected = id;
  cursor = null;
  clearTimeout(refreshTimer);
  refreshTimer = null;
  pendingRuns.clear();
  write('sola.selected', id);
  messages.clear();
  runs.clear();
  records.clear();
  turns.clear();
  retryable = null;
  $('turns').replaceChildren();
  if (closeResult(false) || fromDrawer) $('history').focus({ preventScroll: true });
  text($('reply-status'), '');
  olderMessages = olderRuns = 0;
  messagesDone = runsDone = false;
  following = true;
  $('latest').hidden = true;
  $('latest').classList.remove('unseen');
  const draft = read(`sola.draft.${id}`, {});
  $('draft').value = draft.content || '';
  $('profile').value = draft.profile || '';
  draftImage = draft.image || null;
  draftDocuments = draft.documents || [];
  setTopicHeading();
  renderTopics();
  renderOutbox();
  await older();
  if (token !== generation) return;
  $('history').scrollTop = $('history').scrollHeight;
  connect();
}
// Snapshots and PATCH replies omit last_message_at, so keep what is already known.
function mergeTopic(topic) {
  topics.set(topic.id, { ...topics.get(topic.id), ...topic });
}
const activityOf = (topic) => Date.parse(topic.last_message_at || topic.created_at);
const byRecency = (a, b) => Number(b.pinned) - Number(a.pinned) || activityOf(b) - activityOf(a);
const shortDate = new Intl.DateTimeFormat(undefined, { dateStyle: 'short', timeStyle: 'short' });
function renderTopics(revealSelection = true) {
  const ids = new Set([...pinnedIds, ...topicIds]);
  const visible = [...ids].map((id) => topics.get(id));
  if (topics.has(selected) && !ids.has(selected) && !$('topic-search').value.trim())
    visible.push(topics.get(selected));
  const listed = visible.filter((topic) => !topic.archived).sort(byRecency);
  renderTemplate(
    html`${listed.length ? nothing : html`<p class="meta" role="status">${$('topic-search').value.trim() ? 'No matching topics.' : 'No topics yet.'}</p>`}
    ${listed.map(
      (topic) => html`
        <button
          type="button"
          id=${`topic-${topic.id}`}
          aria-current=${topic.id === selected ? 'page' : nothing}
          @click=${action(() => selectTopic(topic.id))}
        >
          ${topic.pinned ? html`<sola-icon name="Pin"></sola-icon><span class="sr-only">Pinned: </span>` : nothing}
          <span class="topic-label" title=${topic.title || 'Untitled topic'}>${topic.title || 'Untitled topic'}</span>
          ${topic.last_message_at
            ? html`<time class="topic-time" datetime=${topic.last_message_at}>${shortDate.format(new Date(topic.last_message_at))}</time>`
            : nothing}
        </button>
      `
    )}`,
    $('topics')
  );
  if (revealSelection) revealTopic();
}
function revealTopic() {
  $(`topic-${selected}`)?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
}
async function loadPinnedTopics(signal) {
  const items = [];
  let after = null;
  do {
    const result = await api(
      `/sessions?limit=100&include_ephemeral=true&pinned=true${after ? `&after=${encodeURIComponent(after)}` : ''}`,
      { signal }
    );
    items.push(...result.items);
    after = result.items.length === 100 ? result.next : null;
  } while (after);
  return items;
}
async function loadTopics(more = false, signal) {
  const token = ++topicGeneration;
  const [result, pinned] = await Promise.all([
    api(`/sessions?limit=50&include_ephemeral=true&pinned=false&q=${encodeURIComponent($('topic-search').value)}${more && topicCursor ? `&after=${encodeURIComponent(topicCursor)}` : ''}`, { signal }),
    more ? [] : loadPinnedTopics(signal)
  ]);
  if (token !== topicGeneration) return;
  if (!more) {
    topicIds.clear();
    pinnedIds.clear();
    for (const topic of pinned) {
      topics.set(topic.id, topic);
      pinnedIds.add(topic.id);
    }
  }
  for (const topic of result.items) {
    topics.set(topic.id, topic);
    topicIds.add(topic.id);
  }
  topicCursor = result.next;
  $('more-topics').hidden = result.items.length < 50;
  renderTopics(!more);
}

async function openManagedTopic(id) {
  topics.set(id, await api(`/sessions/${id}`));
  await selectTopic(id);
}

function markManagedTopicsArchived(ids) {
  ++topicGeneration;
  for (const id of ids) {
    const topic = topics.get(id);
    if (topic) topics.set(id, { ...topic, archived: true });
  }
  renderTopics();
  setTopicHeading();
}

async function refreshManagedTopics(ids, signal) {
  const id = selected;
  const refreshSelected = async () => {
    if (!ids.includes(id)) return;
    topics.set(id, await api(`/sessions/${id}`, { signal }));
    renderTopics();
    if (id === selected) setTopicHeading();
  };
  const results = await Promise.allSettled([loadTopics(false, signal), refreshSelected()]);
  for (const result of results) {
    if (result.status === 'rejected') throw result.reason;
  }
}
function renderOutbox() {
  renderTemplate(
    outbox
      .filter((item) => item.session_id === selected)
      .map(
        (item) => html`
          <div class="pending" data-request-id=${item.key}>
            <span
              >${`${item.sending ? 'Submitting' : 'Awaiting confirmation'} · ${item.content.slice(0, 80)}`}</span
            >
            ${item.sending ? nothing : html`<button type="button" @click=${action(() => deliver(item))}><sola-icon name="RotateCcw"></sola-icon> Retry same submission</button>`}
          </div>
        `
      ),
    $('outbox')
  );
}

async function deliver(item) {
  if (item.sending) return;
  item.sending = true;
  renderOutbox();
  try {
    const result = await api('/runs', {
      method: 'POST',
      headers: { 'Idempotency-Key': item.key },
      body: {
        session_id: item.session_id,
        content: item.content,
        ...(item.image ? { image: item.image } : {}),
        ...(item.documents?.length ? { document_upload_ids: item.documents } : {}),
        ...(item.profile ? { profile: item.profile } : {})
      }
    });
    const index = outbox.findIndex((value) => value.key === item.key);
    if (index !== -1) outbox.splice(index, 1);
    write('sola.outbox', outbox);
    $('notice').hidden = true;
    if (item.session_id === selected) {
      if (!runs.has(result.run.id))
        merge('run', [{ record: result.run, sequence: Number.MAX_SAFE_INTEGER }]);
      queueRefresh(result.run.id);
    }
  } catch (error) {
    if (outbox.some((value) => value.key === item.key)) showError(error);
  } finally {
    item.sending = false;
    write('sola.outbox', outbox);
    renderOutbox();
  }
}
async function submit(event) {
  event.preventDefault();
  if ($('send').disabled) return;
  if (new TextEncoder().encode($('draft').value).length > 32768) {
    showError(new Error('Please keep messages under 32 KiB.'));
    return;
  }
  const item = {
    key: uid(),
    session_id: selected,
    profile: $('profile').value,
    content: $('draft').value,
    image: draftImage,
    documents: draftDocuments.map((file) => file.upload_id),
    sending: false
  };
  outbox.push(item);
  write('sola.outbox', outbox);
  $('draft').value = '';
  draftImage = null;
  draftDocuments = [];
  saveDraft();
  $('draft').focus();
  await deliver(item);
}
async function boot() {
  await api('/auth/session');
  loggedIn = true;
  $('notice').hidden = true;
  await Promise.all([loadTopics(), loadProfiles(), api('/health').then((health) => {
    imageInputs = health.image_inputs;
    documentConversion = health.document_conversion;
    backgroundTimezone = health.background_timezone;
    updateComposer();
  })]);
  const linked = new URLSearchParams(window.location.search).get('session');
  const saved = /^[a-f0-9]{32}$/.test(linked || '') ? linked : read('sola.selected', null);
  if (saved && !topics.has(saved)) {
    try {
      topics.set(saved, await api(`/sessions/${saved}`));
    } catch {
      /* topic may have been removed */
    }
  }
  const target = linked && topics.has(linked) ? linked
    : topics.has(selected) ? selected : topics.has(saved) ? saved
      : [...topics.values()].filter((topic) => !topic.archived).sort(byRecency)[0]?.id;
  if (target) await selectTopic(target);
  else {
    setConnection(navigator.onLine ? 'ready' : 'offline');
    setTopicHeading();
  }
}

async function login(event) {
  event.preventDefault();
  const submit = $('login-form').querySelector('button');
  if (submit.disabled) return;
  submit.disabled = true;
  try {
    await api('/auth/login', {
      method: 'POST',
      body: { password: $('password').value, transport: 'cookie' }
    });
    $('password').value = '';
    text($('login-error'), '');
    $('login-dialog').close();
    await boot();
  } catch (error) {
    text($('login-error'), error.message);
    $('password').value = '';
    $('password').focus();
  } finally {
    submit.disabled = false;
  }
}

function draftKeydown(event) {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (!$('send').disabled) $('composer').requestSubmit();
  }
}

function historyScroll() {
  const h = $('history');
  following = h.scrollHeight - h.scrollTop - h.clientHeight < 64;
  $('latest').hidden = following;
  if (following) $('latest').classList.remove('unseen');
}

function jumpLatest() {
  following = true;
  $('history').scrollTop = $('history').scrollHeight;
  if (document.activeElement === $('latest')) $('history').focus({ preventScroll: true });
  $('latest').hidden = true;
  $('latest').classList.remove('unseen');
}

async function newTopic() {
  if (creatingTopic) return;
  creatingTopic = true;
  try {
    const topic = await api('/sessions', { method: 'POST', body: {} });
    mergeTopic(topic);
    $('topic-search').value = '';
    await selectTopic(topic.id);
    await loadTopics();
    $('draft').focus();
  } finally {
    creatingTopic = false;
  }
}

function editTopic() {
  text($('topic-error'), '');
  const topic = topics.get(selected);
  // The defaults record what was shown, so Save sends only what the operator changed.
  $('topic-name').value = $('topic-name').defaultValue = topic.title;
  $('mode').value = $('mode').dataset.shown = topic.mode;
  $('mode').disabled = runs.size > 0 || outbox.some((item) => item.session_id === selected);
  $('pinned').checked = topic.pinned;
  $('archived').checked = topic.archived;
  $('export-topic').hidden = false;
  $('schedule-follow-up').hidden = topic.archived || topic.parent_session_id ||
    topic.mode === 'ephemeral';
  $('topic-dialog').showModal();
}

function openFollowUp() {
  const topic = topics.get(selected);
  if (!topic || topic.archived || topic.parent_session_id || topic.mode === 'ephemeral') return;
  followUpTopic = topic.id;
  const pending = read(`sola.follow-up.${topic.id}`, null);
  $('follow-up-form').reset();
  $('follow-up-task').value = pending?.body.task || '';
  $('follow-up-at').value = pending?.localAt || '';
  $('follow-up-offset').value = pending?.offset || '';
  $('follow-up-fields').hidden = $('follow-up-submit').hidden = false;
  $('follow-up-schedules').hidden = true;
  text($('follow-up-topic'), topic.title || 'Untitled topic');
  text($('follow-up-timezone'), backgroundTimezone || 'Configured background time zone');
  text($('follow-up-close'), 'Cancel');
  text($('follow-up-status'), '');
  text($('follow-up-error'), '');
  $('topic-dialog').close();
  $('follow-up-dialog').showModal();
}

async function saveFollowUp(event) {
  event.preventDefault();
  const submit = $('follow-up-submit');
  if (submit.disabled || submit.hidden) return;
  const close = $('follow-up-close');
  submit.disabled = close.disabled = true;
  text($('follow-up-error'), '');
  const storageKey = `sola.follow-up.${followUpTopic}`;
  const localAt = $('follow-up-at').value;
  const offset = $('follow-up-offset').value;
  const body = { session_id: followUpTopic, task: $('follow-up-task').value.trim(), at: localAt + offset };
  const pending = read(storageKey, null);
  const key = JSON.stringify(pending?.body) === JSON.stringify(body) ? pending.key : uid();
  write(storageKey, { body, key, localAt, offset });
  try {
    const receipt = await api('/jobs', {
      method: 'POST',
      headers: { 'Idempotency-Key': key },
      body
    });
    write(storageKey, null);
    text($('follow-up-status'), `Scheduled for ${receipt.due_at.replace('T', ' ')}.`);
    $('follow-up-fields').hidden = submit.hidden = true;
    $('follow-up-schedules').hidden = false;
    text(close, 'Done');
  } catch (error) {
    text($('follow-up-error'), error.message);
  } finally {
    submit.disabled = close.disabled = false;
    if (submit.hidden) close.focus();
  }
}

async function exportTopic() {
  const id = selected;
  const button = $('export-topic');
  if (!id || button.disabled) return;
  button.disabled = true;
  text(button, 'Exporting…');
  text($('topic-error'), '');
  try {
    await downloadTopic(id);
  } catch (error) {
    text($('topic-error'), error.message);
  } finally {
    button.disabled = false;
    text(button, 'Export topic');
  }
}

function openImport() {
  $('import-form').reset();
  chooseImport();
  $('import-dialog').showModal();
}

function chooseImport() {
  importBatch = Array.from($('import-file').files, (file) => ({
    file, key: uid(), sessionId: null, error: null
  }));
  $('import-submit').disabled = !importBatch.length;
  text($('import-submit'), 'Import topics');
  text($('import-error'), '');
  text($('import-status'), '');
}

async function importTopic(event) {
  event.preventDefault();
  const picker = $('import-file');
  const submit = $('import-submit');
  const cancel = $('import-cancel');
  if (!importBatch.length || submit.disabled) return;
  picker.disabled = submit.disabled = cancel.disabled = true;
  const alert = $('import-error');
  const status = $('import-status');
  text(alert, '');
  try {
    for (const [index, item] of importBatch.entries()) {
      if (item.sessionId) continue;
      text(status, `Importing file ${index + 1} of ${importBatch.length}…`);
      try {
        const { file, key } = item;
        const { session_id } = await api('/sessions/import', {
          method: 'POST',
          headers: { 'Idempotency-Key': key },
          body: file.slice(0, file.size, 'application/zip')
        });
        item.sessionId = session_id;
        item.error = null;
      } catch (error) {
        item.error = error instanceof TypeError
          ? 'Could not reach Solakit. Retry with the same file.'
          : error.message;
        if (!loggedIn) break;
      }
    }
    const imported = importBatch.filter((item) => item.sessionId).length;
    text(status, `${imported} of ${importBatch.length} files imported.`);
    if (imported < importBatch.length) {
      text(alert, importBatch.filter((item) => item.error)
        .map((item) => `${item.file.name}: ${item.error}`).join('\n'));
      text(submit, 'Retry import');
      if (imported && loggedIn) {
        void $('topic-manager-component').loadPage();
        await loadTopics();
      }
      return;
    }
    const topic = await api(`/sessions/${importBatch.at(-1).sessionId}`);
    topics.set(topic.id, topic);
    $('topic-search').value = '';
    await selectTopic(topic.id);
    await loadTopics();
    $('import-dialog').close();
    $('topic-manager-component').close();
    $('history').focus({ preventScroll: true });
  } catch (error) {
    text(alert, [alert.textContent, error.message].filter(Boolean).join('\n'));
    text(submit, 'Retry import');
  } finally {
    picker.disabled = submit.disabled = cancel.disabled = false;
    if (loggedIn && $('import-dialog').open) submit.focus();
  }
}

async function saveTopic(event) {
  event.preventDefault();
  const submit = $('topic-form').querySelector('button.primary');
  if (submit.disabled) return;
  submit.disabled = true;
  try {
    const name = $('topic-name');
    const mode = $('mode');
    const topic = await api(`/sessions/${selected}`, {
      method: 'PATCH',
      body: {
        ...(name.value !== name.defaultValue ? { title: name.value } : {}),
        ...(mode.value !== mode.dataset.shown ? { mode: mode.value } : {}),
        pinned: $('pinned').checked,
        archived: $('archived').checked
      }
    });
    mergeTopic(topic);
    $('topic-dialog').close();
    await selectTopic(topic.id);
    await loadTopics();
    $('draft').focus();
  } catch (error) {
    showError(error);
  } finally {
    submit.disabled = false;
  }
}

function initialize() {
  setConnection('connecting');
  for (const item of outbox) item.sending = false;
  window.addEventListener('online', connect);
  window.addEventListener('resize', revealTopic);
  window.addEventListener('offline', () => {
    stopTransport();
    if (loggedIn) startPolling();
  });
  window.addEventListener('pagehide', saveDraft);
  for (const type of ['dragover', 'drop']) window.addEventListener(type, (event) => {
    if (isFileDrag(event)) event.preventDefault();
  });
  // Images, disclosures and composer resizes change height outside render(); stay pinned.
  const pin = new ResizeObserver(() => {
    if (following) $('history').scrollTop = $('history').scrollHeight;
  });
  pin.observe($('turns'));
  pin.observe($('history'));
  setInterval(updateTimers, 1000);
  boot().catch((error) => {
    if (loggedIn) showError(error);
    else requireLogin();
  });
}

async function logout() {
  await api('/auth/logout', { method: 'POST' });
  requireLogin();
}

document.addEventListener('sola-auth-required', requireLogin);
document.addEventListener('sola-image-selected', (event) => {
  if (!selected || topics.get(selected)?.archived || !imageInputs) return;
  if ($('attach-files').disabled) return;
  draftImage = event.detail;
  saveDraft();
  closeResult(false);
  if ($('evidence').open) $('evidence').close();
  $('draft').focus({ preventScroll: true });
});
customElements.define('sola-app', SolaApp);
document.querySelector('sola-app').actions = {
  initialize,
  newTopic: action(newTopic),
  loadTopics,
  revealTopic,
  openManagedTopic,
  markManagedTopicsArchived,
  refreshManagedTopics,
  openSettings,
  logout,
  editTopic,
  historyScroll,
  older,
  jumpLatest,
  submit,
  draftKeydown,
  saveDraft,
  pickFiles: action(pickFiles),
  dragFiles,
  dropFiles: action(dropFiles),
  login,
  saveTopic,
  exportTopic,
  openFollowUp,
  saveFollowUp,
  openImport,
  chooseImport,
  importTopic,
  ...settings,
  connect,
  moreEvidence,
  switchEvidence
};
