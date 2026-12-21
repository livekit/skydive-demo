// T7/T7s: a target appears at a random place on its own schedule, whether or not the last one
// was clicked: sometimes after a short spinner (as pages do while loading), it stays up to
// LIFE ms, then the next round starts after a pause. Each page defines target(word, x, y), which
// puts its target on the page and returns [what to remove, what a hit must land in].
// Each paint and each mousedown is marked on the wall clock, so run_task can time screen
// change → action against the computer's log.
const LIFE = 1200;
const now = () => performance.timeOrigin + performance.now();
const $ = id => document.getElementById(id);
const words = ['Apple', 'Orange', 'Delta', 'Next', 'Continue', 'Open', 'Start', 'Go', 'Hello', 'Ready', 'Blue', 'Here'];
const count = {shown: 0, hits: 0, misses: 0, after: 0};  // after: shown since the first hit
window.__marks = [];
let live = null;  // [element, hit area] on screen now

function update() {
  $('n').textContent = `shown ${count.shown} · clicked ${count.hits} · missed clicks ${count.misses}`;
  for (const k in count) $(k).value = count[k];
  $('marks').value = JSON.stringify(__marks);
}

function round() {
  const x = Math.round(40 + Math.random() * (innerWidth - 280)), y = Math.round(70 + Math.random() * (innerHeight - 160));
  const s = $('s'), spin = Math.random() < 0.4;
  const appear = () => {
    s.style.display = 'none';
    const t = live = target(words[Math.floor(Math.random() * words.length)], x, y);
    count.shown++; if (count.hits) count.after++; update();
    requestAnimationFrame(() => {
      const r = t[1].getBoundingClientRect();
      __marks.push({kind: 'shown', t: now(), label: t[1].textContent, box: [r.left, r.top, r.right, r.bottom]});
      update();
    });
    setTimeout(() => {
      if (live === t) { t[0].remove(); live = null; }
      setTimeout(round, 300 + Math.random() * 700);
    }, LIFE);
  };
  if (!spin) return appear();
  s.style.left = (x + 50) + 'px'; s.style.top = (y + 25) + 'px'; s.style.display = 'block';
  setTimeout(appear, 300 + Math.random() * 500);
}

addEventListener('mousedown', e => {
  const hit = !!live && live[1].contains(e.target);
  __marks.push({kind: 'down', t: now(), x: e.clientX, y: e.clientY, hit});
  if (hit) { count.hits++; live[0].remove(); live = null; } else count.misses++;
  update();
}, true);
setTimeout(round, 800);
