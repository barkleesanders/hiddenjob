---
name: hiddenjob
description: Discover less-visible job postings from publisher-declared sitemaps, organize review-first applications, and maintain a private evidence and complaint-preparation ledger.
---

# hiddenjob

Use this skill when asked to find `$hiddenjobs`, jobs that may be poorly indexed or not surfaced by a site's search UI, or to centralize a job-search and application record.

## Purpose

Find postings that a person might otherwise miss because of sitemap structure, opaque URLs, weak indexing, or a separate careers system. Do **not** claim that an employer intentionally hid a posting. The evidence can support only what was observed: a publisher-declared URL, whether it appeared in a sitemap, its content at capture time, and whether it appeared in a separately measured search surface.

## Required workflow

1. Initialize a private local configuration: `python3 hiddenjob.py init`, then edit `config/targets.json` and copy `config/automation.example.json` to ignored `config/automation.json`. Keep profile and data files out of Git.
2. If the person supplies a URL list from `$hiddenjobs`, Muse, or another collector, place it in an ignored `config/hiddenjobs-urls.jsonl` file and add it with `url_list_file` in `config/targets.json`. An export may include descriptions, contacts, or application state; the importer supports JSONL records with a `url` key, JSON arrays, `{ "urls": [...] }`, or one URL per line, and retains only each URL. Direct URLs supplement—not replace—publisher `robots.txt` and sitemap discovery. Preserve the three outcomes: found, no declared relevant URL, or unmeasurable/blocked. Never convert a blocked result into a negative claim.
2b. Wire the ATS board registry: copy `config/hiddenjobs-targets.example.json` to ignored `config/hiddenjobs-targets.json` and set `"ats_targets_file": "hiddenjobs-targets.json"` in `config/targets.json`. `sync` then pulls each registry entry's public ATS board (Greenhouse, Ashby, Lever) through that board's own posting API — one HTTP call per board, no page scraping — and records every posting with the JSON response saved as evidence. Boards with `enabled: false`, missing `kind`/`board`, or an unsupported kind are skipped with a stderr note, never silently. Keep the registry's board slugs verified: probe each board's public API and only add entries that return 200 with real postings.
2c. Company hosts: entries under `company_hosts` in `config/targets.json` with `"enabled": true` are walked through that host's own `robots.txt`/sitemap with a bounded budget (`--max-host-sitemap-urls`, default 400), preferring career child maps and filtering URLs to job/career/position/opening paths. Hosts default to disabled; enable only hosts whose sitemaps are publisher-declared and measurable.
3. Run `python3 hiddenjob.py sync --limit 25`, inspect the captured records with `python3 hiddenjob.py jobs`, and open the saved source copy before staging an application.
4. Use the person's private resume and profile only in their private workspace to rank and stage jobs. Never put that data, evidence, or application materials in Git. With the `hands_off_with_final_approval` policy, automate routine discovery, evidence capture, ranking, staging, prefill, tracking, and reminders after the person chooses Muse task/site permissions.
5. Before a batch can submit, show the person its employer/role list, eligibility rules, and cap, then request one final approval. Only after it is approved set `HIDDENJOB_AUTOSUBMIT=1` and use `--submit --confirm-submit`. Account creation, passwords, one-time codes, CAPTCHAs, unclear questions, email, complaints, payments, and terms acceptance are always human-only. Muse cannot approve its own permission requests. Record `submitted` only after a real confirmation page. Keep every material claim tied to a captured source and time.

For repeatable processing, use `python3 hiddenjob.py apply-staged --limit N` only after the user has reviewed and staged each record. It runs the same prefill-by-default adapter and does not broaden submission authority.

## Coverage: a run that cannot see must say so (2026-11-29)

The Nov 2026 failure: every fetch in `hiddenjob.py` went direct-only, this VM's direct egress timed out on all external hosts for weeks, and each daily run read the frozen ledger as "no new postings" — the pipeline was blind and silent at the same time. Two mechanisms now make that failure class impossible to repeat quietly:

