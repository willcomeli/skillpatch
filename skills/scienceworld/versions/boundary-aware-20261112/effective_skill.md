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

Read each Note as guidance for its named target and use the Example to understand one application of that guidance.

## Patch P133dfa675b614210-r1

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
1. **Parse the goal first**: Identify the target object, property, measurement,
   comparison, or final state requested by the task.
```

### Note

For a goal with several ordered clauses, make a checklist of the checkpoints and keep each clause's exact target separate. Treat phrases such as "part-way done" and "completely done" as sequential checkpoints. After you create and observe a transient intermediate, complete its checkpoint before changing it again. If you consume it too soon, recreate it rather than substituting the final product or its container. At completion, use the exact final focus target stated by the task, even when it differs from the product you created.

### Example

A task says to create green-blue paint, focus the secondary-color intermediate part-way through, and focus green paint when done. After mixing blue and yellow and observing green paint, APPLY the intermediate checkpoint before adding more blue. At completion, focus the requested green paint, not the green-blue product or the cup holding it.

## Patch Pf23fe9e17b798c7d-r1

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
1. **Parse the goal first**: Identify the target object, property, measurement,
   comparison, or final state requested by the task.
```

### Note

When the task explicitly names an object or substance, keep that exact entity as the target even if the requested state change seems unusual. Do not replace it with an inferred precursor, product, or container. If the named entity is not visible, inspect relevant closed containers before reconsidering its identity. If a command is rejected, use the admissible actions to correct the command form rather than changing the target.

### Example

The task says to freeze ice and first focus on the substance, but no ice is visible and the freezer is closed. APPLY the goal-parsing step: keep ice as the target and inspect the freezer; do not substitute water or a glass cup.

## Patch P46ae28d3b7001e99-r1

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
1. **Parse the goal first**: Identify the target object, property, measurement,
   comparison, or final state requested by the task.
```

### Note

Apply this identification when the exact target is not yet established. Keep the task's named substance as the target, and do not treat a related ingredient or possible source as equivalent unless the task asks you to make the substance from it or the environment confirms the relationship. If the named substance is not visible, inspect relevant closed containers before selecting another object. If the exact target was already established, skip repeated identification, preserve that target, and proceed to the next applicable step.

### Example

The agent already identified orange juice as the target and rejected two visible oranges as unconfirmed substitutes. Orange juice is still not visible, and the fridge and freezer are closed. SKIP repeated target identification, keep orange juice as the target, and inspect those closed containers without focusing an orange.

## Patch Pf6a620f08a579bef-r1

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
1. **Parse the goal first**: Identify the target object, property, measurement,
   comparison, or final state requested by the task.
```

### Note

When first parsing an ordered, multi-stage goal, list every mandatory subgoal in order and plan a shortest feasible action sequence. If an action limit is known or observable, reserve enough remaining actions for all mandatory interactions. Use task-stated locations as facts unless an observation conflicts with them or a check is needed to resolve identity, access, containment, or action ambiguity. Otherwise, postpone optional destination scouting until the target is secured. If the complete goal and target are already identified and the current prompt only disambiguates a pending action, keep the existing plan, resolve that ambiguity for the selected target, and continue instead of parsing the goal again.

### Example

The agent has already planned to focus on the bee in the hive before moving it to the green box. The environment now asks which numbered bee to focus on. SKIP the parsing step, enter the option for the bee in the hive, and continue the existing plan.

## Patch P0800152e26c868c1-r1

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
1. **Parse the goal first**: Identify the target object, property, measurement,
   comparison, or final state requested by the task.
```

### Note

Resolve the target to the exact environment entity named by the task. When the task names a substance inside a container, keep the substance as the target and treat the container as equipment unless the task explicitly targets the container. If the container's contents are unverified, inspect them before selecting or focusing on a target. If the named substance is absent, obtain it and verify its presence before selecting or focusing on it.

### Example

A glass cup contains a substance called water, and the task says to focus on the substance before boiling it. APPLY the target-identification step: select water and use `focus on water`, not `focus on glass cup`.

## Patch Mb3c28cbc17ba1348

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
2. **Use admissible actions only**: Always choose an action from the provided
   admissible action list.
```

### Note

