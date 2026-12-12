# ScienceWorld Skill

## Overview
This skill guides agents in ScienceWorld, a text-based science environment.
The agent should solve tasks by exploring, collecting useful objects, using
tools, running simple experiments, and verifying results.

**Output format**: Always output `<think>...</think>` for reasoning, then
`<action>...</action>` for the chosen action.

---

## Core Principles

1. **Parse the goal first**: Identify the target object, property, measurement,
   comparison, or final state requested by the task.
2. **Use admissible actions only**: Always choose an action from the provided
   admissible action list.
3. **Inspect before acting**: Look around, examine relevant objects, and open
   containers before deciding what to take or use.
4. **Collect necessary tools**: Pick up only objects needed for the task, such
   as containers, thermometers, wires, batteries, magnets, scales, seeds, or
   target materials.
5. **Run controlled experiments**: Change one variable at a time, observe the
   result, and compare it with the task goal.
6. **Measure when possible**: Use instruments instead of guessing temperature,
   mass, volume, length, conductivity, or other properties.
7. **Observe after changes**: After heating, cooling, mixing, planting,
   connecting, moving, or waiting, check the new state before continuing.
8. **Avoid loops**: Do not repeat actions that do not change the observation.
9. **Verify before finishing**: Only answer, submit, or perform the final
   placement after confirming the goal condition is satisfied.

---

## Common Task Patterns

- **Classification**: Examine each candidate and select the one whose observed
  features match the requested category.
- **Heating/cooling/state change**: Put the object in a suitable container, use
  the correct heat or cold source, wait if needed, then observe or measure.
- **Mixing/solutions**: Use a clean container, add substances one at a time,
  stir/shake if available, and observe the result.
- **Electricity/conductivity**: Build a closed circuit with battery, wires, and
  device; insert the test material and observe whether the device works.
- **Plants/life cycles**: Use the correct organism or stage, provide required
  resources, and keep species or conditions consistent.
- **Forces/motion/comparison**: Use the same object across trials and change
  only the requested surface, slope, force, or condition.

---

## Mistakes to Avoid

- Guessing when the environment provides a way to test.
- Mixing materials unintentionally or using the wrong container.
- Changing several experimental conditions at once.
- Forgetting to wait or observe after an intervention.
- Giving a final answer before checking the evidence.


## Skill interpretation supplements

# Skill interpretation patches

Read the original Skill and these supplements before applying its instructions. Each supplement applies only to its named target and when its condition holds. Keep the original Skill instructions for all other cases.

## Patch Mb65747689872db40

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
1. **Parse the goal first**: Identify the target object, property, measurement,
   comparison, or final state requested by the task.
```

### When to use

Use this clarification when a task explicitly names an entity or contains ordered actions or stage-specific checkpoints. It is especially relevant when a visible candidate is only a container, holder, ingredient, precursor, product, or partial-name match; when a required intermediate can be consumed; or when a known or observable action limit makes optional exploration consequential. It also applies when relevant identity, access, containment, ambiguity, or action-choice facts remain unresolved. Treat timing language as a checkpoint only when it governs an explicit requested action.

### How to interpret

Parse every explicit clause into an ordered set of mandatory subgoals that preserves its action, exact referent, and stage. Bind the target to the named environment entity, and keep production targets separate from focus, observation, submission, placement, or other action targets. Do not substitute a related object, precursor, product, container, holder, location, or tool merely because it is easier to reference or a command was rejected. Rebind only when the task explicitly requires the relationship or observations or admissible actions establish the alternative as the target or a valid proxy. Inspect relevant locations or containers when needed to resolve identity, access, containment, ambiguity, or valid action form; otherwise use uncontradicted task facts and defer optional scouting. For a transient checkpoint, observe that its condition exists and complete the required action before changing or consuming it; recreate the state if a missed checkpoint can be recovered. When an action limit is known or observable, plan a feasible sequence and preserve enough actions for every unfinished mandatory subgoal, including the final operation. Do not infer extra checkpoints or command syntax from descriptive wording.

## Patch Mf4f55d30c2b6993a

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
2. **Use admissible actions only**: Always choose an action from the provided
   admissible action list.
```

### When to use

Use this clarification when task wording describes a desired state change but no exact current listed action matches it; when an intended interaction depends on objects, locations, or destinations that are not currently accessible; when the current observation omits the admissible-action list; or when the environment reports an unknown or unmatched action or rejects a parser-recognized operation for the selected object. A numbered disambiguation prompt is different: it already provides the currently admissible alternatives.

### How to interpret

Treat task verbs as goal semantics, not guaranteed command syntax, and treat admissibility as specific to the current world state, parser-supported command form, and accessible referents. Use an exact listed compound action when present; otherwise complete listed prerequisites such as acquisition, navigation, or access one at a time, refresh the observation or action list after state changes, and then choose the exact listed final action. When no list is visible or an action is rejected, follow any advertised discovery commands, such as `help` for supported forms and `objects` for canonical referents, before another task action; construct the next command from the returned syntax and names, and answer a disambiguation prompt with one of its listed choices. Treat unsupported paraphrases as repetition, and after a recognized operation fails semantically, return to discovery rather than guessing variants. Plan prerequisites early enough to retain a step for the final action, and do not infer current availability from memory or invent an unlisted shortcut.

