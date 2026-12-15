# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [4.3.3] - 2026-12-15

### Added

- **Winter Wonderland seasonal theme (Dec 15 – Jan 15):** Automatically activates
  for the holiday season in both dark and light modes and restores your usual
  theme afterward, with interactive snowdrifts you can sweep off by holding
  left-click, mouse-reactive RGB holiday lights, frosted translucent titlebar
  and Output glass, moonlit mountains and forest, dark-mode Santa sleigh and
  shooting star, festive Santa hats on the brand and About avatar, and one-time
  animated December & January letters.
- **Holiday Experience settings:** Added controls under **Settings →
  Application** to toggle the seasonal theme, graphics quality (`Auto`, `Eco`,
  `Balanced`, `Cinematic`), snowfall intensity, lights, interactive snow,
  frosted glass, mouse physics, ambient audio, and letter/intro replay, saved
  via the standard settings API.

### Improved

- **Bold Type readability & crisp borders:** Applied semi-bold flag typography
  with subtle contrast shadows across dark and light winter modes along with
  sharper panel, card, input, and row borders.
- **Compact layout & Output resizing:** Simplified snow and sky placement on
  compact windows (`800×600`) so flag values and header controls stay clear and
  untruncated, and made the Output panel divider reliably draggable across
  both expanded and collapsed states without triggering accidental text selection.

## [4.3.2] - 2026-12-13

### Fixed

- **Integer flags set to `0` or `1` actually apply now:** `ClientAppSettings.json`
  serialization previously converted `"0"` and `"1"` into `"False"` and `"True"`
  regardless of flag type, causing Roblox to skip integer flags set to `0` or
  `1`. Numbers now stay numeric strings while only booleans and `"true"` /
  `"false"` normalize to `"True"` / `"False"`.
- **Roblox package extraction on Python 3.12+ and real error reporting:**
  `extract_package` now extracts entries one by one while skipping leading root
  archive marker entries (such as `"/"` on Python 3.12, which threw
  `ValueError: Empty filename.`) and rejecting `".."` path-traversal entries.
  `run_upgrade` only skips genuinely unmapped packages (`UnmappedPackageError`)
  and now fails cleanly instead of swallowing real extraction errors and
  reporting a broken partial install as succeeded.
- **Broken Roblox installs are detected and repaired:** player build checks now
  verify that an existing `content/` folder actually contains files rather than
  only checking for a non-empty `RobloxPlayerBeta.exe`, so incomplete installs
  are automatically replaced by Fix Roblox, auto-update, and protocol launch.

## [4.3.1] - 2026-12-09

### Fixed

- **In-app update did nothing (4.2 → 4.3):** the installer quit silently when it
  started while the old FFM was still closing. It now waits up to 15 seconds for
  FFM to exit, closes it if it is stuck, and then installs. FFM also exits right
  away after starting the installer.
- **Safer updater:** the downloaded installer is checked against the release's
  size and SHA-256 before it runs (a cut-off or wrong download is rejected and
  nothing closes). The installer writes a log, and on the next start FFM reports
  whether the update installed and, if not, why. Auto Update stops after two
  failed tries of the same version and offers it in Settings instead, so a broken
  installer can never make FFM close itself on every launch. Unreadable version
  tags are no longer treated as updates, and two downloads can't run at once.
  The result now shows in the app too: a notice after restart, a note on the
  Settings → Updates card when an install failed, and the real reason when
  Update Now fails.
- **Update check works when GitHub's API limit is hit:** GitHub allows only 60
  API requests per hour per internet connection; past that the check failed.
  FFM now falls back to github.com's release page, and retries after 1 minute
  (not 10) when a check could not be completed.
- **Play from the browser no longer refuses to start Roblox** when the launch
  build lives in a Bloxstrap/Fishstrap folder. If flags really cannot be written,
  a message now explains why Roblox did not open.
- **Offsets from a different Roblox build are never reused** when the running
  build cannot be identified; FFM rescans instead.
- A failed pre-join Roblox update no longer removes the installed build it then
  launches.

## [4.3.0] - 2026-12-09

### Added

- **Zero-click Automatic Startup Pipeline (Update → Extract):** Right when
  FFM opens, it checks the configured Roblox deployment channel and local
  offset cache:
  - If Roblox is missing, FFM automatically downloads and installs it from
    Roblox's official CDN, then runs Self-Dumper immediately to extract its
    FastFlags.
  - If the tracked channel has a newer Roblox build and Roblox is closed, FFM
    updates Roblox first (notifying the user that it is installing the update
    before extracting flags) and automatically runs Self-Dumper afterward.
  - If Roblox is already running when an update is detected, FFM leaves your
    active game untouched, extracts offsets from the running session if
    needed, and waits for exit (or offers a one-click **Close Roblox &
    Update** button).
  - If Roblox is up to date but offsets for that build are missing or from a
    different build, Self-Dumper extracts them automatically right away.
