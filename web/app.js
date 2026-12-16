/* Planauflagen Stadt Zürich - slippy map of public street plans. */
'use strict';

const I18N = {
  de: {
    title: 'Karte der Planauflagen Stadt Zürich',
    search: 'Suche: Projektnummer, Titel, Projektleitung, Strasse',
    layers: 'Ebenen',
    projects: 'Projekte',
    source: 'Daten: Tiefbauamt Stadt Zürich, Amtliche Vermessung. Stand:',
    noMap: 'keine Karte',
    unplaced: 'Karte nicht verortet',
    versions: 'Versionen',
    version: 'Version',
    active: 'aktuell',
    openUntil: 'Auflage bis',
    noSheets: 'kein georeferenzierter Plan',
    loading: 'Pläne werden geladen …',
    tooMany: 'Für die Planansicht hineinzoomen',
    leader: 'Projektleitung',
    official: 'Planauflage',
    of: 'von',
    showing: 'Angezeigt',
    toggle: 'Plan ein-/ausblenden (mit Shift: nur diesen Plan zeigen)',
    toggleSheet: 'Dieses Blatt ein-/ausblenden',
    unsolo: 'Nur dieser Plan wird gezeigt – klicken, um wieder alle zu zeigen',
    drag: 'Ziehen, um die Reihenfolge auf der Karte zu ändern',
    background: 'Hintergrund',
    published: 'Publiziert',
    filters: 'Filter',
    expandList: 'Liste über die ganze Höhe',
    showMap: 'Karte zeigen',
    hideList: 'Liste ausblenden',
    showList: 'Liste zeigen',
    welcomeIntro: 'Die Karte zeigt die öffentlichen Planauflagen der Stadt Zürich: Pläne, die zur Stellungnahme ' +
      'öffentlich aufliegen oder auflagen.',
    welcomeItems: [
      'Zu jedem Projekt lässt sich jede verfügbare Version der Pläne auswählen; wo vorhanden, ist sie mit der ' +
        'Seite der Stadt verlinkt.',
      'Mehrere Projekte können gleichzeitig angezeigt werden; ihre Reihenfolge lässt sich unter «Angezeigt» ' +
        'per Drag-and-drop ändern.',
      'Mit dem Augen-Symbol {eye} lassen sich Projekte ausblenden.',
      'Projekte lassen sich nach Art und nach Publikationsdatum filtern.',
      'Das Archiv ist seit 2022 vollständig; davor ist die Abdeckung lückenhaft.',
      'Standardmässig sind alle Ebenen der Pläne eingeblendet, ausser den Legenden und den Ebenen der ' +
        'Verkehrsvorschriften (deren Vordergrund wird beim Anklicken eines solchen Projekts eingeblendet); unter ' +
        '«Ebenen» lassen sie sich ein- und ausblenden.',
    ],
    welcomeOk: 'Zur Karte',
    measure: 'Messen',
    measureHint: 'Messen: Punkte anklicken. Ab dem dritten Punkt liegt jeder Punkt auf der Linie durch ' +
      'die zwei vorherigen; Shift gedrückt halten für einen freien Punkt. Beenden: Enter, Esc, ' +
      'Rechtsklick oder letzten Punkt nochmals anklicken.',
    deleteMeasure: 'Messung löschen (Entf)',
  },
  en: {
    title: 'Map of Zurich public plan displays',
    search: 'Search: project number, title, project leader, street',
    layers: 'Layers',
    projects: 'Projects',
    source: 'Data: Tiefbauamt Stadt Zürich, cadastral survey. As of:',
    noMap: 'no map',
    unplaced: 'map not placed',
    versions: 'versions',
    version: 'Version',
    active: 'current',
    openUntil: 'open until',
    noSheets: 'no georeferenced plan',
    loading: 'Loading plans …',
    tooMany: 'Zoom in to see the plans',
    leader: 'Project leader',
    official: 'Plan display',
    of: 'of',
    showing: 'Showing',
    toggle: 'Show/hide plan (Shift: show only this plan)',
    toggleSheet: 'Show/hide this sheet',
    unsolo: 'Only this plan is shown – click to show all again',
    drag: 'Drag to change the stacking order on the map',
    background: 'Background',
    published: 'Published',
    filters: 'Filters',
    expandList: 'Full-height list',
    showMap: 'Show map',
    hideList: 'Hide list',
    showList: 'Show list',
    welcomeIntro: 'This map shows the public plan displays of the City of Zurich: plans that are or were on ' +
      'public display for comment.',
    welcomeItems: [
      'For each project, every available version of its plans can be selected; where available, it links to ' +
        'the city\'s web page.',
      'Several projects can be shown at the same time; change their order under "Showing" by drag and drop.',
      'Hide a project with the eye icon {eye}.',
      'Filter projects by type and by publication date.',
      'The archive is complete since 2022; coverage before that is incomplete.',
      'By default all layers of the plans are shown except the legends and the traffic-order layers (their ' +
        'foreground is switched on when you click such a project); toggle them under "Layers".',
    ],
    welcomeOk: 'Go to the map',
    measure: 'Measure',
    measureHint: 'Measuring: click points. From the third point on, each point lies on the line through ' +
      'the previous two; hold Shift for a free point. Finish: Enter, Esc, right-click or click the last ' +
      'point again.',
    deleteMeasure: 'Delete measurement (Del)',
  },
};
const ART = {
  p13: {de: '§13 StrG', en: '§13 Road Act'},
  be13: {de: 'Bericht Einwendungen §13 StrG', en: 'Report on objections §13 Road Act'},
  p1617: {de: '§§16/17 StrG', en: '§§16/17 Road Act'},
  p108: {de: '§108', en: '§108'},
  emuvp: {de: 'UVP', en: 'EIA'},
};
// project types for the list filters
const KINDS = [
  ['road', {de: 'Strassenprojekte', en: 'Road projects'}],
  ['noise', {de: 'Verkehrsvorschriften', en: 'Traffic orders'}],
  ['waste', {de: 'Sammelstellen', en: 'Collection points'}],
];
const activeKinds = new Set(JSON.parse(localStorage.getItem('kinds') || 'null') || KINDS.map((k) => k[0]));

// colours of the projects whose plans are rendered (chips, sidebar, plan outline)
const PALETTE = ['#e6194b', '#3cb44b', '#4363d8', '#f58231', '#911eb4', '#0fa3b1', '#f032e6',
  '#9a6324', '#469990', '#800000', '#808000', '#000075', '#bfa600', '#7b2cbf'];
// cache budget in uncompressed plan JSON; MapLibre's (single) worker retains ~20x that after tiling
// at z15-16 and ~45x once tiled down to z19
const MIN_PLAN_ZOOM = 15.5;  // plans are drawn from here on, where the basemap tiles are fully detailed
const CACHE_SHEETS = 30;
const CACHE_BYTES = 40e6;        // drawn sheets always stay; hidden ones are dropped beyond this
const sheetSize = (s) => s.size || 1.5e6;  // index.json without sizes: about the median plan

// alternative background: the city's cadastral survey (AV), rendered by its WMS in Web Mercator
const AV_LAYERS = ['Bodenbedeckung >1:25000', 'Bodenbedeckung >1:7500 <1:25000',
  'Bodenbedeckungslinien >1:7500 <1:12500', 'Bodenbedeckung kleiner 1:7500', 'Bodenbedeckungslinien <1:7500',
  'Einzelflächen', 'Einzelflächen Brücken und Passarelle', 'Einzellinien', 'Strassennamen',
  'Strassennamen Übersichtsplan 5000', 'Hausnummer Label', 'Hausnummer Übersichtsplan 5000'];
const AV_HIDPI = window.devicePixelRatio >= 1.5;
const AV_TILES = 'https://www.ogd.stadt-zuerich.ch/wms/geoportal/Amtliche_Vermessung_Stadt_Zuerich' +
  '?SERVICE=WMS&REQUEST=GetMap&VERSION=1.3.0&STYLES=&CRS=EPSG:3857&FORMAT=image/png&TRANSPARENT=true' +
  // the server's default is 90.7 dpi; double it for sharp tiles on high-density screens
  (AV_HIDPI ? '&WIDTH=1024&HEIGHT=1024&DPI=181' : '&WIDTH=512&HEIGHT=512') +
  '&LAYERS=' + encodeURIComponent(AV_LAYERS.join(',')) + '&BBOX={bbox-epsg-3857}';

// the WMS sends no caching headers, so the browser refetched every tile (and the service rate-limits):
// 'avcache://<url>' tiles are kept in IndexedDB (works on plain http, unlike the Cache API) for
// AV_TTL; when the service fails, a stale copy is used if there is one
const AV_TTL = 30 * 864e5;
const tileDb = new Promise((res, rej) => {
  const r = indexedDB.open('av-tiles', 1);
  r.onupgradeneeded = () => r.result.createObjectStore('t').createIndex('t', 't');
  r.onsuccess = () => res(r.result);
  r.onerror = () => rej(r.error);
}).then((db) => {
  // drop expired tiles once per page load (key cursor on the time index: no tile data is read)
  const store = db.transaction('t', 'readwrite').objectStore('t');
  store.index('t').openKeyCursor(IDBKeyRange.upperBound(Date.now() - AV_TTL)).onsuccess = (e) => {
    const c = e.target.result;
    if (!c) return;
    store.delete(c.primaryKey);
    c.continue();
  };
  return db;
}).catch((e) => { console.error('tile cache unavailable', e); return null; });
function idb(db, mode, fn) {
  return new Promise((res, rej) => {
    const r = fn(db.transaction('t', mode).objectStore('t'));
    r.onsuccess = () => res(r.result);
    r.onerror = () => rej(r.error);
  });
}
maplibregl.addProtocol('avcache', async (params, ac) => {
  const url = params.url.slice('avcache://'.length);
  const db = await tileDb;
  const hit = db && await idb(db, 'readonly', (s) => s.get(url)).catch(() => null);
  if (hit && Date.now() - hit.t < AV_TTL) return {data: hit.data};
  try {
    const r = await fetch(url, {signal: ac.signal});
    // a WMS error comes as a 200 XML document: not an image, not cached
    if (!r.ok || !(r.headers.get('content-type') || '').startsWith('image/')) throw new Error(`WMS ${r.status}`);
    const data = await r.arrayBuffer();
    if (db) idb(db, 'readwrite', (s) => s.put({t: Date.now(), data}, url)).catch(() => {});
    return {data};
  } catch (e) {
    if (hit && e.name !== 'AbortError') return {data: hit.data};
    throw e;
  }
});
const AV_BOUNDARY = 'https://www.ogd.stadt-zuerich.ch/wfs/geoportal/Amtliche_Vermessung_Stadt_Zuerich' +
  '?SERVICE=WFS&REQUEST=GetFeature&VERSION=1.1.0&OUTPUTFORMAT=application/json&SRSNAME=EPSG:4326' +
  '&TYPENAME=av_ge_gemeindegrenze_a';