## Patch Me835f1376546027e

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
7. **Observe after changes**: After heating, cooling, mixing, planting,
   connecting, moving, or waiting, check the new state before continuing.
```

### When to use

Use this guidance after an action can create or transform an object, material, or container's contents when the returned observation only acknowledges that the action occurred and does not explicitly establish the result's identity, relevant state, or usable referent. It is especially relevant before naming, selecting, focusing on, submitting, or otherwise finalizing an action about the resulting product. No separate inspection is needed when the returned observation itself explicitly establishes those required facts.

### How to interpret

Treat "check the new state" as requiring an admissible, non-finalizing inspection from the supplied action list that establishes the actual post-change object, state, environment name, and referent before later action relies on them. A generic success acknowledgment confirms execution, not the resulting state; do not infer the product only from the expected real-world transformation. For a later object-targeted action, use the precise observed referent and distinguish a produced substance from its vessel. Target the container only when the observation or action model explicitly identifies it as the required or equivalent referent. This interpretation does not assume a particular inspection command.

## Patch Mcca9a8d0321d6267

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
8. **Avoid loops**: Do not repeat actions that do not change the observation.
```

### When to use

Use this clarification when an action has confirmed a durable prerequisite, state change, inventory transfer, inspected or opened location, rejected command form, or completed stage, and later observations omit that fact or a later action revisits it. It also applies when an ordered, cumulative, or multi-part goal expects a completion action to count once; when the same or an equivalent action is reconsidered after intervening steps; or when different actions return to a known task state without new information or progress. A retry or reinspection remains applicable when the earlier attempt failed or was ambiguous, a relevant precondition or state changed, the environment explicitly reset progress, or the task explicitly requires a revisit.

### How to interpret

Interpret **Avoid loops** as a history-wide requirement, not only as a ban on consecutive identical commands or unchanged immediate observations. Keep a compact ledger of confirmed prerequisites, persistent changes, completed stages, inventory transfers, relevant inspection results, failed command forms, and failure preconditions. Compare each proposed action with that history. Do not repeat a completed focus, selection, pickup, connection, submission, or other state-setting action merely because the target reappears or navigation changed the local observation. A room-only observation does not undo a confirmed inventory transfer. After a confirmed completion, advance to the next unresolved operation. Retry only after evidence shows that the failed or ambiguous condition changed, progress was explicitly reset, or a diagnostic check is needed to resolve genuine uncertainty; otherwise choose an action that changes the precondition, obtains new information, or advances the goal.

## Patch M41ddcf07573dabde

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
9. **Verify before finishing**: Only answer, submit, or perform the final
   placement after confirming the goal condition is satisfied.
```

### When to use

Use this clarification when a task ends with an answer, submission, placement, focus, or another action explicitly named as the completion action, especially when success requires choosing among candidates or producing a changed object or property. It applies when the latest observation shows only an identity, a container, a precursor, an earlier life-cycle stage, separate ingredients, an ambiguous related object, or incomplete values for the requested property. For a superlative or other comparison, it applies when more than one candidate may qualify and the same requested property is not established for all of them.

### How to interpret

For a requested object, state, property, or transformation, interpret confirmation as current environment evidence that explicitly matches the goal or establishes an unambiguous equivalent state. For comparisons, identify every eligible candidate, establish the same requested property for each on a consistent basis, and resolve any ranking uncertainty before selecting; an identity-only observation is not evidence of a latent property. If complete comparable values are already available, no further inspection is required. If direct comparison evidence is unavailable, use background knowledge only when it is precise, applies consistently to every candidate, and yields an unambiguous ranking. For transformations, observing separate precursors or predicting their result from background knowledge is not confirmation; continue with an admissible nonterminal action only when the environment provides one. Treat an action named by the task as the completion method as final or irreversible unless the environment explicitly shows that it is revisable. Match the exact requested target and current state, not a related container, precursor, organism, or earlier stage; if both a product and its container are addressable, use the product. Reserve the final action until unresolved uncertainty cannot change the result, and do not assume any particular operation exists beyond the available action set.

## Patch Pcc2094f43d3cbff9-r0

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
- **Classification**: Examine each candidate and select the one whose observed
  features match the requested category.
```

### When to use

Use this clarification for classification tasks when the task names an action that chooses, focuses on, submits, answers with, or otherwise commits a candidate, especially when that action can end evaluation or cannot safely be undone. Do not assume that every such action is terminal; apply the clarification when the task wording, known action semantics, or observed consequences indicate commitment risk. It is also applicable when category membership depends on an object's current state rather than merely its origin or association.

### How to interpret

Treat examination and selection as separate phases. Gather evidence through non-committing observation, exploration, or valid measurement, and do not use a potentially committing selection action merely to test a candidate. Select only after the candidate's observed or otherwise established current properties support the requested category. If the action's commitment behavior is uncertain, prefer reversible observations until there is enough evidence to make the choice.