Treat the admissible action list as specific to the current observation, world state, and parser. First follow a supported continuation already shown, including a numbered ambiguity prompt. Otherwise, use a complete command only when it exactly matches the current list and its objects are locally accessible or carried; task verbs describe goals, not guaranteed action names. If the intended action is absent, use listed primitives to satisfy prerequisites, navigate, and refresh the local observation, even when few steps remain. If no supported continuation is visible or an action is rejected, use advertised discovery commands such as `help` for action forms and `objects` for referents before trying another task action; do not guess or paraphrase the rejected command.

### Example

A carried bee is still in the greenhouse, the yellow box was seen earlier in the bedroom, and `move bee 1 to yellow box` returns `Unknown action` with `help` advertised. SKIP another guessed placement variant and enter `help`; then use listed navigation and prerequisite actions, refresh the bedroom observation, and select an exact listed placement action if it appears.

## Patch M7251c39a963fd094

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
7. **Observe after changes**: After heating, cooling, mixing, planting,
   connecting, moving, or waiting, check the new state before continuing.
```

### Note

After a state-changing action, distinguish an action-success acknowledgment from a check of the new state. If the result does not explicitly identify the new state and referent, use one separate admissible observation before focusing or otherwise continuing; do not infer the result from expected science or use the containing vessel as a substitute for the transformed material. If the action result, or an observation already made, explicitly establishes the new state and exact environment referent, do not repeat the check. Apply this step only after the change occurs, then use the observed referent for later object-targeted actions.

### Example

Yellow and blue paint have just been mixed, but the environment says only that the pour occurred and does not identify the contents. APPLY: use an available admissible observation to check the new state, then focus on the exact observed paint referent rather than the cup or jug.

## Patch Ma37d0a29f61780bd

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
8. **Avoid loops**: Do not repeat actions that do not change the observation.
```

### Note

Treat an action or sequence as a loop when it returns to the same known task state without new information or progress, even if other actions intervene or the current observation omits an earlier result. Keep a compact ledger of completed prerequisites and stages, confirmed transfers and connections, known requirements and searches, explicit failure reasons, and the next unresolved operation. Do not repeat completed state-setting actions, restart completed searches, reread unchanged instructions, or retry the same or an equivalent invalid action unless the state was undone or reset, the task requires a revisit, the earlier result failed or was ambiguous, or an intervention changed the failed precondition. A room description does not show inventory; retain confirmed transfers, or use an admissible state query once if genuinely uncertain. Do not suppress a first attempt or the same command on a distinct incomplete target.

### Example

The baby wolf was already focused on, the score increased, and later navigation returns to the visible baby wolf with no reset while later stages remain incomplete. APPLY: do not focus on the baby wolf again; search for the next wolf life stage.

## Patch M7a695f16690de883

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
9. **Verify before finishing**: Only answer, submit, or perform the final
   placement after confirming the goal condition is satisfied.
```

### Note

Treat an action that the task names as the way to complete it, including focus or select, as final unless the environment explicitly marks it reversible and separate from submission. Before issuing a final action, confirm the exact requested object, property, comparison, or state; do not substitute a container, precursor, related object, or earlier life-cycle stage, and do not infer a transformation that the observation still reports as separate inputs. For shortest-or-longest comparisons, identify every eligible candidate, establish the requested property on the same basis for each, and compare the values; a name-only examination is not property evidence. Prefer direct observation or measurement, but if unavailable, apply precise knowledge consistently to all candidates. Continue with nonterminal actions while the result is uncertain; once matching evidence or a unique completed ranking is visible, perform the final action without repeating the investigation.

### Example

The task says to finish by focusing on the shortest-lived animal. Three candidates are visible; examinations of two only repeat their names, the third lacks comparable lifespan evidence, and focus is not marked reversible. SKIP focus; establish lifespan evidence for the third on the same basis and compare all three, then APPLY focus only if the completed comparison identifies a unique minimum.

## Patch P1ab5d4ec2e60f12d-r1

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
- **Classification**: Examine each candidate and select the one whose observed
  features match the requested category.
```

### Note

Treat examination and selection as separate phases. If the task identifies an action as its requested choice, or the action can commit or terminate the task, do not use that action to test a candidate. Use non-committing observations to confirm the candidate's current features first, then select only a confirmed match.