const BACKGROUNDS = [  // the default first
  ['av', {de: 'Amtliche Vermessung', en: 'Cadastral survey'}],
  ['swisstopo', {de: 'swisstopo', en: 'swisstopo'}],
];
let background = localStorage.getItem('bg') === 'swisstopo' ? 'swisstopo' : 'av';  // default: cadastral survey
let baseLayers = [];              // layers of the swisstopo style: [id, visibility]

let lang = localStorage.getItem('lang') || 'de';  // default German, whatever the browser's language
if (!I18N[lang]) lang = 'de';
let index = null;
let visibleCats = null;           // Set of category keys
const selVersion = {};            // project id -> version index
const loaded = new Map();         // doc id -> {pid, lastUsed}
let selectedPid = null;
let showing = [];                 // projects whose plan details are rendered, top of the stack first
let order = [];                   // their ids in that order (user-sortable, newcomers on top)
const colorOf = new Map();        // project id -> colour while it is shown
const hidden = new Set(JSON.parse(localStorage.getItem('hidden') || '[]'));  // project ids toggled off
let soloPid = null;               // project shown alone (Shift+eye; not saved): all others hidden
const hiddenSheets = new Set(JSON.parse(localStorage.getItem('hiddenSheets') || '[]'));  // sheet docs toggled off
const isHidden = (pid) => (soloPid ? pid !== soloPid : hidden.has(pid));
let want = new Set();             // sheet docs that should be drawn
const SUFFIXES = ['-bg', '-img', '-base', '-fill', '-line', '-glyph'];
// area fills of the base data and other non-project layers ('-base' layers, see restack)
const BASE_CATS = new Set(['titel', 'geoz', 'other']);
const BORDER_W = 3;                 // px, coloured outline of the drawn sheets
const t = (k) => I18N[lang][k];

const map = new maplibregl.Map({
  container: 'map',
  style: 'https://vectortiles.geo.admin.ch/styles/ch.swisstopo.lightbasemap.vt/style.json',
  center: [8.5417, 47.3769],
  zoom: 12,
  hash: true,
  maxPitch: 0,
  dragRotate: false,
});
map.addControl(new maplibregl.NavigationControl({showCompass: false}), 'top-right');
map.addControl(new maplibregl.ScaleControl({unit: 'metric'}), 'bottom-right');

// no zooming out beyond the whole city (its boundary's bbox), and no panning away from it, for the
// current map size. The pan limit is the view at that zoom: the city bbox widened to the window's
// aspect (MapLibre keeps the whole view inside maxBounds, so the bare bbox would forbid that zoom)
const CITY_BOUNDS = [[8.448, 47.3202], [8.6255, 47.4347]];
function fitCityLimits() {
  const el = map.getContainer();
  if (!el.clientWidth || !el.clientHeight) return;  // map hidden (phone, list at full height)
  const cam = map.cameraForBounds(CITY_BOUNDS, {padding: 20});
  if (!cam) return;
  const ws = 512 * 2 ** cam.zoom;   // world size in px at that zoom
  const c = maplibregl.MercatorCoordinate.fromLngLat(cam.center);
  const hw = (el.clientWidth / 2 + 1) / ws;
  const hh = (el.clientHeight / 2 + 1) / ws;
  map.setMinZoom(cam.zoom);
  map.setMaxBounds([new maplibregl.MercatorCoordinate(c.x - hw, c.y + hh).toLngLat(),
    new maplibregl.MercatorCoordinate(c.x + hw, c.y - hh).toLngLat()]);
}
fitCityLimits();
map.on('resize', fitCityLimits);

function norm(s) {
  return (s || '').toLowerCase()
      .replace(/ä/g, 'ae').replace(/ö/g, 'oe').replace(/ü/g, 'ue').replace(/ß/g, 'ss')
      .replace(/[éè]/g, 'e').replace(/[^a-z0-9]+/g, ' ');
}

function defaultVersion(p) {
  // the newest version with plans published in the date window, else the newest with plans
  const inWin = p.versions.findIndex((v) => v.sheets.length && versionInWindow(v));
  if (inWin >= 0) return inWin;
  const i = p.versions.findIndex((v) => v.sheets.length);
  return i < 0 ? 0 : i;
}
function curVersion(p) {
  return p.versions[selVersion[p.id] ?? defaultVersion(p)];
}
function fmtDate(iso) {
  if (!iso) return '';
  const [y, m, d] = iso.split('-');
  return lang === 'de' ? `${d}.${m}.${y}` : iso;
}
function artLabel(v) {
  return (ART[v.art] || {})[lang] || v.artLabel;
}
// on display today (by the browser's date): the city's 'active' flag is only as fresh as the last data
// fetch; it is used only for versions without an end date
function isOpen(v) {
  if (!v.to) return v.active;
  const today = isoDay(new Date());
  return (!v.from || v.from <= today) && today <= v.to;
}
function versionLabel(v) {
  return `${fmtDate(v.from)} · ${artLabel(v)}`;
}

// ------------------------------------------------------------------ sidebar

const BRAND = 'Züri plant!';        // the app's name, in both languages; t('title') describes it

// the subtitle (descriptive name, under the 'Züri plant!' title) on one line: from 12px down in half
// pixels (to 10px at most) until it fits next to the language buttons
function fitTitle() {
  const h = document.getElementById('subtitle');
  h.style.fontSize = '';
  for (let fs = 12; fs > 10 && h.scrollWidth > h.clientWidth; fs -= 0.5) h.style.fontSize = `${fs - 0.5}px`;
}
window.addEventListener('resize', fitTitle);

// mobile: the sidebar is a bottom sheet under the map, at half height, full height (covering the map)
// or hidden (only its header showing); its up/down buttons step between these
const MOBILE = window.matchMedia('(max-width: 700px)');
let sheet = 'half';
const sheetUp = document.getElementById('sheet-up');
const sheetDown = document.getElementById('sheet-down');
function setSheet(state) {
  const was = sheet;
  sheet = state;
  document.body.classList.toggle('sheet-full', state === 'full');
  document.body.classList.toggle('sheet-hidden', state === 'hidden');
  sheetTitles();
  // back to half height: the shown projects if any, else the project list
  if (was === 'full' && state === 'half') openOnly(hasShowing() ? 'showing' : 'projects');
  if (state !== 'full') map.resize();  // the map changed size (at full height it is hidden: left as is)
}
function sheetTitles() {
  sheetUp.title = t(sheet === 'hidden' ? 'showList' : 'expandList');
  sheetDown.title = t(sheet === 'full' ? 'showMap' : 'hideList');
  sheetShow.title = t('showList');
}
// with the sheet hidden, a floating map button (bottom right, like the zoom buttons) brings it back
const sheetShow = document.createElement('button');
sheetShow.className = 'material-symbols-outlined';
sheetShow.textContent = 'keyboard_arrow_up';
sheetShow.onclick = () => setSheet('half');
map.addControl({
  onAdd() {
    const div = document.createElement('div');
    div.className = 'maplibregl-ctrl maplibregl-ctrl-group';
    div.id = 'sheet-show';
    div.append(sheetShow);
    return div;
  },
  onRemove() {},
}, 'bottom-right');
sheetUp.onclick = () => setSheet(sheet === 'hidden' ? 'half' : 'full');
sheetDown.onclick = () => setSheet(sheet === 'full' ? 'half' : 'hidden');

// sidebar sections (open state get/set). On a phone at half height there is room for about one
// project, so there opening a section closes the others.
const layersBox = document.getElementById('layers');
const filtersBox = document.getElementById('filters-box');
const listsBox = document.getElementById('lists');
const SECTIONS = {
  layers: [() => layersBox.open, (on) => { layersBox.open = on; }],
  filters: [() => filtersBox.open, (on) => { filtersBox.open = on; }],
  showing: [() => !listsBox.classList.contains('showing-collapsed'), (on) => listsBox.classList.toggle('showing-collapsed', !on)],
  projects: [() => !listsBox.classList.contains('projects-collapsed'), (on) => listsBox.classList.toggle('projects-collapsed', !on)],
};
const halfSheet = () => MOBILE.matches && sheet === 'half';
const hasShowing = () => listsBox.classList.contains('has-showing');
function openOnly(name) {
  for (const [key, [, set]] of Object.entries(SECTIONS)) set(key === name);
}
function sectionOpened(name) {
  if (halfSheet() && SECTIONS[name][0]()) openOnly(name);
}
layersBox.addEventListener('toggle', () => sectionOpened('layers'));
filtersBox.addEventListener('toggle', () => sectionOpened('filters'));
// on a phone, layers and filters start collapsed (and only the project list open); also when the
// window becomes phone-sized (e.g. a rotated tablet), back at half height
if (MOBILE.matches) openOnly('projects');
MOBILE.addEventListener('change', (e) => {
  if (!e.matches) return;
  setSheet('half');
  openOnly('projects');
});

// explanation shown on the first visit (closing it is remembered); it has its own language toggle, as
// the sidebar's is behind the modal dialog
function showWelcome() {
  const dlg = document.getElementById('welcome');
  renderWelcome();
  dlg.onclose = () => localStorage.setItem('welcomed', '1');
  dlg.showModal();
  dlg.querySelector('form button').focus();
}

function renderWelcome() {
  const dlg = document.getElementById('welcome');
  dlg.innerHTML = '';
  const head = document.createElement('div');
  head.className = 'welcome-head';
  const h = document.createElement('h2');
  h.textContent = BRAND;
  const sub = document.createElement('div');
  sub.className = 'welcome-sub';
  sub.textContent = t('title');
  const titles = document.createElement('div');
  titles.append(h, sub);
  const toggle = document.createElement('div');
  toggle.className = 'lang-toggle';
  for (const l of ['de', 'en']) {
    const b = document.createElement('button');
    b.type = 'button';
    b.dataset.lang = l;
    b.textContent = l.toUpperCase();
    b.classList.toggle('on', l === lang);
    b.onclick = () => setLang(l);
    toggle.append(b);
  }
  head.append(titles, toggle);
  const p = document.createElement('p');
  p.textContent = t('welcomeIntro');
  const ul = document.createElement('ul');
  for (const item of t('welcomeItems')) {
    const li = document.createElement('li');
    item.split('{eye}').forEach((part, i) => {
      if (i) {
        const eye = document.createElement('span');
        eye.className = 'material-symbols-outlined';
        eye.textContent = 'visibility';
        li.append(eye);
      }
      li.append(part);
    });
    ul.append(li);
  }
  const form = document.createElement('form');
  form.method = 'dialog';
  const ok = document.createElement('button');
  ok.textContent = t('welcomeOk');
  form.append(ok);
  dlg.append(head, p, ul, form);
}

