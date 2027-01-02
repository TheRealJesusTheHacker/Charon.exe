# Changelog — CHARON.EXE

## v1.1.0

Charon now asks the makers, not only Windows Update, and the window can
finish a whole crossing. The order Scan, Download, Toll, Apply is the
same, and so is the law: no verified restore point, no install.

**New sources**

- **NVIDIA.** Charon finds your card's newest certified driver, security
  updates included. Desktop and notebook cards that share a name are told
  apart by their chip. If Charon cannot tell, it offers nothing.
- **Intel.** The newest drivers for Intel graphics, Arc cards included, and
  for Intel Wi-Fi and Bluetooth, from the list Intel's own updater reads. An
  entry has to name your chip and your Windows release. If your PC's maker
  adapted the graphics driver, Charon says so on the card and leaves the box
  empty, so the choice is yours.
- **Microsoft Update Catalog.** Charon looks up devices that run on their
  maker's driver, have no driver, or report a driver problem. It offers an
  entry only when the maker, Windows version, processor, hardware id,
  version and date all fit.
- **Everything is proven twice.** Checksum where the source publishes one,
  signature, signer, and that the driver names your device: after the
  download, and again right before the install on a copy that only
  administrators can change.
- Microsoft's catalog allows only so many searches in a few minutes. Charon
  asks few, remembers the answers for the next scan, and says so when it
  could not ask about every device.
- For makers Charon cannot ask yet, the report names their support page.

**Fixed**

- **The window could only scan.** After the first step, every later one
  failed to reach Windows Update, so no driver could be downloaded.
- **Versions from Windows Update were always empty**, so Charon compared
  dates only. It now reads the version from the title.
- Devices that share a name are told apart by their id.
- "Asked, nothing newer offered" and "nobody answered" are now two
  different results.
- A driver that only takes over after a restart no longer counts as a
  failed install.
- A driver you undid with System Restore can be installed again.
- The list is saved to the Documents folder even when OneDrive moved it.

**The window**

- New screens for the whole journey, with search, a group for drivers that
  came with Windows, and results for each driver.
- A button restarts Charon as administrator when that is needed.
- It starts faster, uses almost no processor time when idle, and the
  download is about half the size.

**Under the hood**

- All internet traffic goes through one module that knows only Microsoft,
  NVIDIA and Intel addresses. Programs start by their full Windows path.
- A small log helps with troubleshooting. It stays on the PC and leaves out
  serial numbers and account names.
- The release pipeline signs the published files after the build.
- Charon's download, checks and install commands now also run for real, on
  machines that are thrown away afterwards. A catalog driver, Intel Wi-Fi and
  Intel Bluetooth install there. The graphics installers run silently and
  refuse, because those machines have no graphics card.

**Known limits**

- AMD and PC makers such as Dell are not asked directly.
- Intel's wired network drivers come without an installer and are not offered.
- Firmware, and storage drivers that work, are left to Windows Update.
- No graphics driver has been installed through this version on a real card
  yet. If an install does not land, the device check notices and stops, and
  the restore point is the way back.
- Charon.exe itself is not code-signed yet, so Windows may warn at the
  first start.

## v1.0.6 — 2026-11-25

Bug hunt: the false clean bill of health. The owner ran Charon,
was told every driver was fine, and another product then found
and updated drivers. The hunt traced the overclaim to five
defects, all in how the scan handled what it could not see.
The crossing itself — Scan → Download → Restore point → Apply
— the toll, and Windows Update Agent-only sourcing are
unchanged.

- **Every offered update is now accounted for.** Matching used
  to walk the installed drivers and silently discard any
  update Windows Update offered that matched none of them —
  on the recorded fixture machine, one of seven offers simply
  vanished. An offer that matches no inventoried device is
  now carried in the report, the window, and the passenger
  manifest as offered-but-unmatched, and a scan that has any
  is marked not complete.
- **The window may no longer call unchecked drivers up to
  date.** The up-to-date panel appeared whenever zero updates
  were matched — even when Windows Update had no word on most
  devices, or never answered at all. It now appears only on a
  clean bill (nothing waiting, every driver checked, every
  offer placed), its claim is scoped to Windows Update, and a
  could-not-verify panel names the unchecked counts
  otherwise. Scan warnings — which the window previously
  never rendered at all — are now shown.