- **Editor Live Startup Banner + Synchronized Checker Animation:** A compact
  live status bar at the top of the Editor and the animated card under
  **Settings → Advanced** stay synchronized in real time across channel check,
  Roblox update, Self-Dumper extraction progress, and ready state.
- **Roblox Channel Tracking** (**Settings → Advanced → Roblox Channel**):
  Choose `production` (default), `zlive`, `znext`, `zcanary`, or any custom
  channel. Switching channels pins Roblox's registry channel and immediately
  triggers a channel update + FastFlag dump check.
- **One-click Auto-Dump Now** (Dumper tab and **Settings → Advanced**):
  Launches a hidden clean background Roblox session when Roblox is closed,
  backs up `ClientAppSettings.json`, waits for full `FFlagList` initialization
  with stability retries, captures offsets, types, and clean defaults, and
  atomically terminates the temporary process + restores `ClientAppSettings.json`.
  When Roblox is already open with active flags, prompts to either **Restart
  Clean & Auto-Dump** cleanly or **Dump Live Session** in place.
- **Self-Dumper Discovery Engine Improvements:** Multi-probe consensus
  (`DEFAULT_PROBES` expanded to 8 probes), batched getter window reads,
  descriptor buffer caching across type/vtable passes, and contiguous memory
  region snapshots (`read_flag_values`) for fast live value extraction.
- **Dumper tab** (always visible): Reports the active build, `Pointer` /
  `ToFlag` / `ToValue` layout, resolved flag count, last refresh time, and
  scan log, with **Auto-Dump Now**, **Launch Clean**, **Scan now**, export
  buttons (`.hpp`, `.json`, `.txt`), **Capture values**, and **Dumps kept on
  disk**. Technique inspired by `NtReadVirtualMemory/Roblox-FFlag-Dumper`.
- **Refreshable probe list.** The local read locates the flag map by looking
  for flags whose published values it knows. Eight are built in; if Roblox ever
  retunes one, dropping a `probes.json` in the FFM data folder overrides them
  without waiting for a new build.
- **Export offsets** from the Dumper tab as `.hpp`, `.json` or `.txt`. The
  `.hpp` matches the layout of the published dumps, so it drops straight into
  the same tooling.
- **Animated scan card** on the Dumper tab, in the same visual language as the
  version checker: five stages that tick over, a live counter, and a rolling
  list of the flag names and values being read. The numbers are real -- the
  scan runs on a worker thread and publishes its own progress, which the UI
  polls -- so the counter is the actual flag count, not a timer.
- **A switch for capturing values**, replacing the separate button. Turn it on
  and the scan reads every flag's value as part of the same run.
- **Reading default values** gets what every flag
  actually holds in the client: booleans as `True`/`False`, integers as
  numbers, strings as text. On a test client that is all 14,858 flags in about
  0.2 seconds. Launch through `Open Roblox` first and those are the values
  Roblox ships. The results are saved to `flag_defaults.json` in the FFM
  folder, and exports then carry them: real values in `.json`, trailing
  comments in `.txt` and `.hpp` so the header still compiles. It is a separate
  button because it costs one extra read per flag.
- **Flag types and prefixes recovered from the client.** Roblox stores a flag's
  name without its prefix, so a memory dump has no idea whether something is a
  bool, an int or a string -- which is why early builds reported every value as
  a raw integer. FFM now reads a tag out of the flag's descriptor that gives
  both the kind (Flag/Int/String/Log) and the scope (static/dynamic/sync), and
  rebuilds the published name from it. Exported names now look like
  `DFIntSomeFlag` instead of `SomeFlag`. The tag's position is searched rather
  than hardcoded, so a future Roblox change leaves flags untyped rather than
  silently mistyped.
- **Revert to Default** (right-click a flag) shows the value it would write,
  in grey, next to the menu item -- so the default is visible without
  reverting. Hovering says where it came from: captured when you first applied
  the flag, read out of your own Roblox by the Dumper, or guessed from the
  name. Previously named "Revert to Original".
- **Type tags in the flag list.** Every flag in the left-hand list now shows
  its type next to the name once a local dump has run. Download sources leave
  it blank on purpose: Roblox stores names without their prefix, so a web dump
  genuinely cannot say what a flag is.
- **Dumps to keep on disk** (Dumper tab) replaces the old Pointer Versions
  setting. A dump is around 2.9 MB; the default of 1 means a new dump replaces
  the old one. Raising it keeps older Roblox builds beside it, which is what
  lets FFM fall back to a matching dump on a slower Roblox channel.

### Changed

- **Pure Self-Dumper architecture:** Removed all external third-party offset
  APIs, mirrors, HTTP/curl offset fetchers, and related "offset server" UI
  states. `FFlags_baseline.hpp` is now used strictly as an offline catalog of
  searchable flag names and types before the user's first local dump exists
  (never as live memory addresses).
