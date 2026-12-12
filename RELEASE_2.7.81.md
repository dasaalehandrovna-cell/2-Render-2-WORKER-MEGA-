# 2.7.81 — Mini App independent / direct engine

Standalone ZIP. No commits, deploys, or repository changes. Based on 2.7.80, with the remaining portable optimization families from ordinary bot 2.7.70.20 adapted to the Mini App architecture. Not a literal cherry-pick: Telegram keyboard/navigation changes are deliberately excluded.

## Google
- Persistent HTTPS per client/host; reconnect on demand after 30 seconds; bounded response size; retry read-only network operations once; do not blindly replay unknown writes; clear auth token on 401.
- Native `getByDataFilter` by stable numeric sheet ID; prefetch weekly grid and marker in one request; fallback to verified paginated reads on oversized grid or rejected range. For Mode 1, batch initial pages and validate marker plus affected UID cells by ID before the write.
- Retain binding and verify ownership markers; find uniquely marked renamed tabs even after lost local binding. No writes to foreign tabs. Explicit weekly structural recovery archives the old tab atomically with creation of a replacement, preserves manual data in the original archive, and recovers from an ambiguous result without duplicating the replacement. The button is in Mini App / Google; restoration only on explicit request.
- Persistent weekly synchronization signature (opening, currencies, categories, reserves, rate and display); skip unchanged weekly cloud work after restart. Local changes wake scheduler after committed finance SQL; rollback does not wake it. Historical dirty dates retained; automatic Mode 2 only current week. Skip starting idle workers for initialized lanes.

## SQLite and CPU
- Reduced redundant busy-timeout PRAGMA, reserve queries, dashboard count, timer expiration queries and owner permission reads. Forwarding settings can be read in a single SELECT; forwarding SQLite statements instrumented. All changes preserve row-based data and per-file bootstrap locking; no global finance lock added.
- Rclone Go scheduler limit `MINI_RCLONE_GOMAXPROCS` default 2, configurable 1–16. Timing samples for RCD operations.

## Diagnostics
- Owner-only Mini App settings panel: NORMAL, SMART and FULL for 5/15/30/60 minutes, then return to previous base mode. Bounded 256 samples for each stage; avg/p95/max, SQL/connect/commit/API/Google/MEGA/worker timings. Fast detailed logging limited to 40/sec; no SQL text, token or transaction payload in diagnostic logs. No background resource sampler.
- Docker runtime allowlist includes mini_diag.py and all Mini modules; syntax check for Python 3.11+ and import preflight.

## Isolation preserved
Own MEGA folder `Pereprava_Mini_App`; initial read-only import from `MEGA_BACKUP_DIR_MAIN` only when own remote and surviving local DB are absent; local degraded start if cloud inaccessible, no unverified cloud overwrite. Owner Google workbook fixed to `13hRvyefcthckpTAKg_TQ208OEEcW18HQJOOmGR9B80Y`. No Telegram mode switch. One token must never run concurrently in two services. Existing 20 reports retained.

## Validation and limitations
Focused suite: 53 passed and 20 report subtests passed. Includes new native-grid, marker, archive/unknown result, persisted idle, commit/rollback wakeup, retry policy, diagnostics and Docker allowlist tests. Python compile and JS syntax passed. Extended run timed out before completion; no result claimed for it. Legacy Telegram-specific tests were not rewritten for this release. Live Google/MEGA, actual Docker image build and Render deployment not verified. The original ordinary-bot commit history was used as reference, but full line-by-line parity, full ordinary-bot resource/CPU tracing, and all ordinary-bot regression cases are not certified. A new repository and deployment can be configured independently after review.
