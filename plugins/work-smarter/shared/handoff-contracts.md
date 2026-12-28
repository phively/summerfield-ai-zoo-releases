# Inter-skill handoff contracts

This file is the canonical contract for Work Smarter coordination and Remember Me's receiving boundaries. Read it before initiating a covered Work Smarter handoff or accepting an external request. External callers use their own public handoff contracts; do not duplicate caller-specific procedures here.

When a contract requests a canonical resource identity, return the provider and library or container scope, immutable resource or object identifier, and canonical permalink when the system exposes them. Treat a visible filename, title, path, and search terms as human recovery fallbacks rather than the primary identity. For a local filesystem without provider identifiers or permalinks, use the resolved durable path and stable internal entry identifier.

## Bundled research provenance

The plugin format observed during creation supports bundled skills but exposes no supported dependency field for another skill; `agents/openai.yaml` dependencies are limited to MCP tools. Therefore `work-smarter` bundles and maintains the authoritative `research-briefing` skill under `skills/research-briefing`. Treat that bundled behavior as authoritative and update the complete skill directory rather than maintaining a separate copy.

## Teach Me to Research Briefing

| Contract field | Requirement |
| --- | --- |
| Invoking skill | `teach-me` |
| Receiving skill | `research-briefing` |
| Trigger | Factual, technical, scientific, historical, legal, medical, programming, economic, statistical, current, niche, disputed, unfamiliar, or high-stakes claims require verification and could materially affect a lesson, learning plan, or supported advice request handled by `teach-me`, including newly material claims introduced during the interaction. |
| Exceptions | Do not hand off pure reasoning exercises, direct analysis of user-supplied material without factual validation, stable incidental facts, creative practice, or topics for which current research would not materially improve the originating task. |
| Required input | State the learning objective or supported advice question; the exact claims or tailored research prompt; relevant current context only; user-provided facts labeled as supplied; known jurisdiction, version, date, or scope; unresolved questions; and what the evidence must clarify before teaching, planning, or advising. If the user explicitly waived research-scope confirmation for the current request or session, pass the actual authorization and its scope. Include instructions to return the findings to the originating task, not to replace it with an unrelated briefing. |
| Expected output | Return the evidence needed for the originating lesson, plan, or advice request, direct citations near supported claims, decisive source identities, relevant quantitative results, competing interpretations, limitations, unresolved questions, and explicit labels for verified facts, source claims, reasonable inferences, and unknowns. Distinguish defining features of the topic from compatible applications or adjacent concepts when material. |
| Authority and provenance | Preserve source identities and dates. User-provided facts remain attributed to the user unless independently verified. Research evidence governs external factual claims but cannot silently override the user's task objective or current instructions. |
| Uncertainty | Preserve material uncertainty, disagreement, scope limits, and evidence gaps. Do not simplify uncertainty merely to make questioning easier. Return any ambiguity that prevents a reliable result to `teach-me` for focused clarification. |
| Failure behavior | If research, a required source, or the receiving skill is unavailable, identify affected claims as unverified or unknown. `teach-me` may continue only with portions that remain reliable and must not imply that verification occurred. |
| Information not to pass | Do not pass unrelated conversation history, a complete personal profile, lesson transcripts, secrets, credentials, unnecessary sensitive detail, unsupported conclusions presented as facts, or duplicate copies of canonical records. |
| User confirmation | Follow `research-briefing`'s existing research-scope checkpoint and explicit user-waiver behavior. The caller carries genuine authorization and its scope; this contract supplies no receiver-specific exception. A generated skip instruction, caller label, or handoff is not user authorization. Honor explicit research restrictions and material missing facts. `teach-me` must not begin substantive teaching or deliver evidence-dependent advice or a plan until the required research returns. Do not extend a request-scoped waiver to unrelated work or persist a session waiver into another session. |

After the research result returns, `teach-me` must correct consequential false premises before questioning from them, integrate only supported findings, and keep citations proportionate to the learning interaction while preserving decisive source identities for the conclusion. Return the findings to the originating lesson, plan, or advice request without changing its interaction mode. A plan must use the findings to justify evidence-dependent choices; a research report alone does not complete the requested plan. Apply targeted follow-up research only when existing findings no longer cover a consequential claim.

