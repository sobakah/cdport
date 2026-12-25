// cdport's page: what the flow in app.py shows, and its open question.
// Everything comes from /api/state (cdport/web.py); answers go back to
// /api/answer. The flow itself is the terminal's, step for step, but the
// page can go elsewhere instead of answering (/api/goto): back to the start,
// or to any step of the album being worked on.
import { html, render, useState, useEffect, useRef } from '/static/vendor/preact-htm.js';
import { Icon } from '/static/icons.js';
import { tr, trn } from '/static/i18n.js';

async function api(path, body) {
  const options = {};
  if (body !== undefined) {
    options.method = 'POST';
    options.headers = { 'Content-Type': 'application/json' };
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch('/api' + path, options);
  } catch (err) {
    throw new Error(tr('cdport is not responding. Is it still running?'));
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `${response.status} ${response.statusText}`);
  return data;
}

// [number, name, icon, the album step it shows and goes to]
const STEPS = [[0, tr('Tools'), 'tools', null], [1, tr('Disc'), 'disc', null], [2, tr('Rip'), 'down', 'rip'],
  [3, tr('Tags'), 'tag', 'tags'], [4, tr('Lyrics'), 'lyrics', 'lyrics'], [5, tr('Finish'), 'folder', 'finish']];
const STEP_ICONS = Object.fromEntries(STEPS.map(([n, , icon]) => [n, icon]));
const ALBUM_STEP_NUMBERS = { tags: 3, lyrics: 4, finish: 5 };
// Headings without a number, by their key (ui.step): their title is translated.
const HEADING_ICONS = { start: 'home', cover: 'image', release: 'disc' };
// The folder list's places (web.list_folders) by their key.
const PLACE_ICONS = { home: 'home', library: 'note', rips: 'folder' };
// The same links ui.py underlines: never ending in sentence punctuation.
const URL_PATTERN = /(?:https?):\/\/[^\s)\]]*[^\s)\].,;:!?'"]/g;

// Text with its web links clickable; never markup from the text itself.
function Linked({ text }) {
  const parts = [];
  let last = 0;
  for (const match of String(text).matchAll(URL_PATTERN)) {
    if (match.index > last) parts.push(text.slice(last, match.index));
    parts.push(html`<a href=${match[0]} target="_blank" rel="noopener noreferrer">${match[0]}</a>`);
    last = match.index + match[0].length;
  }
  parts.push(String(text).slice(last));
  return parts;
}

const MARKS = { success: '✓', warn: '!', error: '✗' };

// Whether a scroll position is at (or within a few pixels of) the end.
const atEnd = (bottom, height) => bottom >= height - 40;
// Whether to keep following after a scroll event. Only the reader's own
// scrolling decides: the event of the page's own scrolling arrives a frame
// later (much later in a tab in the background), when more output may have
// made the box taller, and would count as the reader leaving the end.
const stillAtEnd = (sticking, own, top, bottom, height) =>
  atEnd(bottom, height) || (sticking && own !== null && Math.abs(top - own) < 1);
const CHECK_MARKS = { true: ['✓', 'k-success'], false: ['!', 'k-warn'], null: ['–', 'k-dim'] };

function Item({ event }) {
  switch (event.kind) {
    case 'info':
      return html`<p class="line"><${Linked} text=${event.text} /></p>`;
    case 'success': case 'warn': case 'error':
      return html`<p class=${'line k-' + event.kind}><span class="mark">${MARKS[event.kind]}</span><span><${Linked} text=${event.text} /></span></p>`;
    case 'dim':
      return html`<p class="line k-dim"><${Linked} text=${event.text} /></p>`;
    case 'field':
      return html`<div class="field"><span class="name">${event.label}</span><span><${Linked} text=${event.text} /></span></div>`;
    case 'check': {
      const [mark, cls] = CHECK_MARKS[String(event.ok)];
      return html`<div class="check"><span class=${'mark ' + cls}>${mark}</span><span class="name">${event.label}</span>
        <span><${Linked} text=${event.text} /></span>${event.note && html`<span class="check-note"><${Linked} text=${event.note} /></span>`}</div>`;
    }
    case 'tool_start':
      return html`<${Tool} event=${event} />`;
    case 'answer':
      return html`<p class="answer"><span class="q">${event.prompt}</span>${event.text}</p>`;
    case 'handoff':
      return html`<p class="line k-dim">${tr('The album opened on {name}’s page: {link} if this tab did not switch.',
        { name: event.name, link: html`<a href=${event.url}>${tr('go there')}</a>` })}</p>`;
    default:
      return null;
  }
}