- **A Windows Update search that finishes with errors is no
  longer trusted.** The search seam never read the result
  code; SucceededWithErrors means the results might be
  incomplete (Microsoft documents exactly that), and the
  partial list was treated as the whole truth. The search is
  now pinned online, and any result code other than full
  success is a designed failure — rescan, never a quiet
  half-answer.
- **Hardware-ID matching ranks like Plug and Play.** An exact
  string was demanded, but a device's hardware IDs run
  most-specific first and Windows Update commonly reports the
  less-specific form; the match now accepts the shorter form
  at a field boundary — and still refuses mere prefixes, so
  DEV_34F0 never matches DEV_34F00.
- **A date tie is no longer called up to date.** When the
  versions could not be compared and the driver dates were
  identical, the tie was classified up to date on no evidence
  at all. It now classifies unknown — a human look — because
  Windows Update only offers drivers it judges not installed.

Scope, stated plainly: Charon checks drivers against Windows
Update only. Drivers that only a manufacturer catalog carries
stay outside that scope by design; the window, the CLI, and
the manifest now all say so instead of implying a universal
clean bill. Also recorded honestly: the device query
(Win32_PnPSignedDriver) lists signed drivers, so a device on
an unsigned driver never enters the inventory — if Windows
Update offers its driver, that offer now surfaces as
offered-but-unmatched instead of disappearing.

Suite: 265 passed, 2 skipped (offscreen, Qt present) in the
v1.0.6 run — the shipped v1.0.5 tree's suite plus the hunt's
14 new pins, all green; the 2 skips are the Windows-only API
probes, as before. Still unproven on real hardware, exactly
as before: the whole crossing on a real Windows PC remains
the owner's verification list, unchanged.

## v1.0.5 — 2026-10-21

