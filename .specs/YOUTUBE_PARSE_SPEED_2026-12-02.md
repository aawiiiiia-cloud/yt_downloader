# YouTube Parse Speed Restoration

Date: 2026-12-02 (Asia/Shanghai).

## GitHub Integration

The distribution repair described below was subsequently integrated into the
existing codex/electron-collector-phase1 publishing branch, based on
b4eb9f2cb3f7734683d0c9392a6c5d08fe9c6cfb. Changes in that newer branch,
including native text-copy menus and credential-file protection, were retained.

Only D:/media-dl(2)/integration-artifacts/github-publish was edited during
integration; the runnable D:/media-dl(2) application source was not changed.
The commit contains source, dependency declarations, regression tests and this
note, not bundled runtimes, cookies, account data, logs or local caches.

Validation of the integrated source: 313 Node tests and 148 Python tests passed.
The following sections document the original distribution repair and its
earlier validation, not additional changes to the runnable D:/media-dl(2) copy.

## Scope

- Updated the original distribution's source under D:/media-dl/media-dl.
- D:/media-dl(2) was not modified.
- Existing source files were backed up under the bundled tools directory at
  repair-cache/youtube-20261202/parse-speed before editing.
- This regression repair was separately backed up at
  repair-cache/youtube-20261202/parse-speed-regression-141214.
- Preserved yt-dlp 2026.11.23, EJS 0.8.0 and bgutil provider 1.3.2.
- Did not change player-client defaults, fetch_pot=always, login data,
  media quality selection or the existing monotonic overall parse timer.

## Preserved Restoration

Reviewed upstream changes from aawiiiiia-cloud/yt_downloader:

- 382fa4d5537adc26cb101adf2e389e7845e4f29e: public player script caching and timing.
- 461e3fcf855926367939da9736856bf49b437f8a: coordinated background minter warmup.

The player cache stores only immutable official versioned scripts. Keys include
the full URL and yt-dlp version; reads validate structure, size and SHA-256.
Cache failures fall back to upstream extraction. Current TV player filenames
are explicitly supported as well as base.js; unknown or signed paths are not.
No account credentials, PO tokens, media URLs or video metadata are cached.

Logs now report player script origin/time, per-client token lookup time
(including cache lookup), YouTube extraction time, and overall parse time.

## Restart Regression

The prior synthetic-token warmup implementation is superseded. It requested
both a routing-only context and an optional remoteHost context before releasing
foreground parsing. The earlier live anonymous check exercised only one context
and did not cover the second-context failure reported after restart.

User evidence: overall parsing took 77.50 seconds, while the extractor reported
34.07 seconds. The 43.43-second difference was largely outside extraction.
Numeric-only provider timing records show a synthetic token request completing
in 15.094 seconds, a failed warmup taking 35.2883 seconds with HTTP 503, service
shutdown, and a replacement service starting in 2.6969 seconds. Foreground
parsing had awaited the complete warmup promise. Failure stopped the healthy
local server, forcing the real task to start it again.

The actual player-token requests still took 13.81 and 13.12 seconds in the
user's extraction log, or 26.93 seconds together. Those are separate real
network costs; eliminating speculative warmup does not eliminate them.

## Regression Repair

- Prestart only the owned local service after an eligible YouTube page settles.
  No synthetic tokens, webpage reads, proxy lookup or remoteHost collection.
- Foreground parsing waits only for service readiness. It does not wait for
  speculative token minting or restart a ready service after a warmup failure.
- Removed the obsolete Python warmup module and worker control path. Legacy
  warmup controls/events are harmless and cannot trigger token requests.
- Retained one shared startup, foreground reservations, bounded cold startup,
  per-caller cancellation, startup progress replay and owned-worker cleanup.
- Failed background startup has a 60-second retry cooldown; ordinary foreground
  parsing remains able to retry immediately.
- Added monotonic service-wait and task-preparation durations to YouTube parse
  logs. Preparation includes login material, proxy resolution and service wait;
  service wait is part of preparation, not an additional duration to sum twice.
  Cancelled preparation cannot append late timing or start extraction.

## Verification

- Current Node regression: 312 tests passed, 0 failed.
- Current broader Python regression: 144 tests passed, 0 failed.
- Current focused Python regression: 36 tests passed, 0 failed.
- Node syntax checks passed for main.cjs, youtube-provider.cjs and modified tests.
- Controlled-clock regression: a ready prestarted service plus a legacy failed
  35.2883-second warmup event leaves a 34.07-second extraction at 34.07 seconds
  overall, with one service and no restart. This is not a live speed benchmark.
- Live service-only check used the distribution's bundled Python, Node and
  provider with external HTTP/HTTPS/ALL proxies set to an unreachable endpoint:
  startup 1.684 seconds; foreground reuse 0.000062 seconds; one worker;
  zero token requests. A legacy warmup control was ignored, reuse still worked,
  and the test's owned worker was stopped and awaited afterward. No application
  restart or real login data was needed.
- Earlier anonymous player-cache check used the e7620c75 TV player script:
  first read 2.45 seconds; new extractor's cached read 0.12 seconds, with the
  second network method prohibited and verified not called. The cache code was
  not changed during this regression repair.
- Live checks did not read real cookies or download media. Script cache tests
  used an automatically cleaned temporary directory.

The broader Python suite still emits an existing Windows subprocess text
decoding warning and a cookie-file ACL warning in the fake-login tests, plus
an urllib3 deprecation warning. The suite exits successfully; edge_login.py
and those unrelated tests were not changed in this repair.

## Screenshot Console Errors

The screenshot reports Chromium services/network/p2p/socket_manager.cc errors:
Failed to resolve address for hw-v2-web-player-tracker.biliapi.net, errorcode -105.
These identify the Bilibili P2P tracker, not the YouTube extraction or Node
challenge solver. Seven Bilibili tabs are visible in the screenshot. At the
time of this investigation, local DNS lookup succeeded and returned
101.91.134.222, 101.91.133.30 and 101.91.136.148. That does not establish why
resolution failed earlier or which proxy/DNS route Chromium then used.

No console-error suppression, global WebRTC disabling, Bilibili playback change
or global proxy change was applied. Existing hidden-tab media pausing/muting
behavior remains intact.

## User Acceptance

Fully exit and restart the original distribution, open YouTube, allow the page
to settle, and parse twice. Compare the new stage logs and overall timer.
First-use/new-version network work and real token generation can still take
time. The speculative warmup wait/restart path has been removed, not hidden
from the overall timer. The stage checks do not establish logged-in end-to-end
speed or guarantee any fixed parse duration. Only the original distribution
under D:/media-dl/media-dl was modified, not the D:/media-dl(2) copy.
