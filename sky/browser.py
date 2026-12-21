"""Browser backend: an isolated Chromium window the agent can see and drive.

Frames come from the CDP screencast, which only emits when the page repaints, so change
gating is free. A drawn address bar on top lets the model read the current URL.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import os
import re
import subprocess
import time

from PIL import Image, ImageDraw, ImageFont
from playwright.async_api import async_playwright

from .backend import (DRAG_HOLD_S, DRAG_STEP_S, DRAG_STEPS, KEY_HINT, LOOKALIKES, RISKY_WORDS, DoublePress, Frame, NeedsOK,
                      OnFrame, OnUserInput, canvas_risk, described_risk, drag_risk, icon_risk, named, nothing_there)
from .marks import PAGE_INIT_JS, PAGE_JS, strokes
from .protocol import Command

W, H = 1280, 800
BAR = 40

KEYS = {
    "enter": "Enter", "return": "Enter", "esc": "Escape", "escape": "Escape", "tab": "Tab",
    "space": "Space", "backspace": "Backspace", "delete": "Delete", "up": "ArrowUp",
    "down": "ArrowDown", "left": "ArrowLeft", "right": "ArrowRight", "home": "Home", "end": "End",
    "pageup": "PageUp", "pagedown": "PageDown", "cmd": "Meta", "command": "Meta", "meta": "Meta",
    "ctrl": "Control", "control": "Control", "alt": "Alt", "option": "Alt", "shift": "Shift",
}

QUIET_KEYS = {"tab", "escape", "shift", "control", "alt", "meta", "capslock", "pageup", "pagedown", "insert",
              *(f"f{i}" for i in range(1, 13))}

# Reports every real (trusted) mouse and key event to Python, which tells the agent's own
# (announced in _expect) from the user's. Runs in every frame; points are given in top-page
# coordinates, or none when a frame from another site is in the way. Moves with zero movement
# are Chrome's synthetic hover updates after a scroll, not a person.
SPY_JS = """
(() => {
  if (window.__skySpy) return; window.__skySpy = true;
  const send = window.__skyUserInput || (ev => window.__skyUserInput(ev));  // kept: a page may overwrite it
  // Which elements (or documents and windows, where React 16, jQuery and games listen) run a script
  // on a change or a click: one that submits makes a checkbox or an option a send button, and a box
  // with none up to the window and nothing on it is nothing to click (GATE_JS).
  const L = Symbol.for('sky.listeners'), add = EventTarget.prototype.addEventListener;
  EventTarget.prototype.addEventListener = function (type, fn, ...rest) {
    if (fn && /^(change|input|click|mousedown|mouseup|pointerdown|pointerup)$/.test(type)
        && (this instanceof Element || this instanceof Document || this instanceof Window)) (this[L] ||= []).push(fn);
    return add.call(this, type, fn, ...rest); };
  // What moved on the page and when (wall clock ms): a row that slides into a clicked point looks the same.
  const shifts = [], keep = es => { for (const e of es) for (const s of e.sources || [])
    if (s.node) shifts.push([performance.timeOrigin + e.startTime, s.node]); shifts.splice(0, shifts.length - 200); };
  try { const o = new PerformanceObserver(l => keep(l.getEntries())); o.observe({type: 'layout-shift'});
        window[Symbol.for('sky.shifts')] = () => (keep(o.takeRecords()), shifts); } catch (_) {}
  // And whose text changed when: a list that rewrites its rows in place moves nothing ("Open" stayed, its
  // row went from invoice 1041 to 1040).
  const edits = [], note = ms => { const t = Date.now(); for (const m of ms) edits.push([t, m.target]); edits.splice(0, edits.length - 200); };
  const mo = new MutationObserver(note); mo.observe(document, {childList: true, characterData: true, subtree: true});
  window[Symbol.for('sky.edits')] = () => (note(mo.takeRecords()), edits);
  const toTop = (x, y) => { let w = window;
    try { while (w !== w.top) { const fe = w.frameElement; if (!fe) return null;
      const r = fe.getBoundingClientRect(), s = fe.ownerDocument.defaultView.getComputedStyle(fe);
      x += r.left + fe.clientLeft + parseFloat(s.paddingLeft); y += r.top + fe.clientTop + parseFloat(s.paddingTop); w = w.parent; }
    } catch (_) { return null; }
    return [x, y]; };
  const report = e => { if (!e.isTrusted) return; const p = e.clientX === undefined ? null : toTop(e.clientX, e.clientY);
    send({type: e.type, key: e.key || '', code: e.code || '', x: p && p[0], y: p && p[1], top: window === window.top}); };
  let lastMove = 0;
  const move = e => { if (!e.movementX && !e.movementY) return;
    const t = performance.now(); if (t - lastMove < 50) return; lastMove = t; report(e); };
  const listen = () => { add.call(window, 'mousemove', move, {capture: true, passive: true});  // not the page's: unrecorded
    for (const t of ['mousedown', 'wheel', 'keydown']) add.call(window, t, report, {capture: true, passive: true}); };
  listen();
  // document.open() (and a write after load) drops this window's listeners; TinyMCE and CKEditor
  // build their editor frames that way. Adding the same listener twice is a no-op.
  for (const m of ['open', 'write', 'writeln']) { const f = Document.prototype[m];
    Document.prototype[m] = function (...a) { const r = f.apply(this, a); if (this === document) listen(); return r; }; }
})();
"""

CANVAS_CLICK = "click on a picture the page draws (a canvas)"
CANVAS = CANVAS_CLICK + ", which this computer cannot read"

# The safety rules, judged on the element itself: what a click on it, or a key while it has focus,
# would set off, or null. Runs in the element's own frame.
GATE_JS = """
const RISKY = new RegExp(""" + json.dumps(RISKY_WORDS) + """, 'i');
const LOOKALIKES = """ + json.dumps(LOOKALIKES) + """;
const EMBED = 'inside an embedded page from another site, which this computer cannot check';
const WIDGET = /^(button|link|menuitem|menuitemcheckbox|menuitemradio|tab|option|switch|checkbox|radio|treeitem)$/;
const FIELD_ROLE = /^(textbox|searchbox|combobox|checkbox|radio|switch|option|listbox|spinbutton|slider)$/;
const TEXT = /^(text|email|password|search|tel|url|number|date|datetime-local|month|week|time)$/;
// Invisible format characters (U+2063, soft hyphens, zero-width joiners) split a word for the regex, not the eye.
const squash = s => (s || '').replace(/\\p{Cf}/gu, '').replace(/\\s+/g, ' ').trim();
// What a label reads as: full-width and styled letters made plain, accents and look-alikes dropped.
const fold = s => s.normalize('NFKD').replace(/(?<=[a-z])\\p{Mn}+/giu, '').normalize('NFKC')
  .replace(/[\\u0370-\\u052f\\u0131]/g, c => LOOKALIKES[c] || c);
