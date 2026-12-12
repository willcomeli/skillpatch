"""Deterministic source-offset clauses; headings and whitespace remain in raw_text."""
from pathlib import Path
import re
from .schemas import SkillClause, SkillDocument, digest

MARKER = re.compile(r"^(\s*)(?:\d+[.)]|[-*+])\s+\S")
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})")


def parse_skill(raw_text: str, skill_id: str) -> SkillDocument:
    if not raw_text.strip() or "skillpatchv4:" in raw_text:
        raise ValueError("Expected a nonempty unpatched original Skill")
    lines = raw_text.splitlines(keepends=True)
    offsets, position = [], 0
    for line in lines:
        offsets.append(position)
        position += len(line)
    clauses, titles = [], []
    start, last, section, is_list = None, None, "", False
    fence, frontmatter = None, bool(lines and lines[0].strip() == "---")

    def flush():
        nonlocal start, last, is_list
        if start is not None and last is not None:
            a, b = offsets[start], offsets[last] + len(lines[last])
            clauses.append(SkillClause(clause_id=f"c_{len(clauses) + 1:02d}", index=len(clauses),
                section=section, text=raw_text[a:b], start_char=a, end_char=b,
                start_line=start + 1, end_line=last + 1))
        start, last, is_list = None, None, False

    for index, line in enumerate(lines):
        stripped = line.strip()
        if frontmatter:
            if index and stripped == "---":
                frontmatter = False
            continue
        f = FENCE.match(line)
        if fence is not None:
            last = index
            if f and f.group(1)[0] == fence[0] and len(f.group(1)) >= len(fence):
                fence = None
            continue
        h = HEADING.match(line)
        if h:
            flush()
            depth, title = len(h.group(1)), h.group(2)
            titles[:] = [(d, t) for d, t in titles if d < depth] + [(depth, title)]
            section = " / ".join(t for _, t in titles)
            continue
        if stripped in ("---", "***", "___"):
            flush()
            continue
        if not stripped:
            if not is_list:
                flush()
            continue
        marker = MARKER.match(line)
        indent = len(line) - len(line.lstrip())
        if marker and indent == 0:
            flush()
            start, is_list = index, True
        elif start is None:
            start, is_list = index, bool(marker)
        elif is_list and indent == 0 and index and not lines[index - 1].strip() and not f:
            flush()
            start = index
        if f:
            fence = f.group(1)
        last = index
    flush()
    if not clauses:
        raise ValueError("No instruction clauses found")
    result = SkillDocument(skill_id=skill_id, raw_text=raw_text, clauses=tuple(clauses), checksum=digest(raw_text))
    result.assert_immutable()
    return result


def load_skill(path: Path, skill_id: str) -> SkillDocument:
    return parse_skill(Path(path).read_bytes().decode("utf-8"), skill_id)


BLOCK = re.compile(
    r'\n  > <!-- skillpatchv4:start:(?P<id>[A-Za-z0-9_-]+:v[0-9]+) -->\n'
    r'(?:  >[^\n]*\n)*?  > <!-- skillpatchv4:end:(?P=id) -->\n')


def strip_patches(text):
    original = BLOCK.sub('', text)
    if 'skillpatchv4:' in original:
        raise ValueError('Malformed patch block')
    return original


def render_skill(skill, patches):
    skill.assert_immutable()
    insertions, identifiers = {}, set()
    for patch in sorted(patches, key=lambda p: p.patch_id):
        if patch.patch_id in identifiers:
            raise ValueError('Duplicate patch ID')
        identifiers.add(patch.patch_id)
        clause = skill.clause(patch.anchor_id)
        identity = f'{patch.patch_id}:v{patch.version}'
        lines = [f'\n  > <!-- skillpatchv4:start:{identity} -->\n', '  > **Clarification**\n']
        lines += ['  > ' + line + '\n' for line in patch.clarification.splitlines()]
        lines += ['  > **Example**\n']
        lines += ['  > ' + line + '\n' for line in patch.example.splitlines()]
        lines += [f'  > <!-- skillpatchv4:end:{identity} -->\n']
        insertions.setdefault(clause.end_char, []).append(''.join(lines))
    result, previous = [], 0
    for end, blocks in sorted(insertions.items()):
        result.extend([skill.raw_text[previous:end], *blocks])
        previous = end
    result.append(skill.raw_text[previous:])
    rendered = ''.join(result)
    if strip_patches(rendered) != skill.raw_text:
        raise ValueError('Rendering modified immutable Core Skill')
    return rendered