- **Always-on discovery & defaults capture:** Removed the redundant
  Self-Dumper toggles from **Settings → Advanced**; local discovery and
  automatic startup self-healing are always active, while only **Also read
  every flag's value** and **Dumps kept on disk** remain configurable on the
  **Dumper** tab.
- **Advanced check animation rewritten:** Replaced external API health/feed
  steps with local Roblox detection, `ClientSettings` check, local dump
  cache status, build parity check, dumped flag/type counts, and Roblox
  channel update status.

### Fixed

- **Roblox Studio is no longer removed.** Roblox installs Studio as a
  `version-...` folder inside the same `%LOCALAPPDATA%\Roblox\Versions` tree as
  the player, and FFM's leftover-build cleanup deleted every folder that was not
  the current production player — Studio included. It now removes only folders it
  can positively identify as a player build, so Studio, a half-removed folder, or
  any future Roblox app is left alone. This ran silently on FFM startup and again
  every five minutes, as well as on Launch, Play and Fix Roblox, which is why
  reinstalling Studio did not stick.
- **Cleanup waits for Studio to close.** The check that skipped the cleanup while
  Roblox was open only looked for the player, so it could delete inside a tree
  Studio was reading from and leave a part-removed build behind. It now skips
  while either the player or Studio is running, and the check happens at the
  moment of deletion — the download path previously had no check at all.

  **If Studio is already broken:** close FFM first (it would otherwise clean up
  again within five minutes), delete any leftover `version-...` folder in
  `%LOCALAPPDATA%\Roblox\Versions` that still contains `RobloxStudioBeta.exe`,
  then run `RobloxStudioInstaller.exe` from that same folder. Installing Studio
  again from create.roblox.com works too. Either way the installer rewrites the
  Studio shortcuts and web-launch handler against the new folder.
- **Pointer Versions toggle reset on every launch.** The setting was saved
  correctly but was not sent back to the UI, so the checkbox always reopened
  unchecked.
- **One unreadable flag no longer throws away the whole scan.** The client
  keeps editing its flag list while FFM reads it, and a single entry that could
  not be read was aborting the entire dump. Chain checks stay strict and the
  pass is retried, but one bad entry now costs one flag.
- **"Scan now" no longer reports downloaded offsets as a local read.** A failed
  read falls through to the download chain, which still returns flags; those
  were being counted as if they had come from the client.
- **Reverting used a guess instead of the real default.** The value written
  came from the flag's name prefix (`false` for a bool, `0` for an int), which
  is wrong for every flag Roblox ships with a different value. It now prefers
  what was captured when the flag was first applied, then what the Dumper read
  out of the client, and only guesses as a last resort. All three callers share
  one resolver, so the value shown in the menu cannot disagree with the value
  written.
- **Revert to Default did nothing on a string flag.** Applying a string flag
  already writes it into the running client, but reverting one was refused
  before it was even attempted, so the two disagreed about the same flag
  through the same writer. Strings now revert wherever they apply: a default
  of 15 bytes or less goes straight into memory, and a longer one is refused
  by the writer itself and restored at the next launch, with a message that
  says so instead of blaming a locked memory page. An empty string is treated
  as the real default it usually is rather than as a missing one, and a
  reverted string is read back and verified like every other type.
- **Flag types are recovered from the descriptor when the tag moves.** A
  Roblox build relocated the packed type tag, so the scan found nothing, every
  flag came back untyped, and because a value cannot be read without its type
  that meant 3 default values out of 15116. The descriptor's vtable still
  separates the types cleanly on that build -- a bool descriptor, an int
  descriptor and a string descriptor are different C++ classes -- so FFM now
  groups flags by it and labels each group from the flags whose type it
  already knows. Measured on the affected build: 14979 of 15116 flags typed,
  with no group mixing two types. A group whose known flags disagree, or that
  has none, is left untyped and named in the scan log rather than guessed.
  The tag is still tried first, because it also carries the scope that rebuilds
  the published prefix.
- **Captured default values were corrupted.** Every bool, float and string
  came back as a raw 4-byte integer, so bools collapsed to 0/1, floats became
  their bit pattern and a URL flag read as a number like `37358128`. Reverting
  a flag to its default then wrote that nonsense. The cause was a fallback that
  read four bytes at the address whenever the flag's type was unknown -- which
  is every flag, when the loaded offsets came from a download source instead of
  a local dump, because the download sources carry no types. FFM now reads a
  value only when the type came off the descriptor, and says so plainly instead
  of guessing. Values stored by an earlier build are discarded on upgrade: they
  were recorded without types and cannot be repaired, so they are re-read from
  the client on the next scan.
- **The scan card snapped into its finished state.** A scan that completed
  between two polls jumped straight to the result with no animation at all. The
  stages now close one at a time, a light sweeps the card, and the result slides
  in behind the running view.
- **The Dumper's card was too dim to read** and looked like the version
  checker. Its text sits a step brighter, and it now wears a travelling colour
  ring -- green through cyan to indigo, fast while scanning, tinted to the
  outcome when it settles -- so it is never mistaken for the version check,
  which keeps its plain static border.