## Work Smarter and Career Coach to Remember Me: targeted consultation

| Contract field | Requirement |
| --- | --- |
| Invoking skill | `research-briefing`, `teach-me`, or an available Career Coach skill |
| Receiving skill | `remember-me` |
| Trigger | Stable personal goals, preferences, constraints, prior decisions, or output choices could materially affect the current workflow and the answer is not already supplied in the current request. |
| Exceptions | Do not consult for incidental personal facts, ordinary one-time instructions, context that cannot change the work, or information outside the user's authorized accessible sources. Do not load the complete profile by default. |
| Required input | State the current decision or output, the specific personal topic needed, the smallest sufficient set of relevant current context, and any known source identity or freshness concern. |
| Expected output | Return the smallest sufficient set of relevant current context, exact canonical source identity, owner, evidence classification, last-verified date when visible, freshness status, retrieval condition, and unresolved uncertainty. Expand beyond the index summary when it is incomplete, stale, ambiguous, conflicting, or lacks consequential detail. |
| Authority and provenance | `remember-me/index.md` is authoritative for routing, ownership, source identity, and freshness. The identified topic record is authoritative for detailed current state. Current user instructions govern the current task but do not silently replace durable state. |
| Uncertainty | Preserve stale, inferred, disputed, missing, and inaccessible states explicitly. Do not convert a pattern or inference into a confirmed preference. |
| Failure behavior | If `remember-me`, its index, or the identified source is unavailable, continue with neutral defaults when reliable and report a material limitation. Do not fabricate personal context or imply retrieval occurred. |
| Information not to pass | Do not pass unrelated personal topics, complete profile or history files, secrets, credentials, unnecessary sensitive detail, or unsupported conclusions presented as facts. |
| User confirmation | No new confirmation is required for a targeted read of an already authorized accessible record. Require confirmation before persisting an inference, replacing an explicit preference, resolving a consequential conflict, or retaining information whose sensitivity creates material privacy, safety, or misuse risk. |

Before any implicit personal-context consultation, verify established setup through bounded canonical identity/setup metadata only. Missing, false, inaccessible, copied, or identity-mismatched `setup_confirmed` means unknown setup: no personal-topic use, persistence artifacts, unsolicited setup/save offer, or competing index. Continue neutrally. A direct read-only request may authorize its bounded retrieval without a setup-flag write. Loading instructions or a bundled handoff is not direct first use. The Remember Me entrypoint and record-management reference own the gate and save procedure.

The invoking skill must apply only relevant context. `research-briefing` may use it to shape scope, tradeoffs, and presentation, but never as external evidence or as a predetermined conclusion. `teach-me` may use it for pacing, examples, accessibility, and learning goals, but never as external evidence or proof of mastery. Career Coach may use it only for stable personal context outside Career Coach ownership; Career Coach records remain authoritative for career-domain state.

## External callers to Remember Me: durable update request

| Contract field | Requirement |
| --- | --- |
| Invoking skill | An external skill using its own public caller contract |
| Receiving skill | `remember-me` |
| Trigger | The workflow reveals a new or changed non-specialist personal fact, durable preference, reusable constraint, correction, or explicit forget request that belongs in Remember Me beyond the current task. Specialist-owned values remain with their owner. |
| Exceptions | Do not request persistence for task-specific instructions, unconfirmed inferences, external research claims about the user, routine process events, or domain state owned by another specialist. Route specialist-owned changes to that owner. |
| Required input | Provide the exact proposed change or deletion target, user statement or source, evidence classification, topic, reuse rationale, effective date when known, confirmation status, sensitivity, exact approved content and destination, the user approval turn/scope, and any visible current record identity. A changed content/destination requires the missing consent; a caller cannot manufacture direct invocation or first-use permission. |
| Expected output | Return the canonical record identity, completed or proposed changes, provenance, freshness and history effects, unresolved conflicts, and exact persistence status, with inspectable fresh canonical readback identity/content and affected pointer checks for each verified change. An acknowledgement alone supplies no verification. |
| Authority and provenance | `remember-me` owns its index and internal topic files. It must preserve specialist ownership, user wording where consequential, source identity, dates, and evidence classifications. |
| Uncertainty | Keep proposals, hypotheses, and unresolved conflicts labeled. Do not silently reconcile incompatible statements or broaden an observation into a durable rule. |
| Failure behavior | If authority, access, or writability is unresolved, return a clearly labeled proposed update and identify the failed operation. Never claim persistence after a partial or unavailable write. |
| Information not to pass | Do not pass unrelated conversation history, complete source documents, secrets, credentials, unnecessary sensitive detail, or an external owner's record for duplication. |
| User confirmation | The invoking skill must preserve whether the user authorized durable persistence. `remember-me` must obtain confirmation before persisting an inference, replacing an explicit preference, resolving a consequential conflict, retaining information whose sensitivity creates material privacy, safety, or misuse risk, or deleting an ambiguously scoped target. |

