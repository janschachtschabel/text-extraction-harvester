// Extras. Every page works without them.
"use strict";

// Copy the start password. Over plain HTTP by IP address browsers have no navigator.clipboard,
// so the text is selected and copied the old way there.
async function copyText(source) {
  if (navigator.clipboard) {
    try {
      await navigator.clipboard.writeText(source.textContent);
      return true;
    } catch {
      // Not allowed: try the other way.
    }
  }
  getSelection().selectAllChildren(source);
  return document.execCommand("copy");
}

for (const button of document.querySelectorAll("button[data-copy]")) {
  button.hidden = false;
  button.addEventListener("click", async () => {
    const copied = await copyText(document.getElementById(button.dataset.copy));
    button.textContent = copied ? button.dataset.copied : button.dataset.failed;
    document.getElementById("copy-status").textContent = button.textContent;
  });
}

// What only a browser without a script needs. (`noscript` stays empty where a browser that knows
// scripts has them switched off for the page.)
for (const part of document.querySelectorAll("[data-without-script]")) {
  part.hidden = true;
}

// Ask before a form with data-confirm-title is sent. The document listens, since the live parts
// bring new forms.
const dialog = document.getElementById("confirm");
let waiting = null;
let dropsUnsaved = false; // what is typed belongs to what is being deleted

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (!dialog || form.dataset.confirmTitle === undefined) {
    return;
  }
  event.preventDefault();
  waiting = form;
  document.getElementById("confirm-title").textContent = form.dataset.confirmTitle;
  document.getElementById("confirm-text").textContent = form.dataset.confirmText;
  document.getElementById("confirm-yes").textContent = form.dataset.confirmYes;
  const { confirmBox } = form.dataset; // a second question, with a box
  const box = document.getElementById("confirm-box");
  box.parentElement.hidden = confirmBox === undefined;
  box.checked = true;
  box.labels[0].textContent = confirmBox ?? "";
  dialog.returnValue = "no"; // what the Escape key means
  dialog.showModal();
});

dialog?.addEventListener("close", () => {
  const form = waiting;
  waiting = null;
  if (dialog.returnValue === "yes") {
    if (form.elements.sure) {
      form.elements.sure.value = "yes";
    }
    if (form.elements.stop_jobs) {
      form.elements.stop_jobs.value = document.getElementById("confirm-box").checked ? "yes" : "no";
    }
    dropsUnsaved = form.dataset.dropsUnsaved !== undefined;
    form.submit(); // sends no "submit" event, so it does not ask again
  }
});

// The second one of two clicks sends nothing. After some seconds a form works again, for whoever
// has stopped the page from loading.
document.addEventListener("submit", (event) => {
  const form = event.target;
  if (event.defaultPrevented || form.method !== "post") {
    return;
  }
  if (form.dataset.sent !== undefined) {
    event.preventDefault();
    return;
  }
  form.dataset.sent = "";
  setTimeout(() => delete form.dataset.sent, 10_000);
});

// Say at once that a file is too large: the server cuts such an upload off, and then many browsers
// show only an error of their own.
document.addEventListener("change", (event) => {
  const field = event.target;
  if (field.dataset?.mostBytes) {
    const tooLarge = field.files[0]?.size > Number(field.dataset.mostBytes);
    field.setCustomValidity(tooLarge ? field.dataset.tooLarge : "");
    field.reportValidity();
  }
});

// The exact time behind "2 minutes ago", in the reader's time zone.
function localTimes(root) {
  for (const time of root.querySelectorAll("time[datetime]")) {
    time.title = new Date(time.dateTime).toLocaleString(document.documentElement.lang);
  }
}
localTimes(document);

// Live parts ([data-live]): htmx loads them again every few seconds, by themselves or by an element
// in them ([data-poll]) that is there only as long as something changes. Such an answer is dropped
// when it would disturb; the next one brings the same news. The answer to a click never is.
const lastAnswers = new WeakMap();
const seen = new WeakMap(); // what the reader had before
const finished = new Set();
const ASKING = "[data-live], [data-poll]";

