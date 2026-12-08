"""Constrained personality decoration, not general semantic rewrite verification."""
from copy import deepcopy
from pathlib import Path

_OPENINGS=('',"Well, here's what I can tell you!", "Let's keep those facts straight!", 'Your RobCo answer is ready!')


def factual_answer_record(text, request_id, stage_id, evidence):
    """Protect the whole completed answer and status evidence, not guessed facts.

    This is reasoning-model output, NOT independently verified world knowledge.
    Names/numbers/IDs/denials/uncertainty remain protected as exact original text.
    """
    if type(text) is not str or not text.strip() or len(text)>16384: raise ValueError
    return {'text':text,'request_id':request_id,'source_stage_id':stage_id,
            'evidence':deepcopy(evidence),'source':'reasoning_model','independently_fact_checked':False}


def personality_request(record):
    """Policy-only system instructions plus answer text, never orchestration data."""
    text=record['text']
    if type(text) is not str or not text.strip() or len(text)>16384: raise ValueError
    directive=Path(__file__).with_name('yes_man_policy_personality_prompt.txt').read_text(encoding='utf-8').strip()
    if not directive or len(directive)>16384: raise ValueError
    return {'messages':[{'role':'system','content':directive},
                         {'role':'user','content':text}],
            'tool_definitions':[]}


def checked_personality_output(text, record):
    """Check natural-language presentation without asserting semantic equivalence.

    Preserve the complete original answer verbatim, including commands and
    whitespace. Only a known non-factual opening separated by two newlines may
    be added. Arbitrary paraphrases cannot be verified by token/name heuristics
    and reject into the existing original-answer fallback. There is no JSON
    response protocol and no IDs or orchestration fields are sent to the model.
    """
    original=record['text']
    if type(text) is not str or not text.strip() or len(text)>32768: raise ValueError
    if type(original) is not str or not original.strip() or len(original)>16384: raise ValueError
    if any(text==((opening+'\n\n') if opening else '')+original for opening in _OPENINGS):
        return text
    raise ValueError('Policy personality factual integrity could not be established.')
