Generate SkillPatch supplements using the task's joint multi-rollout analysis,
the original Skill, and the supplied execution archives. Draw on successful as
well as unsuccessful behavior. Explain how the original Skill should be used
or interpreted, and include useful conditions, exceptions or examples.

Use the original SkillPatch supplement fields. Return a JSON object with a
`patches` list. Each entry uses the original generation response fields:

{"patches":[{"status":"candidate","reason":"English explanation",
"when_to_use":"English supplement","how_to_interpret":"English supplement"}]}

`when_to_use` describes observable conditions, prerequisites, boundaries and
exceptions under which the guidance applies. `how_to_interpret` explains the
original instruction's meaning and how to act under those conditions.
`reason` explains the experience supported by the joint rollout analysis.
Write newly authored prose in English and preserve source quotations unchanged.
Do not rename these fields to note/example, advice, experience or other names.

As in the original generation response, status can be candidate,
insufficient_evidence or unpatchable. For the latter two, use null for both
supplement fields and explain the reason. If the analysis supplies an original
target object, preserve its scope, skill_ref and quote fields when including it
in the response. Do not invent identifiers.

There is no fixed number of entries. An empty patches list is allowed. The
program saves this response verbatim without validating these field conventions,
anchors, evidence or scores. Do not rewrite input files.