function newlyFinished(root) {
  const news = [];
  for (const run of root.querySelectorAll("[data-finished]")) {
    if (!finished.has(run.id)) {
      finished.add(run.id);
      news.push(run.dataset.finished);
    }
  }
  return news;
}
newlyFinished(document);

// What somebody has typed or ticked and not sent yet ([data-keep]) stays when a live part is
// loaded again, but not in a form ([data-clears]) that has just sent it.
function unsent(part, asking) {
  const sent = asking.matches("[data-clears]") ? asking : null;
  return [...part.querySelectorAll("[data-keep]")]
    .filter((one) => !sent?.contains(one))
    .filter((one) => one.value !== one.defaultValue || one.checked !== one.defaultChecked)
    .map(({ id, value, checked }) => ({ id, value, checked }));
}

function inUse(part) {
  const selection = getSelection();
  return (
    waiting !== null || // its form is in this part
    (document.activeElement.matches("input[data-keep]") && part.contains(document.activeElement)) ||
    part.matches(":active") || // a button is being pressed
    [...part.querySelectorAll("input[type=search], .jump input, .raise input")].some(
      (one) => one === document.activeElement || one.value !== one.defaultValue,
    ) ||
    part.contains(document.activeElement?.closest("select")) ||
    (!selection.isCollapsed && selection.containsNode(part, true))
  );
}

document.addEventListener("htmx:beforeRequest", (event) => {
  // Beside the chat the pages are not shown on a narrow screen.
  const beside = event.target.closest("[data-beside]");
  const isUnseen = document.hidden || beside?.getClientRects().length === 0;
  if (event.target.matches(ASKING) && isUnseen) {
    event.preventDefault();
  }
});

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    for (const part of document.querySelectorAll(ASKING)) {
      part.dispatchEvent(new Event("refresh"));
    }
  }
});

// Another list of pages is a step to go back to. Its address is all that is kept of it: the server
// makes the page again.
const address = () => location.pathname + location.search;
let shownAt = address();
let isLeaving = false;

addEventListener("popstate", () => {
  if (isLeaving || address() !== shownAt) { // else only another place on the same page
    if (holdsBack(address())) {
      return;
    }
    isLeaving = true;
    location.reload();
  }
});

// Somebody was quicker with a second step than this script, and the page is that of the first one.
const [loaded] = performance.getEntriesByType("navigation");
if (loaded?.type === "reload" && history.state !== "again") {
  const { pathname, search } = new URL(loaded.name);
  if (pathname + search !== shownAt) {
    isLeaving = true;
    history.replaceState("again", ""); // once is enough, whatever a browser says of the address
    location.reload();
  }
}

document.addEventListener("htmx:beforeSwap", (event) => {
  const part = event.detail.target;
  if (!part.matches("[data-live]") || !event.detail.shouldSwap) {
    return;
  }
  if (isLeaving) {
    event.detail.shouldSwap = false; // it belongs to the page before
    return;
  }
  const answer = event.detail.serverResponse;
  const asking = event.detail.requestConfig.elt;
  if (asking.matches(ASKING) && (lastAnswers.get(part) === answer || inUse(part))) {
    event.detail.shouldSwap = false;
    return;
  }
  lastAnswers.set(part, answer);
  const open = [...part.querySelectorAll("details[open]")].map((one) => one.id);
  const { bottom, height } = part.getBoundingClientRect();
  seen.set(part, {
    open,
    typed: unsent(part, asking),
    reveal: asking.dataset.reveal, // what a link in it is about
    scrolled: [part, ...part.querySelectorAll("[data-keep-scroll]")]
      .filter((one) => one.matches("[data-keep-scroll]"))
      .map((one) => [one.id, one.scrollTop, one.dataset.shows]),
    focused: part.contains(document.activeElement) ? document.activeElement.id : null,
    next: asking.dataset.focus, // where the focus goes when what had it is gone
    scroll: scrollY,
    above: bottom <= 0 ? height : null,
  });
});