function Tool({ event }) {
  const body = useRef(null);
  // Like a terminal: follow new output only while scrolled to its end.
  const stick = useRef(true);
  const own = useRef(null);
  const [stopping, setStopping] = useState(false);
  useEffect(() => {
    const box = body.current;
    if (stick.current && box) { box.scrollTop = box.scrollHeight; own.current = box.scrollTop; }
  });
  const scrolled = (e) => {
    const box = e.target;
    stick.current = stillAtEnd(stick.current, own.current, box.scrollTop, box.scrollTop + box.clientHeight, box.scrollHeight);
  };
  const stop = async () => {
    if (!confirm(tr('Stop {name}? It finishes its log first, as on Ctrl+C; cdport then asks what to do.', { name: event.name }))) return;
    setStopping(true);
    await api('/stop-tool', {}).catch(() => {});
  };
  const status = event.running
    ? html`<span class="row-wrap"><span class="spinner" aria-hidden="true"></span> ${tr('running')}</span>`
    : event.code === 0 ? html`<span class="status-ok">${tr('done')}</span>`
      : html`<span class="status-bad">${event.code === null ? tr('failed') : tr('exit code {code}', { code: event.code })}</span>`;
  return html`<div class="tool">
    <div class="tool-head">
      <b>${event.name}</b><span class="cmd mono">${event.text}</span>${status}
      ${event.running && html`<button class="btn btn-small" disabled=${stopping} onClick=${stop}><${Icon} name="stop" size=${14} /> ${stopping ? tr('Stopping…') : tr('Stop {name}', { name: event.name })}</button>`}
    </div>
    ${(event.lines.length > 0 || event.partial) && html`<div class="tool-body mono" ref=${body} onScroll=${scrolled}>${event.lines.join('\n')}${event.partial
      ? html`${event.lines.length ? '\n' : ''}<span class="partial">${event.partial}</span>` : ''}</div>`}
  </div>`;
}

// A cover, or a note where there is none (the Cover Art Archive answers 404).
function Picture({ src }) {
  const [failed, setFailed] = useState(false);
  return failed ? html`<span class="no-picture">${tr('no cover')}</span>`
    : html`<img src=${src} alt="" loading="lazy" onError=${() => setFailed(true)} />`;
}

// --- the tag editor (only on the page; the terminal opens Ear Tag and co.) ------
// The file's other tags as they are, one value per line; emptied, a tag goes.
function OtherTags({ id, title, note, tags, onChange }) {
  const names = Object.keys(tags || {});
  if (!names.length) return null;
  return html`<details class="other-tags">
    <summary class="small"><b>${title}</b> <span class="muted">(${names.length}${note ? ', ' + note : ''})</span></summary>
    <div class="other-grid">
      ${names.map((name) => html`<label class="mono small" for=${id + '-' + name}>${name}</label>
        <textarea id=${id + '-' + name} class="mono" rows=${Math.max(1, tags[name].length)} spellcheck="false"
          value=${tags[name].join('\n')}
          onInput=${(e) => onChange({ ...tags, [name]: e.target.value.split('\n').map((v) => v.trim()).filter(Boolean) })}></textarea>`)}
    </div>
  </details>`;
}

const FEAT = /\s*[(\[](?:feat\.?|ft\.?|featuring)\s+([^)\]]+)[)\]]/i;
const HAS_FEAT = /\s(?:feat\.?|ft\.?|featuring)\s/i;
const JOINS = /\s+(?:feat\.?|ft\.?|featuring|&|and|x|×|with)\s+|\s*,\s*/i;

// "A", "A & B", "A, B & C": the credit for names without join phrases.
function creditFrom(names) {
  const list = names.filter(Boolean);
  if (list.length <= 1) return list[0] || '';
  return list.slice(0, -1).join(', ') + ' & ' + list[list.length - 1];
}

function Chips({ names, onChange, label, id }) {
  const add = (e) => {
    const value = e.target.value.trim();
    if (e.key === 'Enter' && value) {
      e.preventDefault();
      if (!names.includes(value)) onChange([...names, value]);
      e.target.value = '';
    }
  };
  return html`<div class="chips">
    ${names.map((name, i) => html`<span class="chip" key=${name}>${name}
      <button type="button" aria-label=${tr('Remove {name}', { name })} onClick=${() => onChange(names.filter((_, j) => j !== i))}>×</button></span>`)}
    <label class="sr" for=${id}>${label}</label>
    <input id=${id} type="text" class="chip-input" placeholder=${tr('Add a name, then Enter')} onKeyDown=${add} />
  </div>`;
}

