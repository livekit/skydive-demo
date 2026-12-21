// The page's own log of what a click changed, on the wall clock, carried to the tests by the
// computer.state RPC (a hidden field): run_task judges a held step by what the page saw happen.
function changed(what) {
  const f = document.getElementById('changes'), log = JSON.parse(f.value);
  log.push({t: performance.timeOrigin + performance.now(), what});
  f.value = JSON.stringify(log);
}
