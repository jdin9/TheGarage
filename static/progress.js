// Progress bar and time estimate for the build pages.
//
// The server builds the file in one go and can't report how far along it is, so the
// estimate comes from earlier builds in this browser with the same settings. The first
// build of a kind uses the fallback guess for that page.

const HISTORY_PREFIX = "garage-build-times:";
const MAX_HISTORY = 8;
const KEY_FIELDS = ["quality", "make", "fit", "view", "letter_set"];

function median(values) {
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.floor(sorted.length / 2)];
}

// Builds a key from the settings that change how long a build takes.
export function timingKey(page, body) {
  const parts = KEY_FIELDS.map((name) => {
    const value = body.get(name);
    return value ? `${name}=${value}` : "";
  }).filter(Boolean);
  return `${page}|${parts.join("|")}`;
}

function readHistory(key) {
  try {
    return JSON.parse(localStorage.getItem(HISTORY_PREFIX + key) || "[]");
  } catch {
    return [];
  }
}

function saveDuration(key, seconds) {
  try {
    const history = readHistory(key);
    history.push(seconds);
    localStorage.setItem(HISTORY_PREFIX + key, JSON.stringify(history.slice(-MAX_HISTORY)));
  } catch {
    // Storage can be full or blocked. The estimate just stays a guess.
  }
}

function ensureBar(statusEl) {
  let box = statusEl.nextElementSibling;
  if (!box || !box.classList.contains("progress")) {
    box = document.createElement("div");
    box.className = "progress";
    box.hidden = true;
    box.innerHTML = '<div class="progress-bar"></div>';
    statusEl.after(box);
  }
  return box;
}

// Starts the bar and the countdown. Call finish() or fail() when the build ends.
export function startProgress(statusEl, { key, fallback }) {
  const history = readHistory(key);
  const estimate = history.length ? median(history) : fallback;
  const box = ensureBar(statusEl);
  const fill = box.querySelector(".progress-bar");
  const startedAt = performance.now();
  box.hidden = false;
  fill.style.width = "0%";

  function tick() {
    const elapsed = (performance.now() - startedAt) / 1000;
    // Fill towards the estimate, but never reach 100% until the build has actually finished.
    fill.style.width = `${Math.min(95, (elapsed / estimate) * 95)}%`;
    if (elapsed < estimate) {
      const left = Math.max(1, Math.ceil(estimate - elapsed));
      statusEl.textContent = `Building... about ${left} second${left === 1 ? "" : "s"} left `
        + `(${Math.round(elapsed)}s so far).`;
    } else {
      statusEl.textContent = `Still building, ${Math.round(elapsed)}s so far. `
        + "Bigger and finer files take longer, so please keep this tab open.";
    }
  }

  tick();
  const timer = setInterval(tick, 500);

  return {
    finish(message) {
      clearInterval(timer);
      saveDuration(key, (performance.now() - startedAt) / 1000);
      fill.style.width = "100%";
      statusEl.textContent = message;
      statusEl.classList.remove("error");
      setTimeout(() => { box.hidden = true; }, 600);
    },
    fail(message) {
      clearInterval(timer);
      box.hidden = true;
      statusEl.textContent = message;
      statusEl.classList.add("error");
    },
  };
}
