// Mounted once per window. The host supplies its own clock and preference store.
window.createHolidaySeason = function (scene, controls, host) {
  scene.insertAdjacentHTML(
    "beforeend",
    `
  <canvas id="land" hidden aria-hidden="true"></canvas>
  <span id="holiday-countdown" hidden></span>
  <canvas id="weather" hidden aria-hidden="true"></canvas>
  <div id="greeting"></div>
  <button hidden id="mail" aria-label="Read holiday letter"><i></i></button>
  <section id="post" hidden role="dialog" aria-modal="true" aria-label="Holiday letter">
    <div id="packet">
      <article id="paper"></article>
      <div id="front"></div>
      <div id="flap"></div>
      <button id="seal" aria-label="Open letter">FF</button
      ><button id="openLetter">Click to open ↑</button>
    </div>
    <button id="dismiss">Read later　×</button>
  </section>
`,
  );
  const ui = { ...controls };
  for (const id of [
    "land",
    "weather",
    "post",
    "greeting",
    "mail",
    "paper",
    "dismiss",
    "seal",
    "openLetter",
    "flap",
    "holiday-countdown",
  ])
    ui[id] = scene.querySelector("#" + id);
  const { mail, post } = ui;
  const countdown = ui["holiday-countdown"];
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const effects = window.createHolidayEffects(scene, ui);
  let timer,
    active = false,
    year,
    key,
    day,
    previousSeason,
    previousStyle;
  function toast(msg) {
    const el = ui.greeting;
    el.textContent = msg;
    el.getAnimations().forEach((a) => a.cancel());
    el.animate(
      [
        { opacity: 0, transform: "translateY(12px)" },
        { opacity: 1, offset: 0.25 },
        { opacity: 1, offset: 0.72 },
        { opacity: 0 },
      ],
      { duration: 2600, fill: "forwards" },
    );
  }
  let currentLetter;
  function pendingLetter() {
    if (!active) return null;
    if (host.read(key) !== "read") return key;
    const december = key.replace(/-jan$/, "-dec");
    return host.read(december) === "seen" ? december : null;
  }
  function syncMail() {
    const pending = pendingLetter();
    mail.hidden = ui.read.hidden = !pending || !post.hidden;
    mail.dataset.issue = pending?.endsWith("-jan") ? "january" : "december";
    mail.title =
      mail.dataset.issue === "january" ? "New Year letter" : "Holiday letter";
    mail.setAttribute("aria-label", mail.title);
  }
  function letter() {
    currentLetter = pendingLetter();
    if (!currentLetter) return;
    const january = currentLetter.endsWith("-jan");
    post.dataset.issue = january ? "january" : "december";
    ui.seal.textContent = january ? "✦" : "FF";
    clearTimeout(timer);
    host.beforeLetter();
    post.hidden = false;
    post.className = "";
    ui.dismiss.textContent = "Read later　×";
    syncMail();
    ui.paper.innerHTML =
      "<small>✧　" +
      year +
      "　✧</small>" +
      (january
        ? "<h2>Happy New Year!</h2>A fresh page, a new adventure.<br><br>May this year bring you good company, unexpected joys, and plenty of time for the things you love."
        : "<h2>A little letter from us.</h2>Another year, another chapter.<br><br>Whether you’ve been here since the beginning or just joined us, thank you for making FFM a part of your journey.<br><br>We hope the new year brings you happiness, unforgettable moments, and a little more magic.<br>Stay warm and happy holidays! ♡") +
      "<b>With love, The FFM Team</b>";
    ui.seal.focus();
    host.record(currentLetter, "seen");
  }
  ui.paper.onanimationend = (event) => {
    if (
      event.animationName !== "holiday-lift" ||
      post.hidden ||
      !post.classList.contains("opened")
    )
      return;
    host.record(currentLetter, "read");
    ui.dismiss.textContent = "Done　✓";
  };
  function closeLetter() {
    post.hidden = true;
    effects.fly();
    syncMail();
    if (mail.hidden) return host.focus();
    mail.focus();
    mail.classList.remove("arrive");
    void mail.offsetWidth;
    mail.classList.add("arrive");
  }
  ui.dismiss.onclick = closeLetter;
  ui.seal.onclick =
    ui.openLetter.onclick =
    ui.flap.onclick =
      () => {
        post.className = "opened";
        ui.dismiss.textContent = "Close　×";
        ui.dismiss.focus();
      };
  ui.read.onclick = mail.onclick = letter;
  function invite() {
    if (!active || host.read(key)) return;
    if (document.hidden || host.busy()) {
      timer = setTimeout(invite, 600);
      return;
    }
    letter();
  }
  function replay() {
    if (!active) return;
    clearTimeout(timer);
    post.hidden = true;
    syncMail();
    effects.intro();
    toast(
      day < 200
        ? "Happy New Year"
        : day === 1225
          ? "Merry Christmas"
          : "Happy Holidays",
    );
    if (!host.read(key)) timer = setTimeout(invite, reduced ? 10 : 2950);
  }
  function tick(force = false) {
    const now = host.now();
    day = (now.getMonth() + 1) * 100 + now.getDate();
    year = now.getFullYear() + Number(day >= 1215);
    const season = day >= 1215 || day <= 115;
    const issue = year + (day <= 115 ? "-jan" : "-dec");
    const changed = issue !== key;
    const style = host.style(year);
    if (
      force ||
      changed ||
      season !== previousSeason ||
      style !== previousStyle
    ) {
      const entering = season && style && !active;
      previousSeason = season;
      previousStyle = style;
      key = issue;
      active = Boolean(season && style);
      if (changed || !active) {
        clearTimeout(timer);
        post.hidden = true;
        ui.greeting.textContent = "";
      }
      document.body.classList.toggle("winter", active);
      host.update(season, active);
      effects.set(active, style);
      ui.greeting.hidden = !active;
      syncMail();
      if (active && (entering || changed) && !host.read(key)) replay();
    }
    countdown.hidden = !active || day !== 1231;
    if (!active || force) return;
    if (day === 1231) {
      const seconds = Math.ceil((new Date(year, 0, 1) - now) / 1000);
      countdown.textContent =
        "New year in " +
        [
          Math.floor(seconds / 3600),
          Math.floor(seconds / 60) % 60,
          seconds % 60,
        ]
          .map((n) => String(n).padStart(2, "0"))
          .join(":");
      if (now.getHours() >= 18 && now.getSeconds() % 5 === 0)
        effects.celebrate(60);
    }
    if (
      day === 101 &&
      now.getHours() === 0 &&
      now.getMinutes() === 0 &&
      now.getSeconds() < 12
    )
      effects.celebrate(100);
  }
  function dismiss() {
    clearTimeout(timer);
    if (!post.hidden) closeLetter();
  }
  post.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      e.stopPropagation();
      dismiss();
    }
    if (e.key === "Tab") {
      e.preventDefault();
      if (post.classList.contains("opened")) ui.dismiss.focus();
      else
        (document.activeElement === ui.dismiss ? ui.seal : ui.dismiss).focus();
    }
  });
  ui.intro.onclick = replay;
  tick();
  setInterval(() => tick(), 1000);
  return { refresh: () => tick(true), replay, dismiss };
};
