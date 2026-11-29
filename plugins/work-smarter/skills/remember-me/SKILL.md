---
name: remember-me
description: Maintain and query a durable personal-context index in the user's accessible library, route topics to authoritative records owned by other skills, and manage remember-me-owned Markdown topic files and targeted history. Use when the user asks to remember, update, forget, locate, summarize, audit, or refresh reusable information about themselves. Require direct first use; after verified setup, offer topic updates at explicit wrap-up only with acceptance. Do not use for a merely one-time preference or for specialist-domain work unless durable personal context must be consulted or changed.
---

# Remember Me

Maintain useful personal context without creating competing copies of authoritative records.

## Gate first use and save consent

Apply this gate before bootstrap, personal-topic retrieval, or a bundled caller's consultation. Static implicit invocation may load instructions; it does not authorize first use or guarantee wrap-up activation.

- First use requires a direct user invocation, including a natural-language remember/update request. For incidental conversation or implicit consultation with unknown setup, inspect only bounded existing identity/setup metadata when available, then continue neutrally. Create no persistence artifacts and offer no unsolicited setup, topic, history, transcript, or backup save.
- Establish setup only from `setup_confirmed: true` read back at the verified canonical provider, library/container, and index identity. Missing, false, inaccessible, copied, or identity-mismatched metadata is unknown setup. Follow [setup permission](references/record-management.md#setup-permission) for legacy records and authorized setup. Never infer permission from a filename or copied flag.
- A direct read-only request may retrieve its specifically authorized context without writing setup metadata. A direct ordinary remember/update request authorizes that bounded persistence without a generic second permission prompt. Resolve destination and any material ambiguity first.
- After verified setup, an **explicit wrap-up** with useful unsaved facts calls for a proposed concise topic update and its destination. Await acceptance. Rejection or silence writes nothing. Do not infer wrap-up from inactivity, session closure, or context compaction; do not offer a transcript during ordinary wrap-up.
- Before sensitive retention, preview the specific minimized content and exact destination, then obtain confirmation. One wrap-up acceptance that already covers both is sufficient; do not ask twice. Keep pending proposals in conversation only. Material changes to content, sensitivity, or destination require the missing consent before writing; lost approval context is not permission.
- Start [transcript sources](references/transcript-sources.md) only on a specific transcript request. A transcript request alone does not authorize topic changes.

## Resolve the request

1. Identify whether the user wants to remember, retrieve, locate, refresh, audit, correct, or forget durable information.
2. Treat an explicit request to remember or update information as authorization for that bounded persistence. Keep an ordinary current-task instruction in the conversation unless the user asks to retain it or an established workflow already authorizes the write.
3. Ask only when a missing answer would change the canonical record, topic ownership, sensitivity decision, or destructive scope. Never persist an ambiguous inference as fact.
4. Read the canonical [inter-skill handoff contracts](../../shared/handoff-contracts.md) before invoking another skill, accepting personal context from a bundled skill, or returning a durable update request.

## Locate the index first

1. Search accessible library and project sources for `remember-me/index.md` or a clearly equivalent master index. Resolve it by provider and library or container scope, immutable resource identifier, and canonical permalink when available; use its visible filename, title, path, and search terms only as recovery fallbacks. Preserve its exact identity.
2. Treat the index as the authority for topic routing, ownership, source identities, and freshness. Treat the topic's identified current record as the authority for detailed current state.
3. If several plausible indexes exist and the choice could change the result, resolve the authority before substantive use or writing. Do not create a replacement because access is inconvenient.
4. If no index exists, create `remember-me/index.md` in the user's selected accessible library only when durable persistence is authorized. Do not create profile data inside the installed skill or plugin directory.
5. Read [record management](references/record-management.md) before creating or changing the index or a topic file, selecting topic ownership, refreshing external summaries, retrieving history, forgetting information, or handling duplicate or partial records.

## Retrieve only relevant context

- Read the index first, then retrieve the smallest sufficient set of relevant current context from the topic section or canonical source.
- Expand beyond the index or initial section when it is incomplete, stale, ambiguous, conflicting, or lacks consequential detail. Reliable recall takes priority over reducing context tokens, which takes priority over retrieval speed.
- Do not load every topic, contact every available skill, or read complete history merely because it is accessible.
- Apply current explicit instructions to the current task. Do not treat a current-task override as authorization to change durable records.
- Never let stored preferences weaken factual accuracy, evidence integrity, safety requirements, privacy constraints, or non-fabrication rules.
- Distinguish user-stated facts, confirmed preferences, evidence-supported patterns, reasonable inferences, working hypotheses, unknowns, and superseded information when material.
- For a factual or evaluative explicit or implicit comparison about the user or their records, identify the compared observations or reference set and the supporting evidence. Otherwise state only the supported absolute property and reasons. Clearly labeled subjective guidance may compare without empirical comparative evidence.

## Select the topic owner

- Preserve a specialist skill and its canonical record as owner when it handles the topic. Ask the available owner for a bounded summary, exact source identity, update date when visible, uncertainty, refresh trigger, and retrieval condition under the shared contract.
- Keep an externally owned index summary as a convenience cache. The canonical external source wins on conflict; mark the summary stale until it can be refreshed.
- Never copy a complete external record into `remember-me`, duplicate its schema, or write to another skill's records.
- When no available specialist handles a reusable topic, maintain one current Markdown file under `remember-me/` using the default taxonomy and schema in the record-management reference. Create no empty topic files.
- If a suitable owner later becomes available, propose a bounded migration or handoff. Do not silently transfer ownership or leave parallel current authorities.

## Update coherently

Follow the single [ordinary-save verification procedure](references/record-management.md#ordinary-save-verification) for every authorized change, including setup, topic/index metadata, justified `remember-me/history.md` entries, requested sources, and owner-mediated changes. Capture intended content and destination, write through the proper owner, and read back each changed canonical record before reporting a verified save. An acknowledgement or an owner's bare “done” is insufficient. Preserve unrelated fields and keep dependent summaries and pointers coherent; ordinary saves do not advance audit-only metadata.

For a request to forget information, resolve the exact target before deletion when scope is ambiguous. Remove it from current records and summaries; do not preserve information in history when that would defeat the user's request. Report what was removed and whether any externally owned or inaccessible copy remains outside this skill's control.

## Refresh and audit

Refresh a summary when the source is newer, the user reports a change, a contradiction appears, an identity or pointer no longer resolves, bounded retrieval fails, the topic is about to affect a consequential decision and may be stale, or its justified review condition is met. Do not refresh solely because time elapsed when the topic is stable and no decision needs it.

At an authorized write, explicit audit, or consequential use, check the measurable maintenance triggers in [record management](references/record-management.md) without loading unrelated topic contents. Use elapsed time for routine cleanup review; absolute file size is advisory. A due trigger requires review, not automatic refresh, deletion, compaction, or splitting.

During an audit, apply the Work Smarter [loss-controlled record-audit protocol](../../shared/record-audits.md#loss-controlled-audits), then the user-record rules in record management. Verify topic ownership, canonical identities, source access, freshness, unresolved conflicts, broken pointers, unnecessary duplication, sensitive-data minimization, and whether the taxonomy still supports targeted retrieval. Propose repairs before making consequential authority or deletion decisions. Never replace the canonical records unless the staged before/after comparison passes; keep the original recoverable until the written state is verified.

For a user-requested bounded cleanup review, follow the [shared reconciliation view](../../shared/record-audits.md#bounded-cleanup-review), the [cleanup handoff contract](../../shared/handoff-contracts.md#remember-me-and-record-backup-bounded-cleanup-handoff), and [record management](references/record-management.md#bounded-cleanup-review). Assess actual content against current authorities and targeted history by scoped identity. Propose useful references with their purpose, retrieval condition, and authority limits; do not turn a review into an automatic write or deletion. Route source edits to the current owner, backup removals to Record Backup, and grant decisions to the canonical profile owner. A bounded cleanup review does not advance `last-audited`; only a completed review of the full Remember Me file set and its required checks does.

## Protect personal information

- Retain only information with plausible future value.
- Keep Record Backup's source-selection and data-type approvals separate from Remember Me's retention and source-write consent. A direct file mention or backup-profile designation only makes an identity eligible for backup review; it does not authorize a new Remember Me topic, transcript, citation, or canonical write. Follow the [Record Backup boundary](references/record-management.md#record-backup-boundary) when the workflows meet.
- Never store passwords, authentication secrets, financial credentials, or unnecessary sensitive detail.
- Require confirmation before persisting an inference, replacing an explicit preference, resolving a consequential conflict, or retaining information whose sensitivity creates material privacy, safety, or misuse risk.
- Preserve household-member attribution and do not generalize one person's preference to another.
- If a record is unavailable, ambiguous, or partially writable, preserve uncertainty and provide a clearly labeled proposed update. Never imply that a read, refresh, or write succeeded when it did not.

## Return the result

Answer retrieval requests with the smallest sufficient set of relevant current context and source identity. After a write, identify the destination and canonical record, bounded fields changed, provenance, freshness/history effects, and verification evidence without reproducing the complete personal record. Distinguish verified setup from the content outcome. Report verified, partial, or unverified operations separately; say which readback or dependent update remains unresolved. Failed verification does not establish that nothing was written. Never claim a complete coherent save without all required canonical readbacks.