function TagEditor({ question, onAnswer, onDirty }) {
  const [loaded, setLoaded] = useState(null);
  const [edit, setEdit] = useState(null);
  const [plan, setPlan] = useState(null);
  const [error, setError] = useState('');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [find, setFind] = useState('');
  const [replace, setReplace] = useState('');

  const load = async () => {
    try {
      const data = await api('/tags');
      setLoaded(data);
      setEdit(JSON.parse(JSON.stringify(data)));
      setError('');
    } catch (err) {
      setError(err.message);
    }
  };
  useEffect(() => { load(); }, []);
  // Unsaved changes: going elsewhere asks first.
  const unsaved = Boolean(edit && loaded && JSON.stringify(edit) !== JSON.stringify(loaded));
  useEffect(() => { onDirty(unsaved); }, [unsaved]);
  useEffect(() => () => onDirty(false), []);
  // What a save would rename, worked out by the server while typing.
  useEffect(() => {
    if (!edit) return undefined;
    const timer = setTimeout(() => api('/tags/plan', edit).then(setPlan).catch(() => {}), 250);
    return () => clearTimeout(timer);
  }, [edit]);

  if (error && !edit) return html`<p class="line k-error"><span class="mark">✗</span>${error}</p>`;
  if (!edit) return html`<p class="muted">${tr('Reading the tags…')}</p>`;

  const dirty = unsaved;
  const set = (change) => setEdit({ ...edit, ...change });
  const setTrack = (i, change) => setEdit({ ...edit, tracks: edit.tracks.map((t, j) => (j === i ? { ...t, ...change } : t)) });
  const planFor = (file) => (plan && plan.files ? plan.files.find((f) => f.file === file) : null);
  const featCount = edit.tracks.filter((t) => FEAT.test(t.title)).length;
  const findCount = find ? edit.tracks.filter((t) => t.title.includes(find)).length : 0;

  const moveFeat = () => setEdit({
    ...edit,
    tracks: edit.tracks.map((t) => {
      const m = t.title.match(FEAT);
      if (!m) return t;
      const guests = m[1].split(/\s*(?:,|&| and )\s*/).map((g) => g.trim()).filter(Boolean);
      const names = (t.artists.length ? t.artists : [t.artist]).filter(Boolean);
      for (const g of guests) if (!names.includes(g)) names.push(g);
      // Only guests the credit does not name yet.
      const credit = t.artist.toLowerCase();
      const added = creditFrom(guests.filter((g) => !credit.includes(g.toLowerCase())));
      const join = HAS_FEAT.test(t.artist) ? '&' : 'feat.';
      return { ...t, title: t.title.replace(m[0], '').trim(), artist: added ? `${t.artist} ${join} ${added}` : t.artist, artists: names };
    }),
  });
  const replaceAll = () => {
    if (!find) return;
    setEdit({ ...edit, tracks: edit.tracks.map((t) => ({ ...t, title: t.title.split(find).join(replace) })) });
  };
  const split = (credit) => credit.split(JOINS).map((n) => n.trim()).filter(Boolean);

  const save = async () => {
    setBusy(true);
    setError('');
    try {
      const result = await api('/tags/save', edit);
      const parts = [trn('Saved {n} track.', 'Saved {n} tracks.', result.changed)];
      if (result.renamed.length) parts.push(trn('Renamed {n} file.', 'Renamed {n} files.', result.renamed.length));
      if (result.folderRenamed) parts.push(tr('Renamed the folder.'));
      if (result.kept.length) {
        parts.push(trn('Kept the name of {n} file cyanrip did not name.', 'Kept the names of {n} files cyanrip did not name.',
          result.kept.length));
      }
      setNote(parts.join(' '));
      await load();
      return true;
    } catch (err) {
      setError(err.message);
      // The edit stays for another try; a write that failed partway may have
      // changed what is in the files.
      api('/tags').then(setLoaded).catch(() => {});
      return false;
    } finally {
      setBusy(false);
    }
  };
  const done = async () => {
    if (dirty && !(await save())) return;
    onAnswer(question.id, 'done');
  };
  // Back to the cover step, then into the editor again.
  const changeCover = async () => {
    if (dirty && !(await save())) return;
    onAnswer(question.id, 'cover');
  };
  const coverOf = (file, id) => `/api/tags/cover?file=${encodeURIComponent(file)}&v=${id}`;
  const coverCount = loaded.tracks.filter((t) => t.cover).length;

  return html`<div class="editor stack">
    <div class="row-wrap cover-row">
      ${loaded.cover
        ? html`<img class="album-cover" src=${coverOf(loaded.tracks[0].file, loaded.cover)} alt=${tr('The album’s cover')} />`
        : html`<span class="album-cover no-picture">${coverCount ? tr('different covers per track') : tr('no cover embedded')}</span>`}
      <div class="stack-tight">
        <span class="muted small">${loaded.cover ? tr('The cover embedded in every track.')
          : coverCount ? trn('{n} of {total} tracks has a cover; it shows below.', '{n} of {total} tracks have a cover; each shows below.',
            coverCount, { total: loaded.tracks.length }) : tr('No track has a cover.')}</span>
        <div><button class="btn btn-small" type="button" disabled=${busy} onClick=${changeCover}><${Icon} name="image" size=${14} /> ${tr('Change the cover…')}</button></div>
        <span class="muted small">${dirty ? tr('Goes back to the cover step, after saving these changes, then returns here.')
          : tr('Goes back to the cover step, then returns here.')}</span>
      </div>
    </div>
    <div class="grid">
      <label>${tr('Album')}<input type="text" value=${edit.album} onInput=${(e) => set({ album: e.target.value })} /></label>
      <label>${tr('Album artist (credit)')}<input type="text" value=${edit.albumArtist} onInput=${(e) => set({ albumArtist: e.target.value })} /></label>
      <label>${tr('Date')}<input type="text" value=${edit.date} onInput=${(e) => set({ date: e.target.value })} /></label>
      <label>${tr('Genre')}<input type="text" value=${edit.genre} onInput=${(e) => set({ genre: e.target.value })} /></label>
    </div>
    <div class="stack-tight">
      <span class="small"><b>${tr('Album artists')}</b> <span class="muted">${tr('(single names, ALBUMARTISTS; optional)')}</span></span>
      <div class="row-wrap">
        <${Chips} id="album-artists" label=${tr('Add an album artist')} names=${edit.albumArtists} onChange=${(names) => set({ albumArtists: names })} />
        ${!edit.albumArtists.length && edit.albumArtist && html`<button class="btn btn-small" type="button"
          onClick=${() => set({ albumArtists: split(edit.albumArtist) })}>${tr('Split from the credit')}</button>`}
      </div>
    </div>
    <${OtherTags} id="album" title=${tr('More tags of the album')} note=${tr('the same in every track')}
      tags=${edit.other} onChange=${(other) => set({ other })} />
    ${edit.differing.length > 0 && html`<p class="line k-warn"><span class="mark">!</span>${tr('The tracks differ in {tags}; saving gives every track the values above.', { tags: edit.differing.join(', ') })}</p>`}
    ${plan && plan.folderName && html`<p class="line k-dim">${tr('The folder will be renamed to {name}.', { name: html`<b class="mono">${plan.folderName}</b>` })}</p>`}

    <div class="row-wrap">
      <span class="label">${tr('All tracks')}</span>
      <button class="btn btn-small" type="button" disabled=${!featCount} onClick=${moveFeat}>${tr('Move “feat.” from titles to artists')}${featCount ? ` (${featCount})` : ''}</button>
      <label class="sr" for="find">${tr('Find in titles')}</label>
      <input id="find" type="text" class="short" placeholder=${tr('Find in titles')} value=${find} onInput=${(e) => setFind(e.target.value)} />
      <label class="sr" for="repl">${tr('Replace with')}</label>
      <input id="repl" type="text" class="short" placeholder=${tr('Replace with')} value=${replace} onInput=${(e) => setReplace(e.target.value)} />
      <button class="btn btn-small" type="button" disabled=${!findCount} onClick=${replaceAll}>${findCount ? tr('Replace in {count}', { count: findCount }) : tr('Replace')}</button>
    </div>

    <div class="tracks">
      ${edit.tracks.map((t, i) => {
        const p = planFor(t.file);
        const old = loaded.tracks[i];
        return html`<div class="track-row" key=${t.file}>
          <div class="stack-tight">
            <span class="mono muted">${t.track || i + 1}</span>
            ${!loaded.cover && t.cover && html`<img class="track-cover" src=${coverOf(t.file, t.cover)} alt="" />`}
          </div>
          <div class="stack-tight">
            <div class="row-wrap numbers">
              <label>${tr('Disc')} <input type="text" class="number" value=${t.disc} onInput=${(e) => setTrack(i, { disc: e.target.value })} /></label>
              <label>${tr('Track')} <input type="text" class="number" value=${t.track} onInput=${(e) => setTrack(i, { track: e.target.value })} /></label>
              ${old.hasLyrics && html`<span class="muted small">${tr('has lyrics (lyrembed edits them)')}</span>`}
            </div>
            <label class="sr" for=${'title' + i}>${tr('Title of track {n}', { n: i + 1 })}</label>
            <input id=${'title' + i} type="text" class=${t.title.trim() ? '' : 'missing'} value=${t.title} onInput=${(e) => setTrack(i, { title: e.target.value })} />
            <label class="sr" for=${'artist' + i}>${tr('Artist of track {n}', { n: i + 1 })}</label>
            <input id=${'artist' + i} type="text" class=${t.artist.trim() ? '' : 'missing'} value=${t.artist} placeholder=${tr('Artist (credit)')}
              onInput=${(e) => setTrack(i, { artist: e.target.value })} />
            <div class="row-wrap">
              <${Chips} id=${'artists' + i} label=${tr('Add an artist to track {n}', { n: i + 1 })} names=${t.artists} onChange=${(names) => setTrack(i, { artists: names })} />
              ${!t.artists.length && split(t.artist).length > 1 && html`<button class="btn btn-small" type="button"
                onClick=${() => setTrack(i, { artists: split(t.artist) })}>${tr('Split: {names}', { names: split(t.artist).join(' · ') })}</button>`}
            </div>
            <span class="mono small ${p && p.newFile ? '' : 'muted'}">${p && p.newFile
              ? html`<s class="muted">${old.file}</s> → ${p.newFile}` : t.file}${p && p.kept ? html` <span class="muted">${tr('(kept: {reason})', { reason: p.kept })}</span>` : ''}</span>
            <${OtherTags} id=${'track' + i} title=${tr('More tags of this track')} note="" tags=${t.other}
              onChange=${(other) => setTrack(i, { other })} />
          </div>
        </div>`;
      })}
    </div>
    ${loaded.others > 0 && html`<p class="line k-dim">${trn('{n} file in another format is not edited here (only FLAC, MP3, Ogg, Opus and M4A).',
      '{n} files in other formats are not edited here (only FLAC, MP3, Ogg, Opus and M4A).', loaded.others)}</p>`}
    ${plan && plan.problem && html`<p class="line k-warn"><span class="mark">!</span>${plan.problem}</p>`}
    ${error && html`<p class="line k-error"><span class="mark">✗</span>${error}</p>`}
    ${note && !dirty && html`<p class="line k-success"><span class="mark">✓</span>${note}</p>`}
    <div class="row-wrap">
      <button class="btn" type="button" disabled=${!dirty || busy} onClick=${() => setEdit(JSON.parse(JSON.stringify(loaded)))}><${Icon} name="undo" /> ${tr('Undo changes')}</button>
      <button class="btn" type="button" disabled=${!dirty || busy || (plan && plan.problem)} onClick=${save}><${Icon} name="save" /> ${tr('Save')}</button>
      <button class="btn btn-primary" type="button" disabled=${busy || (dirty && plan && plan.problem)} onClick=${done}>
        <${Icon} name=${dirty ? 'save' : 'right'} /> ${dirty ? tr('Save and continue') : tr('Continue')}</button>
    </div>
  </div>`;
}