function setLang(l) {
  lang = l;
  localStorage.setItem('lang', lang);
  applyLang();
}

function applyLang() {
  document.documentElement.lang = lang;
  document.querySelectorAll('[data-i18n]').forEach((el) => { el.textContent = t(el.dataset.i18n); });
  document.getElementById('search').placeholder = t('search');
  document.querySelectorAll('#lang button').forEach((b) => b.classList.toggle('on', b.dataset.lang === lang));
  document.title = `${BRAND} – ${t('title')}`;
  fitTitle();
  showLoading();  // the map's status message ("Zoom in ..."/"Loading ...") in the new language
  if (measureBtn) measureBtn.title = t('measure');
  sheetTitles();
  const dlg = document.getElementById('welcome');
  if (dlg.open) {
    renderWelcome();
    dlg.querySelector(`.lang-toggle button[data-lang="${lang}"]`).focus();
  }
  if (index) {
    renderLayers();
    renderFilters();
    renderDateFilter();
    renderProjects();
    updateChips();
    document.getElementById('generated').textContent = fmtDate(index.generated.slice(0, 10));
  }
}

const LAYER_GROUPS = [
  {id: 'existing', de: 'Bestand', en: 'Existing', keys: ['bestand', 'bestand_baeume']},
  {id: 'project', de: 'Projekt', en: 'Project', keys: ['projekt', 'projekt_flaeche', 'projekt_baeume', 'vbz', 'abbruch']},
];

function saveCats() {
  localStorage.setItem('cats', JSON.stringify([...visibleCats]));
  localStorage.setItem('cats_known', JSON.stringify(index.categories.map((x) => x.key)));
  for (const doc of loaded.keys()) setFilters(doc);
}

function renderLayers() {
  const sw = document.getElementById('bg-switch');
  sw.innerHTML = '';
  const lab = document.createElement('span');
  lab.textContent = t('background') + ':';
  sw.append(lab);
  for (const [key, names] of BACKGROUNDS) {
    const b = document.createElement('button');
    b.className = 'filter' + (background === key ? ' on' : '');
    b.textContent = names[lang];
    b.onclick = () => { setBackground(key); renderLayers(); };
    sw.append(b);
  }
  const ul = document.getElementById('layer-list');
  ul.innerHTML = '';
  const byKey = new Map(index.categories.map((c) => [c.key, c]));
  const inGroup = new Set(LAYER_GROUPS.flatMap((g) => g.keys));
  const groupByFirst = new Map(LAYER_GROUPS.map((g) => [g.keys[0], g]));
  const cbByKey = new Map();
  const syncs = [];
  const setCat = (k, on) => {
    if (on) visibleCats.add(k); else visibleCats.delete(k);
    if (cbByKey.has(k)) cbByKey.get(k).checked = on;
  };
  for (const c of index.categories) {
    const g = groupByFirst.get(c.key);
    if (g) {
      const gli = document.createElement('li');
      const glab = document.createElement('label');
      const gcb = document.createElement('input');
      gcb.type = 'checkbox';
      glab.append(gcb, document.createTextNode(g[lang]));
      gli.append(glab);
      ul.append(gli);
      const childCbs = [];
      const syncGroup = () => {
        const n = childCbs.filter((x) => x.checked).length;
        gcb.checked = n === childCbs.length;
        gcb.indeterminate = n > 0 && n < childCbs.length;
      };
      syncs.push(syncGroup);
      for (const k of g.keys) {
        const sc = byKey.get(k);
        if (!sc) continue;
        const li = document.createElement('li');
        li.className = 'sub';
        const clab = document.createElement('label');
        const cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.checked = visibleCats.has(sc.key);
        cbByKey.set(sc.key, cb);
        cb.onchange = () => {
          const wasExistingOn = visibleCats.has('bestand') || visibleCats.has('bestand_baeume');
          setCat(sc.key, cb.checked);
          const isExistingOn = visibleCats.has('bestand') || visibleCats.has('bestand_baeume');
          if (g.id === 'existing' && wasExistingOn !== isExistingOn) setCat('abbruch', isExistingOn);
          for (const fn of syncs) fn();
          saveCats();
        };
        childCbs.push(cb);
        clab.append(cb, document.createTextNode(sc[lang]));
        li.append(clab);
        ul.append(li);
      }
      syncGroup();
      gcb.onchange = () => {
        for (const k of g.keys) setCat(k, gcb.checked);
        if (g.id === 'existing') setCat('abbruch', gcb.checked);
        for (const fn of syncs) fn();
        saveCats();
      };
    }
    if (inGroup.has(c.key)) continue;
    const li = document.createElement('li');
    const clab = document.createElement('label');
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.checked = visibleCats.has(c.key);
    cbByKey.set(c.key, cb);
    cb.onchange = () => {
      setCat(c.key, cb.checked);
      saveCats();
    };
    clab.append(cb, document.createTextNode(c[lang]));
    li.append(clab);
    ul.append(li);
  }
}

function haystack(p) {
  if (!p._hay) {
    p._hay = norm([p.number || '', p.id, ...p.versions.map((v) => v.name), p.leader || '',
      ...(p.leaders || []), ...(p.streets || [])].join(' | '));
  }
  return p._hay;
}

// eye: shows/hides the project's plans; with Shift (or a long press on a touch screen), shows only this
// project's plans (all others hidden, icon visibility_lock). While one project is shown alone, any eye
// click returns to normal.
const LONG_PRESS_MS = 500;
let eyePressed = false;             // touch on an eye: no dragging of its list item (see dragItem)
// after a long press, the click that may end it is no toggle; global, as the list (and its buttons) is
// rebuilt when the long press acts, so that click can land on the new button
let swallowEyeClick = false;
function eyeButton(p) {
  const b = document.createElement('button');
  b.className = 'eye material-symbols-outlined';
  b.textContent = soloPid === p.id ? 'visibility_lock' : isHidden(p.id) ? 'visibility_off' : 'visibility';
  b.title = t(soloPid ? 'unsolo' : 'toggle');
  const act = (solo) => {
    if (soloPid) soloPid = null;
    else if (solo) soloPid = p.id;
    else toggleHidden(p.id);
    applyVisibility();
    updateChips();
    renderProjects();
  };
  let timer = null;
  b.onpointerdown = (e) => {
    swallowEyeClick = false;
    if (e.pointerType === 'mouse') return;
    eyePressed = true;
    timer = setTimeout(() => {
      swallowEyeClick = true;
      if (navigator.vibrate) navigator.vibrate(30);
      act(true);
    }, LONG_PRESS_MS);
  };
  const cancel = () => {
    clearTimeout(timer);
    eyePressed = false;
  };
  b.onpointerup = cancel;
  b.onpointercancel = cancel;
  b.onpointerleave = cancel;
  b.oncontextmenu = (e) => e.preventDefault();  // a long press would open it
  b.onclick = (e) => {
    e.stopPropagation();
    if (swallowEyeClick) {
      swallowEyeClick = false;
      return;
    }
    act(e.shiftKey);
  };
  return b;
}

function toggleHidden(pid) {
  if (hidden.has(pid)) hidden.delete(pid); else hidden.add(pid);
  localStorage.setItem('hidden', JSON.stringify([...hidden]));
}

function projectItem(p, color) {
  const v = curVersion(p);
  const li = document.createElement('li');
  li.dataset.pid = p.id;
  if (!p.bbox) li.classList.add('nomap');
  if (p.id === selectedPid) li.classList.add('sel');
  if (color) {
    li.classList.add('shown');
    li.style.borderLeftColor = color;
  }
  const head = document.createElement('div');
  head.className = 'head';
  if (p.bbox) head.append(eyeButton(p));
  const num = document.createElement('span');
  num.className = 'num';
  num.textContent = p.number || '–';
  head.append(num, document.createTextNode(p.title));
  const act = p.versions.filter(isOpen);
  if (act.length) {
    const until = act.map((x) => x.to).filter(Boolean).sort().pop();
    const b = document.createElement('span');
    b.className = 'badge active';
    b.textContent = until ? `${t('openUntil')} ${fmtDate(until)}` : t('active');
    head.append(b);
  }
  if (!p.bbox) {
    const b = document.createElement('span');
    b.className = 'badge';
    // plans that exist but could not be georeferenced vs. no plan at all
    b.textContent = t(p.versions.some((x) => x.other && x.other.length) ? 'unplaced' : 'noMap');
    head.append(b);
  }
  const m = document.createElement('div');
  m.className = 'meta';
  const parts = [];
  if (p.versions.length > 1) parts.push(`${p.versions.length} ${t('versions')}`);
  if (p.leader) parts.push(p.leader);
  m.textContent = parts.join(' · ');
  // one link per version (official Planauflage page), newest first; in the 'showing' section with a
  // radio button to pick the version drawn on the map
  const links = document.createElement('div');
  links.className = p.versions.length > 1 ? 'links multi' : 'links';
  links.append(document.createTextNode(`${t('official')}: `));
  const radios = color && p.versions.length > 1;
  p.versions.forEach((ver, i) => {
    // versions without an official page (older plans from another archive) stay unlinked
    const a = document.createElement(ver.url ? 'a' : 'span');
    if (ver.url) {
      a.href = ver.url;
      a.target = '_blank';
      a.rel = 'noopener';
    }
    a.textContent = versionLabel(ver);
    a.title = ver.name;
    if (ver === v && p.versions.length > 1) a.classList.add('cur');
    a.onclick = (e) => e.stopPropagation();
    if (!radios) {
      links.append(a);
      return;
    }
    const row = document.createElement('div');
    const r = document.createElement('input');
    r.type = 'radio';
    r.name = 'ver-' + p.id;
    r.checked = ver === v;
    r.disabled = !ver.sheets.length;
    r.title = ver.sheets.length ? t('version') : t('noSheets');
    r.onclick = (e) => e.stopPropagation();
    r.onchange = () => zoomToProject(p, {version: i});
    row.append(r, a);
    links.append(row);
  });
  li.append(head);
  if (parts.length) li.append(m);
  li.append(links);
  if (p.bbox) li.onclick = () => zoomToProject(p);
  return li;
}