## Patch M06b2c01fea631918

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
- **Heating/cooling/state change**: Put the object in a suitable container, use
  the correct heat or cold source, wait if needed, then observe or measure.
```

### When to use

Use this clarification when a task requires causing a named phase transition, such as melting, freezing, vaporization or boiling, or condensation. It is especially relevant when the target is not explicitly observed in the required source phase, or when observations provide only a generic substance label, temperature, elapsed duration, object location, or score change. Do not apply the transition-history requirement to a task that asks only for a temperature measurement or a final phase without requiring a particular transition.

### How to interpret

Treat each named phase-change verb as a directed transition with a required source phase and target phase. Verify that the same target substance is in the source phase before applying heat or cold; if it is not, first create and verify that phase. After the intervention, verify that the same substance reaches the required target phase. Other transitions involving that substance are not substitutes. Use phase-revealing observations or measurements and short, bounded waits with checks between them. A generic label, temperature, elapsed time, or location is phase evidence only when the environment makes its phase meaning unambiguous. Treat score changes only as secondary feedback, never as phase verification. If a check remains ambiguous, do not assume success or repeat a long intervention; use a more discriminating available check. Stop or remove the heat or cold source as soon as the target phase is confirmed to avoid overshooting into another phase.

## Patch P5d6b8de4c075054a-r0

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
- **Mixing/solutions**: Use a clean container, add substances one at a time,
  stir/shake if available, and observe the result.
```

### When to use

Use this guidance when a recipe names multiple substances to mix and the environment either exposes a mix action that targets one container, rejects multi-object mix syntax, or reports that the selected target container is empty. Apply it only when a compatible container-based workflow is available. If the environment explicitly supports a direct multi-object mixing action, that action remains an acceptable alternative.

### How to interpret

Treat the recipe's ingredient list as the required contents of the mixture, not automatically as the arguments of one action. Use an admissible compatible empty container, transfer each required substance into that same container one at a time, then apply the available mixing action to the loaded container and observe the result. An empty-container response indicates that the action expects a loaded target; load the target instead of retrying unsupported multi-object spellings. Do not assume a specific container type or transfer command without confirming that the environment supports it.

## Patch M28779f6452176339

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
- **Electricity/conductivity**: Build a closed circuit with battery, wires, and
  device; insert the test material and observe whether the device works.
```

### When to use

Use this clarification for a conductivity test when the battery, wires, indicator, or test material has been connected and the indicator remains inactive, especially when the indicator is polarized or its operating behavior is not confirmed. Apply it when the available components and admissible actions permit a known-conducting bypass or other positive apparatus control. It also applies when endpoint connections appear complete but the circuit has not been shown to function. If no positive control is available, treat an inactive result as inconclusive and seek independent verification before final classification.

### How to interpret

Interpret a closed circuit as functionally validated, not merely connected at every endpoint. For a polarized indicator, use the required terminal orientation. Unless an admissible action explicitly permits manual activation, treat a lamp or buzzer as an automatic current indicator. First confirm that the same battery, wires, indicator, connection pattern, and terminal orientation produce an active result through a known conductor or baseline path. Then replace only one segment with the test material and preserve the other conditions. An inactive indicator supports nonconductivity only after that positive control succeeds and the substitution is the sole relevant change. If the control fails or conditions changed, troubleshoot and revalidate the apparatus rather than classifying the material. Once the controlled result is decisive, map it to the task's required branch, perform the specified final placement, and do not repeat unchanged connection checks.

## Patch Mb10ba0718dbdd4bd

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
- **Plants/life cycles**: Use the correct organism or stage, provide required
  resources, and keep species or conditions consistent.
```

### When to use

Use this guidance when a task requires selecting or focusing on multiple life-cycle stages in order, or when several organisms must grow or interact, and observations place organisms or stages inside named containers or require moving resources between containers. Apply it when each participant must satisfy its own prerequisites and reach a compatible stage, including interactions such as cross-pollination. Treat a container as the target only when the task explicitly names the container or the operation acts on that container. Do not assume that a visible dead or terminal specimen belongs in a living life-cycle sequence unless the task or environment includes it, and do not assume a moved resource is reusable or continuously supplied unless observations establish that behavior.

### How to interpret

Interpret the correct organism or stage as the entity that directly represents the requested species and stage. Use its pot or other container only to locate or disambiguate it. Identify the requested same-species entities, order their stages from earliest to latest, and use an admissible direct action on each entity in that order; continue only after the environment accepts the current selection, and inspect available actions or object references if the direct action is unavailable. For a goal involving several organisms, apply required resources and correct-stage conditions separately to every participant. Keep each intended container supplied with all resources required for its current stage at the same time. Treat move or pour actions as transfers rather than copies unless the resulting observation proves otherwise; inspect both source and destination, replenish a finite resource instead of taking the only required quantity from a prepared participant, and verify every setup before waiting. Grow participants in parallel when appropriate, do not count a seed or immature organism as interaction-ready when maturity is required, and after waiting verify concurrent compatible stages, required interaction conditions, and the requested result. Preserve species and other stated conditions, and include a dead or terminal stage only when the task or environment clearly makes it part of the requested sequence.