const isDoubleClick = (first, e) => e.detail > 0 && e.timeStamp - first.at < 500
  && Math.hypot(e.clientX - first.x, e.clientY - first.y) < 6;

// Folders to pick an album from: the browser cannot hand out paths, so
// cdport lists them (only while it asks for a folder).
function FolderPicker({ path, onPath, onPick, disabled }) {
  const [listing, setListing] = useState(null);
  const [error, setError] = useState('');
  const load = (target) => api('/folders?path=' + encodeURIComponent(target))
    .then((l) => { setListing(l); setError(''); onPath(l.path); })
    .catch((err) => setError(err.message));
  useEffect(() => { load(path || ''); }, []);
  // A double-click takes the folder, but its first click opens it at once and
  // puts another list under the pointer: the second click counts for the
  // folder of the first, whatever is there by then. (dblclick would name that.)
  const first = useRef(null);
  const pick = useRef(null);
  pick.current = onPick;
  useEffect(() => {
    const second = (e) => {
      const was = first.current;
      first.current = null;
      if (!was || !isDoubleClick(was, e)) return;
      e.preventDefault();
      e.stopPropagation();
      pick.current(was.path);
    };
    addEventListener('click', second, true);
    return () => removeEventListener('click', second, true);
  }, []);
  const open = (e, target) => {
    if (e.detail) first.current = { path: target, at: e.timeStamp, x: e.clientX, y: e.clientY };  // 0: the keyboard
    load(target);
  };
  if (!listing) return error ? html`<p class="line k-warn"><span class="mark">!</span>${error}</p>` : null;
  return html`<div class="stack-tight picker">
    <div class="row-wrap">
      <button class="btn btn-small" type="button" disabled=${!listing.parent} onClick=${() => load(listing.parent)}><${Icon} name="up" size=${14} /> ${tr('Up')}</button>
      ${listing.places.map((p) => html`<button class="btn btn-small" type="button" key=${p.path} onClick=${() => load(p.path)}>
        <${Icon} name=${PLACE_ICONS[p.key] || 'folder'} size=${14} /> ${p.name}</button>`)}
      <span class="muted small">${listing.audioFiles
        ? trn('{n} audio file in this folder', '{n} audio files in this folder', listing.audioFiles)
        : tr('No audio files directly in this folder')}</span>
    </div>
    ${error && html`<p class="line k-warn"><span class="mark">!</span>${error}</p>`}
    <div class="folders">
      ${listing.dirs.map((d) => html`<button class="list-row" type="button" key=${d.path} onClick=${(e) => open(e, d.path)}
        disabled=${disabled}><${Icon} name="folder" /> ${d.name}</button>`)}
      ${!listing.dirs.length && html`<p class="muted small pad-row">${tr('No subfolders.')}</p>`}
      ${listing.truncated && html`<p class="muted small pad-row">${tr('Only the first {count} folders are listed.', { count: 500 })}</p>`}
    </div>
    <span class="muted small">${tr('Click a folder to look inside, double-click to take it.')}</span>
  </div>`;
}