// drag & drop in the 'showing' section changes the stacking order of the plans
let dragPid = null;
function dragItem(li, pid) {
  li.draggable = true;
  li.title = t('drag');
  li.addEventListener('dragstart', (e) => {
    if (eyePressed) {  // a long press on the eye (touch) is not a drag
      e.preventDefault();
      return;
    }
    dragPid = pid;
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', pid);
    li.classList.add('dragging');
  });
  li.addEventListener('dragend', () => {
    dragPid = null;
    li.classList.remove('dragging');
  });
  li.addEventListener('dragover', (e) => {
    if (!dragPid || dragPid === pid) return;
    e.preventDefault();
    const r = li.getBoundingClientRect();
    const below = e.clientY > r.top + r.height / 2;
    li.classList.toggle('drop-below', below);
    li.classList.toggle('drop-above', !below);
  });
  li.addEventListener('dragleave', () => li.classList.remove('drop-above', 'drop-below'));
  li.addEventListener('drop', (e) => {
    e.preventDefault();
    li.classList.remove('drop-above', 'drop-below');
    if (!dragPid || dragPid === pid) return;
    const r = li.getBoundingClientRect();
    const below = e.clientY > r.top + r.height / 2;
    order = order.filter((x) => x !== dragPid);
    order.splice(order.indexOf(pid) + (below ? 1 : 0), 0, dragPid);
    showing = order.map((id) => showing.find((p) => p.id === id));
    restack();
    updateChips();
    renderProjects();
  });
  return li;
}

function renderFilters() {
  const box = document.getElementById('filters');
  box.innerHTML = '';
  for (const [k, label] of KINDS) {
    const b = document.createElement('button');
    b.className = 'filter' + (activeKinds.has(k) ? ' on' : '');
    const n = index.projects.filter((p) => (p.kind || 'road') === k && dateOk(p)).length;
    b.textContent = `${label[lang]} (${n})`;
    b.onclick = () => {
      if (activeKinds.has(k)) activeKinds.delete(k); else activeKinds.add(k);
      localStorage.setItem('kinds', JSON.stringify([...activeKinds]));
      applyFilters();
    };
    box.append(b);
  }
}

function applyFilters() {
  renderFilters();
  renderProjects();
  updateFootprints();
  updatePlans();
}

function projectVisible(p) {
  return activeKinds.has(p.kind || 'road') && dateOk(p);
}

// ------------------------------------------------------------------ publication date filter

// Calendar months as integers (year * 12 + month, month 0-based). The window [start, end] is
// inclusive and at least one month; only the current month selected means the last month up to today.
const NOW = new Date();
const CUR_MONTH = NOW.getFullYear() * 12 + NOW.getMonth();
const monthOf = (iso) => +iso.slice(0, 4) * 12 + (+iso.slice(5, 7) - 1);
const monthIso = (m) => `${Math.floor(m / 12)}-${String(m % 12 + 1).padStart(2, '0')}`;
const isoDay = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
let dateMin = CUR_MONTH;            // first and last month of the slider (from the index)
let dateMax = CUR_MONTH;
let dateRange = null;               // [start, end] months; null: everything (no date filter)

function initDates() {
  const months = index.projects.flatMap((p) => p.versions.filter((v) => v.from).map((v) => monthOf(v.from)));
  dateMin = Math.min(CUR_MONTH, ...months);
  dateMax = Math.max(CUR_MONTH, ...months);
  const saved = JSON.parse(localStorage.getItem('dates') || 'null');
  if (saved) setDateRange(Math.max(dateMin, monthOf(saved[0])), Math.min(dateMax, monthOf(saved[1])), false);
}

// [first day, last day] (ISO dates) of the selected window
function dateWindow() {
  const [s, e] = dateRange || [dateMin, dateMax];
  if (s === CUR_MONTH && e === CUR_MONTH) {
    // the month isn't complete: the last month up to today instead (same day a month ago, or the
    // previous month's last day if it is shorter)
    const y = NOW.getFullYear();
    const m = NOW.getMonth() - 1;
    const back = new Date(y, m, Math.min(NOW.getDate(), new Date(y, m + 1, 0).getDate()));
    return [isoDay(back), isoDay(NOW)];
  }
  return [`${monthIso(s)}-01`, isoDay(new Date(Math.floor(e / 12), e % 12 + 1, 0))];
}

function versionInWindow(v) {
  if (!dateRange) return true;
  const [lo, hi] = dateWindow();
  return !!v.from && v.from >= lo && v.from <= hi;
}

function dateOk(p) {
  return !dateRange || p.versions.some(versionInWindow);
}

function setDateRange(s, e, apply = true) {
  dateRange = s === dateMin && e === dateMax ? null : [s, e];
  localStorage.setItem('dates', JSON.stringify(dateRange && dateRange.map(monthIso)));
  if (apply) applyFilters();
}

function dateLabel() {
  const [s, e] = dateRange || [dateMin, dateMax];
  if (s === CUR_MONTH && e === CUR_MONTH) return dateWindow().map(fmtDate).join(' – ');
  const f = new Intl.DateTimeFormat(lang === 'de' ? 'de-CH' : 'en-GB', {month: 'short', year: 'numeric'});
  const name = (m) => f.format(new Date(Math.floor(m / 12), m % 12, 1));
  return s === e ? name(s) : `${name(s)} – ${name(e)}`;
}

// two knobs on a month track: the start knob sits at the start of its month, the end knob at the
// end of its month; pushing one past the other moves both
function renderDateFilter() {
  const box = document.getElementById('date-filter');
  box.innerHTML = '';
  const n = dateMax - dateMin + 1;
  const head = document.createElement('div');
  head.className = 'date-head';
  const label = document.createElement('span');
  label.className = 'date-label';
  head.append(document.createTextNode(`${t('published')}: `), label);
  const track = document.createElement('div');
  track.className = 'date-track';
  const sel = document.createElement('div');
  sel.className = 'date-sel';
  const knobs = [document.createElement('div'), document.createElement('div')];
  // the start knob is drawn left of its month boundary, the end knob right of its own: they never overlap
  knobs.forEach((k, i) => { k.className = 'date-knob ' + (i ? 'end' : 'start'); });
  for (let m = dateMin; m <= dateMax; m++) {
    if (m % 12 || m === dateMin) continue;
    const tick = document.createElement('div');
    tick.className = 'date-tick';
    tick.style.left = `${(m - dateMin) / n * 100}%`;
    tick.textContent = Math.floor(m / 12);
    track.append(tick);
  }
  track.append(sel, ...knobs);
  let [s, e] = (dateRange || [dateMin, dateMax]).map((m) => m - dateMin);
  const show = () => {
    knobs[0].style.left = `${s / n * 100}%`;
    knobs[1].style.left = `${(e + 1) / n * 100}%`;
    sel.style.left = knobs[0].style.left;
    sel.style.width = `${(e + 1 - s) / n * 100}%`;
    label.textContent = dateLabel();
  };
  knobs.forEach((k, i) => {
    let grab = 0;                   // px from the pointer to the knob's month boundary
    k.onpointerdown = (ev) => {
      k.setPointerCapture(ev.pointerId);
      ev.preventDefault();
      const r = track.getBoundingClientRect();
      grab = r.left + (i ? e + 1 : s) / n * r.width - ev.clientX;
    };
    k.onpointermove = (ev) => {
      if (!k.hasPointerCapture(ev.pointerId)) return;
      const r = track.getBoundingClientRect();
      const pos = Math.round((ev.clientX + grab - r.left) / r.width * n);
      let [s2, e2] = [s, e];
      if (i === 0) {
        s2 = Math.max(0, Math.min(n - 1, pos));
        e2 = Math.max(e2, s2);
      } else {
        e2 = Math.max(0, Math.min(n - 1, pos - 1));
        s2 = Math.min(s2, e2);
      }
      if (s2 === s && e2 === e) return;
      [s, e] = [s2, e2];
      setDateRange(s + dateMin, e + dateMin);
      show();
    };
  });
  box.append(head, track);
  show();
}

// 'showing' and the project list scroll separately; both keep their scroll position when rebuilt
function renderProjects() {
  const q = norm(document.getElementById('search').value).trim().split(/\s+/).filter(Boolean);
  const sl = document.getElementById('showing-list');
  const ul = document.getElementById('project-list');
  const tops = [sl.scrollTop, ul.scrollTop];
  sl.innerHTML = '';
  ul.innerHTML = '';
  const lists = document.getElementById('lists');
  const had = hasShowing();
  lists.classList.toggle('has-showing', showing.length > 0);
  // without shown projects the 'showing' heading is hidden: the section comes back open
  if (!showing.length) lists.classList.remove('showing-collapsed');
  // phone at half height: 'showing' appearing opens alone; when it goes, the project list opens if
  // nothing else is
  if (halfSheet() && !had && showing.length) openOnly('showing');
  if (halfSheet() && had && !showing.length && !['layers', 'filters', 'projects'].some((k) => SECTIONS[k][0]())) {
    openOnly('projects');
  }
  for (const p of showing) sl.append(dragItem(projectItem(p, colorOf.get(p.id)), p.id));
  let n = 0;
  for (const p of index.projects) {
    if (!projectVisible(p)) continue;
    if (q.length && !q.every((w) => haystack(p).includes(w))) continue;
    n++;
    ul.append(projectItem(p, null));
  }
  [sl.scrollTop, ul.scrollTop] = tops;
  document.getElementById('count').textContent = `(${n})`;
}

function projectBbox(p, withExtras = true) {
  const v = curVersion(p);
  const bb = v.sheets.length ? [...v.sheets, ...(withExtras ? extraSheets(p) : [])].map((s) => s.bbox) : [p.bbox];
  return [Math.min(...bb.map((b) => b[0])), Math.min(...bb.map((b) => b[1])),
    Math.max(...bb.map((b) => b[2])), Math.max(...bb.map((b) => b[3]))];
}