- **Resilient fetch — three routes (Mini route added 2026-12-05).** All HTTP goes through `urlopen_resilient()`: direct first, on a *transport* failure (timeout, URLError, connection error) the local resilient-egress proxy (`HIDDENJOB_PROXY`, default `http://127.0.0.1:8899`), and if that also transport-fails, the **Mac mini over SSH** (`_mini_fetch()`: ssh + curl executed on the Mini; `HIDDENJOB_MINI_ROUTE=off` disables the route). The third route exists because the first two are *not independent*: both traverse this VM's single gateway, whose onward-connection handling stalls for hours and kills them together — on the 2026-12-05 morning run all 16 sources were lost with both fallbacks nominally in place. The Mini has its own internet egress, and the fleet SSH config to it falls back between local paths, so SSH stays up exactly when VM egress is down. Probes that day, mid-stall: Greenhouse API — 18.1s direct / 4.9s proxy / 0.12s Mini; Ashby API and Hacker News — direct timeout, ~0.2s via Mini. The Mini route mirrors urlopen's contract: an HTTP status ≥ 400 raises `HTTPError` carrying the body; ssh/curl transport problems raise `URLError`; the caller's timeout bounds both the remote curl (`--max-time`) and the ssh invocation. HTTP responses and HTTPError are never rerouted on any leg — a real 404/403 is a measurement, not a transport failure, whichever route produced it. Localhost targets (the USAJOBS shim) use no fallback at all.
- **Circuit breaker (2026-11-30, extended 2026-12-05).** Direct-first *per request* was still not enough: on the 2026-11-30 morning run, VM direct egress was down again and every ATS board burned a full timeout before falling back, so the (then 240s) ATS phase deadline was exhausted by timeouts and 41 boards were deferred — blind again, with the fallback working. `urlopen_resilient` now trips a process-level breaker: the first direct transport failure marks the direct route down and **every later external request in the run goes proxy-first**. A dead route costs one timeout per run, never one per board. The same pattern extends to the Mini route: once a request has fallen all the way through to the Mini, `_mini_engaged` sends later external requests Mini-first instead of re-burning two dead routes each; if the Mini route itself transport-fails, the request falls back to the VM legs in case they recovered. Keep phase deadlines generous anyway (`--source-deadline 300 --ats-deadline 1800` in the daily job): a deadline's job is to bound a genuinely hung source, not to ration healthy ones. Regression tests: `BlindRunGateTests.test_circuit_breaker_*`, `MiniRouteTests.test_breaker_*`.
- **Coverage accounting + blind gate.** `cmd_sync` counts every source attempt as measured / failed / skipped and ends with a `COVERAGE:` line plus `last-sync-coverage.json` in the data root. A run is **blind** when failures outnumber measured sources. `hiddenjob.py report` surfaces `sync_coverage` and a warning when the last sync was blind.

Rules that follow, for any consumer of this tool's output:

- A blind run's absence findings are **void**. Never report "no new postings", "no newly actionable", or any zero from a blind run — report the blindness itself, as an alert, in the same run.
- Error/coverage gates evaluate **before** any healthy/no-change classification. Silence is only ever the output of a measured run.
- Regression tests live in `tests/test_hiddenjob.py` (`BlindRunGateTests`: all-sources-fail marks the run blind, transport failure falls back to the proxy, HTTP errors do not retry; `MiniRouteTests`, 2026-12-05: direct+proxy transport failure is served by the Mini route, HTTPError from any of the three routes is never rerouted, the Mini breaker engages, localhost is never Mini-routed, `HIDDENJOB_MINI_ROUTE=off` restores two-route behavior, and the ssh/curl plumbing parses its status trailer). Run the suite after touching fetch or sync code. A live sabotage check backs the unit tests: with `HIDDENJOB_FORCE_DIRECT_DOWN=1` and `HIDDENJOB_PROXY` pointed at a dead port, a bounded sync still measures its sources via the Mini alone — and goes blind with `HIDDENJOB_MINI_ROUTE=off` under the identical sabotage.

## Stated requirements are asks, not eligibility gates (2026-12-06)

A posting's stated requirements — a degree level, a years-of-experience figure, a named certification — are the employer's ask, not a bar the pipeline enforces on the person's behalf. When the person has relevant experience and directs applying (in a live session, or under a standing auto-apply authorization whose fit bar the posting meets), a stated requirement is never by itself a reason to stage instead of applying, and never a reason to report a posting as one the person is "ineligible" for. What stays absolute is truthfulness in the answers themselves: education and experience entries state exactly what the person's record supports (a direct "do you hold degree X" question is answered No when they don't, and the application continues), and numbers are never inflated to meet an ask. The only requirement-related stop is a form that demands a false attestation — a certification asserting a credential the person does not hold. Stop that application, leave it staged, and report the attestation as the blocker. (Origin: postings were repeatedly staged as "degree ineligible" even though the applicant's experience matched the work; the applicant's ruling, 2026-12-06: "Don't worry about the degree level because I have the experience.")

## Visa-related wording

The classifier labels wording as `perm-like`, `lca-like`, or `recruitment-notice-like`; it does not decide an employer's immigration practice or legal compliance. An LCA notice can describe a position already being filled and is not automatically an open role. Review the actual posting and application instructions.

## EEOC and DOL OFCCP case preparation

Use the centralized complaint ledger only when a person describes a possible employment-discrimination issue and wants to preserve source evidence. It is never an automated reporting system.

- EEOC: protected-basis employment discrimination. Start from the official [charge process](https://www.eeoc.gov/how-file-charge-employment-discrimination).
- DOL OFCCP: possible disability or protected-veteran discrimination by a federal contractor or subcontractor. Start from the official [complaint process](https://www.dol.gov/agencies/ofccp/contact/file-complaint). Record contractor status as unknown unless supported by a source.
- Create a draft only: `python3 hiddenjob.py complaint create --agency eeoc|ofccp --employer 'Name' --alleged-date YYYY-MM-DD`.
- Attach a captured posting: `python3 hiddenjob.py complaint evidence --case N --url <captured-url>`.
- Explain that a draft is not filed. The person chooses whether to use the official agency route and must review deadlines.

Never invent protected-basis facts, contractor status, dates, or allegations. Do not submit an inquiry, complaint, email, or application without the person's explicit confirmation at the final step.