- **Rescanning a build could leave two dumps of it on disk.** With more than one
  dump kept, scanning build A, then B, then A again left the old A sitting in a
  history slot beside the fresh one. A rescan now replaces that build's dump and
  the remaining slots close up behind it.
- **The Dumper's Open Roblox applied your flags**, which made "default" values
  meaningless -- it was reading FFM's own writes back. It now clears
  `ClientAppSettings.json`, launches with nothing patched, marks the process so
  auto-apply skips it, and pauses the watchdog (which re-enforces on a timer and
  does not check Auto Apply, so it would otherwise have undone all of the
  above). Enforcement resumes once the values have been read. Marking the process
  turned out not to be enough on its own: Roblox re-launches itself on some
  startups, so the process FFM claimed was not always the one it later saw, and
  that second process got flags written into it. A clean read now blocks every
  write for the whole launch regardless of process, and ends when Roblox closes
  so enforcement cannot stay paused after a launch you never scanned.
- **A flag's configured type was hidden in the list.** The lookup treated the
  literal string `unknown` as a real answer, so it short-circuited the
  fallbacks and showed no type even when FFM knew one.
- **`.hpp` export did nothing.** pywebview validates a file-dialog filter
  description against word characters only, so the `C++` in the filter name
  raised before the dialog could open. `.json` and `.txt` were unaffected.
- **The credits popup returns after an update.** "Don't show again" was
  permanent; it now applies to the version it was dismissed on.

### Removed

- **External offset APIs & mirrors:** Removed third-party offset feeds
  (`imtheo.lol`, `souloveryall`, `workers.dev`, `Roblox-Offsets-ALL`),
  external latest-build lookups, and HTTP/curl offset fetching; FFM now builds
  offsets strictly from your local Roblox client.
- **Settings → Advanced Self-Dumper toggles:** Replaced manual
  enable/auto-dump switches with the automatic startup Update → Extract
  pipeline.
- **Pointer Versions.** Its job is now done by "Dumps to keep on disk", which
  is one setting instead of two and defaults to using less disk.

## [4.2.0] - 2026-08-26

### Added

- **Copy flag name:** right-click a flag in the Editor and the clipboard
  icon sits next to the orange name (wraps with long names). Copy does
  not close the menu; drag still works from the name.
- **Black & White UI theme:** flat black surfaces, or full white with
  Light Mode. No color accents. Last item in the UI Theme list. Light
  Mode stays available on this skin.

### Fixed

- **Settings and Presets scrollbars:** inset like the Editor so the
  window-edge resize strip no longer steals the thumb or wheel.
- **Pasted `DFlag…` names:** a leading `DFlag` that is not a real prefix
  (`FFlag` / `DFFlag` / `FInt` / `DFInt` / …) is stripped on import and when
  `user_flags.json` loads, so `DFlagEnablePerFrameSampling` matches the dump
  name `EnablePerFrameSampling`. Real `DFFlag` / `DFInt` names are unchanged.
- **Play / Automatic Launch start-only flags:** writes `ClientAppSettings.json`
  into the folder about to launch, flushes it, reads it back, and retries
  once. Roblox is not started if the keys are still missing. Values are
  stored as `"True"` / `"False"` strings. Unprefixed bool names (for example `DebugDisplayFPS`)
  are written as `FFlag...`. Idle JSON-clear waits out the Play write so it
  cannot wipe the file mid-launch.

### Changed

- **Legacy is first in the UI Theme dropdown.** Black & White is last.
- **App version is 4.2.0.**
- **Auto Apply leaves ClientAppSettings.json on disk** when Roblox or FFM
  closes, so the next Play/shortcut already has flags in the version
  folder. Turning Auto Apply off still clears. Auto Apply skips a second
  JSON write when the file is already staged. Join Roblox polls until
  memory is readable instead of sleeping 1s after it is. The monitor
  checks for a new Roblox PID about every 0.25s until one is attached.

## [4.1.0] - 2026-08-15

### Added

- **Uninstall user data:** after the usual Yes/No prompt, Setup shows a
  User data page on the same wizard as the rest of uninstall. Tick
  settings, presets, custom flags, flag history, or caches to delete
  them. Unticked items stay. Logs under `.FFlagManager\logs` are always
  removed. Silent uninstall skips the page and only deletes logs.
  Program Files is always removed. Roblox files are not.

### Fixed

- **Update Now:** exits as soon as Setup starts so the installer can replace
  FFM.exe. The app used to stay open for a second and hide the close-apps
  prompt. Timing matches Auto Update. Canceling UAC leaves this session
  running.
- **Advanced version card:** no longer flashes "Roblox version fixed" then
  snaps back to mismatch. Refresh used to always download the latest
  client and paint "fixed" even when you were already on it; the 1-second
  poll then compared the install to the offset dump (often still a build
  behind). The card now splits three cases: Roblox is behind (a download
  helps), Roblox is current and the dump is catching up (no download),
  and a real match. Live-memory apply still skips when the dump does not
  match the running client.
