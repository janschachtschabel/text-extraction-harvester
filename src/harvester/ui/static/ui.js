// Two extras. Every page works without them.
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

// Ask before a form with data-confirm-title is sent.
const dialog = document.getElementById("confirm");
let waiting = null;

for (const form of document.querySelectorAll("form[data-confirm-title]")) {
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    waiting = form;
    document.getElementById("confirm-title").textContent = form.dataset.confirmTitle;
    document.getElementById("confirm-text").textContent = form.dataset.confirmText;
    dialog.returnValue = "no"; // what the Escape key means
    dialog.showModal();
  });
}

dialog?.addEventListener("close", () => {
  if (dialog.returnValue === "yes") {
    waiting.submit(); // sends no "submit" event, so it does not ask again
  }
});