// sheets of a project's other versions that cover substantially different ground than the selected
// version (e.g. a long project published in sections): less than half of a sheet's bbox lies within
// the selected version's sheets (or those of a newer other version already taken)
function extraSheets(p) {
  if (p.versions.length < 2) return [];
  const cur = curVersion(p);
  const area = (b) => Math.max(0, b[2] - b[0]) * Math.max(0, b[3] - b[1]);
  const covered = cur.sheets.map((s) => s.bbox);
  const out = [];
  for (const v of p.versions) {
    if (v === cur) continue;
    const taken = v.sheets.filter((s) => {
      const b = s.bbox;
      const inter = covered.reduce((n, c) => n + area([Math.max(b[0], c[0]), Math.max(b[1], c[1]),
        Math.min(b[2], c[2]), Math.min(b[3], c[3])]), 0);
      return inter < 0.5 * area(b);
    });
    out.push(...taken);
    covered.push(...taken.map((s) => s.bbox));
  }
  return out;
}

// sheet: a footprint clicked on the map, version: a version index picked in the sidebar. That version
// gets selected and the view fits it (else the whole project, other versions' extra sheets included)
function zoomToProject(p, {sheet = null, version = -1} = {}) {
  // mobile, list covering the map: show the map again (and give it its size back before fitting);
  // the body class, as the parameter 'sheet' shadows the sheet state here
  if (document.body.classList.contains('sheet-full')) setSheet('half');
  selectedPid = p.id;
  const i = sheet ? p.versions.findIndex((v) => v.sheets.some((s) => s.doc === sheet.doc)) : version;
  if (i >= 0 && p.versions[i] !== curVersion(p)) selectVersion(p, i);
  showVvLayer(p);
  document.querySelectorAll('.plist li').forEach((li) => li.classList.toggle('sel', li.dataset.pid === p.id));
  const b = projectBbox(p, i < 0);
  const bounds = [[b[0], b[1]], [b[2], b[3]]];
  const cam = map.cameraForBounds(bounds, {padding: 40, maxZoom: 19});
  // never stop below the plan zoom; if the whole bbox doesn't fit there, centre on the clicked sheet
  // or the bbox's centroid
  if (cam && cam.zoom < MIN_PLAN_ZOOM) {
    const c = sheet ? sheet.bbox : b;
    map.easeTo({center: [(c[0] + c[2]) / 2, (c[1] + c[3]) / 2], zoom: MIN_PLAN_ZOOM});
  } else {
    map.fitBounds(bounds, {padding: 40, maxZoom: 19});
  }
}

// ------------------------------------------------------------------ map: footprints

function footprintData() {
  const feats = [];
  for (const p of index.projects) {
    if (!projectVisible(p)) continue;
    const v = curVersion(p);
    for (const s of [...v.sheets, ...extraSheets(p)]) {
      feats.push({type: 'Feature', properties: {pid: p.id, doc: s.doc},
        geometry: {type: 'Polygon', coordinates: [[...s.footprint, s.footprint[0]]]}});
    }
  }
  return {type: 'FeatureCollection', features: feats};
}

function updateFootprints() {
  const src = map.getSource('footprints');
  if (src) src.setData(footprintData());
}

// ------------------------------------------------------------------ map: plan vectors

function widthExpr() {
  // ground width (m) -> screen pixels; 512 px tiles
  const c = 78271.517 * Math.cos(47.37 * Math.PI / 180);
  const stop = (z) => ['max', 0.6, ['*', ['coalesce', ['get', 'w'], 0], Math.pow(2, z) / c]];
  return ['interpolate', ['exponential', 2], ['zoom'], 10, stop(10), 24, stop(24)];
}

// base: only base-data categories (true), only the others (false), all (undefined)
function catFilter(extra, doc, base) {
  const idx = index.categories.map((c, i) => (visibleCats.has(c.key) &&
    (base === undefined || BASE_CATS.has(c.key) === base) ? i : -1)).filter((i) => i >= 0);
  const info = loaded.get(doc);
  const hide = info ? info.hideDritt : [];
  return ['all', ['in', ['get', 'c'], ['literal', idx]], extra,
    ['!', ['in', ['coalesce', ['get', 'd'], -1], ['literal', hide]]]];
}

function setFilters(doc) {
  const id = 'plan-' + doc;
  if (map.getLayer(id + '-bg')) map.setFilter(id + '-bg', ['==', ['get', 'bg'], visibleCats.has('titel') ? 2 : 1]);
  if (map.getLayer(id + '-img')) {
    map.setPaintProperty(id + '-img', 'raster-opacity', visibleCats.has('raster') ? 1 : 0);
  }
  if (!map.getLayer(id + '-fill')) return;
  map.setFilter(id + '-base', catFilter(['==', ['get', 'k'], 0], doc, true));
  map.setFilter(id + '-fill', catFilter(['==', ['get', 'k'], 0], doc, false));
  map.setFilter(id + '-line', catFilter(['==', ['get', 'k'], 1], doc));
  map.setFilter(id + '-glyph', catFilter(['==', ['get', 'k'], 2], doc));
}

function decodePlan(j) {
  const [ox, oy] = j.o;
  const dec = (r, line) => {
    const out = new Array(r.length / 2);
    let x = ox;
    let y = oy;
    let moved = false;
    for (let n = 0; n < r.length; n += 2) {
      if (n && (r[n] || r[n + 1])) moved = true;
      x += r[n];
      y += r[n + 1];
      out[n / 2] = [x / 1e7, y / 1e7];
    }
    if (line && !moved && out.length >= 2) out[out.length - 1] = [(x + 1) / 1e7, y / 1e7];
    return out;
  };
  const features = j.f.map(([c, k, col, w, a, d, g], i) => {
    const geometry = k === 1 ?
      {type: 'MultiLineString', coordinates: g.map((r) => dec(r, true))} :
      {type: 'MultiPolygon', coordinates: g.map((poly) => poly.map((r) => { const p = dec(r); p.push(p[0]); return p; }))};
    return {type: 'Feature', properties: {c, k, col: j.col[col], w: w / 1000, a: a / 100, d, o: i}, geometry};
  });
  return {type: 'FeatureCollection', features};
}

// the sheet's white backdrops, added to its plan in the worker: the footprint (bg 1), and the
// footprint widened along the sheet's axes to take in the title block/legend features (category ti;
// bg 2, drawn instead while that layer is shown). fp: footprint corners, 0-1 along the sheet's x axis,
// 0-3 along its y axis.
function addBackdrops(fc, fp, ti) {
  const ring = (pts) => ({type: 'Polygon', coordinates: [[...pts, pts[0]]]});
  const [o, a, , b] = fp;
  const k = Math.cos(o[1] * Math.PI / 180);  // lon/lat -> locally square units
  const ex = [(a[0] - o[0]) * k, a[1] - o[1]];
  const ey = [(b[0] - o[0]) * k, b[1] - o[1]];
  const det = ex[0] * ey[1] - ex[1] * ey[0];
  let [u0, u1, v0, v1] = [0, 1, 0, 1];  // extent in footprint units
  const visit = (c) => {
    if (typeof c[0] !== 'number') {
      c.forEach(visit);
      return;
    }
    const x = (c[0] - o[0]) * k;
    const y = c[1] - o[1];
    const u = (x * ey[1] - y * ey[0]) / det;
    const v = (ex[0] * y - ex[1] * x) / det;
    u0 = Math.min(u0, u);
    u1 = Math.max(u1, u);
    v0 = Math.min(v0, v);
    v1 = Math.max(v1, v);
  };
  if (det) for (const f of fc.features) if (f.properties.c === ti) visit(f.geometry.coordinates);
  const at = (u, v) => [o[0] + (u * ex[0] + v * ey[0]) / k, o[1] + u * ex[1] + v * ey[1]];
  fc.features.push({type: 'Feature', properties: {bg: 1}, geometry: ring(fp)},
    {type: 'Feature', properties: {bg: 2}, geometry: ring([at(u0, v0), at(u1, v0), at(u1, v1), at(u0, v1)])});
  return fc;
}

// plan files are fetched and decoded inside MapLibre's worker ('plan://p/<doc>' sources). Decoding on
// the main thread froze the UI, and GeoJSON passed to setData() stays on the main thread and is
// JSON.stringify'd for the worker: with many large sheets the tab ran out of memory.
// The files are fetched as stored (<doc>.json.gz) and unpacked here, so any static file host works;
// a host that sends them with Content-Encoding: gzip has unpacked them already (no gzip magic bytes).
// 'plan://p/<doc>#<json>': the fragment carries the footprint and title-block category for the backdrops.
const planProtocol = maplibregl.importScriptInWorkers(URL.createObjectURL(new Blob([
  `const BASE = ${JSON.stringify(new URL('data/plans/', location.href).href)};\n${decodePlan}\n${addBackdrops}\n` +
  `self.addProtocol('plan', async (params, ac) => {
    const [path, frag] = params.url.split('#');
    const r = await fetch(BASE + path.split('/').pop() + '.json.gz', {signal: ac.signal});
    if (!r.ok) throw new Error('plan ' + params.url + ': HTTP ' + r.status);
    const buf = new Uint8Array(await r.arrayBuffer());
    const j = buf[0] === 0x1f && buf[1] === 0x8b ?
      await new Response(new Blob([buf]).stream().pipeThrough(new DecompressionStream('gzip'))).json() :
      JSON.parse(new TextDecoder().decode(buf));
    const fc = decodePlan(j);
    if (frag) {
      const {fp, ti} = JSON.parse(decodeURIComponent(frag));
      addBackdrops(fc, fp, ti);
    }
    return {data: fc};
  });`], {type: 'text/javascript'})));

const pendingDocs = new Set();      // sheets whose plan is still loading
let tooMany = false;                // sheets in view not drawn (over the budgets)
function showLoading() {
  const status = document.getElementById('status');
  status.textContent = pendingDocs.size ? t('loading') : t('tooMany');
  status.style.display = pendingDocs.size || tooMany ? 'block' : 'none';
}