- **Flag-file saves:** no longer bump a folder timestamp, so an older install
  or third-party launcher tree is not picked as the current client. FFM
  follows the running Roblox process when one is open, otherwise the
  stock Roblox Versions folder. Updates go into stock Roblox unless that
  folder is missing.
- **Title-bar version chip:** matches the Advanced card. If Roblox is already
  current and the offset dump is catching up, the chip stays green
  instead of amber "mismatch".
- **Available-flags sidebar:** no longer stays empty until you type a search
  character. The first empty lookup was cached before the flag list
  finished loading.
- **Leftover Roblox builds:** Launch, Play, and Fix Roblox remove extra
  `version-*` folders under stock Roblox once the current production player
  is on disk and Roblox is closed. Stale folders (and leftover launcher
  exes at the Versions root) could send you back to an old client.

### Changed

- **Launch and Play stay on production.** FFM starts `RobloxPlayerBeta.exe`
  from the current production folder, writes the production channel so the
  player does not hop deploys, and rewrites any `channel:` token in a join
  URI to production.
- **Version checker copy:** the compare label is "Comparing Roblox vs offset
  dump". The result card lists Roblox, offset dump, and CDN latest GUIDs.
  Match / Mismatch / Offsets behind are unchanged.
- **App version is 4.1.0.**

## [4.0.3] - 2026-07-09

### Fixed

- **Update Now (Auto Update off):** downloaded the installer and never
  launched it. The installer ran through a detached cmd batch, which
  dropped the interactive session token Windows needs for UAC (Program
  Files installs require admin). Elevation failed with no prompt. The
  manual path now opens the installer with `ShellExecuteW("open", ...)`,
  the same call Auto Update already uses. Auto Update is unchanged.
- **"Update Available!" title-bar pill:** clickable again. It sat inside the
  window drag region (`-webkit-app-region: drag`), so the pointer looked
  clickable and the click never fired. Clicks now land via
  `.vc-actionable` (`pointer-events: auto`, `-webkit-app-region: no-drag`,
  and a drag-shield mousedown exception). The class is on for
  "Update Available!" and "Restart needed", off when idle, so the rest
  of the title bar still drags.

### Changed

- **"Update Available!" pill uses the theme `--warning` yellow instead of
  the accent color**, matching "Restart needed". The adjacent dot uses the
  same warning color and glow.
- **Update card moved from Settings → Application to Settings → Advanced,
  under the Roblox Version card.** The title-bar pill switches to Advanced
  and scrolls the card into view. The Auto Update toggle stays in
  Application → Application.

## [4.0.2] - 2026-07-09

### Fixed

- **Live memory writes skip on version mismatch.** When the running Roblox
  build no longer matches FFM's offset dump, Step 2 of Apply bails with
  an amber `[!] Live memory skipped` line (offsets target X, Roblox is
  on Y) instead of writing to the wrong addresses. JSON still applies.
  Live flags resume once offsets catch up (use Fix Roblox). This matches
  the "crash after applying" reports from users whose Roblox auto-updated
  ahead of the dump.
- **Bootstrapper-only installs get flags.** With no stock Roblox install,
  FFM merges into the newest bootstrapper version directory instead of
  failing the JSON step with no message.

## [4.0.1] - 2026-07-08

### Added

- **Automatic Launch:** opt in under Settings → Advanced to make FFM the
  Roblox Play handler. Single exe, two modes (Froststrap-style): a Play
  click applies flags and launches Roblox with no window and no admin
  prompt. Claims both `roblox-player:` and `roblox:` schemes. Off by
  default. Turning it off restores the previous handler.
- **DF-lock:** after live injection, the flag's metadata attribute byte
  is patched in the heap so Roblox cannot revert the value from config.
  A silent re-verify tick catches a Roblox self-unlock.
- **Turbo enforcement:** a tight read-before-write loop catches a
  reverted flag within one frame. Default for new installs.
- **FPS unlocker:** writes `FramerateCap = 9999` on
  `GlobalBasicSettings_13.xml` and marks the file read-only. Runs at
  startup with no prompt. FPS-cap FastFlags are ignored so they cannot
  fight it. Toggle in Advanced.
- **Fix Roblox:** one click when the installed build no longer matches
  FFM's offsets (live memory stops applying). Refreshes offsets first,
  then downloads and installs the matching Roblox build if still off.
  Disk-space check before download. Cancelable progress bar. Production
  builds only, and it only upgrades. It will not install an older build
  that cannot join.
- Cherry Blossom theme, themed loading screens, and persisted Matrix
  animation speed.
- Apply sound: a chime on manual apply and the first auto-apply. Toggle
  and volume live in Appearance.
- Right-click a preset to open the settings menu at the cursor. "Show in
  folder" reveals `presets.json` in Explorer.
