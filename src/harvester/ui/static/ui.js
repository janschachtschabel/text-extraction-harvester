// Extras. Every page works without them.
"use strict";

// What only a browser without a script needs ([data-without-script]) goes, also in parts that come
// later. (`noscript` stays empty where a browser that knows scripts has them switched off for the
// page.)
document.documentElement.classList.add("has-script");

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

document.addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-copy]");
  if (button) {
    const copied = await copyText(document.getElementById(button.dataset.copy));
    button.textContent = copied ? button.dataset.copied : button.dataset.failed;
    document.getElementById("copy-status").textContent = button.textContent;
  }
});

// What each new part of a page needs: the page itself, the chat, or another page beside the chat.
function prepare(root) {
  for (const button of root.querySelectorAll("button[data-copy]")) {
    button.hidden = false;
  }
  localTimes(root);
  newlyFinished(root); // that is no news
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
    if (form.matches("[hx-trigger=confirmed]")) {
      htmx.trigger(form, "confirmed"); // the page stays
      return;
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
    const size = [...field.files].reduce((sum, one) => sum + one.size, 0);
    const tooLarge = size > Number(field.dataset.mostBytes);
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
prepare(document);

// What somebody has typed or ticked and not sent yet ([data-keep]) stays when a live part is
// loaded again, but not in a form ([data-clears]) that has just sent it. An entry of a list and a
// group also keep the mark of what the reader has seen, so that nobody else's change goes unnoticed.
const seenMark = (field) => field.closest(".entry-rows > li, .group-form")?.querySelector("[name=seen]");
function unsent(part, asking) {
  const sent = asking.matches("[data-clears]") ? asking : null;
  return [...part.querySelectorAll("[data-keep]")]
    .filter((one) => !sent?.contains(one))
    .filter((one) => isChanged(one) || one.closest("li[data-unsaved]")) // refused by the server
    .map((one) => ({
      id: one.id,
      free: freeLine(one),
      value: one.value,
      checked: one.checked,
      mark: seenMark(one)?.value,
    }));
}

// The same input in the line for a field without a group, for when the group is gone.
function freeLine(field) {
  const group = field.closest(".new-field")?.elements.group.value;
  return group ? field.id.replace(`-${group}-`, "-") : null;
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
  // In a narrow window the page of a chat does not show what stands beside it.
  const part = event.target.closest("main > *");
  const isUnseen = document.hidden || part?.getClientRects().length === 0;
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
// The page after a form that was refused has the address of the form, and says its own.
const pageAddress = () => document.getElementById("main")?.dataset.address ?? address();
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

// The same button in the rows after this one, then in those before it: whoever deletes one job may
// go on with the next one.
function sameInOtherRows(part) {
  const button = document.activeElement?.closest(".job-remove button");
  if (!button || !part.contains(button)) {
    return [];
  }
  const all = [...part.querySelectorAll(".job-remove button")].map((one) => one.id);
  const at = all.indexOf(button.id);
  return [...all.slice(at + 1), ...all.slice(0, at).reverse()];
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
    // Whoever adds one field may go on with the next one.
    focused: part.contains(document.activeElement)
      ? (asking.matches(".new-field") ? `${asking.id}-label` : document.activeElement.id)
      : null,
    tab: part.querySelector("[name=field_tab]:checked")?.id,
    next: [asking.dataset.focus, ...sameInOtherRows(part)], // for the focus when what had it is gone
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
  const { open, tab, typed, reveal, scrolled, focused, next, scroll, above } = seen.get(part);
  for (const id of open) {
    const details = document.getElementById(id);
    if (details) {
      details.open = true;
    }
  }
  // The same part of the settings, also of another field, unless the answer is about one of them.
  const samePart = document.getElementById(tab);
  if (samePart && !samePart.closest("[data-tab]")) {
    samePart.checked = true;
  }
  for (const { id, free, value, checked, mark } of typed) {
    let field = document.getElementById(id);
    if (!field && free) {
      field = document.getElementById(free);
      if (!field || isChanged(field)) {
        continue; // something else is typed there
      }
      field.closest("details").open = true;
    }
    if (field) {
      Object.assign(field, { value, checked });
      if (mark !== undefined && seenMark(field)) {
        seenMark(field).value = mark;
      }
    }
  }
  // htmx gives the focus back by id, but not to what was folded away until now.
  if (focused !== null && !part.contains(document.activeElement)) {
    const place = [focused, ...next].map((id) => document.getElementById(id)).find((one) => one);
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
  if (path) {
    // So that a reload shows the same. A refresh or a tick is no step.
    const { elt, path: asked } = event.detail.requestConfig;
    const isView = asked.endsWith("/view") || elt.matches("[data-step]");
    const isStep = isView && !elt.matches(ASKING) && path.value !== shownAt;
    if (isStep || !location.pathname.startsWith("/chats/")) { // where the pages are beside it
      history[isStep ? "pushState" : "replaceState"](null, "", path.value);
      delete document.getElementById("main").dataset.address;
      shownAt = address();
    }
  }
  localTimes(part);
  const news = newlyFinished(part);
  if (news.length) {
    const status = document.getElementById(part.closest(".chat-body") ? "chat-status" : "live-status");
    status.textContent = news.join(" ");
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
const unsavedDialog = () => document.getElementById("unsaved"); // only that page has it
let next = null; // what the reader wants to do then
let isSaving = false; // and first everything is saved
// The forms of the field and of its list. The answer to the first one has the others anew, so it is
// saved last; and so are more entries, whose answer shows the end of the list.
const guarded = () => ["list-form", "list-add", "field-form"].map((id) => document.getElementById(id));
const unsavedForm = () => guarded().find((one) => one && isUnsaved(one));

function isChanged(field) {
  if (field.matches("select")) {
    const first = [...field.options].findIndex((one) => one.defaultSelected);
    return field.selectedIndex !== Math.max(first, 0);
  }
  return field.value !== field.defaultValue || field.checked !== field.defaultChecked;
}

function isUnsaved(form) {
  const fields = form.querySelectorAll("input:not([type=hidden], [type=search]), select, textarea");
  return form.dataset.unsaved !== undefined || [...fields].some(isChanged);
}

function save(form) {
  isSaving = form.reportValidity();
  if (isSaving) {
    form.requestSubmit();
  }
}

function asksFirst(action) {
  const unsaved = unsavedDialog();
  if (!unsaved || !unsavedForm()) {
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
  if (["list-add", "field-form"].includes(elt.id)) {
    const first = unsavedForm();
    if (first && guarded().indexOf(first) < guarded().indexOf(elt)) {
      event.preventDefault();
      if (!isSaving) {
        next = { afterSaving: () => {}, last: elt.id }; // what is behind it was not meant
      }
      save(first);
    }
    return;
  }
  if (target?.id !== "set-editor" || elt.dataset.dropsUnsaved !== undefined) {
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

// An extension opens in the list alone, and the forms beside that do not know it.
document.addEventListener("htmx:configRequest", (event) => {
  const { elt, formData } = event.detail;
  const open = document.querySelector("#change [name=open]");
  if (open && elt.closest("#set-editor") && formData.has("open")) {
    formData.set("open", open.value);
  }
});

// Whatever is pressed in a list while an answer is on its way waits for that, which has the button
// anew: htmx would forget it together with the old one.
const pressed = [];
const isAnswering = () => document.querySelector("#set-editor .htmx-request") !== null;
let isNextPressed = false;

document.addEventListener("htmx:confirm", (event) => {
  const { elt, triggeringEvent } = event.detail;
  const isInList = elt.closest("#set-editor [data-live]") && ["submit", "click"].includes(triggeringEvent?.type);
  if (event.defaultPrevented || !isInList || isNextPressed || !(pressed.length || isAnswering())) {
    return;
  }
  event.preventDefault();
  if (elt.matches("form") && !triggeringEvent.submitter?.id) { // the Enter key, or a dropped field
    const { take, before, group } = elt.elements;
    pressed.push({ form: elt.id, dropped: take?.value ? [take.value, before.value, group.value] : null });
  } else {
    pressed.push({ button: (triggeringEvent.submitter ?? elt).id });
  }
});

function pressNext() {
  if (!pressed.length || isAnswering()) {
    return;
  }
  const { button, form, dropped } = pressed.shift();
  isNextPressed = true;
  if (button) {
    document.getElementById(button)?.click();
  } else if (dropped) {
    drop(document.getElementById(form), dropped);
  } else {
    document.getElementById(form)?.requestSubmit();
  }
  isNextPressed = false;
  if (!isAnswering()) {
    pressNext(); // that button is gone
  }
}
document.addEventListener("htmx:afterRequest", () => setTimeout(pressNext));

document.addEventListener("close", (event) => {
  const unsaved = event.target;
  if (unsaved.id !== "unsaved") {
    return;
  }
  if (unsaved.returnValue === "drop") {
    next.now();
  } else if (unsaved.returnValue === "save") {
    save(unsavedForm());
  }
}, true); // this event does not bubble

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

// Beside the button that saves a field and its list stands whether there is something to save.
function sayUnsaved() {
  const note = document.getElementById("not-saved");
  if (note) {
    note.hidden = !unsavedForm();
    if (!note.hidden) {
      document.getElementById("saved")?.remove();
    }
  }
}
document.addEventListener("input", sayUnsaved);
document.addEventListener("htmx:afterSettle", sayUnsaved);
sayUnsaved();

// What somebody opens in the list of fields is in sight, also at its end, and ready to type in.
document.addEventListener("toggle", (event) => {
  const { target } = event;
  const isOpened = target.open && target.contains(document.activeElement); // not by a new answer
  if (isOpened && target.matches(".group-edit, .group-new, .field-new")) {
    target.scrollIntoView({ block: "nearest" });
    target.querySelector("input:not([type=hidden])").focus({ preventScroll: true });
  }
}, true); // this event does not bubble

// A field is dragged by its grip to another place among its own kind. The form of the buttons in
// the rows says where it was dropped.
let dragged = null;
const DROPS = ["drop-before", "drop-after"];
function clearDrops() {
  for (const one of document.querySelectorAll(".drop-before, .drop-after")) {
    one.classList.remove(...DROPS);
  }
}
function drop(form, [take, before, group]) {
  const fill = (...values) => ["take", "before", "group"].forEach((name, at) => {
    form.elements[name].value = values[at];
  });
  if (form) {
    fill(take, before, group);
    form.requestSubmit();
    fill("", "", "");
  }
}
// The group below the mouse, the row there, and whether the lower half of it.
function dropAt(event) {
  const group = event.target.closest?.(".field-group");
  if (!dragged || group?.dataset.parent !== dragged.closest(".field-group").dataset.parent) {
    return null;
  }
  const row = event.target.closest(".field-row") ?? [...group.querySelectorAll(".field-row")].at(-1);
  const place = row?.getBoundingClientRect();
  return { group, row, isAfter: !row?.contains(event.target) || event.clientY > place.top + place.height / 2 };
}
document.addEventListener("dragstart", (event) => {
  const row = event.target.closest?.(".grip")?.closest(".field-row");
  if (row) {
    dragged = row;
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", row.querySelector(".field-name").textContent);
    event.dataTransfer.setDragImage(row, 10, 20);
    row.classList.add("is-dragged");
  }
});
document.addEventListener("dragover", (event) => {
  const place = dropAt(event);
  clearDrops();
  if (place) {
    event.preventDefault();
    (place.row ?? place.group).classList.add(DROPS[Number(place.isAfter)]);
  }
});
document.addEventListener("drop", (event) => {
  const place = dropAt(event);
  if (!place) {
    return;
  }
  event.preventDefault();
  const { group, row, isAfter } = place;
  const before = isAfter ? row?.nextElementSibling : row;
  const form = document.getElementById(dragged.querySelector(".tick").getAttribute("form"));
  if (before !== dragged && !(isAfter && row === dragged)) {
    drop(form, [dragged.dataset.at, before?.dataset.at ?? "", group.dataset.group]);
  }
});
document.addEventListener("dragend", () => {
  dragged?.classList.remove("is-dragged");
  dragged = null;
  clearDrops();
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
document.querySelector("[data-select]")?.select(); // the name of a copy, to be typed over

// A menu below its button goes as soon as something else is meant. The address of the files opens
// theirs.
const MENUS = ".drop-menu[open]";
function closeMenus(besides) {
  for (const menu of document.querySelectorAll(MENUS)) {
    if (!menu.contains(besides)) {
      menu.open = false;
    }
  }
}
document.addEventListener("click", (event) => closeMenus(event.target));
document.addEventListener("keydown", (event) => {
  const menu = event.key === "Escape" && event.target.closest?.(MENUS);
  if (menu) {
    menu.open = false;
    menu.querySelector("summary").focus();
  }
});
function openFiles() {
  const files = location.hash === "#files" && document.getElementById("files");
  if (files) {
    files.open = true;
  }
}
openFiles();
addEventListener("hashchange", openFiles);

const rowsSaid = () => document.getElementById("rows-said")?.textContent ?? "";
document.addEventListener("htmx:afterSettle", (event) => {
  const { id } = event.detail.target;
  if (document.getElementById("rows-said") && (id === "live-fields" || id === "live-parts")) {
    const said = id === "live-fields" ? rowsSaid() : document.getElementById("parts-said").textContent;
    document.getElementById("editor-status").textContent = said;
    const { elt } = event.detail.requestConfig;
    if (elt.matches(".group-new form") && !document.querySelector("#live-fields > .notice-error")) {
      elt.reset();
      elt.parentElement.open = false;
      // A new group is there for new fields.
      const line = [...document.querySelectorAll(".field-group:has(> .group-empty) > .field-new")].at(-1);
      if (line) {
        line.open = true; // this event may come twice
        line.scrollIntoView({ block: "nearest" });
        line.querySelector("input:not([type=hidden])").focus({ preventScroll: true });
      }
    }
  }
  if (id !== "set-editor" && id !== "live-list") {
    return;
  }
  if (event.detail.requestConfig.elt.matches("[data-step]")) {
    showCurrentField();
  }
  if (id === "live-list" && document.querySelector("#live-list :is(.notice-error, [data-unsaved])")) {
    document.getElementById("part-list").checked = true; // also when another part has saved it
  }
  const note = document.getElementById(id === "live-list" ? "list-saved" : "saved");
  const said = note?.textContent ?? "";
  document.getElementById("editor-status").textContent = said || rowsSaid();
  if (isSaving) {
    isSaving = false;
    if (said) { // else there was a mistake, which is on the page now
      const more = unsavedForm();
      const order = guarded().map((one) => one?.id);
      if (more && !(order.indexOf(more.id) > order.indexOf(next.last ?? "field-form"))) {
        save(more);
      } else {
        next.afterSaving();
      }
    }
  }
});

// The groups and lists to choose from are new after a change beside the form of the field; what
// somebody has chosen there and not saved yet stays.
document.addEventListener("htmx:oobBeforeSwap", (event) => {
  const old = [...event.detail.target.querySelectorAll("select, input:not([type=hidden]), textarea")];
  for (const { id, value } of event.detail.target.id === "field-group" ? old.filter(isChanged) : []) {
    const field = event.detail.fragment.querySelector(`#${id}`);
    if (field && (!field.matches("select") || [...field.options].some((one) => one.value === value))) {
      field.value = value;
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
    // The chat says it for itself, and the page beside it, too.
    const part = event.target.closest?.(".chat-body, main") ?? document;
    for (const notice of part.querySelectorAll("[data-stale]")) {
      notice.hidden = !old;
    }
  });
}

// The chat: on a page of its own, or a column that is loaded once it can be seen. So everything
// here looks for its parts when it needs them. The field stands outside of what is loaded again.
const BESIDE = matchMedia("(min-width: 1200px)"); // as in ui.css: else there is no room for both
const chatColumn = () => document.getElementById("chat-column");
const chatBox = () => document.getElementById("chat-scroll");
const chatField = () => document.getElementById("chat-text");
const isBeside = () => BESIDE.matches && chatColumn() !== null;

document.addEventListener("keydown", (event) => {
  // Enter also ends the choice of a sign, as in Japanese.
  const isSending = event.key === "Enter" && !event.shiftKey && !event.isComposing;
  if (event.target.id === "chat-text" && isSending) {
    event.preventDefault();
    event.target.form.requestSubmit();
  }
});

// The field grows with its text. Where the browser does not do that by itself, this does. (The CSP
// allows a script to set a style, but no style attribute in what is loaded: see "pagehide".)
const growsAlone = CSS.supports("field-sizing", "content");
function fitField() {
  const field = chatField();
  if (growsAlone || !field) {
    return;
  }
  field.style.height = "auto";
  if (field.scrollHeight) { // else it is out of sight
    field.style.height = `${field.scrollHeight + field.offsetHeight - field.clientHeight}px`;
  }
}
addEventListener("resize", fitField);

function write(field, text) {
  field.value = text;
  fitField();
  field.focus();
  field.setSelectionRange(text.length, text.length);
}

// The beginning of a sentence that the reader completes.
document.addEventListener("click", (event) => {
  const link = event.target.closest("[data-fill]");
  if (link && chatField()) {
    event.preventDefault();
    write(chatField(), link.dataset.fill);
    keepDraft();
  }
});

// What this tab keeps of the chat over a change of page: what is typed and not sent, where the
// reader was, and how the column looked, so that it is there until the server has sent it again.
// Whoever is not logged in finds nothing of it.
const kept = {
  get: (name) => sessionStorage.getItem(name),
  set(name, text) {
    try {
      sessionStorage.setItem(name, text);
    } catch {
      sessionStorage.removeItem(name); // too much for the browser: the server has it all
    }
  },
  drop: (name) => sessionStorage.removeItem(name),
};
if (!document.querySelector(".user-menu")) {
  sessionStorage.clear();
}

const chatKey = () => chatColumn()?.dataset.key ?? "new";
const draftName = () => `chat-draft-${chatKey()}`;

function keepDraft() {
  fitField();
  const text = chatField().value;
  if (text) {
    kept.set(draftName(), text);
  } else {
    kept.drop(draftName());
  }
}

document.addEventListener("input", (event) => {
  if (event.target.id === "chat-text") {
    keepDraft();
  }
});

// What was sent goes; what somebody has written since then stays.
let chatSent = null;
document.addEventListener("htmx:beforeRequest", (event) => {
  if (event.target.id === "chat-form") {
    chatSent = chatField().value;
  }
});
document.addEventListener("chat-sent", () => {
  if (chatField().value === chatSent) {
    chatField().value = "";
  }
  keepDraft();
});
// The first message of a chat brings another page.
document.addEventListener("submit", (event) => {
  if (event.target.id === "chat-form" && !event.target.matches("[hx-post]")) {
    kept.drop(draftName());
  }
});

// A form in the column leads back to the page beside it, which may be another one by now.
document.addEventListener("submit", (event) => {
  for (const field of event.target.querySelectorAll("[data-here]")) {
    field.value = isBeside() || !field.closest(".chat-body") ? pageAddress() : "";
  }
}, true);

// On a wide screen the messages scroll in their box, on a narrow one with the page.
function chatView() {
  const scroller = chatBox();
  const box = scroller.getBoundingClientRect();
  if (getComputedStyle(scroller).overflowY === "auto") {
    return { top: box.top, bottom: box.bottom, scroller };
  }
  const end = document.getElementById("chat-end").getBoundingClientRect();
  const hasField = document.getElementById("chat-form") !== null;
  return { top: 0, bottom: hasField ? end.top : innerHeight, scroller: window };
}

const chatMessages = () => [...chatBox().querySelectorAll(".message")];
const endOfMessages = () => chatBox().firstElementChild.getBoundingClientRect().bottom;
const isAtEnd = () => endOfMessages() <= chatView().bottom + 80;

function chatEnd() {
  const { scroller, bottom } = chatView();
  scroller.scrollBy(0, endOfMessages() - bottom);
}

// A card that waits for its button and does not fit is read from its beginning.
function chatOpenCard() {
  const card = chatMessages().findLast((one) => one.matches(".message-card, .message-user"));
  if (card?.querySelector(".proposal-end, .proposal-buttons")) {
    const { top, scroller } = chatView();
    scroller.scrollBy(0, Math.min(0, card.getBoundingClientRect().top - top - 8));
  }
}

// A card grows or shrinks: its tree comes, or somebody corrects it. Its beginning stays where it
// is, and what was at the end is read as when the chat was opened.
let changing = null;
const inConversation = (part) => part.matches("#chat-messages .message-card > .live");
document.addEventListener("htmx:beforeSwap", (event) => {
  const { target, requestConfig } = event.detail;
  if (inConversation(target)) {
    const isBegin = requestConfig.elt.closest(".only-alone") !== null && isAtEnd();
    changing = { target, isBegin, top: target.getBoundingClientRect().top };
  }
});
function keepCardInSight(event) {
  const { target } = event.detail;
  if (changing?.target !== target) {
    return;
  }
  if (changing.isBegin) {
    chatEnd();
    chatOpenCard();
  } else {
    chatView().scroller.scrollBy(0, target.getBoundingClientRect().top - changing.top);
  }
  if (event.type === "htmx:afterSettle") {
    changing = null;
  }
}
document.addEventListener("htmx:afterSwap", keepCardInSight);
document.addEventListener("htmx:afterSettle", keepCardInSight);

// Where the reader was, unless that was the end.
function chatPlace() {
  const { top } = chatView();
  const first = chatMessages().find((one) => one.getBoundingClientRect().bottom > top);
  if (!first || isAtEnd()) {
    return null;
  }
  return { key: chatKey(), id: first.id, above: first.getBoundingClientRect().top - top };
}

function keptPlace() {
  const place = JSON.parse(kept.get("chat-place") ?? "null");
  return place?.key === chatKey() ? place : null;
}

function goToPlace() {
  const place = keptPlace(), message = place && document.getElementById(place.id);
  if (message) {
    const { top, scroller } = chatView();
    scroller.scrollBy(0, message.getBoundingClientRect().top - top - place.above);
  }
  return Boolean(message);
}

let knownMessages = new Set();
const messageIds = () => new Set(chatMessages().map((one) => one.id));
let chatSource; // the page of the source that the chat is about
const sourceOfChat = () => document.getElementById("chat-about")?.dataset.source;

// The chat has come, with the page or into its column.
function chatIsThere() {
  const field = chatField(), box = chatBox();
  if (field?.defaultValue) {
    write(field, field.value);
  } else if (field) {
    field.value = kept.get(draftName()) ?? "";
    fitField();
  }
  chatSource = sourceOfChat();
  if (!box) {
    return;
  }
  knownMessages = messageIds();
  if (document.getElementById("chat-form") && !goToPlace()) {
    chatEnd();
    chatOpenCard();
  }
}

// Until the column is there, it looks as on the page before.
function showKeptColumn() {
  const place = document.getElementById("chat-load");
  const look = JSON.parse(kept.get("chat-look") ?? "null");
  if (!place?.getClientRects().length || look?.key !== chatKey()) {
    return;
  }
  const old = document.createElement("div");
  old.className = "chat-kept";
  old.inert = true;
  old.setAttribute("hx-disable", "");
  old.innerHTML = look.html;
  place.replaceChildren(old);
  if (chatField()) {
    chatField().value = kept.get(draftName()) ?? "";
    fitField();
  }
  if (chatBox()) {
    chatBox().scrollTop = look.scrolled;
  }
}

addEventListener("pagehide", () => {
  const body = chatColumn()?.querySelector(".chat-body");
  if (!body || body.querySelector("#chat-load") || !BESIDE.matches) {
    return; // nothing of it was there
  }
  chatField()?.removeAttribute("style");
  const box = chatBox();
  const look = { key: chatKey(), html: body.innerHTML, scrolled: box?.scrollTop ?? 0 };
  kept.set("chat-look", JSON.stringify(look));
  fitField(); // the browser may show this page again
  const place = box && chatPlace();
  if (place) {
    kept.set("chat-place", JSON.stringify(place));
  } else {
    kept.drop("chat-place");
  }
});

document.addEventListener("htmx:configRequest", (event) => {
  const place = event.target.id === "chat-load" ? keptPlace() : null;
  if (place) { // so that it is among those that come
    event.detail.parameters.since = place.id.replace(/\D/g, "");
  }
});

document.addEventListener("htmx:afterSwap", (event) => {
  const isNew = event.detail.requestConfig?.elt.id === "chat-load";
  if (isNew && chatColumn().dataset.isThere === undefined) { // each part of it says so
    chatColumn().dataset.isThere = "";
    prepare(chatColumn());
    chatIsThere();
    if (chatColumn().dataset.opened !== undefined) {
      chatField()?.focus();
    }
  }
});

if (document.getElementById("chat-load")) {
  showKeptColumn();
} else if (chatColumn() || chatField()) {
  chatIsThere();
}

// The column comes and goes without a new page, which would drop what is typed there.
document.addEventListener("htmx:afterRequest", (event) => {
  const { requestConfig: { elt }, successful, xhr } = event.detail;
  if (!successful || xhr.getResponseHeader("hx-redirect")) {
    return;
  }
  const workspace = document.querySelector(".workspace");
  if (elt.matches(".chat-close")) {
    workspace.classList.remove("with-chat");
    document.querySelector(".chat-open")?.classList.remove("is-open");
    kept.drop("chat-look");
    document.getElementById("main").focus();
  } else if (elt.matches(".chat-open")) {
    elt.classList.add("is-open");
    workspace.classList.add("with-chat");
    chatColumn().dataset.opened = "";
    showKeptColumn();
  }
});
// There is only one.
document.addEventListener("htmx:beforeSwap", (event) => {
  if (event.detail.requestConfig.elt.matches(".chat-open") && event.detail.shouldSwap) {
    chatColumn()?.remove();
  }
});

// The page beside the chat: another one, or the same as it is now. The chat stays as it is.
const work = () => document.getElementById("main");
let asked = 0;

const holdsUnsaved = () => [
  ...work().querySelectorAll("input:not([type=hidden], [type=search], [name=field_tab]), select, textarea"),
].some(isChanged);

async function getPage(path) {
  const number = ++asked;
  const answer = await fetch(path);
  const url = new URL(answer.url);
  if (!answer.ok || url.pathname === "/login") {
    throw new Error("no page for this place");
  }
  const page = new DOMParser().parseFromString(await answer.text(), "text/html");
  if (number !== asked || !isBeside()) {
    return null; // something else was asked for meanwhile
  }
  return page.getElementById("main") && { page, path: url.pathname + url.search };
}

function putPage(page) {
  document.title = page.title;
  document.querySelector(".masthead").replaceWith(page.querySelector(".masthead"));
  const workspace = document.querySelector(".workspace");
  workspace.className = page.querySelector(".workspace").className;
  workspace.classList.add("with-chat");
  const way = page.querySelector(".chat-way");
  if (way) {
    chatColumn().querySelector(".chat-way")?.remove();
    chatColumn().prepend(way);
  }
  work().replaceWith(page.getElementById("main"));
  htmx.process(work());
  prepare(work());
  showCurrentField();
}

async function openBeside(path, { isAsked = false } = {}) {
  let found;
  try {
    found = await getPage(path);
  } catch {
    location.assign(path);
    return;
  }
  if (!found) {
    return;
  }
  putPage(found.page);
  const place = path.split("#")[1];
  history.pushState(null, "", found.path + (place ? `#${place}` : ""));
  shownAt = address();
  if (document.querySelector("#chat-now .jobs, #chat-now .job-line")) {
    htmx.trigger("#chat-now", "refresh"); // what runs is said once: here, or beside it
  }
  scrollTo(0, 0);
  document.getElementById(place)?.scrollIntoView();
  openFiles();
  if (isAsked) {
    work().focus({ preventScroll: true });
  }
}

async function loadWorkAgain() {
  let found;
  try {
    found = await getPage(pageAddress());
  } catch {
    return; // it is as old as before, and every button of it says so
  }
  if (!found) {
    return;
  }
  if (holdsUnsaved() || waiting !== null || document.querySelector("dialog[open]")) {
    document.getElementById("work-outdated").hidden = false;
    return;
  }
  const open = [...work().querySelectorAll("details[open][id]")].map((one) => one.id);
  const tab = work().querySelector("[name=field_tab]:checked")?.id;
  const boxes = [...work().querySelectorAll("[data-keep-scroll][id]")];
  const scrolled = boxes.map((one) => [one.id, one.scrollTop]);
  const top = scrollY;
  putPage(found.page);
  for (const id of open) {
    document.getElementById(id)?.setAttribute("open", "");
  }
  const samePart = document.getElementById(tab);
  if (samePart) {
    samePart.checked = true;
  }
  for (const [id, place] of scrolled) {
    document.getElementById(id)?.scrollTo(0, place);
  }
  scrollTo(scrollX, top);
}

// A link in the chat opens its page beside it.
document.addEventListener("click", (event) => {
  const link = event.target.closest(".chat-body a[href]");
  const isPlain = !(event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey);
  if (!link || event.defaultPrevented || !isPlain || !isBeside()) {
    return;
  }
  const url = new URL(link.href);
  const isOther = url.origin !== location.origin || link.target || link.hasAttribute("download");
  const isChat = url.pathname.startsWith("/chats") && link.id !== "chat-all";
  // Where something would be lost, the browser asks before it leaves the page.
  const isGuarded = [...work().querySelectorAll("form[data-guard]")].some(isUnsaved);
  if (!isOther && !isChat && !isGuarded) {
    event.preventDefault();
    openBeside(url.pathname + url.search + url.hash, { isAsked: true });
  }
});

// A card was confirmed. The pages of a source load themselves again.
document.addEventListener("selection-changed", () => {
  if (isBeside() && !document.getElementById("live-source")) {
    loadWorkAgain();
  }
});

// The card in the chat and the one with the tree are the same: whatever button is pressed sends
// the box as it was ticked last.
document.addEventListener("change", (event) => {
  if (event.target.name === "check_fit") {
    const action = event.target.form.getAttribute("action");
    for (const form of document.querySelectorAll("form")) {
      if (form.getAttribute("action") === action && form.elements.check_fit) {
        form.elements.check_fit.checked = event.target.checked;
      }
    }
  }
});

// A card was corrected or declined in the chat: the tree of the same proposal follows.
document.addEventListener("proposal-changed", (event) => {
  const pages = document.getElementById("live-source");
  if (pages && event.target.closest?.("#chat-column")) {
    htmx.trigger(pages, "chat-news");
  }
});

// What the chat is about stands beside it: a source that it has made or opened, and the tree of a
// new proposal. Nobody is taken away from another page than one that belongs to it.
function follow(fresh) {
  const source = sourceOfChat();
  const isNew = source && source !== chatSource;
  chatSource = source;
  if (!isBeside()) {
    return;
  }
  const here = location.pathname;
  const isThere = here === source || here.startsWith(`${source}/`);
  if (isNew && !isThere) {
    if (!holdsUnsaved()) {
      openBeside(source);
    }
    return;
  }
  const tree = fresh.map((one) => one.querySelector("[data-tree]")).findLast(Boolean);
  if (!tree) {
    return;
  }
  const pages = document.getElementById("live-source");
  if (pages?.dataset.source === new URL(tree.href).pathname) {
    htmx.trigger(pages, "chat-news");
  } else if (isThere && !here.startsWith(`${source}/results`) && !holdsUnsaved()) {
    openBeside(tree.getAttribute("href"));
  }
}

// What a confirmed card has made opens beside the chat, such as a new set.
document.addEventListener("htmx:afterSettle", (event) => {
  const { target, requestConfig } = event.detail;
  if (!requestConfig.path.endsWith("/confirm") || !target.closest("#chat-column")) {
    return;
  }
  const made = target.querySelector("[data-beside]");
  if (made && isBeside() && !holdsUnsaved()) {
    openBeside(made.getAttribute("href"));
  }
});

let wasAtEnd = false;
let follows = false; // who has confirmed a card waits for what comes of it
document.addEventListener("htmx:beforeRequest", (event) => {
  if (event.target.closest("#chat-scroll")) {
    follows ||= event.detail.requestConfig.path.endsWith("/confirm");
  }
});
document.addEventListener("htmx:beforeSwap", (event) => {
  if (event.detail.target.id === "chat-now") {
    wasAtEnd = isAtEnd();
    knownMessages = messageIds();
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
  const fresh = chatMessages().filter((one) => !knownMessages.has(one.id));
  knownMessages = messageIds();
  if (fresh.length) {
    if (fresh[0].matches(".message-user")) {
      chatEnd();
    } else if (wasAtEnd || follows) {
      follows = false;
      const { top, bottom, scroller } = chatView();
      const start = fresh[0].getBoundingClientRect().top - top - 8;
      scroller.scrollBy(0, Math.min(endOfMessages() - bottom, start));
    }
  }
  follow(fresh);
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
    chatBox().focus({ preventScroll: true }); // the button is gone: there is nothing older
  }
});

// On a phone the tabs scroll sideways: the open one is in sight, and a new answer moves nothing.
let tabsAt = null;
const tabsRow = () => document.querySelector("main .source-bar > .tabs");
function showTab() {
  const row = tabsRow();
  const open = row?.querySelector("[aria-current]");
  if (open && row.scrollWidth > row.clientWidth) {
    const [box, tab] = [row, open].map((one) => one.getBoundingClientRect());
    row.scrollLeft = tabsAt ?? row.scrollLeft + tab.left - box.left - (box.width - tab.width) / 2;
  }
}
document.addEventListener("htmx:beforeSwap", () => {
  tabsAt = tabsRow()?.scrollLeft ?? null;
});
document.addEventListener("htmx:afterSwap", showTab);
showTab();
// The browser leaves a tab half in sight when a key gets there.
document.addEventListener("focusin", (event) => {
  if (tabsRow()?.contains(event.target)) {
    event.target.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
});