const risky = t => RISKY.test(fold(t));
// An icon-only control names its picture in a class, an icon name or a file name ("fa-trash", "icon_delete").
const ICON = /\\b(trash|bin|delete|remove|garbage|wastebasket|erase|destroy|discard|danger|destructive)\\b/i;
// A script on a checkbox or a select that sends the form or a request, or saves (a page's own words for it).
const SENDS = /submit|fetch\\s*\\(|XMLHttpRequest|sendBeacon|\\.post\\s*\\(|ajax|axios|graphql|\\bsave|server/i;
const LISTENERS = Symbol.for('sky.listeners'), SHIFTS = Symbol.for('sky.shifts'), EDITS = Symbol.for('sky.edits');
let around = '';  // all of the row (or the words around) an ask names: what the user's yes is bound to
let rowed = false;  // and whether that is a row of a list or table
const CODE = /\\b(otp|one[- ]?time|verification|verify|passcode|2fa|mfa|totp|code|pin)\\b/i;
const NOT_CODE = /post(al)?[ _-]?code|zip|promo|coupon|discount|gift|voucher|area[ _-]?code|country[ _-]?code|referral|invit/i;
const role = e => (e.getAttribute('role') || '').toLowerCase();
const up = e => e.parentElement || (e.parentNode && e.parentNode.host) || null;
const inside = e => { const out = [], w = e.ownerDocument.createTreeWalker(e, NodeFilter.SHOW_ELEMENT);
  while (out.length < 30 && w.nextNode()) out.push(w.currentNode); return out; };
// Text drawn by CSS (::before / ::after), as an icon font or a label on a child element shows it.
const generated = e => ['::before', '::after'].map(p => e.ownerDocument.defaultView.getComputedStyle(e, p).content)
  .filter(c => /^".*"$/.test(c)).map(c => c.slice(1, -1));
const iconOf = e => {
  for (const d of [e, ...inside(e)]) {
    const tag = d.tagName.toLowerCase();
    for (const s of [d.getAttribute('class'), d.getAttribute('data-icon'), tag === 'use' && (d.getAttribute('href') || d.getAttribute('xlink:href')),
                     tag === 'img' && d.getAttribute('src')]) {
      const m = s && !s.startsWith('data:') && s.replace(/([a-z])([A-Z])/g, '$1 $2').replace(/[^A-Za-z]+/g, ' ').match(ICON);
      if (m) return m[1].toLowerCase();
    }
  }
  return null;
};
// A row of a list or table: a list item, a table row, or one of several siblings built alike (a state
// class such as "unread" on some of them does not make them unlike).
const alike = (a, b) => a.tagName === b.tagName && (a.classList.length ? [...a.classList].some(k => b.classList.contains(k)) : !b.classList.length);
const isRow = a => /^(LI|TR|ARTICLE)$/.test(a.tagName) || /^(row|listitem|article|option|treeitem)$/.test(role(a))
  || (!!a.parentElement && [...a.parentElement.children].filter(c => alike(c, a)).length > 1);
// The same button sits in every row ("Move to trash"), and a one-word name or a wastebasket says
// nothing of what goes: the ask names the row (the first one with more words than the label: a
// table's cells are alike too), or the words around it.
const near = (e, label) => {
  const rest = a => squash(squash(a.innerText).replace(label, ''));
  let t = '';
  for (let a = up(e), n = 0; a && n < 6 && t.length <= 2 && !/^(BODY|HTML|MAIN|FORM)$/.test(a.tagName); a = up(a), n++)
    if (isRow(a)) t = rest(a);
  rowed = t.length > 2;
  if (t.length <= 2 && !(label.includes(' ') && /\\p{L}/u.test(label)))
    for (let a = up(e), n = 0; a && n < 4 && t.length <= 2; a = up(a), n++) t = rest(a);
  if (t.length <= 2) return '';
  around = t;
  return ` next to "${t.length <= 60 ? t : t.slice(0, 60) + '…'}"`;
};
// Which element this is for as long as it lives, in this document only: an id in the element list and a step held
// for the user's yes stay with their element, not with one that takes its place.
const NODES = Symbol.for('sky.nodes');
const nodeId = e => { const w = e.ownerDocument.defaultView, m = w[NODES] ||= {ids: new WeakMap(), n: 0, doc: Math.random().toString(36).slice(2, 8)};
  if (!m.ids.has(e)) m.ids.set(e, `${m.doc}.${++m.n}`);
  return m.ids.get(e); };
// See-through, itself or a box it sits in: a person cannot see it.
const faded = (e, memo = new Map()) => { if (!e) return false;
  if (!memo.has(e)) memo.set(e, +e.ownerDocument.defaultView.getComputedStyle(e).opacity < 0.05 || faded(up(e), memo));
  return memo.get(e); };
// A name a person reads as words: an emoji, a symbol or an icon font's glyph alone is none.
const named = s => /[\\p{L}\\p{N}]/u.test(s || '');
// Drawn as a picture, whatever way: an svg, an image, a canvas, a CSS background or mask picture, CSS text, or
// characters that are no word (an icon font's glyph, an emoji, ✕).
const pictured = e => [e, ...inside(e)].some(d => { const s = d.ownerDocument.defaultView.getComputedStyle(d);
  return d.namespaceURI === 'http://www.w3.org/2000/svg' || /^(IMG|CANVAS|PICTURE|VIDEO)$/.test(d.tagName) || (d.tagName === 'INPUT' && d.type === 'image')
    || /url\\(|image-set\\(/.test(`${s.backgroundImage} ${s.maskImage} ${s.webkitMaskImage}`) || generated(d).length > 0
    || [...d.childNodes].some(n => n.nodeType === 3 && /\\S/.test(n.textContent) && !named(n.textContent)); });
// "OK" says nothing of itself: in a box that asks "Delete all 34 files?" it deletes them.
const ASSENT = /^(ok|okay|yes|continue|sure|i understand|i'?m sure|go ahead|do it)[.!]?$/i;
const dialogOf = e => { for (let a = up(e), n = 0; a && n < 8 && !/^(BODY|HTML)$/.test(a.tagName); a = up(a), n++)
    if (a.tagName === 'DIALOG' || /^(alert)?dialog$/.test(role(a)) || a.getAttribute('aria-modal') === 'true'
        || a.ownerDocument.defaultView.getComputedStyle(a).position === 'fixed') return a;
  return null; };
const pointer = e => e.ownerDocument.defaultView.getComputedStyle(e).cursor === 'pointer';
// cursor is inherited, so only the element that sets it is the clickable one
const pointerOrigin = e => pointer(e) && !(up(e) && pointer(up(e)));
const clickable = e => !/^(BODY|HTML)$/.test(e.tagName) && (/^(A|BUTTON|INPUT|SELECT|TEXTAREA|SUMMARY|LABEL|OPTION)$/.test(e.tagName)
  || WIDGET.test(role(e)) || e.hasAttribute('onclick') || e.hasAttribute('tabindex') || e.isContentEditable || pointerOrigin(e));
const textEntry = e => !!e && !e.disabled && !e.readOnly
  && ((e.tagName === 'INPUT' && TEXT.test(e.type)) || e.tagName === 'TEXTAREA' || e.isContentEditable);
const isField = e => textEntry(e) || (e.tagName === 'INPUT' && /^(checkbox|radio|range|color|file)$/.test(e.type))
  || /^(SELECT|OPTION|OPTGROUP)$/.test(e.tagName) || FIELD_ROLE.test(role(e));
const names = e => {
  const out = [e.getAttribute('aria-label'), e.getAttribute('title'), e.getAttribute('alt')];
  const root = e.getRootNode();
  for (const id of (e.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean))
    out.push(root.getElementById && root.getElementById(id) && root.getElementById(id).textContent);
  if (e.tagName === 'INPUT' && /^(submit|button|reset|image)$/.test(e.type)) out.push(e.value);
  if (e.labels) for (const l of e.labels) out.push(l.innerText);
  if (/^(A|BUTTON|SUMMARY|OPTION)$/.test(e.tagName) || WIDGET.test(role(e)) || e.hasAttribute('onclick') || pointerOrigin(e)) {
    out.push(e.tagName === 'OPTION' ? e.text : e.innerText);
    for (const d of [e, ...inside(e)]) out.push(...generated(d));
    for (const d of e.querySelectorAll('img[alt],[aria-label],[title],svg title'))
      out.push(d.tagName.toLowerCase() === 'title' ? d.textContent : d.getAttribute('alt') || d.getAttribute('aria-label') || d.getAttribute('title'));
  }
  return out.map(squash).filter(Boolean);
};
const fieldName = e => squash(e.getAttribute('aria-label') || (e.labels && e.labels[0] && e.labels[0].innerText)
  || e.getAttribute('placeholder') || e.getAttribute('title') || e.getAttribute('name') || names(e)[0] || e.tagName.toLowerCase()).slice(0, 80);
const formOf = e => { if (e.form && e.form.tagName === 'FORM') return e.form;
  for (let a = up(e); a; a = up(a)) if (a.tagName === 'FORM') return a; return null; };
// A handler's source with that of the page's functions and methods it calls by name (onchange="save()",
// "api.toggle(this)"), and whether it calls one this computer cannot read: a module's own function, a
// closure's, or native code a handler was bound to.
const sourceOf = (h, w) => {
  const done = new Set(), out = []; let unread = /\\[native code\\]\\s*\\}$/.test(String(h));
  const walk = (f, depth) => {
    if (typeof f !== 'function' || done.has(f) || done.size > 30) return;
    done.add(f); const src = String(f); out.push(src);
    if (!depth) return;
    const local = new Set([f.name, ...[...src.matchAll(/(?:\\b(?:const|let|var|function|class)\\s+|[(,]\\s*)([A-Za-z_$][\\w$]*)/g)].map(m => m[1])]);
    for (const [, name] of src.matchAll(/(?<![\\w$.])([A-Za-z_$][\\w$]*(?:\\.[A-Za-z_$][\\w$]*)*)\\s*\\(/g)) {
      let g = null;
      try { g = w.eval(name); }  // eval: functions in global let/const too
      catch (err) { unread ||= err instanceof w.ReferenceError && !name.includes('.') && !local.has(name) && !/^(async|await|yield|of)$/.test(name); }
      walk(g, depth - 1);
    }
  };
  walk(h, 3);
  return [out.join('\\n'), unread];
};
const handlers = x => [x.onchange, x.oninput, x.onclick, ...(x[LISTENERS] || [])].filter(h => typeof h === 'function');
// A radio's change runs on the one the key or click picks, so the whole group counts; so do the form's
// handlers and those of the boxes around it up to the window (React and others listen at the root).
// A box outside a form whose own script this computer cannot read may save or send as it changes.
const sends = e => { const f = formOf(e), w = e.ownerDocument.defaultView;
  if (f && isSearchForm(f)) return false;
  const own = e.type === 'radio' && e.name ? [...e.ownerDocument.getElementsByName(e.name)] : [e];
  const outer = [f, e.ownerDocument, w]; for (let a = up(e); a; a = up(a)) outer.push(a);
  const read = xs => xs.filter(Boolean).flatMap(x => handlers(x).map(h => sourceOf(h, w)));
  return read(outer).some(([s]) => SENDS.test(s)) || read(own).some(([s, unread]) => SENDS.test(s) || (unread && !f)); };
const sending = e => formOf(e) ? 'may submit the form' : 'may save or send it';
const codeField = e => e.autocomplete === 'one-time-code' || (d => CODE.test(d) && !NOT_CODE.test(d))(
  [e.getAttribute('aria-label'), e.name, e.id, e.getAttribute('placeholder'), ...[...(e.labels || [])].map(l => l.innerText)].join(' '));
// A page-wide form that also holds a search box is no search form: Enter there submits it all.
const isSearchForm = f => !!f.closest('[role=search],search') || (() => {
  const fs = [...f.elements].filter(x => /^(INPUT|TEXTAREA|SELECT)$/.test(x.tagName) && !/^(hidden|submit|image|button|reset)$/.test(x.type));
  return fs.length > 0 && fs.every(x => x.type === 'search' || role(x) === 'searchbox'); })();
const isSearchInput = e => {
  const searchy = (e.tagName === 'INPUT' && e.type === 'search') || role(e) === 'searchbox'
    || (role(e) === 'combobox' && !!e.closest('[role=search],search'));
  const f = formOf(e);
  if (!f) return searchy;
  return isSearchForm(f) && (searchy || (textEntry(e) && [...f.elements].filter(textEntry).length === 1));
};
// A link to a page (not "#", a script or a phone number) whose own script, if any, can be read and sends
// nothing only opens it: "Merge sort", "Post office" and "Annual report" name things with words that are
// commands on a button.
const NOUNS = /\\b(merge|post|sign(?![- ]?out)|order|call|block|spam|share|report|vote|archive|transfer|book|reply|forward|tip|bid|invite|market|trade|charge|bet|wire|run|reset|restore|install|deploy|tweet|accept|allow|grant|deposit|refund|subscribe|rent|swap|stake|commit|settle)\\w*/gi;
const goes = e => e.tagName === 'A' && /^(https?|file):$/.test(e.protocol) && !/^#?$/.test((e.getAttribute('href') || '').trim())
  && !e.hasAttribute('data-method') && !e.hasAttribute('data-turbo-method')
  && !handlers(e).some(h => { const [s, unread] = sourceOf(h, e.ownerDocument.defaultView); return unread || SENDS.test(s); });
const linkRisky = t => risky(t.replace(NOUNS, ' '));
const elRisk = (e, shown) => {  // shown: the name the user sees, when it is on a <label> of e
  if (e.tagName === 'LABEL') return e.control && e.control !== e ? elRisk(e.control, squash(e.innerText)) : null;
  const n = names(e), f = formOf(e);
  const label = (shown || n[0] || (e.type === 'submit' ? 'Submit' : e.tagName.toLowerCase())).slice(0, 80);
  const search = !!f && isSearchForm(f);
  if (!search && ((e.tagName === 'BUTTON' && e.type === 'submit' && !!e.form) || (e.tagName === 'INPUT' && /^(submit|image)$/.test(e.type))))
    return `click "${label}", which submits a form`;
  if (f && !search && !isField(e)) return `click "${label}" in a form, which may submit it`;
  if (isField(e) && !textEntry(e) && e.tagName !== 'SELECT' && sends(e)) return `click "${label}", which ${sending(e)}`;
  if (textEntry(e) || e.tagName === 'SELECT') return null;  // focusing a field does nothing yet
  const hit = n.find(goes(e) ? linkRisky : risky), icon = !hit && iconOf(e);
  if (hit) return `click "${hit.slice(0, 80)}"${near(e, hit)}`;
  if (icon) return `click the ${icon} icon${near(e, '')}`;
  const box = ASSENT.test(label) && dialogOf(e), says = box ? squash(squash(box.innerText).replace(label, '')) : '';
  if (says.length > 400 || !risky(says)) return null;
  around = says;
  return `click "${label}" in a box that says "${says.length <= 80 ? says : says.slice(0, 80) + '…'}"`;
};
// A click handler added by script leaves no mark on the element, so the plain element under the
// point (and up to three ancestors below the first clickable one) counts by its short own text.
const plainRisk = (e, hit, test) => {
  const svg = e.namespaceURI === 'http://www.w3.org/2000/svg';
  const own = squash(hit ? (svg ? e.textContent : e.innerText)
    : [...e.childNodes].filter(n => n.nodeType === 3 || (svg && n.nodeName === 'title')).map(n => n.textContent).join(' '));
  // Of a long text, the first words: "Yes, permanently delete all 34 conversations", not a paragraph's prose.
  const t = [e.getAttribute('aria-label'), e.getAttribute('title'), e.getAttribute('alt'),
             own.length <= 40 ? own : own.split(' ').slice(0, 6).join(' '), ...generated(e)].map(squash).find(t => t && test(t));
  return t ? `click "${t.slice(0, 80)}"${near(e, t)}` : null;
};
const clickRisk = node => {  // node: what Chrome hit, maybe a text node or a ::before box (CSSPseudoElement)
  const el = node.nodeType === 1 ? node : node.element || node.parentElement || (node.parentNode && node.parentNode.host);
  if (!el) return 'click on something this computer cannot identify';
  const chain = [];
  for (let e = el; e;) {
    chain.push(e);
    if (up(e)) { e = up(e); continue; }
    const w = e.ownerDocument.defaultView;
    if (!w || w === w.top) break;
    let fe = null; try { fe = w.frameElement; } catch (_) {}
    if (!fe) return 'click ' + EMBED;
    e = fe;
  }
  if (/^(IFRAME|FRAME|OBJECT|EMBED)$/.test(el.tagName)) return 'click ' + EMBED;
  if (el.tagName === 'CANVAS') return """ + json.dumps(CANVAS) + """;
  let plain = true, r = null;
  const owner = chain.find(clickable), test = owner && goes(owner) ? linkRisky : risky;
  for (const [i, e] of chain.entries()) {
    if (clickable(e)) { plain = false; r = elRisk(e); }
    else if (plain && i < 4 && !/^(BODY|HTML)$/.test(e.tagName)) r = plainRisk(e, i === 0, test);
    if (r) return r;
  }
  return null;
};
// Someone listens for a click on it: the element, a box it sits in, its document or its window.
const heard = el => { if (listened(el.ownerDocument) || listened(el.ownerDocument.defaultView)) return true;
  for (let a = el; a; a = up(a)) if (listened(a)) return true;
  return false; };
// Nothing to click: the page itself, an empty box that spins, or, where no script listens from it
// up to the window, an empty box or one over most of the window. A page that listens on the
// document or the window (a game, React) may take a click anywhere, on a dot that pulses or fades in
// too (T7 with a pulsing dot: 0 of 139 clicked); a box with a script of its own is a target.
const listened = x => !!x && (!!x[LISTENERS] || ['onclick', 'onmousedown', 'onpointerdown', 'onmouseup', 'onpointerup'].some(k => x[k]));
const spins = el => el.getAnimations({subtree: true}).some(a => a.effect && a.effect.getKeyframes().some(k => /rotate/.test(k.transform) || /\\d/.test(k.rotate)));
const background = el => {
  if (/^(BODY|HTML)$/.test(el.tagName)) return true;
  if (textEntry(el) || listened(el) || /^(CANVAS|VIDEO|IMG|IFRAME|FRAME|OBJECT|EMBED|svg)$/.test(el.tagName)) return false;
  let heard = listened(el.ownerDocument) || listened(el.ownerDocument.defaultView);
  for (let a = el; a; a = up(a)) { if (clickable(a)) return false; heard ||= listened(a); }
  const empty = !squash(el.innerText) && !generated(el).length && !el.querySelector('img,svg,canvas,video');
  if (heard) return empty && spins(el);
  if (empty) return true;
  const r = el.getBoundingClientRect(), w = el.ownerDocument.defaultView;
  const area = Math.max(0, Math.min(r.right, w.innerWidth) - Math.max(r.left, 0)) * Math.max(0, Math.min(r.bottom, w.innerHeight) - Math.max(r.top, 0));
  return area >= 0.6 * w.innerWidth * w.innerHeight;
};
// Whether the element, or a box it sits in, moved on the page after since (wall clock ms).
const movedSince = (el, since) => {
  const f = el.ownerDocument.defaultView[SHIFTS];
  if (!since || !f) return false;
  const moved = new Set(f().filter(([t]) => t > since).map(([, n]) => n));
  for (let a = el; a; a = up(a)) if (moved.has(a)) return true;
  return false;
};
// Whether the row the element sits in had its text changed after since (wall clock ms).
const rewrittenSince = (el, since) => {
  const f = el.ownerDocument.defaultView[EDITS];
  const edited = since && f ? f().filter(([t]) => t > since).map(([, n]) => n) : [];
  for (let a = el, n = 0; edited.length && a && n < 6 && !/^(BODY|HTML|MAIN|FORM)$/.test(a.tagName); a = up(a), n++)
    if (isRow(a)) return edited.some(x => a.contains(x));
  return false;
};
// What the user's yes is bound to: the ask and the row it names, less a time the row shows that ticks
// on its own ("1 min ago" became "2 min ago" while asked, and the yes was refused).
const keyOf = risk => risk && `${risk} [${around}]`.replace(/\\b\\d+\\s*(s|secs?|seconds?|m|mins?|minutes?|h|hrs?|hours?|d|days?|w|wks?|weeks?|mo|months?|y|yrs?|years?)\\s+ago\\b/gi, 'ago');
// The element list (sky/client.py numbers it): what can be clicked, its role, and its name as it reads.
const listable = e => /^(A|BUTTON|INPUT|TEXTAREA|SELECT|SUMMARY)$/.test(e.tagName) || WIDGET.test(role(e)) || FIELD_ROLE.test(role(e))
  || e.hasAttribute('onclick') || (e.hasAttribute('tabindex') && e.tabIndex >= 0) || !!e[LISTENERS]
  || (e.isContentEditable && !(up(e) && up(e).isContentEditable)) || pointerOrigin(e);
const kindOf = e => {
  const r = role(e), t = e.tagName;
  if (WIDGET.test(r) || FIELD_ROLE.test(r) || r === 'gridcell') return r;
  if (t === 'A') return 'link';
  if (t === 'SELECT') return 'dropdown';
  if (t === 'INPUT') return /^(checkbox|radio)$/.test(e.type) ? e.type : /^(submit|button|reset|image)$/.test(e.type) ? 'button' : 'field';
  if (t === 'BUTTON' || t === 'SUMMARY') return 'button';
  return t === 'TEXTAREA' || e.isContentEditable ? 'field' : 'clickable';
};
// As a screen reader names it, with what it shows before its tooltip ("Create account", not "You are
// encouraged to create an account"). A field by its label or placeholder, never its value. Icon fonts'
// private-use glyphs name nothing.
const nameOf = e => {
  const root = e.getRootNode();
  const t = [...(e.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean).map(id => root.getElementById && root.getElementById(id))
               .filter(Boolean).map(x => x.textContent), e.getAttribute('aria-label'),
             ...(isField(e) && role(e) !== 'option' ? [...[...(e.labels || [])].map(l => l.innerText), e.getAttribute('placeholder')]
               : [e.tagName === 'INPUT' ? e.value || e.alt : null, e.innerText, ...[...e.querySelectorAll('img[alt],[aria-label],svg title')]
                   .map(d => d.tagName.toLowerCase() === 'title' ? d.textContent : d.getAttribute('alt') || d.getAttribute('aria-label'))]),
             e.getAttribute('title')]
    .map(s => squash(s).replace(/\\p{Co}/gu, '').trim()).find(Boolean) || '';
  return t.length <= 50 ? t : t.slice(0, 49) + '…';
};
// Its part inside the window, which a click at its middle hits.
const boxOf = e => {
  const r = e.getBoundingClientRect(), w = e.ownerDocument.defaultView;
  const x0 = Math.max(r.left, 0), y0 = Math.max(r.top, 0), x1 = Math.min(r.right, w.innerWidth), y1 = Math.min(r.bottom, w.innerHeight);
  return x1 - x0 >= 4 && y1 - y0 >= 4 ? [x0, y0, x1 - x0, y1 - y0] : null;
};
// on: pressed, checked or selected, where the page says so: a model that cannot see its click turned bold on clicked it off again.
const describe = (e, b) => ({role: e.tagName === 'LABEL' ? kindOf(e.control) : kindOf(e), name: nameOf(e), box: b, node: nodeId(e),
  on: ['aria-pressed', 'aria-checked', 'aria-selected'].some(k => e.getAttribute(k) === 'true') || (e.tagName === 'LABEL' ? e.control : e).checked === true});
const hitInfo = (node, since, shown) => {
  const el = node.nodeType === 1 ? node : node.element || node.parentElement || (node.parentNode && node.parentNode.host);
  const risk = clickRisk(node), sel = el && el.closest('select');
  const out = {risk, key: keyOf(risk), bg: !!el && background(el), moved: !!el && (movedSince(el, since) || rewrittenSince(el, shown)),
               select: sel && {desc: fieldName(sel), options: [...sel.options].filter(o => o.value).map(o => o.text)}, owners: []};
  // The listed elements a click here lands in, from the innermost out (a click by #id must hit its own, and one
  // a person sees).
  let first = null;
  for (let a = el, n = 0; a && n < 8; a = up(a), n++) { const b = listable(a) && boxOf(a);
    if (b) { first ||= a; out.owners.push({...describe(a, b), faded: faded(a)}); } }
  // What it lands on: a held step is bound to it. With no name, the words the click came with decide, and what it
  // looks like where it is drawn as a picture something may run on; the user's yes is bound to its row, as a name's.
  const target = first || el;
  out.node = target && nodeId(target);
  out.nameless = !!target && !(first && named(out.owners[0].name));
  if (out.nameless) {
    out.drawn = (!!first || (heard(target) && !named(target.textContent))) && pictured(target);
    around = ''; out.row = near(target, ''); out.rowed = rowed;
    out.iconKey = keyOf('click the icon with no name' + out.row);
  }
  return out;
};
// The focused element, looking into open shadow roots and frames of this site.
const focused = () => { let a = document.activeElement;
  for (;;) {
    if (a && a.shadowRoot && a.shadowRoot.activeElement) { a = a.shadowRoot.activeElement; continue; }
    if (a && /^(IFRAME|FRAME)$/.test(a.tagName)) { let d = null; try { d = a.contentDocument; } catch (_) {}
      if (!d) return {embedded: true}; a = d.activeElement; continue; }
    return {el: a && a !== a.ownerDocument.body ? a : null};
  } };
// Space or Enter alone on a button or a link presses it, as a click does: it asks when a click on it would, and for a picture
// with no name gives the point where Python reads it. A custom element may hide its own button in a closed shadow root.
const pressable = e => !e.tagName.includes('-') && (/^(BUTTON|SUMMARY)$/.test(e.tagName) || (e.tagName === 'A' && e.hasAttribute('href'))
  || (e.tagName === 'INPUT' && /^(button|submit|reset|image)$/.test(e.type)) || /^(button|link|menuitem|tab)$/.test(role(e)));
const pressRisk = (what, e) => {
  around = '';
  const r = clickRisk(e);
  if (r) return `${what} to ${r}`;
  if (named(nameOf(e)) || !pictured(e)) return null;
  const b = boxOf(e), row = near(e, '');
  return b && e.ownerDocument === document ? {x: b[0] + b[2] / 2, y: b[1] + b[3] / 2, row, rowed}
    : `${what} to click the icon with no name${row}, which this computer cannot see`;
};
// Enter (or a typed line break) submits or sends unless it is a search; Space presses buttons; an arrow changes a radio
// group or a select; Delete outside a text field deletes the selection.
const suggests = e => e.getAttribute('role') === 'combobox' || !!e.list;
const keyRisk = (what, kind, plain) => {
  const f = focused(), e = f.el;
  if (f.embedded) return `${what} ${EMBED}`;
  if (plain && e && (kind === 'enter' || kind === 'space') && pressable(e)) return pressRisk(what, e);
  // Roy (12-21): Enter in a field that suggests as you type picks a suggestion (Gmail's To), and needs no yes.
  if (kind === 'enter') return e && (isSearchInput(e) || plain && suggests(e)) ? null
    : e ? `${what} in "${fieldName(e)}", which may submit or send it` : `${what} on the page, which may submit or send something`;
  if (textEntry(e)) return null;
  // An arrow picks the next radio or option, which runs its change handler.
  if (kind === 'arrow') return e && isField(e) && sends(e) ? `${what} on "${fieldName(e)}", which ${sending(e)}` : null;
  if (kind === 'space') return e && (clickable(e) || e.tagName.includes('-')) ? `${what} on "${fieldName(e)}", which presses it` : null;
  if (kind === 'char') return `${what} ${e ? `on "${fieldName(e)}"` : 'on the page'}, which may run one of its keyboard shortcuts`;
  return `${what} ${e ? `on "${fieldName(e)}"` : 'on the page'}, which may delete what is selected`;
};
"""

HIT_FN = "function(since, shown) {" + GATE_JS + " return hitInfo(this, since, shown); }"

# The visible elements one can click or type into, in page order. Left out: one that something else
# covers at its middle, one drawn see-through (opacity 0, its own or a box's it sits in), one over half
# the window, one inside a listed element that bears its name (or none, inside a button or link), a box
# that only listens for clicks on what is listed inside it (a toolbar, Wikipedia's whole page), and a
# <label> unless its own control is hidden behind it.
ELEMENTS_JS = "() => {" + GATE_JS + """
  const hits = e => { const b = boxOf(e); if (!b) return null;
    const h = document.elementFromPoint(b[0] + b[2] / 2, b[1] + b[3] / 2); return h && (h === e || e.contains(h)) ? b : null; };
  const kept = new Map(), outer = new Set(), memo = new Map();
  const walk = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_ELEMENT);
  for (let e = walk.currentNode; e; e = walk.nextNode()) {
    if (e.tagName === 'LABEL' ? !e.control || hits(e.control) : !boxOf(e) || !listable(e)) continue;
    const b = hits(e); if (!b || b[2] * b[3] >= 0.5 * innerWidth * innerHeight || faded(e, memo)) continue;
    const it = describe(e, b);
    const d = e.closest('dialog,[role=dialog],[role=alertdialog]');
    if (d) it.group = (d.getAttribute('aria-label') || (d.querySelector('h1,h2,h3,[role=heading]') || {}).textContent || 'dialog').trim().slice(0, 50);
    if (e === document.activeElement) it.focused = true;
    if (e.tagName === 'TEXTAREA' || e.isContentEditable) it.multiline = true;
    const v = e.isContentEditable ? e.innerText : e.tagName === 'TEXTAREA' || e.tagName === 'INPUT' && e.type !== 'password' ? e.value : '';
    if (v && v.trim()) it.value = v;
    let a = up(e); while (a && !kept.has(a)) a = up(a);
    if (a && kept.get(a).name === it.name && kept.get(a).role === 'clickable') kept.delete(a);  // the link in it is what it is
    else if (a && (kept.get(a).name === it.name || (!it.name && kept.get(a).role !== 'clickable'))) continue;
    else if (a) outer.add(a);
    kept.set(e, it);
  }
  return [...kept].filter(([e, it]) => !(it.role === 'clickable' && outer.has(e))).map(([, it]) => it);
}"""
KEY_RISK_JS = "([what, kind, plain]) => {" + GATE_JS + " return keyRisk(what, kind, plain); }"
# In a search box Enter runs the query rather than committing a name.
SUGGESTS_JS = "() => {" + GATE_JS + """
  const e = focused().el;
  return e && suggests(e) && !isSearchInput(e) ? fieldName(e) : null;
}"""

# Says whether something editable has focus (a frame from another site can't be looked into, so
# it counts), selects its text so typing replaces it, and what a line break in the text would do.
TYPE_JS = "([text, breaks]) => {" + GATE_JS + """
  const f = focused(), e = f.el;
  const ok = !!f.embedded || textEntry(e);
  if (ok && e && /^(INPUT|TEXTAREA)$/.test(e.tagName)) e.select();
  // A one-time code field often sends itself once the last digit is in, and so does a row of 4-8
  // one-character boxes once this text fills the last empty one.
  let boxes = [];
  for (let a = e && e.parentElement, n = 0; a && n < 3 && boxes.length < 2; a = a.parentElement, n++)
    boxes = [...a.querySelectorAll('input')].filter(textEntry);
  const fills = boxes.length >= 4 && boxes.length <= 8 && boxes.every(b => b.maxLength === 1 || b.getBoundingClientRect().width <= 60)
    && text.replace(/\\s/g, '').length >= boxes.filter(b => b === e || !b.value).length;
  const code = ok && e && (fills || (codeField(e) && /^\\d{4,8}$/.test(text.replace(/[\\s-]/g, ''))));
  return {ok, risk: ok && breaks ? keyRisk(breaks > 1 ? `type ${breaks} line breaks` : 'type a line break', 'enter')
    : code ? `type "${text}" into "${fieldName(e)}", which may send the code on its own` : null};
}"""

# Finds the visible element that best matches a spoken label, scrolls it into view and
# returns its box, in one round trip. A <select> option is picked here unless naming it is risky.
FIND_JS = """
([label, allow]) => {""" + GATE_JS + """
  const norm = s => (s || '').replace(/[\\u2018\\u2019\\u201b]/g, "'").replace(/[\\u201c\\u201d\\u201e]/g, '"').replace(/\\s+/g, ' ').trim().toLowerCase();
  const want = norm(label);
  // A label less the symbol, emoji, number or count in front of its words: "+Create", "(3) Notifications", "⚙️ Settings",
  // and less a keyboard shortcut it shows: "N or R New Game" (sky/backend.py KEY_HINT).
  const core = t => t.replace(/^(?:[^\\p{L}\\p{N}]+|\\d+[)\\s]+)+/u, '');
  const unhint = t => t.replace(new RegExp(""" + json.dumps(KEY_HINT) + """, 'gi'), '') || t;
  const sel = 'a,button,input,textarea,select,summary,label,[role],[onclick],[contenteditable=true],[tabindex]';
  const textOf = el => {
    const parts = [el.getAttribute('aria-label'), el.getAttribute('placeholder'), el.getAttribute('title'),
                   el.getAttribute('alt'), el.getAttribute('name'), el.id];
    if (el.labels) for (const l of el.labels) parts.push(l.innerText);
    if (el.tagName === 'INPUT' && ['submit', 'button'].includes(el.type)) parts.push(el.value);
    parts.push(el.innerText);
    return parts.filter(Boolean).map(norm);
  };
  const visible = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 2 && r.height > 2 && s.visibility !== 'hidden' && s.display !== 'none'; };
  let best = null, bestScore = 0; const seen = [], found = [];
  for (const el of document.querySelectorAll(sel)) {
    if (!visible(el)) continue;
    const texts = textOf(el); if (!texts.length) continue;
    seen.push(texts[0].slice(0, 40));
    let score = 0;
    // Short of an exact label, only one that starts with it as a word: "Next" is "Next week", but "Month"
    // was "Previous month" (12-20, Roy's Calendar; sky/desktop.py match_element).
    for (const t of texts.flatMap(t => [t, core(t), unhint(t), core(unhint(t))])) {
      if (t === want) score = Math.max(score, 3);
      else if (t.startsWith(want) && !/\\w/.test(t.charAt(want.length))) score = Math.max(score, 2);
    }
    if (!score) continue;
    if (/^(INPUT|TEXTAREA|SELECT|BUTTON|A)$/.test(el.tagName)) score += 0.5;
    const r = el.getBoundingClientRect();
    if (r.top >= 0 && r.bottom <= innerHeight) score += 0.25;
    found.push([score, el]);
    if (score > bestScore) { best = el; bestScore = score; }
  }
  // On the user's yes, the label in the row they were asked about, wherever that row is now (a mail
  // that arrived on top moved Mom's "Move to trash" one row down).
  if (allow && best) {
    const keyAt = el => { around = ''; return keyOf(clickRisk(el)); };
    if (keyAt(best) !== allow) best = (found.sort((a, b) => b[0] - a[0]).find(([, el]) => keyAt(el) === allow) || [0, best])[1];
  }
  // Native <select> popups never appear in the screencast, so options are picked by name.
  let opt = null;
  for (const sel of document.querySelectorAll('select')) {
    if (!visible(sel)) continue;
    for (const o of sel.options) {
      if (!o.value) continue;  // the "Choose a track" placeholder is not a choice
      const t = norm(o.text), score = t === want ? 3.6 : (t.includes(want) && want.length > 2 ? 1.6 : 0);
      if (score > bestScore) { bestScore = score; opt = [sel, o]; best = null; }
    }
  }
  if (opt) {
    const [sel, o] = opt, desc = `${o.text} in ${sel.name || sel.id || 'select'}`;
    const hit = names(o).find(risky), risk = hit ? `choose "${hit.slice(0, 80)}" in "${fieldName(sel)}"`
      : sends(sel) ? `choose "${squash(o.text).slice(0, 80)}" in "${fieldName(sel)}", which ${sending(sel)}` : null;
    if (risk && risk !== allow) return {found: true, risk};
    sel.value = o.value;
    sel.dispatchEvent(new Event('input', {bubbles: true})); sel.dispatchEvent(new Event('change', {bubbles: true}));
    return {found: true, selected: true, desc};
  }
  if (!best) return {found: false, seen: [...new Set(seen)].slice(0, 15)};
  if (best.tagName === 'SELECT')  // its native popup is invisible to the model; list the choices instead
    return {found: true, dropdown: true, desc: textOf(best)[0] || 'select',
            options: [...best.options].filter(o => o.value).map(o => o.text)};
  best.scrollIntoView({block: 'nearest', inline: 'nearest'});
  const r = best.getBoundingClientRect();
  return {found: true, x: r.left + r.width / 2, y: r.top + r.height / 2, tag: best.tagName.toLowerCase(),
          desc: (textOf(best)[0] || '').slice(0, 60)};
}
"""

# A ring where the agent acts, so both the person watching and the model see it. It has
# pointer-events: none, so it is never what a click hits. It jumps to the point: gliding there, it
# was still on its way in the executor's first frame after a click (sky/fast.py masks what a
# click changed), and the model then clicked it as a new target.
CURSOR_JS = """
([x, y]) => {
  let c = document.getElementById('__skyCursor');
  if (!c) { c = document.createElement('div'); c.id = '__skyCursor';
    c.style.cssText = 'position:fixed;width:28px;height:28px;margin:-14px 0 0 -14px;border:3px solid #ff4d2e;border-radius:50%;pointer-events:none;z-index:2147483647;transition:opacity .6s';
    document.documentElement.appendChild(c); }
  c.style.left = x + 'px'; c.style.top = y + 'px'; c.style.opacity = '1'; c.style.visibility = '';
  clearTimeout(window.__skyCursorT); window.__skyCursorT = setTimeout(() => c.style.opacity = '0', 1500);
}
"""

# Before a picture of what the pointer is on is read: the last click's ring hidden (on a scissors icon it read
# as a "no" sign, "no scissors"), and a hover's fade-in over, up to 0.3 s.
LOOK_JS = """
async () => {
  const c = document.getElementById('__skyCursor'); if (c) c.style.visibility = 'hidden';
  const fades = document.getAnimations().filter(a => a instanceof CSSTransition && a.playState === 'running');
  await Promise.race([Promise.all(fades.map(a => a.finished.catch(() => 0))), new Promise(r => setTimeout(r, 300))]);
}
"""

# An announced event of the agent's own matches one real event within this window, then is spent.
EXPECT_S = 0.25
# A frame's time is when it was sent; the heartbeat may resend a picture painted up to a screencast
# frame (tens of ms) before a move it does not show yet.
SHIFT_MARGIN_S = 0.1
NAV_SETTLE_S = 2.0
# A drag pressed and let go inside one of these is a click on it.
CONTROLS = {"button", "link", "checkbox", "radio", "menuitem", "menuitemcheckbox", "menuitemradio", "tab", "option", "switch",
            "treeitem"}



def _is_voice_page(url: str) -> bool:
    return re.match(rf"https?://(localhost|127\.0\.0\.1):{os.environ.get('SKY_WEB_PORT', '8765')}(/|$)", url) is not None


def _font(size: int) -> ImageFont.ImageFont:
    for path in ("/System/Library/Fonts/SFNS.ttf", "/System/Library/Fonts/Helvetica.ttc"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


class BrowserBackend:
    kind = "browser"

    def __init__(self, *, headless: bool, start_url: str, record_dir: str | None = None) -> None:
        self.headless = headless
        self.start_url = start_url
        self.record_dir = record_dir
        self._font = _font(18)
        self._last_page: Image.Image | None = None
        self._last_emit = 0.0
        # The first encoded frame after a change can be too blurred for the executor's model (it
        # said wait to a visible button, and the 1 s heartbeat brought the next frame): send it twice.
        self._refine = False
        self._tasks: list[asyncio.Task] = []
        self._nav_at = self._ready_at = 0.0  # main frame: last navigation asked for or committed, last page ready
        self._doc_at = 0.0  # main frame: last new document committed
        self._cmd_at = 0.0  # the command running came in
        self.shown_at = 0.0  # frames captured after this show the page the last command loaded
        self._ready = asyncio.Event()
        self._exp: list[dict] = []  # the agent's own input events about to arrive (_expect)
        self._esc = DoublePress()
        self._opening = self._closing = False
        self.marks = {"strokes": [], "caption": None}  # what Sky drew, in the page's pixels (show)

    async def start(self, on_frame: OnFrame, on_user_input: OnUserInput) -> None:
        self._on_frame, self._on_user_input = on_frame, on_user_input
        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(
            headless=self.headless, args=[f"--window-size={W},{H + 90}"]
        )
        ctx_args = {"viewport": {"width": W, "height": H}, "device_scale_factor": 1}
        if self.record_dir:
            ctx_args["record_video_dir"] = self.record_dir
            ctx_args["record_video_size"] = {"width": W, "height": H}
        self._ctx = await self._browser.new_context(**ctx_args)
        await self._ctx.expose_binding("__skyUserInput", self._dom_input)
        await self._ctx.add_init_script(SPY_JS)
        await self._ctx.expose_binding("__skyMarks", lambda _source: self.marks)
        await self._ctx.add_init_script(PAGE_INIT_JS)
        self._ctx.on("page", self._on_new_page)
        await self._open_page(self.start_url)
        self._tasks.append(asyncio.create_task(self._heartbeat()))

    async def _open_page(self, url: str) -> None:
        self._opening = True
        self.page = await self._ctx.new_page()
        self._opening = False
        self.page.on("close", self._on_page_closed)
        self.page.on("framenavigated", self._on_navigated)
        self._cdp = await self._ctx.new_cdp_session(self.page)
        self._cdp.on("Page.screencastFrame", self._on_screencast)
        await self._cdp.send("Page.enable")
        main = (await self._cdp.send("Page.getFrameTree"))["frameTree"]["frame"]["id"]

        def on_nav(ev: dict, ready: bool, doc: bool = False) -> None:
            if (ev.get("frameId") or ev["frame"]["id"]) == main and ev.get("disposition", "currentTab") == "currentTab":
                self._nav_at = time.time()
                if doc:
                    self._doc_at = self._nav_at
                if ready:
                    on_ready(ev)

        def on_ready(_ev: dict) -> None:
            self._ready_at = time.time()
            self._ready.set()

        self._cdp.on("Page.frameRequestedNavigation", lambda ev: on_nav(ev, False))
        # A new document is ready to show once parsed; one restored from the back-forward cache or
        # a move within the same document at once.
        self._cdp.on("Page.frameNavigated", lambda ev: on_nav(ev, ev.get("type") == "BackForwardCacheRestore", True))
        self._cdp.on("Page.navigatedWithinDocument", lambda ev: on_nav(ev, True))
        self._cdp.on("Page.domContentEventFired", on_ready)
        await self._cdp.send(
            "Page.startScreencast", {"format": "jpeg", "quality": 75, "maxWidth": W, "maxHeight": H}
        )
        await self.page.goto(url, wait_until="domcontentloaded")

    def _on_page_closed(self, page) -> None:
        # The user closed the agent's window or tab: open it again, or every later step fails.
        if page is self.page and not self._closing:
            url = page.url if page.url.startswith("http") else self.start_url
            self._tasks.append(asyncio.create_task(self._open_page(url)))

    def _on_navigated(self, frame) -> None:
        # The voice page in the agent's own window is gone at the agent's next `open`: show it in
        # the user's browser instead.
        if frame is self.page.main_frame and _is_voice_page(frame.url):
            subprocess.Popen(["open", frame.url])
            self._tasks.append(asyncio.create_task(self._leave_voice_page()))

    async def _leave_voice_page(self) -> None:
        if not await self.page.go_back():
            await self.page.goto(self.start_url, wait_until="domcontentloaded")

    async def _on_new_page(self, page) -> None:
        # Keep everything in one tab: the screencast only watches the first page.
        if self._opening or page is self.page:
            return
        await page.wait_for_load_state("commit")
        url = page.url
        await page.close()
        if url and url != "about:blank":
            await self.page.goto(url, wait_until="commit")

    def _on_screencast(self, ev: dict) -> None:
        asyncio.create_task(self._ack(ev["sessionId"]))
        self._set_page(ev["data"])
        self._refine = True
        asyncio.create_task(self._emit())

    def _set_page(self, jpeg_b64: str) -> None:
        img = Image.open(io.BytesIO(base64.b64decode(jpeg_b64))).convert("RGB")
        if img.size != (W, H):
            img = img.resize((W, H))
        self._last_page = img

    async def _ack(self, session_id: int) -> None:
        try:
            await self._cdp.send("Page.screencastFrameAck", {"sessionId": session_id})
        except Exception:
            pass  # browser closing

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(0.05)
            if self._last_page is not None and time.time() - self._last_emit >= (0.12 if self._refine else 1.0):
                self._refine = False
                await self._emit()

    async def _emit(self) -> None:
        self._last_emit = time.time()
        frame = Image.new("RGB", (W, H + BAR), (242, 243, 245))
        draw = ImageDraw.Draw(frame)
        draw.rounded_rectangle((60, 6, W - 20, BAR - 6), radius=14, fill=(255, 255, 255), outline=(210, 212, 216))
        draw.text((78, 10), self.page.url[:140], fill=(40, 40, 40), font=self._font)
        draw.text((18, 8), "◀ ▶", fill=(120, 120, 120), font=self._font)
        frame.paste(self._last_page, (0, BAR))
        await self._on_frame(Frame(frame, self._last_emit))

    async def _dom_input(self, _source, ev: dict) -> None:
        ev["ts"] = time.time()  # not the page's clock, which a page can change
        if self._ours(ev):
            return
        self.last_input_what = f"{ev['type']} {ev['key']} {ev['x']},{ev['y']}"
        stop = ev["type"] == "keydown" and ev["key"] == "Escape" and self._esc.press(ev["ts"])
        await self._on_user_input("stop" if stop else "input", ev["ts"])

    def _expect(self, kind: str, pt: tuple[int, int] | None = None, keys: tuple[str, ...] = ()) -> None:
        now = time.time()
        self._exp = [x for x in self._exp if x["until"] > now - 1] + [
            {"type": kind, "pt": pt, "keys": {k.lower() for k in keys}, "at": now, "until": now + EXPECT_S}]

    def _ours(self, ev: dict) -> bool:
        for x in self._exp:
            if x["type"] != ev["type"] or not x["at"] - 0.01 <= ev["ts"] <= x["until"]:
                continue
            if ev["type"] == "keydown":
                fits = bool({ev["key"].lower(), ev["code"].lower()} & x["keys"])
            else:  # inside a frame the point is only known up to its border; another site's frame hides it
                tol = 0.5 if ev["top"] else 1.5
                fits = ev["x"] is None or (abs(ev["x"] - x["pt"][0]) <= tol and abs(ev["y"] - x["pt"][1]) <= tol)
            if fits:
                self._exp.remove(x)
                return True
        return False

    async def _move(self, x: int, y: int) -> None:
        self._expect("mousemove", (x, y))
        await self.page.mouse.move(x, y)

    async def _hit(self, x: int, y: int, since: float | None = None) -> dict:
        """What a click at the point would set off ("risk"), judged on the element there: hit-tested by
        Chrome itself, so through shadow roots (closed ones too) and frames, as the click will be. Also
        what a yes to it is bound to ("key": the ask and the row it names), whether that is the page's
        background ("bg"), whether it moved on the page, or its row's text changed, after since ("moved"),
        the listed elements it lands in ("owners"), which element it lands on ("node"), and whether that has no
        name ("nameless"), and if so whether it is drawn as a picture ("drawn"), its row ("row", "rowed") and what
        a yes to it is bound to ("iconKey")."""
        try:
            hit = await self._cdp.send("DOM.getNodeForLocation", {"x": x, "y": y})
            obj = await self._cdp.send("DOM.resolveNode", {"backendNodeId": hit["backendNodeId"]})
            r = await self._cdp.send("Runtime.callFunctionOn", {
                "objectId": obj["object"]["objectId"], "functionDeclaration": HIT_FN, "returnByValue": True,
                # a frame is sent after it was painted: text changed before its time is in it
                "arguments": [{"value": since and 1000 * since}, {"value": since and 1000 * (since + SHIFT_MARGIN_S)}]})
            if "exceptionDetails" not in r:
                return r["result"]["value"]
        except Exception:
            pass
        # A new page coming in (T5: a second click on a result link just clicked) is no question for the user.
        if time.time() - self._nav_at < NAV_SETTLE_S:
            raise ValueError("nothing clicked: a new page is loading; look again")
        risk = f"click at ({x}, {y}), where this computer cannot tell what is there"
        return {"risk": risk, "key": risk + " []", "bg": False, "moved": False, "select": None, "owners": [], "node": None,
                "nameless": False}

    async def _click(self, x: int, y: int, cmd: Command, allow: str | None, since: float | None) -> str | None:
        # Judged after the move, as a menu that opens on hover is what the click would hit, and again
        # before a double click's second press, which hits whatever the first one put there. The
        # user's yes covers one press on what they were asked about: that label in that row, not
        # another row's that took its place (a list that reuses its row nodes keeps the node).
        await self._move(x, y)
        reading = None
        for n in range(1, 3 if cmd.verb == "double" else 2):
            hit = await self._hit(x, y, since if n == 1 else None)
            if n == 1:
                self._still_there(hit, cmd, x, y, since)
                if hit["select"]:  # its native popup never shows in the screencast
                    return (f"{hit['select']['desc']!r} is a dropdown with options {hit['select']['options']}; "
                            f"pick one with click \"<option>\" (do not press enter)")
                if not allow:
                    self.held(hit["node"], (x, y + BAR))
                # Read once the pointer is on it, before the ring is drawn over it, and not on the user's yes to it;
                # so is a canvas, whose page draws its buttons where nothing can read them but a look.
                if (hit["nameless"] and hit["drawn"] and not hit["key"] and hit["iconKey"] != allow
                        or hit["risk"] == CANVAS and hit["key"] != allow):
                    reading = await self._look(x, y)
                with contextlib.suppress(Exception):  # page mid-navigation: no ring this time
                    await self.page.evaluate(CURSOR_JS, [x, y])
            key, risk = hit["key"], hit["risk"]
            if risk == CANVAS and reading:  # its looks decide, as an icon's: a blank area, a shape or the harmless list runs
                risk = (why := canvas_risk(reading)) and f"{CANVAS_CLICK}, {why}"
                key = risk and key
            elif not key and hit["nameless"]:  # no name: its words decide, and its looks where it is drawn
                key = hit["iconKey"]
                if key != allow and nothing_there(reading):
                    raise ValueError(f'nothing clicked: what is there reads as "{reading}", an empty spot, not a control; '
                                     "look again")
                if key != allow:
                    why = hit["drawn"] and icon_risk(reading, hit["rowed"])
                    risk = (f'click "{cmd.desc}"{hit["row"]}' if described_risk(cmd.desc)
                            else why and f'click the icon with no name{hit["row"]}, {why}')
                    key = risk and key
            if key and key != allow:
                e = NeedsOK(risk)
                e.allow, e.target = key, (hit["node"], (x, y + BAR))
                raise e
            allow = None if key else allow
            self._expect("mousedown", (x, y))
            self.clicked_at = x, y + BAR
            await self.page.mouse.down(click_count=n)
            await self.page.mouse.up(click_count=n)

    def _still_there(self, hit: dict, cmd: Command, x: int, y: int, since: float | None) -> None:
        """Raises when what a press at (x, y) would hit is not what the frame cmd was decided on showed there."""
        nothing = "nothing dragged" if cmd.verb == "drag" else "nothing clicked"
        # The executor clicked empty screen where a target had just gone (T7s), four times in a row, and a spinner.
        if cmd.source == "fast" and hit["bg"]:
            raise ValueError(f"{nothing}: nothing to click there (the page's background or an empty box); look again")
        # T5: a second click on a result link landed while its page came in, on whatever the new page has there.
        if self._doc_at > (since + SHIFT_MARGIN_S if since else self._cmd_at):
            raise ValueError(f"{nothing}: a new page came in after the frame this was decided on; look again")
        if hit["moved"]:  # a row removed above: the same-looking button of the next row slid under the point
            raise ValueError(f"{nothing}: what is at ({x}, {y}) moved on the page, or its row was rewritten, "
                             "after the frame this was decided on; look again")
        if (want := cmd.expect) and not any(
                o["node"] == want["node"] and o["role"] == want["role"] and o["name"] == want["name"] and not o["faded"]
                and abs(o["box"][0] + o["box"][2] / 2 - x) <= 4 and abs(o["box"][1] + o["box"][3] / 2 - y) <= 4
                for o in hit["owners"]):
            raise ValueError(f'{nothing}: #{cmd.ref} ({want["role"]} "{want["name"]}") is no longer there; use the newest list')

    async def _drag(self, a: tuple[int, int], b: tuple[int, int], cmd: Command, allow: str | None, since: float | None) -> str:
        """Press at a, move to b and let go. Where it starts is judged as a click there is, by what is there and its name
        (no picture read: a press that moves away presses nothing); where it lets go by what a click there would ask."""
        await self._move(*a)
        hit = await self._hit(*a, since)
        self._still_there(hit, cmd, *a, since)
        end = await self._hit(*b)
        inner = [h["owners"][0] if h["owners"] else {} for h in (hit, end)]
        if inner[0].get("role") in CONTROLS and inner[0].get("node") == inner[1].get("node"):
            raise ValueError("nothing dragged: it starts and ends on the same control, which is a click on it; use click")
        what = f'"{inner[0]["name"]}"' if named(inner[0].get("name", "")) else ""
        # A canvas is judged by names only, as on the desktop: a click there asks, but a press that moves away presses
        # nothing, and a stroke ends on it too (Excalidraw).
        (risk0, key0), (risk1, key1) = ((None, None) if h["risk"] == CANVAS else (h["risk"], h["key"]) for h in (hit, end))
        key = drag_risk(what, key0, key1)
        if key and key != allow:
            e = NeedsOK(drag_risk(what, risk0, risk1))
            e.allow = key
            raise e
        self._expect("mousedown", a)
        await self.page.mouse.down()
        try:
            await asyncio.sleep(DRAG_HOLD_S)
            for i in range(1, DRAG_STEPS + 1):
                await self._move(round(a[0] + (b[0] - a[0]) * i / DRAG_STEPS), round(a[1] + (b[1] - a[1]) * i / DRAG_STEPS))
                await asyncio.sleep(DRAG_STEP_S)
        except BaseException:  # cut off: it lets go where it started, so nothing lands where no one judged it
            await self._move(*a)
            await self.page.mouse.up()
            raise
        await self.page.mouse.up()
        where = f'#{cmd.ref} {cmd.expect["role"]} "{cmd.expect["name"]}"' if cmd.expect else f"from ({cmd.x:.0f}, {cmd.y:.0f})"
        return f"dragged {where} to ({cmd.x2:.0f}, {cmd.y2:.0f})"

    async def execute(self, cmd: Command, allow: str | None = None) -> str:
        self._cmd_at = since = time.time()
        result = await self._run(cmd, allow)
        if cmd.verb in ("click", "double", "press", "type", "drag"):
            await asyncio.sleep(0.02)  # the navigation request of a link or Enter lands just after the input
        if cmd.verb in ("open", "back", "forward") or self._nav_at >= since:
            await self._new_page_painted(since)
        return result

    async def _new_page_painted(self, since: float, limit_s: float = 3.0) -> None:
        """A command that loads a page is done once the new page is parsed and on screen: until then
        the screen shows the old page or a blank one, and a model looking at it would act again.
        The picture is taken here, because the screencast's first frames after a navigation can
        still be blank, and sometimes it sends nothing for a second."""
        while self._ready_at < since:
            self._ready.clear()
            try:
                await asyncio.wait_for(self._ready.wait(), since + limit_s - time.time())
            except TimeoutError:
                return  # a slow page or a download: the model sees whatever is there
        self._set_page((await self._cdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": 75}))["data"])
        self.shown_at = time.time()
        await self._emit()

    async def _run(self, cmd: Command, allow: str | None) -> str:
        p = self.page
        if cmd.verb in ("click", "double"):
            if cmd.x is not None:
                x, y = cmd.x, cmd.y - BAR
                what = (f'#{cmd.ref} {cmd.expect["role"]} "{cmd.expect["name"]}"' if cmd.expect
                        else f"({cmd.x:.0f}, {cmd.y:.0f})")
                if y < 0:
                    raise ValueError("that point is on the address bar; use: open URL")
            else:
                r = await p.evaluate(FIND_JS, [cmd.target, allow])
                if not r["found"]:
                    raise ValueError(f"nothing visible matches {cmd.target!r}; visible: {r['seen']}")
                if r.get("risk"):
                    raise NeedsOK(r["risk"])
                if r.get("selected"):
                    return f"selected {r['desc']!r}"
                if r.get("dropdown"):
                    return (f"{r['desc']!r} is a dropdown with options {r['options']}; "
                            f"pick one with click \"<option>\" (do not press enter)")
                x, y, what = r["x"], r["y"], f"{r['tag']} {r['desc']!r}"
            # Whole pixels, so the agent's own events are told from the user's to the pixel.
            # What the model decided on by its point must still be there; one found by its label now is.
            since = cmd.frame_ts - SHIFT_MARGIN_S if cmd.x is not None and cmd.frame_ts and not allow else None
            return await self._click(round(x), round(y), cmd, allow, since) or f"{cmd.verb}ed {what}"
        if cmd.verb == "drag":
            a, b = (round(cmd.x), round(cmd.y - BAR)), (round(cmd.x2), round(cmd.y2 - BAR))
            if min(a[1], b[1]) < 0:
                raise ValueError("that point is on the address bar; a drag stays on the page")
            return await self._drag(a, b, cmd, allow, cmd.frame_ts - SHIFT_MARGIN_S if cmd.frame_ts and not allow else None)
        if cmd.verb == "launch":
            raise ValueError("launch starts apps on the desktop only; in this browser use open URL")
        if cmd.verb == "type":
            # Replace, not append: a query left in a search box after a stop became
            # "Raspberry PiOpus audio format".
            r = await p.evaluate(TYPE_JS, [cmd.text, len(re.findall(r"\r\n|\r|\n", cmd.text))])
            if not r["ok"]:
                raise ValueError("nothing editable has focus; click the field first")
            if r["risk"] and r["risk"] != allow:
                raise NeedsOK(r["risk"])
            for i, part in enumerate(re.split(r"\r\n|\r|\n", cmd.text)):
                if i:
                    self._expect("keydown", keys=("Enter",))
                    await p.keyboard.press("Enter")
                if part:
                    await p.keyboard.insert_text(part)
            return f"typed {cmd.text!r}"
        if cmd.verb == "press":
            keys = [KEYS.get(k.lower(), k if len(k) > 1 else k.lower()) for k in cmd.text.split("+")]
            chord = "+".join(keys)
            # A single character outside a text field is a shortcut on many pages (Gmail: # deletes).
            # So is any key that is not one of those that type nothing: Playwright takes "Digit3" and "KeyE"
            # as well as "3" and "e" ("press Shift+Digit3" deleted a mail).
            kind = next((kind for kind, names in (("enter", ("enter", "numpadenter", "\n", "\r")), ("space", ("space", " ")),
                                                  ("delete", ("delete", "backspace")),
                                                  ("arrow", ("arrowup", "arrowdown", "arrowleft", "arrowright", "home", "end")))
                         if any(k.lower() in names for k in keys)),
                        "char" if any(k.lower() not in QUIET_KEYS for k in keys) else None)
            risk = kind and await p.evaluate(KEY_RISK_JS, [f"press {chord}", kind, len(keys) == 1])
            if isinstance(risk, dict):  # a button with no name, drawn as a picture: its looks decide, as a click's
                why = icon_risk(await self.read_icon(risk["x"], risk["y"] + BAR), risk["rowed"])
                risk = why and f'press {chord} to click the icon with no name{risk["row"]}, {why}'
            if risk and risk != allow:
                raise NeedsOK(risk)
            for k in keys:
                self._expect("keydown", keys=("Enter",) if k in ("\n", "\r") else (k,))
            await p.keyboard.press(chord)
            return f"pressed {chord}"
        if cmd.verb == "scroll":
            x, y = (round(cmd.x), round(cmd.y - BAR)) if cmd.ref is not None else (W // 2, H // 2)
            await self._move(x, y)
            if cmd.expect:
                since = cmd.frame_ts - SHIFT_MARGIN_S if cmd.frame_ts else None
                self._still_there(await self._hit(x, y, since), cmd, x, y, since)
            self._expect("wheel", (x, y))
            await p.mouse.wheel(0, (1 if cmd.text == "down" else -1) * 500 * cmd.amount)
            return f"scrolled {cmd.text} {cmd.amount:g}"
        if cmd.verb == "open":
            try:
                await p.goto(cmd.target, wait_until="commit", timeout=15000)
            except asyncio.CancelledError:  # stopped by the user: the browser would keep loading
                await self._cdp.send("Page.stopLoading")
                raise
            return f"opened {cmd.target}"
        if cmd.verb == "back":
            await p.go_back(wait_until="commit", timeout=10000)
            return "went back"
        if cmd.verb == "forward":
            await p.go_forward(wait_until="commit", timeout=10000)
            return "went forward"
        if cmd.verb == "wait":
            await asyncio.sleep(cmd.amount / 1000)
            return f"waited {cmd.amount:g} ms"
        raise ValueError(f"unsupported {cmd.verb}")

    async def read_icon(self, x: float, y: float) -> str | None:
        """What a vision model reads the icon at a frame point as; the computer sets it (sky/client.py)."""
        return None

    def held(self, node, xy: tuple[float, float]) -> None:
        """Raises NeedsOK where a click on node at frame point xy is a step held for the user's yes; the computer sets it."""

    async def _look(self, x: int, y: int) -> str | None:
        """What the pointer is on, read from a picture taken now: a trash icon that shows only while its row is
        hovered was read from a frame before the hover ("text selection", and Mom's email went, verify7)."""
        with contextlib.suppress(Exception):  # page mid-navigation: the newest frame it is
            await self.page.evaluate(LOOK_JS)
            self._set_page((await self._cdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": 90}))["data"])
            await self._emit()
        return await self.read_icon(x, y + BAR)

    async def suggests(self) -> str | None:
        return await self.page.evaluate(SUGGESTS_JS)

    async def elements(self) -> list[dict]:
        return [{**e, "box": (e["box"][0], e["box"][1] + BAR, *e["box"][2:])} for e in await self.page.evaluate(ELEMENTS_JS)]

    async def state(self) -> dict:
        info = await self.page.evaluate(
            """() => ({title: document.title, scroll_y: scrollY, submitted: !!window.__skySubmitted,
                 fields: Object.fromEntries([...document.querySelectorAll('input,textarea,select')]
                   .filter(e => e.name || e.id).map(e => [e.name || e.id, e.type === 'checkbox' ? e.checked : e.value]))})"""
        )
        return {"url": self.page.url, **info}

    async def show(self, items: list[dict], line: dict | None) -> None:
        """What Sky drew (sky/marks.py) and its line, in a layer over the page that clicks go through; a new page
        gets them as it loads."""
        self.marks = {"strokes": strokes(items, (W, H + BAR), top=BAR), "caption": line and {"text": line["text"], **line["style"]}}
        await self.page.evaluate(PAGE_JS, self.marks)

    async def simulate_user_input(self, kind: str = "input") -> None:
        """Test hook: a real-looking user event from outside any agent command."""
        if kind == "stop":
            await self.page.keyboard.press("Escape")
            await self.page.keyboard.press("Escape")
        else:
            await self.page.mouse.move(100, 300)
            await self.page.mouse.move(140, 330)

    async def close(self) -> None:
        self._closing = True
        for t in self._tasks:
            t.cancel()
        await self._ctx.close()
        await self._browser.close()
        await self._pw.stop()