### Example

The task asks for a living thing and names `focus on` as the selection action. An apple is visible, but its current state does not confirm that it is a living organism. SKIP `focus on red apple`; explore and observe candidates without committing, then focus only on a confirmed living thing.

## Patch Mf20aeb65c2eef57e

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
- **Heating/cooling/state change**: Put the object in a suitable container, use
  the correct heat or cold source, wait if needed, then observe or measure.
```

### Note

Treat a named phase change as a directed transition. Before applying heat or cold, observe the same substance in the required source phase. If its phase is wrong or ambiguous, first create and verify the source phase with a more discriminating observation. Then use the correct source, wait in short bounded intervals, and observe after each wait; stop the source when the required target phase is confirmed. Temperature, elapsed time, location, a generic substance label, a score increase, or a different phase change does not verify the requested transition unless it makes the phase unambiguous.

### Example

A pot has spent time in a freezer, but examination says only that it contains apple juice, not that the juice is solid. SKIP heating it. Continue cooling if needed and examine again until the same juice is observed solid; then APPLY heat in short waits, observing after each wait and stopping when it is observed liquid.

## Patch P2691bd37f4e02ae8-r1

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
- **Mixing/solutions**: Use a clean container, add substances one at a time,
  stir/shake if available, and observe the result.
```

### Note

In a container-oriented environment, first check the admissible actions and whether the ingredients are already together in one compatible, clean container. If an admissible direct multi-object mix action is explicitly available, skip container loading and use that action. Otherwise, choose one confirmed compatible, clean container and, for any ingredients not already together in it, transfer them into that same container one at a time. Then mix the loaded container and observe the result. If a mix attempt reports that its target container is empty, load that target instead of trying more multi-argument spellings.

### Example

A recipe says to mix peanut, jam, and bread, but the multi-object command is rejected and a single-target attempt reports an empty container. APPLY the container-loading step: choose a compatible empty container, transfer each ingredient into it separately with admissible actions, mix the loaded container, and inspect the result.

## Patch Mee2fcc1edf7acd34

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
- **Electricity/conductivity**: Build a closed circuit with battery, wires, and
  device; insert the test material and observe whether the device works.
```

### Note

Treat a lamp or buzzer that cannot be activated manually as an automatic current indicator. A working device with the test material is evidence of conductivity. Before treating an inactive device as evidence of nonconductivity, confirm the orientation of polarized components and validate the same battery, device, and connection pattern with a known conductor or baseline path. Then replace only that path segment with the test material. If the control works and the device becomes inactive, classify the material as nonconductive; if the control fails or another connection changes, troubleshoot the apparatus and retest instead of classifying the material.

### Example

A polarized buzzer cannot be activated manually and stays off with G, but no control has validated the circuit. SKIP classifying G; confirm the buzzer orientation, make the same setup work with a known conductor, then replace only that segment with G and observe again.

## Patch Mabbc529046d85cc5

Target file: "SKILL.md"

Target scope: `substep`

Target version: `sha256:67c7599b06e59977246fde7a030878efd851c0f24a5778e15809e1cc1da8fb32`

### Target instruction

```text
- **Plants/life cycles**: Use the correct organism or stage, provide required
  resources, and keep species or conditions consistent.
```

### Note

For life-cycle focus tasks, identify the requested species' stage entities and focus each entity itself in biological order; use a pot or other container only to locate or distinguish it unless the goal explicitly names the container. Include a dead specimen only when the goal explicitly requests death as a stage, and continue only after each focus action is accepted. For goals that require several organisms to interact, select enough intended participants, inspect each separately, and provide every required resource before waiting. Add only missing resources, and skip unused or already complete containers. Treat `move` as transferring a finite resource unless the observation shows otherwise, so obtain a separate quantity instead of taking one from a complete setup. Verify that all selected participants remain complete, then wait for parallel growth and observe that enough organisms are concurrently at the required stage before finishing.

### Example

Three avocado pots are intended for cross-pollination. Pot 1 has a seed, soil, and water; pots 2 and 3 have seeds and water but no soil; enough separate soil is in inventory. APPLY: move the separate soil to each incomplete intended pot, not from pot 1. Inspect all three pots, then wait only after each retains its seed, soil, and water.

