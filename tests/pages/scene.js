// The page's own log for the scene runner (tests/scenes.py), which reads window.__log and window.__state()
// over DevTools and hands them to tests/scene_judges.py. Times are wall-clock seconds, as in the computer's log.
window.__log = [];
const now = () => (performance.timeOrigin + performance.now()) / 1000;
function log(kind, data = {}) {
  __log.push({t: now(), kind, ...data});
}