- **Kill Switch:** pause every flag at once with a global hotkey and a
  one-click Restore banner, without restarting Roblox.
- **Revert to Original:** right-click a flag to put its original in-game
  value back without disabling it.
- Live `FString` / `DFString` flags (telemetry and analytics URLs, and
  similar) now apply in memory, not only at launch.
- **Editable presets:** open a preset, edit flag values inline, and stage
  deletions (with undo). Pending change and delete counters show what is
  unsaved. Save appears only when there is something to save.
- **Scheduled Apply:** optional 0-60s delay after Roblox opens before
  flags are injected, for flags or situations that need the game to load
  first. Lives in Settings.
- **Roblox version indicator:** the top bar shows the current Roblox
  build. Settings shows whether it matches the build FFM's offsets
  target: green when injection is ready, yellow (installed vs needed)
  when they differ.
- **Editor change log:** changing a flag's value in the editor prints
  `old -> new` in the Output console.
- After importing flags in the editor, save them as a named, color-tagged
  preset, or cancel.
- One trash button removes all unavailable flags (undoable).
- Maximize / Restore button in the title bar.
- Presets can be imported from `.txt` files, not only `.json`.

### Changed

- Settings uses pinned category pills (Advanced / Application / About)
  and labelled cards. Search sidebar is hidden on Presets and Settings
  so those pages get the full width.
- Preset switching only reverts flags the new preset does not use, writes
  the new ones in place, and leaves untouched flags alone. Fewer memory
  writes, no mid-switch flicker.
- Preset export "JSON - flags only" is a flat `{ "FlagName": "value" }`
  file, the format Roblox and Bloxstrap consume directly. The old
  "JSON - full" option is gone. Base64 remains for a full backup.
- Faster website joins: when the installed build is already latest, the
  Play handler skips both pre-launch network checks and launches
  immediately.
- Faster repeat Fix Roblox via a per-file hash cache. Unchanged files are
  not re-hashed on retry.
- Version pill (top-right) opens Settings → Advanced directly.
- Kill Switch is now the Flags on / Flags off pill in the header, matching
  the Auto Apply toggle. One click pauses every flag. A second click
  restores them. Rapid clicks are debounced.
- History limit defaults to 20, range Off-100. Unlimited is gone.
- Auto-apply is ON by default. Added flags apply to the running game
  right away.
- Switching presets reverts the previous preset first. Applying preset B
  no longer leaves preset A's leftover flags active in the running game.
- Adding a flag is instant. No freeze or "busy applying" failure while a
  previous apply is still running.
- The per-flag Un-apply bind is now Toggle: press once to revert, press
  again to re-apply.
- License changed from MIT to PolyForm Noncommercial 1.0.0. Personal and
  hobby use stay free. Commercial redistribution is not permitted. Full
  text in `LICENSE`.
- Installer version stays in sync automatically.

### Fixed

- Flag file-writes are scoped to the stock Roblox install. Third-party
  bootstrapper installs (Bloxstrap, Fishstrap, Froststrap, Voidstrap,
  Plexity) get memory injection instead, so their `ClientAppSettings.json`
  and mods stay untouched. If a third-party owns the Play handler, FFM
  takes it over only to correct a version mismatch, then hands it back.
- Play button doing nothing. A `roblox-player` scheme with a launch
  command but no `URL Protocol` marker made browsers ignore Play. FFM
  writes the marker back on startup without changing who owns the handler.
- Applying flags or switching presets no longer freezes Roblox. The
  background enforcer and apply could race on memory writes and the
  address cache. Writes are serialized. The enforcer stands down for the
  duration of an apply.
- `FString` / `DFString` values of 16 characters or more no longer crash
  Roblox on in-game edit. Long strings apply via file at next launch.
  Short strings still apply live.
- Launch Roblox actually opens Roblox. It was starting
  `RobloxPlayerBeta.exe` with no args, which modern Roblox exits
  immediately. Now uses `-app`, matching the official shortcut.
- Top-bar pill and Settings bar compare the installed build to FFM's
  target build and show the amber mismatch warning plus Fix Roblox when
  they differ. They were almost always green regardless.
- Window blank or gray after minimize. WebView2's native occlusion was
  suspending render on minimize. That is off. The view keeps painting and
  restores cleanly.
- Leftover flags on disk. With Auto Apply off and Roblox closed, every
  `ClientAppSettings.json` (each launcher's version folder plus the
  legacy global) is cleared immediately. Clearing only ran on specific
  events, so a manual apply or close-to-tray could leave flags behind.
- Editor tab uses a virtualized list. About 7x faster with hundreds of
  flags.
- Presets tab flicker. Cards no longer blank out then repopulate. One
  refresh update.
- Reordering presets auto-scrolls near the list edges.
- Launch failure messages distinguish "closed right after launch",
  "running but memory unreadable", and Windows-level errors (access
  denied, missing exe).
- Apply count for FPS flags. Output notes how many the FPS unlocker
  skipped, so the number does not look like a silent loss.
