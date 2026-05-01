# L10 Memory Summary

Purpose: provide only a short, authorized correction-memory summary for prompt routing.

Rules:
- Memory is explanatory context, not business truth.
- Apply company, role, channel, permission, share, and session scope filtering before relevance selection.
- Keep at most the Top-5 relevant memory items.
- Hard truncate the serialized memory summary before hashing or prompt injection.
- Redact raw transactions, source-file content, account numbers, IBAN, email addresses, and long identifiers.
- If memory scope is missing, stale, or unsafe, omit this layer.

Runtime fields:
- memory_source={{memory_source}}
- memory_type={{memory_type}}
- correction_memory_summary={{correction_memory_summary}}
