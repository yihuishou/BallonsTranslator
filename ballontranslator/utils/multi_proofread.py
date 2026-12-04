"""Compare several uploaded translations without running a model.

A multi-proofreading run reads up to three exported translation dumps. Like
multi-pass extraction, the first slot is the reference: its text goes into
``TextBlock.translation`` and every block whose slots disagree keeps a payload
for review. Only the translation is written; source text and page images are
never touched.
"""

from typing import Dict, List, Sequence

from .proj_imgtrans import parse_txt_translation
from .textblock import TextBlock

PAYLOAD_ATTR = 'multi_proofread'
TEXT_ATTR = 'translation'


def load_translation_dump(path: str) -> Dict[str, List[str]]:
    """Read an exported translation TXT/MD into ``page -> block texts``.

    >>> len(load_translation_dump('/nonexistent/translation.txt'))
    0
    """
    try:
        pages = parse_txt_translation(path)
    except (OSError, UnicodeError, ValueError):
        return {}
    return {
        page['page_name']: list(page.get('blk_list', []))
        for page in pages
        if page.get('page_name')
    }


def dump_mismatches(
    project_pages: dict,
    texts: Dict[str, List[str]],
) -> List[str]:
    """Pages whose dump cannot be matched to the project by position.

    Missing, unexpected, and differently sized pages are reported separately
    so the caller can tell the user which slot was skipped.
    """
    problems = []
    missing = [page for page in project_pages if page not in texts]
    unexpected = [page for page in texts if page not in project_pages]
    resized = [
        page for page in project_pages
        if page in texts and len(texts[page]) != len(project_pages[page])
    ]
    if missing:
        problems.append('missing: ' + ', '.join(missing))
    if unexpected:
        problems.append('unexpected: ' + ', '.join(unexpected))
    if resized:
        problems.append('block count differs: ' + ', '.join(resized))
    return problems


def _lines(text: str) -> List[str]:
    return [line for line in str(text).splitlines() if line.strip()]


def merge_proofread_variants(
    project_pages: dict,
    variants: Sequence[dict],
) -> int:
    """Write the default reading and mark blocks that need a decision.

    ``variants`` holds one dict per enabled slot, in run order:
    ``{'name': label, 'texts': {page: [block text, ...]}}``. A page absent from
    a slot is simply skipped for that slot. Returns the number of marked blocks.

    >>> from ballontranslator.utils.textblock import TextBlock
    >>> block = TextBlock()
    >>> block.translation = 'original'
    >>> variants = [
    ...     {'name': 'a', 'texts': {'p': ['default']}},
    ...     {'name': 'b', 'texts': {'p': ['alternative']}},
    ... ]
    >>> marked = merge_proofread_variants({'p': [block]}, variants)
    >>> block.translation, marked, len(block.multi_proofread['candidates'])
    ('default', 1, 1)
    """
    marked = 0
    for page, blocks in project_pages.items():
        available = [
            (index, variant['texts'][page])
            for index, variant in enumerate(variants)
            if page in variant['texts']
        ]
        for block_index, block in enumerate(blocks):
            readings = []
            for slot_index, texts in available:
                if block_index >= len(texts):
                    continue
                lines = _lines(texts[block_index])
                if lines:
                    readings.append((slot_index, lines))
            if not readings:
                block.translation = ''
                block.rich_text = ''
                block.multi_proofread = {}
                continue

            chosen_index, chosen_lines = readings[0]
            block.translation = '\n'.join(chosen_lines)
            # The uploaded reading is plain text; a stale HTML cache would
            # render the old translation when the scene is rebuilt.
            block.rich_text = ''
            if len({tuple(lines) for _, lines in readings}) < 2:
                block.multi_proofread = {}
                continue
            block.multi_proofread = {
                'chosen': chosen_index,
                'support': [slot_index for slot_index, _ in readings],
                'candidates': [
                    {'pass': slot_index, 'text': lines}
                    for slot_index, lines in readings[1:]
                ],
                'names': [variant['name'] for variant in variants],
            }
            marked += 1
    return marked
