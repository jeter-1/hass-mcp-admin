"""The reviewed HAMCP-546 public descriptor change (2.12.0, PR B).

HAMCP-546 adds a ``watch_notice`` to ``list_trace_snapshots`` results; its
description gains one sentence and its inputs are unchanged.
``set_automation_trace_watch`` (default 168 h, at most 2,160 h, rewritten
description) is not in any historical descriptor pin: it is pinned in
``tests/test_hamcp546_trace_watch_survival.py``.
Historical descriptor pins replace the description, which must equal the
reviewed HAMCP-546 text exactly, with the HAMCP-446 text. Undo this before
HAMCP-446: its 2.12.0 text is the text below before this change.
"""

import json

HAMCP546_DESCRIPTIONS = {
    'list_trace_snapshots': {
        "HAMCP-446": (
            'List stored automation trace snapshots, newest first; no Home Assistant call.\n'
            '\n'
            "    Shows store usage and each snapshot's origin (manual or trace_watch),\n"
            "    completeness and expiry. include_path=true adds each row's path\n"
            '    (script_execution, last_step and up to 10 branch choices), read from the\n'
            '    stored record, to find one run among many; a page then holds at most 20\n'
            '    rows and 40,000 bytes. The cursor is bound to this caller and ends at a\n'
            '    server restart.\n'
            '    '
        ),
        "HAMCP-546": (
            'List stored automation trace snapshots, newest first; no Home Assistant call.\n'
            '\n'
            "    Shows store usage and each snapshot's origin (manual or trace_watch),\n"
            "    completeness and expiry. include_path=true adds each row's path\n"
            '    (script_execution, last_step and up to 10 branch choices), read from the\n'
            '    stored record, to find one run among many; a page then holds at most 20\n'
            '    rows and 40,000 bytes. watch_notice, present only while a watch is in\n'
            '    its warning window or has lapsed in the last 7 days, names them (at most\n'
            '    10) and how to renew. The cursor is bound to this caller and ends at a\n'
            '    server restart.\n'
            '    '
        ),
    },
}
HAMCP546_TOOLS = tuple(HAMCP546_DESCRIPTIONS)


def without_hamcp546_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-546 change undone where present."""

    descriptors = dict(descriptors)
    for name in HAMCP546_TOOLS:
        if name in descriptors:
            descriptor = json.loads(json.dumps(descriptors[name]))
            texts = HAMCP546_DESCRIPTIONS[name]
            case.assertEqual(descriptor["description"], texts["HAMCP-546"])
            descriptor["description"] = texts["HAMCP-446"]
            descriptors[name] = descriptor
    return descriptors
