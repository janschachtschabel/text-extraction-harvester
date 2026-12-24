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

// Ask before a form with data-confirm-title is sent. The document listens, since the live parts
// bring new forms.
const dialog = document.getElementById("confirm");
let waiting = null;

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
    form.submit(); // sends no "submit" event, so it does not ask again
  }
});

// The exact time behind "2 minutes ago", in the reader's time zone.
function localTimes(root) {
  for (const time of root.querySelectorAll("time[datetime]")) {
    time.title = new Date(time.dateTime).toLocaleString(document.documentElement.lang);
  }
}
localTimes(document);

// Live parts: htmx loads them again every few seconds. An answer that would disturb is dropped;
// the next one brings the same news.
const lastAnswers = new WeakMap();
const seen = new WeakMap(); // what the reader had before
const finished = new Set();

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

function inUse(part) {
  const selection = getSelection();
  return (
    waiting !== null || // its form is in this part
    part.matches(":active") || // a button is being pressed
    (!selection.isCollapsed && selection.containsNode(part, true))
  );
}

document.addEventListener("htmx:beforeRequest", (event) => {
  if (event.target.matches("[data-live]") && document.hidden) {
    event.preventDefault();
  }
});

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    for (const part of document.querySelectorAll("[data-live]")) {
      part.dispatchEvent(new Event("refresh"));
    }
  }
});

document.addEventListener("htmx:beforeSwap", (event) => {
  const part = event.detail.target;
  if (!part.matches("[data-live]") || !event.detail.shouldSwap) {
    return;
  }
  const answer = event.detail.serverResponse;
  if (lastAnswers.get(part) === answer || inUse(part)) {
    event.detail.shouldSwap = false;
    return;
  }
  lastAnswers.set(part, answer);
  const open = [...part.querySelectorAll("details[open]")].map((one) => one.id);
  const { bottom, height } = part.getBoundingClientRect();
  seen.set(part, {
    open,
    focused: part.contains(document.activeElement),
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
  const { open, focused, scroll, above } = seen.get(part);
  for (const id of open) {
    const details = document.getElementById(id);
    if (details) {
      details.open = true;
    }
  }
  // htmx has given the focus back by id; what had it may be gone or may have been folded away.
  if (focused && !part.contains(document.activeElement)) {
    part.focus({ preventScroll: true });
  }
  // The reader's place stays, also when the part is above it and has another height now.
  scrollTo(scrollX, scroll + (above === null ? 0 : part.getBoundingClientRect().height - above));
  localTimes(part);
  const news = newlyFinished(part);
  if (news.length) {
    document.getElementById("live-status").textContent = news.join(" ");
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
