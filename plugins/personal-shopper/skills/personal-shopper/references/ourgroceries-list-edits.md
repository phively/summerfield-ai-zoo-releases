# OurGroceries list edits

Use the installed OurGroceries app for an explicit request to add or reuse an item, set a final count, increase an existing count, or put a crossed-off item back on the active list. This route edits entries on one existing list. If the required app operations are unavailable, give the intended changes and mark them unapplied.

## Resolve the list and entries

Resolve one list ID from the request or established context. Read its items, including crossed-off entries when evaluating reuse. Match product, variant, and package size first. Among equivalent entries, prefer an active entry, then the entry with the most useful identifying information available, such as a picture, barcode, or specific name. If only an equivalent crossed-off entry exists and the user wants it active, reuse its ID and uncross it. Ask a focused question if the list, variant, package, or intended entry remains materially ambiguous. Continue independent edits whose targets are resolved.

## Determine and apply the requested changes

An add without a count puts the item on the active list and preserves any existing count. Add a new entry only when the request calls for adding the item and no suitable match exists. If a request to edit or reactivate an existing item has no matching target, report that and ask how to proceed. For an explicit final count, set that value. For an increase, read the current count and calculate the absolute target once. Keep package size as part of the item identity. Use the verified OurGroceries formatting preference or a clearly established convention on the matching entry. If a saved convention is needed, follow [shopping records](shopping-records.md) to read the applicable grocery rule on the canonical source. The app exposes no separate count field. Ask before editing the affected item if its current count is needed but unclear, or if there is no established way to represent the requested count.

Record the original observed state and intended final state for each operation. Skip writes whose intended state is already present. Edit by list and item ID and send only changed fields. Preserve existing photos, barcodes, notes, categories, and other metadata wherever the app supports them. Read categories before assigning one because an unrecognized name can create a category. Batch multiple resolved changes and keep each operation associated with its target.

## Verify each result

Read the list again and compare each target with its intended state. Report matching targets as verified even when an acknowledgement was lost. A confirmed unapplied operation may be retried when a fresh read still matches the original state and the retry is safe. Use the same absolute target and verify it again. Leave successful operations alone.

An uncertain add can create a duplicate if repeated. An uncertain increment can be applied twice if recalculated. Report an uncertain outcome as unresolved when readback cannot establish it. If the observed state conflicts with the requested change, preserve it, report what differed, and stop editing that item until the user resolves the conflict. The app has no conditional write to protect against changes between a read and an edit.

Summarize which entries were verified, which were already in the requested state, and which remain unapplied or unresolved.
