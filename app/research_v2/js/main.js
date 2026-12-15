import { $, api, error, options, directionName, number } from './api.js';
import { stripMap } from './strip_map.js';
import { showPrediction } from './uncertainty_dotplot.js';
import { screening } from './evidential_voi_card.js';
import { ranking, portfolio } from './smaa_pareto_view.js';
import { ledgerDrawer } from './ledger_drawer.js';

async function start() {
  const meta = await api('network_meta');
  const routes = new Map(meta.routes.map(r => [r.route_id, r]));
  const methods = new Map(meta.treatment_catalog.map(t => [t.treatment_id, t]));
  $('plan-year').textContent = meta.target_years.join(' / ') + ' ';
  $('source-note').textContent = '本地只读 · ' + meta.as_of_years.join(' / ') + ' 年起报 · '
    + routes.size + ' 条路线 · ' + number(meta.unit_count) + ' 个运营单元 · ' + number(meta.candidate_count) + ' 个候选';
  const evidence = ledgerDrawer(meta, methods);
  const showScreening = screening(meta, methods);
  const draw = stripMap(meta, methods, async u => {
    const busy = loading => {
      for (const id of ['prediction', 'screening']) $(id).setAttribute('aria-busy', String(loading));
      for (const id of ['open-evidence', 'export-forecast', 'export-screening']) $(id).disabled = loading;
    };
    busy(true);
    try {
      const unit = await api('unit/' + encodeURIComponent(u.segment_id), {}, null, 'unit');
      showPrediction(unit); showScreening(unit);
      busy(false);
      $('open-evidence').onclick = () => evidence(unit);
    } catch (e) { error(e); }
  });
  const route = $('route'), direction = $('direction'), lane = $('lane');
  options('route', [...routes.keys()], meta.default_lane.route_id, key => routes.get(key).label);
  function lanes(preferred) {
    const available = routes.get(route.value).lanes.filter(o => o.direction === direction.value);
    options('lane', available.map(o => o.lane), preferred);
  }
  function directions(preferred) {
    options('direction', routes.get(route.value).directions, preferred?.direction, directionName);
    lanes(preferred?.lane);
  }
  directions(meta.default_lane);
  let currentPlan;
  const planning = portfolio(meta, methods, refreshPlan);
  async function updatePlan(plan) {
    currentPlan = plan;
    try {
      const result = await api('pareto_frontier', plan);
      planning.show(result);
    } catch (e) { error(e); }
  }
  async function updateStrip(segment) {
    const q = { route_id: route.value, direction: direction.value, lane: lane.value, ...currentPlan };
    try { draw(await api('strip_map', q), segment); } catch (e) { error(e); }
  }
  async function refreshPlan(plan) {
    await Promise.all([updatePlan(plan), updateStrip()]);
  }
  route.onchange = () => { directions(); updateStrip(); };
  direction.onchange = () => { lanes(); updateStrip(); };
  lane.onchange = () => updateStrip();
  const refreshRanks = ranking(meta, async row => {
    route.value = row.route_id; directions(row);
    await updateStrip(row.segment_id);
    $('corridor').scrollIntoView();
    $('strip').focus({ preventScroll: true });
  });
  $('notice').textContent = '';
  await Promise.all([refreshPlan(planning.initial), refreshRanks()]);
}

const links = [...document.querySelectorAll('nav a')];
function mark(link) {
  links.forEach(a => a === link ? a.setAttribute('aria-current', 'location') : a.removeAttribute('aria-current'));
}
links.forEach(a => { a.onclick = () => mark(a); });
window.addEventListener('scroll', () => {
  const inView = links.filter(a => document.querySelector(a.hash).getBoundingClientRect().top < 135);
  const pair = inView.at(-1)?.hash === '#screening' && inView.at(-2)?.hash === '#prediction'
    && $('screening').offsetTop === $('prediction').offsetTop;
  if (window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 2) mark(links.at(-1));
  else if (pair) mark(location.hash === '#screening' ? inView.at(-1) : inView.at(-2));
  else mark(inView.at(-1) || links[0]);
}, { passive: true });
start().catch(error);