- Window resizing works again. Frameless edge and corner resizing was
  broken, and the window walked across the screen on scaled (HiDPI)
  displays.
- Console log no longer freezes after a lot of output.
- LIVE status dots no longer linger after Roblox is closed.
- CI: install `pytest` in the release workflow so the verify step no
  longer fails with `No module named pytest`. That is why 4.0.0 never
  shipped. 4.0.1 is the first published 4.x release.
- Mouse side-buttons (back / forward / media) now work while FFM is
  focused.
- Minor right-click menu glitches (duplicate remove button, stray `>`
  separator).

## [3.3.8] - 2026-05-22

### Changed

- Offset source priority: the GitHub mirror (`data/FFlags.hpp`) is now
  tried before `offsets.ntgetwritewatch.workers.dev` in the fetch chain
  (`offset_sources.py`). On Roblox builds where imtheo's dumper is
  offline, workers.dev serves a dump whose numeric (FInt/FFloat)
  pointers are wrong. They resolve into read-only `.rdata`, so those
  flags fell back to JSON-only instead of live memory. Prioritizing the
  verified mirror fixes this. Revert when imtheo's dumper is back for
  the current build.
- `data/FFlags.hpp` updated to a Polaris-format dump for
  `version-4b6315bf1f0a4dbb` (13,227 offsets). Every pointer was checked
  against the live executable to resolve to writable `.data` with the
  correct default value (e.g. CameraMaxZoomDistance=400,
  VoiceChatVolumeThousandths=1000). A small `FFlagOffsets` struct block
  is included so the existing loader accepts it with no code change. The
  bundled baseline is refreshed to match.
- Offset fetch chain now uses `offsets.imtheo.lol/FFlags.hpp` as the
  secondary imtheo source in place of `imtheo.lol/Offsets/FFlags.hpp`.
  Both serve byte-identical Format A content. The new host is the
  current canonical mirror. Applied to the in-app loader
  (`offset_sources.py`) and the `mirror-offsets.yml` GitHub Action
  (both the `.hpp` and `.json` chains).
- The logo's "NNK+ FastFlags Available!" count is generated from
  `data/FFlags.hpp` by `update_version.py` at release time (was a
  hardcoded "13K+"), so it stays in sync with the actual offset count.

### Fixed

- Numeric flags (FInt/FFloat: camera zoom, simulation radius, sender
  rates, and similar) apply via live memory again instead of being marked
  JSON-only. They were JSON-only because the workers.dev mirror pointed
  them at read-only `.rdata`. The corrected `data/FFlags.hpp` points them
  at the real writable storage. Boolean flags were unaffected. Their
  pointers were always correct.
- `JSON-ONLY` log lines now include region detail (flag type, address,
  page protection) instead of just the flag name, so an unwritable
  pointer can be diagnosed from the log (`flag_manager.py`).
- AOB scanner: `find_pattern` now walks committed, readable memory
  regions via `VirtualQueryEx` and tolerates partial reads
  (`STATUS_PARTIAL_COPY`) instead of skipping an entire 10 MB chunk when
  a single page in it is unreadable. The old all-or-nothing read skipped
  large spans of the Hyperion-protected Roblox image, which could hide
  valid signatures. Adds a `[scan]` coverage log line (regions scanned /
  read failures) to distinguish a missing pattern from a scan blocked by
  unreadable memory.
- FPS unlock (`TaskSchedulerTargetFps`) applies again. It now writes the
  flag's dumped offset via the normal live-memory path (a dynamic value
  Roblox re-reads at runtime) instead of a hardcoded byte-pattern hook
  whose signature went stale on current Hyperion builds. The stale hook
  made the flag show as failed / Unavailable even though the value is
  writable and takes effect. The JSON FFlag method for FPS no longer
  works on current Roblox. FFM applies this one via memory.
- Mirror workflow no longer commits truncated or stub offset dumps. When
  the upstream dumper serves a near-empty file mid-Roblox-update (only
  the 3 `FFlagList` struct offsets), auto-refresh used to accept it,
  wiping `data/FFlags.hpp` and collapsing the README badge to "3". Fetch
  now requires at least 500 offsets. The badge is derived from the
  committed `.hpp` (not the JSON, which some mirrors do not count).
  `update_version.py` refuses to bundle a baseline under 500 offsets at
  release.

## [3.3.7] - 2026-05-20

### Added

- Six-source offset fallback chain so users behind antivirus SSL
  interception, corporate firewalls, or with imtheo.lol temporarily
  unreachable can still load offsets. Order:
  1. imtheo.lol via Python requests
  2. imtheo.lol via system `curl.exe` (Windows native SSL / schannel)
  3. GitHub mirror via Python requests
  4. GitHub mirror via `curl.exe`
  5. Disk cache (`~/.FFlagManager/offsets_cache.json`)
  6. Bundled baseline (shipped inside the .exe, works on first run with
     no network)
