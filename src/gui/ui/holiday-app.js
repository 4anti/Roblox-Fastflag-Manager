// Bind the seasonal overlay after the normal Windows startup and layout pass.
window.addEventListener(
  "ffm-editor-ready",
  () => {
    const root = document.getElementById("app-root");
    const appearance = document
      .getElementById("light-mode-row")
      .closest(".settings-card");
    const skin = document.getElementById("settings-ui-theme");
    const prefs = { ...window.holidayPreferences };
    const options = document.createElement("section");
    options.id = "holiday-panel";
    options.hidden = true;
    options.dataset.cat = "app";
    options.className = appearance.className;
    options.innerHTML = `
    <div class="settings-section-title">Holiday Experience</div>
    <label>Winter theme<input type="checkbox" name="enabled" /></label>
    <p>December 15 – January 15 · Your usual theme returns when winter mode ends.</p>
    <div class="holiday-grid">
      <label>Graphics quality<select name="quality">
        <option>Auto</option><option>Eco</option><option>Balanced</option><option>Cinematic</option>
      </select></label>
      <label>Snowfall<input name="amount" type="range" min="0" max="100" value="65" /></label>
      <label>Christmas lights<input name="lights" type="checkbox" checked /></label>
      <label>Interactive snow<input name="snow" type="checkbox" checked /></label>
      <label>Frosted glass<input name="ice" type="checkbox" checked /></label>
      <label>Mouse physics<input name="wind" type="checkbox" checked /></label>
      <label>Ambient sounds<input name="sound" type="checkbox" /></label>
    </div>
    <div class="holiday-actions">
      <button name="intro" class="btn btn-subtle">Replay opening</button>
      <button name="read" class="btn btn-subtle">Read letter</button>
    </div>`;
    appearance.before(options);
    const controls = { options };
    for (const el of options.querySelectorAll("[name]")) {
      controls[el.name] = el;
      if (el.name in prefs) {
        if (el.type === "checkbox") el.checked = prefs[el.name];
        else el.value = prefs[el.name];
      }
    }
    // Keep saves ordered, including a quick open followed by a read receipt.
    let writes = Promise.resolve();
    function save() {
      const snapshot = { ...prefs };
      writes = writes
        .then(() => window.pywebview.api.save_setting("holiday", snapshot))
        .catch((error) =>
          console.error("Holiday settings could not be saved", error),
        );
    }
    let currentYear,
      applied = false;
    const season = window.createHolidaySeason(root, controls, {
      now: () => new Date(),
      read(issue) {
        const [year, month] = issue.split("-");
        const [savedYear, state] = (prefs[month] || "").split(":");
        return savedYear === year ? state : null;
      },
      record(issue, state) {
        const [year, month] = issue.split("-");
        prefs[month] = year + ":" + state;
        save();
      },
      style(year) {
        currentYear = year;
        return prefs.disabledYear === year ? 0 : 3;
      },
      update(inSeason, active) {
        options.hidden = !inSeason;
        controls.enabled.checked = active;
        options.querySelector(".holiday-grid").hidden = !active;
        options.querySelector(".holiday-actions").hidden = !active;
        if (applied !== active) {
          applied = active;
          skin.disabled = active;
          setUITheme(currentTheme, false);
        }
      },
      busy() {
        return (
          document.getElementById("promo-modal").getClientRects().length > 0 ||
          document.getElementById("loading-screen") !== null ||
          !!document.querySelector(
            ".input-modal[style*='display: flex'], .confirm-modal[style*='display: flex']",
          )
        );
      },
      beforeLetter() {},
      focus() {
        document.querySelector(".tab-btn.active")?.focus();
      },
    });
    options.addEventListener("change", ({ target }) => {
      if (target === controls.enabled) {
        if (target.checked) delete prefs.disabledYear;
        else prefs.disabledYear = currentYear;
      } else {
        prefs[target.name] =
          target.type === "checkbox"
            ? target.checked
            : target.type === "range"
              ? target.valueAsNumber
              : target.value;
      }
      save();
      season.refresh();
    });
    let light = document.body.classList.contains("light-theme");
    new MutationObserver(() => {
      const next = document.body.classList.contains("light-theme");
      if (next !== light) {
        light = next;
        season.refresh();
      }
    }).observe(document.body, { attributes: true, attributeFilter: ["class"] });
  },
  { once: true },
);