function addSheet(p, s) {
  const id = 'plan-' + s.doc;
  loaded.set(s.doc, {pid: p.id, lastUsed: Date.now(), hideDritt: s.hideDritt || [], size: sheetSize(s)});
  if (map.getSource(id)) return;
  // maxzoom 19 for 1 cm accuracy: a z19 tile is ~52 m wide here, so its 8192 grid is 0.63 cm and the
  // simplification tolerance (0.05 px = 0.8 grid units) 0.5 cm. Each zoom level geojson-vt tiles keeps
  // a near-full copy of the plan in the worker, so this costs memory when zoomed in beyond z16.
  const ti = index.categories.findIndex((c) => c.key === 'titel');
  const frag = s.raster ? '' : '#' + encodeURIComponent(JSON.stringify({fp: s.footprint, ti}));
  map.addSource(id, {type: 'geojson', data: 'plan://p/' + s.doc + frag, buffer: 64, tolerance: 0.05, maxzoom: 19});
  pendingDocs.add(s.doc);
  showLoading();
  const before = 'footprints-line';
  // white backdrop of this sheet (restack() moves it below all plan contents), from the plan source:
  // the footprint, or with the title block/legend layer shown, the area including it (see setFilters);
  // not for traffic-order maps, whose vectors only make sense on top of the base map
  if (!s.raster) {
    map.addLayer({id: id + '-bg', type: 'fill', source: id, filter: ['==', ['get', 'bg'], 1],
      paint: {'fill-color': '#ffffff', 'fill-opacity': 0.8}}, before);
  }
  if (s.raster) {
    // map image of a Verkehrsvorschriften document, placed by its georeferenced corners
    map.addSource(id + '-img', {type: 'image', url: s.raster.url, coordinates: s.raster.corners});
    map.addLayer({id: id + '-img', type: 'raster', source: id + '-img',
      paint: {'raster-opacity': visibleCats.has('raster') ? 1 : 0, 'raster-fade-duration': 0}}, before);
  }
  // area fills of the base data separately (see restack)
  const fillPaint = {'fill-color': ['get', 'col'], 'fill-opacity': ['coalesce', ['get', 'a'], 1], 'fill-antialias': false};
  map.addLayer({id: id + '-base', type: 'fill', source: id, layout: {'fill-sort-key': ['get', 'o']}, paint: fillPaint}, before);
  map.addLayer({id: id + '-fill', type: 'fill', source: id, layout: {'fill-sort-key': ['get', 'o']}, paint: fillPaint}, before);
  map.addLayer({id: id + '-line', type: 'line', source: id,
    layout: {'line-sort-key': ['get', 'o'], 'line-cap': 'round', 'line-join': 'round'},
    paint: {'line-color': ['get', 'col'], 'line-opacity': ['coalesce', ['get', 'a'], 1], 'line-width': widthExpr()}}, before);
  map.addLayer({id: id + '-glyph', type: 'fill', source: id,
    layout: {'fill-sort-key': ['get', 'o']},
    paint: {'fill-color': ['get', 'col'], 'fill-opacity': ['coalesce', ['get', 'a'], 1]}}, before);
  setFilters(s.doc);
}

function removeSheet(doc) {
  const id = 'plan-' + doc;
  for (const suf of SUFFIXES) if (map.getLayer(id + suf)) map.removeLayer(id + suf);
  if (map.getSource(id)) map.removeSource(id);
  if (map.getSource(id + '-img')) map.removeSource(id + '-img');
  loaded.delete(doc);
  if (pendingDocs.delete(doc)) showLoading();
}

function intersects(b, v) {
  return b[0] <= v.getEast() && b[2] >= v.getWest() && b[1] <= v.getNorth() && b[3] >= v.getSouth();
}

// the map's view; while the map is hidden (phone, list at full height) the last one it had: its
// zero-size view would select just the sheets at its centre
let lastBounds = null;
function viewBounds() {
  const el = map.getContainer();
  if ((el.clientWidth && el.clientHeight) || !lastBounds) lastBounds = map.getBounds();
  return lastBounds;
}

function visibleSheets() {
  const v = viewBounds();
  const out = [];
  for (const p of index.projects) {
    if (!projectVisible(p)) continue;
    const ver = curVersion(p);
    for (const s of ver.sheets) if (intersects(s.bbox, v)) out.push([p, s]);
  }
  return out;
}

// sheets of other versions shown alongside the selected one (see extraSheets) in view
function visibleExtras() {
  const v = viewBounds();
  const out = [];
  for (const p of index.projects) {
    if (!projectVisible(p)) continue;
    for (const s of extraSheets(p)) if (intersects(s.bbox, v)) out.push([p, s]);
  }
  return out;
}

function updatePlans() {
  const vis = visibleSheets();
  want = new Set();
  const zoomOk = map.getZoom() >= MIN_PLAN_ZOOM;
  const shown = zoomOk ? vis : [];
  for (const [p, s] of shown) {
    want.add(s.doc);
    addSheet(p, s);
  }
  tooMany = vis.length > shown.length;
  // drop sheets of deselected versions immediately, others when the cache is full
  const current = new Set(index.projects.flatMap((p) => curVersion(p).sheets.map((s) => s.doc)));
  for (const doc of [...loaded.keys()]) if (!current.has(doc)) removeSheet(doc);
  for (const doc of want) loaded.get(doc).lastUsed = Date.now();
  const extra = [...loaded.entries()].filter(([d]) => !want.has(d)).sort((a, b) => a[1].lastUsed - b[1].lastUsed);
  let bytes = [...loaded.values()].reduce((n, info) => n + info.size, 0);
  while ((loaded.size > CACHE_SHEETS || bytes > CACHE_BYTES) && extra.length) {
    const [doc, info] = extra.shift();
    bytes -= info.size;
    removeSheet(doc);
  }
  showLoading();
  updateShowing(shown, zoomOk ? visibleExtras() : []);
  applyVisibility();
}

function applyVisibility() {
  for (const [d, info] of loaded) {
    const vis = want.has(d) && !isHidden(info.pid) && !hiddenSheets.has(d) ? 'visible' : 'none';
    for (const suf of SUFFIXES) {
      if (map.getLayer('plan-' + d + suf)) map.setLayoutProperty('plan-' + d + suf, 'visibility', vis);
    }
  }
  if (map.getLayer('showing-line')) {
    const projOff = soloPid ? ['!=', ['get', 'pid'], soloPid] : ['in', ['get', 'pid'], ['literal', [...hidden]]];
    const off = ['any', projOff, ['in', ['get', 'doc'], ['literal', [...hiddenSheets]]]];
    map.setPaintProperty('showing-line', 'line-opacity', ['case', off, 0.35, 0.9]);
    map.setPaintProperty('showing-extra', 'fill-opacity', ['case', projOff, 0.1, 0.25]);
  }
  for (const [doc, m] of labels) {
    // via the marker: it resets its element's opacity to its own setting on every map update
    m.setOpacity(isHidden(loaded.get(doc)?.pid) || hiddenSheets.has(doc) ? '0.5' : '1');
    m.getElement().querySelector('.sheet-eye').textContent = hiddenSheets.has(doc) ? 'visibility_off' : 'visibility';
  }
}

// stacking: the first project in 'showing' is drawn on top, but by kind of content across all sheets
// (SUFFIXES order): white backdrops, raster maps, base-data fills, project fills, lines, glyphs. The
// opaque base data of a plan (filled streets, buildings) thus never covers the content of another;
// within a sheet, fills stay below lines as before.
function restack() {
  for (const suf of SUFFIXES) {
    for (const p of [...showing].reverse()) {
      for (const s of curVersion(p).sheets) {
        const id = 'plan-' + s.doc + suf;
        if (map.getLayer(id)) map.moveLayer(id, 'footprints-line');
      }
    }
  }
}

// projects whose plan details are rendered: colours, outline, white backdrop, sidebar section.
// extra: sheets of their other versions in view (see extraSheets), boxes in the project's colour;
// a project with only such sheets in view is listed too, so another version can be picked
function updateShowing(vis, extra = []) {
  const projs = [];
  for (const [p] of [...vis, ...extra]) if (!projs.includes(p)) projs.push(p);
  for (const pid of [...colorOf.keys()]) if (!projs.some((p) => p.id === pid)) colorOf.delete(pid);
  for (const p of projs) {
    if (!colorOf.has(p.id)) {
      const used = new Set(colorOf.values());
      colorOf.set(p.id, PALETTE.find((c) => !used.has(c)) || PALETTE[colorOf.size % PALETTE.length]);
    }
  }
  const feat = (p, s, ex) => ({type: 'Feature', properties: {col: colorOf.get(p.id), pid: p.id, doc: s.doc, extra: ex},
    geometry: {type: 'Polygon', coordinates: [[...s.footprint, s.footprint[0]]]}});
  const feats = [...vis.map(([p, s]) => feat(p, s, 0)), ...extra.map(([p, s]) => feat(p, s, 1))];
  const src = map.getSource('showing');
  if (src) src.setData({type: 'FeatureCollection', features: feats});
  // these get no generic footprint shading (coloured outline, plus fill for the extra ones)
  map.setFilter('footprints-fill', ['!', ['in', ['get', 'doc'], ['literal', feats.map((f) => f.properties.doc)]]]);
  // keep the user's order; projects that newly came into view go on top
  const ids = new Set(projs.map((p) => p.id));
  order = order.filter((id) => ids.has(id));
  const fresh = projs.filter((p) => !order.includes(p.id)).map((p) => p.id);
  order = [...fresh, ...order];
  showing = order.map((id) => projs.find((p) => p.id === id));
  const key = order.map((id) => id + colorOf.get(id)).join();
  restack();
  updateLabels(vis);
  updateChips();
  if (key !== updateShowing.key) {
    updateShowing.key = key;
    renderProjects();
  }
}

// plan number tab on each drawn sheet: centred on the sheet's top border (footprint corners 0-1 are
// the page's top edge), turned with it, 5x the border's height; links to the sheet's PDF
const labels = new Map();           // doc -> maplibregl.Marker
function updateLabels(vis) {
  const docs = new Set(vis.map(([, s]) => s.doc));
  for (const [doc, m] of labels) {
    if (!docs.has(doc)) {
      m.remove();
      labels.delete(doc);
    }
  }
  for (const [p, s] of vis) {
    let m = labels.get(s.doc);
    if (!m) {
      // the tab: an eye to show/hide just this sheet (e.g. one of several levels drawn on the same spot),
      // then the plan number, linking to the sheet's PDF
      const el = document.createElement('div');
      el.className = 'sheet-label';
      const eye = document.createElement('button');
      eye.className = 'sheet-eye material-symbols-outlined';
      eye.title = t('toggleSheet');
      eye.onclick = (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (hiddenSheets.has(s.doc)) hiddenSheets.delete(s.doc); else hiddenSheets.add(s.doc);
        localStorage.setItem('hiddenSheets', JSON.stringify([...hiddenSheets]));
        applyVisibility();
      };
      const txt = document.createElement(s.url ? 'a' : 'span');
      if (s.url) {
        txt.href = s.url;
        txt.target = '_blank';
        txt.rel = 'noopener';
      }
      txt.textContent = s.planNr || s.name.replace(/\.pdf$/i, '');
      txt.title = s.name;
      el.append(eye, txt);
      el.style.height = el.style.lineHeight = `${5 * BORDER_W}px`;
      el.style.fontSize = `${4 * BORDER_W}px`;
      const [a, b] = s.footprint;
      const lat = (a[1] + b[1]) / 2;
      // screen angle of the top edge (y down; local equirectangular approximation of Web Mercator)
      const rot = Math.atan2(-(b[1] - a[1]), (b[0] - a[0]) * Math.cos(lat * Math.PI / 180)) * 180 / Math.PI;
      m = new maplibregl.Marker({element: el, rotation: rot, rotationAlignment: 'map'})
          .setLngLat([(a[0] + b[0]) / 2, lat]).addTo(map);
      labels.set(s.doc, m);
    }
    m.getElement().style.background = colorOf.get(p.id);
  }
}