- `data/FFlags.hpp` GitHub mirror, auto-refreshed every ~6 hours by
  `.github/workflows/mirror-offsets.yml`.
- `src/data/FFlags_baseline.hpp` shipped with every installer build,
  refreshed at release time by `scripts/update_version.py`.
- Captive-portal / proxy-error rejection: a fetched body must parse to
  at least 500 flags and a valid `FFlagList.Pointer` before being
  accepted, so AV intercept HTML cannot poison the disk cache.
- Per-source startup log line (`[OK] Offsets source: <id>, ...`) plus
  `offset_source` and `baseline_stale` fields on the loading status API
  for the UI.

### Changed

- Cache file moved from the install directory (`Program Files\...`) to
  `~/.FFlagManager/offsets_cache.json`. The old in-repo location was not
  writable by non-admin processes after Inno install, which silently
  disabled the cache fallback for many users. First run copies the old
  file forward once.
- Cache writes are atomic (write-to-tmp + `os.replace`) so a crash
  mid-write cannot corrupt the cache.
- Long `HTTPSConnectionPool(...)` tracebacks are replaced with short
  per-source `[!] host via path: reason` lines.
- GitHub and Discord buttons in Settings > About use SVG icons (Octocat
  and Discord mark) in a tall card layout.
- Developer avatar in About fetches the real GitHub profile picture,
  falling back to the static "4" if offline.

### Fixed

- White-on-white hover on all subtle buttons in light theme (text and
  SVG icons were invisible on hover).

## [3.3.6] - 2026-05-16

### Added

- "Clear allowed FFlags on exit / when Roblox closes" toggle in
  Settings (default ON for new installs). When enabled, FFM overwrites
  `ClientAppSettings.json` with `{}` across every detected Roblox
  version directory in three situations:
  - the app exits (UI exit button or tray Exit),
  - Auto Apply is turned OFF while Roblox is not running, and
  - the running Roblox process exits (one-shot transition detected by
    the background monitor).
  Leftover allowed FFlags then cannot take effect on the next Roblox
  launch when FFM is not applying.
- `RobloxManager.clear_fflags_json()` helper that mirrors the existing
  scatter-sync write path used by `apply_fflags_json`.

### Removed

- "Emergency Revert" / "Execute Panic Revert" button and the underlying
  `panic_revert` API method. Restoring original values of arbitrary
  FFlags needs a complete defaults table, which FFM does not have, so
  the button could not do what it claimed. The auto-clear toggle is the
  supported kill-switch.
- "Rescan FFlag Offsets" button (and its `rescan_offsets` API method).
  FFM has sourced offsets from Imtheo since 3.3.5, so the user-facing
  rescan no longer matches how the app finds flag locations. Settings →
  Safety & Reset is removed as a result. Internal scanning helpers used
  by the normal apply flow are unchanged.

## [3.3.5] - 2026-05-03

### Added

- Imtheo-based offset loader (`src/core/offset_loader.py`) with offline
  disk-cache fallback and Roblox build-version mismatch warnings.

### Changed

- FlagManager now sources known flags and types from Imtheo.
- Removed legacy local scanner and unused `src/native/` C++ helpers.
- Repo cleanup: rewrote `README.md` / `SECURITY.md`, expanded
  `.gitignore`, switched CI to GitHub's auto-generated release notes.

### Fixed

- Right-click context menu (was throwing `ReferenceError` on an
  undefined `f` variable in `showContextMenu`).
- `build_exe.py` no longer imports the deleted `generate_icon` module.

## [3.3.4] - 2026-04-05

### Fixed

- Update flow now correctly triggers the Windows UAC elevation prompt
  when applying an update from the background updater.
- The application is automatically relaunched after Inno Setup completes
  an update (silent installer flags adjusted).

### Changed

- Tightened error handling around `ShellExecuteW` calls in
  `src/utils/updater.py`.

## [3.3.3] - 2026-04-05

### Added

- Manual update mode (now the default for new installs). Updates can be
  triggered from the Settings tab.
- Changelog viewer in the Settings tab, fetched from the GitHub release
  body when an update is available.
- "Auto update" toggle in Settings to opt back in to silent background
  updates.

### Changed

- `src/utils/updater.py` now extracts GitHub release notes alongside the
  installer URL.
- The main launch sequence respects the user's update mode before any
  network call.

## [3.3.2] - 2026-04-04

### Fixed

- Startup crash affecting some users (#8).

## [3.3.1] - 2026-04-04

### Changed

- `.gitignore` adjustments for development workflow.

## [3.3.0] - 2026-03-28

### Added

- Multi-bootstrapper detection: Bloxstrap, Voidstrap, Fishstrap, and
  vanilla Roblox processes are now targeted directly so directories are
  resolved dynamically from the running launcher.
- In-app toast notifications replace blocking prompt dialogs for status
  messages.
- Background preset synchronisation across config layers.

### Changed

- UI migrated to PyWebView; reduced memory usage and initial render
  time.