document.addEventListener("htmx:afterSwap", (event) => {
  const part = event.detail.target;
  if (!part.matches("[data-live]")) {
    return;
  }
  if (event.detail.xhr.status === 286) {
    part.removeAttribute("data-live"); // the first run: from now on its new content is live
  }
  const { open, typed, reveal, scrolled, focused, next, scroll, above } = seen.get(part);
  for (const id of open) {
    const details = document.getElementById(id);
    if (details) {
      details.open = true;
    }
  }
  for (const { id, value, checked } of typed) {
    const field = document.getElementById(id);
    if (field) {
      Object.assign(field, { value, checked });
    }
  }
  // htmx gives the focus back by id, but not to what was folded away until now.
  if (focused !== null && !part.contains(document.activeElement)) {
    const place = document.getElementById(focused) ?? document.getElementById(next);
    place?.focus({ preventScroll: true });
    if (!part.contains(document.activeElement)) {
      part.focus({ preventScroll: true }); // what had it is gone
    }
  }
  // The reader's place stays, also when the part is above it and has another height now.
  scrollTo(scrollX, scroll + (above === null ? 0 : part.getBoundingClientRect().height - above));
  for (const [id, top, shows] of scrolled) {
    const box = document.getElementById(id);
    if (box && box.dataset.shows === shows) { // other rows begin at the top
      box.scrollTop = top;
    }
  }
  const shown = document.getElementById(reveal);
  if (shown) {
    const { top } = shown.getBoundingClientRect();
    if (top < 0 || top > innerHeight - 200) {
      shown.scrollIntoView();
    }
  }
  const path = part.querySelector("#view-path");
  if (path && !part.matches("[data-beside]")) {
    // So that a reload shows the same. A refresh or a tick is no step.
    const { elt, path: asked } = event.detail.requestConfig;
    const isView = asked.endsWith("/view") || elt.matches("[data-step]");
    const isStep = isView && !elt.matches(ASKING) && path.value !== shownAt;
    history[isStep ? "pushState" : "replaceState"](null, "", path.value);
    shownAt = address();
  }
  localTimes(part);
  const news = newlyFinished(part);
  if (news.length) {
    document.getElementById("live-status").textContent = news.join(" ");
  }
});

// A branch of the tree that was open, but whose rows are not there yet, asks for them again. Only
// now does htmx know the new elements.
document.addEventListener("htmx:afterSettle", (event) => {
  if (event.detail.target.matches("[data-live]")) {
    for (const branch of event.detail.target.querySelectorAll("details[open][hx-get]")) {
      branch.dispatchEvent(new Event("toggle"));
    }
  }
});

// The editor of a metadata set. What somebody has typed in a form with [data-guard] never goes
// without a question: of this page for another field, of the browser for another page.
const unsaved = document.getElementById("unsaved");
let next = null; // what the reader wants to do then
let isSaving = false; // and first the field is saved

function isChanged(field) {
  if (field.matches("select")) {
    const first = [...field.options].findIndex((one) => one.defaultSelected);
    return field.selectedIndex !== Math.max(first, 0);
  }
  return field.value !== field.defaultValue || field.checked !== field.defaultChecked;
}

function isUnsaved(form) {
  const fields = form.querySelectorAll("input:not([type=hidden]), select, textarea");
  return form.dataset.unsaved !== undefined || [...fields].some(isChanged);
}

function asksFirst(action) {
  const form = document.getElementById("field-form");
  if (!unsaved || !form || !isUnsaved(form)) {
    return false;
  }
  next = action;
  unsaved.returnValue = "stay"; // what the Escape key means
  unsaved.showModal();
  return true;
}

// A step back that would drop something is taken back until the reader has decided.
function holdsBack(wanted) {
  const go = () => {
    dropsUnsaved = true;
    location.assign(wanted);
  };
  const isHeld = asksFirst({ now: go, afterSaving: go });
  if (isHeld) {
    history.pushState(null, "", shownAt);
  }
  return isHeld;
}