// ------------------------------------------------------------------ version chips

let openMenu = null;

function updateChips() {
  const box = document.getElementById('chips');
  box.innerHTML = '';
  openMenu = null;
  if (!index) return;
  for (const p of showing) {
    const cur = selVersion[p.id] ?? defaultVersion(p);
    const multi = p.versions.length > 1;
    const chip = document.createElement('div');
    chip.className = 'chip';
    chip.style.borderColor = colorOf.get(p.id);
    const num = document.createElement('span');
    num.className = 'num';
    num.textContent = p.number || p.title;
    const eye = eyeButton(p);
    if (isHidden(p.id)) chip.classList.add('off');
    chip.append(eye, num, document.createTextNode(`${versionLabel(p.versions[cur])}${multi ? ' ▾' : ''}`));
    chip.title = p.title;
    chip.onclick = (e) => {
      e.stopPropagation();
      if (!multi) {
        zoomToProject(p);
        return;
      }
      if (openMenu && openMenu.parentNode === chip) { closeMenu(); return; }
      closeMenu();
      chip.classList.add('open');
      const ul = document.createElement('ul');
      ul.className = 'menu';
      p.versions.forEach((ver, i) => {
        const li = document.createElement('li');
        li.textContent = `${versionLabel(ver)}${isOpen(ver) ? ' (' + t('active') + ')' : ''}` +
            (ver.sheets.length ? '' : ` – ${t('noSheets')}`);
        li.title = ver.name;
        if (i === cur) li.classList.add('cur');
        if (!ver.sheets.length) li.classList.add('dis');
        li.onclick = (ev) => {
          ev.stopPropagation();
          if (!ver.sheets.length) return;
          closeMenu();
          selectVersion(p, i);
        };
        ul.append(li);
      });
      chip.append(ul);
      openMenu = ul;
    };
    box.append(chip);
  }
}
function selectVersion(p, i) {
  selVersion[p.id] = i;
  showVvLayer(p);
  updateFootprints();
  updatePlans();
  renderProjects();
}
// a traffic-order project (its selected version has traffic-order maps) was picked: switch on the
// 'Foreground (traffic orders)' layer if it is off
function showVvLayer(p) {
  if (visibleCats.has('vv') || !curVersion(p).sheets.some((s) => s.raster)) return;
  visibleCats.add('vv');
  saveCats();
  renderLayers();
}
function closeMenu() {
  if (!openMenu) return;
  if (openMenu.parentNode) openMenu.parentNode.classList.remove('open');
  openMenu.remove();
  openMenu = null;
}
document.addEventListener('click', closeMenu);

// ------------------------------------------------------------------ measuring

// Measurements are polylines that stay (also across reloads) until deleted. The first two points are
// free; each further point lies on the line through the previous two unless Shift is held. A
// measurement ends with Enter, Esc, a right-click or a click on its last point.
const MEASURE_COLOR = '#007aff';
const measures = JSON.parse(localStorage.getItem('measures') || '[]');  // [{id, pts: [[lng, lat], ...]}]
let measuring = false;              // tool active
let drawing = null;                 // measurement being drawn
let previewSeg = null;              // [last point, cursor point] while drawing
let previewPerp = null;             // line through the cursor point, perpendicular to the measurement axis
const PERP_LEN = 60;                // px on each side of the point
let measureSel = null;              // id of the selected measurement
let lastMouse = null;               // last map mousemove event (to redraw the preview when Shift changes)
let measureBtn = null;
let measureMarkers = [];            // segment labels and the delete button
let previewLabel = null;

// metres between two lng/lat points, with the WGS84 ellipsoid's local radii (mm-accurate at plan scale)
function metres(a, b) {
  const R = 6378137;
  const E2 = 0.00669437999014;
  const phi = (a[1] + b[1]) / 2 * Math.PI / 180;
  const w = 1 - E2 * Math.sin(phi) ** 2;
  const dx = (b[0] - a[0]) * Math.PI / 180 * R / Math.sqrt(w) * Math.cos(phi);
  const dy = (b[1] - a[1]) * Math.PI / 180 * R * (1 - E2) / w ** 1.5;
  return Math.hypot(dx, dy);
}

// the point for a click/move: on the line through the previous two points (projected on screen),
// unless fewer than two points are set or Shift is held
function measurePoint(e, shift = e.originalEvent.shiftKey) {
  const pts = drawing ? drawing.pts : [];
  if (pts.length < 2 || shift) return e.lngLat.toArray();
  const a = map.project(pts[pts.length - 2]);
  const b = map.project(pts[pts.length - 1]);
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const l2 = dx * dx + dy * dy;
  if (!l2) return e.lngLat.toArray();
  const k = ((e.point.x - a.x) * dx + (e.point.y - a.y) * dy) / l2;
  return map.unproject([a.x + k * dx, a.y + k * dy]).toArray();
}

function measureData() {
  const feats = [];
  for (const m of drawing ? [...measures, drawing] : measures) {
    const props = {id: m.id, sel: m.id === measureSel ? 1 : 0};
    if (m.pts.length > 1) feats.push({type: 'Feature', properties: props, geometry: {type: 'LineString', coordinates: m.pts}});
    for (const p of m.pts) feats.push({type: 'Feature', properties: props, geometry: {type: 'Point', coordinates: p}});
  }
  if (previewSeg) feats.push({type: 'Feature', properties: {preview: 1}, geometry: {type: 'LineString', coordinates: previewSeg}});
  if (previewPerp) feats.push({type: 'Feature', properties: {perp: 1}, geometry: {type: 'LineString', coordinates: previewPerp}});
  return {type: 'FeatureCollection', features: feats};
}

// length label along a segment, above it, kept upright
function segmentLabel(a, b, id) {
  const el = document.createElement('div');
  const tag = document.createElement('div');
  tag.className = 'measure-label' + (id && id === measureSel ? ' sel' : '');
  tag.textContent = `${metres(a, b).toFixed(2)} m`;
  el.append(tag);
  if (id) {
    tag.onclick = (e) => {
      if (drawing) return;  // the map click adds a point
      e.stopPropagation();
      selectMeasure(id);
    };
  }
  const lat = (a[1] + b[1]) / 2;
  let rot = Math.atan2(-(b[1] - a[1]), (b[0] - a[0]) * Math.cos(lat * Math.PI / 180)) * 180 / Math.PI;
  if (rot > 90) rot -= 180;
  if (rot <= -90) rot += 180;
  return new maplibregl.Marker({element: el, rotation: rot, rotationAlignment: 'map'})
      .setLngLat([(a[0] + b[0]) / 2, lat]).addTo(map);
}

function renderMeasures() {
  const src = map.getSource('measure');
  if (src) src.setData(measureData());
  for (const m of measureMarkers) m.remove();
  measureMarkers = [];
  for (const m of drawing ? [...measures, drawing] : measures) {
    for (let i = 1; i < m.pts.length; i++) measureMarkers.push(segmentLabel(m.pts[i - 1], m.pts[i], m.id));
  }
  const sel = measures.find((m) => m.id === measureSel);
  if (sel) {
    const b = document.createElement('button');
    b.className = 'measure-del';
    b.title = t('deleteMeasure');
    b.innerHTML = '<span class="material-symbols-outlined">delete</span>';
    b.onclick = (e) => {
      e.stopPropagation();
      deleteMeasure();
    };
    measureMarkers.push(new maplibregl.Marker({element: b, anchor: 'left', offset: [10, 0]})
        .setLngLat(sel.pts[sel.pts.length - 1]).addTo(map));
  }
}

function drawPreview(e, shift) {
  if (previewLabel) previewLabel.remove();
  previewLabel = null;
  previewSeg = null;
  previewPerp = null;
  if (drawing && e) {
    previewSeg = [drawing.pts[drawing.pts.length - 1], measurePoint(e, shift)];
    previewLabel = segmentLabel(previewSeg[0], previewSeg[1], null);
    // thin line through the new point, perpendicular to the measurement axis (for lining up with
    // edges and markings on the plan)
    const a = map.project(previewSeg[0]);
    const b = map.project(previewSeg[1]);
    const l = Math.hypot(b.x - a.x, b.y - a.y);
    if (l > 0) {
      const nx = -(b.y - a.y) / l * PERP_LEN;
      const ny = (b.x - a.x) / l * PERP_LEN;
      previewPerp = [map.unproject([b.x - nx, b.y - ny]).toArray(), map.unproject([b.x + nx, b.y + ny]).toArray()];
    }
  }
  const src = map.getSource('measure');
  if (src) src.setData(measureData());
}

function saveMeasures() {
  localStorage.setItem('measures', JSON.stringify(measures));
}

function finishMeasure() {
  if (drawing && drawing.pts.length > 1) {
    measures.push(drawing);
    saveMeasures();
  }
  drawing = null;
  drawPreview(null);
  renderMeasures();
}

function selectMeasure(id) {
  if (measureSel === id) return;
  measureSel = id;
  renderMeasures();
}

function deleteMeasure() {
  const i = measures.findIndex((m) => m.id === measureSel);
  if (i >= 0) measures.splice(i, 1);
  measureSel = null;
  saveMeasures();
  renderMeasures();
}

function setMeasuring(on) {
  if (!on && drawing) finishMeasure();
  measuring = on;
  document.body.classList.toggle('measuring', on);
  if (measureBtn) measureBtn.classList.toggle('on', on);
  // double clicks finish a measurement, and Shift+drag must not box-zoom while measuring
  map.doubleClickZoom[on ? 'disable' : 'enable']();
  map.boxZoom[on ? 'disable' : 'enable']();
}

// a measurement (line, point) under the given screen point
function measureAt(point) {
  if (!map.getLayer('measure-hit')) return null;
  const f = map.queryRenderedFeatures(point, {layers: ['measure-hit', 'measure-point']}).find((x) => x.properties.id);
  return f ? f.properties.id : null;
}

