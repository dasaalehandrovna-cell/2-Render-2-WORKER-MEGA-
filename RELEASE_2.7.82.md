# 2.7.82 — Mini App + Telegram input

- Telegram input restored independently of legacy menus: direct text, forwarded text and media captions from authorized users use the existing parser and same SQLite ledger. No /start required for personal intake. `/app`, `/start`, `/help` open the Mini App. `/register` uses verified group registration.
- Source transaction is committed before configured outgoing copies. Existing Telegram event keys and delivery identifiers prevent duplicate recording on ordinary repeated delivery. Finance modes and group permissions remain in effect. Bot/anonymous/channel content can use explicit forwarding routes but cannot create a local user ledger or acquire privileges.
- Short private receipt after a new entry in visible/compact mode; no deletion of source messages. Silent mode stays silent. Explicit currency is recommended; without one the existing parser uses the stored panel currency (ARS fallback). Telegram message edits do not update the ledger; edit the record in Mini App.
- Mini App refreshes the open day every 30 seconds when idle and on visibility return (existing behavior). No new continuous background synchronization.
- Theme-aware outline sections, stronger contrast between actions, large primary action, round date/page controls, dedicated danger outline, grouped module tiles, clear navigation and signed income amounts. No old finance keyboard returned.
- Reminder health check at `/healthz` every 540 seconds after completion of the previous probe when reminder integration is configured. This is not a backup or uptime guarantee.
- Focused regression: 59 tests passed, 20 subtests passed, Python compileall and JavaScript syntax check passed. Live Telegram, Render, MEGA, Google and visual device testing not performed.