document.addEventListener("htmx:confirm", (event) => {
  const { elt, target, issueRequest } = event.detail;
  if (target?.id !== "set-editor" || elt.id === "field-form") {
    return;
  }
  const again = () => {
    const one = document.getElementById(elt.id); // the page has a new one by then
    if (one?.matches("form")) {
      one.requestSubmit();
    } else {
      one?.click();
    }
  };
  if (asksFirst({ now: () => issueRequest(true), afterSaving: again })) {
    event.preventDefault();
  }
});

unsaved?.addEventListener("close", () => {
  if (unsaved.returnValue === "drop") {
    next.now();
  } else if (unsaved.returnValue === "save") {
    isSaving = true;
    document.getElementById("field-form").requestSubmit();
  }
});

for (const kind of ["htmx:sendError", "htmx:timeout", "htmx:responseError"]) {
  document.addEventListener(kind, () => {
    isSaving = false;
  });
}

addEventListener("beforeunload", (event) => {
  if (!dropsUnsaved && [...document.querySelectorAll("form[data-guard]")].some(isUnsaved)) {
    event.preventDefault();
    setTimeout(() => {
      isLeaving = false; // whoever is still here has stayed
    });
  }
});

document.addEventListener("input", (event) => {
  event.target.closest("form[data-guard]")?.querySelector(".saved")?.remove();
});

// The chosen field is in sight in its list, which scrolls by itself.
function showCurrentField() {
  const box = document.getElementById("live-fields");
  const row = box?.querySelector(".is-current");
  if (!row?.getClientRects().length || box.scrollHeight <= box.clientHeight) {
    return;
  }
  const [view, place] = [box.getBoundingClientRect(), row.getBoundingClientRect()];
  if (place.top < view.top || place.bottom > view.bottom) {
    box.scrollTop += place.top - view.top - (view.height - place.height) / 2;
  }
}
showCurrentField();

document.addEventListener("htmx:afterSettle", (event) => {
  if (event.detail.target.id !== "set-editor") {
    return;
  }
  if (event.detail.requestConfig.elt.matches("[data-step]")) {
    showCurrentField();
  }
  const said = document.getElementById("saved")?.textContent ?? "";
  document.getElementById("editor-status").textContent = said;
  if (isSaving) {
    isSaving = false;
    if (said) { // else there was a mistake, which is on the page now
      next.afterSaving();
    }
  }
});

// Say so when the figures are old because the harvester does not answer.
for (const kind of [
  "htmx:sendError",
  "htmx:timeout",
  "htmx:responseError",
  "htmx:afterOnLoad",
]) {
  document.addEventListener(kind, (event) => {
    const old = kind !== "htmx:afterOnLoad" || event.detail.xhr.status >= 400;
    for (const notice of document.querySelectorAll("[data-stale]")) {
      notice.hidden = !old;
    }
  });
}

// The chat. Its field stands outside of the parts that are loaded again.
const chatField = document.getElementById("chat-text");
const chatBox = document.getElementById("chat-scroll");
const chatForm = document.getElementById("chat-form");

chatField?.addEventListener("keydown", (event) => {
  // Enter also ends the choice of a sign, as in Japanese.
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    chatForm.requestSubmit();
  }
});

// The beginning of a sentence that the reader completes.
for (const link of document.querySelectorAll("[data-fill]")) {
  link.addEventListener("click", (event) => {
    event.preventDefault();
    chatField.value = link.dataset.fill;
    chatField.focus();
    chatField.setSelectionRange(chatField.value.length, chatField.value.length);
  });
}
if (chatField?.defaultValue) {
  chatField.focus();
  chatField.setSelectionRange(chatField.value.length, chatField.value.length);
}

// What was sent goes; what somebody has written since then stays.
let chatSent = null;
chatForm?.addEventListener("htmx:beforeRequest", () => {
  chatSent = chatField.value;
});
chatForm?.addEventListener("chat-sent", () => {
  if (chatField.value === chatSent) {
    chatField.value = "";
  }
});