class MeasureControl {
  onAdd() {
    const div = document.createElement('div');
    div.className = 'maplibregl-ctrl maplibregl-ctrl-group';
    measureBtn = document.createElement('button');
    measureBtn.className = 'measure-btn';
    measureBtn.title = t('measure');
    measureBtn.innerHTML = '<span class="material-symbols-outlined">straighten</span>';
    measureBtn.onclick = () => setMeasuring(!measuring);
    div.append(measureBtn);
    return div;
  }
  onRemove() {}
}
map.addControl(new MeasureControl(), 'top-right');

function initMeasure() {
  map.addSource('measure', {type: 'geojson', data: measureData()});
  const line = ['all', ['==', ['geometry-type'], 'LineString'], ['!', ['has', 'preview']], ['!', ['has', 'perp']]];
  // invisible wide line: easier to click
  map.addLayer({id: 'measure-hit', type: 'line', source: 'measure', filter: line,
    paint: {'line-color': MEASURE_COLOR, 'line-width': 14, 'line-opacity': 0}});
  map.addLayer({id: 'measure-line', type: 'line', source: 'measure', filter: line,
    paint: {'line-color': MEASURE_COLOR, 'line-width': ['case', ['==', ['get', 'sel'], 1], 4, 2]}});
  map.addLayer({id: 'measure-preview', type: 'line', source: 'measure', filter: ['has', 'preview'],
    paint: {'line-color': MEASURE_COLOR, 'line-width': 2, 'line-dasharray': [2, 2]}});
  // thin, with a faint white casing to stay visible on busy plans
  map.addLayer({id: 'measure-perp-casing', type: 'line', source: 'measure', filter: ['has', 'perp'],
    paint: {'line-color': '#fff', 'line-width': 3, 'line-opacity': 0.7}});
  map.addLayer({id: 'measure-perp', type: 'line', source: 'measure', filter: ['has', 'perp'],
    paint: {'line-color': MEASURE_COLOR, 'line-width': 1}});
  map.addLayer({id: 'measure-point', type: 'circle', source: 'measure', filter: ['==', ['geometry-type'], 'Point'],
    paint: {'circle-radius': ['case', ['==', ['get', 'sel'], 1], 4.5, 3.5], 'circle-color': MEASURE_COLOR,
      'circle-stroke-color': '#fff', 'circle-stroke-width': 1.5}});
  map.on('click', (e) => {
    if (drawing) {
      const last = map.project(drawing.pts[drawing.pts.length - 1]);
      // a click on the last point ends the measurement (so does a double click)
      if (Math.hypot(e.point.x - last.x, e.point.y - last.y) < 5) {
        finishMeasure();
        return;
      }
      drawing.pts.push(measurePoint(e));
      renderMeasures();
      drawPreview(e);
      return;
    }
    const id = measureAt(e.point);
    selectMeasure(id);
    if (!id && measuring) {
      drawing = {id: Date.now().toString(36), pts: [e.lngLat.toArray()]};
      renderMeasures();
      drawPreview(e);
    }
  });
  map.on('mousemove', (e) => {
    lastMouse = e;
    if (drawing) drawPreview(e);
  });
  map.on('contextmenu', (e) => {
    if (!drawing) return;
    e.originalEvent.preventDefault();
    finishMeasure();
  });
  document.addEventListener('keydown', (e) => {
    if (e.target.closest?.('input, textarea')) return;
    if (e.key === 'Shift' && drawing && lastMouse) drawPreview(lastMouse, true);
    else if ((e.key === 'Enter' || e.key === 'Escape') && drawing) finishMeasure();
    else if (e.key === 'Escape' && measureSel) selectMeasure(null);
    else if ((e.key === 'Delete' || e.key === 'Backspace') && measureSel) {
      e.preventDefault();
      deleteMeasure();
    }
  });
  document.addEventListener('keyup', (e) => {
    if (e.key === 'Shift' && drawing && lastMouse) drawPreview(lastMouse, false);
  });
  renderMeasures();
}

// ------------------------------------------------------------------ init

document.querySelectorAll('#lang button').forEach((b) => {
  b.onclick = () => setLang(b.dataset.lang);
});
document.getElementById('search').addEventListener('input', renderProjects);
// the 'showing' and project list headings collapse/expand their section (both open by default)
for (const [id, cls, name] of [['showing-head', 'showing-collapsed', 'showing'], ['list-head', 'projects-collapsed', 'projects']]) {
  document.getElementById(id).onclick = () => {
    document.getElementById('lists').classList.toggle(cls);
    sectionOpened(name);
  };
}

function setBackground(key) {
  background = key;
  localStorage.setItem('bg', key);
  const av = key === 'av';
  map.setLayoutProperty('av-bg', 'visibility', av ? 'visible' : 'none');
  // the survey replaces the swisstopo map (except its background colour) rather than overlaying it
  for (const [id, vis] of baseLayers) map.setLayoutProperty(id, 'visibility', av ? 'none' : vis);
}

Promise.all([
  fetch('data/index.json').then((r) => r.json()),
  new Promise((res) => map.on('load', res)),
  planProtocol,
]).then(([idx]) => {
  index = idx;
  initDates();
  // plan sources ('plan-<doc>') finished loading, or failed
  const planDone = (e) => {
    if (e.sourceId && e.sourceId.startsWith('plan-') && pendingDocs.delete(e.sourceId.slice(5))) showLoading();
  };
  map.on('sourcedata', (e) => { if (e.sourceDataType === 'content') planDone(e); });
  map.on('error', (e) => {
    console.error(e.error || e);  // a listener replaces MapLibre's default logging
    planDone(e);
  });
  const saved = JSON.parse(localStorage.getItem('cats') || 'null');
  const known = new Set(JSON.parse(localStorage.getItem('cats_known') || '[]'));
  visibleCats = new Set(saved ? [
    ...saved,
    ...index.categories.filter((c) => c.visible && !known.has(c.key)).map((c) => c.key),
  ] : index.categories.filter((c) => c.visible).map((c) => c.key));
  baseLayers = map.getStyle().layers.filter((l) => l.type !== 'background')
      .map((l) => [l.id, (l.layout || {}).visibility || 'visible']);
  map.addSource('av', {type: 'raster', tiles: ['avcache://' + AV_TILES], tileSize: 512, bounds: [8.44, 47.31, 8.63, 47.44],
    attribution: '<a href="https://data.stadt-zuerich.ch/dataset/geo_amtliche_vermessung_stadt_zuerich">© Stadt Zürich, Amtliche Vermessung</a>'});
  map.addLayer({id: 'av-bg', type: 'raster', source: 'av', layout: {visibility: 'none'},
    paint: {'raster-fade-duration': 0}});
  setBackground(background);
  // municipal boundary of the city (cadastral survey WFS), below plans and footprints;
  // 'city-' prefix: the swisstopo style has a layer called 'boundary'
  map.addSource('city-boundary', {type: 'geojson', data: AV_BOUNDARY,
    attribution: '<a href="https://data.stadt-zuerich.ch/dataset/geo_amtliche_vermessung_stadt_zuerich">© Stadt Zürich, Amtliche Vermessung</a>'});
  map.addLayer({id: 'city-boundary', type: 'line', source: 'city-boundary',
    paint: {'line-color': '#444', 'line-width': 2, 'line-opacity': 0.7, 'line-dasharray': [6, 2, 1, 2]}});
  map.addSource('showing', {type: 'geojson', data: {type: 'FeatureCollection', features: []}});
  map.addSource('footprints', {type: 'geojson', data: footprintData()});
  map.addLayer({id: 'footprints-fill', type: 'fill', source: 'footprints',
    paint: {'fill-color': '#0f05a0', 'fill-opacity': 0.25}});
  // undrawn sheets of a shown project's other versions, in the project's colour
  map.addLayer({id: 'showing-extra', type: 'fill', source: 'showing', filter: ['==', ['get', 'extra'], 1],
    paint: {'fill-color': ['get', 'col'], 'fill-opacity': 0.25}});
  map.addLayer({id: 'footprints-line', type: 'line', source: 'footprints',
    paint: {'line-color': '#0f05a0', 'line-width': 1.5, 'line-opacity': 0.9}});
  map.addLayer({id: 'showing-line', type: 'line', source: 'showing',
    paint: {'line-color': ['get', 'col'], 'line-width': BORDER_W, 'line-opacity': 0.9}});
  initMeasure();  // after the other layers: plans are inserted below 'footprints-line', measurements stay on top
  map.on('click', 'footprints-fill', (e) => {
    if (measuring || measureAt(e.point)) return;
    const {pid, doc} = e.features[0].properties;
    const p = index.projects.find((x) => x.id === pid);
    if (!p) return;
    zoomToProject(p, {sheet: p.versions.flatMap((v) => v.sheets).find((s) => s.doc === doc)});
    const li = document.querySelector(`#project-list li[data-pid="${CSS.escape(pid)}"]`);
    if (li) li.scrollIntoView({block: 'nearest'});
  });
  map.on('mouseenter', 'footprints-fill', () => { map.getCanvas().style.cursor = 'pointer'; });
  map.on('mouseleave', 'footprints-fill', () => { map.getCanvas().style.cursor = ''; });
  // a box of another version: switch the project to that version
  map.on('click', 'showing-extra', (e) => {
    if (measuring || measureAt(e.point)) return;
    const {pid, doc} = e.features[0].properties;
    const p = index.projects.find((x) => x.id === pid);
    const i = p ? p.versions.findIndex((v) => v.sheets.some((s) => s.doc === doc)) : -1;
    if (i >= 0) selectVersion(p, i);
  });
  map.on('mouseenter', 'showing-extra', () => { map.getCanvas().style.cursor = 'pointer'; });
  map.on('mouseleave', 'showing-extra', () => { map.getCanvas().style.cursor = ''; });
  map.on('moveend', updatePlans);
  applyLang();
  updatePlans();
  if (!localStorage.getItem('welcomed')) showWelcome();
  if (!location.hash) {
    const bb = index.projects.filter((p) => p.bbox).map((p) => p.bbox);
    if (bb.length) {
      map.fitBounds([[Math.min(...bb.map((b) => b[0])), Math.min(...bb.map((b) => b[1]))],
        [Math.max(...bb.map((b) => b[2])), Math.max(...bb.map((b) => b[3]))]], {padding: 20, duration: 0});
    }
  }
  // phone: start with only the project list open, also when the first view already shows projects
  // (the first lists render reopens 'showing', see renderProjects)
  if (MOBILE.matches) openOnly('projects');
});