Phase 6: the passenger manifest (roadmap item B-5, built on the
owner's call) — plus the two backlog decisions recorded in the
roadmap the same day. The crossing's order — Scan → Download →
Restore point → Apply — is unchanged, the toll is untouched
(including v1.0.4's re-proof before every install), and driver
sourcing is still the Windows Update Agent API only.

- **Driver backup/export: the keepable passenger manifest.**
  `python -m charon manifest --out <file>` writes the cargo
  record of the crossing: every driver the scan found, exactly
  as the inventory reported it (the manifest reuses the scan
  report's own serialization — it may not paraphrase the cargo),
  plus, when Charon's ledger has them, the download records, the
  tolls paid, and the apply records of what crossed. JSON by
  default; `--format text` writes the readable document. The
  window's manifest page gains a **Save passenger manifest**
  button that writes the same export to the owner's Documents
  folder. Counts are computed from the rows the manifest
  carries — never supplied by a caller.
- **Honesty, pinned by test.** A scan that could not hear from
  every source produces a manifest marked not complete, with
  the scan's warnings carried verbatim; an unreadable ledger
  flags the crossing record the same way. The write is atomic:
  a failed export is a designed failure (exit 2, plain
  language), leaves no partial file at the destination, and
  never touches a good manifest already saved there.
- **Backlog decisions, recorded in `docs/ROADMAP.md`.**
  Single self-installing `Charon.exe` (B-4): CLOSED 2026-10-21
  — portable-only is the decided form. Scheduled scan
  reminders (B-6): CLOSED 2026-10-21 — drivers do not expire
  monthly and Windows Update already reminds.
- **Packaging version resource caught up.** The portable
  spec's Windows version info had lagged at 1.0.3 through the
  v1.0.4 release; it now reads 1.0.5, matching
  `charon.__version__` as its comment promises.

Suite: 251 passed, 2 skipped (offscreen, Qt present) — the 234
of v1.0.4 plus 17 new manifest pins (accuracy against the real
scan path over the fake seams, the crossing record, completeness
marking, atomic-export failures, the CLI, and the window's save
button end to end). Still unproven on real hardware, exactly as
before: the whole crossing — and now a manifest exported from a
real scan — on a real Windows PC remains the owner's
verification list, unchanged.

## v1.0.4 — 2026-10-21

Fleet sweep #3: a full bug, function, and security hunt over
the whole tree, with fixes. One change strengthens the toll
itself; the rest are smaller honesties. The crossing's order —
Scan → Download → Restore point → Apply — is unchanged, and
driver sourcing is still the Windows Update Agent API only.

- **The toll is now re-proved before every single install.**
  The gate already ran fresh inside the apply, moments before
  the first install. But a crossing can take minutes per
  driver, and a restore point can vanish inside that window —
  Windows itself prunes the oldest points when disk space runs
  short. The apply now re-verifies the toll against the live
  PC immediately before each install; if the point can no
  longer be confirmed, that driver and everything behind it
  are recorded as held back, and nothing more is installed on
  a way back that cannot be proved. Two new tests drive the
  point vanishing mid-crossing and in the breath between the
  gate and the first install: zero further installs, both
  verdicts in the ledger.
- **The post-crossing device check judges the right device.**
  With two devices sharing a name and no device ID to tell
  them apart, the check used to run on to the *last* namesake
  and could judge a crossing by a different device's version.
  An ID match anywhere in the list now wins, and the name
  fallback takes the first match.
- **Download events speak the ledger's words.** A download
  result in a vocabulary Charon doesn't know is counted as
  failed everywhere — the completion event now carries that
  same normalised verdict, instead of repeating the seam's raw
  word to screens while the ledger said "failed".
- **Model matching needs whole words.** "net" no longer
  matches inside "network", nor "audio" inside "audiophile":
  model containment counts only at word boundaries, so one
  device is not offered another's driver on a shared fragment.
- **A finished window worker drops its callable.** The worker
  stays a child of the window after its step; it no longer
  keeps the step's callable (and whatever it closed over,
  including live Windows Update objects) alive with it.

Suite: 234 passed, 2 skipped (offscreen, Qt present) — the
229 of v1.0.3 plus five new pins. Still unproven on real
hardware, exactly as before: the whole crossing on a real
Windows PC remains the owner's verification list, unchanged.

## v1.0.3 — 2026-10-20

Charon gets its own face. Every tool in the medic kit now wears
the colors of what it was named for; Charon's are the Styx — a
charcoal-slate night, the river's aqua-teal for everything that
moves or can be pressed, and the muted gold of the obol, the
coin paid for passage, for the moments that carry a warning.

- **Colors only.** The change surface is the palette: the
  constants in `charon/theme.py`, the styles they feed in
  `hud.py` and `gui.py`, and the tests that pin them. No engine
  file changed — the hunt's Windows Update seams, the ledger
  lock stack, the close-while-busy refusal, and the toll gate
  are exactly what v1.0.2 shipped, and no behavior, layout, or
  wording changed anywhere.
- **Every pairing pinned, the identity pinned.** The theme
  tests hold each rendered text pairing at WCAG 4.5:1 or better
  (the worst is retired-control text on a panel, 5.88:1) and
  now pin the palette's exact values, so the identity cannot
  drift — or be "helpfully" recolored — unnoticed. The
  no-purple pin still holds.
- **Danger reads as danger.** The toll-refusal banner and the
  held-back driver chip are now white text on the kit's shared
  danger red itself, instead of red text on a dark panel — the
  one treatment the whole kit uses, impossible to miss.
- **The screenshot audit was re-run end to end** — all seven
  main states re-rendered in the new palette and checked:
  primary actions in river aqua with dark text, the TOLL PAID
  stamp struck in aqua, the refusal banner in full danger red,
  no light backgrounds, no painted purple.

## v1.0.2 — 2026-10-20

Kit-hunt patch: a fleet-wide hunt for defects that only a real
Windows machine could expose, run before the owner's next
physical test of the portable edition.

- **Download verdicts are now read from the object Windows
  actually puts them on (critical).** In `charon/wua_download.py`,
  the download seam read each update's verdict from the
  downloader (`downloader.GetUpdateResult(...)`) and passed a
  progress sink to the synchronous fetch. The documented WUA API
  (wuapi.h, `IUpdateDownloader`) is different in both places:
  `Download()` takes no argument and **returns** an
  `IDownloadResult`, and the per-update verdicts are read from
  that returned object. On a real PC the old code's verdict reads
  all failed, so every download — however the fetch itself went —
  was recorded and reported as "not downloaded", and the crossing
  could never begin. The seam now calls `Download()` as
  documented and reads verdicts from its return value; the
  progress-sink machinery is gone (progress callbacks belong to
  the separate asynchronous job API this seam does not use, and
  callers already treat progress as a bonus, never a promise).
  The shared test fake had been built to the seam's mistaken
  shape, which is why the suite stayed green; the fake now models
  the documented API, and new regression tests model the real
  downloader shape exactly (no `GetUpdateResult` on the
  downloader, a no-argument `Download()` returning the result).
  Both failed before the fix — locally and on the Windows runner.
- **Update collections are now built the way Windows builds
  them (critical).** Both batch seams asked the session for a
  collection (`session.CreateUpdateCollection()`), but
  `IUpdateSession` has no such method — a collection is its own
  coclass, `Microsoft.Update.UpdateColl`. On a real PC that call
  fails, so the download and install steps would each have
  refused at setup, before moving a single byte. Both seams now
  build the collection through that coclass (injectable in
  tests, like the session). The shared fake no longer offers the
  phantom session method, a safety invariant now bans it from
  the package outright, and a Windows-only probe test pins both
  halves of the real shape against the live API.
- **The ledger lock race is closed for real this time.** The
  first v1.0.2 release run's Windows gate caught the v1.0.1
  concurrent-writer race still alive — 19 of 20 appends landed,
  and the captured log showed why: a writer that finds the lock
  file empty writes the seed byte at offset 0, the very byte a
  sibling may already hold locked, and Windows refuses a write
  into a locked region from another handle. That refusal landed
  in the designed proceed-unlocked fallback, and the unlocked
  writer raced. Two changes close it in
  `charon/download.py::_ledger_lock`: threads of the same
  process now queue on a per-path process lock before touching
  the OS lock (byte locks arbitrate between processes), and the
  seed write retries until the sibling's seed is visible instead
  of falling through. Two deterministic regression tests pin
  both halves (both failed before the fix), the concurrent
  writers test was joined by a 200-append stress variant, and
  the failed first cut of this release was deleted and re-cut.
- **The window refuses to close mid-step.** Closing the window
  while an engine worker thread was running was accepted, and
  destroying a running worker thread makes Qt abort the whole
  process — a crash, mid-scan or mid-crossing. The window now
  refuses the close in plain language ("let it finish before
  closing the window") until the step completes. Regression
  test included (failed before the fix on Linux and Windows).
- **The ledger lock no longer falls silent.** In
  `charon/download.py::_ledger_lock`, two paths proceeded to
  write unlocked without a word — the lock file failing to open,
  and the Windows retry budget running out under contention.
  Writing unlocked remains the designed fallback (a lost race
  costs history, never safety), but both paths now log a warning,
  like the lock-acquisition failure path already did. Regression
  test included (failed before the fix on Linux and Windows).
- **Probed and cleared, with evidence:** creating the Windows
  Update COM session on the GUI worker thread works on the
  Windows runner (a suspicion the hunt raised; a permanent
  Windows-only probe test now guards it), and the v1.0.1 ledger
  lock fix was re-probed adversarially (seed-byte, offset, and
  unlock paths) — no sibling defect found there.

## v1.0.1 — 2026-10-20

- **The portable edition ships.** This is the first release to
  carry `CharonPortable.zip` — the PyInstaller one-folder build
  of Charon (the HUD app, no install, no Python on the target
  machine) plus its portable readme — with `SHA256SUMS.txt`
  covering the zip, built and attached by the release workflow
  after the full test suite, the lazy-import warn-file gate, and
  an offscreen launch smoke test of the packaged exe all pass
  on Windows.
- **Windows concurrent-ledger-writer lock fix.** Concurrent
  writers to Charon's shared ledger (download runs and toll
  records) could lose an append on Windows: 19 of 20 concurrent
  appends landed in
  `tests/test_toll.py::test_concurrent_ledger_writers_lose_nothing`.
  In `charon/download.py::_ledger_lock`, the Windows branch
  wrote a seed byte to an empty lock file before calling
  `msvcrt.locking`, leaving that writer's file offset at byte 1
  while every other writer locked byte 0 — two writers could
  hold "the lock" on different bytes and race. Every writer now
  rewinds to offset 0 before locking (and before unlocking), so
  all writers contend for the same byte. The POSIX `flock`
  path is unchanged. The test now passes on Windows
  (215 passed, 2 skipped in the release workflow's dry run).
- **Release-gate correction.** The workflow's PyInstaller
  warn-file gate no longer fails on a line that merely mentions
  a watchlist module (for example the benign missing
  `win32com.gen_py` generated-cache submodule, while `win32com`
  itself was found); it fails only when an exact watchlist
  module (`win32com`, `pythoncom`, `pywintypes`, `PySide6`) is
  itself missing.

## v1.0.0 — 2026-10-20

- The five-phase roadmap is complete: driver inventory & scan
  engine, Windows Update download staging, the toll (a restore
  point created and verified before any update is applied),
  the apply engine, and the animated HUD window. v1.0.0 was a
  source-only release state — no GitHub release or portable
  artifact was published for it; the portable edition's
  packaging was committed alongside it and ships in v1.0.1.