// On a wide screen the messages scroll in their box, on a narrow one with the page.
function chatView() {
  const box = chatBox.getBoundingClientRect();
  if (getComputedStyle(chatBox).overflowY === "auto") {
    return { top: box.top, bottom: box.bottom, scroller: chatBox };
  }
  const end = document.getElementById("chat-end").getBoundingClientRect();
  return { top: 0, bottom: chatForm ? end.top : innerHeight, scroller: window };
}

function chatEnd() {
  const { scroller, bottom } = chatView();
  scroller.scrollBy(0, chatBox.firstElementChild.getBoundingClientRect().bottom - bottom);
}

// A card that waits for its button and does not fit is read from its beginning.
function chatOpenCard() {
  const messages = [...chatBox.querySelectorAll(".message")];
  const card = messages.findLast((one) => one.matches(".message-card, .message-user"));
  if (card?.querySelector(".proposal-end, .proposal-buttons")) {
    const { top, scroller } = chatView();
    scroller.scrollBy(0, Math.min(0, card.getBoundingClientRect().top - top - 8));
  }
}

if (chatBox) {
  if (chatForm) {
    chatEnd();
    chatOpenCard();
  }

  let wasAtEnd = false;
  let follows = false; // who has confirmed a card waits for what comes of it
  chatBox.addEventListener("htmx:beforeRequest", (event) => {
    follows ||= event.detail.requestConfig.path.endsWith("/confirm");
  });
  const known = () => new Set([...chatBox.querySelectorAll(".message")].map((one) => one.id));
  let before = known();
  document.addEventListener("htmx:beforeSwap", (event) => {
    if (event.detail.target.id === "chat-now") {
      const end = chatBox.firstElementChild.getBoundingClientRect().bottom;
      wasAtEnd = end <= chatView().bottom + 80;
      before = known();
    }
  });

  // Two answers can bring the same message, as when a card is confirmed while the page asks.
  document.addEventListener("htmx:oobBeforeSwap", (event) => {
    if (event.detail.target.id === "chat-messages") {
      for (const message of event.detail.fragment.querySelectorAll(".message")) {
        if (document.getElementById(message.id)) {
          message.remove();
        }
      }
    }
  });

  // The reader sees where the news begin, but only when the end was in sight before, or after a
  // card was confirmed further up. Not after the swap, when each new element has the place of the
  // page restored once more.
  document.addEventListener("htmx:afterSettle", (event) => {
    if (event.detail.target.id !== "chat-now") {
      return;
    }
    const fresh = [...chatBox.querySelectorAll(".message")].find((one) => !before.has(one.id));
    if (!fresh) {
      return;
    }
    before = known();
    if (fresh.matches(".message-user")) {
      chatEnd();
    } else if (wasAtEnd || follows) {
      follows = false;
      const { top, bottom, scroller } = chatView();
      const end = chatBox.firstElementChild.getBoundingClientRect().bottom - bottom;
      const start = fresh.getBoundingClientRect().top - top - 8;
      scroller.scrollBy(0, Math.min(end, start));
    }
  });

  // Older messages come above what the reader sees, which stays where it is.
  let mark = null;
  document.addEventListener("htmx:beforeSwap", (event) => {
    if (event.detail.target.id === "chat-older") {
      const message = event.detail.target.nextElementSibling;
      mark = { message, top: message?.getBoundingClientRect().top };
    }
  });
  document.addEventListener("htmx:afterSwap", (event) => {
    if (event.detail.target.id === "chat-older" && mark?.message) {
      const { scroller } = chatView();
      scroller.scrollBy(0, mark.message.getBoundingClientRect().top - mark.top);
    }
  });
  document.addEventListener("htmx:afterSettle", (event) => {
    if (event.detail.target.id === "chat-older" && document.activeElement === document.body) {
      chatBox.focus({ preventScroll: true }); // the button is gone: there is nothing older
    }
  });
}
