// Two conveniences for a listing text: buttons that copy it, and a count of its characters that
// follows along while typing. The page works without this file. The buttons stay hidden until it
// has loaded.
"use strict";

async function copy(field) {
  // Browsers offer the clipboard only over HTTPS and on the computer that runs Flipper. Everywhere
  // else, such as on a phone in the same network, copying the selection still works.
  if (window.isSecureContext && navigator.clipboard) {
    try {
      await navigator.clipboard.writeText(field.value);
      return true;
    } catch {
      // Not allowed, so go on with the selection.
    }
  }
  field.focus();
  field.setSelectionRange(0, field.value.length);
  return document.execCommand("copy");
}

const status = document.getElementById("copy-status");

for (const button of document.querySelectorAll("[data-copy]")) {
  const field = document.getElementById(button.dataset.copy);
  const label = button.textContent;
  let reset;
  button.hidden = false;
  button.addEventListener("click", async () => {
    const copied = await copy(field);
    status.textContent = copied
      ? `${field.dataset.name} copied.`
      : "Your browser did not allow copying. The text is selected, so copy it yourself.";
    button.textContent = copied ? "Copied" : label;
    clearTimeout(reset);
    reset = setTimeout(() => {
      button.textContent = label;
    }, 2000);
  });
}

for (const counter of document.querySelectorAll("[data-count]")) {
  const field = document.getElementById(counter.dataset.count);
  const limit = Number(counter.dataset.limit) || Infinity;
  field.addEventListener("input", () => {
    const length = [...field.value.trim()].length;
    counter.textContent = length.toLocaleString("en-US");
    counter.parentElement.classList.toggle("is-over", length > limit);
  });
}