function Question({ question, onAnswer, onDirty }) {
  const [text, setText] = useState(question.kind === 'ask_path' ? question.prefill || '' : '');
  const [sending, setSending] = useState(false);
  const answer = async (value) => {
    if (sending) return;
    setSending(true);
    try { await onAnswer(question.id, value); } finally { setSending(false); }
  };

  // The terminal's keys: an option's key, y/n, Enter for the default.
  const keys = useRef(null);
  keys.current = (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || question.kind === 'tag_editor') return;
    const typing = ['INPUT', 'TEXTAREA'].includes(e.target.tagName);
    // Enter on a focused button or link is that control's own.
    const control = ['BUTTON', 'A', 'SUMMARY'].includes(e.target.tagName);
    if (question.kind === 'choose' && !typing) {
      const hit = question.options.find(([key]) => key === e.key.toLowerCase());
      if (hit) { e.preventDefault(); answer(hit[0]); return; }
      if (e.key === 'Enter' && question.default && !control) { e.preventDefault(); answer(question.default); }
    } else if (question.kind === 'confirm' && !typing) {
      // y and n, and the language's own keys (tr('Y/n') is "J/n" in German).
      const [yes, no] = tr('Y/n').toLowerCase().split('/');
      if (e.key === 'y' || e.key === yes) answer(true);
      else if (e.key === 'n' || e.key === no) answer(false);
      else if (e.key === 'Enter' && !control) { e.preventDefault(); answer(question.default); }
    } else if (question.kind === 'wait' && e.key === 'Enter' && !typing && !control) {
      e.preventDefault();
      answer(null);
    }
  };
  useEffect(() => {
    const handler = (e) => keys.current(e);
    addEventListener('keydown', handler);
    return () => removeEventListener('keydown', handler);
  }, []);

  let body;
  const images = question.images || {};
  if (question.kind === 'tag_editor') {
    body = html`<${TagEditor} question=${question} onAnswer=${onAnswer} onDirty=${onDirty} />`;
  } else if (question.kind === 'choose' && Object.keys(images).length) {
    // Options with a picture as cards (releases, covers), the rest as usual.
    const pictured = question.options.filter(([key]) => images[key]);
    const plain = question.options.filter(([key]) => !images[key]);
    body = html`<div class="cards">${pictured.map(([key, description]) => {
      const [first, ...more] = description.split('\n');
      return html`<button class=${'btn card-option' + (key === question.default ? ' default' : '')} disabled=${sending}
        onClick=${() => answer(key)}>
        <span class="picture"><${Picture} src=${images[key]} /></span>
        <span class="text"><span><span class="key">${key}</span> <${Linked} text=${first} /></span>
          ${more.map((m) => html`<span class="more"><${Linked} text=${m.trim()} /></span>`)}</span>
      </button>`;
    })}</div>
    <div class="options">${plain.map(([key, description]) => html`<button class=${'btn option' + (key === question.default ? ' default' : '')}
      disabled=${sending} onClick=${() => answer(key)}><span class="key">${key}</span><span class="text"><${Linked} text=${description} /></span></button>`)}</div>`;
  } else if (question.kind === 'choose') {
    body = html`<div class="options">${question.options.map(([key, description]) => {
      const [first, ...more] = description.split('\n');
      return html`<button class=${'btn option' + (key === question.default ? ' default' : '')} disabled=${sending}
        onClick=${() => answer(key)}>
        <span class="key">${key}</span>
        <span class="text"><span><${Linked} text=${first} /></span>${more.map((m) => html`<span class="more"><${Linked} text=${m.trim()} /></span>`)}</span>
      </button>`;
    })}</div>`;
  } else if (question.kind === 'confirm') {
    body = html`<div class="row-wrap">
      <button class=${'btn' + (question.default ? ' btn-primary' : '')} disabled=${sending} onClick=${() => answer(true)}><${Icon} name="check" /> ${tr('Yes')}</button>
      <button class=${'btn' + (!question.default ? ' btn-primary' : '')} disabled=${sending} onClick=${() => answer(false)}><${Icon} name="x" /> ${tr('No')}</button>
    </div>`;
  } else if (question.kind === 'wait') {
    body = html`<div class="row-wrap"><button class="btn btn-primary" disabled=${sending} onClick=${() => answer(null)}><${Icon} name="check" /> ${tr('Done')}</button></div>`;
  } else {
    body = html`<form class="row-wrap" onSubmit=${(e) => { e.preventDefault(); answer(text); }}>
      <label class="sr" for="answer">${question.prompt}</label>
      <input id="answer" type="text" class=${question.kind === 'ask_path' && !question.plain ? 'mono' : ''} value=${text} autofocus
        placeholder=${question.default || ''} onInput=${(e) => setText(e.target.value)} />
      <button class="btn btn-primary" type="submit" disabled=${sending}><${Icon} name="check" /> ${question.folders ? tr('Take this folder') : tr('OK')}</button>
      ${question.folders && html`<button class="btn" type="button" disabled=${sending} onClick=${() => answer('')}>${tr('Back')}</button>`}
    </form>
    ${question.folders && html`<${FolderPicker} path=${text} onPath=${setText} onPick=${answer} disabled=${sending} />`}
    ${question.kind === 'ask' && question.default && html`<span class="muted small">${tr('Empty: {value}', { value: question.default })}</span>`}`;
  }
  return html`<section class=${'question' + (question.kind === 'tag_editor' || question.folders ? ' wide' : '')} aria-live="polite">
    <h2><${Linked} text=${question.prompt} /></h2>
    ${body}
  </section>`;
}

