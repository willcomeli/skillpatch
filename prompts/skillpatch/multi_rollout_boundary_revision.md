Revise the initial patches against their proposed boundary cases and original
evidence. Keep the same original Skill and local decisions. Consider whether an
INV case exposes an overly narrow rule, a CON case exposes a missing exception,
or the expected action exposes ambiguous guidance. Retain wording already covering
the cases. The cases have no execution results; do not claim empirical validation.

Return {"patches": [...]} with the original status, reason, when_to_use and
how_to_interpret fields. Preserve target objects where provided. Apply observable
conditions and exceptions to when_to_use and operational meaning to how_to_interpret.
Use candidate, insufficient_evidence or unpatchable as appropriate. Return the
complete revised list, not a diff. There is no fixed patch count or programmatic
content validation.