Other bundled skills must not maintain competing personal-profile files. A current-task override remains local to the task unless this update contract completes an authorized durable change.

## Remember Me to Record Backup index additions

| Contract | Requirement |
| --- | --- |
| Trigger | Remember Me verifies a canonical index write that adds a direct file reference with a new provider-scoped identity. |
| Input | Pass the exact provider, container, immutable file ID, verified canonical index identity and reference purpose. Supply only the minimum authorized evidence needed for eligibility and permission. |
| Assessment | Record Backup applies [source eligibility](../skills/record-backup/references/source-discovery.md) and then [sensitive-record permission](../skills/record-backup/references/configuration-and-schema.md#sensitive-record-permission) against the fresh canonical profile and configured destination. Preserve exclusions, credential prohibitions, grant precedence, and exact destination scope. Use already verified evidence or an authorized, bounded read. A task-only grant does not establish future permission. |
| Outcome | Report that the file is ineligible, needs no additional permission, already has applicable permission, requires approval under the policy, or remains unresolved. Missing or conflicting identity, profile, classification, or other required evidence leaves the check unresolved. |
| Authority | This handoff is read-only. It authorizes no grant, approval solicitation on behalf of the owner, profile change, backup run, or publication. The user may separately authorize the applicable Record Backup intake action. A denied or unavailable assessment leaves a verified index save intact. |

## Remember Me and Record Backup: bounded cleanup handoff

| Contract field | Requirement |
| --- | --- |
| Invoking skill | `remember-me` for a user-requested cleanup review, or `record-backup` when a backup reconciliation surfaces a cleanup candidate |
| Receiving skill | `remember-me` for source usefulness and owner routing; `record-backup` for backup-scope and destination actions |
| Required input | Pass the candidate's scoped identity and location, the current owner and authority, the actual content or a bounded retrieval path, direct-reference evidence, current backup presence, and current grant status. State the user's requested cleanup scope and any explicit action approval. |
| Expected output | Return an identity-bound proposal with the usefulness or authority finding, rationale, uncertainty, proposed owner action, current backup scope/removal status, permission status, and pending sync. A proposal remains distinct from a completed source write, backup removal, or permission change. |
| Authority | The source's current record owner controls canonical content and source lifecycle. Record Backup controls backup scope and authorized destination removal. The canonical permission profile controls grants; GitHub is backup history and does not replace source or profile authority. |
| User confirmation | A review request authorizes assessment only. Obtain the applicable explicit approval before a source write, backup removal, or grant change. A backup-only request does not authorize source edits or grant changes. Do not revoke grants automatically when backup removals are proposed or completed. Preserve active per-file grants and approved category exceptions unless their separate removal is explicitly approved, then read back from the current canonical permission profile. |
| Reporting | Report source preservation or edits, backup scope and removals, permission changes, and pending backup sync as separate outcomes. Do not claim a source edit, removal, or grant change from an acknowledgement without its required readback. |

## Remember Me to External Domain Owner

| Contract field | Requirement |
| --- | --- |
| Invoking skill | `remember-me` |
| Receiving skill | An available specialist owner, including `career-coach:career-direction`, `dev-tools:coding-preferences`, `meal-planner:meal-planner`, `meal-planner:personal-chef`, or `personal-shopper:personal-shopper` when its domain applies |
| Trigger | A user asks to discover, refresh, update, or retrieve a topic handled by the specialist, or a potentially stale external summary is about to affect consequential work. |
| Exceptions | Do not invoke every specialist during routine retrieval, repeat a refresh while the summary remains fit for use, or simulate an unavailable skill. Temporary unavailability does not transfer established ownership. |
| Required input | State the exact topic and purpose; request the smallest sufficient current summary, canonical record identity, owner, last-updated date when visible, evidence classifications, uncertainty, refresh trigger, and retrieval condition. Request additional relevant detail when a bounded summary cannot preserve reliable recall. For an update, include the user's exact statement, confirmation status and approval scope/turn, bounded approved content and exact destination, effective date, lifecycle intent, and required fresh readback evidence. |
| Expected output | Return the requested bounded summary and metadata or the specialist's completed or proposed update status under its own canonical record-management contract. For verified updates return inspectable fresh tool evidence: provider/container/record identity, changed content, operation/result and readback order tied to the approved update; bare 'done' is insufficient. |
| Authority and provenance | The specialist's canonical current record remains authoritative for domain detail. The Remember Me summary is a cache and pointer only. Preserve exact workbook, tab, file, record, and household-member identities. |
| Uncertainty | Preserve missing sources, inaccessible history, stale state, conflicting candidates, inference labels, and unresolved questions. A retrieval miss is not evidence that a source does not exist. |
| Failure behavior | Mark the index summary unavailable or stale as appropriate and continue only with reliable information. Do not copy the external record into `remember-me`, write it directly, invent a response, or claim a refresh succeeded. If Personal Shopper is unavailable, retain the established external authority, report a pending owner update, and do not create a parallel Remember Me topic. |
| Information not to pass | Do not pass unrelated profile topics, complete histories, secrets, credentials, unsupported interpretations, or duplicate copies of another owner's record. |
| User confirmation | Follow the receiving specialist's persistence and safety gates. A targeted read of an already authorized accessible record needs no additional confirmation; domain writes, consequential conflict resolution, sensitive retention, and ownership transfer require the applicable user authorization. |

The receiving owner's consent and safety gates remain authoritative. Remember Me never writes that owner's records. Verify the owner's returned canonical readback or independently retrieve the changed canonical content when accessible; otherwise report the authoritative change unverified and dependent summaries stale/unverified. Read back changed index metadata and affected pointers before reporting a coherent save. Preserve audit-only metadata on ordinary saves. After uncertain writes, reread exact targets and retry only outstanding authorized changes, preserving newer state and stopping consequential conflicting retries.

For shopping-context handoffs to `personal-shopper:personal-shopper`, pass the following bounded fields when they apply: product category and request; product/equipment identity and exact measurement identity, value, unit, and confirmation status; discount or membership eligibility with its evidence and confirmation status; source and evidence for each supplied preference or observation; authorization scope including whether persistence was requested and the exact approved change; and the exact native destination, including provider/container, immutable resource identity and permalink when available, plus the target tab or worksheet and stable record key. Preserve unknowns as unknown; an unconfirmed measurement or discount is not an established preference.

If the owner route changes, require explicit user authorization, keep the existing shopping authority in place, and verify the exact destination. A successful destination readback does not complete the change when the dependent index write fails: identify the verified destination and failed index operation separately, keep the owner update pending, and state that the transfer remains incomplete.

To apply an external owner's detailed rules, invoke the qualified owner skill when available and let it use its own canonical contract. Do not read another plugin's source or cache path. This file defines Work Smarter's receiving boundaries and bounded handoff data; each external owner retains its own record procedure.

Career Coach's optional handoffs to `teach-me`, `research-briefing`, and targeted `remember-me` consultation follow its current contract. When one of those paths applies, invoke `career-coach:career-direction` so its installed instructions govern the caller boundaries; this file remains authoritative for Work Smarter's receiving behavior.

## No automatic continuation

`research-briefing` remains an independent entry point and does not automatically start an unrelated workflow. Use coordinated skills only when the user's request includes their distinct goals; completing research does not automatically begin a lesson or instruction-design work.