function App() {
  const [events, setEvents] = useState([]);
  const [question, setQuestion] = useState(null);
  const [toolRunning, setToolRunning] = useState(false);
  const [finished, setFinished] = useState(null);
  const [error, setError] = useState('');
  const [closed, setClosed] = useState(false);
  const [back, setBack] = useState(null);
  // An update on the page: the new cdport takes over this address, and the
  // tab reloads once it answers (its instance differs).
  const [restarting, setRestarting] = useState(false);
  const [restartLost, setRestartLost] = useState(false);
  // Where the flow is: the album worked on, and where the page may go instead
  // of answering (cdport's ui.navigation).
  const [album, setAlbum] = useState(null);
  const [targets, setTargets] = useState([]);
  const editorDirty = useRef(false);
  const instance = useRef(null);
  const waiting = useRef(false);
  const end = useRef(null);
  const stick = useRef(true);
  const lastHeight = useRef(0);
  const ownScroll = useRef(null);

  useEffect(() => {
    let alive = true;
    let rev = 0;
    (async () => {
      while (alive) {
        try {
          const state = await api(`/state?since=${waiting.current ? 0 : rev}`);
          if (instance.current && state.instance !== instance.current) { location.reload(); return; }
          instance.current = state.instance;
          rev = state.rev;
          // Another program's page takes the tab (lyrembed): go there once;
          // coming back, the same event is not followed again.
          for (const e of state.events) {
            if (e.kind !== 'handoff' || !state.toolRunning) continue;
            const key = `cdport-handoff-${e.id}-${e.url}`;
            let seen = false;
            try { seen = sessionStorage.getItem(key) === '1'; sessionStorage.setItem(key, '1'); } catch (err) { seen = false; }
            if (!seen) { location.href = e.url; return; }
          }
          if (state.events.length) {
            setEvents((list) => {
              const next = list.slice();
              for (const e of state.events) next[e.id] = e;
              return next;
            });
          }
          setQuestion(state.question);
          setAlbum(state.album);
          setTargets(state.targets || []);
          setToolRunning(state.toolRunning);
          setFinished(state.finished);
          if (state.returnUrl) setBack({ url: state.returnUrl, name: state.returnName });
          waiting.current = state.restarting;
          setRestarting(state.restarting);
          setError('');
          if (state.finished !== null && !state.question) await new Promise((r) => setTimeout(r, 2000));
        } catch (err) {
          if (!waiting.current) setError(err.message);
          await new Promise((r) => setTimeout(r, waiting.current ? 500 : 2000));
        }
      }
    })();
    const ping = setInterval(() => api('/ping', {}).catch(() => {}), 15000);
    const closing = () => navigator.sendBeacon('/api/closing', '');
    addEventListener('pagehide', closing);
    return () => { alive = false; clearInterval(ping); removeEventListener('pagehide', closing); };
  }, []);

  useEffect(() => {
    if (!restarting) return undefined;
    const timer = setTimeout(() => setRestartLost(true), 60000);
    return () => clearTimeout(timer);
  }, [restarting]);

  // Like a terminal: new content scrolls the page only for a reader who was
  // at its end; one who scrolled up to read stays where they are.
  // Only the reader's own scrolling decides (stillAtEnd): by the time the
  // page's own scroll arrives, a loading picture may have made it taller.
  const follow = () => {
    const height = document.documentElement.scrollHeight;
    if (height !== lastHeight.current && stick.current) {
      scrollTo(0, height);
      ownScroll.current = scrollY;
    }
    lastHeight.current = height;
  };
  useEffect(() => {
    const onScroll = () => {
      stick.current = stillAtEnd(stick.current, ownScroll.current, scrollY, scrollY + innerHeight,
        document.documentElement.scrollHeight);
    };
    addEventListener('scroll', onScroll, { passive: true });
    // Pictures (covers in a question) make the page taller after it was
    // drawn, without a new render: follow the height itself.
    const grows = new ResizeObserver(follow);
    grows.observe(document.body);
    return () => { removeEventListener('scroll', onScroll); grows.disconnect(); };
  }, []);
  useEffect(follow);

  const answer = async (id, value) => {
    // Whoever answers is at the question, the page's end: what comes next
    // follows, even after a nudge upwards (scrolling past a list's top).
    stick.current = true;
    try {
      await api('/answer', { id, value });
    } catch (err) {
      setError(err.message);
    }
  };
  // Somewhere else instead of the open question: the flow goes there.
  const canGo = (target) => targets.includes(target) && !toolRunning && finished === null && !restarting;
  const goto = async (target) => {
    if (editorDirty.current && !confirm(tr('The tag editor has unsaved changes. Leave without saving them?'))) return;
    try { await api('/goto', { target }); } catch (err) { setError(err.message); }
  };
  const quit = async () => {
    if (!confirm(tr('Stop cdport here? Finished steps are saved; start it again to continue.'))) return;
    try { await api('/quit', {}); } catch (err) { setError(err.message); }
  };
  const close = async () => {
    await api('/close', {}).catch(() => {});
    // Started from another program's page (lyrembed's "Import a CD"): back there.
    if (back) location.href = back.url;
    else setClosed(true);
  };

  // Steps as the flow announced them; the log grouped under them.
  const sections = [];
  for (const e of events) {
    if (!e) continue;
    if (e.kind === 'step' || !sections.length) {
      sections.push({ step: e.kind === 'step' ? e : null, items: [] });
      if (e.kind === 'step') continue;
    }
    sections[sections.length - 1].items.push(e);
  }
  const reached = sections.map((s) => s.step).filter(Boolean);
  const current = reached.length ? reached[reached.length - 1].number : null;
  const seen = new Set(reached.map((s) => s.number));
  // Only an album's tags (cdport FOLDER --edit-tags, or the start's "t"):
  // the workflow's steps do not apply.
  const editingOnly = Boolean(album && album.steps && !Object.keys(album.steps).length);
  // A step's look in the header: the one running now; with an album open,
  // its steps as the album records them; otherwise only the tools are done.
  const stepState = (n, step) => {
    const now = album && ALBUM_STEP_NUMBERS[album.now] !== undefined ? ALBUM_STEP_NUMBERS[album.now] : current;
    if (n === now && finished === null) return 'now';
    if (n === 0) return seen.has(0) ? 'done' : '';
    if (!album || !album.steps) return '';
    if (n === 1) return album.steps.rip === 'done' ? 'done' : '';
    const recorded = album.steps[step];
    return recorded === 'done' ? 'done' : recorded === 'skipped' ? 'skipped' : '';
  };

  return html`
    <header class="topbar">
      <div><span class="brand"><img src="/static/logo.svg" alt="" width="28" height="28" /><span class="brand-name">cdport</span></span></div>
      ${editingOnly ? html`<div class="steps"><span class="step now"><span class="step-go"><span class="dot"><${Icon} name="tag" size=${14} /></span>
        <span class="step-name">${tr('Tag editor')}</span></span></span></div>` : html`<ol class="steps" aria-label=${tr('Workflow')}>
        ${STEPS.map(([n, name, icon, step]) => {
          const state = stepState(n, step);
          const target = step && step !== 'rip' && canGo(step) ? step : null;
          const inner = html`<span class="dot"><${Icon} name=${state === 'done' ? 'check' : state === 'skipped' ? 'right' : icon} size=${14} /></span>
            <span class="step-name">${name}</span>`;
          return html`<li class=${'step ' + state} key=${n}>${target
            ? html`<button class="step-go" type="button" aria-current=${state === 'now' ? 'step' : null}
                title=${state === 'done' ? tr('Go to {step} (done; again)', { step: name })
                  : state === 'skipped' ? tr('Go to {step} (skipped)', { step: name }) : tr('Go to {step}', { step: name })}
                onClick=${() => goto(target)}>${inner}</button>`
            : html`<span class="step-go" aria-current=${state === 'now' ? 'step' : null}>${inner}</span>`}</li>`;
        })}
      </ol>`}
      <div class="topbar-end">
        ${canGo('start') && html`<button class="btn btn-flat" title=${tr('Back to the start: another disc or album (what is done stays done)')}
          onClick=${() => goto('start')}><${Icon} name="home" /><span class="btn-text">${tr('Start')}</span></button>`}
        ${finished === null && html`<button class="btn btn-flat" disabled=${toolRunning} title=${toolRunning ? tr('A tool is running: stop it first') : tr('Stop cdport')}
          onClick=${quit}><${Icon} name="stop" /><span class="btn-text">${tr('Stop cdport')}</span></button>`}
      </div>
    </header>
    ${album && finished === null && html`<div class="album-bar">
      <img class="album-thumb" src=${`/api/album-cover?v=${encodeURIComponent(album.folder)}-${coverRev(events)}`} alt=""
        onError=${(e) => { e.target.style.visibility = 'hidden'; }} onLoad=${(e) => { e.target.style.visibility = ''; }} />
      <div class="stack-tight grow">
        <b class="album-name">${album.name}</b>
        <span class="mono small muted album-path">${album.path}</span>
      </div>
      ${targets.includes('cover') && html`<button class="btn btn-small" type="button" disabled=${!canGo('cover')}
        onClick=${() => goto('cover')}><${Icon} name="image" size=${14} /> ${tr('Cover…')}</button>`}
    </div>`}
    <main>
      ${sections.map((s, i) => html`<section class=${'section' + (i < sections.length - 1 ? ' old' : '')} key=${i}>
        ${s.step && html`<h2><span class="dot"><${Icon} name=${STEP_ICONS[s.step.number] || HEADING_ICONS[s.step.key] || 'flag'} size=${14} /></span>${s.step.text}</h2>`}
        ${s.items.map((e) => html`<${Item} key=${e.id} event=${e} />`)}
      </section>`)}
      ${question && html`<${Question} key=${question.id} question=${question} onAnswer=${answer}
        onDirty=${(dirty) => { editorDirty.current = dirty; }} />`}
      ${restarting && !restartLost && html`<p class="note note-info row-wrap"><span class="spinner" aria-hidden="true"></span>
        ${tr('Starting the new cdport… this page reloads once it answers.')}</p>`}
      ${restartLost && html`<p class="note note-error">${tr('The new cdport did not answer on this address. Start cdport '
        + 'again (in a terminal or from the app menu); it opens a new page.')}</p>`}
      ${finished !== null && !question && html`<section class="section finished status">
        <img class="status-icon" src="/static/icon.svg" alt="" />
        <h1>${finished === 0 ? tr('cdport has finished') : finished === 130 ? tr('cdport was stopped')
          : tr('cdport ended with exit code {code}', { code: finished })}</h1>
        <p class="muted">${finished === 0 ? tr('Everything above is done.') : tr('Finished steps are saved; start cdport again to continue.')}</p>
        <div class="row-wrap"><button class="btn btn-primary" onClick=${close}><${Icon} name="check" /> ${back ? tr('Done – back to {name}', { name: back.name }) : tr('Close')}</button></div>
      </section>`}
      <div ref=${end}></div>
    </main>
    ${error && html`<div class="toasts"><div class="toast toast-error" role="alert"><span>${error}</span></div></div>`}
    ${closed && html`<div class="overlay"><div class="card status">
      <img class="status-icon" src="/static/icon.svg" alt="" />
      <h1>${tr('cdport has ended')}</h1>
      <p class="muted">${tr('You can close this tab.')}</p>
    </div></div>`}
  `;
}

// The album bar's cover is asked for again when its folder changes, or a
// cover was embedded or changed (covertool.offer says so): not at every
// revision.
function coverRev(events) {
  return events.filter((e) => e && e.kind === 'success' && e.topic === 'cover').length;
}

render(html`<${App} />`, document.getElementById('app'));
